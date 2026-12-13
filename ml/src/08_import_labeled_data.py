"""Import human-approved queue rows into a separate real-labelled CSV."""
import argparse
import csv
from datetime import datetime
import os
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

PROJECT_ROOT = Path(__file__).resolve().parents[2]
QUEUE_PATH = PROJECT_ROOT / "ml" / "dataset" / "labeling_queue.csv"
REAL_DATA_PATH = PROJECT_ROOT / "ml" / "dataset" / "funding_pages_real.csv"
SYNTHETIC_DATA_PATH = PROJECT_ROOT / "ml" / "dataset" / "funding_pages.csv"
ALLOWED_LABELS = {
    "individual_opportunity", "programme_page", "listing_page", "homepage",
    "guidance_page", "irrelevant", "needs_review",
}
TRAINING_LABELS = ALLOWED_LABELS - {"needs_review"}
OUTPUT_COLUMNS = ["text", "label", "provider", "url", "title", "record_id",
                  "source_url", "reviewer_notes", "reviewer_id", "reviewed_at_utc"]
LEGACY_OUTPUT_COLUMNS = OUTPUT_COLUMNS[:-2]


def normalize(value):
    """Normalize whitespace and case for conservative duplicate detection."""
    return " ".join((value or "").split()).casefold()


def canonical_url(value):
    parts = urlsplit(str(value or "").strip())
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        return ""
    host = parts.hostname.lower().rstrip(".")
    if parts.port:
        host = f"{host}:{parts.port}"
    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/")
    query = sorted((key, item) for key, item in parse_qsl(parts.query, keep_blank_values=True)
                   if key.casefold() not in {"utm_source", "utm_medium", "utm_campaign", "fbclid", "gclid"})
    return urlunsplit((parts.scheme.lower(), host, path, urlencode(query, doseq=True), ""))


def read_csv(path):
    """Read a reviewed queue without modifying it."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"CSV not found: {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = set(reader.fieldnames or [])
        if "manual_label" not in fields or not ({"description", "text"} & fields):
            raise ValueError("Input CSV needs manual_label and description/text columns")
        if not ({"source_url", "url"} & fields):
            raise ValueError("Input CSV needs a source_url or url provenance column")
        return list(reader)


def _read_existing_dataset(path):
    """Read existing examples after confirming the full provenance header."""
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = set(OUTPUT_COLUMNS) - set(reader.fieldnames or [])
        if missing - {"reviewer_id", "reviewed_at_utc"}:
            raise ValueError(f"Existing real dataset is missing columns: {sorted(missing)}")
        return [{**{column: "" for column in OUTPUT_COLUMNS}, **row} for row in reader]


def _print_summary(stats):
    skipped = stats["skipped_blank"] + stats["skipped_needs_review"]
    print(
        "Import summary: "
        f"imported={stats['imported']}, skipped={skipped} "
        f"(blank={stats['skipped_blank']}, needs_review={stats['skipped_needs_review']}), "
        f"duplicates={stats['duplicates']}, rejected={stats['rejected']}"
    )
    for issue in stats["issues"]:
        print("Rejected:", issue)


def import_labeled_rows(input_path=QUEUE_PATH, output_path=REAL_DATA_PATH):
    """Append approved rows; initialize headers even when no rows are approved."""
    input_path, output_path = Path(input_path), Path(output_path)
    if output_path.resolve() == SYNTHETIC_DATA_PATH.resolve():
        raise ValueError("Real labelled rows must not be written into the synthetic dataset")

    incoming = read_csv(input_path)
    stats = {"imported": 0, "skipped_blank": 0, "skipped_needs_review": 0,
             "skipped_unreviewed": 0,
             "duplicates": 0, "rejected": 0, "issues": []}
    approved = []

    for csv_row_number, row in enumerate(incoming, start=2):
        # CSV row numbers include the header, while record_id is the stable
        # identifier from the source database. Report both to avoid confusing
        # a spreadsheet row number with a record ID during manual review.
        record_id = (row.get("record_id") or "").strip()
        row_context = f"CSV row {csv_row_number} (record_id={record_id or 'missing'})"
        label = (row.get("manual_label") or "").strip()
        if not label:
            stats["skipped_blank"] += 1
            continue
        if label == "needs_review":
            stats["skipped_needs_review"] += 1
            continue
        if label not in TRAINING_LABELS:
            stats["rejected"] += 1
            stats["issues"].append(f"{row_context}: invalid manual_label {label!r}")
            continue

        text = (row.get("description") or row.get("text") or "").strip()
        if not text:
            stats["rejected"] += 1
            stats["issues"].append(f"{row_context}: approved label requires nonblank description/text")
            continue
        source_url = (row.get("source_url") or row.get("url") or "").strip()
        parsed_url = urlsplit(source_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            stats["rejected"] += 1
            stats["issues"].append(f"{row_context}: approved label requires an absolute http(s) source_url")
            continue
        provider = (row.get("provider") or "").strip()
        if not record_id or not provider:
            stats["rejected"] += 1
            stats["issues"].append(f"{row_context}: approved label requires record_id and provider provenance")
            continue
        reviewer_id = (row.get("reviewer_id") or "").strip()
        reviewed_at = (row.get("reviewed_at_utc") or "").strip()
        try:
            reviewed_time = datetime.fromisoformat(reviewed_at.replace("Z", "+00:00"))
            review_valid = bool(reviewer_id) and reviewed_time.tzinfo is not None
        except ValueError:
            review_valid = False
        if not review_valid:
            stats["skipped_unreviewed"] += 1
            continue
        approved.append({
            "text": text, "label": label, "provider": provider,
            "url": source_url, "title": (row.get("title") or "").strip(),
            "record_id": record_id, "source_url": source_url,
            "reviewer_notes": (row.get("reviewer_notes") or "").strip(),
            "reviewer_id": reviewer_id, "reviewed_at_utc": reviewed_at,
        })

    existing = _read_existing_dataset(output_path)
    seen_text, seen_ids, seen_urls = {}, {}, {}
    for row in existing:
        key = normalize(row.get("text"))
        record_id = (row.get("record_id") or "").strip()
        if key:
            seen_text[key] = row
        if record_id:
            seen_ids[record_id] = row
        url_key = canonical_url(row.get("source_url") or row.get("url"))
        if url_key:
            seen_urls[url_key] = row

    additions = []
    for row in approved:
        text_key, record_id = normalize(row["text"]), row["record_id"]
        url_key = canonical_url(row["source_url"])
        match = seen_text.get(text_key) or seen_ids.get(record_id) or seen_urls.get(url_key)
        if match:
            same_label = match.get("label") == row["label"]
            same_text = normalize(match.get("text")) == text_key
            same_id = (not match.get("record_id") or match.get("record_id") == record_id)
            if same_label and same_text and same_id:
                stats["duplicates"] += 1
            else:
                stats["rejected"] += 1
                stats["issues"].append(
                    f"record_id {record_id!r}: conflicting text, label, record, or canonical URL duplicate; "
                    "existing row was preserved"
                )
            continue
        seen_text[text_key] = row
        seen_ids[record_id] = row
        seen_urls[url_key] = row
        additions.append(row)

    # Always initialize a missing/zero-byte real dataset with the agreed schema.
    output_path.parent.mkdir(parents=True, exist_ok=True)
    needs_header = not output_path.exists() or output_path.stat().st_size == 0
    if needs_header:
        with output_path.open("w", encoding="utf-8", newline="") as handle:
            csv.DictWriter(handle, fieldnames=OUTPUT_COLUMNS).writeheader()
    if additions:
        # Rewrite atomically so legacy real-dataset rows remain intact while the
        # approval-provenance columns are added. Legacy rows remain unreviewed.
        temporary = output_path.with_name(output_path.name + ".tmp")
        try:
            with temporary.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=OUTPUT_COLUMNS)
                writer.writeheader()
                writer.writerows(existing)
                writer.writerows(additions)
            os.replace(temporary, output_path)
        finally:
            temporary.unlink(missing_ok=True)
        stats["imported"] = len(additions)

    _print_summary(stats)
    print(f"Real dataset: {output_path}")
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=QUEUE_PATH)
    parser.add_argument("--output", type=Path, default=REAL_DATA_PATH)
    args = parser.parse_args()
    try:
        import_labeled_rows(args.input, args.output)
    except (FileNotFoundError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
