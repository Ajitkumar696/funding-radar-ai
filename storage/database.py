
"""SQLite/PostgreSQL schema and transaction-safe persistence helpers.

Backend selection:
- SQLite: default when DATABASE_URL is not configured, or when an explicit
  SQLite path is supplied.
- PostgreSQL: selected when DATABASE_URL is configured and the default
  database path is used, or when a PostgreSQL URL is passed directly.

PostgreSQL driver: pg8000 (pure Python; no SQLAlchemy or psycopg).
"""

from __future__ import annotations

import os
import re
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Optional, Union
from urllib.parse import unquote, urlparse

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


# ---------------------------------------------------------------------------
# SQLite schema.
# ---------------------------------------------------------------------------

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

-- SQLite permits this forward reference. ChangeTracker creates opportunity_events.
-- PostgreSQL initialization temporarily omits this FK and must add it after
-- opportunity_events has been created.


CREATE TABLE IF NOT EXISTS daily_digest_events (
    digest_id INTEGER NOT NULL
        REFERENCES daily_digest_deliveries(id) ON DELETE CASCADE,
    event_id INTEGER NOT NULL
        REFERENCES opportunity_events(id) ON DELETE CASCADE,
    section TEXT NOT NULL CHECK (section IN ('new', 'update')),
    included_at TEXT NOT NULL,
    PRIMARY KEY (digest_id, event_id)
);
CREATE INDEX IF NOT EXISTS idx_daily_digest_events_event
    ON daily_digest_events(event_id);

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
CREATE INDEX IF NOT EXISTS idx_daily_digest_events_event
    ON daily_digest_events(event_id);
"""


# ---------------------------------------------------------------------------
# PostgreSQL schema.
# ---------------------------------------------------------------------------

_POSTGRES_SCHEMA = SCHEMA

# opportunity_events is created by ChangeTracker after this schema.
# PostgreSQL requires referenced tables to exist when a foreign key is added.
_POSTGRES_SCHEMA = _POSTGRES_SCHEMA.replace(
    "REFERENCES opportunity_events(id) ON DELETE CASCADE",
    "",
)

_POSTGRES_SCHEMA = re.sub(
    r"\bINTEGER PRIMARY KEY\b",
    "BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY",
    _POSTGRES_SCHEMA,
)

_POSTGRES_SCHEMA = re.sub(
    r"\bINTEGER\b",
    "BIGINT",
    _POSTGRES_SCHEMA,
)

_POSTGRES_SCHEMA = _POSTGRES_SCHEMA.replace(
    "strftime('%Y-%m-%dT%H:%M:%fZ','now')",
    "CURRENT_TIMESTAMP::text",
)


# ---------------------------------------------------------------------------
# DB-API compatibility layer for pg8000.
# ---------------------------------------------------------------------------

class HybridRow(Mapping):
    """Mapping-style row supporting both named and integer indexing."""

    def __init__(self, names, values):
        self._names = tuple(names)
        self._values = tuple(values)
        self._mapping = dict(zip(self._names, self._values))

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return self._mapping[key]

    def __iter__(self):
        return iter(self._names)

    def __len__(self):
        return len(self._names)

    def keys(self):
        return self._mapping.keys()

    def __repr__(self):
        return repr(self._mapping)


def _qmark_to_format(sql: str) -> str:
    """Translate qmark placeholders without modifying quoted strings."""
    output = []
    index = 0
    quote = None
    in_line_comment = False
    in_block_comment = False

    while index < len(sql):
        char = sql[index]
        next_char = sql[index + 1] if index + 1 < len(sql) else ""

        if in_line_comment:
            output.append(char)
            if char == "\n":
                in_line_comment = False
            index += 1
            continue

        if in_block_comment:
            output.append(char)
            if char == "*" and next_char == "/":
                output.append(next_char)
                index += 2
                in_block_comment = False
            else:
                index += 1
            continue

        if quote:
            output.append(char)
            if char == quote:
                if next_char == quote:
                    output.append(next_char)
                    index += 2
                    continue
                quote = None
            elif char == "\\" and next_char:
                output.append(next_char)
                index += 2
                continue
            index += 1
            continue

        if char in ("'", '"', "`"):
            quote = char
            output.append(char)
        elif char == "-" and next_char == "-":
            output.extend((char, next_char))
            index += 2
            in_line_comment = True
            continue
        elif char == "/" and next_char == "*":
            output.extend((char, next_char))
            index += 2
            in_block_comment = True
            continue
        elif char == "?":
            output.append("%s")
        else:
            output.append(char)

        index += 1

    return "".join(output)


class PostgresCursor:
    def __init__(self, raw_cursor):
        self._cursor = raw_cursor

    @property
    def description(self):
        return self._cursor.description

    @property
    def rowcount(self):
        return self._cursor.rowcount

    @property
    def lastrowid(self):
        return None

    def execute(self, sql, params=()):
        self._cursor.execute(_qmark_to_format(sql), tuple(params or ()))
        return self

    def executemany(self, sql, seq_of_params):
        self._cursor.executemany(
            _qmark_to_format(sql),
            [tuple(params) for params in seq_of_params],
        )
        return self

    def _convert(self, row):
        if row is None:
            return None

        description = self._cursor.description or ()
        names = [
            getattr(column, "name", None) or column[0]
            for column in description
        ]
        return HybridRow(names, row)

    def fetchone(self):
        return self._convert(self._cursor.fetchone())

    def fetchall(self):
        return [self._convert(row) for row in self._cursor.fetchall()]

    def fetchmany(self, size=None):
        rows = (
            self._cursor.fetchmany()
            if size is None
            else self._cursor.fetchmany(size)
        )
        return [self._convert(row) for row in rows]

    def __iter__(self):
        return self

    def __next__(self):
        row = self.fetchone()
        if row is None:
            raise StopIteration
        return row

    def close(self):
        self._cursor.close()


class PostgresConnection:
    """Connection wrapper exposing the SQLite-style execute API."""

    def __init__(self, raw_connection):
        self._connection = raw_connection

    def execute(self, sql, params=()):
        cursor = PostgresCursor(self._connection.cursor())
        return cursor.execute(sql, params)

    def executemany(self, sql, seq_of_params):
        cursor = PostgresCursor(self._connection.cursor())
        return cursor.executemany(sql, seq_of_params)

    def cursor(self):
        return PostgresCursor(self._connection.cursor())

    def executescript(self, script):
        for statement in script.split(";"):
            statement = statement.strip()
            if statement:
                self.execute(statement)

    def commit(self):
        self._connection.commit()

    def rollback(self):
        self._connection.rollback()

    def close(self):
        self._connection.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False


# ---------------------------------------------------------------------------
# Backend selection and connection helpers.
# ---------------------------------------------------------------------------

def is_postgres(db_path: Optional[DatabasePath] = None) -> bool:
    """Return True when this connection should use PostgreSQL."""
    if db_path is not None:
        value = str(db_path)

        if value.startswith(("postgres://", "postgresql://")):
            return True

        try:
            if Path(value).resolve() != DEFAULT_DB_PATH.resolve():
                return False
        except (OSError, ValueError):
            return False

    return bool(os.getenv("DATABASE_URL"))


def _connect_postgres(database_url: str) -> PostgresConnection:
    try:
        import pg8000
    except ImportError as exc:
        raise RuntimeError(
            "PostgreSQL support requires pg8000. Install it with "
            "'.venv\\Scripts\\python.exe -m pip install pg8000==1.31.8'."
        ) from exc

    parsed = urlparse(database_url)

    if parsed.scheme not in ("postgres", "postgresql"):
        raise ValueError("DATABASE_URL must use postgres:// or postgresql://")

    raw = pg8000.connect(
        host=parsed.hostname,
        port=parsed.port or 5432,
        database=unquote(parsed.path.lstrip("/")),
        user=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
        ssl_context=True,
        timeout=30,
    )

    return PostgresConnection(raw)


def connect(db_path: DatabasePath = DEFAULT_DB_PATH):
    """Open SQLite or PostgreSQL."""
    value = str(db_path)

    if is_postgres(db_path):
        database_url = (
            value
            if value.startswith(("postgres://", "postgresql://"))
            else os.getenv("DATABASE_URL")
        )

        if not database_url:
            raise RuntimeError(
                "PostgreSQL selected but DATABASE_URL is empty."
            )

        return _connect_postgres(database_url)

    if value != ":memory:":
        Path(value).parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(value, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def table_exists(connection, table_name: str) -> bool:
    """Portable table-existence check."""
    if isinstance(connection, PostgresConnection):
        row = connection.execute(
            """
            SELECT 1
            FROM information_schema.tables
            WHERE table_schema = current_schema()
              AND table_name = ?
            """,
            (table_name,),
        ).fetchone()
    else:
        row = connection.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type='table' AND name=?
            """,
            (table_name,),
        ).fetchone()

    return row is not None


def get_columns(connection, table_name: str) -> set[str]:
    """Return column names for either database backend."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table_name):
        raise ValueError("Invalid table name")

    if isinstance(connection, PostgresConnection):
        rows = connection.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = ?
            """,
            (table_name,),
        ).fetchall()

        return {row["column_name"] for row in rows}

    # SQLite PRAGMA table_info rows are tuples:
    # (cid, name, type, notnull, dflt_value, pk).
    return {
        row[1]
        for row in connection.execute(
            f"PRAGMA table_info({table_name})"
        ).fetchall()
    }


# ---------------------------------------------------------------------------
# Schema initialization.
# ---------------------------------------------------------------------------

def initialize_database(db_path: DatabasePath = DEFAULT_DB_PATH) -> None:
    """Create missing schema objects without replacing existing data."""
    connection = connect(db_path)
    postgres = isinstance(connection, PostgresConnection)

    try:
        if postgres:
            connection.execute("BEGIN")
            connection.executescript(_POSTGRES_SCHEMA)
        else:
            connection.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)

        existing_columns = get_columns(connection, "funding_schemes")

        if "verification_status" not in existing_columns:
            connection.execute(
                """
                ALTER TABLE funding_schemes
                ADD COLUMN verification_status TEXT NOT NULL DEFAULT 'unverified'
                CHECK (verification_status IN ('unverified', 'verified', 'rejected'))
                """
            )

        if "verified_at" not in existing_columns:
            connection.execute(
                "ALTER TABLE funding_schemes ADD COLUMN verified_at TEXT"
            )

        if postgres:
            connection.execute(
                """
                INSERT INTO schema_version(version)
                VALUES (?)
                ON CONFLICT(version) DO NOTHING
                """,
                (SCHEMA_VERSION,),
            )
        else:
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
def transaction(
    db_path: DatabasePath = DEFAULT_DB_PATH,
) -> Iterator[object]:
    """Commit on success and roll back on error."""
    connection = connect(db_path)

    try:
        if isinstance(connection, PostgresConnection):
            connection.execute("BEGIN")

            try:
                yield connection
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        else:
            with connection:
                yield connection

    finally:
        connection.close()


# ---------------------------------------------------------------------------
# Existing persistence API.
# ---------------------------------------------------------------------------

def insert_funding_scheme(
    scheme: FundingScheme,
    db_path: DatabasePath = DEFAULT_DB_PATH,
) -> int:
    with transaction(db_path) as connection:
        connection.execute(
            """
            INSERT INTO funding_schemes
               (name, agency, instrument_type, official_url, description,
                verification_status, verified_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(agency, name, instrument_type) DO UPDATE SET
              verification_status=CASE
                WHEN excluded.verification_status='verified' THEN 'verified'
                ELSE funding_schemes.verification_status END,
              verified_at=CASE
                WHEN excluded.verification_status='verified' THEN excluded.verified_at
                ELSE funding_schemes.verified_at END
            """,
            (
                scheme.name,
                scheme.agency,
                str(scheme.instrument_type),
                scheme.official_url,
                scheme.description,
                str(scheme.verification_status),
                scheme.verified_at,
            ),
        )

        row = connection.execute(
            """
            SELECT id FROM funding_schemes
            WHERE agency=? AND name=? AND instrument_type=?
            """,
            (scheme.agency, scheme.name, str(scheme.instrument_type)),
        ).fetchone()

        return int(row["id"])


def insert_funding_scheme_source(
    source: FundingSchemeSource,
    db_path: DatabasePath = DEFAULT_DB_PATH,
) -> int:
    """Insert source provenance once; repeated imports return the existing row."""
    with transaction(db_path) as connection:
        connection.execute(
            """
            INSERT INTO funding_scheme_sources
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
                ELSE funding_scheme_sources.verified_at END
            """,
            (
                source.scheme_id,
                source.source_document,
                source.source_page or "",
                source.source_reference or "",
                source.historical_verification_status,
                str(source.import_verification_status),
                source.verified_at,
            ),
        )

        row = connection.execute(
            """
            SELECT id FROM funding_scheme_sources
            WHERE scheme_id=? AND source_document=? AND source_page=? AND source_reference=?
            """,
            (
                source.scheme_id,
                source.source_document,
                source.source_page or "",
                source.source_reference or "",
            ),
        ).fetchone()

        return int(row["id"])


def insert_opportunity(
    opportunity: Opportunity,
    db_path: DatabasePath = DEFAULT_DB_PATH,
) -> int:
    with transaction(db_path) as connection:
        connection.execute(
            """
            INSERT INTO opportunities
               (scheme_id, title, source_agency, official_source_url, summary,
                announced_date, deadline, verification_status, verified_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(official_source_url) DO NOTHING
            """,
            (
                opportunity.scheme_id,
                opportunity.title,
                opportunity.source_agency,
                opportunity.official_source_url,
                opportunity.summary,
                opportunity.announced_date,
                opportunity.deadline,
                str(opportunity.verification_status),
                opportunity.verified_at,
            ),
        )

        row = connection.execute(
            "SELECT id FROM opportunities WHERE official_source_url=?",
            (opportunity.official_source_url,),
        ).fetchone()

        return int(row["id"])


def insert_applicant_profile(
    profile: ApplicantProfile,
    db_path: DatabasePath = DEFAULT_DB_PATH,
) -> int:
    with transaction(db_path) as connection:
        sql = """
            INSERT INTO applicant_profiles
               (name, organization_name, applicant_type, stage, trl, state,
                dpiit_status, previous_funding, previous_funding_details)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """

        params = (
            profile.name,
            profile.organization_name,
            profile.applicant_type,
            profile.stage,
            profile.trl,
            profile.state,
            _optional_bool(profile.dpiit_status),
            _optional_bool(profile.previous_funding),
            profile.previous_funding_details,
        )

        if isinstance(connection, PostgresConnection):
            row = connection.execute(
                sql + " RETURNING id",
                params,
            ).fetchone()

            return int(row["id"])

        cursor = connection.execute(sql, params)
        return int(cursor.lastrowid)


def insert_eligibility_rule(
    rule: EligibilityRule,
    db_path: DatabasePath = DEFAULT_DB_PATH,
) -> int:
    with transaction(db_path) as connection:
        connection.execute(
            """
            INSERT INTO eligibility_rules
               (opportunity_id, rule_type, condition, condition_status)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(opportunity_id, rule_type, condition) DO NOTHING
            """,
            (
                rule.opportunity_id,
                rule.rule_type,
                rule.condition,
                rule.condition_status,
            ),
        )

        row = connection.execute(
            """
            SELECT id FROM eligibility_rules
            WHERE opportunity_id=? AND rule_type=? AND condition=?
            """,
            (rule.opportunity_id, rule.rule_type, rule.condition),
        ).fetchone()

        rule_id = int(row["id"])

        if rule.evidence_text:
            connection.execute(
                """
                INSERT INTO eligibility_evidence
                   (rule_id, evidence_text, evidence_url)
                VALUES (?, ?, ?)
                ON CONFLICT(rule_id, evidence_url, evidence_text) DO NOTHING
                """,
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
            """
            INSERT INTO notification_deliveries
               (opportunity_id, channel, recipient, status, attempt_count,
                last_attempt_at, delivered_at, error_message, external_message_id)
            VALUES (?, ?, ?, ?, 1, CURRENT_TIMESTAMP,
                    CASE WHEN ?='sent' THEN CURRENT_TIMESTAMP END, ?, ?)
            ON CONFLICT(opportunity_id, channel, recipient) DO UPDATE SET
              status=excluded.status,
              attempt_count=notification_deliveries.attempt_count + 1,
              last_attempt_at=excluded.last_attempt_at,
              delivered_at=excluded.delivered_at,
              error_message=excluded.error_message,
              external_message_id=excluded.external_message_id
            """,
            (
                opportunity_id,
                channel,
                recipient,
                status_value,
                status_value,
                error_message,
                external_message_id,
            ),
        )


def _optional_bool(value: Optional[bool]) -> Optional[int]:
    return None if value is None else int(value)
