import json
from contextlib import closing
from pathlib import Path

import pytest

from services.change_tracker import ChangeTracker
from services.v22_integration import deterministic_verification, initialize_adapter, process_candidate, _ukri_notification_suppression_reason
from storage.database import connect


PROVIDER = {
    "provider_id": "IN-NAT-BIRAC", "provider_name": "Biotechnology Industry Research Assistance Council",
    "verification_status": "verified", "official_homepage": "https://birac.nic.in/",
    "official_funding_page": "https://birac.nic.in/cfp.php", "batch": "india_national",
}
TEXT = ("BIRAC invites applications for the BIG grant call. Call for proposals. "
        "Applications are invited. Deadline: 31 January 2027. Grant up to Rs 50 lakh. "
        "Eligibility: DPIIT-recognised startups.")
GOOD = {
    "title": "BIG grant call", "agency": "BIRAC", "deadline": "2027-01-31", "open_date": None,
    "amount_text": "up to Rs 50 lakh", "eligibility": "DPIIT-recognised startups",
    "application_url": None, "research_area": None, "instrument": "grant",
    "quotes": {"title": "BIRAC invites applications for the BIG grant call",
               "deadline": "31 January 2027", "amount_text": "Grant up to Rs 50 lakh",
               "eligibility": "DPIIT-recognised startups"},
}


@pytest.mark.parametrize("updates,expected,reason", [
    ({}, True, "approved_provider_official_individual_call_with_source_evidence"),
    ({"provider": {**PROVIDER, "provider_id": "unlisted"}}, False, "provider_not_registered_and_approved"),
    ({"page_kind": "homepage"}, False, "source_not_classified_as_individual_call"),
    ({"page_kind": "programme_page"}, False, "source_not_classified_as_individual_call"),
    ({"title_quote": None}, False, "title_evidence_missing_or_not_in_source"),
    ({"text": "BIRAC invites applications for BIG. Call for proposals. Applications are invited.",
      "title_quote": "BIRAC invites applications for BIG"}, False, "funding_opportunity_evidence_missing"),
    ({"text": "Apply here https://birac.nic.in/apply"}, False, "source_not_classified_as_individual_call"),
    ({"url": "file:///tmp/call"}, False, "invalid_official_source_url"),
    ({"url": "https://evil.example/call"}, False, "source_host_not_approved_for_provider"),
    ({"text": "BIRAC invites applications for the BIG grant call. Call for proposals. Applications are invited. Apply: javascript:alert(1)"}, True,
     "approved_provider_official_individual_call_with_source_evidence"),
    ({"text": "BIRAC invites applications for the BIG grant call. Call for proposals. Applications are invited."}, True,
     "approved_provider_official_individual_call_with_source_evidence"),
])
def test_deterministic_verification_rules(updates, expected, reason):
    values = {"provider": PROVIDER, "url": "https://birac.nic.in/call/1", "title": "BIG grant call",
              "title_quote": "BIRAC invites applications for the BIG grant call", "text": TEXT,
              "page_kind": "individual_call", "agency": "BIRAC"}
    values.update(updates)
    verified, actual_reason = deterministic_verification(**values)
    assert verified is expected
    assert actual_reason == reason


def test_real_candidate_processor_persists_verified_evidence_and_notification_eligibility(tmp_path):
    db = tmp_path / "verification.sqlite3"
    tracker = ChangeTracker(db)
    with closing(connect(db)) as con:
        initialize_adapter(con)
    candidate = {"official_source_url": "https://birac.nic.in/call/1", "title": "BIG grant call",
                 "source_text": TEXT, "funding_types": ["grants"]}
    with closing(connect(db)) as con:
        result = process_candidate(
            con, tracker, PROVIDER, candidate,
            lambda prompt: json.dumps(GOOD), run_id="test-run", model="mock-groq")
    with closing(connect(db)) as con:
        opportunity = con.execute("SELECT verification_status,verified_at FROM opportunities").fetchone()
        evidence = con.execute("SELECT value,quote FROM fr_evidence WHERE field='deterministic_verification'").fetchone()
        count = con.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0]
    assert result["deterministic_verification"]["verified"] is True
    assert tuple(opportunity)[0] == "verified" and opportunity["verified_at"]
    assert evidence["value"] == "verified" and "official_individual_call" in evidence["quote"]
    assert count == 1
    assert len(tracker.pending_events(notifiable_only=True)) == 1


def test_groq_claim_without_title_quote_stays_unverified_and_not_notifiable(tmp_path):
    db = tmp_path / "bad-evidence.sqlite3"
    tracker = ChangeTracker(db)
    with closing(connect(db)) as con:
        initialize_adapter(con)
    bad = dict(GOOD, quotes={**GOOD["quotes"], "title": "A fabricated unsupported title"})
    with closing(connect(db)) as con:
        result = process_candidate(
            con, tracker, PROVIDER,
            {"official_source_url": "https://birac.nic.in/call/2", "title": "BIG grant call", "source_text": TEXT},
            lambda prompt: json.dumps(bad), run_id="bad-run", model="mock-groq")
    assert result["skipped"] is True
    assert tracker.pending_events(notifiable_only=True) == []
    with closing(connect(db)) as con:
        assert con.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM fr_review_queue WHERE url=?", ("https://birac.nic.in/call/2",)).fetchone()[0] >= 1


@pytest.mark.parametrize("text,expected", [
    ("This opportunity is invite-only.", "ukri_invite_only"),
    ("Applications are by invitation only.", "ukri_invite_only"),
    ("This is an invitation-only funding call.", "ukri_invite_only"),
    ("This is a pre-announcement of a future call.", "ukri_pre_announcement"),
    ("This is a pre announcement of a future call.", "ukri_pre_announcement"),
    ("Applications are now open to all eligible applicants.", None),
])
def test_ukri_restricted_status_suppresses_notification_only(text, expected):
    assert _ukri_notification_suppression_reason("UK-UKRI", text) == expected


def test_notification_suppression_does_not_affect_other_providers():
    text = "This opportunity is invite-only and a pre-announcement."
    assert _ukri_notification_suppression_reason("IN-NAT-BIRAC", text) is None
