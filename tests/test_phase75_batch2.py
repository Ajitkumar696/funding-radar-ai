from services.live_collection import _is_obvious_programme_page
from services.registry_discovery import classify_page, registered_providers


def test_batch2_contains_only_configured_state_providers():
    providers = [p for p in registered_providers() if p["batch"] == "india_state"]
    assert [p["provider_id"] for p in providers] == [
        "IN-OD-STARTUP-ODISHA", "IN-MH-MSINS"
    ]
    assert all(p["url"] for p in providers)


def test_obvious_scheme_pages_are_not_relevant_call_candidates():
    assert _is_obvious_programme_page({
        "official_detail_url": "https://startupmission.kerala.gov.in/schemes/productisation-grant",
        "deadline_evidence_url": None,
    })
    assert not _is_obvious_programme_page({
        "official_detail_url": "https://agency.example/calls/productisation-grant",
        "deadline_evidence_url": None,
    })


def test_provider_page_classification_blocks_programmes_indexes_and_homepages():
    assert classify_page("IN-OD-STARTUP-ODISHA", "https://startupodisha.gov.in/startup-incentives/",
                         "Startup Incentives", "") == "programme_page"
    assert classify_page("IN-OD-STARTUP-ODISHA", "https://startupodisha.gov.in/all-schemes",
                         "All Schemes", "") == "listing_page"
    assert classify_page("IN-MH-MSINS", "https://msins.in/FundingPrograms",
                         "Funding Programs", "") == "listing_page"
    assert classify_page("IN-MH-MSINS", "https://msins.in/", "MSINS", "") == "homepage"


def test_individual_call_requires_call_evidence_and_detail_signal():
    assert classify_page("IN-MH-MSINS", "https://msins.in/calls/innovation-grant",
                         "Innovation Grant", "Call for applications. Deadline: 15 January 2027") == "individual_opportunity"
    assert classify_page("IN-MH-MSINS", "https://msins.in/news/innovation",
                         "Innovation news", "A new programme was announced") == "irrelevant"



