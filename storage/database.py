"""SQLite schema and transaction-safe persistence helpers."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional, Union

from models.opportunity import (
    ApplicantProfile,
    EligibilityRule,
    FundingScheme,
    FundingSchemeSource,
    NotificationStatus,
    Opportunity,
)

SCHEMA_VERSION = 3
DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "funding_radar.db"
DatabasePath = Union[str, Path]

SCHEMA = """
CREATE TABLE IF NOT EXISTS funding_schemes (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    agency TEXT NOT NULL,
    instrument_type TEXT NOT NULL CHECK (instrument_type IN
        ('grant', 'fellowship', 'soft_loan', 'equity', 'in_kind')),
    official_url TEXT,
    description TEXT,
    verification_status TEXT NOT NULL DEFAULT 'unverified'
        CHECK (verification_status IN ('unverified', 'verified', 'rejected')),
    verified_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    CHECK ((verification_status = 'verified' AND verified_at IS NOT NULL)
        OR verification_status <> 'verified'),
    UNIQUE (agency, name, instrument_type)
);

CREATE TABLE IF NOT EXISTS opportunities (
    id INTEGER PRIMARY KEY,
    scheme_id INTEGER REFERENCES funding_schemes(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    source_agency TEXT,
    official_source_url TEXT NOT NULL,
    summary TEXT,
    announced_date TEXT,
    deadline TEXT,
    verification_status TEXT NOT NULL DEFAULT 'unverified'
        CHECK (verification_status IN ('unverified', 'verified', 'rejected')),
    verified_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    CHECK ((verification_status = 'verified' AND verified_at IS NOT NULL)
        OR verification_status <> 'verified'),
    UNIQUE (official_source_url)
);

CREATE TABLE IF NOT EXISTS applicant_profiles (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    organization_name TEXT,
    applicant_type TEXT NOT NULL CHECK (applicant_type IN
        ('individual', 'startup', 'msme', 'company', 'academic_institution',
         'research_institution', 'nonprofit', 'government', 'other')),
    stage TEXT CHECK (stage IS NULL OR stage IN
        ('idea', 'pre_seed', 'seed', 'early', 'growth', 'mature', 'not_applicable')),
    trl INTEGER CHECK (trl IS NULL OR trl BETWEEN 1 AND 9),
    state TEXT,
    dpiit_status INTEGER CHECK (dpiit_status IS NULL OR dpiit_status IN (0, 1)),
    previous_funding INTEGER CHECK (previous_funding IS NULL OR previous_funding IN (0, 1)),
    previous_funding_details TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS eligibility_rules (
    id INTEGER PRIMARY KEY,
    opportunity_id INTEGER NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,
    rule_type TEXT NOT NULL CHECK (rule_type IN
        ('requirement', 'restriction', 'preference', 'unknown')),
    condition TEXT NOT NULL,
    condition_status TEXT NOT NULL DEFAULT 'unknown'
        CHECK (condition_status IN ('confirmed', 'unknown')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (opportunity_id, rule_type, condition)
);

CREATE TABLE IF NOT EXISTS eligibility_evidence (
    id INTEGER PRIMARY KEY,
    rule_id INTEGER NOT NULL REFERENCES eligibility_rules(id) ON DELETE CASCADE,
    evidence_text TEXT NOT NULL,
    evidence_url TEXT,
    verification_status TEXT NOT NULL DEFAULT 'unverified'
        CHECK (verification_status IN ('unverified', 'verified', 'rejected')),
    verified_at TEXT,
    CHECK ((verification_status = 'verified' AND verified_at IS NOT NULL)
        OR verification_status <> 'verified'),
    UNIQUE (rule_id, evidence_url, evidence_text)
);

CREATE TABLE IF NOT EXISTS notification_deliveries (
    id INTEGER PRIMARY KEY,
    opportunity_id INTEGER NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,
    channel TEXT NOT NULL,
    recipient TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'sent', 'failed', 'skipped')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    last_attempt_at TEXT,
    delivered_at TEXT,
    error_message TEXT,
    external_message_id TEXT,
    UNIQUE (opportunity_id, channel, recipient),
    CHECK ((status = 'sent' AND delivered_at IS NOT NULL) OR status <> 'sent')
);

-- One aggregate Telegram digest per Asia/Kolkata date. A digest may be retried
-- only after a confirmed failure; expired 'sending' claims are quarantined.
CREATE TABLE IF NOT EXISTS daily_digest_deliveries (
    id INTEGER PRIMARY KEY,
    digest_date TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (status IN ('pending','sending','sent','failed','uncertain')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    attempted_at TEXT,
    delivered_at TEXT,
    lease_until TEXT,
    claim_token TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    error_message TEXT,
    external_message_id TEXT,
    CHECK ((status='sent' AND delivered_at IS NOT NULL) OR status<>'sent')
);

-- UNIQUE(event_id) prevents an event from being included in another digest.
CREATE TABLE IF NOT EXISTS daily_digest_events (
    digest_id INTEGER NOT NULL REFERENCES daily_digest_deliveries(id) ON DELETE CASCADE,
    event_id INTEGER NOT NULL UNIQUE REFERENCES opportunity_events(id) ON DELETE CASCADE,
    section TEXT NOT NULL CHECK (section IN ('new','update')),
    included_at TEXT NOT NULL,
    PRIMARY KEY (digest_id,event_id)
);
CREATE INDEX IF NOT EXISTS idx_daily_digest_events_digest
    ON daily_digest_events(digest_id,event_id);

CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS funding_scheme_sources (
    id INTEGER PRIMARY KEY,
    scheme_id INTEGER NOT NULL REFERENCES funding_schemes(id) ON DELETE CASCADE,
    source_document TEXT NOT NULL,
    source_page TEXT NOT NULL DEFAULT '',
    source_reference TEXT NOT NULL DEFAULT '',
    historical_verification_status TEXT,
    import_verification_status TEXT NOT NULL DEFAULT 'unverified'
        CHECK (import_verification_status IN ('unverified', 'verified', 'rejected')),
    verified_at TEXT,
    CHECK ((import_verification_status = 'verified' AND verified_at IS NOT NULL)
        OR import_verification_status <> 'verified'),
    UNIQUE (scheme_id, source_document, source_page, source_reference)
);

CREATE INDEX IF NOT EXISTS idx_opportunities_deadline ON opportunities(deadline);
CREATE INDEX IF NOT EXISTS idx_opportunities_verification
    ON opportunities(verification_status);
CREATE INDEX IF NOT EXISTS idx_eligibility_opportunity
    ON eligibility_rules(opportunity_id);
CREATE INDEX IF NOT EXISTS idx_notification_status
    ON notification_deliveries(status);
"""


def connect(db_path: DatabasePath = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Open a connection with foreign keys enabled and row-based access."""
    path = str(db_path)
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database(db_path: DatabasePath = DEFAULT_DB_PATH) -> None:
    """Create missing schema objects without replacing existing database data."""
    connection = connect(db_path)
    try:
        # executescript runs DDL atomically here because the script explicitly
        # opens a transaction; the schema version is committed with the tables.
        connection.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
        # Upgrade databases created by Phase 1 before the provenance columns
        # existed. SQLite supports only one ADD COLUMN per ALTER statement.
        existing_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(funding_schemes)")
        }
        if "verification_status" not in existing_columns:
            connection.execute(
                "ALTER TABLE funding_schemes ADD COLUMN verification_status TEXT "
                "NOT NULL DEFAULT 'unverified' CHECK (verification_status IN "
                "('unverified', 'verified', 'rejected'))"
            )
        if "verified_at" not in existing_columns:
            connection.execute("ALTER TABLE funding_schemes ADD COLUMN verified_at TEXT")
        connection.execute(
            "INSERT OR IGNORE INTO schema_version(version) VALUES (?)",
            (SCHEMA_VERSION,),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


@contextmanager
def transaction(db_path: DatabasePath = DEFAULT_DB_PATH) -> Iterator[sqlite3.Connection]:
    """Provide an explicit transaction that commits on success and rolls back on error."""
    connection = connect(db_path)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def insert_funding_scheme(scheme: FundingScheme, db_path: DatabasePath = DEFAULT_DB_PATH) -> int:
    with transaction(db_path) as connection:
        connection.execute(
            """INSERT INTO funding_schemes
               (name, agency, instrument_type, official_url, description,
                verification_status, verified_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(agency, name, instrument_type) DO UPDATE SET
                 verification_status=CASE
                   WHEN excluded.verification_status='verified' THEN 'verified'
                   ELSE funding_schemes.verification_status END,
                 verified_at=CASE
                   WHEN excluded.verification_status='verified' THEN excluded.verified_at
                   ELSE funding_schemes.verified_at END""",
            (scheme.name, scheme.agency, str(scheme.instrument_type),
             scheme.official_url, scheme.description, str(scheme.verification_status),
             scheme.verified_at),
        )
        row = connection.execute(
            "SELECT id FROM funding_schemes WHERE agency=? AND name=? AND instrument_type=?",
            (scheme.agency, scheme.name, str(scheme.instrument_type)),
        ).fetchone()
        return int(row["id"])


def insert_funding_scheme_source(
    source: FundingSchemeSource, db_path: DatabasePath = DEFAULT_DB_PATH
) -> int:
    """Insert source provenance once; repeated imports return the existing row."""
    with transaction(db_path) as connection:
        connection.execute(
            """INSERT INTO funding_scheme_sources
               (scheme_id, source_document, source_page, source_reference,
                historical_verification_status, import_verification_status, verified_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(scheme_id, source_document, source_page, source_reference)
               DO UPDATE SET
                 historical_verification_status=excluded.historical_verification_status,
                 import_verification_status=CASE
                   WHEN excluded.import_verification_status='verified' THEN 'verified'
                   ELSE funding_scheme_sources.import_verification_status END,
                 verified_at=CASE
                   WHEN excluded.import_verification_status='verified' THEN excluded.verified_at
                   ELSE funding_scheme_sources.verified_at END""",
            (source.scheme_id, source.source_document, source.source_page or "",
             source.source_reference or "", source.historical_verification_status,
             str(source.import_verification_status), source.verified_at),
        )
        row = connection.execute(
            """SELECT id FROM funding_scheme_sources
               WHERE scheme_id=? AND source_document=? AND source_page=? AND source_reference=?""",
            (source.scheme_id, source.source_document, source.source_page or "",
             source.source_reference or ""),
        ).fetchone()
        return int(row["id"])


def insert_opportunity(opportunity: Opportunity, db_path: DatabasePath = DEFAULT_DB_PATH) -> int:
    with transaction(db_path) as connection:
        connection.execute(
            """INSERT INTO opportunities
               (scheme_id, title, source_agency, official_source_url, summary,
                announced_date, deadline, verification_status, verified_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(official_source_url) DO NOTHING""",
            (opportunity.scheme_id, opportunity.title, opportunity.source_agency,
             opportunity.official_source_url, opportunity.summary,
             opportunity.announced_date, opportunity.deadline,
             str(opportunity.verification_status), opportunity.verified_at),
        )
        row = connection.execute(
            "SELECT id FROM opportunities WHERE official_source_url=?",
            (opportunity.official_source_url,),
        ).fetchone()
        return int(row["id"])


def insert_applicant_profile(profile: ApplicantProfile,
                             db_path: DatabasePath = DEFAULT_DB_PATH) -> int:
    with transaction(db_path) as connection:
        cursor = connection.execute(
            """INSERT INTO applicant_profiles
               (name, organization_name, applicant_type, stage, trl, state,
                dpiit_status, previous_funding, previous_funding_details)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (profile.name, profile.organization_name, profile.applicant_type,
             profile.stage, profile.trl, profile.state,
             _optional_bool(profile.dpiit_status), _optional_bool(profile.previous_funding),
             profile.previous_funding_details),
        )
        return int(cursor.lastrowid)


def insert_eligibility_rule(rule: EligibilityRule,
                            db_path: DatabasePath = DEFAULT_DB_PATH) -> int:
    with transaction(db_path) as connection:
        connection.execute(
            """INSERT OR IGNORE INTO eligibility_rules
               (opportunity_id, rule_type, condition, condition_status)
               VALUES (?, ?, ?, ?)""",
            (rule.opportunity_id, rule.rule_type, rule.condition, rule.condition_status),
        )
        row = connection.execute(
            """SELECT id FROM eligibility_rules
               WHERE opportunity_id=? AND rule_type=? AND condition=?""",
            (rule.opportunity_id, rule.rule_type, rule.condition),
        ).fetchone()
        rule_id = int(row["id"])
        if rule.evidence_text:
            connection.execute(
                """INSERT OR IGNORE INTO eligibility_evidence
                   (rule_id, evidence_text, evidence_url)
                   VALUES (?, ?, ?)""",
                (rule_id, rule.evidence_text, rule.evidence_url),
            )
        return rule_id


def set_notification_status(
    opportunity_id: int,
    channel: str,
    status: NotificationStatus,
    recipient: str = "",
    error_message: Optional[str] = None,
    external_message_id: Optional[str] = None,
    db_path: DatabasePath = DEFAULT_DB_PATH,
) -> None:
    """Upsert delivery state independently from the opportunity record."""
    status_value = str(status)
    with transaction(db_path) as connection:
        connection.execute(
            """INSERT INTO notification_deliveries
               (opportunity_id, channel, recipient, status, attempt_count,
                last_attempt_at, delivered_at, error_message, external_message_id)
               VALUES (?, ?, ?, ?, 1, strftime('%Y-%m-%dT%H:%M:%fZ','now'),
                       CASE WHEN ?='sent' THEN strftime('%Y-%m-%dT%H:%M:%fZ','now') END,
                       ?, ?)
               ON CONFLICT(opportunity_id, channel, recipient) DO UPDATE SET
                 status=excluded.status,
                 attempt_count=notification_deliveries.attempt_count + 1,
                 last_attempt_at=excluded.last_attempt_at,
                 delivered_at=excluded.delivered_at,
                 error_message=excluded.error_message,
                 external_message_id=excluded.external_message_id""",
            (opportunity_id, channel, recipient, status_value, status_value,
             error_message, external_message_id),
        )


def _optional_bool(value: Optional[bool]) -> Optional[int]:
    return None if value is None else int(value)
