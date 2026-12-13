"""Tests for CSV scheme imports, provenance, and validation reports."""

import csv
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from services.csv_importer import import_funding_schemes
from storage.database import connect, initialize_database


HEADERS = [
    "scheme_name", "agency", "instrument_type", "official_url", "description",
    "source_document", "source_page", "source_reference",
    "historical_verification_status", "independently_verified", "verified_at",
]


class CSVImporterTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.db_path = root / "test.sqlite3"
        self.csv_path = root / "schemes.csv"
        initialize_database(self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def write_rows(self, rows):
        with self.csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=HEADERS)
            writer.writeheader()
            writer.writerows(rows)

    def valid_row(self, **updates):
        row = {
            "scheme_name": "ANRF Research Grant",
            "agency": "ANRF",
            "instrument_type": "grant",
            "official_url": "https://anrf.gov.in/scheme/one",
            "description": "Research support",
            "source_document": "agency-catalogue-2024.pdf",
            "source_page": "17",
            "source_reference": "Table 2, entry 4",
            "historical_verification_status": "Listed as active in 2024",
            "independently_verified": "",
            "verified_at": "",
        }
        row.update(updates)
        return row

    def test_import_preserves_provenance_and_marks_historical_status_unverified(self):
        self.write_rows([self.valid_row()])
        report = import_funding_schemes(self.csv_path, self.db_path)
        self.assertEqual((report.imported, report.duplicates, report.invalid_rows), (1, 0, []))
        with closing(connect(self.db_path)) as connection:
            scheme = connection.execute("SELECT * FROM funding_schemes").fetchone()
            source = connection.execute("SELECT * FROM funding_scheme_sources").fetchone()
        self.assertEqual(scheme["verification_status"], "unverified")
        self.assertIsNone(scheme["verified_at"])
        self.assertEqual(source["source_document"], "agency-catalogue-2024.pdf")
        self.assertEqual(source["source_page"], "17")
        self.assertEqual(source["source_reference"], "Table 2, entry 4")
        self.assertEqual(source["historical_verification_status"], "Listed as active in 2024")
        self.assertEqual(source["import_verification_status"], "unverified")

    def test_reimport_is_idempotent_and_retains_distinct_source_documents(self):
        self.write_rows([
            self.valid_row(),
            self.valid_row(source_document="second-catalogue.pdf", source_page="3"),
        ])
        first = import_funding_schemes(self.csv_path, self.db_path)
        second = import_funding_schemes(self.csv_path, self.db_path)
        self.assertEqual(first.imported, 2)
        self.assertEqual(second.duplicates, 2)
        with closing(connect(self.db_path)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM funding_schemes").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM funding_scheme_sources").fetchone()[0], 2)

    def test_explicit_independent_verification_requires_date_and_is_preserved(self):
        self.write_rows([
            self.valid_row(
                independently_verified="yes", verified_at="2026-12-05",
                source_document="verified-guidelines.pdf",
            )
        ])
        report = import_funding_schemes(self.csv_path, self.db_path)
        self.assertEqual(report.imported, 1)
        with closing(connect(self.db_path)) as connection:
            scheme = connection.execute("SELECT * FROM funding_schemes").fetchone()
            source = connection.execute("SELECT * FROM funding_scheme_sources").fetchone()
        self.assertEqual(scheme["verification_status"], "verified")
        self.assertEqual(scheme["verified_at"], "2026-12-05")
        self.assertEqual(source["import_verification_status"], "verified")

    def test_invalid_rows_are_reported_with_line_and_values(self):
        self.write_rows([
            self.valid_row(),
            self.valid_row(scheme_name="", instrument_type="crypto"),
            self.valid_row(scheme_name="No verification date", independently_verified="true"),
        ])
        report = import_funding_schemes(self.csv_path, self.db_path)
        self.assertEqual(report.rows_seen, 3)
        self.assertEqual(report.imported, 1)
        self.assertEqual([entry.line_number for entry in report.invalid_rows], [3, 4])
        self.assertIn("Unsupported instrument_type: crypto", report.invalid_rows[0].errors)
        self.assertIn("Missing required value: scheme_name", report.invalid_rows[0].errors)
        self.assertIn("verified_at is required", " ".join(report.invalid_rows[1].errors))
        self.assertEqual(report.invalid_rows[0].values["instrument_type"], "crypto")

    def test_legacy_phase_one_database_is_upgraded(self):
        legacy_path = Path(self.temp_dir.name) / "legacy.sqlite3"
        with closing(connect(legacy_path)) as connection:
            connection.execute(
                """CREATE TABLE funding_schemes (
                   id INTEGER PRIMARY KEY, name TEXT NOT NULL, agency TEXT NOT NULL,
                   instrument_type TEXT NOT NULL, official_url TEXT, description TEXT,
                   created_at TEXT, UNIQUE (agency, name, instrument_type))"""
            )
            connection.execute(
                """INSERT INTO funding_schemes
                   (name, agency, instrument_type, official_url)
                   VALUES ('Existing scheme', 'DST', 'grant', 'https://dst.gov.in/old')"""
            )
            connection.commit()
        self.write_rows([self.valid_row()])
        report = import_funding_schemes(self.csv_path, legacy_path)
        self.assertEqual(report.imported, 1)
        with closing(connect(legacy_path)) as connection:
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(funding_schemes)")}
            existing = connection.execute(
                "SELECT verification_status FROM funding_schemes WHERE name='Existing scheme'"
            ).fetchone()
        self.assertTrue({"verification_status", "verified_at"}.issubset(columns))
        self.assertEqual(existing["verification_status"], "unverified")

    def test_extra_csv_values_are_reported_not_dropped(self):
        with self.csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(HEADERS)
            writer.writerow(list(self.valid_row().values()) + ["unexpected cell"])
        report = import_funding_schemes(self.csv_path, self.db_path)
        self.assertEqual(report.imported, 0)
        self.assertEqual(report.invalid_rows[0].line_number, 2)
        self.assertIn("Row contains more values", report.invalid_rows[0].errors[0])


if __name__ == "__main__":
    unittest.main()
