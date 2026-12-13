"""Offline robots preflight and redirect policy regressions."""
import json

import pytest
import requests

import main
from radar_patch.robots import preflight
from services.live_collection import RobotsDenied, RobotsRateLimitedSession


class Response:
    def __init__(self, status=200, text="", url="", headers=None):
        self.status_code = status
        self.text = text
        self.url = url
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class MockHTTP:
    def __init__(self, routes):
        self.routes = routes
        self.headers = {}
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        result = self.routes.get(url)
        if isinstance(result, Exception):
            raise result
        if result is None:
            raise AssertionError(f"Unexpected mocked HTTP request: {url}")
        return result


def gate(routes, *, max_redirects=5):
    return RobotsRateLimitedSession(delay_seconds=0, session=MockHTTP(routes),
                                    max_redirects=max_redirects)


def robots(text, origin="https://agency.test", status=200, headers=None):
    return Response(status=status, text=text, url=f"{origin}/robots.txt", headers=headers)


def test_explicitly_allowed_robots_path_uses_matching_user_agent():
    http = MockHTTP({
        "https://agency.test/robots.txt": robots(
            "User-agent: FundingRadarAI\nAllow: /cfp.php\nDisallow: /private\n"
            "User-agent: *\nDisallow: /"),
    })
    policy = RobotsRateLimitedSession(delay_seconds=0, session=http)

    result = policy.diagnose("https://agency.test/cfp.php", "IN-NAT-BIRAC")
    assert result["decision"] == "allow"
    assert result["reason"] == "robots_rule_allowed"
    assert result["robots_url"] == "https://agency.test/robots.txt"
    assert result["http_status"] == 200
    assert policy.check("https://agency.test/private") == "deny"


def test_explicitly_disallowed_path_fails_closed_with_status_and_reason():
    policy = gate({
        "https://agency.test/robots.txt": robots("User-agent: *\nDisallow: /cfp.php\n"),
    })
    result = policy.diagnose("https://agency.test/cfp.php", "IN-NAT-BIRAC")
    assert result == {
        "provider_id": "IN-NAT-BIRAC",
        "requested_url": "https://agency.test/cfp.php",
        "robots_url": "https://agency.test/robots.txt",
        "robots_response_url": "https://agency.test/robots.txt",
        "http_status": 200,
        "decision": "deny",
        "reason": "robots_rule_disallowed",
    }


def test_robots_connection_failure_is_unknown_and_never_allowed():
    policy = gate({"https://agency.test/robots.txt": requests.ConnectionError("offline fixture")})
    result = policy.diagnose("https://agency.test/cfp.php", "IN-NAT-BIRAC")
    assert result["decision"] == "unknown"
    assert result["http_status"] is None
    assert result["reason"] == "robots_connection_failure:ConnectionError"


def test_transient_robots_timeout_retries_then_allows_only_after_policy_is_read():
    class FlakyHTTP:
        def __init__(self):
            self.headers = {}
            self.calls = 0

        def get(self, url, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise requests.ConnectTimeout("temporary network timeout")
            return robots("User-agent: *\nAllow: /\n")

    http = FlakyHTTP()
    policy = RobotsRateLimitedSession(
        delay_seconds=0, session=http, robots_retries=1, retry_backoff=0)

    result = policy.diagnose("https://agency.test/cfp.php", "IN-NAT-BIRAC")

    assert result["decision"] == "allow"
    assert result["reason"] == "robots_rule_allowed"
    assert http.calls == 2


def test_retries_exhausted_keep_robots_policy_unknown():
    class OfflineHTTP:
        def __init__(self):
            self.headers = {}
            self.calls = 0

        def get(self, url, **kwargs):
            self.calls += 1
            raise requests.ConnectTimeout("network remains unavailable")

    http = OfflineHTTP()
    policy = RobotsRateLimitedSession(
        delay_seconds=0, session=http, robots_retries=2, retry_backoff=0)

    result = policy.diagnose("https://agency.test/cfp.php", "IN-NAT-BIRAC")

    assert result["decision"] == "unknown"
    assert result["reason"] == "robots_connection_failure:ConnectTimeout"
    assert http.calls == 3


def test_non_robots_html_returned_with_http_200_fails_closed():
    policy = gate({"https://agency.test/robots.txt": robots("<html><body>Access denied</body></html>")})
    result = policy.diagnose("https://agency.test/cfp.php")
    assert result["decision"] == "unknown"
    assert result["http_status"] == 200
    assert result["reason"] == "robots_malformed_content"


@pytest.mark.parametrize("status", [403, 429, 500])
def test_unexpected_robots_http_status_is_unknown_and_fails_closed(status):
    policy = gate({"https://agency.test/robots.txt": robots("", status=status)})
    result = policy.diagnose("https://agency.test/cfp.php", "IN-NAT-BIRAC")
    assert result["decision"] == "unknown"
    assert result["http_status"] == status
    assert result["reason"] == f"robots_unexpected_http_status:{status}"


def test_robots_redirect_is_followed_for_original_origin_and_downgrade_is_blocked():
    policy = gate({
        "https://agency.test/robots.txt": Response(
            status=302, url="https://agency.test/robots.txt",
            headers={"Location": "https://cdn.test/policies/agency-robots.txt"}),
        "https://cdn.test/policies/agency-robots.txt": robots(
            "User-agent: *\nDisallow: /blocked\n", origin="https://cdn.test"),
    })
    assert policy.check("https://agency.test/allowed") == "allow"
    assert policy.check("https://agency.test/blocked/cfp.php") == "deny"
    diagnostic = policy.diagnose("https://agency.test/blocked/cfp.php")
    assert diagnostic["robots_url"] == "https://agency.test/robots.txt"
    assert diagnostic["robots_response_url"] == "https://cdn.test/policies/agency-robots.txt"

    downgrade = gate({
        "https://agency.test/robots.txt": Response(
            status=301, url="https://agency.test/robots.txt",
            headers={"Location": "http://agency.test/robots.txt"}),
    })
    result = downgrade.diagnose("https://agency.test/cfp.php")
    assert result["decision"] == "unknown"
    assert result["reason"] == "robots_https_downgrade_blocked"


def test_content_redirect_checks_host_and_robots_policy_at_every_origin():
    routes = {
        "https://agency.test/robots.txt": robots("User-agent: *\nDisallow: /blocked\n"),
        "https://agency.test/start": Response(
            status=302, url="https://agency.test/start", headers={"Location": "https://portal.test/call"}),
        "https://portal.test/robots.txt": robots("User-agent: *\nAllow: /call\n", "https://portal.test"),
        "https://portal.test/call": Response(status=200, text="call", url="https://portal.test/call"),
    }
    policy = gate(routes)
    result = policy.get_checked("https://agency.test/start", listing_url="https://agency.test/list",
                                provider_id="P", allowed_hosts=("portal.test",))
    assert result.status_code == 200
    assert [url for url, _ in policy._session.calls] == [
        "https://agency.test/robots.txt", "https://agency.test/start",
        "https://portal.test/robots.txt", "https://portal.test/call"]
    assert policy.policy_diagnostics[-1]["requested_url"] == "https://portal.test/call"


def test_cross_origin_redirect_without_provider_allowlist_is_not_followed():
    policy = gate({
        "https://agency.test/robots.txt": robots("User-agent: *\nAllow: /\nDisallow: /private\n"),
        "https://agency.test/start": Response(
            status=302, url="https://agency.test/start", headers={"Location": "https://other.test/call"}),
    })
    with pytest.raises(RobotsDenied, match="redirect_host_not_allowlisted"):
        policy.get_checked("https://agency.test/start", listing_url="https://agency.test/list",
                           provider_id="P")
    assert all("other.test" not in url for url, _ in policy._session.calls)
    diagnostic = policy.policy_diagnostics[-1]
    assert diagnostic["decision"] == "external"
    assert diagnostic["http_status"] == 302


def test_redirect_destination_disallowed_by_its_own_robots_file_is_not_fetched():
    policy = gate({
        "https://agency.test/robots.txt": robots("User-agent: *\nAllow: /\nDisallow: /private\n"),
        "https://agency.test/start": Response(
            status=302, url="https://agency.test/start", headers={"Location": "/private/call"}),
    })
    with pytest.raises(RobotsDenied, match="robots_rule_disallowed"):
        policy.get_checked("https://agency.test/start", listing_url="https://agency.test/list", provider_id="P")
    assert all("private/call" not in url for url, _ in policy._session.calls)


def test_preflight_host_mismatch_does_not_fetch_robots():
    policy = gate({})
    decision, reason = preflight(policy, "https://other.test/call", "https://agency.test/list")
    assert decision == "external"
    assert reason == "requested_host_not_in_provider_allowlist"
    assert policy._session.calls == []


def test_birac_preview_preflight_regression_with_mocked_http_only(tmp_path, monkeypatch):
    provider = {
        "provider_id": "IN-NAT-BIRAC", "provider_name": "Biotechnology Industry Research Assistance Council",
        "verification_status": "verified", "url": "https://www.birac.nic.in/cfp.php",
        "official_homepage": "https://birac.nic.in/", "official_funding_page": "https://www.birac.nic.in/cfp.php",
        "batch": "india_national", "scraper_name": "BIRAC",
    }
    cfp = provider["url"]
    detail = "https://www.birac.nic.in/desc_new.php?id=fixture"
    http = MockHTTP({
        "https://www.birac.nic.in/robots.txt": robots(
            "User-agent: FundingRadarAI\nDisallow: /\nAllow: /cfp.php\nAllow: /desc_new.php"),
        cfp: Response(status=200, text='<a href="/desc_new.php?id=fixture">Call for Proposals: BIG</a>', url=cfp),
        detail: Response(status=200, text=(
            "<h1>BIRAC BIG Grant Call</h1><main>BIRAC invites applications for BIG grant. "
            "Call for proposals. Applications invited. Eligible startups may apply. "
            "Deadline 31 January 2027.</main>"), url=detail),
    })
    session = RobotsRateLimitedSession(delay_seconds=0, session=http)
    monkeypatch.setattr(main, "registered_providers", lambda: [provider])
    monkeypatch.setattr(main, "RobotsRateLimitedSession", lambda **_kwargs: session)
    monkeypatch.setattr(main, "ChangeTracker", lambda *_: pytest.fail("preview must not initialize SQLite"))
    monkeypatch.setattr(main, "connect", lambda *_: pytest.fail("preview must not open SQLite"))
    monkeypatch.setattr(main, "initialize_adapter", lambda *_: pytest.fail("preview must not migrate SQLite"))
    monkeypatch.setattr(main, "GroqExtractor", lambda **_kwargs: pytest.fail("preview must not initialize Groq"))
    monkeypatch.setattr(main, "process_candidate", lambda *_a, **_k: pytest.fail("preview must not extract"))
    monkeypatch.setattr(main, "TelegramNotifier", lambda **_kwargs: pytest.fail("preview must not initialize Telegram"))

    result = main.run_pipeline(db_path=tmp_path / "no-production.sqlite3", state_dir=tmp_path / "runs",
                               provider_ids={"IN-NAT-BIRAC"}, preview=True)
    assert result["failed"] == 0
    assert result["groq_requests"] == result["notified"] == 0
    assert [row["official_source_url"] for row in result["candidates"]] == [detail]
    assert not (tmp_path / "no-production.sqlite3").exists()
    assert [url for url, _ in http.calls].count("https://www.birac.nic.in/robots.txt") == 1


def test_birac_block_diagnostic_records_provider_url_policy_and_status(tmp_path, monkeypatch):
    provider = {
        "provider_id": "IN-NAT-BIRAC", "provider_name": "BIRAC",
        "verification_status": "verified", "url": "https://www.birac.nic.in/cfp.php",
        "official_homepage": "https://birac.nic.in/", "official_funding_page": "https://www.birac.nic.in/cfp.php",
        "batch": "india_national", "scraper_name": "BIRAC",
    }
    http = MockHTTP({
        "https://www.birac.nic.in/robots.txt": robots(
            "User-agent: *\nDisallow: /cfp.php\n"),
    })
    session = RobotsRateLimitedSession(delay_seconds=0, session=http)
    monkeypatch.setattr(main, "registered_providers", lambda: [provider])
    monkeypatch.setattr(main, "RobotsRateLimitedSession", lambda **_kwargs: session)
    monkeypatch.setattr(main, "ChangeTracker", lambda *_: pytest.fail("preview must not initialize SQLite"))
    monkeypatch.setattr(main, "connect", lambda *_: pytest.fail("preview must not open SQLite"))
    monkeypatch.setattr(main, "GroqExtractor", lambda **_kwargs: pytest.fail("preview must not initialize Groq"))
    monkeypatch.setattr(main, "TelegramNotifier", lambda **_kwargs: pytest.fail("preview must not initialize Telegram"))

    result = main.run_pipeline(db_path=tmp_path / "no-db.sqlite3", state_dir=tmp_path / "blocked-runs",
                               provider_ids={"IN-NAT-BIRAC"}, preview=True)
    diagnostic_path = tmp_path / "blocked-runs" / f"{result['run_id']}-diagnostics.json"
    diagnostic = json.loads(diagnostic_path.read_text(encoding="utf-8"))

    assert result["failed"] == 1
    assert diagnostic["preflight"] == [{
        "provider_id": "IN-NAT-BIRAC",
        "requested_url": "https://www.birac.nic.in/cfp.php",
        "robots_url": "https://www.birac.nic.in/robots.txt",
        "robots_response_url": "https://www.birac.nic.in/robots.txt",
        "http_status": 200,
        "decision": "deny",
        "reason": "robots_rule_disallowed",
    }]
    assert "preflight_blocked" in diagnostic["failed"][0]["error"]
    assert not (tmp_path / "no-db.sqlite3").exists()
    assert [url for url, _ in http.calls] == ["https://www.birac.nic.in/robots.txt"]


def test_preflight_diagnostic_redacts_secret_query_values():
    diagnostic = RobotsRateLimitedSession._safe_url(
        "https://user:secret@agency.test/call?id=77&access_token=private&token=hidden")
    assert diagnostic == "https://agency.test/call?id=77&access_token=%5Bredacted%5D&token=%5Bredacted%5D"


def test_http_429_retries_and_respects_retry_after(monkeypatch):
    class SequenceHTTP:
        def __init__(self):
            self.headers = {}
            self.calls = []

        def get(self, url, **kwargs):
            self.calls.append(url)
            if url.endswith("/robots.txt"):
                return robots("User-agent: *\\nAllow: /\\n")
            if len([call for call in self.calls if call.endswith("/call")]) == 1:
                return Response(
                    status=429,
                    headers={"Retry-After": "2"},
                )
            return Response(status=200, text="funding call", url=url)

    http = SequenceHTTP()
    sleeps = []
    monkeypatch.setattr(
        "services.live_collection.time.sleep",
        lambda seconds: sleeps.append(seconds),
    )

    policy = RobotsRateLimitedSession(
        delay_seconds=0,
        session=http,
        http_retries=1,
        max_retry_after=5,
    )

    result = policy.get_checked(
        "https://agency.test/call",
        listing_url="https://agency.test/list",
    )

    assert result.status_code == 200
    assert http.calls.count("https://agency.test/call") == 2
    assert 2.0 in sleeps
