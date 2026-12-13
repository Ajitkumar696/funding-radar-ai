import sqlite3

from services.provider_health import (
    initialize_provider_health,
    active_cooldown,
    record_provider_failure,
    record_provider_success,
    classify_failure,
)


def test_initialization_is_idempotent(tmp_path):
    db = tmp_path / "test.db"
    initialize_provider_health(db)
    initialize_provider_health(db)
    with sqlite3.connect(db) as con:
        names = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )]
    assert names.count("provider_health") == 1


def test_ssl_failure_creates_cooldown(tmp_path):
    db = tmp_path / "test.db"
    initialize_provider_health(db)
    assert record_provider_failure(
        db, "IN-NAT-DBT", "https://dbtepromis.nic.in",
        "SSLError: certificate verify failed"
    )
    row = active_cooldown(db, "IN-NAT-DBT")
    assert row is not None
    assert row["failure_class"] == "tls_failure"


def test_403_is_classified(tmp_path):
    assert classify_failure(
        "preflight_blocked: robots_unexpected_http_status:403"
    ) == ("robots_403", 24)


def test_timeout_is_classified(tmp_path):
    assert classify_failure("ReadTimeout: request timed out") == (
        "connection_timeout", 1
    )


def test_unrelated_errors_do_not_create_cooldown(tmp_path):
    db = tmp_path / "test.db"
    initialize_provider_health(db)
    assert not record_provider_failure(
        db, "TEST", None, "ValueError: invalid candidate"
    )
    assert active_cooldown(db, "TEST") is None


def test_success_clears_cooldown(tmp_path):
    db = tmp_path / "test.db"
    initialize_provider_health(db)
    record_provider_failure(
        db, "IN-NAT-ICAR", "https://icar.org.in",
        "robots_unexpected_http_status:403"
    )
    assert active_cooldown(db, "IN-NAT-ICAR") is not None
    record_provider_success(db, "IN-NAT-ICAR")
    assert active_cooldown(db, "IN-NAT-ICAR") is None


def test_repeated_failures_increase_backoff(tmp_path):
    db = tmp_path / "test.db"
    initialize_provider_health(db)
    error = "ReadTimeout: request timed out"
    record_provider_failure(db, "TEST", None, error)
    with sqlite3.connect(db) as con:
        first = con.execute(
            "SELECT retry_after, consecutive_failures FROM provider_health "
            "WHERE provider_id='TEST'"
        ).fetchone()
    record_provider_failure(db, "TEST", None, error)
    with sqlite3.connect(db) as con:
        second = con.execute(
            "SELECT retry_after, consecutive_failures FROM provider_health "
            "WHERE provider_id='TEST'"
        ).fetchone()
    assert second[1] == first[1] + 1
    assert second[0] > first[0]

def test_robots_server_error_is_classified():
    assert classify_failure(
        "robots_unexpected_http_status:500"
    ) == ("robots_server_error", 2)
    assert classify_failure(
        "robots_unexpected_http_status:502"
    ) == ("robots_server_error", 2)


def test_robots_server_error_creates_cooldown(tmp_path):
    db = tmp_path / "test.db"
    initialize_provider_health(db)
    assert record_provider_failure(
        db, "IN-NAT-DBT", "https://dbtepromis.nic.in",
        "robots_unexpected_http_status:500"
    )
    row = active_cooldown(db, "IN-NAT-DBT")
    assert row is not None
    assert row["failure_class"] == "robots_server_error"

def test_malformed_robots_content_is_classified():
    assert classify_failure("robots_malformed_content") == (
        "robots_policy_unknown", 2
    )


def test_malformed_robots_content_creates_cooldown(tmp_path):
    db = tmp_path / "test.db"
    initialize_provider_health(db)
    assert record_provider_failure(
        db, "IN-MH-MSINS", "https://msins.in",
        "robots_malformed_content"
    )
    row = active_cooldown(db, "IN-MH-MSINS")
    assert row is not None
    assert row["failure_class"] == "robots_policy_unknown"

