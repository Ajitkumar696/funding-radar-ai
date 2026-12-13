"""Tests for the read-only queue export and append-only manual import workflow."""
import csv
import hashlib
import importlib.util
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load_script(name):
    path = ROOT / "ml" / "src" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


exporter = load_script("07_export_labeling_data.py")
importer = load_script("08_import_labeled_data.py")


def create_db(path):
    connection = sqlite3.connect(path)
    connection.executescript("""
        CREATE TABLE opportunities (id INTEGER PRIMARY KEY, source_agency TEXT,
            official_source_url TEXT, title TEXT, summary TEXT, verification_status TEXT);
        CREATE TABLE opportunity_registry_metadata (opportunity_id INTEGER,
            source_provider_id TEXT, official_detail_url TEXT, record_classification TEXT);
        CREATE TABLE opportunity_state (opportunity_id INTEGER, status TEXT);
        CREATE TABLE opportunity_source_evidence (opportunity_id INTEGER, summary_evidence TEXT);
        INSERT INTO opportunities VALUES (7, 'Example Agency', 'https://example.gov/grant',
            'Example grant', 'Page description', 'unverified');
        INSERT INTO opportunity_registry_metadata VALUES (7, 'EXAMPLE',
            'https://example.gov/grant', 'individual_opportunity');
        INSERT INTO opportunity_state VALUES (7, 'open');
        INSERT INTO opportunity_source_evidence VALUES (7, 'Extracted page text');
    """)
    connection.commit()
    connection.close()


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_rows(path, rows, columns=None):
    columns = columns or list(rows[0])
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def reviewed_row(record_id="1", label="individual_opportunity", **changes):
    row = {"record_id": record_id, "provider": "Provider A",
           "source_url": f"https://source.test/{record_id}", "title": "Reviewed grant",
           "description": f"Reviewed source page text {record_id}",
           "manual_label": label, "reviewer_notes": "Human reviewed",
           "reviewer_id": "reviewer-a", "reviewed_at_utc": "2026-12-10T08:00:00+00:00"}
    row.update(changes)
    return row


def test_export_maps_fields_and_leaves_manual_label_empty(tmp_path):
    db, queue = tmp_path / "source.sqlite", tmp_path / "labeling_queue.csv"
    create_db(db)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    assert exporter.export_records(db, queue) == 1
    row = read_rows(queue)[0]
    assert row["record_id"] == "7"
    assert row["provider"] == "EXAMPLE"
    assert row["description"] == "Extracted page text"
    assert row["current_classification"] == "individual_opportunity"
    assert row["manual_label"] == ""
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    connection = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    with pytest.raises(sqlite3.OperationalError):
        connection.execute("UPDATE opportunities SET title='changed' WHERE id=7")
    connection.close()


def test_export_preserves_existing_manual_work(tmp_path):
    db, queue = tmp_path / "source.sqlite", tmp_path / "queue.csv"
    create_db(db)
    exporter.export_records(db, queue)
    row = read_rows(queue)[0]
    row["manual_label"], row["reviewer_notes"] = "homepage", "Reviewer correction"
    row["reviewer_id"], row["reviewed_at_utc"] = "reviewer-b", "2026-12-10T09:00:00+00:00"
    write_rows(queue, [row])
    exporter.export_records(db, queue)
    preserved = read_rows(queue)[0]
    assert preserved["manual_label"] == "homepage"
    assert preserved["reviewer_notes"] == "Reviewer correction"
    assert preserved["reviewer_id"] == "reviewer-b"


def test_export_retains_reviewed_row_if_database_record_disappears(tmp_path):
    db, queue = tmp_path / "source.sqlite", tmp_path / "queue.csv"
    create_db(db)
    exporter.export_records(db, queue)
    row = read_rows(queue)[0]
    row["manual_label"], row["reviewer_notes"] = "homepage", "Keep for audit"
    write_rows(queue, [row])
    connection = sqlite3.connect(db)
    connection.execute("DELETE FROM opportunities WHERE id=7")
    connection.commit()
    connection.close()
    assert exporter.export_records(db, queue) == 1
    retained = read_rows(queue)[0]
    assert retained["manual_label"] == "homepage"
    assert retained["reviewer_notes"] == "Keep for audit"


def test_zero_approved_rows_create_empty_real_dataset_with_headers(tmp_path):
    queue, real = tmp_path / "queue.csv", tmp_path / "funding_pages_real.csv"
    rows = [reviewed_row("1", ""), reviewed_row("2", "needs_review")]
    write_rows(queue, rows)
    result = importer.import_labeled_rows(queue, real)
    assert result == {"imported": 0, "skipped_blank": 1, "skipped_needs_review": 1,
                      "skipped_unreviewed": 0,
                      "duplicates": 0, "rejected": 0, "issues": []}
    assert real.exists()
    assert real.stat().st_size > 0
    with real.open(encoding="utf-8-sig", newline="") as handle:
        assert next(csv.reader(handle)) == importer.OUTPUT_COLUMNS
        assert list(csv.reader(handle)) == []


def test_imports_valid_manual_label_and_repeated_import_is_idempotent(tmp_path):
    queue, real = tmp_path / "queue.csv", tmp_path / "funding_pages_real.csv"
    rows = [reviewed_row("1"), reviewed_row("2", ""), reviewed_row("3", "needs_review")]
    write_rows(queue, rows)
    first = importer.import_labeled_rows(queue, real)
    assert first["imported"] == 1
    assert first["skipped_blank"] == 1
    assert first["skipped_needs_review"] == 1
    assert first["skipped_unreviewed"] == 0
    assert first["duplicates"] == first["rejected"] == 0
    before = real.read_bytes()
    second = importer.import_labeled_rows(queue, real)
    assert second["imported"] == 0
    assert second["duplicates"] == 1
    assert real.read_bytes() == before
    result = read_rows(real)
    assert len(result) == 1
    assert result[0]["record_id"] == "1"
    assert result[0]["text"] == "Reviewed source page text 1"
    assert result[0]["provider"] == "Provider A"
    assert result[0]["reviewer_id"] == "reviewer-a"


def test_invalid_label_missing_text_and_missing_url_are_rejected_and_counted(tmp_path):
    queue, real = tmp_path / "queue.csv", tmp_path / "funding_pages_real.csv"
    rows = [
        reviewed_row("1", "invented_label"),
        reviewed_row("2", "homepage", description="  "),
        reviewed_row("3", "guidance_page", source_url="not-a-url"),
        reviewed_row("4", ""),
        reviewed_row("5", "needs_review"),
    ]
    write_rows(queue, rows)
    result = importer.import_labeled_rows(queue, real)
    assert result["imported"] == 0
    assert result["skipped_blank"] == 1
    assert result["skipped_needs_review"] == 1
    assert result["skipped_unreviewed"] == 0
    assert result["rejected"] == 3
    assert len(result["issues"]) == 3
    assert read_rows(real) == []


def test_six_record_queue_reports_csv_rows_and_record_ids_unambiguously(tmp_path):
    queue, real = tmp_path / "queue.csv", tmp_path / "funding_pages_real.csv"
    rows = [
        reviewed_row("1", "homepage"),
        reviewed_row("2", "listing_page", description=""),
        reviewed_row("3", "programme_page"),
        reviewed_row("4", "individual_opportunity"),
        reviewed_row("5", "programme_page"),
        reviewed_row("6", "programme_page", description=""),
    ]
    write_rows(queue, rows)

    first = importer.import_labeled_rows(queue, real)
    saved = read_rows(real)
    assert first["imported"] == 4
    assert first["skipped_blank"] == first["skipped_needs_review"] == 0
    assert first["skipped_unreviewed"] == 0
    assert first["duplicates"] == 0
    assert first["rejected"] == 2
    assert len(rows) == (first["imported"] + first["skipped_blank"]
                        + first["skipped_needs_review"] + first["duplicates"]
                        + first["rejected"])
    assert {row["record_id"] for row in saved} == {"1", "3", "4", "5"}
    assert "CSV row 3 (record_id=2)" in first["issues"][0]
    assert "CSV row 7 (record_id=6)" in first["issues"][1]

    before = real.read_bytes()
    second = importer.import_labeled_rows(queue, real)
    assert second["imported"] == 0
    assert second["duplicates"] == 4
    assert second["rejected"] == 2
    assert real.read_bytes() == before
    assert {row["record_id"] for row in read_rows(real)} == {"1", "3", "4", "5"}


def test_conflicting_duplicate_is_rejected_without_overwriting_existing_example(tmp_path):
    queue, real = tmp_path / "queue.csv", tmp_path / "real.csv"
    existing = {"text": "Reviewed source page text 1", "label": "homepage",
                "provider": "Provider A", "url": "https://source.test/1", "title": "Original",
                "record_id": "1", "source_url": "https://source.test/1", "reviewer_notes": "original"}
    write_rows(real, [existing], importer.OUTPUT_COLUMNS)
    write_rows(queue, [reviewed_row("1", "individual_opportunity")])
    before = real.read_bytes()
    result = importer.import_labeled_rows(queue, real)
    assert result["imported"] == 0
    assert result["rejected"] == 1
    assert real.read_bytes() == before


def test_importer_refuses_to_mix_real_rows_into_synthetic_dataset(tmp_path):
    queue = tmp_path / "queue.csv"
    write_rows(queue, [reviewed_row()])
    with pytest.raises(ValueError, match="synthetic dataset"):
        importer.import_labeled_rows(queue, importer.SYNTHETIC_DATA_PATH)


def test_unreviewed_label_is_quarantined_until_reviewer_and_timestamp_are_present(tmp_path):
    queue, real = tmp_path / "queue.csv", tmp_path / "funding_pages_real.csv"
    row = reviewed_row()
    row["reviewer_id"] = ""
    row["reviewed_at_utc"] = ""
    write_rows(queue, [row])
    result = importer.import_labeled_rows(queue, real)
    assert result["imported"] == 0
    assert result["skipped_unreviewed"] == 1
    assert read_rows(real) == []


def test_canonical_source_url_duplicate_is_rejected_and_existing_rows_preserved(tmp_path):
    queue, real = tmp_path / "queue.csv", tmp_path / "funding_pages_real.csv"
    existing = {"text": "Existing reviewed page", "label": "homepage",
                "provider": "Provider A", "url": "https://source.test/call?utm_source=old",
                "title": "Original", "record_id": "old", "source_url": "https://source.test/call?utm_source=old",
                "reviewer_notes": "original", "reviewer_id": "reviewer-a",
                "reviewed_at_utc": "2026-12-10T08:00:00+00:00"}
    write_rows(real, [existing], importer.OUTPUT_COLUMNS)
    incoming = reviewed_row("new", "individual_opportunity",
                            source_url="https://source.test/call",
                            description="A different source text")
    write_rows(queue, [incoming])
    before = real.read_bytes()
    result = importer.import_labeled_rows(queue, real)
    assert result["imported"] == 0 and result["rejected"] == 1
    assert real.read_bytes() == before


def test_import_atomically_upgrades_legacy_real_dataset_header(tmp_path):
    queue, real = tmp_path / "queue.csv", tmp_path / "funding_pages_real.csv"
    existing = {"text": "Legacy page text", "label": "homepage", "provider": "Provider A",
                "url": "https://source.test/old", "title": "Legacy", "record_id": "old",
                "source_url": "https://source.test/old", "reviewer_notes": "legacy"}
    write_rows(real, [existing], importer.LEGACY_OUTPUT_COLUMNS)
    write_rows(queue, [reviewed_row("new")])
    result = importer.import_labeled_rows(queue, real)
    assert result["imported"] == 1
    rows = read_rows(real)
    assert len(rows) == 2
    assert rows[0]["text"] == "Legacy page text" and rows[0]["reviewer_id"] == ""
    assert rows[1]["reviewer_id"] == "reviewer-a"
