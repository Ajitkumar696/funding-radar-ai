"""Offline daily digest, migration, concurrency, and delivery recovery coverage."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest
import requests

from main import deliver_daily_digest
from notifications.telegram_notifier import TelegramNotifier
from services.change_tracker import ChangeTracker
from services.v22_integration import initialize_adapter
from storage.database import connect, initialize_database, set_notification_status


class TelegramResponse:
    def __init__(self, message_id=700, status_code=200):
        self.message_id = message_id
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            error = requests.HTTPError(f"HTTP {self.status_code}")
            error.response = type("Response", (), {"status_code": self.status_code})()
            raise error

    def json(self):
        return {"ok": True, "result": {"message_id": self.message_id}}


class MockTransport:
    def __init__(self, actions=()):
        self.actions = list(actions)
        self.messages = []

    def post(self, _url, *, data, timeout):
        self.messages.append(data["text"])
        action = self.actions.pop(0) if self.actions else "success"
        if isinstance(action, BaseException):
            raise action
        if action == "http400":
            return TelegramResponse(status_code=400)
        if action == "badjson":
            response = TelegramResponse()
            response.json = lambda: (_ for _ in ()).throw(ValueError("invalid JSON"))
            return response
        if action == "missing_receipt":
            response = TelegramResponse()
            response.json = lambda: {"ok": True, "result": {}}
            return response
        if action == "non_object":
            response = TelegramResponse()
            response.json = lambda: ["malformed"]
            return response
        return TelegramResponse(message_id=700 + len(self.messages))


def setup(tmp_path):
    db = tmp_path / "digest.sqlite3"
    tracker = ChangeTracker(db)
    with closing(connect(db)) as con:
        initialize_adapter(con)
    return db, tracker


def add_call(db, tracker, *, title="Grant One", url="https://agency.example/call/one",
             category="grants", verified=True, deadline="2027-06-30",
             amount="INR 50 lakh", app_url="https://agency.example/apply/one"):
    record = {
        "title": title, "source_agency": "Example Funding Agency", "official_source_url": url,
        "summary": "Applications invited for a funding call.", "title_evidence": title,
        "summary_evidence": "Applications invited for a funding call.",
        "deadline": deadline, "date_evidence": f"Deadline: {deadline}" if deadline else None,
        "status": "unknown", "source_provider_id": "IN-NAT-BIRAC",
        "official_detail_url": url, "record_classification": "individual_opportunity",
        "notification_eligible": int(verified), "funding_types": [category],
        "funding_amount": amount, "funding_amount_evidence_url": url if amount else None,
        "verification_status": "verified" if verified else "unverified",
        "verified_at": "2027-01-01T00:00:00+00:00" if verified else None,
    }
    outcome = tracker.apply(record)
    with closing(connect(db)) as con:
        con.execute(
            """INSERT INTO fr_call_state(opportunity_key,provider,page_kind,status,needs_review)
               VALUES(?,?,'individual_call','open',?)""",
            (url, "IN-NAT-BIRAC", 0 if verified else 1),
        )
        if app_url:
            con.execute("INSERT INTO fr_evidence(opportunity_key,field,value,quote) VALUES(?,?,?,?)",
                        (url, "application_url", app_url, f"Apply online: {app_url}"))
        con.commit()
    return outcome["opportunity_id"], outcome


def make_notifier(db, transport):
    return TelegramNotifier(token="test-token", chat_id="test-chat", db_path=db, session=transport)


def get_digest(db, digest_date):
    with closing(connect(db)) as con:
        return con.execute("SELECT * FROM daily_digest_deliveries WHERE digest_date=?",
                           (digest_date,)).fetchone()


def test_multiple_categories_new_calls_and_meaningful_updates_are_grouped(tmp_path):
    db, tracker = setup(tmp_path)
    grant_id, _ = add_call(db, tracker, title="Grant One")
    _, _ = add_call(db, tracker, title="Fellowship One", url="https://agency.example/fellowship",
                    category="fellowships", amount=None, deadline=None, app_url=None)
    updated_record = {
        "title": "Grant One", "source_agency": "Example Funding Agency",
        "official_source_url": "https://agency.example/call/one", "deadline": "2027-07-31",
        "date_evidence": "Deadline extended to 31 July 2027", "status": "unknown",
        "title_evidence": "Grant One", "source_provider_id": "IN-NAT-BIRAC",
        "official_detail_url": "https://agency.example/call/one", "record_classification": "individual_opportunity",
        "notification_eligible": 1, "funding_types": ["grants"], "funding_amount": "INR 65 lakh",
        "funding_amount_evidence": "Revised funding up to INR 65 lakh",
        "funding_amount_evidence_url": "https://agency.example/call/one",
        "previous_application_url": "https://agency.example/apply/one",
        "application_url": "https://agency.example/apply/revised",
        "application_url_evidence": "New application link https://agency.example/apply/revised",
    }
    tracker.apply(updated_record)
    with closing(connect(db)) as con:
        con.execute("UPDATE opportunities SET deadline='2027-07-31' WHERE id=?", (grant_id,))
        con.execute("UPDATE opportunity_registry_metadata SET funding_amount='INR 65 lakh' WHERE opportunity_id=?", (grant_id,))
        con.execute("UPDATE fr_evidence SET value='https://agency.example/apply/revised' "
                    "WHERE opportunity_key='https://agency.example/call/one' AND field='application_url'")
        con.commit()

    claim = tracker.claim_daily_digest(datetime(2027, 6, 1, 4, tzinfo=timezone.utc))
    assert claim["claimed"]
    message = TelegramNotifier.format_daily_digest(claim["digest_date"], claim["events"])
    assert "New verified opportunities" in message
    assert "Meaningful updates" in message
    assert "Grants" in message and "Fellowships" in message
    assert "Provider: Example Funding Agency" in message
    assert "Deadline: 2027-07-31" in message
    assert "Funding: INR 65 lakh" in message
    assert "https://agency.example/apply/revised" in message
    assert "Deadline Changed" in message


def test_no_new_or_updated_items_sends_exact_no_news_text(tmp_path):
    db, tracker = setup(tmp_path)
    transport = MockTransport()
    notifier = make_notifier(db, transport)
    sent, failures = deliver_daily_digest(tracker, notifier,
                                          datetime(2027, 6, 1, 4, tzinfo=timezone.utc))
    assert (sent, failures) == (1, [])
    assert transport.messages == ["No new verified funding announcements today."]


def test_unverified_candidate_is_excluded_and_optional_fields_are_omitted(tmp_path):
    db, tracker = setup(tmp_path)
    add_call(db, tracker, title="Unverified Call", url="https://agency.example/unverified",
             verified=False, deadline=None, amount=None, app_url=None)
    add_call(db, tracker, title="Sparse Verified Call", url="https://agency.example/sparse",
             deadline=None, amount=None, app_url=None)
    claim = tracker.claim_daily_digest(datetime(2027, 6, 1, 4, tzinfo=timezone.utc))
    assert [event["title"] for event in claim["events"]] == ["Sparse Verified Call"]
    text = TelegramNotifier.format_daily_digest(claim["digest_date"], claim["events"])
    assert "Unverified Call" not in text
    assert "Deadline:" not in text and "Funding:" not in text and "Apply:" not in text


def test_success_records_digest_and_same_date_run_does_not_send_again(tmp_path):
    db, tracker = setup(tmp_path)
    add_call(db, tracker)
    now = datetime(2027, 6, 1, 4, tzinfo=timezone.utc)
    transport = MockTransport()
    notifier = make_notifier(db, transport)
    assert deliver_daily_digest(tracker, notifier, now) == (1, [])
    assert deliver_daily_digest(tracker, notifier, now + timedelta(minutes=1)) == (0, [])
    assert len(transport.messages) == 1
    row = get_digest(db, "2027-06-01")
    assert row["status"] == "sent"
    assert row["attempt_count"] == 1 and row["delivered_at"] and row["external_message_id"] == "701"
    digest = tracker.daily_digest("2027-06-01")
    assert len(digest["events"]) == 1
    assert deliver_daily_digest(tracker, notifier, now + timedelta(days=1)) == (1, [])
    assert transport.messages[-1] == "No new verified funding announcements today."
    assert tracker.daily_digest("2027-06-02")["events"] == []


def test_concurrent_digest_claim_has_one_sender(tmp_path):
    db, tracker = setup(tmp_path)
    add_call(db, tracker)
    now = datetime(2027, 6, 1, 4, tzinfo=timezone.utc)
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _n: tracker.claim_daily_digest(now), range(2)))
    assert sum(bool(claim["claimed"]) for claim in claims) == 1
    assert sorted(claim["status"] for claim in claims) == ["in_progress", "sending"]


def test_definite_failure_can_retry_same_date_without_duplicate_success(tmp_path):
    db, tracker = setup(tmp_path)
    add_call(db, tracker)
    now = datetime(2027, 6, 1, 4, tzinfo=timezone.utc)
    transport = MockTransport(["http400", "success"])
    notifier = make_notifier(db, transport)
    sent, failures = deliver_daily_digest(tracker, notifier, now)
    assert sent == 0 and failures
    assert get_digest(db, "2027-06-01")["status"] == "failed"
    assert deliver_daily_digest(tracker, notifier, now + timedelta(minutes=1)) == (1, [])
    row = get_digest(db, "2027-06-01")
    assert row["status"] == "sent" and row["attempt_count"] == 2
    assert len(transport.messages) == 2
    assert deliver_daily_digest(tracker, notifier, now + timedelta(minutes=2)) == (0, [])
    assert len(transport.messages) == 2


def test_uncertain_outcome_is_quarantined_and_never_retried(tmp_path):
    db, tracker = setup(tmp_path)
    add_call(db, tracker)
    now = datetime(2027, 6, 1, 4, tzinfo=timezone.utc)
    transport = MockTransport([requests.Timeout("response lost")])
    notifier = make_notifier(db, transport)
    sent, failures = deliver_daily_digest(tracker, notifier, now)
    assert sent == 0 and failures
    row = get_digest(db, "2027-06-01")
    assert row["status"] == "uncertain"
    assert row["error_message"].startswith("UNCERTAIN_DELIVERY:")
    retry, retry_failures = deliver_daily_digest(tracker, notifier, now + timedelta(minutes=1))
    assert retry == 0 and retry_failures
    assert len(transport.messages) == 1


def test_telegram_transport_rejects_oversized_message_without_truncating():
    transport = MockTransport()
    notifier = make_notifier(":memory:", transport)
    with pytest.raises(ValueError, match="4000-character"):
        notifier.send_text("x" * 4001)
    assert transport.messages == []


@pytest.mark.parametrize("action", ["badjson", "missing_receipt", "non_object"])
def test_unusable_success_response_is_quarantined_as_uncertain(tmp_path, action):
    db, tracker = setup(tmp_path)
    add_call(db, tracker)
    transport = MockTransport([action, "success"])
    notifier = make_notifier(db, transport)
    now = datetime(2027, 6, 1, 4, tzinfo=timezone.utc)
    sent, failures = deliver_daily_digest(tracker, notifier, now)
    assert sent == 0 and failures
    assert get_digest(db, "2027-06-01")["status"] == "uncertain"
    retry_count, retry_failures = deliver_daily_digest(tracker, notifier, now + timedelta(minutes=1))
    assert retry_count == 0 and retry_failures
    assert len(transport.messages) == 1


def test_interrupted_sending_claim_expires_into_uncertain_without_resend(tmp_path):
    db, tracker = setup(tmp_path)
    add_call(db, tracker)
    now = datetime(2027, 6, 1, 4, tzinfo=timezone.utc)
    first = tracker.claim_daily_digest(now, lease_seconds=30)
    assert first["claimed"]
    recovered = tracker.claim_daily_digest(now + timedelta(seconds=31), lease_seconds=30)
    assert recovered["claimed"] is False and recovered["status"] == "uncertain"
    assert get_digest(db, "2027-06-01")["status"] == "uncertain"


@pytest.mark.parametrize(("instant", "expected"), [
    (datetime(2027, 1, 1, 18, 29, 59, tzinfo=timezone.utc), "2027-01-01"),
    (datetime(2027, 1, 1, 18, 30, 0, tzinfo=timezone.utc), "2027-01-02"),
])
def test_digest_date_uses_india_local_midnight(instant, expected):
    assert ChangeTracker.digest_date(instant) == expected


def test_additive_migration_preserves_event_delivery_history(tmp_path):
    db = tmp_path / "legacy.sqlite3"
    initialize_database(db)
    tracker = ChangeTracker(db)
    with closing(connect(db)) as con:
        con.execute("INSERT OR IGNORE INTO schema_version(version) VALUES (2)")
        con.execute("INSERT INTO opportunities(title,official_source_url) VALUES(?,?)",
                    ("Legacy call", "https://agency.example/legacy"))
        opportunity_id = con.execute("SELECT id FROM opportunities").fetchone()[0]
        con.execute("INSERT INTO opportunity_events(opportunity_id,event_type,evidence,detected_at) "
                    "VALUES(?, 'new_opportunity','prior evidence','2027-05-01T00:00:00Z')", (opportunity_id,))
        event_id = con.execute("SELECT id FROM opportunity_events").fetchone()[0]
        con.commit()
    set_notification_status(opportunity_id, "telegram", "sent", recipient=f"event:{event_id}",
                            external_message_id="legacy-message", db_path=db)
    before = dict(get_digest(db, "2027-05-01") or {})
    # Remove only the newly introduced tables to simulate a pre-migration v2 DB.
    with closing(connect(db)) as con:
        con.execute("DROP TABLE daily_digest_events")
        con.execute("DROP TABLE daily_digest_deliveries")
        con.execute("DELETE FROM schema_version WHERE version=3")
        con.commit()
    # Reinitialization applies the additive v3 migration without rewriting old history.
    initialize_database(db)
    with closing(connect(db)) as con:
        history = con.execute("SELECT status,recipient,external_message_id FROM notification_deliveries").fetchone()
        versions = {row[0] for row in con.execute("SELECT version FROM schema_version")}
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tuple(history) == ("sent", f"event:{event_id}", "legacy-message")
    assert {2, 3}.issubset(versions)
    assert {"daily_digest_deliveries", "daily_digest_events"}.issubset(tables)
    assert before == {}


def test_oversized_daily_digest_is_split_and_all_parts_recorded(tmp_path):
    db, tracker = setup(tmp_path)
    add_call(db, tracker)
    transport = MockTransport()
    notifier = make_notifier(db, transport)
    notifier.format_daily_digest = lambda _date, _events: (
        "Funding Radar Daily Digest\\n" + "\\n".join("x" * 500 for _ in range(12))
    )

    sent, failures = deliver_daily_digest(
        tracker, notifier, datetime(2027, 6, 1, 4, tzinfo=timezone.utc)
    )

    assert sent == 1 and failures == []
    assert len(transport.messages) > 1
    assert all(len(part) <= 4000 for part in transport.messages)
    assert "(Part 1/" in transport.messages[0]
    row = get_digest(db, "2027-06-01")
    assert row["status"] == "sent"
    assert len(row["external_message_id"].split(",")) == len(transport.messages)


def test_later_digest_part_failure_is_uncertain_and_never_retried(tmp_path):
    db, tracker = setup(tmp_path)
    add_call(db, tracker)
    transport = MockTransport(["success", "http400"])
    notifier = make_notifier(db, transport)
    notifier.format_daily_digest = lambda _date, _events: (
        "Funding Radar Daily Digest\\n" + "\\n".join("x" * 500 for _ in range(12))
    )
    now = datetime(2027, 6, 1, 4, tzinfo=timezone.utc)

    sent, failures = deliver_daily_digest(tracker, notifier, now)

    assert sent == 0 and failures
    assert failures[0]["delivered_parts"] == 1
    assert get_digest(db, "2027-06-01")["status"] == "uncertain"
    previous_count = len(transport.messages)
    retry, retry_failures = deliver_daily_digest(
        tracker, notifier, now + timedelta(minutes=1)
    )
    assert retry == 0 and retry_failures
    assert len(transport.messages) == previous_count


def test_split_daily_digest_keeps_short_messages_unchanged():
    from main import split_daily_digest

    message = "Short digest\\nOne opportunity"
    assert split_daily_digest(message) == [message]


def test_split_daily_digest_never_exceeds_limit():
    from main import split_daily_digest

    parts = split_daily_digest("header\\n" + "\\n".join("z" * 700 for _ in range(20)))
    assert len(parts) > 1
    assert all(len(part) <= 4000 for part in parts)
    assert all(f"(Part {i}/{len(parts)})" in part for i, part in enumerate(parts, 1))
