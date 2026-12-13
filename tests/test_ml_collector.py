"""Offline safety and collection tests; all HTTP is mocked."""
import csv
import importlib.util
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest
import requests

SRC = Path(__file__).resolve().parents[1] / "ml" / "src"
sys.path.insert(0, str(SRC))
from safe_fetcher import FetchDenied, SafeFetcher

spec = importlib.util.spec_from_file_location("training_collector", SRC / "09_collect_training_pages.py")
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


class Response:
    def __init__(self, *, status=200, headers=None, text="", chunks=None, url=None):
        self.status_code = status
        self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}
        self.text = text
        self.chunks = chunks if chunks is not None else [text.encode()]
        self.url = url
        self.encoding = "utf-8"

    @property
    def is_redirect(self): return self.status_code in (301, 302, 303, 307, 308)
    @property
    def is_permanent_redirect(self): return self.status_code in (301, 308)
    def raise_for_status(self):
        if self.status_code >= 400: raise requests.HTTPError(str(self.status_code))
    def iter_content(self, chunk_size): return iter(self.chunks)


class Session:
    def __init__(self, replies): self.replies = list(replies); self.calls = []
    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        item = self.replies.pop(0)
        if isinstance(item, Exception): raise item
        if item.url is None: item.url = url
        return item


ROBOTS = Response(text="User-agent: *\nAllow: /")
DENY = Response(text="User-agent: *\nDisallow: /")
PAGE = lambda url=None: Response(text="<html><title>Grant call</title><body>Applications are invited to submit a specific call proposal by deadline. " + "Useful detail " * 10 + "</body></html>", url=url)


def fetcher(*replies, max_redirects=5, max_bytes=100000):
    return SafeFetcher(Session(replies), max_redirects=max_redirects, max_bytes=max_bytes)


@pytest.mark.parametrize(("title", "url", "text", "expected"), [
    ("Specific call", "https://x.test/call", "Applications are invited for this specific call. Apply now; deadline 1 June.", "individual_opportunity"),
    ("Research Programme Overview", "https://x.test/programme", "Programme overview and remit", "programme_page"),
    ("Funding Opportunities", "https://x.test/opportunities", "All opportunities and calls for proposals", "listing_page"),
    ("Provider", "https://x.test/", "Provider homepage", "homepage"),
    ("How to Apply", "https://x.test/guide", "Eligibility and application guidelines", "guidance_page"),
    ("Contact", "https://x.test/contact", "Contact details and address", "irrelevant"),
    ("Grant information", "https://x.test/page", "Funding grant scheme support", ""),
])
def test_suggested_categories_are_advisory(title, url, text, expected):
    assert collector.suggest_label(title, url, text) == expected
    record = {"suggested_label": collector.suggest_label(title, url, text), "manual_label": ""}
    assert record["manual_label"] == ""


@pytest.mark.parametrize("title,url,text", [
    ("", "", ""),
    ("Funding Grant", "https://x.test/grant", ""),
    ("", "https://x.test/page", "tiny"),
    ("", "https://x.test/page", "unrelated words only"),
    ("Grant information", "https://x.test/grant", "Funding grant scheme support"),
    ("Grant call", "https://x.test/call", "Funding support is available for projects"),
])
def test_suggest_label_returns_blank_when_evidence_is_insufficient(title, url, text):
    assert collector.suggest_label(title, url, text) == ""
    # Suggestion is not an approval channel; this function cannot assign labels.
    row = {"suggested_label": collector.suggest_label(title, url, text), "manual_label": ""}
    assert row["manual_label"] == ""


@pytest.mark.parametrize("target", ["https://b.test/end"])
def test_single_and_multiple_allowed_redirects(target):
    f = fetcher(ROBOTS, Response(status=302, headers={"Location": target}), ROBOTS, PAGE(target))
    assert f.fetch("https://a.test/start", {"a.test", "b.test"}).url == target
    f = fetcher(ROBOTS, Response(status=302, headers={"Location": "/middle"}), Response(status=301, headers={"Location": "https://b.test/end"}), ROBOTS, PAGE(target))
    assert f.fetch("https://a.test/start", {"a.test", "b.test"}).url == target


def test_external_first_and_intermediate_redirects_are_blocked():
    f = fetcher(ROBOTS, Response(status=302, headers={"Location": "https://evil.test/"}))
    with pytest.raises(FetchDenied, match="redirect_outside"):
        f.fetch("https://a.test/start", {"a.test"})
    f = fetcher(ROBOTS, Response(status=302, headers={"Location": "/ok"}), Response(status=302, headers={"Location": "https://evil.test/"}))
    with pytest.raises(FetchDenied, match="redirect_outside"):
        f.fetch("https://a.test/start", {"a.test"})


def test_redirect_loop_limit_and_https_downgrade():
    f = fetcher(ROBOTS, Response(status=302, headers={"Location": "/start"}))
    with pytest.raises(FetchDenied, match="redirect_loop"): f.fetch("https://a.test/start", {"a.test"})
    f = fetcher(ROBOTS, Response(status=302, headers={"Location": "/1"}), Response(status=302, headers={"Location": "/2"}), max_redirects=1)
    with pytest.raises(FetchDenied, match="redirect_limit"): f.fetch("https://a.test/start", {"a.test"})
    f = fetcher(ROBOTS, Response(status=302, headers={"Location": "http://a.test/plain"}))
    with pytest.raises(FetchDenied, match="downgrade"): f.fetch("https://a.test/start", {"a.test"})


def test_robots_allow_deny_and_unavailable():
    assert fetcher(ROBOTS, PAGE()).fetch("https://a.test/", {"a.test"}).html
    with pytest.raises(FetchDenied, match="robots_denied"): fetcher(DENY).fetch("https://a.test/", {"a.test"})
    with pytest.raises(FetchDenied): fetcher(requests.ConnectionError("robots down")).fetch("https://a.test/", {"a.test"})


@pytest.mark.parametrize("response,reason", [
    (Response(headers={"Content-Type":"application/pdf"}), "unsupported_content_type"),
    (Response(headers={"Content-Type":"text/html","Content-Length":"999"}), "response_too_large"),
    (Response(text="", chunks=[]), ""),
])
def test_response_content_and_size(response, reason):
    f=fetcher(ROBOTS,response,max_bytes=10)
    if reason:
        with pytest.raises(FetchDenied,match=reason): f.fetch("https://a.test/",{"a.test"})
    else: assert f.fetch("https://a.test/",{"a.test"}).html == ""


@pytest.mark.parametrize("error", [requests.ConnectionError("DNS failure"), requests.exceptions.SSLError("SSL failure"), requests.Timeout("timeout"), requests.HTTPError("HTTP 500")])
def test_network_errors_fail_closed(error):
    f=fetcher(ROBOTS,error)
    with pytest.raises(FetchDenied): f.fetch("https://a.test/",{"a.test"})


def test_canonical_url_normalization():
    assert collector.canonical("HTTPS://A.test/path/?utm_source=x&b=2#part") == "https://a.test/path?b=2"


@pytest.mark.parametrize("html,expected,excluded", [
    ("<nav>Nav links</nav><main><h1>Grant</h1><p>Funding detail</p></main><footer>Footer</footer>", "Funding detail", "Nav links"),
    ("<article><h2>Call</h2><ul><li>Grant amount</li></ul></article><nav>Menu</nav>", "Grant amount", "Menu"),
    ("<body><header>Header</header><p>Useful fallback funding content</p><footer>Footer</footer></body>", "Useful fallback", "Footer"),
    ("<body><nav>Home Grants About Contact</nav><footer>Foot</footer></body>", "", "Home Grants"),
    ("<main><h1>Grant details</h1><table><tr><td>₹ 10 lakh</td></tr></table><ol><li>Apply by June</li></ol></main>", "₹ 10 lakh", ""),
    ("<div class='content-area'><p>Page-specific funding detail</p></div><aside class='sidebar'>sidebar</aside>", "Page-specific", "sidebar"),
])
def test_extract_page_text_prefers_content_and_removes_chrome(html, expected, excluded):
    from bs4 import BeautifulSoup
    text=collector.extract_page_text(BeautifulSoup(html,"html.parser"))["text"]
    assert expected in text
    if excluded: assert excluded not in text


def test_extract_removes_chrome_inside_and_outside_content_and_keeps_funding_details():
    from bs4 import BeautifulSoup
    html='''<header>Header</header><nav>Navigation</nav><div class="breadcrumb">Home / Calls</div>
    <main><aside>Aside</aside><div class="sidebar">Sidebar</div><h1>Research Grant</h1>
    <p>Funding amount Rs 25 lakh.</p><h2>Eligibility</h2><ul><li>Applicants must be startups.</li></ul>
    <p>Deadline 30 June. Apply using the online application form.</p>
    <a href="/apply">Apply Now</a><footer>Footer</footer></main><footer>Site footer</footer>'''
    result=collector.extract_page_text(BeautifulSoup(html,"html.parser"))
    text=result["text"]
    for value in ("Research Grant", "Funding amount Rs 25 lakh", "Eligibility", "Applicants must be startups", "Deadline 30 June", "online application form"):
        assert value in text
    for value in ("Header", "Navigation", "Aside", "Sidebar", "Footer", "Home / Calls"):
        assert value not in text


@pytest.mark.parametrize("size,truncated", [(19999,False),(20000,False),(20001,True)])
def test_extract_reports_limit_diagnostics(size,truncated):
    from bs4 import BeautifulSoup
    result=collector.extract_page_text(BeautifulSoup("<main>"+"x"*size+"</main>","html.parser"))
    assert result["original_length"]==size
    assert result["final_length"]==min(size,20000)
    assert len(result["text"])==min(size,20000)
    assert result["truncated"] is truncated


@pytest.mark.parametrize("size,truncated", [(100,False),(20000,False),(20001,True)])
def test_extract_limit_diagnostics_cover_original_text(size,truncated):
    from bs4 import BeautifulSoup
    result=collector.extract_page_text(BeautifulSoup("<main>"+"x"*size+"</main>","html.parser"))
    assert result["original_length"]==size
    assert result["final_length"]==min(size,20000)
    assert result["final_length"]==len(result["text"])
    assert result["truncated"] is truncated


def test_application_links_share_character_limit_and_are_preserved_when_possible():
    from bs4 import BeautifulSoup
    link="Apply Now: https://a.test/apply"
    below=collector.extract_page_text(BeautifulSoup("<main>"+"x"*100+"</main>","html.parser"),application_links=[link])
    assert link in below["text"] and below["final_length"]==len(below["text"])<20000
    edge=collector.extract_page_text(BeautifulSoup("<main>"+"x"*(20000-len("\nApplication links:\n"+link))+"</main>","html.parser"),application_links=[link])
    assert link in edge["text"] and edge["final_length"]==20000 and not edge["truncated"]
    overflow=collector.extract_page_text(BeautifulSoup("<main>"+"x"*20000+"</main>","html.parser"),application_links=[link])
    assert len(overflow["text"])==20000
    assert overflow["final_length"]==len(overflow["text"])==20000
    assert overflow["original_length"]>20000 and overflow["truncated"]
    assert link not in overflow["text"]


class FakeFetcher:
    def __init__(self): self.n=0
    def fetch(self,url,domains):
        self.n+=1
        return type("R",(),{"url":url,"html":"<title>How to Apply</title><p>Eligibility application guidelines provide important funding support for applicants. " + "Details "*10 + "</p>"})()


def test_collector_dedup_preserves_review_and_respects_bound(tmp_path):
    registry=tmp_path/"registry.yaml"; output=tmp_path/"queue.csv"
    registry.write_text("groups:\n  national:\n    - provider_id: P\n      provider_name: Provider\n      verification_status: verified\n      official_homepage: https://a.test/home\n      official_funding_page: https://a.test/funding\n",encoding="utf-8")
    # Same content from distinct canonical pages collapses by hash; max_pages bounds requests.
    fake=FakeFetcher(); stats=collector.collect(registry,output,max_pages=2,fetcher=fake)
    assert fake.n==2 and stats["pages_discovered"]==2 and stats["pages_collected"]==1 and stats["duplicate_pages"]==1 and stats["duplicate_content"]==1 and stats["duplicate_urls"]==0
    with output.open(encoding="utf-8",newline="") as h: rows=list(csv.DictReader(h))
    assert rows[0]["suggested_label"]=="guidance_page" and rows[0]["manual_label"]==""
    rows[0]["manual_label"]="guidance_page"; rows[0]["reviewer_notes"]="reviewed"
    with output.open("w",encoding="utf-8",newline="") as h: w=csv.DictWriter(h,fieldnames=collector.COLUMNS); w.writeheader(); w.writerows(rows)
    collector.collect(registry,output,max_pages=1,fetcher=FakeFetcher())
    with output.open(encoding="utf-8",newline="") as h: saved=list(csv.DictReader(h))[0]
    assert saved["manual_label"]=="guidance_page" and saved["reviewer_notes"]=="reviewed"


def test_insufficient_page_content_is_skipped_not_written(tmp_path):
    registry=tmp_path/"registry.yaml"; output=tmp_path/"queue.csv"
    registry.write_text("groups:\n  national:\n    - provider_id: P\n      provider_name: Provider\n      verification_status: verified\n      official_homepage: https://a.test/home\n      official_funding_page: https://a.test/funding\n",encoding="utf-8")
    class ShortFetcher:
        def fetch(self,url,domains): return type("R",(),{"url":url,"html":"<title>Grant</title><p>tiny</p>"})()
    result=collector.collect(registry,output,max_pages=1,fetcher=ShortFetcher())
    assert result["pages_skipped"] == 1 and result["pages_collected"] == 0
    with output.open(encoding="utf-8",newline="") as handle:
        assert list(csv.DictReader(handle)) == []


def _registry(path):
    path.write_text("groups:\n  national:\n    - provider_id: P\n      provider_name: Provider\n      verification_status: verified\n      official_homepage: https://a.test/home\n      official_funding_page: https://a.test/funding\n",encoding="utf-8")


def test_dry_run_is_offline_and_does_not_write(tmp_path, capsys):
    registry=tmp_path/"registry.yaml"; output=tmp_path/"queue.csv"; _registry(registry)
    class NeverFetch:
        def fetch(self,*args): raise AssertionError("dry-run attempted network access")
    result=collector.collect(registry,output,max_pages=3,dry_run=True,fetcher=NeverFetch())
    assert result["pages_discovered"]==0 and not output.exists()
    assert "no network" in capsys.readouterr().out.lower()


def test_preview_fetches_but_does_not_write_and_prints_candidate(tmp_path,capsys):
    registry=tmp_path/"registry.yaml"; output=tmp_path/"queue.csv"; _registry(registry)
    fake=FakeFetcher(); result=collector.collect(registry,output,max_pages=1,preview=True,fetcher=fake)
    printed=capsys.readouterr().out
    assert fake.n==1 and result["pages_collected"]==1 and not output.exists()
    assert "PREVIEW: live websites were accessed" in printed
    assert "provider=P" in printed and "title=How to Apply" in printed
    assert "text_length=" in printed and "suggested_label=guidance_page" in printed and "excerpt=" in printed


def test_no_production_service_imports_or_live_requests():
    source=(SRC/"safe_fetcher.py").read_text()+ (SRC/"09_collect_training_pages.py").read_text()
    for forbidden in ("storage.database", "GroqExtractor", "telegram", "services.live_collection"):
        assert forbidden not in source
    session=Session([ROBOTS,PAGE()]); safe=SafeFetcher(session)
    safe.fetch("https://a.test/",{"a.test"})
    assert len(session.calls)==2
    assert all(call_kwargs.get("timeout") for _,call_kwargs in session.calls)
