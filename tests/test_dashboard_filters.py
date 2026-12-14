"""Read-only combined opportunity search and filter regression tests."""
import hashlib
import json
from contextlib import closing
from datetime import date, datetime, timedelta

import pytest
from fastapi import Response

import dashboard.app as dashboard
from radar_patch.migrate import apply as apply_adapter
from services.change_tracker import ChangeTracker
from storage.database import connect


def setup_filter_db(path, monkeypatch):
    tracker = ChangeTracker(path)
    with closing(connect(path)) as con:
        apply_adapter(con)
        con.execute("INSERT INTO fr_programme(id,name,verification_status) VALUES(?,?,?)",
                    ("program-verified", "Verified fixture programme", "verified"))
        con.commit()
    today = date.today()
    records = [
        {"title": "Aurora Research Grant", "source_agency": "North Science Council",
         "summary": "Climate research funding for universities.", "url": "https://filter.example/aurora",
         "category": "grants", "verification_status": "verified", "eligible": 1,
         "classification": "individual_opportunity", "status": "open",
         "deadline": (today + timedelta(days=15)).isoformat(), "page_kind": "individual_call",
         "programme": "program-verified", "needs_review": 0},
        {"title": "Meadow Fellowship", "source_agency": "Arts Research Trust",
         "summary": "Fellowship for early career researchers.", "url": "https://filter.example/meadow",
         "category": "fellowships", "verification_status": "unverified", "eligible": 0,
         "classification": "individual_opportunity", "status": "closed",
         "deadline": (today - timedelta(days=4)).isoformat(), "page_kind": "individual_call",
         "programme": None, "needs_review": 1},
        {"title": "Startup Programme Guide", "source_agency": "North Science Council",
         "summary": "Programme information for innovation grants.", "url": "https://filter.example/programme",
         "category": "startup_funding", "verification_status": "verified", "eligible": 1,
         "classification": "programme_page", "status": "unknown", "deadline": None,
         "page_kind": "programme_page", "programme": None, "needs_review": 1},
        {"title": "Agency Home", "source_agency": "North Science Council",
         "summary": "Funding organization home page.", "url": "https://filter.example/home",
         "category": "grants", "verification_status": "unverified", "eligible": 0,
         "classification": "homepage", "status": "unknown", "deadline": None,
         "page_kind": "homepage", "programme": None, "needs_review": 1},
    ]
    for item in records:
        tracker.apply({
            "title": item["title"], "source_agency": item["source_agency"],
            "official_source_url": item["url"], "summary": item["summary"],
            "title_evidence": item["title"], "summary_evidence": item["summary"],
            "deadline": item["deadline"],
            "date_evidence": f"Deadline {item['deadline']}" if item["deadline"] else None,
            "status": item["status"], "status_evidence": item["status"] if item["status"] != "unknown" else None,
            "source_provider_id": "fixture-provider", "official_detail_url": item["url"],
            "record_classification": item["classification"],
            "notification_eligible": item["eligible"], "funding_types": [item["category"]],
            "verification_status": item["verification_status"],
            "verified_at": "2027-01-01T00:00:00+00:00" if item["verification_status"] == "verified" else None,
        })
        with closing(connect(path)) as con:
            con.execute("""INSERT INTO fr_call_state
                (opportunity_key,provider,programme_id,page_kind,status,needs_review)
                VALUES (?,?,?,?,?,?)""", (item["url"], "fixture-provider", item["programme"],
                                          item["page_kind"], item["status"], item["needs_review"]))
            con.commit()
    monkeypatch.setattr(dashboard, "DB_PATH", str(path))
    return records


def query(**filters):
    response = Response()
    args = {"status": None, "agency": None, "limit": 500, "response": response}
    args.update(filters)
    rows = dashboard.opportunities(**args)
    return rows, int(response.headers.get("X-Total-Count", len(rows)))


@pytest.mark.parametrize(("term", "expected"), [
    ("Aurora", {"Aurora Research Grant"}),
    ("North Science", {"Aurora Research Grant", "Startup Programme Guide", "Agency Home"}),
    ("Climate research", {"Aurora Research Grant"}),
])
def test_search_title_organization_and_summary(tmp_path, monkeypatch, term, expected):
    setup_filter_db(tmp_path / "filter.sqlite3", monkeypatch)
    rows, count = query(search=term)
    assert {row["title"] for row in rows} == expected
    assert count == len(expected)


def test_category_options_are_database_values_and_category_filter_works(tmp_path, monkeypatch):
    setup_filter_db(tmp_path / "filter.sqlite3", monkeypatch)
    options = dashboard.opportunity_filter_options()
    assert set(options["categories"]) == {"grants", "fellowships", "startup_funding"}
    rows, count = query(category="fellowships")
    assert [row["title"] for row in rows] == ["Meadow Fellowship"]
    assert count == 1


@pytest.mark.parametrize(("status", "expected"), [
    ("open", {"Aurora Research Grant"}),
    ("closed", {"Meadow Fellowship"}),
    ("unknown", {"Startup Programme Guide", "Agency Home"}),
])
def test_status_filter(tmp_path, monkeypatch, status, expected):
    setup_filter_db(tmp_path / "filter.sqlite3", monkeypatch)
    rows, _ = query(status=status)
    assert {row["title"] for row in rows} == expected


@pytest.mark.parametrize(("verification", "expected"), [
    ("verified", {"Aurora Research Grant"}),
    ("unverified", {"Meadow Fellowship", "Startup Programme Guide", "Agency Home"}),
])
def test_verification_filter_never_promotes_non_call_pages(tmp_path, monkeypatch, verification, expected):
    setup_filter_db(tmp_path / "filter.sqlite3", monkeypatch)
    rows, _ = query(verification=verification)
    assert {row["title"] for row in rows} == expected
    assert all(row["is_verified_funding_call"] for row in rows) if verification == "verified" else True


@pytest.mark.parametrize(("deadline", "expected"), [
    ("upcoming", {"Aurora Research Grant"}),
    ("expired", {"Meadow Fellowship"}),
    ("no_deadline", {"Startup Programme Guide", "Agency Home"}),
])
def test_deadline_filter_respects_today_and_null_deadlines(tmp_path, monkeypatch, deadline, expected):
    setup_filter_db(tmp_path / "filter.sqlite3", monkeypatch)
    rows, _ = query(deadline=deadline)
    assert {row["title"] for row in rows} == expected


def test_available_only_excludes_expired_unknown_and_non_call_records(tmp_path, monkeypatch):
    setup_filter_db(tmp_path / "filter.sqlite3", monkeypatch)
    with closing(connect(dashboard.DB_PATH)) as con:
        con.execute("""
            UPDATE opportunity_registry_metadata
            SET status_evidence_url = official_detail_url
            WHERE opportunity_id = (
                SELECT id FROM opportunities WHERE title='Aurora Research Grant'
            )
        """)
        con.commit()
    rows, count = query(available_only=True)
    assert {row["title"] for row in rows} == {"Aurora Research Grant"}
    assert count == 1


def test_verified_individual_call_without_parent_programme_can_pass(tmp_path, monkeypatch):
    setup_filter_db(tmp_path / "filter.sqlite3", monkeypatch)
    with closing(connect(dashboard.DB_PATH)) as con:
        con.execute("""
            UPDATE fr_call_state
            SET programme_id=NULL, needs_review=0
            WHERE opportunity_key='https://filter.example/aurora'
        """)
        con.commit()
    rows, _ = query(verification="verified")
    assert {row["title"] for row in rows} == {"Aurora Research Grant"}


def test_combined_filters_intersect_results(tmp_path, monkeypatch):
    setup_filter_db(tmp_path / "filter.sqlite3", monkeypatch)
    rows, count = query(search="research", category="grants", status="open",
                        verification="verified", classification="individual_opportunity",
                        deadline="upcoming")
    assert [row["title"] for row in rows] == ["Aurora Research Grant"]
    assert count == 1


def test_empty_results_and_clear_filters_controls(tmp_path, monkeypatch):
    setup_filter_db(tmp_path / "filter.sqlite3", monkeypatch)
    rows, count = query(search="nothing matches this")
    assert rows == [] and count == 0
    html = dashboard.dashboard()
    assert "Clear filters" in html and "clearFilters()" in html
    all_rows, total = query()
    assert total == 4 and len(all_rows) == 4


def test_analytics_uses_database_counts_and_existing_eligibility_gates(tmp_path, monkeypatch):
    setup_filter_db(tmp_path / "filter.sqlite3", monkeypatch)
    result = dashboard.analytics()
    assert result["total_opportunities"] == 4
    assert result["verified_calls"] == 1
    assert result["open_opportunities"] == 1
    assert result["review_items"] == 3
    assert result["categories"] == {"fellowships": 1, "grants": 2, "startup_funding": 1}
    assert result["providers"]["fixture-provider"] == 4
    assert len(result["providers"]) >= 16
    assert all(
        count == 0
        for provider, count in result["providers"].items()
        if provider != "fixture-provider"
    )
    assert result["deadlines"] == {"upcoming": 1, "expired": 1, "no_deadline": 2, "unknown": 0}


def test_professional_dashboard_has_accessible_responsive_data_views(tmp_path, monkeypatch):
    setup_filter_db(tmp_path / "filter.sqlite3", monkeypatch)
    html = dashboard.dashboard()
    for marker in (
        'aria-label="Dashboard navigation"', 'aria-labelledby="overview-title"',
        "<table>", "Verification status", "Clear filters", "safeHref(value)",
        "@media(max-width:760px)", "Opportunity records by provider", "Pipeline execution",
        "No verified individual funding calls.", "No opportunities require manual review.",
        "No estimated windows available.",
    ):
        assert marker in html
    assert "C:\\Users\\" not in html and "funding_radar.db" not in html


def test_search_and_filter_requests_do_not_modify_database_rows(tmp_path, monkeypatch):
    db = tmp_path / "filter.sqlite3"
    setup_filter_db(db, monkeypatch)

    def snapshot():
        with closing(connect(db)) as con:
            data = {}
            for table in ("opportunities", "opportunity_registry_metadata", "opportunity_state",
                          "opportunity_events", "fr_call_state", "fr_evidence"):
                data[table] = [tuple(row) for row in con.execute(f'SELECT * FROM "{table}" ORDER BY rowid')]
            return hashlib.sha256(json.dumps(data, default=str, sort_keys=True).encode()).hexdigest()

    before = snapshot()
    query(search="North", category="grants", verification="verified", deadline="upcoming")
    dashboard.opportunity_filter_options()
    assert snapshot() == before

@pytest.mark.parametrize(("retry_after", "now", "expected"), [
    ("2026-12-15T06:56:02Z", "2026-12-14T09:54:15+00:00", "cooldown"),
    ("2026-12-14T06:32:00Z", "2026-12-14T09:54:15+00:00", "retry due"),
    ("2026-12-14T09:54:15Z", "2026-12-14T09:54:15+00:00", "retry due"),
    ("invalid-date", "2026-12-14T09:54:15+00:00", "retry time unavailable"),
    (None, "2026-12-14T09:54:15+00:00", "retry time unavailable"),
])
def test_provider_health_status_classifies_retry_time(retry_after, now, expected):
    health = {"retry_after": retry_after}
    current = datetime.fromisoformat(now)
    assert dashboard._provider_health_status(health, current) == expected


def test_provider_health_status_handles_missing_health():
    assert dashboard._provider_health_status(None) == "no recorded failure"


def test_provider_health_status_treats_naive_timestamps_as_utc():
    health = {"retry_after": "2026-12-15T06:56:02"}
    current = datetime(2026, 12, 14, 9, 54, 15)
    assert dashboard._provider_health_status(health, current) == "cooldown"

