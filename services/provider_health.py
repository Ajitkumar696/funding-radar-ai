
"""Persistent, fail-closed provider retry scheduling.

Uses the shared SQLite/PostgreSQL database adapter.
"""
import re
from contextlib import closing
from datetime import datetime, timedelta, timezone

from storage.database import connect


def _now():
    return datetime.now(timezone.utc)


def _iso(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def initialize_provider_health(db_path):
    with closing(connect(db_path)) as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS provider_health (
                provider_id TEXT PRIMARY KEY,
                origin TEXT,
                failure_class TEXT NOT NULL,
                last_error TEXT NOT NULL,
                failed_at TEXT NOT NULL,
                retry_after TEXT NOT NULL,
                consecutive_failures INTEGER NOT NULL DEFAULT 1
            )
        """)
        con.execute("""
            CREATE INDEX IF NOT EXISTS idx_provider_health_retry
            ON provider_health(retry_after)
        """)
        con.commit()


def classify_failure(error):
    message = str(error).casefold()

    if "robots_unexpected_http_status:403" in message or "http_status=403" in message:
        return "robots_403", 24
    if "robots_unexpected_http_status:429" in message or "http_status=429" in message:
        return "robots_429", 24
    if re.search(r"robots_unexpected_http_status:5\d\d", message):
        return "robots_server_error", 2
    if "sslerror" in message or "ssl:" in message or "certificate" in message:
        return "tls_failure", 6
    if "readtimeout" in message or "connecttimeout" in message or "timed out" in message:
        return "connection_timeout", 1
    if "robots_malformed_content" in message:
        return "robots_policy_unknown", 2
    if "preflight_blocked" in message or "robots_connection_failure" in message:
        return "robots_policy_unknown", 2

    return None


def active_cooldown(db_path, provider_id):
    now = _iso(_now())
    with closing(connect(db_path)) as con:
        row = con.execute("""
            SELECT provider_id, failure_class, last_error, failed_at,
                   retry_after, consecutive_failures
            FROM provider_health
            WHERE provider_id=? AND retry_after>?
        """, (provider_id, now)).fetchone()
        return dict(row) if row else None


def record_provider_failure(db_path, provider_id, origin, error):
    classified = classify_failure(error)
    if not classified:
        return False

    failure_class, base_hours = classified
    now = _now()
    now_text = _iso(now)

    with closing(connect(db_path)) as con:
        # Lock the existing provider row on PostgreSQL to avoid concurrent
        # failures overwriting each other's backoff count.
        from storage.database import PostgresConnection

        if isinstance(con, PostgresConnection):
            con.execute("BEGIN")
            row = con.execute("""
                SELECT consecutive_failures
                FROM provider_health
                WHERE provider_id=?
                FOR UPDATE
            """, (provider_id,)).fetchone()
        else:
            row = con.execute("""
                SELECT consecutive_failures
                FROM provider_health
                WHERE provider_id=?
            """, (provider_id,)).fetchone()

        count = (int(row["consecutive_failures"] if isinstance(row, dict)
                     else row[0]) if row else 0) + 1

        # Bounded exponential backoff; never more than 72 hours.
        hours = min(base_hours * (2 ** min(count - 1, 5)), 72)
        retry_text = _iso(now + timedelta(hours=hours))

        con.execute("""
            INSERT INTO provider_health (
                provider_id, origin, failure_class, last_error,
                failed_at, retry_after, consecutive_failures
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(provider_id) DO UPDATE SET
                origin=excluded.origin,
                failure_class=excluded.failure_class,
                last_error=excluded.last_error,
                failed_at=excluded.failed_at,
                retry_after=excluded.retry_after,
                consecutive_failures=excluded.consecutive_failures
        """, (
            provider_id, origin, failure_class, str(error)[:1000],
            now_text, retry_text, count
        ))
        con.commit()

    return True


def record_provider_success(db_path, provider_id):
    with closing(connect(db_path)) as con:
        con.execute(
            "DELETE FROM provider_health WHERE provider_id=?",
            (provider_id,)
        )
        con.commit()
