"""Submission readiness checks using temporary SQLite and the in-process ASGI client."""
import asyncio
from contextlib import closing
import json

import dashboard.app as dashboard
import main
from services.change_tracker import ChangeTracker
from services.v22_integration import initialize_adapter
from storage.database import connect, initialize_database


def asgi_get(app, path: str):
    """Issue an in-process ASGI GET without TestClient/httpx or a network socket."""
    async def request():
        sent = []
        has_request = False

        async def receive():
            nonlocal has_request
            if not has_request:
                has_request = True
                return {"type": "http.request", "body": b"", "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "GET", "scheme": "http", "path": path,
            "raw_path": path.encode("ascii"), "query_string": b"", "root_path": "",
            "headers": [(b"host", b"testserver")], "server": ("testserver", 80),
            "client": ("testclient", 12345),
        }
        await app(scope, receive, send)
        start = next(message for message in sent if message["type"] == "http.response.start")
        body = b"".join(message.get("body", b"") for message in sent
                        if message["type"] == "http.response.body")
        return start["status"], dict(start.get("headers", [])).get(b"content-type", b""), body
    return asyncio.run(request())


def test_schema_v3_initializes_additively_in_temporary_database(tmp_path):
    db = tmp_path / "migration-check.sqlite3"
    initialize_database(db)
    tracker = ChangeTracker(db)
    with closing(connect(db)) as con:
        initialize_adapter(con)
        version = con.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        tables = {row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
    assert version == 3
    assert {"daily_digest_deliveries", "daily_digest_events",
            "notification_deliveries", "opportunities"}.issubset(tables)
    assert integrity == "ok"


def test_dashboard_starts_and_main_routes_serve_temporary_test_data(tmp_path, monkeypatch):
    db = tmp_path / "dashboard-check.sqlite3"
    runs = tmp_path / "pipeline_runs"
    runs.mkdir()
    monkeypatch.setattr(dashboard, "DB_PATH", str(db))
    monkeypatch.setattr(dashboard, "RUNS_DIR", runs)
    tracker = ChangeTracker(db)
    with closing(connect(db)) as con:
        initialize_adapter(con)
    tracker.apply({
        "title": "Submission fixture opportunity",
        "source_agency": "Fixture provider",
        "official_source_url": "https://fixture.example/call/1",
        "title_evidence": "Submission fixture opportunity",
        "source_provider_id": "fixture-provider",
        "official_detail_url": "https://fixture.example/call/1",
        "record_classification": "individual_opportunity",
        "notification_eligible": False,
        "verification_status": "unverified",
    })
    with closing(connect(db)) as con:
        con.execute("""INSERT INTO fr_call_state
            (opportunity_key,provider,page_kind,status,needs_review)
            VALUES ('https://fixture.example/call/1','fixture-provider',
                    'individual_call','unknown',1)""")
        con.execute("""INSERT INTO fr_review_queue(url,reason,provider)
            VALUES ('https://fixture.example/call/1','fixture_review','fixture-provider')""")
        con.commit()

    # Invoke startup and the actual FastAPI ASGI router against only the temporary DB.
    dashboard.startup()
    health = asgi_get(dashboard.app, "/health")
    monitoring = asgi_get(dashboard.app, "/api/monitoring")
    analytics = asgi_get(dashboard.app, "/api/analytics")
    opportunities = asgi_get(dashboard.app, "/api/opportunities")
    review = asgi_get(dashboard.app, "/api/review-queue")
    windows = asgi_get(dashboard.app, "/api/estimated-windows")
    events = asgi_get(dashboard.app, "/api/events")
    home = asgi_get(dashboard.app, "/")
    assert health[0] == 200 and json.loads(health[2])["status"] == "ok"
    assert monitoring[0] == 200 and "pipeline_status" in json.loads(monitoring[2])
    assert analytics[0] == 200 and json.loads(analytics[2])["total_opportunities"] == 1
    assert opportunities[0] == 200
    assert json.loads(opportunities[2])[0]["title"] == "Submission fixture opportunity"
    assert review[0] == 200 and json.loads(review[2])[0]["reason"] == "fixture_review"
    assert windows[0] == 200 and isinstance(json.loads(windows[2]), list)
    assert events[0] == 200 and json.loads(events[2])[0]["event_type"] == "new_opportunity"
    assert home[0] == 200 and b"Funding Radar AI" in home[2]


def test_environment_path_and_groq_retry_validation(monkeypatch, tmp_path):
    selected_db = tmp_path / "configured.sqlite3"
    monkeypatch.setenv("FUNDING_RADAR_DB", str(selected_db))
    assert main._configured_database_path() == selected_db

    monkeypatch.setenv("FUNDING_RADAR_GROQ_MAX_RETRIES", "3")
    assert main._groq_retry_count() == 3
    for invalid in ("three", "-1", "6"):
        monkeypatch.setenv("FUNDING_RADAR_GROQ_MAX_RETRIES", invalid)
        try:
            main._groq_retry_count()
        except ValueError as exc:
            assert "FUNDING_RADAR_GROQ_MAX_RETRIES" in str(exc)
        else:
            raise AssertionError("invalid retry configuration was accepted")


def test_missing_groq_key_fails_before_database_or_provider_discovery(monkeypatch, tmp_path):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("FUNDING_RADAR_GROQ_MAX_RETRIES", "2")
    monkeypatch.setattr(main, "registered_providers",
                        lambda: (_ for _ in ()).throw(AssertionError("discovery must not run")))
    db = tmp_path / "must-not-be-created.sqlite3"
    try:
        main._run_pipeline(db_path=db)
    except RuntimeError as exc:
        assert str(exc) == "GROQ_API_KEY is required before pipeline discovery can start"
    else:
        raise AssertionError("pipeline accepted missing Groq configuration")
    assert not db.exists()
