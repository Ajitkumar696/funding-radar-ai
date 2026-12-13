"""Standalone bounded HTTP fetcher for ML page review; no production adapters."""
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests


@dataclass
class FetchResult:
    url: str
    html: str
    content_type: str


class FetchDenied(Exception):
    """A URL was unsafe, disallowed, or could not be fetched safely."""


class SafeFetcher:
    def __init__(self, session=None, timeout=(5, 15), max_bytes=1_000_000,
                 user_agent="FundingRadarMLCollector/1.0", max_redirects=5):
        self.session = session or requests.Session()
        self.timeout, self.max_bytes, self.user_agent = timeout, max_bytes, user_agent
        self.max_redirects = max_redirects
        self.robots_cache = {}

    @staticmethod
    def host(url):
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise FetchDenied("invalid_http_url")
        return parts.hostname.lower().rstrip(".")

    @classmethod
    def allowed(cls, url, domains):
        host = cls.host(url)
        return any(host == d.lower().rstrip(".") or host.endswith("." + d.lower().rstrip("."))
                   for d in domains)

    def _robots(self, url):
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self.robots_cache:
            try:
                response = self.session.get(origin + "/robots.txt", timeout=self.timeout,
                                             headers={"User-Agent": self.user_agent}, allow_redirects=False)
                if response.status_code in (404, 410):
                    parser = RobotFileParser(); parser.parse([])
                elif response.status_code != 200:
                    raise FetchDenied("robots_unavailable")
                else:
                    parser = RobotFileParser(); parser.parse(response.text.splitlines())
                self.robots_cache[origin] = parser
            except requests.RequestException as exc:
                raise FetchDenied("robots_request_failed") from exc
        if not self.robots_cache[origin].can_fetch(self.user_agent, url):
            raise FetchDenied("robots_denied")

    def fetch(self, url, domains):
        if not self.allowed(url, domains): raise FetchDenied("outside_provider_domain")
        self._robots(url)
        try:
            current=url; visited={current}
            for hop in range(self.max_redirects+1):
                response=self.session.get(current,timeout=self.timeout,headers={"User-Agent":self.user_agent},stream=True,allow_redirects=False)
                if response.status_code not in (301,302,303,307,308): break
                if hop >= self.max_redirects: raise FetchDenied("redirect_limit_exceeded")
                target=urljoin(current,response.headers.get("Location", ""))
                if not self.allowed(target,domains): raise FetchDenied("redirect_outside_provider_domain")
                if urlsplit(current).scheme=="https" and urlsplit(target).scheme=="http": raise FetchDenied("https_downgrade")
                if target in visited: raise FetchDenied("redirect_loop")
                self._robots(target); visited.add(target); current=target
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
            if content_type not in ("text/html", "application/xhtml+xml"):
                raise FetchDenied("unsupported_content_type")
            length = response.headers.get("Content-Length")
            if length and int(length) > self.max_bytes: raise FetchDenied("response_too_large")
            body = bytearray()
            for chunk in response.iter_content(16384):
                body.extend(chunk)
                if len(body) > self.max_bytes: raise FetchDenied("response_too_large")
            final = response.url or url
            if not self.allowed(final, domains): raise FetchDenied("redirect_outside_provider_domain")
            return FetchResult(final, bytes(body).decode(response.encoding or "utf-8", errors="replace"), content_type)
        except requests.RequestException as exc:
            raise FetchDenied("http_or_network_failure") from exc
