import pytest

from services import live_collection
from services.groq_extractor import GroqExtractor
from services.registry_discovery import classify_page, deduplicate, registered_providers
from services.registry_discovery import enrich_candidate
from services.live_collection import _database_match
from services.change_tracker import ChangeTracker
from storage.database import connect
from scrapers.funding_scraper import ScrapedCandidate
from scrapers.funding_scraper import FundingScraper


class EmptySession:
    def __init__(self):
        self.calls = []

    def post(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        raise AssertionError("unclassified pages must not reach Groq")


class UsageResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status_code = status
        self.ok = status < 400
        self.text = str(payload)
        self.headers = {}

    def json(self):
        return self.payload


class OneResponseSession:
    def __init__(self, response):
        self.response = response

    def post(self, *args, **kwargs):
        return self.response


def test_page_classifier_covers_all_kinds_and_allows_calls_without_deadlines():
    assert classify_page("X", "https://agency.example/", "Agency") == "homepage"
    assert classify_page("X", "https://agency.example/funding", "Funding") == "listing_page"
    assert classify_page("X", "https://agency.example/programmes/seed", "Seed Programme") == "programme_page"
    assert classify_page("X", "https://agency.example/how-to-apply", "How to apply") == "guidance_page"
    assert classify_page("X", "https://agency.example/calls/call-7", "Research Call",
                         "Applications are invited for a research grant. Eligibility is defined.") == "individual_opportunity"
    assert classify_page("X", "https://agency.example/news/story", "Agency news", "") == "irrelevant"
    assert classify_page("IN-NAT-CSIR", "https://csir.res.in/en/News/Call-for-proposals/Announcements/call-proposals-2027",
                         "Call For Proposals 2027", "Applications are invited for this research call.") == "individual_opportunity"
    assert classify_page("IN-NAT-BIRAC", "https://birac.nic.in/big.php",
                         "Biotechnology Ignition Grant Scheme (BIG)", "Call for proposals are announced twice yearly") == "programme_page"
    assert classify_page("IN-NAT-BIRAC", "https://birac.nic.in/desc_new.php?id=111",
                         "Publications", "Call for proposals") == "irrelevant"


def test_last_date_label_is_retained_as_deadline_evidence():
    provider = next(p for p in registered_providers() if p["provider_id"] == "IN-NAT-CSIR")
    candidate = ScrapedCandidate(
        agency="CSIR", title="Research Call", official_source_url="https://csir.res.in/call/1",
        source_page_url="https://csir.res.in/calls", source_text="Call for proposals. Last Date: 15/09/2026.",
    )
    record = enrich_candidate(provider, candidate, "2026-12-06T00:00:00Z")
    assert record["deadline"] == "15/09/2026"
    assert record["deadline_evidence_url"] == candidate.official_source_url


def test_unclassified_candidate_is_skipped_before_groq():
    session = EmptySession()
    result = GroqExtractor(api_key="test", session=session).extract_many([{
        "record_classification": "guidance_page",
        "official_source_url": "https://agency.example/how-to-apply",
        "source_text": "Call for proposals guidance",
    }])
    assert not result.records and not result.errors
    assert len(result.skipped) == 1
    assert session.calls == []


def test_json_parser_accepts_fenced_object_and_reports_malformed_content():
    assert GroqExtractor._parse_json_content('```json\n{"a": 1}\n```') == {"a": 1}
    assert GroqExtractor._parse_json_content('prefix {"b": 2} suffix') == {"b": 2}
    with pytest.raises(ValueError, match="malformed JSON"):
        GroqExtractor._parse_json_content("not json")


def test_groq_zero_usage_is_distinguished_from_missing_usage_metadata():
    unavailable = GroqExtractor(api_key="test", session=OneResponseSession(
        UsageResponse({"error": {"message": "bad request"}}, status=400)), max_retries=0)
    with pytest.raises(RuntimeError):
        unavailable._post({})
    assert unavailable.usage_metadata_available is False

    zero = GroqExtractor(api_key="test", session=OneResponseSession(
        UsageResponse({"usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}})))
    zero._post({})
    assert zero.usage_metadata_available is True
    assert zero.usage["total_tokens"] == 0


def test_extraction_requires_evidence_and_matches_configured_provider():
    candidate = {
        "source_agency": "Test Provider",
        "official_source_url": "https://agency.example/calls/call-1",
        "source_text": "Research Grant Call. Eligible universities may apply. Funding up to $50,000.",
    }
    data = {
        "is_opportunity": True, "title": "Research Grant Call", "agency": "Different Agency",
        "official_source_url": candidate["official_source_url"], "summary": None,
        "announced_date": None, "deadline": None, "eligibility": "Eligible universities may apply.",
        "funding_amount": "$50,000", "status": "unknown", "title_evidence": "Research Grant Call",
        "summary_evidence": None, "announced_date_evidence": None, "deadline_evidence": None,
        "eligibility_evidence": "Eligible universities may apply.",
        "funding_amount_evidence": "Funding up to $50,000.", "status_evidence": None,
    }
    with pytest.raises(ValueError, match="configured provider"):
        GroqExtractor.validate(data, candidate)
    data["agency"] = "Test Provider"
    data["funding_amount_evidence"] = "unquoted amount"
    result = GroqExtractor.validate(data, candidate)
    assert result["eligibility"] == "Eligible universities may apply."
    assert result["funding_amount"] is None
    assert result["deadline"] is None

    # A real amount supported by a verbatim source quote is retained.
    candidate["source_text"] = (
        "Research Grant Call. Eligible universities may apply. Funding up to ?10 lakh."
    )
    data["funding_amount"] = "?10 lakh"
    data["funding_amount_evidence"] = "Funding up to ?10 lakh."
    result = GroqExtractor.validate(data, candidate)
    assert result["funding_amount"] == "?10 lakh"

    # Descriptive prose is not a monetary amount, even when quoted exactly.
    candidate["source_text"] = (
        "Research Grant Call. Eligible universities may apply. "
        "The funding package includes mentorship and laboratory access."
    )
    data["funding_amount"] = "Mentorship and laboratory access"
    data["funding_amount_evidence"] = (
        "The funding package includes mentorship and laboratory access."
    )
    result = GroqExtractor.validate(data, candidate)
    assert result["funding_amount"] is None

    # A numeric value not present in the quoted evidence must be rejected.
    candidate["source_text"] = (
        "Research Grant Call. Eligible universities may apply. Funding up to $50,000."
    )
    data["funding_amount"] = "$60,000"
    data["funding_amount_evidence"] = "Funding up to $50,000."
    result = GroqExtractor.validate(data, candidate)
    assert result["funding_amount"] is None


def test_same_title_different_calls_are_preserved_and_flagged_for_review():
    provider = next(p for p in registered_providers() if p["provider_id"] == "US-NSF")
    base = {
        "source_provider_id": provider["provider_id"], "title": "Research Call",
        "opportunity_identity": "us-nsf:research-call:a", "official_detail_url": "https://nsf.gov/calls/a",
        "official_source_url": "https://nsf.gov/calls/a",
    }
    another = dict(base, opportunity_identity="us-nsf:research-call:b",
                   official_detail_url="https://nsf.gov/calls/b", official_source_url="https://nsf.gov/calls/b")
    rows = deduplicate([base, another])
    assert len(rows) == 2
    assert rows[1]["deduplication_review"] is True
    assert rows[1]["deduplication_review_reason"] == "same_provider_title_different_canonical_url"


def test_tracker_preserves_quality_fields_and_manual_review_flag(tmp_path):
    db = tmp_path / "quality.sqlite3"
    tracker = ChangeTracker(db)
    tracker.apply({
        "title": "Research Call", "source_agency": "Test Provider",
        "official_source_url": "https://agency.example/calls/1",
        "source_provider_id": "TEST", "official_detail_url": "https://agency.example/calls/1",
        "opportunity_identity": "test:research-call:1", "canonical_opportunity_identity": "test:research-call:1",
        "record_classification": "individual_opportunity", "eligibility": "Universities may apply",
        "funding_amount": "$50,000", "funding_amount_evidence_url": "https://agency.example/calls/1",
        "deduplication_review": True, "deduplication_review_reason": "same_title_different_url",
        "title_evidence": "Research Call", "summary_evidence": "Source details",
    })
    with connect(db) as con:
        row = con.execute("select eligibility,funding_amount,funding_amount_evidence_url,deduplication_review,deduplication_review_reason from opportunity_registry_metadata").fetchone()
    assert tuple(row) == ("Universities may apply", "$50,000", "https://agency.example/calls/1", 1, "same_title_different_url")


def test_same_title_existing_record_is_flagged_not_merged(tmp_path):
    db = tmp_path / "dedup-review.sqlite3"
    tracker = ChangeTracker(db)
    tracker.apply({"title": "Research Call", "official_source_url": "https://agency.example/calls/old",
                   "source_provider_id": "TEST", "official_detail_url": "https://agency.example/calls/old"})
    candidate = {"title": "Research Call", "official_source_url": "https://agency.example/calls/new",
                 "official_detail_url": "https://agency.example/calls/new", "source_provider_id": "TEST",
                 "opportunity_identity": "test:research-call:new",
                 "canonical_opportunity_identity": "test:research-call:new"}
    assert _database_match(candidate, db) is False
    assert candidate["deduplication_review"] is True


def test_phase77_runner_uses_all_configured_providers_and_global_five_call_budget(monkeypatch, tmp_path):
    captured = {}

    def fake_run(batch, prefix, db_path, **kwargs):
        captured.update(batch=batch, prefix=prefix, db_path=db_path, **kwargs)
        return {"batch": batch}

    monkeypatch.setattr(live_collection, "_run_batch", fake_run)
    result = live_collection.run_quality_improvement(tmp_path / "offline.sqlite3", extraction_budget=5)
    assert result == {"batch": "all_configured"}
    assert captured["provider_ids"] == {
        p["provider_id"] for p in registered_providers()
        if p.get("verification_status") == "verified"
    }
    assert "IN-NAT-ICAR" not in captured["provider_ids"]
    assert captured["max_pages_per_provider"] == 3
    assert captured["max_extractions"] == 5
    assert captured["groq_max_retries"] == 0


def test_phase77_runner_rejects_budget_above_five():
    with pytest.raises(ValueError, match="between 0 and 5"):
        live_collection.run_quality_improvement(extraction_budget=6)


def test_scraper_honors_three_candidate_detail_page_cap():
    listing = "https://agency.example/funding"
    detail_urls = [f"https://agency.example/calls/call-{i}" for i in range(4)]

    class FixtureResponse:
        def __init__(self, text, url):
            self.text, self.url, self.status_code = text, url, 200
            self.headers = {"Content-Type": "text/html"}

        def raise_for_status(self):
            return None

    class FixtureSession:
        headers = {}

        def get(self, url, **kwargs):
            if url == listing:
                links = "".join(f'<a href="{url}">Call for Proposals {i}</a>'
                                for i, url in enumerate(detail_urls))
                return FixtureResponse(links, listing)
            if url not in detail_urls[:3]:
                raise AssertionError("source page cap exceeded")
            return FixtureResponse("<h1>Research Call</h1><main>Call for proposals for funding.</main>", url)

    scraper = FundingScraper(session=FixtureSession())
    rows = scraper.scrape_source({"name": "Test", "provider_id": "TEST", "url": listing},
                                 max_source_pages=3)
    assert len(rows) == 3
    assert scraper.discovered_count == 3

