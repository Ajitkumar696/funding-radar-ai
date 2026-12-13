"""Focused offline coverage for the existing dashboard's V2.2 views."""
from contextlib import closing

import dashboard.app as dashboard
from radar_patch import migrate
from services.change_tracker import ChangeTracker
from storage.database import connect


def setup_db(path):
    tracker = ChangeTracker(path)
    with closing(connect(path)) as con:
        migrate.apply(con)
        con.execute("""INSERT INTO fr_programme
            (id,name,typical_open_months,portal_url,verification_status)
            VALUES ('verified-programme','Verified programme','2,8','https://agency.test/programmes','verified')""")
        con.execute("""INSERT INTO fr_call_state
            (opportunity_key,provider,programme_id,page_kind,status,needs_review)
            VALUES ('https://agency.test/call/1','fixture','verified-programme','individual_call','open',0)""")
        con.execute("""INSERT INTO fr_evidence(opportunity_key,field,value,quote)
            VALUES ('https://agency.test/call/1','deadline','2027-01-15','Deadline: 15 January 2027')""")
        con.execute("""INSERT INTO fr_evidence(opportunity_key,field,value,quote)
            VALUES ('https://agency.test/call/1','application_url','https://agency.test/apply','Apply on the official portal')""")
        con.execute("""INSERT INTO fr_review_queue(url,reason,provider)
            VALUES ('https://agency.test/call/1','manual_check','fixture')""")
        con.commit()
    tracker.apply({
        "title": "Verified Call", "source_agency": "Fixture agency",
        "official_source_url": "https://agency.test/call/1",
        "title_evidence": "Verified Call title shown", "status": "open",
        "status_evidence": "Applications are open", "source_provider_id": "fixture",
        "record_classification": "individual_opportunity", "notification_eligible": True,
        "funding_amount": "up to Rs 10 lakh", "funding_amount_evidence": "Funding up to Rs 10 lakh",
    })
    with closing(connect(path)) as con:
        con.execute("UPDATE opportunities SET verification_status='verified',verified_at=CURRENT_TIMESTAMP")
        con.commit()


def with_db(monkeypatch, path):
    monkeypatch.setattr(dashboard, "DB_PATH", str(path))


def test_dashboard_api_includes_review_evidence_and_separates_verified_calls(tmp_path, monkeypatch):
    path = tmp_path / "dashboard.sqlite3"
    setup_db(path)
    with_db(monkeypatch, path)

    rows = dashboard.opportunities(None, None, 100)
    assert len(rows) == 1
    assert rows[0]["is_verified_funding_call"] is True
    assert rows[0]["record_classification"] == "individual_opportunity"
    assert any(item["field"] == "deadline" and item["quote"] == "Deadline: 15 January 2027"
               for item in rows[0]["evidence"])
    assert rows[0]["application_url"] == "https://agency.test/apply"
    assert rows[0]["funding_amount"] == "up to Rs 10 lakh"
    queue = dashboard.review_queue(100)
    assert queue[0]["reason"] == "manual_check"
    assert queue[0]["title"] == "Verified Call"
    assert queue[0]["needs_review"] is True


def test_missing_or_ambiguous_mapping_not_shown_as_verified_or_eligible(tmp_path, monkeypatch):
    path = tmp_path / "dashboard.sqlite3"
    setup_db(path)
    with closing(connect(path)) as con:
        con.execute("UPDATE fr_call_state SET programme_id=NULL,needs_review=1")
        con.execute("UPDATE opportunity_registry_metadata SET notification_eligible=1")
        con.commit()
    with_db(monkeypatch, path)
    row = dashboard.opportunities(None, None, 100)[0]
    assert row["notification_eligible"] == 1
    assert row["is_verified_funding_call"] is False


def test_estimated_windows_are_separate_and_labelled(tmp_path, monkeypatch):
    path = tmp_path / "dashboard.sqlite3"
    setup_db(path)
    with closing(connect(path)) as con:
        con.execute("""INSERT INTO fr_programme
            (id,name,typical_open_months,portal_url,verification_status)
            VALUES ('future-programme','Future programme','2,8','https://agency.test/future','verified')""")
        con.commit()
    with_db(monkeypatch, path)
    windows = dashboard.estimated_windows()
    assert windows
    assert windows[0]["kind"] == "estimate"
    assert "unconfirmed" in windows[0]["label"].lower()
    html = dashboard.dashboard()
    assert "Estimated, unconfirmed funding windows" in html


def test_dashboard_v22_empty_states(tmp_path, monkeypatch):
    path = tmp_path / "empty.sqlite3"
    ChangeTracker(path)
    with closing(connect(path)) as con:
        migrate.apply(con)
    with_db(monkeypatch, path)
    assert dashboard.opportunities(None, None, 100) == []
    assert dashboard.review_queue(100) == []
    assert dashboard.estimated_windows() == []
    html = dashboard.dashboard()
    for label in ("No verified individual funding calls.", "No opportunities require manual review.",
                  "No estimated windows available."):
        assert label in html


def test_monitoring_reports_uncertain_delivery_counts_and_run_diagnostics(tmp_path, monkeypatch):
    path = tmp_path / "monitor.sqlite3"
    setup_db(path)
    with_db(monkeypatch, path)
    import json
    run_dir = tmp_path / "data" / "pipeline_runs"
    run_dir.mkdir(parents=True)
    (run_dir / "run-a.json").write_text(json.dumps({"run_id":"run-a","started_at":"2026-12-09T10:00:00Z","outcome":"completed","counts":{"providers":{"P":{"failed":1}}}}), encoding="utf-8")
    (run_dir / "run-a-diagnostics.json").write_text(json.dumps({"failed":[
        {"stage":"validation", "database_path":"C:\\Users\\LocalUser\\private.db",
         "api_key":"fixture-secret"}]}), encoding="utf-8")
    with closing(connect(path)) as con:
        con.execute("INSERT INTO notification_deliveries(opportunity_id,channel,recipient,status,error_message) SELECT id,'telegram','event:x','failed','UNCERTAIN_DELIVERY: timeout' FROM opportunities")
        con.commit()
    # Monitoring reads run artifacts from the project data directory; redirect it in the test.
    monkeypatch.setattr(dashboard, "RUNS_DIR", run_dir, raising=False)
    result = dashboard.pipeline_monitoring()
    assert result["notification_deliveries"]["uncertain"] == 1
    assert "C:\\Users\\LocalUser" not in str(result["run_diagnostics"])
    assert "fixture-secret" not in str(result["run_diagnostics"])
    assert result["run_diagnostics"]["failed"][0]["api_key"] == "[redacted]"
