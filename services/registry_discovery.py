"""Offline-testable discovery orchestration for the provider registry."""
from __future__ import annotations

from services.grants_gov_client import GrantsGovClient

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

import yaml

from scrapers.funding_scraper import FundingScraper, ScrapedCandidate
from radar_patch import classify as v22_classify

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_FILE = ROOT / "config" / "provider_registry.yaml"
FUNDING_TYPES = ("grants", "fellowships", "startup_funding", "collaboration", "loans", "equity")
TYPE_TERMS = {
    "grants": ("grant", "grant-in-aid"),
    "fellowships": ("fellowship",),
    "startup_funding": (
        "startup", "start-up", "entrepreneurship", "seed funding", "incubation"
    ),
    "collaboration": (
        "collaboration", "collaborative", "partnership", "joint call", "consortium"
    ),
    "loans": ("loan", "debt financing", "credit facility"),
    "equity": ("equity", "venture capital", "shareholding"),
}
DATE_RE = re.compile(
    r"\b(?:deadline|last submission date|closing date|last date|applications? close|submit by)\D{0,40}"
    r"(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}[/-]\d{1,2}[/-]\d{1,2}|"
    r"\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]+\s+\d{4}|"
    r"[A-Za-z]+\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4})\b",
    re.I,
)
AMOUNT_RE = re.compile(r"(?:[$£€¥₹]\s?\d[\d,]*(?:\.\d+)?|\b\d[\d,]*(?:\.\d+)?\s?(?:million|billion|thousand|lakhs?|crores?|usd|gbp|eur|jpy))", re.I)


def load_registry(path: Path = REGISTRY_FILE) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def registered_providers(path: Path = REGISTRY_FILE) -> list[dict[str, Any]]:
    registry = load_registry(path)
    providers = []
    for batch, entries in registry.get("groups", {}).items():
        for provider in entries or []:
            target = dict(provider)
            target["batch"] = batch
            target["url"] = provider.get("official_funding_page") or provider.get("official_homepage")
            target["name"] = provider.get("provider_name")
            target["scraper_name"] = str(provider.get("provider_id", "")).rsplit("-", 1)[-1]
            providers.append(target)
    return providers


def _funding_types(provider: dict[str, Any], candidate: ScrapedCandidate) -> list[str]:
    # Categories must be supported by this opportunity's own evidence.
    # Provider capabilities are deliberately not used here.
    text = " ".join(
        (candidate.title or "", candidate.summary or "", candidate.source_text or "")
    ).lower()
    detected = {
        kind for kind, terms in TYPE_TERMS.items()
        if any(term in text for term in terms)
    }
    return [kind for kind in FUNDING_TYPES if kind in detected]


def _evidence(candidate: ScrapedCandidate) -> dict[str, str | None]:
    text = candidate.source_text
    low = text.lower()
    # BIRAC listing rows provide separate announcement and submission dates.
    # Always prefer the explicitly labelled submission date and its own time.
    labelled_deadline = None
    if candidate.agency.strip().lower() == "birac":
        labelled_deadline = re.search(
            r"(?:Last Submission Date|Last Date of Submission)\s*:?\s*"
            r"(\d{2}-\d{2}-\d{4})"
            r"(?:\s+(\d{1,2}:\d{2})(?:\s*(AM|PM))?)?",
            text,
            re.I,
        )

    deadline_match = DATE_RE.search(text)
    deadline = bool(labelled_deadline or deadline_match)
    deadline_value = None
    deadline_evidence = None

    if labelled_deadline:
        try:
            parsed = datetime.strptime(
                labelled_deadline.group(1), "%d-%m-%Y"
            )
            clock_text = labelled_deadline.group(2)
            ampm = labelled_deadline.group(3)

            if clock_text:
                if ampm:
                    parsed_clock = datetime.strptime(
                        f"{clock_text} {ampm.upper()}", "%I:%M %p"
                    )
                else:
                    parsed_clock = datetime.strptime(clock_text, "%H:%M")

                parsed = parsed.replace(
                    hour=parsed_clock.hour,
                    minute=parsed_clock.minute,
                )
                deadline_value = parsed.isoformat(timespec="minutes")
            else:
                deadline_value = parsed.date().isoformat()

            deadline_evidence = (
                f"{deadline_value} from {labelled_deadline.group(0)}"
            )
        except ValueError:
            deadline = False

    elif deadline_match:
        deadline_value = deadline_match.group(1)
        deadline_evidence = deadline_match.group(0)
        try:
            parsed = datetime.strptime(deadline_value, "%d-%m-%Y")
            clock = re.search(
                r"(?:Last Submission Date|Last Date of Submission)\\s*:?\\s*"
                r"\\d{2}-\\d{2}-\\d{4}\\s+"
                r"(\\d{1,2}:\\d{2})(?:\\s*(AM|PM))?",
                text,
                re.I,
            )
            if clock:
                clock_text = clock.group(1)
                ampm = clock.group(2)
                if ampm:
                    parsed_clock = datetime.strptime(
                        f"{clock_text} {ampm.upper()}", "%I:%M %p"
                    )
                else:
                    parsed_clock = datetime.strptime(clock_text, "%H:%M")

                parsed = parsed.replace(
                    hour=parsed_clock.hour,
                    minute=parsed_clock.minute,
                )
                deadline_value = parsed.isoformat(timespec="minutes")
                deadline_evidence = (
                    f"{deadline_value} from {deadline_match.group(0)}"
                )
            else:
                deadline_value = parsed.date().isoformat()
        except ValueError:
            pass

    eligibility = any(term in low for term in ("eligib", "applicant", "who can apply", "research institution"))
    funding_amount = AMOUNT_RE.search(text)
    if any(term in low for term in ("withdrawn", "call withdrawn", "opportunity withdrawn")):
        status = "withdrawn"
    elif any(term in low for term in ("closed", "call is closed", "applications are closed")):
        status = "closed"
    elif any(term in low for term in ("currently open", "applications are open", "call is open")):
        status = "open"
    else:
        status = "unknown"
    # DBT eProMIS listing rows contain authoritative, explicitly labelled
    # dates and status. Prefer those over dates elsewhere in the attached PDF.
    url = candidate.official_source_url
    is_dbt = candidate.agency.strip().lower() == "dbt"
    evidence_url = candidate.source_page_url if is_dbt else candidate.official_source_url

    if is_dbt:
        close_match = re.search(
            r"(?im)^\s*Close Date\s*:\s*(\d{2}/\d{2}/\d{4}|\d{4}-\d{2}-\d{2})",
            text,
        )
        if close_match:
            raw_close_date = close_match.group(1)
            try:
                date_format = (
                    "%d/%m/%Y"
                    if "/" in raw_close_date
                    else "%Y-%m-%d"
                )
                deadline_value = datetime.strptime(
                    raw_close_date, date_format
                ).date().isoformat()
                deadline_evidence = f"Close Date: {raw_close_date}"
            except ValueError:
                pass

        status_match = re.search(
            r"(?im)^\s*Status\s*:\s*(Open|Closed|Withdrawn)\s*$",
            text,
        )
        if status_match:
            status = status_match.group(1).lower()
            status_evidence = f"Status: {status_match.group(1)}"
        else:
            status_evidence = None
    else:
        status_evidence = status if status != "unknown" else None

    return {
        "deadline": deadline_value,
        "date_evidence": deadline_evidence,
        "status": status,
        "status_evidence": status_evidence,
        "title_evidence_url": url,
        "deadline_evidence_url": evidence_url if deadline_value else None,
        "eligibility_evidence_url": url if eligibility else None,
        "funding_amount_evidence_url": url if funding_amount else None,
        "status_evidence_url": evidence_url if status_evidence else None,
    }


def _identity(provider_id: str, title: str, official_url: str, deadline: str | None = None) -> str:
    normalized = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
    # URL keeps same-title calls distinct. A confirmed deadline adds a stable alias clue.
    discriminator = f"{deadline or 'unknown'}:{FundingScraper.canonical_url(official_url)}"
    return f"{provider_id}:{normalized}:{discriminator.lower()}"


def classify_page(provider_id: str, url: str, title: str = "", text: str = "") -> str:
    """Conservative page-kind gate used before any record can reach Groq."""
    parts = urlsplit(url)
    path = parts.path.lower().rstrip("/") or "/"
    title_text = title.lower()
    body = text.lower()
    if path == "/" or path.rsplit("/", 1)[-1] in {"index.php", "index.html", "home.php"}:
        return "homepage"
    # UKRI Funding Finder: catalogue and pagination routes, not individual calls.
    if provider_id == "UK-UKRI" and (
        path == "/opportunity"
        or re.fullmatch(r"/opportunity/page/[0-9]+", path)
    ):
        return "listing_page"

    # Match "search" as a path segment, not as a substring of "research".
    path_segments = {segment for segment in path.split("/") if segment}
    if (
        any(term in path for term in ("sitemap", "contact", "about"))
        or "search" in path_segments
    ):
        return "irrelevant"
    is_csir_call = provider_id == "IN-NAT-CSIR" and any(
        marker in path for marker in ("call-for-proposals/", "call-proposals-", "call-for-proposals-"))
    is_dbt_announcement_pdf = (
        provider_id == "IN-NAT-DBT"
        and parts.netloc.lower() == "dbtepromis.nic.in"
        and path.startswith("/documents/attach/")
        and path.endswith(".pdf")
    )
    if "news" in path and not is_csir_call and not is_dbt_announcement_pdf:
        return "irrelevant"
    if title_text.strip() in {"about us", "publications", "site map", "sitemap", "home"}:
        return "irrelevant"
    # Provider-known scheme/funding catalogue pages describe programmes, not calls.
    if provider_id == "IN-KL-KSUM" and (path == "/schemes" or path.startswith("/schemes/")):
        return "programme_page"
    if provider_id == "IN-NAT-DBT" and path.lower().rstrip("/") == "/allannouncementsdetails.aspx":
        return "listing_page"
    # DBT-CTEP is a standing support programme, not an active-call feed.
    # Its application, guidance and committee-results pages must not become alerts.
    if provider_id == "IN-NAT-DBT" and path in {
        "/staticapply.htm",
        "/staticguidelines.htm",
        "/staticconferenceguidelines.htm",
        "/statictravelguidelines.htm",
        "/staticexhibitionguidelines.htm",
        "/staticlectureguidelines.htm",
    }:
        return "guidance_page"
    if provider_id == "IN-NAT-DBT" and path == "/staticresults.htm":
        return "irrelevant"
    if provider_id == "IN-NAT-ICAR" and path.lower().rstrip("/") == "/en/circulars-data":
        return "listing_page"
    if provider_id == "IN-OD-STARTUP-ODISHA" and path.lower().rstrip("/") == "/startup-incentives":
        return "programme_page"
    # Startup Odisha notices are a discovery feed, not funding opportunities.
    # The dedicated notice collector stores them separately for manual review.
    if provider_id == "IN-OD-STARTUP-ODISHA" and path.lower().rstrip("/") == "/startup-notifications":
        return "listing_page"
    if provider_id == "IN-OD-STARTUP-ODISHA" and path.lower().rstrip("/") == "/all-schemes":
        return "listing_page"
    if provider_id == "IN-OD-STARTUP-ODISHA" and path.lower().rstrip("/") == "/startup-guidelines":
        return "programme_page"
    if provider_id == "IN-MH-MSINS" and path.lower() in {"/fundingprograms", "/fundingprograms/"}:
        return "listing_page"
    if provider_id in {"US-NSF", "UK-UKRI", "EU-EC-RESEARCH", "JP-JSPS", "GB-WELLCOME"} and path in {
            "/funding", "/apply-for-funding", "/funding_en", "/english/e-programs",
            "/research-funding/schemes"}:
        return "listing_page" if path != "/research-funding/schemes" else "programme_page"
    if provider_id == "US-NIH" and path.endswith("/explore-nih-opportunities"):
        return "listing_page"
    if provider_id == "IN-NAT-BIRAC" and path.endswith("/cfp.php"):
        return "listing_page"
    if provider_id == "IN-NAT-CSIR" and "call-for-proposals-announcements" in path:
        return "listing_page"
    generic_guidance = ("getting-started", "submitting-proposal", "how-to", "howtosubmit",
                        "guidance", "guidelines", "prepare-to-apply", "apply-for-funding")
    if any(term in path for term in generic_guidance):
        return "guidance_page"
    if any(term in title_text for term in ("getting started", "submitting your proposal",
                                            "how to apply", "how to submit", "application guidance")):
        return "guidance_page"
    if any(term in path for term in ("/funding", "/opportunities", "/calls", "/announcements", "/cfp")):
        if path.endswith(("/funding", "/opportunities", "/calls", "/announcements", "/cfp")):
            return "listing_page"
    if any(word in title_text for word in ("funding programs", "funding programmes", "incentive", "scheme", "programmes")):
        if not any(term in title_text for term in ("call", "solicitation", "invitation")):
            return "programme_page"
    result = v22_classify.classify(title, text)
    if result.kind == "individual_call":
        return "individual_opportunity"
    if result.kind == "guidance":
        return "guidance_page"
    if result.kind == "programme_page":
        return "programme_page"
    if any(word in title_text for word in ("news", "contact", "about us", "home")):
        return "irrelevant"
    if any(word in path for word in ("/funding", "/incentive", "/scheme", "/program")):
        return "programme_page"
    return "irrelevant"


def enrich_candidate(provider: dict[str, Any], candidate: ScrapedCandidate,
                     discovered_at: str | None = None) -> dict[str, Any]:
    discovered = discovered_at or datetime.now(timezone.utc).isoformat()
    record = {
        "title": candidate.title,
        "source_agency": provider["provider_name"],
        "official_source_url": candidate.official_source_url,
        "official_detail_url": candidate.official_source_url,
        "source_page_url": candidate.source_page_url,
        "source_provider_id": provider["provider_id"],
        "provider_batch": provider["batch"],
        "summary": candidate.summary or None,
        "source_text": candidate.source_text,
        "announced_date": candidate.announced_date,
        "deadline": candidate.deadline,
        "status": "unknown",
        "discovered_at": discovered,
        "funding_types": _funding_types(provider, candidate),
        "opportunity_identity": _identity(provider["provider_id"], candidate.title,
                                           candidate.official_source_url, candidate.deadline),
        "canonical_opportunity_identity": _identity(provider["provider_id"], candidate.title,
                                                     candidate.official_source_url, candidate.deadline),
        "deduplication_review": False,
        "evidence": candidate.evidence,
        "record_classification": classify_page(provider["provider_id"], candidate.official_source_url,
                                                candidate.title, candidate.source_text),
    }
    extracted = _evidence(candidate)
    # Missing extractor values must never erase valid scraper metadata.
    record.update(extracted)
    record["title_evidence"] = candidate.title
    record["summary_evidence"] = candidate.summary or None
    return record


def deduplicate(records: Iterable[dict[str, Any]], scraper: FundingScraper | None = None) -> list[dict[str, Any]]:
    canonical = scraper.canonical_url if scraper else FundingScraper.canonical_url
    seen_urls: set[str] = set()
    title_urls: dict[tuple[str, str], str] = {}
    result = []
    for record in records:
        url = canonical(record["official_detail_url"])
        identity = record.get("opportunity_identity")
        if url in seen_urls:
            continue
        seen_urls.add(url)
        record = dict(record)
        title_key = (str(record.get("source_provider_id") or ""),
                     re.sub(r"[^a-z0-9]+", " ", str(record.get("title") or "").lower()).strip())
        prior_url = title_urls.get(title_key)
        if prior_url and prior_url != url:
            record["deduplication_review"] = True
            record["deduplication_review_reason"] = "same_provider_title_different_canonical_url"
        title_urls.setdefault(title_key, url)
        record["official_source_url"] = url
        record["official_detail_url"] = url
        result.append(record)
    return result


class RegistryDiscovery:
    """Use the existing scraper against registry funding-page targets."""

    def __init__(self, scraper: FundingScraper | None = None, registry_path: Path = REGISTRY_FILE):
        self.scraper = scraper or FundingScraper()
        self.registry_path = registry_path
        self.grants_gov_client = GrantsGovClient()

  
    def discover_provider(self, provider: dict[str, Any], discovered_at: str | None = None,
                          max_candidates: int | None = None,
                          max_source_pages: int | None = None,
                          max_listing_pages: int = 1,
                          max_programme_children: int | None = None) -> list[dict[str, Any]]:

        # NIH is discovered from the official Grants.gov API, not NIH HTML pages.
        if provider.get("provider_id") == "US-NIH":
            api_items = self.grants_gov_client.get_nih_opportunities(
                limit=max_candidates or 10
            )
            api_records = []
            for item in api_items:
                opportunity_id = str(item.get("opportunity_id") or "").strip()
                agency_code = str(item.get("agency_code") or "").strip()
                title = str(item.get("title") or "").strip()
                api_status = str(item.get("api_status") or "").strip().casefold()

                # Fail closed: only the expected NIH agency and numeric Grants.gov IDs.
                if agency_code != "HHS-NIH11" or not opportunity_id.isdigit() or not title:
                    continue

                detail_url = f"https://www.grants.gov/search-results-detail/{opportunity_id}"
                summary = str(item.get("summary") or "").strip()
                deadline = item.get("deadline")
                source_text = "\n".join(part for part in (
                    title,
                    "U.S. National Institutes of Health",
                    "NIH grant opportunity",
                    f"Opportunity number: {item.get('opportunity_number') or ''}",
                    f"Agency code: {agency_code}",
                    f"API status: {api_status}",
                    f"Synopsis: {summary}",
                    f"Closing date: {deadline or ''}",
                ) if part)

                candidate = ScrapedCandidate(
                    agency="U.S. National Institutes of Health",
                    title=title,
                    official_source_url=detail_url,
                    source_page_url=detail_url,
                    summary=summary,
                    source_text=source_text,
                    deadline=deadline,
                    evidence=title,
                    discovered_at=discovered_at or "",
                )
                record = enrich_candidate(provider, candidate, discovered_at)
                record["record_classification"] = "individual_opportunity"
                record["api_status"] = api_status
                record["source_metadata"] = {
                    "source": "grants.gov_api",
                    "agency_code": agency_code,
                    "opportunity_id": opportunity_id,
                    "opportunity_number": item.get("opportunity_number"),
                    "api_status": api_status,
                }
                api_records.append(record)

            return api_records

        # Reserve a bounded part of the total page budget for programme children.
        initial_page_budget = max_source_pages
        if max_source_pages is not None and max_source_pages > 1:
            child_reserve = min(max(1, max_source_pages // 4), max_source_pages - 1)
            initial_page_budget = max_source_pages - child_reserve

        rows = self.scraper.scrape_source(
            provider,
            max_candidates=max_candidates,
            max_source_pages=initial_page_budget,
            max_listing_pages=max_listing_pages,
        )

        records = [
            enrich_candidate(provider, row, discovered_at)
            for row in rows
        ]

        individual_records = [
            row for row in records
            if row["record_classification"] == "individual_opportunity"
        ]

        programme_queue = []

        for row in records:
            classification = row["record_classification"]

            if classification == "individual_opportunity":
                continue

            self.scraper.rejected.append({
                "provider_id": provider["provider_id"],
                "source_url": row["official_source_url"],
                "title": str(row.get("title") or "")[:300],
                "classification": classification,
                "rejection_reason": "non_individual_classification",
            })

            if classification == "programme_page":
                programme_queue.append(row)

        expanded_programmes: set[str] = set()

        while programme_queue:
            row = programme_queue.pop(0)
            parent_url = self.scraper.canonical_url(row["official_source_url"])

            if parent_url in expanded_programmes:
                continue

            expanded_programmes.add(parent_url)

            children = self.scraper.discover_programme_children(
                provider,
                parent_url,
                max_source_pages=max_source_pages,
                max_candidates=max_candidates,
                accepted_count=len(individual_records),
                max_children=max_programme_children,
            )

            for child in children:
                enriched = enrich_candidate(provider, child, discovered_at)
                child_url = self.scraper.canonical_url(child.official_source_url)
                context = getattr(self.scraper, "_child_context", {}).get(child_url, {})

                child_classification = enriched["record_classification"]
                child_rejection = None

                if child_classification != "individual_opportunity":
                    child_rejection = "non_individual_classification"
                elif not self.scraper._has_call_evidence(child.source_text):
                    child_rejection = "missing_explicit_call_evidence"

                self.scraper.child_discoveries.append({
                    **context,
                    "page_title": child.title[:300],
                    "classification": child_classification,
                    "rejection_reason": child_rejection,
                })

                if child_rejection:
                    self.scraper.rejected.append({
                        "provider_id": provider["provider_id"],
                        "source_url": child_url,
                        "title": child.title[:300],
                        "classification": child_classification,
                        "rejection_reason": child_rejection,
                        "parent_url": context.get(
                            "parent_url", row["official_source_url"]
                        ),
                        "anchor_text": context.get("anchor_text", ""),
                    })

                    if child_classification == "programme_page":
                        programme_queue.append(enriched)

                    continue

                individual_records.append(enriched)

        return individual_records


    def discover_all(self, discovered_at: str | None = None) -> list[dict[str, Any]]:
        records = []
        for provider in registered_providers(self.registry_path):
            records.extend(self.discover_provider(provider, discovered_at))
        return deduplicate(records, self.scraper)
