"""Offline Phase 7.3 registry discovery fixtures (one provider per batch)."""
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest
import requests

from services.change_tracker import ChangeTracker
from services.registry_discovery import RegistryDiscovery, registered_providers, classify_page, _evidence, _funding_types
from scrapers.funding_scraper import FundingScraper, ScrapedCandidate
from storage.database import connect


class FixtureResponse:
    def __init__(self, text: str, url: str, status: int = 200):
        self.text = text
        self.url = url
        self.status_code = status
        self.headers = {"Content-Type": "text/html"}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class FixtureSession:
    def __init__(self, routes):
        self.routes = routes
        self.headers = {}
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(url)
        return self.routes[url]

    def check(self, _url):
        return "allow"


def provider_for(batch):
    preferred = {"india_national": "IN-NAT-DST", "india_state": "IN-OD-STARTUP-ODISHA",
                 "international": "US-NSF"}
    return next(provider for provider in registered_providers()
                if provider["batch"] == batch and provider["provider_id"] == preferred[batch])


def programme_fixture(provider, link_markup, child_routes=None):
    listing = provider["url"]
    parts = urlsplit(listing)
    parent = f"{parts.scheme}://{parts.netloc}/fixture/programme"
    routes = {
        listing: FixtureResponse('<a href="/fixture/programme">Funding programme</a>', listing),
        parent: FixtureResponse(
            "<h1>Startup Funding Scheme</h1><main>Call for applications and funding scheme. "
            "Eligible startups may receive funding.</main>" + link_markup, parent),
    }
    routes.update(child_routes or {})
    return listing, parent, routes


@pytest.mark.parametrize("batch", ["india_national", "india_state", "international"])
def test_registry_batch_discovers_detail_page_and_preserves_unknowns(batch):
    provider = provider_for(batch)
    listing = provider["url"]
    detail = f"{urlsplit(listing).scheme}://{urlsplit(listing).netloc}/fixture/call-1"
    routes = {
        listing: FixtureResponse(
            '<a href="/fixture/call-1">Call for Proposals detail</a>'
            '<a href="/news/latest">News</a>', listing),
        detail: FixtureResponse(
            "<h1>Batch-specific Research Fellowship</h1>"
            "<main>Call for proposals. Eligible applicants are research institutions. "
            "No deadline or current status is stated.</main>", detail),
    }
    scraper = FundingScraper(session=FixtureSession(routes))
    records = RegistryDiscovery(scraper=scraper).discover_provider(
        provider, discovered_at="2026-12-06T00:00:00+00:00")

    assert len(records) == 1
    record = records[0]
    assert record["source_provider_id"] == provider["provider_id"]
    assert record["official_detail_url"] == detail
    assert record["discovered_at"] == "2026-12-06T00:00:00+00:00"
    assert record["deadline"] is None
    assert record["status"] == "unknown"
    assert record["title_evidence_url"] == detail
    assert record["eligibility_evidence_url"] == detail
    assert record["deadline_evidence_url"] is None
    assert record["status_evidence_url"] is None
    assert "fellowships" in record["funding_types"]


def test_registry_deduplicates_canonical_url_and_identity(tmp_path: Path):
    provider = provider_for("india_state")
    listing = provider["url"]
    detail = f"{urlsplit(listing).scheme}://{urlsplit(listing).netloc}/fixture/call-2"
    routes = {
        listing: FixtureResponse(
            '<a href="/fixture/call-2?utm_source=a">Same call</a>'
            '<a href="/fixture/call-2?utm_medium=b">Same call duplicate</a>', listing),
        detail: FixtureResponse(
            "<h1>Startup Grant</h1><main>Call for applications. Applications are open. "
            "Eligible startups may apply. Deadline 2027/01/15.</main>", detail),
    }
    scraper = FundingScraper(session=FixtureSession(routes))
    rows = RegistryDiscovery(scraper=scraper).discover_provider(provider)
    assert len(rows) == 1

    db_path = tmp_path / "registry.sqlite3"
    tracker = ChangeTracker(db_path)
    tracker.apply(rows[0])
    duplicate = dict(rows[0], official_detail_url=detail + "?utm_campaign=duplicate",
                     official_source_url=detail + "?utm_campaign=duplicate")
    outcome = tracker.apply(duplicate)
    assert outcome["created"] is False
    with closing(connect(db_path)) as con:
        assert con.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0] == 1
        metadata = con.execute("SELECT * FROM opportunity_registry_metadata").fetchone()
    assert metadata["source_provider_id"] == provider["provider_id"]
    assert metadata["official_detail_url"] == detail
    assert metadata["status_evidence_url"] == detail
    assert metadata["deadline_evidence_url"] == detail


@pytest.mark.parametrize("provider_id", ["IN-OD-STARTUP-ODISHA", "IN-MH-MSINS"])
def test_batch2_provider_routes_emit_only_individual_calls(provider_id):
    provider = next(p for p in registered_providers() if p["provider_id"] == provider_id)
    listing = provider["url"]
    parts = urlsplit(listing)
    detail = f"{parts.scheme}://{parts.netloc}/fixture/call-2027"
    programme = f"{parts.scheme}://{parts.netloc}/fixture/programme"
    routes = {
        listing: FixtureResponse(
            '<a href="/fixture/call-2027">Call for Applications: Innovation Grant</a>'
            '<a href="/fixture/programme">Funding scheme</a>', listing),
        detail: FixtureResponse(
            "<h1>Innovation Grant Call</h1><main>Call for applications. "
            "Eligible startups may apply. Deadline 15 January 2027.</main>", detail),
        programme: FixtureResponse(
            "<h1>Startup Funding Scheme</h1><main>A programme for startup support. "
            "Call for applications and funding scheme information.</main>", programme),
    }
    scraper = FundingScraper(session=FixtureSession(routes))
    rows = RegistryDiscovery(scraper=scraper).discover_provider(provider,
                                                                  discovered_at="2026-12-06T00:00:00Z")
    assert len(rows) == 1
    assert rows[0]["official_detail_url"] == detail
    assert rows[0]["record_classification"] == "individual_opportunity"
    assert rows[0]["deadline_evidence_url"] == detail
    assert rows[0]["title_evidence_url"] == detail
    assert scraper.rejected == [{
        "provider_id": provider_id,
        "source_url": programme,
        "title": "Startup Funding Scheme",
        "classification": "programme_page",
        "rejection_reason": "non_individual_classification",
    }]


def test_navigation_and_classification_rejections_are_observable_but_individuals_survive():
    provider = provider_for("india_state")
    listing = provider["url"]
    parts = urlsplit(listing)
    nav = f"{parts.scheme}://{parts.netloc}/fixture/navigation"
    programme = f"{parts.scheme}://{parts.netloc}/fixture/programme"
    detail = f"{parts.scheme}://{parts.netloc}/fixture/call-2027"
    routes = {
        listing: FixtureResponse(
            '<a href="/fixture/navigation">Call for information</a>'
            '<a href="/fixture/programme">Funding scheme call</a>'
            '<a href="/fixture/call-2027">Call for Applications: Innovation Grant</a>', listing),
        nav: FixtureResponse("<title>About Us</title><main>General information only.</main>", nav),
        programme: FixtureResponse(
            "<h1>Startup Funding Scheme</h1><main>Call for applications and funding scheme "
            "information for startup support.</main>", programme),
        detail: FixtureResponse(
            "<h1>Innovation Grant Call</h1><main>Call for applications. Eligible startups may apply."
            " Deadline 15 January 2027.</main>", detail),
    }
    scraper = FundingScraper(session=FixtureSession(routes))
    rows = RegistryDiscovery(scraper=scraper).discover_provider(provider)

    assert [row["official_source_url"] for row in rows] == [detail]
    assert {
        "official_source_url": nav,
        "reason": "generic_navigation_page",
        "provider_id": provider["provider_id"],
        "title": "About Us",
        "classification": "irrelevant",
        "rejection_reason": "navigation_page",
    } in scraper.skipped
    assert scraper.rejected == [{
        "provider_id": provider["provider_id"],
        "source_url": programme,
        "title": "Startup Funding Scheme",
        "classification": "programme_page",
        "rejection_reason": "non_individual_classification",
    }]
    assert not any("source_text" in row or "evidence" in row
                   for row in [*scraper.skipped, *scraper.rejected])


def test_actual_fetch_failure_is_separate_from_rejection_diagnostics():
    provider = provider_for("india_state")
    listing = provider["url"]
    parts = urlsplit(listing)
    broken = f"{parts.scheme}://{parts.netloc}/fixture/call-broken"

    class FailingSession(FixtureSession):
        def get(self, url, **kwargs):
            if url == broken:
                raise requests.ConnectionError("offline fixture failure")
            return super().get(url, **kwargs)

    scraper = FundingScraper(session=FailingSession({
        listing: FixtureResponse('<a href="/fixture/call-broken">Call for Grant</a>', listing),
    }))
    assert RegistryDiscovery(scraper=scraper).discover_provider(provider) == []
    assert scraper.failures[0]["official_source_url"] == broken
    assert scraper.failures[0]["failure_type"] == "fetch_failure"
    assert not scraper.rejected


def test_programme_page_discovers_and_independently_classifies_child_call():
    provider = provider_for("india_state")
    listing = provider["url"]
    parent = f"{urlsplit(listing).scheme}://{urlsplit(listing).netloc}/fixture/programme"
    child = f"{urlsplit(listing).scheme}://{urlsplit(listing).netloc}/fixture/call-child"
    _listing, _parent, routes = programme_fixture(
        provider, '<a href="/fixture/call-child">Call for Proposals: Innovation Grant</a>',
        {child: FixtureResponse(
            "<h1>Innovation Grant Call 2027</h1><main>Call for proposals. "
            "Eligible startups may apply. Deadline 15 January 2027.</main>", child)},
    )
    session = FixtureSession(routes)
    scraper = FundingScraper(session=session)
    records = RegistryDiscovery(scraper=scraper).discover_provider(
        provider, max_source_pages=5, max_candidates=5)

    assert [row["official_source_url"] for row in records] == [child]
    assert all(row["record_classification"] == "individual_opportunity" for row in records)
    assert parent not in {row["official_source_url"] for row in records}
    assert any(row["child_url"] == child and row["classification"] == "individual_opportunity"
               and row["rejection_reason"] is None for row in scraper.child_discoveries)
    assert "Call for Proposals: Innovation Grant" in scraper.child_discoveries[-1]["anchor_text"]


def test_programme_navigation_and_cross_host_children_are_not_fetched():
    provider = provider_for("india_state")
    listing, parent, routes = programme_fixture(
        provider,
        '<a href="/fixture/about">Call for Applications</a>'
        '<a href="https://outside.example/call">Open Call for Proposals</a>'
        '<a href="/fixture/contact">Contact</a>',
    )
    session = FixtureSession(routes)
    scraper = FundingScraper(session=session)
    records = RegistryDiscovery(scraper=scraper).discover_provider(provider)

    assert records == []
    assert session.calls == [listing, parent]
    assert {row["rejection_reason"] for row in scraper.child_discoveries} == {
        "generic_or_unrelated_path", "cross_host_not_allowlisted", "generic_navigation_link"}


def test_programme_child_canonical_duplicates_and_cycles_are_bounded():
    provider = provider_for("india_state")
    listing = provider["url"]
    host = urlsplit(listing).netloc
    child = f"https://{host}/fixture/call-child"
    parent = f"https://{host}/fixture/programme"
    markup = ('<a href="/fixture/call-child?utm_source=one">Call for Proposals</a>'
              '<a href="/fixture/call-child">Call for Proposals duplicate</a>'
              '<a href="/fixture/programme">Open call</a>')
    _listing, _parent, routes = programme_fixture(
        provider, markup,
        {child: FixtureResponse(
            "<h1>Research Grant Call</h1><main>Call for proposals. Eligible institutions may apply.</main>",
            child)},
    )
    session = FixtureSession(routes)
    scraper = FundingScraper(session=session)
    rows = RegistryDiscovery(scraper=scraper).discover_provider(provider)

    assert len(rows) == 1
    assert session.calls.count(child) == 1
    reasons = [row["rejection_reason"] for row in scraper.child_discoveries]
    assert "duplicate_canonical_url" in reasons
    assert "duplicate_or_cyclic_url" in reasons
    assert parent not in [row["official_source_url"] for row in rows]


def test_programme_child_and_source_page_limits_are_enforced():
    provider = provider_for("india_state")
    listing = provider["url"]
    host = urlsplit(listing).netloc
    child1 = f"https://{host}/fixture/call-one"
    child2 = f"https://{host}/fixture/call-two"
    markup = ('<a href="/fixture/call-one">Call for Applications one</a>'
              '<a href="/fixture/call-two">Call for Applications two</a>')
    child_response = lambda url: FixtureResponse(
        "<h1>Innovation Grant Call</h1><main>Call for applications. Eligible startups may apply.</main>", url)
    _listing, _parent, routes = programme_fixture(
        provider, markup, {child1: child_response(child1), child2: child_response(child2)})
    scraper = FundingScraper(session=FixtureSession(routes), max_programme_children=1)
    rows = RegistryDiscovery(scraper=scraper).discover_provider(
        provider, max_candidates=5, max_source_pages=10)
    assert len(rows) == 1
    assert scraper.discovered_count == 2
    assert "programme_child_limit" in [row["rejection_reason"] for row in scraper.child_discoveries]

    limited = FundingScraper(session=FixtureSession(routes))
    RegistryDiscovery(scraper=limited).discover_provider(
        provider, max_candidates=5, max_source_pages=1)
    assert limited.discovered_count == 1
    assert "source_page_limit" in [row["rejection_reason"] for row in limited.child_discoveries]


def test_nested_programme_discovery_is_recursive_but_stops_canonical_cycles():
    provider = provider_for("india_state")
    listing = provider["url"]
    host = urlsplit(listing).netloc
    parent = f"https://{host}/fixture/programme"
    child_programme = f"https://{host}/fixture/programme-child"
    call = f"https://{host}/fixture/call-nested"
    parent_markup = '<a href="/fixture/programme-child">Funding opportunity programme</a>'
    child_markup = ('<a href="/fixture/call-nested">Call for Applications: Research Grant</a>'
                    '<a href="/fixture/programme?utm_source=cycle">Open Call</a>')
    _listing, _parent, routes = programme_fixture(
        provider, parent_markup,
        {
            child_programme: FixtureResponse(
                "<h1>Research Funding Scheme</h1><main>Call for applications and funding scheme "
                "details.</main>" + child_markup, child_programme),
            call: FixtureResponse(
                "<h1>Research Grant Call</h1><main>Call for proposals. "
                "Eligible research institutions may apply. Deadline 2027/02/01.</main>", call),
        },
    )
    scraper = FundingScraper(session=FixtureSession(routes))
    rows = RegistryDiscovery(scraper=scraper).discover_provider(
        provider, max_source_pages=5, max_candidates=5)

    assert [row["official_source_url"] for row in rows] == [call]
    assert parent not in [row["official_source_url"] for row in rows]
    assert child_programme not in [row["official_source_url"] for row in rows]
    assert any(row["child_url"] == child_programme and row["classification"] == "programme_page"
               for row in scraper.child_discoveries)
    assert any(row["child_url"] == parent and row["rejection_reason"] == "duplicate_or_cyclic_url"
               for row in scraper.child_discoveries)


@pytest.mark.parametrize(
    ("title", "text", "expected"),
    [
        ("Startup Funding Scheme", "Call for applications and funding scheme details.", "programme_page"),
        ("Application Guidance", "How to submit a proposal.", "guidance_page"),
        ("General Information", "Contact details for the organization.", "irrelevant"),
    ],
)
def test_child_pages_must_independently_classify_as_individual(title, text, expected):
    provider = provider_for("india_state")
    listing = provider["url"]
    child = f"https://{urlsplit(listing).netloc}/fixture/call-child"
    _listing, _parent, routes = programme_fixture(
        provider, '<a href="/fixture/call-child">Call for Proposals</a>',
        {child: FixtureResponse(f"<h1>{title}</h1><main>{text}</main>", child)},
    )
    scraper = FundingScraper(session=FixtureSession(routes))
    assert RegistryDiscovery(scraper=scraper).discover_provider(provider) == []
    assert any(row["child_url"] == child and row["classification"] == expected
               and row["rejection_reason"] == "non_individual_classification"
               for row in scraper.child_discoveries)


def test_programme_child_robots_disallow_and_http_403_are_not_bypassed():
    provider = provider_for("india_state")
    listing = provider["url"]
    child = f"https://{urlsplit(listing).netloc}/fixture/call-child"
    _listing, _parent, routes = programme_fixture(
        provider, '<a href="/fixture/call-child">Call for Proposals</a>',
        {child: FixtureResponse("forbidden", child, status=403)},
    )
    session = FixtureSession(routes)
    preflight = lambda _connection, _gate, _provider, _listing_url, url: url != child
    scraper = FundingScraper(session=session, preflight=preflight)
    assert RegistryDiscovery(scraper=scraper).discover_provider(provider) == []
    assert child not in session.calls
    assert any(row["child_url"] == child and row["rejection_reason"] == "preflight_blocked"
               for row in scraper.child_discoveries)

    session = FixtureSession(routes)
    scraper = FundingScraper(session=session)
    assert RegistryDiscovery(scraper=scraper).discover_provider(provider) == []
    assert any(row.get("official_source_url") == child and row.get("failure_type") == "fetch_failure"
               for row in scraper.failures)
    assert any(row["child_url"] == child and row["rejection_reason"] == "fetch_failure"
               for row in scraper.child_discoveries)


def test_explicit_next_page_is_followed_with_a_bounded_listing_budget():
    provider = provider_for("india_national")
    listing = provider["url"]
    parts = urlsplit(listing)
    page_two = f"{parts.scheme}://{parts.netloc}/offerings/call-for-proposals?page=2"
    detail = f"{parts.scheme}://{parts.netloc}/fixture/call-page-two"
    routes = {
        listing: FixtureResponse('<a rel="next" href="?page=2">Next</a>', listing),
        page_two: FixtureResponse('<a href="/fixture/call-page-two">Call for Research Grant</a>', page_two),
        detail: FixtureResponse("<h1>Research Grant Call</h1><main>Call for proposals. "
                                "Eligible research institutions may apply.</main>", detail),
    }
    scraper = FundingScraper(session=FixtureSession(routes))
    rows = RegistryDiscovery(scraper=scraper).discover_provider(
        provider, max_candidates=2, max_source_pages=2, max_listing_pages=1)
    assert [row["official_detail_url"] for row in rows] == [detail]
    assert set(routes).issuperset(scraper._discovered_urls | {listing, page_two, detail})


def test_relevant_external_application_link_is_preserved_as_evidence_only():
    provider = provider_for("india_state")
    listing = provider["url"]
    parts = urlsplit(listing)
    detail = f"{parts.scheme}://{parts.netloc}/fixture/call-external-portal"
    application = "https://apply.example.org/secure/grant-form"
    routes = {
        listing: FixtureResponse('<a href="/fixture/call-external-portal">Call for Startup Grant</a>', listing),
        detail: FixtureResponse(
            "<h1>Startup Grant Call</h1><main>Call for applications. Eligible startups may apply."
            f'<a href="{application}">Submit application</a></main>', detail),
    }
    scraper = FundingScraper(session=FixtureSession(routes))
    rows = RegistryDiscovery(scraper=scraper).discover_provider(provider)
    assert len(rows) == 1
    assert f"Application link: Submit application {application}" in rows[0]["source_text"]
    assert application not in scraper._discovered_urls


def test_birac_listing_parses_current_row_and_fetches_only_current_detail():
    provider = next(p for p in registered_providers() if p["provider_id"] == "IN-NAT-BIRAC")
    listing = provider["url"]
    rows = ['<tr><td>BioNEST</td><td>01-12-2026</td><td>31-12-2026 05:00 PM</td>'
            '<td><a href="cfp_view.php?id=121&amp;scheme_type=9">BioNEST national call</a></td></tr>']
    for ident in range(1, 283):
        if ident == 121:
            continue
        scheme = 10 if ident in {22, 100} else 9
        rows.append(f'<tr><td>Old call {ident}</td><td>01-01-2024</td><td>31-12-2024 17:00</td>'
                    f'<td><a href="cfp_view.php?id={ident}&amp;scheme_type={scheme}">Call {ident}</a></td></tr>')
    rows.extend([
        '<tr><td>Variant</td><td>01-01-2024</td><td>31-12-2024 17:00</td>'
        '<td><a href="cfp_view.php?id=22&amp;scheme_type=11">Call variant 22</a></td></tr>',
        '<tr><td>Variant</td><td>01-01-2024</td><td>31-12-2024 17:00</td>'
        '<td><a href="cfp_view.php?id=100&amp;scheme_type=12">Call variant 100</a></td></tr>',
    ])
    html = ('<nav><a href="desc_new.php?id=89">About Us</a></nav>'
            '<table id="calls"><thead><tr><th>Call</th><th>Announcement Date</th>'
            '<th>Last Submission Date</th><th>Details</th></tr></thead><tbody>'
            + ''.join(rows) + '</tbody></table><footer>Funding calls</footer>')
    detail = "https://www.birac.nic.in/cfp_view.php?id=121&scheme_type=9"
    session = FixtureSession({
        listing: FixtureResponse(html, listing),
        detail: FixtureResponse('<title>BIRAC</title><h4>BioNEST national call</h4>'
                                        '<main>Call for proposals. Call for applications for grant funding. '
                                    'WHO CAN APPLY? Eligible incubators. '
                                'HOW TO APPLY? Submit online. '
                                '<a href="guidelines.pdf">Guidelines</a></main>', detail),
    })
    scraper = FundingScraper(session=session)
    candidates = RegistryDiscovery(scraper=scraper).discover_provider(
        provider, max_candidates=8, max_source_pages=8)

    assert scraper.birac_diagnostics["parsed_row_count"] == 284
    assert scraper.birac_diagnostics["current_row_count"] == 1
    assert scraper.birac_diagnostics["historical_row_count"] == 283
    assert len(candidates) == 1
    assert candidates[0]["title"] == "BioNEST national call"
    assert candidates[0]["official_source_url"] == detail
    assert "Last Submission Date: 31-12-2026 05:00 PM" in candidates[0]["source_text"]
    assert candidates[0]["deadline"] == "2026-12-31T17:00"
    assert "Announcement Date: 01-12-2026" in candidates[0]["source_text"]
    assert session.calls.count(listing) == 1
    assert session.calls.count(detail) == 1
    assert not any("id=89" in url for url in session.calls)
    assert all("cfp_view.php" not in url or url == detail for url in session.calls)
    identities = set(scraper.birac_diagnostics["call_identities"])
    assert len(identities) == 284
    assert len([identity for identity in identities if identity.startswith("22:")]) == 2
    assert len([identity for identity in identities if identity.startswith("100:")]) == 2



def test_jsps_e_grants_fetch_preserves_https_trailing_slash():
    provider_id = "JP-JSPS"
    requested = "https://www.jsps.go.jp/english/e-grants"
    fetch_url = requested + "/"
    session = FixtureSession({
        fetch_url: FixtureResponse(
            "<h1>KAKENHI Research Grants</h1><main>Funding call details.</main>",
            fetch_url),
    })
    scraper = FundingScraper(session=session)

    candidate = scraper._candidate_from_link(
        "JSPS", "KAKENHI funding opportunity", requested, requested,
        require_call=False, provider_id=provider_id, listing_url=requested)

    assert candidate is not None
    assert session.calls == [fetch_url]
    assert candidate.official_source_url == requested


def test_jsps_advisory_child_is_rejected_without_http_request():
    provider = {
        "provider_id": "JP-JSPS", "provider_name": "JSPS",
        "scraper_name": "JSPS", "url": "https://www.jsps.go.jp/english/",
    }
    parent = provider["url"]
    advisory = "https://www.jsps.go.jp/english/e-organization/advisory"
    scraper = FundingScraper(session=FixtureSession({}))
    scraper._page_links[scraper.canonical_url(parent)] = [
        ("Funding organization advisory", advisory),
    ]
    scraper._discovered_urls.add(scraper.canonical_url(parent))

    assert scraper.discover_programme_children(provider, parent) == []
    assert scraper.session.calls == []
    assert scraper.child_discoveries[0]["rejection_reason"] == "non_funding_organization_page"


def test_jsps_programme_children_keep_canonical_duplicate_detection():
    provider = {
        "provider_id": "JP-JSPS", "provider_name": "JSPS",
        "scraper_name": "JSPS", "url": "https://www.jsps.go.jp/english/",
    }
    parent = "https://www.jsps.go.jp/english/research"
    canonical_child = "https://www.jsps.go.jp/english/e-grants"
    fetch_child = canonical_child + "/"
    scraper = FundingScraper(session=FixtureSession({
        fetch_child: FixtureResponse(
            "<h1>KAKENHI Research Grants</h1><main>Funding details.</main>",
            fetch_child),
    }))
    scraper._page_links[scraper.canonical_url(parent)] = [
        ("KAKENHI call for applications", canonical_child + "?utm_source=one"),
        ("KAKENHI funding call duplicate", fetch_child),
    ]
    scraper._discovered_urls.add(scraper.canonical_url(parent))

    children = scraper.discover_programme_children(provider, parent)

    assert len(children) == 1
    assert scraper.session.calls == [fetch_child]


def test_non_jsps_provider_keeps_canonical_fetch_url_behavior():
    requested = "https://agency.example/english/e-grants/"
    canonical = "https://agency.example/english/e-grants"
    session = FixtureSession({
        canonical: FixtureResponse("<h1>Funding Page</h1><main>Funding details.</main>", canonical),
    })
    scraper = FundingScraper(session=session)

    candidate = scraper._candidate_from_link(
        "Agency", "Funding information", requested, "https://agency.example/",
        require_call=False, provider_id="IN-NAT-DST")

    assert candidate is not None
    assert session.calls == [canonical]



@pytest.mark.parametrize("url", [
    "https://www.ukri.org/opportunity/",
    "https://www.ukri.org/opportunity/?keywords=AI",
    "https://www.ukri.org/opportunity/page/2/",
    "https://www.ukri.org/opportunity/page/12/?filter=open",
])
def test_ukri_funding_finder_routes_are_listing_pages(url):
    assert classify_page("UK-UKRI", url, "Funding finder",
                         "Search funding opportunities") == "listing_page"


def test_ukri_opportunity_detail_is_not_misclassified_as_listing():
    result = classify_page(
        "UK-UKRI",
        "https://www.ukri.org/opportunity/example-research-call/",
        "Example research funding call",
        "UKRI invites applications. Call for proposals. Funding opportunity.",
    )
    assert result == "individual_opportunity"


@pytest.mark.parametrize("source_text,expected", [
    ("Last Submission Date: 31-12-2026 05:00 PM", "2026-12-31T17:00"),
    ("Last Submission Date: 31-12-2026 05:00 AM", "2026-12-31T05:00"),
    ("Last Submission Date: 31-12-2026 12:00 AM", "2026-12-31T00:00"),
    ("Last Submission Date: 31-12-2026 12:00 PM", "2026-12-31T12:00"),
    ("Last Submission Date: 31-12-2026", "2026-12-31"),
])
def test_deadline_extraction_preserves_birac_time_semantics(source_text, expected):
    candidate = ScrapedCandidate(
        agency="BIRAC",
        title="BioNEST funding call",
        official_source_url="https://www.birac.nic.in/cfp_view.php?id=121&scheme_type=9",
        source_page_url="https://www.birac.nic.in/cfp.php",
        source_text=source_text,
    )
    assert _evidence(candidate)["deadline"] == expected


def test_birac_labelled_submission_date_wins_over_announcement_date():
    candidate = ScrapedCandidate(
        agency="BIRAC",
        title="BIRAC announces BioNEST call; last date 31 December 2026",
        official_source_url=(
            "https://www.birac.nic.in/cfp_view.php?id=121&scheme_type=9"
        ),
        source_page_url="https://www.birac.nic.in/cfp.php",
        source_text=(
            "Announcement Date: 01-12-2026\\n"
            "Last Submission Date: 31-12-2026 05:00 PM"
        ),
    )

    assert _evidence(candidate)["deadline"] == "2026-12-31T17:00"


@pytest.mark.parametrize(
    ("title", "summary", "source_text", "expected"),
    [
        ("Research Fellowship", "", "", ["fellowships"]),
        ("Biotechnology Grant Call", "", "", ["grants"]),
        ("Startup Seed Funding", "", "", ["startup_funding"]),
        ("Joint Research Collaboration", "", "", ["collaboration"]),
        ("Equipment Loan Scheme", "", "", ["loans"]),
        ("Equity Investment Call", "", "", ["equity"]),
        ("General Research Opportunity", "Submit your proposal.", "Funding details available.", []),
    ],
)
def test_funding_types_require_opportunity_evidence(title, summary, source_text, expected):
    candidate = ScrapedCandidate(
        agency="Test Agency",
        title=title,
        official_source_url="https://example.org/call",
        source_page_url="https://example.org",
        summary=summary,
        source_text=source_text,
    )
    provider = {
        "supported_funding_types": [
            "grants", "fellowships", "startup_funding",
            "collaboration", "loans", "equity",
        ]
    }

    assert _funding_types(provider, candidate) == expected


@pytest.mark.parametrize("url", [
    "https://startupodisha.gov.in/startup-notifications/",
    "https://startupodisha.gov.in/startup-notifications",
])
def test_startup_odisha_notifications_are_listing_pages(url):
    assert classify_page(
        "IN-OD-STARTUP-ODISHA",
        url,
        "Startup Notifications",
        "Official notices and announcements",
    ) == "listing_page"


def test_startup_odisha_incentives_remain_programme_page():
    assert classify_page(
        "IN-OD-STARTUP-ODISHA",
        "https://startupodisha.gov.in/startup-incentives/",
        "Startup Incentives / Funding",
        "Startup incentives and funding programmes",
    ) == "programme_page"


def test_startup_odisha_guidelines_remain_programme_page():
    assert classify_page(
        "IN-OD-STARTUP-ODISHA",
        "https://startupodisha.gov.in/startup-guidelines/",
        "Startup Guidelines",
        "Guidelines for startups",
    ) == "programme_page"
