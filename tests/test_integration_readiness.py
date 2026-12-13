"""Offline Phase 2–7 integration regression tests."""
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import dashboard.app as dashboard
from main import deliver_pending_notifications, persist_records, write_diagnostics
from notifications.telegram_notifier import TelegramNotifier
from scrapers.funding_scraper import FundingScraper
from services.change_tracker import ChangeTracker
from storage.database import connect, set_notification_status
from models.opportunity import NotificationStatus


class FakeResponse:
    def __init__(self, text="", payload=None, url="", status=200):
        self.text = text
        self.payload = payload
        self.url = url
        self.status_code = status
        self.ok = status < 400
        self.headers = {"Content-Type": "text/html"}

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self.payload


class FixtureSession:
    def __init__(self, routes):
        self.routes = routes
        self.headers = {}

    def get(self, url, **kwargs):
        return self.routes[url]


class MockTelegramSession:
    def __init__(self):
        self.messages = []

    def post(self, url, data, timeout):
        self.messages.append(data["text"])
        return FakeTelegramResponse()


class FakeTelegramResponse:
    def raise_for_status(self):
        return None

    def json(self):
        return {"ok": True, "result": {"message_id": 123}}


class IntegrationReadinessTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.sqlite3"
        self.tracker = ChangeTracker(self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def record(self, **changes):
        record = {
            "title": "Research Grant Call",
            "source_agency": "Test agency",
            "official_source_url": "https://agency.test/call/1",
            "summary": "Applications are invited for a grant.",
            "title_evidence": "Research Grant Call",
            "summary_evidence": "Applications are invited for a grant.",
            "announced_date": None,
            "deadline": "2027-01-15",
            "date_evidence": "Deadline: 15 January 2027",
            "status": "open",
            "status_evidence": "Applications are open",
        }
        record.update(changes)
        return record

    def opportunity_row(self):
        with closing(connect(self.db_path)) as con:
            return con.execute("SELECT * FROM opportunities").fetchone()

    def make_verified_notifiable(self, status="open"):
        from radar_patch.migrate import apply as apply_v22
        from services.change_tracker import ChangeTracker
        with closing(connect(self.db_path)) as con:
            apply_v22(con)
            con.execute("INSERT INTO fr_programme(id,name,verification_status) VALUES('test-programme','Test programme','verified')")
            con.execute("""INSERT INTO fr_call_state
                (opportunity_key,provider,programme_id,page_kind,status,needs_review)
                VALUES('https://agency.test/call/1','IN-NAT-BIRAC','test-programme','individual_call',?,0)""", (status,))
            con.execute("UPDATE opportunities SET verification_status='verified',verified_at=CURRENT_TIMESTAMP")
            con.execute("""INSERT INTO opportunity_registry_metadata
                (opportunity_id,source_provider_id,official_detail_url,discovered_at,record_classification,notification_eligible)
                SELECT id,'IN-NAT-BIRAC',official_source_url,CURRENT_TIMESTAMP,'individual_opportunity',1 FROM opportunities""")
            con.commit()

    def test_existing_deadline_change_is_evidenced_and_tracked(self):
        self.tracker.apply(self.record())
        result = self.tracker.apply(self.record(
            deadline="2027-02-15", date_evidence="Extended deadline: 15 February 2027",
            status="unknown", status_evidence=None,
        ))
        self.assertTrue(result["updated"])
        self.assertEqual([event["type"] for event in result["events"]], ["deadline_changed"])
        self.assertEqual(self.opportunity_row()["deadline"], "2027-02-15")

    def test_existing_closure_and_withdrawal_are_tracked(self):
        self.tracker.apply(self.record())
        closed = self.tracker.apply(self.record(status="closed", status_evidence="The call is closed"))
        withdrawn = self.tracker.apply(self.record(status="withdrawn", status_evidence="Call withdrawn"))
        self.assertEqual([event["type"] for event in closed["events"]], ["status_changed"])
        self.assertEqual([event["type"] for event in withdrawn["events"]], ["status_changed"])
        with closing(connect(self.db_path)) as con:
            status = con.execute("SELECT status FROM opportunity_state").fetchone()[0]
        self.assertEqual(status, "withdrawn")

    def test_missing_evidence_preserves_previous_values_and_state(self):
        self.tracker.apply(self.record())
        self.tracker.apply(self.record(
            title="Unsubstantiated new title", title_evidence=None,
            summary="Unsubstantiated summary", summary_evidence=None,
            deadline="2027-03-01", date_evidence=None,
            status="closed", status_evidence=None,
        ))
        row = self.opportunity_row()
        with closing(connect(self.db_path)) as con:
            state = con.execute("SELECT status FROM opportunity_state").fetchone()[0]
        self.assertEqual(row["title"], "Research Grant Call")
        self.assertEqual(row["summary"], "Applications are invited for a grant.")
        self.assertEqual(row["deadline"], "2027-01-15")
        self.assertEqual(state, "open")

    def test_new_record_initial_status_creates_one_event_and_one_notification(self):
        self.tracker.apply(self.record())
        self.make_verified_notifiable()
        events = self.tracker.pending_events()
        self.assertEqual([event["event_type"] for event in events], ["new_opportunity"])
        session = MockTelegramSession()
        notifier = TelegramNotifier(token="mock", chat_id="mock", db_path=self.db_path, session=session)
        count, failures = deliver_pending_notifications(self.tracker, notifier)
        self.assertEqual((count, failures), (1, []))
        self.assertEqual(len(session.messages), 1)

    def test_uncertain_telegram_delivery_is_quarantined_from_automatic_resend(self):
        import requests
        self.tracker.apply(self.record())
        self.make_verified_notifiable()
        event = self.tracker.pending_events()[0]
        class UncertainSession:
            def post(self, *args, **kwargs): raise requests.Timeout("response lost after send")
        notifier = TelegramNotifier(token="mock", chat_id="mock", db_path=self.db_path,
                                   session=UncertainSession())
        self.assertFalse(notifier.send_event(event))
        with closing(connect(self.db_path)) as con:
            row = con.execute("SELECT status,error_message FROM notification_deliveries").fetchone()
        self.assertEqual(row["status"], "failed")
        self.assertTrue(row["error_message"].startswith("UNCERTAIN_DELIVERY:"))
        self.assertEqual(self.tracker.pending_events(notifiable_only=True), [])

    def test_duplicate_canonical_urls_reuse_existing_opportunity(self):
        first = self.tracker.apply(self.record())
        duplicate = self.tracker.apply(self.record(
            official_source_url="https://AGENCY.test/call/1/?utm_source=fixture"))
        self.assertTrue(first["created"])
        self.assertFalse(duplicate["created"])
        self.assertFalse(duplicate["updated"])
        self.assertEqual(first["opportunity_id"], duplicate["opportunity_id"])
        with closing(connect(self.db_path)) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0], 1)

    def test_notification_events_can_be_inspected_without_sending(self):
        outcome = self.tracker.apply(self.record())
        events = self.tracker.pending_events()
        self.assertEqual(len(outcome["events"]), 1)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "new_opportunity")
        self.assertTrue(events[0]["evidence"])

    def test_notification_requires_verified_individual_and_verified_mapping(self):
        from radar_patch.migrate import apply as apply_v22
        self.tracker.apply(self.record(source_provider_id="IN-NAT-BIRAC",
                                       record_classification="individual_opportunity",
                                       notification_eligible=True))
        with closing(connect(self.db_path)) as con:
            apply_v22(con)
            con.execute("INSERT INTO fr_programme(id,name,verification_status) VALUES('test-programme','Test programme','verified')")
            con.execute("UPDATE opportunities SET verification_status='verified',verified_at=CURRENT_TIMESTAMP")
            con.commit()
            # No adapter match, then an ambiguous/review-required match: neither is notifiable.
            self.assertEqual(self.tracker.pending_events(notifiable_only=True), [])
            con.execute("""INSERT INTO fr_call_state
                (opportunity_key,programme_id,page_kind,status,needs_review)
                VALUES('https://agency.test/call/1','test-programme','individual_call','open',1)""")
            con.commit()
            self.assertEqual(self.tracker.pending_events(notifiable_only=True), [])
            con.execute("UPDATE fr_call_state SET needs_review=0")
            con.commit()
        self.assertEqual(len(self.tracker.pending_events(notifiable_only=True)), 1)

    def test_evidenced_deadline_change_notifies_when_status_is_unknown(self):
        self.tracker.apply(self.record(status="unknown", status_evidence=None))
        self.make_verified_notifiable(status="unknown")
        first_event = self.tracker.pending_events()[0]
        set_notification_status(first_event["opportunity_id"], "telegram", NotificationStatus.SENT,
                                recipient=f"event:{first_event['id']}", external_message_id="old",
                                db_path=self.db_path)
        self.tracker.apply(self.record(deadline="2027-02-15",
                                       date_evidence="Extended deadline: 15 February 2027",
                                       status="unknown", status_evidence=None))
        session = MockTelegramSession()
        notifier = TelegramNotifier(token="mock", chat_id="mock", db_path=self.db_path, session=session)
        count, failures = deliver_pending_notifications(self.tracker, notifier)
        self.assertEqual((count, failures), (1, []))
        self.assertIn("Deadline Changed", session.messages[0])

    def test_fresh_dashboard_initializes_all_tracking_tables(self):
        old_path = dashboard.DB_PATH
        try:
            dashboard.DB_PATH = str(self.db_path)
            dashboard.startup()
            self.assertEqual(dashboard.opportunities(None, None, 100), [])
            with closing(connect(self.db_path)) as con:
                tables = {row[0] for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({"opportunity_state", "opportunity_events",
                             "opportunity_source_evidence"}.issubset(tables))
        finally:
            dashboard.DB_PATH = old_path

    def test_additive_migration_preserves_existing_rows(self):
        legacy_path = Path(self.temp_dir.name) / "legacy.sqlite3"
        from storage.database import initialize_database
        initialize_database(legacy_path)
        with closing(connect(legacy_path)) as con:
            con.execute("INSERT INTO opportunities (title,official_source_url) VALUES (?,?)",
                        ("Existing call", "https://agency.test/existing"))
            con.commit()
        ChangeTracker(legacy_path)
        with closing(connect(legacy_path)) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0], 1)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM opportunity_source_evidence").fetchone()[0], 0)

    def test_failed_candidate_details_are_written_to_diagnostics(self):
        path = Path(self.temp_dir.name) / "diagnostics.json"
        candidate = self.record()
        persistence = persist_records([candidate], type("FailingTracker", (), {
            "apply": lambda self, record: (_ for _ in ()).throw(RuntimeError("mock database failure"))
        })())
        write_error = write_diagnostics(path, [], persistence["failed"])
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertIsNone(write_error)
        self.assertEqual(data["failed"][0]["candidate"], candidate)
        self.assertIn("mock database failure", data["failed"][0]["error"])

    def test_rejected_candidate_metadata_is_additive_and_excludes_page_text(self):
        path = Path(self.temp_dir.name) / "rejected-diagnostics.json"
        rejected = [{"provider_id": "fixture-provider",
                     "source_url": "https://agency.test/programme",
                     "title": "Funding Programme",
                     "classification": "programme_page",
                     "rejection_reason": "non_individual_classification"}]
        write_error = write_diagnostics(path, [], [], rejected)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertIsNone(write_error)
        self.assertEqual(data["rejected"], rejected)
        self.assertEqual(set(data), {"skipped", "failed", "rejected"})
        self.assertNotIn("source_text", data["rejected"][0])

    def test_dashboard_displays_verification_status_and_provenance(self):
        self.tracker.apply(self.record())
        old_path = dashboard.DB_PATH
        try:
            dashboard.DB_PATH = str(self.db_path)
            row = dashboard.opportunities(None, None, 100)[0]
            html = dashboard.dashboard()
        finally:
            dashboard.DB_PATH = old_path
        self.assertEqual(row["verification_status"], "unverified")
        self.assertEqual(row["title_evidence"], "Research Grant Call")
        self.assertIn("Verification status", html)
        self.assertIn("UNVERIFIED", html)

    def test_persistence_failures_keep_candidate_and_exception(self):
        class FailingTracker:
            def apply(self, record):
                raise RuntimeError("mock database failure")

        candidate = self.record()
        result = persist_records([candidate], FailingTracker())
        self.assertEqual(result["persisted"], 0)
        self.assertEqual(result["updated"], 0)
        self.assertEqual(result["failed"][0]["candidate"], candidate)
        self.assertIn("mock database failure", result["failed"][0]["error"])

    def test_dst_dbt_meity_follow_only_configured_homepage_call_links(self):
        configured = {row["name"].lower(): row for row in FundingScraper().load_sources()}
        fixtures = {
            "dst": ("Research Grant Opportunities", "/fixture/grant-call"),
            "dbt": ("Extramural Funding Call", "/fixture/extramural"),
            "meity": ("Expression of Interest for Innovation Funding", "/fixture/eoi"),
        }
        for agency, (label, path) in fixtures.items():
            with self.subTest(agency=agency):
                source = configured[agency]
                home = source["url"]
                domain = home.rstrip("/")
                detail = domain + path
                routes = {
                    home: FakeResponse(
                        text=f'<a href="{path}">{label}</a><a href="/fixture/news">Latest news</a>',
                        url=home,
                    ),
                    detail: FakeResponse(
                        text="<h1>Research Grant Call</h1><main>Call for proposals for funding.</main>",
                        url=detail,
                    ),
                }
                scraper = FundingScraper(session=FixtureSession(routes))
                candidates = scraper.scrape_source(source)
                self.assertEqual([candidate.official_source_url for candidate in candidates], [detail])


if __name__ == "__main__":
    unittest.main()
