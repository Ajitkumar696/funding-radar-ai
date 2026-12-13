"""Offline integration tests for existing-call matching and evidence-backed updates."""
import json
from contextlib import closing

import pytest

from services.change_tracker import ChangeTracker
from services.v22_integration import initialize_adapter, process_candidate
from storage.database import connect


PROVIDER = {
    "provider_id": "IN-NAT-BIRAC",
    "provider_name": "Biotechnology Industry Research Assistance Council",
    "verification_status": "verified", "official_homepage": "https://birac.nic.in/",
    "official_funding_page": "https://birac.nic.in/cfp.php", "batch": "india_national",
}
BASE_TEXT = ("BIRAC invites applications for the BIG grant call. Call for proposals. "
             "Applications are invited. Deadline: 31 January 2027. "
             "Grant up to Rs 50 lakh. Eligibility: DPIIT-recognised startups.")


def payload(*, deadline="2027-01-31", amount="up to Rs 50 lakh", app_url=None,
            title_quote="BIRAC invites applications for the BIG grant call",
            deadline_quote="31 January 2027", amount_quote="Grant up to Rs 50 lakh",
            app_quote=None):
    return {
        "title": "BIG grant call", "agency": "BIRAC", "deadline": deadline,
        "open_date": None, "amount_text": amount, "eligibility": "DPIIT-recognised startups",
        "application_url": app_url, "research_area": None, "instrument": "grant",
        "quotes": {"title": title_quote, "deadline": deadline_quote,
                   "amount_text": amount_quote, "eligibility": "DPIIT-recognised startups",
                   "application_url": app_quote},
    }


def process(db, tracker, *, url="https://birac.nic.in/call/big", text=BASE_TEXT,
            data=None, title="BIG grant call", llm=None):
    candidate = {"official_source_url": url, "title": title, "source_text": text,
                 "funding_types": ["grants"]}
    answer = json.dumps(data if data is not None else payload())
    with closing(connect(db)) as con:
        return process_candidate(con, tracker, PROVIDER, candidate,
                                 llm or (lambda _prompt: answer),
                                 run_id="offline-test", model="mock")


def setup_db(tmp_path):
    db = tmp_path / "updates.sqlite3"
    tracker = ChangeTracker(db)
    with closing(connect(db)) as con:
        initialize_adapter(con)
    return db, tracker


def rows(db, query, args=()):
    with closing(connect(db)) as con:
        return con.execute(query, args).fetchall()


def test_new_then_repeat_reuses_one_record_and_event(tmp_path):
    db, tracker = setup_db(tmp_path)
    first = process(db, tracker)
    second = process(db, tracker)
    assert first["tracker_outcome"]["created"] is True
    assert second["tracker_outcome"]["created"] is False
    assert second["tracker_outcome"]["events"] == []
    assert len(rows(db, "SELECT id FROM opportunities")) == 1
    assert len(rows(db, "SELECT id FROM opportunity_events")) == 1


def test_database_matched_candidate_is_retained_for_comparison(tmp_path):
    from main import _retain_candidates_for_comparison
    db, tracker = setup_db(tmp_path)
    process(db, tracker)
    candidate = {"official_source_url": "https://birac.nic.in/call/big",
                 "title": "BIG grant call", "source_provider_id": PROVIDER["provider_id"]}
    failures = []
    retained = _retain_candidates_for_comparison([candidate], db, failures)
    assert retained == [candidate]
    assert failures == []


def test_missing_application_link_evidence_preserves_previous_link(tmp_path):
    db, tracker = setup_db(tmp_path)
    old_url = "https://birac.nic.in/apply/old"
    process(db, tracker, text=BASE_TEXT + f" Apply here: {old_url}",
            data=payload(app_url=old_url, app_quote=f"Apply here: {old_url}"))
    unsupported_url = "https://birac.nic.in/apply/unsupported"
    unsupported = payload(app_url=unsupported_url,
                          app_quote="Application link not stated in the source")
    process(db, tracker, text=BASE_TEXT, data=unsupported)
    assert rows(db, "SELECT value FROM fr_evidence WHERE field='application_url'")[0][0] == old_url
    assert rows(db, "SELECT id FROM opportunity_events WHERE event_type='application_link_changed'") == []


def test_invalid_candidate_insufficient_title_evidence_is_not_persisted(tmp_path):
    db, tracker = setup_db(tmp_path)
    bad = payload(title_quote="Unsupported invented title")
    result = process(db, tracker, data=bad)
    assert result["skipped"] is True
    assert rows(db, "SELECT id FROM opportunities") == []
    assert tracker.pending_events(notifiable_only=True) == []


def test_supported_deadline_change_updates_once_and_does_not_repeat_event(tmp_path):
    db, tracker = setup_db(tmp_path)
    process(db, tracker)
    text = BASE_TEXT.replace("31 January 2027", "28 February 2027") + " Deadline extended to 28 February 2027."
    changed = payload(deadline="2027-02-28", deadline_quote="28 February 2027")
    first = process(db, tracker, text=text, data=changed)
    repeated = process(db, tracker, text=text, data=changed)
    assert [event["type"] for event in first["tracker_outcome"]["events"]] == ["deadline_changed"]
    assert repeated["tracker_outcome"]["events"] == []
    assert rows(db, "SELECT deadline FROM opportunities")[0][0] == "2027-02-28"
    assert len(rows(db, "SELECT id FROM opportunity_events WHERE event_type='deadline_changed'")) == 1


def test_supported_funding_amount_change_is_recorded_with_evidence(tmp_path):
    db, tracker = setup_db(tmp_path)
    process(db, tracker)
    text = BASE_TEXT + " Revised grant up to Rs 65 lakh."
    changed = payload(amount="up to Rs 65 lakh", amount_quote="Revised grant up to Rs 65 lakh")
    result = process(db, tracker, text=text, data=changed)
    assert [event["type"] for event in result["tracker_outcome"]["events"]] == ["funding_amount_changed"]
    event = rows(db, "SELECT old_value,new_value,evidence FROM opportunity_events WHERE event_type='funding_amount_changed'")[0]
    assert tuple(event) == ("up to Rs 50 lakh", "up to Rs 65 lakh", "Revised grant up to Rs 65 lakh")
    assert rows(db, "SELECT funding_amount FROM opportunity_registry_metadata")[0][0] == "up to Rs 65 lakh"


def test_missing_amount_evidence_preserves_existing_amount(tmp_path):
    db, tracker = setup_db(tmp_path)
    process(db, tracker)
    unsupported = payload(amount="up to Rs 99 lakh", amount_quote="Not in the source")
    process(db, tracker, data=unsupported)
    assert rows(db, "SELECT funding_amount FROM opportunity_registry_metadata")[0][0] == "up to Rs 50 lakh"
    assert rows(db, "SELECT id FROM opportunity_events WHERE event_type='funding_amount_changed'") == []


def test_extraction_failure_preserves_existing_values(tmp_path):
    db, tracker = setup_db(tmp_path)
    process(db, tracker)
    def failing(_prompt):
        raise RuntimeError("mock extraction failure")
    result = process(db, tracker, text="BIRAC grant call", llm=failing)
    assert result["skipped"] is True
    assert tuple(rows(db, "SELECT title,deadline FROM opportunities")[0]) == ("BIG grant call", "2027-01-31")
    assert rows(db, "SELECT funding_amount FROM opportunity_registry_metadata")[0][0] == "up to Rs 50 lakh"


def test_changed_application_link_event_is_evidence_backed_and_not_repeated(tmp_path):
    db, tracker = setup_db(tmp_path)
    old_url = "https://birac.nic.in/apply/old"
    first_text = BASE_TEXT + f" Apply here: {old_url}"
    first_data = payload(app_url=old_url, app_quote=f"Apply here: {old_url}")
    process(db, tracker, text=first_text, data=first_data)
    new_url = "https://birac.nic.in/apply/new"
    new_text = BASE_TEXT + f" Apply here: {new_url}"
    new_data = payload(app_url=new_url, app_quote=f"Apply here: {new_url}")
    result = process(db, tracker, text=new_text, data=new_data)
    again = process(db, tracker, text=new_text, data=new_data)
    assert [event["type"] for event in result["tracker_outcome"]["events"]] == ["application_link_changed"]
    assert again["tracker_outcome"]["events"] == []
    assert tuple(rows(db, "SELECT old_value,new_value FROM opportunity_events WHERE event_type='application_link_changed'")[0]) == (old_url, new_url)
    assert rows(db, "SELECT value FROM fr_evidence WHERE field='application_url'")[0][0] == new_url


def test_existing_unverified_record_is_not_promoted_by_later_groq_output(tmp_path):
    db, tracker = setup_db(tmp_path)
    outcome = tracker.apply({"title": "BIG grant call", "official_source_url": "https://birac.nic.in/call/big",
                             "title_evidence": "BIG grant call", "verification_status": "unverified"})
    assert outcome["created"]
    process(db, tracker)
    assert rows(db, "SELECT verification_status FROM opportunities")[0][0] == "unverified"
    assert tracker.pending_events(notifiable_only=True) == []


def test_same_provider_distinct_calls_remain_distinct(tmp_path):
    db, tracker = setup_db(tmp_path)
    process(db, tracker, url="https://birac.nic.in/call/big")
    other_text = BASE_TEXT.replace("BIG", "SEED")
    other_data = payload(title_quote="BIRAC invites applications for the SEED grant call")
    # Keep a distinct source-backed title in the fixture and extraction result.
    other_data["title"] = "SEED grant call"
    process(db, tracker, url="https://birac.nic.in/call/seed", text=other_text,
            data=other_data, title="SEED grant call")
    assert len(rows(db, "SELECT id FROM opportunities")) == 2
    assert len({row[0] for row in rows(db, "SELECT official_source_url FROM opportunities")}) == 2



def test_deadline_suffix_does_not_create_title_change(tmp_path):
    db, tracker = setup_db(tmp_path)
    process(db, tracker, title="BIG grant call")

    result = process(
        db, tracker,
        title="BIG grant call ? LAST DATE ? 31st December, 2026",
    )

    assert result["tracker_outcome"]["events"] == []
    assert rows(db, "SELECT title FROM opportunities")[0][0] == "BIG grant call"
    assert rows(db, "SELECT id FROM opportunity_events WHERE event_type='title_changed'") == []


def test_funding_description_wording_change_does_not_create_event(tmp_path):
    db, tracker = setup_db(tmp_path)
    process(db, tracker)

    changed = payload(
        amount="Funding support will be provided as grant-in-aid for capital and operational expenses",
        amount_quote="Funding support will be provided as grant-in-aid for capital and operational expenses",
    )
    result = process(db, tracker, data=changed)

    assert result["tracker_outcome"]["events"] == []
    assert rows(db, "SELECT funding_amount FROM opportunity_registry_metadata")[0][0] == "up to Rs 50 lakh"
    assert rows(db, "SELECT id FROM opportunity_events WHERE event_type='funding_amount_changed'") == []


def test_equivalent_monetary_values_with_different_wording_do_not_create_event(tmp_path):
    db, tracker = setup_db(tmp_path)
    first_amount = "25,000,000 Award range: 3,000,000 - 5,000,000"
    process(
        db, tracker,
        text=BASE_TEXT + " " + first_amount,
        data=payload(
            amount=first_amount,
            amount_quote=first_amount,
        ),
    )

    changed = payload(
        amount="Total fund: 25,000,000 Award range: 3,000,000 - 5,000,000",
        amount_quote="Total fund: 25,000,000 Award range: 3,000,000 - 5,000,000",
    )
    changed_amount = changed["amount_text"]
    result = process(
        db, tracker,
        text=BASE_TEXT + " " + changed_amount,
        data=changed,
    )

    assert result["tracker_outcome"]["events"] == []
    assert rows(db, "SELECT funding_amount FROM opportunity_registry_metadata")[0][0] == (
        first_amount
    )
