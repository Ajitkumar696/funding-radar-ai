from services.registry_discovery import RegistryDiscovery, registered_providers
from services.v22_integration import (
    _valid_nih_api_metadata,
    _nih_api_notification_suppression_reason,
)


def nih_provider():
    return next(
        p for p in registered_providers()
        if p.get("provider_id") == "US-NIH"
    )


def valid_item():
    return {
        "opportunity_id": "361282",
        "opportunity_number": "RFA-LM-28-003",
        "title": "NIH Research Funding Opportunity",
        "agency": "National Institutes of Health",
        "agency_code": "HHS-NIH11",
        "api_status": "posted",
        "deadline": "2027-02-19",
        "summary": "Research grant opportunity.",
    }


def test_nih_api_discovery_accepts_only_valid_nih_records():
    discovery = RegistryDiscovery()
    discovery.grants_gov_client.get_nih_opportunities = lambda limit: [
        valid_item(),
        {**valid_item(), "opportunity_id": "invalid"},
        {**valid_item(), "agency_code": "WRONG-AGENCY"},
        {**valid_item(), "title": ""},
    ]

    rows = discovery.discover_provider(nih_provider(), max_candidates=4)

    assert len(rows) == 1
    row = rows[0]

    assert row["source_metadata"]["source"] == "grants.gov_api"
    assert row["source_metadata"]["agency_code"] == "HHS-NIH11"
    assert row["source_metadata"]["opportunity_id"] == "361282"
    assert row["record_classification"] == "individual_opportunity"
    assert row["official_source_url"] == (
        "https://www.grants.gov/search-results-detail/361282"
    )
    assert "\n" in row["source_text"]


def test_nih_api_metadata_requires_official_numeric_grants_gov_url():
    provider = nih_provider()
    metadata = {
        "source": "grants.gov_api",
        "agency_code": "HHS-NIH11",
        "opportunity_id": "361282",
        "api_status": "posted",
    }

    assert _valid_nih_api_metadata(
        provider,
        "https://www.grants.gov/search-results-detail/361282",
        metadata,
    )

    assert not _valid_nih_api_metadata(
        provider,
        "https://example.com/search-results-detail/361282",
        metadata,
    )

    assert not _valid_nih_api_metadata(
        provider,
        "https://www.grants.gov/search-results-detail/not-numeric",
        metadata,
    )


def test_nih_only_posted_opportunities_are_notification_eligible():
    provider = nih_provider()

    assert _nih_api_notification_suppression_reason(
        provider,
        {"source": "grants.gov_api", "api_status": "posted"},
    ) is None

    assert _nih_api_notification_suppression_reason(
        provider,
        {"source": "grants.gov_api", "api_status": "forecasted"},
    ) == "grants_gov_forecasted_not_notifiable"

    assert _nih_api_notification_suppression_reason(
        provider,
        {"source": "grants.gov_api", "api_status": "unknown"},
    ) == "grants_gov_api_status_unknown"

    assert _nih_api_notification_suppression_reason(
        provider,
        {"source": "grants.gov_api"},
    ) == "grants_gov_api_status_unknown"

def _run_nih_candidate_through_real_processor(tmp_path, api_status):
    import json
    from contextlib import closing
    from datetime import date

    from services.change_tracker import ChangeTracker
    from services.v22_integration import initialize_adapter, process_candidate
    from storage.database import connect

    provider = nih_provider()
    item = {**valid_item(), "api_status": api_status}

    discovery = RegistryDiscovery()
    discovery.grants_gov_client.get_nih_opportunities = lambda limit: [item]
    candidates = discovery.discover_provider(provider, max_candidates=1)

    assert len(candidates) == 1
    candidate = candidates[0]

    # Supply explicit application-status evidence from the official API
    # discovery text so the normal lifecycle checks can run.
    candidate["source_text"] += (
        "\nApplications are invited. Applications are currently open. "
        "Deadline: 19 February 2027. NIH research grant funding."
    )

    extracted = {
        "title": candidate["title"],
        "agency": "National Institutes of Health",
        "deadline": "2027-02-19",
        "open_date": None,
        "amount_text": None,
        "eligibility": None,
        "application_url": None,
        "research_area": "Biomedical research",
        "instrument": "grant",
        "quotes": {
            "title": candidate["title"],
            "deadline": "19 February 2027",
            "eligibility": None,
        },
    }

    db = tmp_path / f"nih-{api_status}.sqlite3"
    tracker = ChangeTracker(db)

    with closing(connect(db)) as con:
        initialize_adapter(con)

    with closing(connect(db)) as con:
        result = process_candidate(
            con,
            tracker,
            provider,
            candidate,
            lambda prompt: json.dumps(extracted),
            run_id=f"nih-{api_status}-test",
            model="mock-groq",
            today=date(2026, 12, 11),
        )

    with closing(connect(db)) as con:
        saved = con.execute(
            "SELECT title, verification_status FROM opportunities"
        ).fetchall()

    return result, tracker, saved


def test_nih_posted_candidate_is_verified_persisted_and_notifiable(tmp_path):
    result, tracker, saved = _run_nih_candidate_through_real_processor(
        tmp_path, "posted"
    )

    assert result.get("skipped") is not True
    assert result["deterministic_verification"]["verified"] is True
    assert result["notification_eligible"] is True
    assert result["notification_suppression_reason"] is None
    assert len(saved) == 1
    assert saved[0]["verification_status"] == "verified"
    assert len(tracker.pending_events(notifiable_only=True)) == 1


def test_nih_forecasted_candidate_is_persisted_but_not_notifiable(tmp_path):
    result, tracker, saved = _run_nih_candidate_through_real_processor(
        tmp_path, "forecasted"
    )

    assert result.get("skipped") is not True
    assert result["deterministic_verification"]["verified"] is True
    assert result["notification_eligible"] is False
    assert result["notification_suppression_reason"] == (
        "grants_gov_forecasted_not_notifiable"
    )
    assert len(saved) == 1
    assert saved[0]["verification_status"] == "verified"
    assert tracker.pending_events(notifiable_only=True) == []
