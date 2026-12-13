"""Idempotent CSV import for funding scheme records.

Required headers: scheme_name, agency, instrument_type, source_document.
Optional headers include official_url, description, source_page,
source_reference, historical_verification_status, independently_verified,
and verified_at. Historical status is retained as source text; an imported
scheme is marked verified only when independently_verified is explicit and
verified_at is a valid ISO date or datetime.
"""

import csv
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Union
from urllib.parse import urlparse

from models.opportunity import (
    FundingInstrument,
    FundingScheme,
    FundingSchemeSource,
    VerificationStatus,
)
from storage.database import (
    DEFAULT_DB_PATH,
    DatabasePath,
    connect,
    initialize_database,
    insert_funding_scheme,
    insert_funding_scheme_source,
)

CSVPath = Union[str, Path]
REQUIRED_HEADERS = {"scheme_name", "agency", "instrument_type", "source_document"}
TRUE_VALUES = {"true", "yes", "1"}
FALSE_VALUES = {"false", "no", "0", ""}


@dataclass(frozen=True)
class InvalidCSVRow:
    line_number: int
    errors: tuple[str, ...]
    values: dict[str, str]


@dataclass
class CSVImportReport:
    rows_seen: int = 0
    imported: int = 0
    duplicates: int = 0
    invalid_rows: list[InvalidCSVRow] = field(default_factory=list)


class CSVImportError(ValueError):
    """Raised when a CSV cannot be read or its header is invalid."""


def import_funding_schemes(
    csv_path: CSVPath, db_path: DatabasePath = DEFAULT_DB_PATH
) -> CSVImportReport:
    """Import valid rows and return all row-level validation errors."""
    initialize_database(db_path)
    try:
        file_handle = open(csv_path, "r", encoding="utf-8-sig", newline="")
    except OSError as exc:
        raise CSVImportError(f"Cannot open CSV file {csv_path!s}: {exc}") from exc

    report = CSVImportReport()
    with file_handle:
        reader = csv.DictReader(file_handle)
        if not reader.fieldnames:
            raise CSVImportError("CSV file is empty or has no header row")
        headers = [header.strip().lower() if header else "" for header in reader.fieldnames]
        if "" in headers:
            raise CSVImportError("CSV header contains an empty column name")
        if len(headers) != len(set(headers)):
            raise CSVImportError("CSV header contains duplicate column names")
        missing = REQUIRED_HEADERS - set(headers)
        if missing:
            raise CSVImportError("Missing required CSV headers: " + ", ".join(sorted(missing)))

        for line_number, raw_row in enumerate(reader, start=2):
            report.rows_seen += 1
            row = {
                key.strip().lower(): (value or "").strip()
                for key, value in raw_row.items()
                if key is not None
            }
            errors = _validate_row(row)
            if None in raw_row:
                errors.append("Row contains more values than the CSV header")
                row["__extra_fields__"] = repr(raw_row[None])
            if errors:
                report.invalid_rows.append(
                    InvalidCSVRow(line_number, tuple(errors), dict(row))
                )
                continue

            instrument = FundingInstrument(row["instrument_type"].lower())
            independently_verified = row.get("independently_verified", "").lower() in TRUE_VALUES
            verified_at = row.get("verified_at") or None
            status = (
                VerificationStatus.VERIFIED
                if independently_verified
                else VerificationStatus.UNVERIFIED
            )
            scheme = FundingScheme(
                name=row["scheme_name"],
                agency=row["agency"],
                instrument_type=instrument,
                official_url=row.get("official_url") or None,
                description=row.get("description") or None,
                verification_status=status,
                verified_at=verified_at if independently_verified else None,
            )
            if _scheme_exists(scheme, db_path):
                report.duplicates += 1
            scheme_id = insert_funding_scheme(scheme, db_path)
            insert_funding_scheme_source(
                FundingSchemeSource(
                    scheme_id=scheme_id,
                    source_document=row["source_document"],
                    source_page=row.get("source_page") or None,
                    source_reference=row.get("source_reference") or None,
                    historical_verification_status=(
                        row.get("historical_verification_status") or None
                    ),
                    import_verification_status=status,
                    verified_at=verified_at if independently_verified else None,
                ),
                db_path,
            )
            report.imported += 1
    return report


def _validate_row(row: dict[str, str]) -> list[str]:
    errors = [
        f"Missing required value: {field}"
        for field in sorted(REQUIRED_HEADERS)
        if not row.get(field)
    ]
    instrument = row.get("instrument_type", "").lower()
    allowed_instruments = {item.value for item in FundingInstrument}
    if instrument and instrument not in allowed_instruments:
        errors.append(f"Unsupported instrument_type: {row['instrument_type']}")

    official_url = row.get("official_url", "")
    if official_url:
        parsed = urlparse(official_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            errors.append("official_url must be an absolute HTTP or HTTPS URL")

    independently_verified = row.get("independently_verified", "").lower()
    if independently_verified not in TRUE_VALUES | FALSE_VALUES:
        errors.append("independently_verified must be true/false, yes/no, or 1/0")
    if independently_verified in TRUE_VALUES:
        verified_at = row.get("verified_at", "")
        if not verified_at:
            errors.append("verified_at is required when independently_verified is true")
        elif not _is_iso_date_or_datetime(verified_at):
            errors.append("verified_at must be an ISO date or datetime")
    return errors


def _is_iso_date_or_datetime(value: str) -> bool:
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
            return True
        except ValueError:
            return False


def _scheme_exists(scheme: FundingScheme, db_path: DatabasePath) -> bool:
    connection = connect(db_path)
    try:
        return connection.execute(
            """SELECT 1 FROM funding_schemes
               WHERE agency=? AND name=? AND instrument_type=?""",
            (scheme.agency, scheme.name, str(scheme.instrument_type)),
        ).fetchone() is not None
    finally:
        connection.close()
