
"""Phase 2: discover official, evidence-backed funding call pages."""
from __future__ import annotations

from services import tls as _tls

import json
from io import BytesIO
import logging
import posixpath
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests
import yaml
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
SOURCES_FILE = ROOT / "config" / "sources.yaml"
OUTPUT_FILE = ROOT / "data" / "scraped_candidates.json"
HEADERS = {"User-Agent": "FundingRadarAI/1.0 (+official public funding-page monitor)"}

CALL_TERMS = (
    "call for proposal", "call for applications", "call for expression",
    "invited to apply", "applications are invited", "submit proposal",
    "proposal submission", "funding opportunity", "apply now",
    "open call", "call is open", "call for proposals", "applications invited",
    "invitation for research pre-proposals", "invites research project proposals",
    "invites proposals for funding", "pre-proposals for funding",
)

FUNDING_TERMS = (
    "grant", "fund", "fellowship", "financial assistance", "funding",
    "proposal", "call", "application", "scheme",
)

BLOCKED_PATH = re.compile(
    r"/(?:about|contact|feedback|login|register|privacy|terms|news|press|media|"
    r"research-publication|publication|institutes?|institute-directory|profiles?|company-profile|"
    r"sitemap|"
    r"programs/(?:all-programs|inclusive_growth|capacity_building|excellence_in_science|"
    r"global_positioning_of_india_in_key_sectors|industry-aligned_translational_research))/?$",
    re.I,
)

BAD_SUFFIXES = (
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".zip", ".js", ".css", ".png", ".jpg", ".jpeg", ".gif", ".svg",
)

AGENCY_CALL_HINTS = {
    "dst": (
        "call for proposals", "call for applications", "funding opportunity",
        "research grant", "grant", "scheme", "fellowship", "application",
    ),
    "dbt": (
        "call for proposals", "call for applications", "extramural",
        "funding opportunity", "grant", "scheme", "fellowship", "application",
    ),
    "meity": (
        "call for proposals", "expression of interest", "funding",
        "grant", "research", "innovation", "scheme", "application",
    ),
}

PROGRAMME_CHILD_HINT = re.compile(
    r"open\s*calls?|calls?\s*for\s*(?:proposals?|applications?)|"
    r"apply\s*now|expression\s*of\s*interest|funding\s*opportunit(?:y|ies)|"
    r"submission\s*deadlines?",
    re.I,
)

BLOCKED_CHILD_PATH = re.compile(
    r"/(?:search|login|register|contact|about|publication|publications|news|sitemap)(?:/|$)",
    re.I,
)

NAVIGATION_LINK_HINT = re.compile(
    r"\b(?:about|contact|home|login|search|publication|news|sitemap)\b",
    re.I,
)


@dataclass
class ScrapedCandidate:
    agency: str
    title: str
    official_source_url: str
    source_page_url: str
    summary: str = ""
    source_text: str = ""
    announced_date: str | None = None
    deadline: str | None = None
    evidence: str = ""
    discovered_at: str = ""


class FundingScraper:
    def __init__(
        self,
        timeout: tuple[int, int] = (10, 45),
        session=None,
        preflight=None,
        preflight_connection=None,
        robots_gate=None,
        max_programme_children: int = 5,
    ):
        self.timeout = timeout
        self.session = session or requests.Session()
        self.preflight = preflight
        self.preflight_connection = preflight_connection
        self.robots_gate = robots_gate or self.session
        self.max_programme_children = max(0, int(max_programme_children))
        self.session.headers.update(HEADERS)

        self.skipped: list[dict[str, str]] = []
        self.failures: list[dict[str, str]] = []
        self.rejected: list[dict[str, str]] = []
        self.child_discoveries: list[dict[str, Any]] = []
        self.discovered_count = 0

        self._discovered_urls: set[str] = set()
        self._skipped_keys: set[tuple[str, str]] = set()
        self._page_links: dict[str, list[tuple[str, str]]] = {}
        self._child_context: dict[str, dict[str, str]] = {}
        self._programme_child_urls: set[str] = set()

        self.birac_diagnostics: dict[str, Any] = {}
        self.birac_call_metadata: dict[str, dict[str, str]] = {}
        self.dbt_diagnostics: dict[str, Any] = {}
        self._birac_call_metadata: dict[str, dict[str, str]] = {}
        self._dbt_call_metadata: dict[str, dict[str, str]] = {}

    def load_sources(self) -> list[dict[str, Any]]:
        with SOURCES_FILE.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return [
            source for source in data.get("sources", [])
            if source.get("enabled")
        ]

    def fetch(
        self,
        url: str,
        *,
        listing_url: str | None = None,
        provider_id: str | None = None,
    ) -> tuple[str, str]:
        if self.preflight and provider_id and listing_url:
            if not self.preflight(
                self.preflight_connection,
                self.robots_gate,
                provider_id,
                listing_url,
                url,
            ):
                safe_url = getattr(
                    self.session, "_safe_url", lambda value: value
                )(url)
                raise requests.RequestException(
                    f"preflight_blocked:{provider_id}:{safe_url}"
                )

        get_checked = getattr(self.session, "get_checked", None)

        if callable(get_checked):
            try:
                from radar_patch.provider_meta import allowed_hosts_for
                allowed_hosts = (
                    allowed_hosts_for(provider_id) if provider_id else ()
                )
            except (ImportError, AttributeError):
                allowed_hosts = ()

            response = get_checked(
                url,
                timeout=self.timeout,
                listing_url=listing_url or url,
                provider_id=provider_id,
                allowed_hosts=allowed_hosts,
            )
        else:
            response = self.session.get(url, timeout=self.timeout)

        response.raise_for_status()

        content_type = response.headers.get("Content-Type", "").lower()
        if (
            "pdf" in content_type
            or "javascript" in content_type
            or "text/plain" in content_type
        ):
            raise ValueError(f"Unsupported content type: {content_type}")

        return response.text, response.url

    @staticmethod
    def canonical_url(url: str) -> str:
        parts = urlsplit(url)
        query = sorted(
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if k.lower() not in {
                "utm_source", "utm_medium", "utm_campaign",
                "fbclid", "gclid",
            }
        )
        path = parts.path or "/"
        if path != "/":
            path = path.rstrip("/")
        return urlunsplit((
            parts.scheme.lower(),
            parts.netloc.lower(),
            path,
            urlencode(query, doseq=True),
            "",
        ))

    @classmethod
    def _fetch_url(cls, url: str, provider_id: str | None = None) -> str:
        """Preserve JSPS routes that redirect without a slash."""
        canonical = cls.canonical_url(url)
        parts = urlsplit(canonical)
        if (
            provider_id == "JP-JSPS"
            and parts.scheme == "https"
            and parts.path in {
                "/english/e-grants",
                "/english/e-organization/advisory",
            }
        ):
            return urlunsplit((
                parts.scheme, parts.netloc, parts.path + "/",
                parts.query, parts.fragment,
            ))
        return canonical

    @staticmethod
    def _text(soup: BeautifulSoup) -> str:
        for node in soup([
            "script", "style", "nav", "footer", "header", "noscript"
        ]):
            node.decompose()
        return re.sub(
            r"\s+", " ", soup.get_text(" ", strip=True)
        )[:16000]

    @classmethod
    def _has_call_evidence(cls, text: str) -> bool:
        low = text.lower()
        return (
            any(term in low for term in CALL_TERMS)
            and any(term in low for term in FUNDING_TERMS)
        )

    def _skip(
        self,
        url: str,
        reason: str,
        *,
        provider_id: str | None = None,
        title: str | None = None,
        classification: str | None = None,
        rejection_reason: str | None = None,
    ) -> None:
        try:
            key_url = self.canonical_url(url)
        except ValueError:
            key_url = url

        key = (key_url, reason)
        if key in self._skipped_keys:
            return
        self._skipped_keys.add(key)

        row = {
            "official_source_url": key_url,
            "reason": reason,
        }
        if provider_id:
            row["provider_id"] = provider_id
        if title:
            row["title"] = title[:300]
        if classification:
            row["classification"] = classification
        if rejection_reason:
            row["rejection_reason"] = rejection_reason
        self.skipped.append(row)

    def _record_fetch_failure(
        self,
        url: str,
        error: Exception,
        provider_id: str | None = None,
    ) -> None:
        message = str(error)
        message = re.sub(
            r"(?i)(access_token|api_key|apikey|token|key|password|passwd|sessionid|authorization)=([^&\s]+)",
            r"\1=[redacted]",
            message,
        )

        if message.startswith("preflight_blocked:"):
            failure_type = "preflight_blocked"
        elif (
            "robots.txt disallows" in message
            or "robots denied" in message.lower()
        ):
            failure_type = "robots_denied"
        else:
            failure_type = "fetch_failure"

        row = {
            "official_source_url": url,
            "failure_type": failure_type,
            "error": message,
        }
        if provider_id:
            row["provider_id"] = provider_id
        self.failures.append(row)

    def _fetch_dbt_pdf_text(
        self,
        url: str,
        listing_url: str,
        provider_id: str,
    ) -> str:
        """Fetch and extract text from an official DBT announcement PDF."""
        from pypdf import PdfReader

        parsed = urlsplit(url)
        listing = urlsplit(listing_url)

        if (
            parsed.scheme.lower() != "https"
            or (parsed.hostname or "").lower() != "dbtepromis.nic.in"
            or not parsed.path.lower().startswith("/documents/attach/")
            or not parsed.path.lower().endswith(".pdf")
            or (listing.hostname or "").lower() != "dbtepromis.nic.in"
        ):
            raise ValueError("DBT PDF URL failed official-host validation")

        if self.preflight and provider_id and listing_url:
            if not self.preflight(
                self.preflight_connection,
                self.robots_gate,
                provider_id,
                listing_url,
                url,
            ):
                raise requests.RequestException(
                    "preflight_blocked:DBT PDF robots/preflight check"
                )

        get_checked = getattr(self.session, "get_checked", None)

        if callable(get_checked):
            from radar_patch.provider_meta import allowed_hosts_for

            response = get_checked(
                url,
                timeout=self.timeout,
                listing_url=listing_url,
                provider_id=provider_id,
                allowed_hosts=allowed_hosts_for(provider_id),
            )
        else:
            response = self.session.get(url, timeout=self.timeout)

        response.raise_for_status()

        final_url = getattr(response, "url", url)
        final = urlsplit(final_url)

        if (
            final.scheme.lower() != "https"
            or (final.hostname or "").lower() != "dbtepromis.nic.in"
        ):
            raise ValueError("DBT PDF redirected outside the official HTTPS host")

        content = response.content

        if not content or len(content) > 10 * 1024 * 1024:
            raise ValueError("DBT PDF is empty or exceeds the 10 MB limit")

        content_type = response.headers.get("Content-Type", "").lower()
        if "pdf" not in content_type and not content.lstrip().startswith(b"%PDF-"):
            raise ValueError("DBT document response is not a PDF")

        reader = PdfReader(BytesIO(content), strict=False)

        if len(reader.pages) == 0 or len(reader.pages) > 20:
            raise ValueError("DBT PDF must contain between 1 and 20 pages")

        extracted = "\n".join(
            page.extract_text() or ""
            for page in reader.pages
        ).strip()

        if len(extracted) < 100:
            raise ValueError("DBT PDF did not provide sufficient extractable text")

        return extracted[:120000]

    @staticmethod
    def _dbt_announcement_rows(
        html: str,
        listing_url: str,
    ) -> tuple[list[dict[str, str]], dict[str, Any]]:
        """Extract currently open DBT eProMIS announcements from its table."""
        soup = BeautifulSoup(html, "html.parser")
        current_date = datetime.now().date()
        parsed_rows = 0
        open_rows = 0
        expired_rows = 0
        missing_document_rows = 0
        rows: list[dict[str, str]] = []
        seen: set[str] = set()

        for table in soup.find_all("table"):
            header_row = table.find("tr")
            if header_row is None:
                continue

            headers = [
                re.sub(r"\s+", " ", cell.get_text(" ", strip=True)).strip().casefold()
                for cell in header_row.find_all(["th", "td"], recursive=False)
            ]

            required = {
                "area", "news title", "open date",
                "close date", "status", "document",
            }
            if not required.issubset(set(headers)):
                continue

            indexes = {name: headers.index(name) for name in required}

            for tr in table.find_all("tr")[1:]:
                cells = tr.find_all(["td", "th"], recursive=False)
                if not cells:
                    continue

                values = [
                    re.sub(r"\s+", " ", cell.get_text(" ", strip=True)).strip()
                    for cell in cells
                ]
                if len(values) <= max(indexes.values()):
                    continue

                parsed_rows += 1
                area = values[indexes["area"]]
                title = values[indexes["news title"]]
                open_text = values[indexes["open date"]]
                close_text = values[indexes["close date"]]
                status = values[indexes["status"]].strip().casefold()
                document_cell = cells[indexes["document"]]
                anchor = document_cell.find("a", href=True)

                if status != "open":
                    continue
                open_rows += 1

                try:
                    opening_date = datetime.strptime(
                        open_text, "%d/%m/%Y"
                    ).date()
                    deadline_date = datetime.strptime(
                        close_text, "%d/%m/%Y"
                    ).date()
                except ValueError:
                    continue

                if deadline_date < current_date:
                    expired_rows += 1
                    continue

                if anchor is None:
                    missing_document_rows += 1
                    continue

                document_url = urljoin(listing_url, anchor["href"])
                parts = urlsplit(document_url)
                normalized_path = posixpath.normpath(parts.path)
                document_url = urlunsplit((
                    parts.scheme,
                    parts.netloc,
                    normalized_path,
                    parts.query,
                    "",
                ))
                parts = urlsplit(document_url)
                if (
                    parts.scheme not in {"http", "https"}
                    or (parts.hostname or "").lower()
                    != (urlsplit(listing_url).hostname or "").lower()
                    or not parts.path.lower().endswith(".pdf")
                ):
                    missing_document_rows += 1
                    continue

                canonical_document = FundingScraper.canonical_url(
                    document_url
                )
                if canonical_document in seen:
                    continue
                seen.add(canonical_document)

                rows.append({
                    "url": canonical_document,
                    "title": title,
                    "area": area,
                    "opening_date": opening_date.isoformat(),
                    "deadline": deadline_date.isoformat(),
                    "deadline_text": close_text.strip(),
                    "status": "Open",
                    "document_url": canonical_document,
                })

        diagnostics = {
            "listing_url": listing_url,
            "parsed_row_count": parsed_rows,
            "open_row_count": open_rows,
            "expired_row_count": expired_rows,
            "missing_document_row_count": missing_document_rows,
            "current_row_count": len(rows),
            "discovered_detail_urls": [row["url"] for row in rows],
            "outcome": "ok_with_calls" if rows else "ok_zero_calls",
        }
        return rows, diagnostics

    def _candidate_from_link(
        self,
        agency: str,
        label: str,
        url: str,
        page_url: str,
        require_call: bool = True,
        allowed_hosts: set[str] | None = None,
        listing_url: str | None = None,
        provider_id: str | None = None,
    ) -> ScrapedCandidate | None:
        canonical = self.canonical_url(url)
        parts = urlsplit(canonical)
        path = parts.path.lower()

        if parts.scheme not in ("http", "https") or not parts.netloc:
            self._skip(url, "non_http_url")
            return None

        if (
            provider_id == "JP-JSPS"
            and parts.path == "/english/e-organization/advisory"
        ):
            self._skip(
                canonical,
                "non_funding_organization_page",
                provider_id=provider_id,
                classification="irrelevant",
                rejection_reason="non_funding_organization_page",
            )
            return None

        if (
            parts.path in ("", "/")
            or path.rsplit("/", 1)[-1] in {
                "index.php", "index.html", "home.php"
            }
        ):
            is_ksum_login_portal = (
                provider_id == "IN-KL-KSUM"
                and (parts.hostname or "").lower()
                == "grants.startupmission.in"
            )
            if is_ksum_login_portal:
                self._skip(
                    url,
                    "application_portal_requires_login",
                    provider_id=provider_id,
                    classification="application_portal",
                    rejection_reason="login_required",
                )
            else:
                self._skip(url, "homepage")
            return None

        if path.endswith(BAD_SUFFIXES):
            self._skip(url, "unsupported_file_or_script")
            return None

        if BLOCKED_PATH.search(path):
            self._skip(url, "navigation_news_profile_or_category")
            return None

        if (
            agency.lower() == "birac"
            and not any(
                route in path
                for route in ("desc_new.php", "cfp_view.php")
            )
        ):
            self._skip(url, "birac_non_detail_link")
            return None

        try:
            html, final_url = self.fetch(
                self._fetch_url(canonical, provider_id),
                listing_url=listing_url or page_url,
                provider_id=provider_id,
            )
            final = self.canonical_url(final_url)
            final_parts = urlsplit(final)
            final_host = final_parts.netloc.lower()
            accepted_hosts = {
                parts.netloc.lower(),
                *(allowed_hosts or set()),
            }

            if (
                provider_id == "IN-KL-KSUM"
                and final_host == "grants.startupmission.in"
                and final_parts.path.rstrip("/").lower() == "/login"
            ):
                self._skip(
                    canonical,
                    "application_portal_requires_login",
                    provider_id=provider_id,
                    title="KSUM Innovation Grant Portal",
                    classification="application_portal",
                    rejection_reason="login_required",
                )
                return None

            if final_host not in accepted_hosts:
                self._skip(url, "redirected_official_domain")
                return None

            soup = BeautifulSoup(html, "html.parser")
            title_node = (
                soup.find("h4") or soup.find("h1") or soup.find("title")
                if (
                    agency.lower() == "birac"
                    and final_parts.path.lower().endswith("cfp_view.php")
                )
                else soup.find("h1") or soup.find("title")
            )
            title = (
                title_node.get_text(" ", strip=True)
                if title_node else label
            )

            self._page_links[final] = [
                (
                    re.sub(
                        r"\s+", " ", anchor.get_text(" ", strip=True)
                    ).strip(),
                    urljoin(final, anchor["href"]),
                )
                for anchor in soup.find_all("a", href=True)
            ]

            if title.strip().lower() in {
                "about us", "publications", "site map", "sitemap", "home"
            }:
                self._skip(
                    url,
                    "generic_navigation_page",
                    provider_id=provider_id,
                    title=title,
                    classification="irrelevant",
                    rejection_reason="navigation_page",
                )
                return None

            text = self._text(soup)
            birac_meta = getattr(
                self, "_birac_call_metadata", {}
            ).get(self.canonical_url(final))

            if birac_meta:
                text += (
                    f"\nAnnouncement Date: {birac_meta['opening_date']}"
                    f"\nLast Submission Date: "
                    f"{birac_meta['deadline_date']} "
                    f"{birac_meta['deadline_time']}"
                    f"\nBIRAC Call Identity: {birac_meta['identity']}"
                )

            application_links = []
            for anchor in soup.find_all("a", href=True):
                anchor_label = re.sub(
                    r"\s+", " ", anchor.get_text(" ", strip=True)
                ).strip()
                target = urljoin(final, anchor["href"])
                target_parts = urlsplit(target)
                if (
                    anchor_label
                    and target_parts.scheme in {"http", "https"}
                    and target_parts.hostname
                    and re.search(
                        r"apply|application|submit|proposal",
                        anchor_label + " " + target,
                        re.I,
                    )
                ):
                    item = f"Application link: {anchor_label} {target}"
                    if item not in application_links:
                        application_links.append(item)

            if application_links:
                text += "\n" + "\n".join(application_links)

            if require_call and not self._has_call_evidence(text):
                self._skip(url, "no_explicit_funding_call_evidence")
                return None

            return ScrapedCandidate(
                agency,
                title[:300],
                final,
                page_url,
                text[:700],
                text,
                evidence="Official page text contains explicit call evidence",
            )

        except ValueError:
            self._skip(canonical, "unsupported_page_content")
            return None
        except requests.RequestException as exc:
            self._record_fetch_failure(canonical, exc, provider_id)
            return None

    def discover_programme_children(
        self,
        provider: dict[str, Any],
        parent_url: str,
        *,
        max_source_pages: int | None = None,
        max_candidates: int | None = None,
        accepted_count: int = 0,
        max_children: int | None = None,
    ) -> list[ScrapedCandidate]:
        """Fetch a bounded set of eligible links from one classified programme page."""
        provider_id = str(provider.get("provider_id") or "")
        parent = self.canonical_url(parent_url)
        parent_host = (urlsplit(parent).hostname or "").lower()

        try:
            from radar_patch.provider_meta import allowed_hosts_for
            allowed_hosts = {
                str(host).lower()
                for host in allowed_hosts_for(provider_id)
            }
        except (ImportError, AttributeError):
            allowed_hosts = set()

        allowed_hosts.add(parent_host)
        links = self._page_links.get(parent, [])
        child_limit = (
            self.max_programme_children
            if max_children is None
            else max(0, int(max_children))
        )

        prioritized = sorted(
            enumerate(links),
            key=lambda item: (
                0 if PROGRAMME_CHILD_HINT.search(
                    f"{item[1][0]} {item[1][1]}"
                ) else 1,
                item[0],
            ),
        )

        children: list[ScrapedCandidate] = []

        for _index, (anchor_text, raw_url) in prioritized:
            child_url = self.canonical_url(raw_url)
            parts = urlsplit(child_url)

            if (
                provider_id == "JP-JSPS"
                and parts.path == "/english/e-organization/advisory"
            ):
                self._skip(
                    child_url,
                    "non_funding_organization_page",
                    provider_id=provider_id,
                    classification="irrelevant",
                    rejection_reason="non_funding_organization_page",
                )
                self.child_discoveries.append({
                    "provider_id": provider_id,
                    "parent_url": parent,
                    "child_url": child_url,
                    "anchor_text": anchor_text[:300],
                    "classification": "irrelevant",
                    "rejection_reason": "non_funding_organization_page",
                })
                continue

            combined = f"{anchor_text} {parts.path} {parts.query}"
            if not PROGRAMME_CHILD_HINT.search(combined):
                if NAVIGATION_LINK_HINT.search(combined):
                    self.child_discoveries.append({
                        "provider_id": provider_id,
                        "parent_url": parent,
                        "child_url": child_url,
                        "anchor_text": anchor_text[:300],
                        "classification": None,
                        "rejection_reason": "generic_navigation_link",
                    })
                continue

            if (
                parts.scheme not in {"http", "https"}
                or not parts.hostname
                or parts.hostname.lower() not in allowed_hosts
            ):
                self.child_discoveries.append({
                    "provider_id": provider_id,
                    "parent_url": parent,
                    "child_url": child_url,
                    "anchor_text": anchor_text[:300],
                    "classification": None,
                    "rejection_reason": "cross_host_not_allowlisted",
                })
                continue

            if (
                BLOCKED_PATH.search(parts.path)
                or BLOCKED_CHILD_PATH.search(parts.path)
            ):
                self.child_discoveries.append({
                    "provider_id": provider_id,
                    "parent_url": parent,
                    "child_url": child_url,
                    "anchor_text": anchor_text[:300],
                    "classification": None,
                    "rejection_reason": "generic_or_unrelated_path",
                })
                continue

            if child_url == parent:
                reason = "duplicate_or_cyclic_url"
            elif child_url in self._child_context:
                reason = "duplicate_canonical_url"
            elif child_url in self._discovered_urls:
                reason = "duplicate_or_cyclic_url"
            else:
                reason = ""

            if reason:
                self.child_discoveries.append({
                    "provider_id": provider_id,
                    "parent_url": parent,
                    "child_url": child_url,
                    "anchor_text": anchor_text[:300],
                    "classification": None,
                    "rejection_reason": reason,
                })
                continue

            if len(self._programme_child_urls) >= child_limit:
                reason = "programme_child_limit"
            elif (
                max_source_pages is not None
                and len(self._discovered_urls) >= max_source_pages
            ):
                reason = "source_page_limit"
            else:
                reason = ""

            if reason:
                self.child_discoveries.append({
                    "provider_id": provider_id,
                    "parent_url": parent,
                    "child_url": child_url,
                    "anchor_text": anchor_text[:300],
                    "classification": None,
                    "rejection_reason": reason,
                })
                if reason == "source_page_limit":
                    break
                continue

            if (
                max_candidates is not None
                and accepted_count + len(children) >= max_candidates
            ):
                self.child_discoveries.append({
                    "provider_id": provider_id,
                    "parent_url": parent,
                    "child_url": child_url,
                    "anchor_text": anchor_text[:300],
                    "classification": None,
                    "rejection_reason": "candidate_limit",
                })
                break

            self._programme_child_urls.add(child_url)
            self._discovered_urls.add(child_url)
            context = {
                "provider_id": provider_id,
                "parent_url": parent,
                "child_url": child_url,
                "anchor_text": anchor_text[:300],
            }
            self._child_context[child_url] = context

            candidate = self._candidate_from_link(
                str(
                    provider.get("scraper_name")
                    or provider.get("provider_name")
                    or "Unknown"
                ),
                anchor_text,
                self._fetch_url(child_url, provider_id),
                parent,
                require_call=False,
                allowed_hosts=allowed_hosts,
                listing_url=str(provider.get("url") or parent),
                provider_id=provider_id,
            )

            if candidate is None:
                reason = "fetch_failure"
                classification = None
                title = None
                failure = next(
                    (
                        row for row in reversed(self.failures)
                        if row.get("official_source_url") == child_url
                    ),
                    None,
                )
                skipped = next(
                    (
                        row for row in reversed(self.skipped)
                        if row.get("official_source_url") == child_url
                    ),
                    None,
                )
                if failure:
                    reason = str(
                        failure.get("failure_type") or "fetch_failure"
                    )
                elif skipped:
                    reason = str(
                        skipped.get("rejection_reason")
                        or skipped.get("reason")
                    )
                    classification = skipped.get("classification")
                    title = skipped.get("title")

                self.child_discoveries.append({
                    **context,
                    "page_title": title,
                    "classification": classification,
                    "rejection_reason": reason,
                })
                continue

            self._child_context[
                self.canonical_url(candidate.official_source_url)
            ] = context
            children.append(candidate)

        self.discovered_count = len(self._discovered_urls)
        return children

    def _links(
        self,
        html: str,
        page_url: str,
    ) -> list[tuple[str, str]]:
        soup = BeautifulSoup(html, "html.parser")
        rows = []
        for anchor in soup.find_all("a", href=True):
            label = re.sub(
                r"\s+", " ", anchor.get_text(" ", strip=True)
            )
            href = urljoin(page_url, anchor["href"])
            if label:
                rows.append((label, href))
        return rows

    @staticmethod
    def _birac_call_rows(
        html: str,
        listing_url: str,
    ) -> tuple[list[dict[str, str]], dict[str, Any]]:
        """Read BIRAC call links and dates from their shared table rows."""
        soup = BeautifulSoup(html, "html.parser")
        rows = []
        seen = set()
        current_date = datetime.now().date()
        row_count = 0

        for table in soup.find_all("table"):
            for tr in table.find_all("tr"):
                anchor = tr.find("a", href=True)
                if anchor is None:
                    continue

                target = urljoin(listing_url, anchor["href"])
                parts = urlsplit(target)
                query = dict(
                    parse_qsl(parts.query, keep_blank_values=True)
                )
                if (
                    parts.path.lower().rstrip("/") != "/cfp_view.php"
                    or not query.get("id")
                    or not query.get("scheme_type")
                ):
                    continue

                identity = (query["id"], query["scheme_type"])
                if identity in seen:
                    continue
                seen.add(identity)
                row_count += 1

                cells = tr.find_all(["td", "th"], recursive=False)
                if not cells:
                    cells = tr.find_all(["td", "th"])
                cell_text = [
                    re.sub(
                        r"\s+", " ", cell.get_text(" ", strip=True)
                    )
                    for cell in cells
                ]
                dates = re.findall(
                    r"(?<!\d)(\d{2}-\d{2}-\d{4})"
                    r"(?:\s+(\d{1,2}:\d{2})(?:\s*(AM|PM))?)?",
                    " ".join(cell_text),
                    re.I,
                )
                opening = dates[0][0] if dates else ""
                deadline_date = dates[-1][0] if dates else ""
                deadline_time = dates[-1][1] if dates else ""
                deadline_ampm = (
                    dates[-1][2].upper()
                    if dates and dates[-1][2] else ""
                )
                if deadline_time and deadline_ampm:
                    deadline_time = f"{deadline_time} {deadline_ampm}"

                try:
                    deadline = datetime.strptime(
                        deadline_date, "%d-%m-%Y"
                    ).date()
                except ValueError:
                    continue
                if deadline < current_date:
                    continue

                rows.append({
                    "url": target,
                    "title": re.sub(
                        r"\s+", " ",
                        anchor.get_text(" ", strip=True),
                    ).strip(),
                    "identity": f"{identity[0]}:{identity[1]}",
                    "opening_date": opening,
                    "deadline_date": deadline_date,
                    "deadline_time": deadline_time,
                })

        return rows, {
            "listing_url": listing_url,
            "parsed_row_count": row_count,
            "current_row_count": len(rows),
            "historical_row_count": row_count - len(rows),
            "call_identities": [
                f"{ident}:{scheme}" for ident, scheme in seen
            ],
            "discovered_detail_urls": [
                row["url"] for row in rows
            ],
            "fetched_detail_urls": [],
            "outcome": "ok_with_calls" if rows else "ok_zero_calls",
        }

    def _next_page_links(
        self,
        html: str,
        page_url: str,
    ) -> list[str]:
        """Return explicit same-host next links; never guess page URLs."""
        soup = BeautifulSoup(html, "html.parser")
        current_host = (urlsplit(page_url).hostname or "").lower()
        targets = []

        for anchor in soup.find_all("a", href=True):
            rel = anchor.get("rel") or []
            if isinstance(rel, str):
                rel = rel.split()
            label = re.sub(
                r"\s+", " ", anchor.get_text(" ", strip=True)
            ).casefold()
            aria = str(anchor.get("aria-label") or "").casefold()

            if "next" not in {
                str(item).casefold() for item in rel
            } and not (
                label in {"next", "next page", "â€º", "Â»", ">"}
                or "next page" in aria
            ):
                continue

            target = urljoin(page_url, anchor["href"])
            parts = urlsplit(target)
            if (
                parts.scheme in {"http", "https"}
                and (parts.hostname or "").lower() == current_host
            ):
                canonical = self.canonical_url(target)
                if (
                    canonical != self.canonical_url(page_url)
                    and canonical not in targets
                ):
                    targets.append(canonical)
        return targets

    def _anrf_program_links(
        self,
        base_url: str,
        listing_url: str,
        fetcher=None,
    ) -> list[tuple[str, str]]:
        """ANRF programs.js calls GET /getAllPrograms."""
        endpoint = urljoin(base_url, "/getAllPrograms")
        try:
            if fetcher:
                response_text, _ = fetcher(endpoint)
                payload = json.loads(response_text)
            else:
                response = self.session.get(
                    endpoint, timeout=self.timeout
                )
                response.raise_for_status()
                payload = response.json()

            if (
                payload.get("status") is not True
                or not isinstance(payload.get("data"), list)
            ):
                raise ValueError(
                    "ANRF getAllPrograms returned an unexpected payload"
                )

            rows = []
            for item in payload["data"]:
                name, short, pid = (
                    str(item.get(key) or "").strip()
                    for key in ("name", "short_name", "program_id")
                )
                if name and short and pid:
                    rows.append((
                        name,
                        urljoin(
                            base_url,
                            f"/program-view/{short}/{pid}",
                        ),
                    ))
            return rows

        except (
            requests.RequestException, ValueError, TypeError
        ) as exc:
            self._record_fetch_failure(endpoint, exc)
            return []

    def scrape_source(
        self,
        source: dict[str, Any],
        max_candidates: int | None = None,
        max_source_pages: int | None = None,
        max_listing_pages: int = 1,
    ) -> list[ScrapedCandidate]:
        self._page_links = {}
        self._child_context = {}
        self._programme_child_urls = set()

        agency = str(
            source.get("scraper_name")
            or source.get("name", "Unknown")
        )
        homepage = str(source["url"])
        provider_id = str(source.get("provider_id") or "") or None
        agency_low = agency.lower()

        get_page = lambda target: self.fetch(
            target,
            listing_url=homepage,
            provider_id=provider_id,
        )

        html, final_url = get_page(homepage)
        pages = [(html, final_url)]
        provider_id = str(source.get("provider_id") or "")

        allowed_hosts = (
            {"funding-tenders.ec.europa.eu"}
            if provider_id == "EU-EC-RESEARCH"
            else set()
        )

        if agency_low == "anrf":
            listing = urljoin(final_url, "/programs/all-programs")
            try:
                listing_html, listing_final = get_page(listing)
                pages.append((listing_html, listing_final))
                program_links = self._anrf_program_links(
                    final_url, listing_final, fetcher=get_page
                )
            except (
                requests.RequestException, ValueError
            ) as exc:
                self._record_fetch_failure(listing, exc, provider_id)
                program_links = []

            links = [
                (label, href, final_url)
                for label, href in program_links
            ]
            links.extend(
                (label, href, page_url)
                for page_html, page_url in pages
                for label, href in self._links(page_html, page_url)
            )

        elif agency_low == "birac":
            listing = urljoin(final_url, "/cfp.php")
            if self.canonical_url(final_url) == self.canonical_url(listing):
                listing_html, listing_final = html, final_url
            else:
                listing_html, listing_final = get_page(listing)

            if all(
                self.canonical_url(page_url)
                != self.canonical_url(listing_final)
                for _page_html, page_url in pages
            ):
                pages.append((listing_html, listing_final))

            self.birac_diagnostics = {
                "listing_url": listing,
                "outcome": "parse_failed",
                "parsed_row_count": 0,
                "current_row_count": 0,
                "historical_row_count": 0,
                "discovered_detail_urls": [],
                "fetched_detail_urls": [],
            }
            call_rows, self.birac_diagnostics = self._birac_call_rows(
                listing_html, listing_final
            )
            self._birac_call_metadata = {
                self.canonical_url(row["url"]): row
                for row in call_rows
            }

            if call_rows:
                links = [
                    (row["title"], row["url"], listing_final)
                    for row in call_rows
                ]
            else:
                links = [
                    (label, href, page_url)
                    for page_html, page_url in pages
                    for label, href in self._links(page_html, page_url)
                    if (
                        "desc_new.php" in urlsplit(href).path.lower()
                        or "cfp_view.php" in urlsplit(href).path.lower()
                    )
                ]

        elif (
            provider_id == "IN-NAT-DBT"
            and (urlsplit(final_url).hostname or "").lower()
            == "dbtepromis.nic.in"
            and urlsplit(final_url).path.lower().endswith(
                "/allannouncementsdetails.aspx"
            )
        ):
            # DBT eProMIS is a tabular announcement listing. Its call
            # documents are PDFs, so construct candidates from verified
            # listing-row metadata instead of trying to fetch PDFs as HTML.
            listing_final = self.canonical_url(final_url)
            call_rows, self.dbt_diagnostics = self._dbt_announcement_rows(
                html, listing_final
            )
            self._dbt_call_metadata = {
                self.canonical_url(row["url"]): row
                for row in call_rows
            }
            allowed_hosts.add("dbtepromis.nic.in")
            links = [
                (row["title"], row["url"], listing_final)
                for row in call_rows
            ]

        elif agency_low == "csir":
            listing = urljoin(
                final_url,
                "/en/news-call-for-proposals-announcements",
            )
            try:
                listing_html, listing_final = get_page(listing)
                pages.append((listing_html, listing_final))
            except (
                requests.RequestException, ValueError
            ) as exc:
                self._record_fetch_failure(listing, exc, provider_id)

            links = [
                (label, href, page_url)
                for page_html, page_url in pages
                for label, href in self._links(page_html, page_url)
            ]

        elif agency_low == "icar":
            # Use only links discovered from fetched ICAR pages.
            # Never inject historical NASF URLs as live opportunities.
            links = [
                (label, href, page_url)
                for page_html, page_url in pages
                for label, href in self._links(page_html, page_url)
            ]

        else:
            links = [
                (label, href, page_url)
                for page_html, page_url in pages
                for label, href in self._links(page_html, page_url)
            ]

        # Follow explicit same-origin pagination controls only.
        paginated = {
            self.canonical_url(page_url)
            for _html, page_url in pages
        }
        extra_listing_pages = 0

        for page_html, page_url in list(pages):
            for target in self._next_page_links(page_html, page_url):
                if (
                    target in paginated
                    or extra_listing_pages >= max(0, max_listing_pages)
                ):
                    continue

                paginated.add(target)
                extra_listing_pages += 1
                try:
                    next_html, next_url = get_page(target)
                    next_url = self.canonical_url(next_url)
                    pages.append((next_html, next_url))
                    links.extend(
                        (label, href, next_url)
                        for label, href in self._links(
                            next_html, next_url
                        )
                    )
                except (
                    requests.RequestException, ValueError
                ) as exc:
                    self._record_fetch_failure(
                        target, exc, provider_id
                    )

        found: dict[str, ScrapedCandidate] = {}
        visited: set[str] = set()

        for label, href, page_url in links:
            canonical = self.canonical_url(href)
            if canonical in visited:
                continue
            visited.add(canonical)

            if canonical == self.canonical_url(page_url):
                startup_odisha_programme = (
                    provider_id == "IN-OD-STARTUP-ODISHA"
                    and urlsplit(canonical).path.rstrip("/").lower()
                    == "/startup-incentives"
                )
                if not startup_odisha_programme:
                    self._skip(canonical, "source_listing_page")
                    continue

            candidate_host = urlsplit(canonical).netloc.lower()
            if (
                candidate_host != urlsplit(final_url).netloc.lower()
                and candidate_host not in allowed_hosts
            ):
                candidate_parts = urlsplit(canonical)
                if (
                    provider_id == "IN-KL-KSUM"
                    and (candidate_parts.hostname or "").lower()
                    == "grants.startupmission.in"
                    and candidate_parts.path in ("", "/")
                ):
                    self._skip(
                        canonical,
                        "application_portal_requires_login",
                        provider_id=provider_id,
                        classification="application_portal",
                        rejection_reason="login_required",
                    )
                else:
                    self._skip(canonical, "external_domain")
                continue

            dbt_meta = (
                self._dbt_call_metadata.get(canonical)
                if provider_id == "IN-NAT-DBT"
                else None
            )

            path_label = (
                f"{label} {urlsplit(canonical).path}"
            ).lower()
            callish = any(
                term in path_label
                for term in (
                    "call", "grant", "fund", "fellow",
                    "proposal", "application", "scheme",
                    "funding", "desc_new.php",
                )
            )

            if agency_low in AGENCY_CALL_HINTS:
                callish = any(
                    term in path_label
                    for term in AGENCY_CALL_HINTS[agency_low]
                )

            if dbt_meta:
                callish = True

            startup_odisha_programme = (
                provider_id == "IN-OD-STARTUP-ODISHA"
                and urlsplit(canonical).path.rstrip("/").lower()
                == "/startup-incentives"
            )
            if startup_odisha_programme:
                callish = True

            if (
                agency_low == "birac"
                and getattr(self, "_birac_call_metadata", {})
                and canonical not in self._birac_call_metadata
            ):
                continue

            if (
                provider_id == "IN-NAT-DBT"
                and self._dbt_call_metadata
                and dbt_meta is None
            ):
                continue

            if agency_low not in {"anrf", "birac"} and not callish:
                continue

            if (
                agency_low == "birac"
                and not any(
                    route in urlsplit(canonical).path.lower()
                    for route in ("desc_new.php", "cfp_view.php")
                )
            ):
                self._skip(canonical, "birac_non_detail_link")
                continue

            if (
                agency_low == "csir"
                and urlsplit(canonical).path.rstrip("/").endswith(
                    "news-call-for-proposals-announcements"
                )
            ):
                self._skip(canonical, "csir_listing_page")
                continue

            self._discovered_urls.add(canonical)
            pages_checked = len(self._discovered_urls)
            if (
                max_source_pages is not None
                and pages_checked > max_source_pages
            ):
                self._discovered_urls.discard(canonical)
                break

            if dbt_meta:
                source_text = (
                    "Official DBT eProMIS announcement listing row.\n"
                    f"Area: {dbt_meta['area']}\n"
                    f"News Title: {dbt_meta['title']}\n"
                    f"Open Date: {dbt_meta['opening_date']}\n"
                    f"Close Date: {dbt_meta['deadline_text']}\n"
                    f"Status: {dbt_meta['status']}\n"
                    f"Document: {dbt_meta['document_url']}\n"
                    "The official DBT listing explicitly marks this "
                    "announcement as Open."
                )
                try:
                    pdf_text = self._fetch_dbt_pdf_text(
                        dbt_meta["document_url"],
                        page_url,
                        provider_id,
                    )
                except Exception as exc:
                    self.failures.append({
                        "official_source_url": dbt_meta["document_url"],
                        "provider_id": provider_id,
                        "failure_type": "dbt_pdf_extraction_failure",
                        "error": str(exc)[:500],
                    })
                    continue

                source_text += (
                    "\\n\\nOfficial DBT announcement PDF text:\\n"
                    + pdf_text
                )

                candidate = ScrapedCandidate(
                    agency=agency,
                    title=dbt_meta["title"][:300],
                    official_source_url=dbt_meta["document_url"],
                    source_page_url=page_url,
                    summary=(
                        f"Area: {dbt_meta['area']}. "
                        f"Closing date: {dbt_meta['deadline']}."
                    ),
                    source_text=source_text,
                    announced_date=dbt_meta["opening_date"],
                    deadline=dbt_meta["deadline"],
                    evidence=(
                        "Official DBT eProMIS listing row explicitly "
                        "shows Status: Open and provides opening date, "
                        "closing date, area, title, and PDF document link."
                    ),
                )
            else:
                candidate = self._candidate_from_link(
                    agency,
                    label,
                    canonical,
                    page_url,
                    require_call=not startup_odisha_programme,
                    allowed_hosts=allowed_hosts,
                    listing_url=homepage,
                    provider_id=provider_id,
                )

            if candidate:
                if agency_low == "birac":
                    self.birac_diagnostics[
                        "fetched_detail_urls"
                    ].append(canonical)

                key = self.canonical_url(
                    candidate.official_source_url
                )
                found.setdefault(key, candidate)

                if (
                    max_candidates is not None
                    and len(found) >= max_candidates
                ):
                    break

        self.discovered_count = len(self._discovered_urls)
        return list(found.values())

    def run(self) -> list[dict[str, Any]]:
        results: dict[str, dict[str, Any]] = {}
        self.skipped = []
        self.failures = []
        self.rejected = []
        self.discovered_count = 0
        self._discovered_urls = set()
        self._skipped_keys = set()

        for source in self.load_sources():
            try:
                for row in self.scrape_source(source):
                    data = asdict(row)
                    data["discovered_at"] = (
                        datetime.now(timezone.utc).isoformat()
                    )
                    results.setdefault(
                        self.canonical_url(
                            data["official_source_url"]
                        ),
                        data,
                    )
            except Exception:
                logging.exception(
                    "Source failed: %s",
                    source.get("name"),
                )
                self.failures.append({
                    "official_source_url": str(
                        source.get("url", "")
                    ),
                    "error": (
                        "Source processing failed; see application log."
                    ),
                })

        OUTPUT_FILE.parent.mkdir(
            parents=True,
            exist_ok=True,
        )
        OUTPUT_FILE.write_text(
            json.dumps(
                list(results.values()),
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return list(results.values())


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    scraper = FundingScraper()
    rows = scraper.run()
    print(
        f"Discovered {scraper.discovered_count}; "
        f"skipped {len(scraper.skipped)}; "
        f"failed {len(scraper.failures)}; "
        f"saved {len(rows)}"
    )
