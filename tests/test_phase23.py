"""Focused regression tests for Phase 2 discovery and Phase 3 Groq handling."""
import json
import os
import unittest
from unittest.mock import patch

import requests

from scrapers.funding_scraper import FundingScraper
from services.groq_extractor import GroqExtractor, NotOpportunityError


class FakeResponse:
    def __init__(self, status=200, payload=None, text="", headers=None, url=None):
        self.status_code = status
        self._payload = payload
        self.text = text or (json.dumps(payload) if payload is not None else "")
        self.headers = headers or {}
        self.url = url
        self.ok = 200 <= status < 400

    def raise_for_status(self):
        if not self.ok:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON")
        return self._payload


class RoutingSession:
    def __init__(self, mapping):
        self.mapping = mapping
        self.headers = {}

    def get(self, url, **kwargs):
        result = self.mapping[url]
        if callable(result):
            result = result(url)
        return result


class QueueSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class Phase23Tests(unittest.TestCase):
    def test_empty_model_environment_uses_default(self):
        with patch.dict(os.environ, {"GROQ_MODEL": ""}):
            extractor = GroqExtractor(api_key="test", session=QueueSession([]))
        self.assertEqual(extractor.model, "openai/gpt-oss-20b")

    def test_anrf_category_page_is_skipped(self):
        scraper = FundingScraper(session=RoutingSession({}))
        candidate = scraper._candidate_from_link(
            "ANRF", "Inclusive Growth", "https://anrf.gov.in/programs/Inclusive_Growth",
            "https://anrf.gov.in/",
        )
        self.assertIsNone(candidate)
        self.assertEqual(scraper.skipped[-1]["reason"], "navigation_news_profile_or_category")

    def test_birac_listing_yields_call_detail_not_listing(self):
        root = "https://birac.nic.in/"
        listing = "https://birac.nic.in/cfp.php"
        detail = "https://birac.nic.in/desc_new.php?id=42"
        root_html = '<a href="/cfp.php">Call for Proposals</a>'
        listing_html = '<a href="desc_new.php?id=42">Call for Proposals: Bio Grant</a>'
        detail_html = '<h1>Bio Grant Call</h1><main>Call for proposals. Applications are invited for this funding opportunity.</main>'
        session = RoutingSession({
            root: FakeResponse(text=root_html, url=root),
            listing: FakeResponse(text=listing_html, url=listing),
            detail: FakeResponse(text=detail_html, url=detail),
        })
        scraper = FundingScraper(session=session)
        rows = scraper.scrape_source({"name": "BIRAC", "url": root})
        self.assertEqual([row.official_source_url for row in rows], [detail])
        self.assertNotIn(listing, [row.official_source_url for row in rows])
        self.assertIn("Applications are invited", rows[0].source_text)

    def test_duplicate_candidate_urls_are_canonicalized(self):
        root = "https://birac.nic.in/"
        listing = "https://birac.nic.in/cfp.php"
        detail = "https://birac.nic.in/desc_new.php?id=42"
        root_html = '<a href="/cfp.php">Calls</a>'
        listing_html = ('<a href="desc_new.php?id=42&utm_source=x">Call one</a>'
                        '<a href="/desc_new.php?id=42">Call one duplicate</a>')
        detail_html = '<h1>Bio Grant</h1><main>Call for proposals for this grant.</main>'
        session = RoutingSession({
            root: FakeResponse(text=root_html, url=root),
            listing: FakeResponse(text=listing_html, url=listing),
            detail: FakeResponse(text=detail_html, url=detail),
            "https://birac.nic.in/desc_new.php?id=42&utm_source=x": FakeResponse(text=detail_html, url=detail),
        })
        rows = FundingScraper(session=session).scrape_source({"name": "BIRAC", "url": root})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].official_source_url, detail)

    def test_groq_400_preserves_actual_error_and_does_not_retry(self):
        session = QueueSession([FakeResponse(400,
            {"error": {"code": "json_validate_failed", "message": "invalid generated JSON"}})])
        extractor = GroqExtractor(api_key="test", session=session, max_retries=3,
                                   sleep=lambda _: self.fail("400 must not sleep or retry"))
        candidate = {"official_source_url": "https://agency.gov/call/1", "source_text": "Call for proposals"}
        with self.assertRaisesRegex(RuntimeError, "json_validate_failed"):
            extractor.extract(candidate)
        self.assertEqual(len(session.calls), 1)

    def test_groq_429_respects_retry_after_then_succeeds(self):
        success = FakeResponse(payload={"choices": [{"message": {"content": "{}"}}]})
        session = QueueSession([
            FakeResponse(429, {"error": {"message": "rate limited"}}, headers={"Retry-After": "3"}),
            FakeResponse(429, {"error": {"message": "rate limited"}}), success,
        ])
        delays = []
        extractor = GroqExtractor(api_key="test", session=session, max_retries=3,
                                   backoff_factor=2, sleep=delays.append)
        response = extractor._post({"model": "test"})
        self.assertIs(response, success)
        self.assertEqual(len(session.calls), 3)
        self.assertEqual(delays, [3.0, 4])

    def test_network_timeout_uses_controlled_backoff(self):
        session = QueueSession([requests.Timeout("slow"), requests.Timeout("slow")])
        delays = []
        extractor = GroqExtractor(api_key="test", session=session, max_retries=1,
                                   backoff_factor=0.5, sleep=delays.append)
        with self.assertRaisesRegex(RuntimeError, "network error"):
            extractor._post({"model": "test"})
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(delays, [0.5])

    def test_missing_deadline_and_historical_call_stay_unknown(self):
        source = "Historical grant call. Applications are invited in the 2023 call."
        candidate = {"agency": "Agency", "official_source_url": "https://agency.gov/calls/old",
                     "source_text": source}
        data = {"is_opportunity": True, "title": "Historical grant call", "agency": "Agency",
                "official_source_url": candidate["official_source_url"], "summary": None,
                "announced_date": None, "deadline": "2023-01-01", "status": "closed",
                "title_evidence": "Historical grant call", "summary_evidence": None,
                "date_evidence": None, "status_evidence": None}
        result = GroqExtractor.validate(data, candidate)
        self.assertIsNone(result["deadline"])
        self.assertIsNone(result["announced_date"])
        self.assertIsNone(result["date_evidence"])
        self.assertEqual(result["status"], "unknown")
        self.assertIsNone(result["status_evidence"])

    def test_non_opportunity_candidate_is_skipped_before_api_call(self):
        session = QueueSession([])
        extractor = GroqExtractor(api_key="test", session=session)
        result = extractor.extract_many([{
            "agency": "ANRF", "official_source_url": "https://anrf.gov.in/programs/all-programs",
            "title": "All Programs", "source_text": "Programme categories",
        }])
        self.assertEqual(result.records, [])
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.skipped), 1)
        self.assertEqual(session.calls, [])


if __name__ == "__main__":
    unittest.main()
