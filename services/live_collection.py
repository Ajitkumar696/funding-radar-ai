"""Controlled Batch 1 live collection; deliberately has no notification path."""
from __future__ import annotations

from services import tls as _tls

import json
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests
from dotenv import load_dotenv

from services.groq_extractor import GroqExtractor
from services.registry_discovery import (REGISTRY_FILE, RegistryDiscovery, deduplicate,
                                          registered_providers)
from services.change_tracker import ChangeTracker
from scrapers.funding_scraper import FundingScraper
from storage.database import DEFAULT_DB_PATH, connect
from radar_patch.extract import BudgetExceeded
from radar_patch.safety import BudgetedLLM
from services.v22_integration import initialize_adapter, preflight as adapter_preflight, process_candidate

ROOT = Path(__file__).resolve().parents[1]
USER_AGENT = "FundingRadarAI/1.0 (+official public funding-page monitor)"


class RobotsDenied(requests.RequestException):
    """The provider's robots policy does not permit this URL."""


class RobotsRateLimitedSession:
    def __init__(self, delay_seconds: float = 1.0, timeout: tuple[int, int] = (10, 30),
                 session=None, max_redirects: int = 5, robots_retries: int = 2,
                 retry_backoff: float = 0.5,
                 http_retries: int = 2,
                 http_retry_backoff: float = 1.0,
                 max_retry_after: float = 60.0):
        self._session = session or requests.Session()
        self._session.headers.update({"User-Agent": USER_AGENT})
        self.headers = self._session.headers
        self.delay_seconds = max(0.0, delay_seconds)
        self.timeout = timeout
        # Retry only transient robots.txt transport failures. An unresolved policy
        # remains "unknown" and is never treated as permission to fetch.
        self.robots_retries = max(0, int(robots_retries))
        self.retry_backoff = max(0.0, float(retry_backoff))
        self.http_retries = max(0, int(http_retries))
        self.http_retry_backoff = max(0.0, float(http_retry_backoff))
        self.max_retry_after = max(0.0, float(max_retry_after))
        self._robots: dict[str, dict[str, Any]] = {}
        self._last_request: dict[str, float] = {}
        self.max_redirects = max(0, int(max_redirects))
        self.policy_diagnostics: list[dict[str, Any]] = []

    @staticmethod
    def _origin(url: str) -> str:
        parts = urlsplit(url)
        return f"{parts.scheme.lower()}://{parts.netloc.lower()}"

    def _wait(self, origin: str, seconds: float | None = None) -> None:
        delay = self.delay_seconds if seconds is None else max(self.delay_seconds, seconds)
        remaining = delay - (time.monotonic() - self._last_request.get(origin, 0.0))
        if remaining > 0:
            time.sleep(remaining)
        self._last_request[origin] = time.monotonic()

    @staticmethod
    def _safe_url(url: str) -> str:
        """Keep URLs useful in diagnostics while removing credential-like query values."""
        from urllib.parse import parse_qsl, urlencode, urlunsplit

        parts = urlsplit(url)
        sensitive = {"token", "access_token", "api_key", "apikey", "key", "password",
                     "passwd", "session", "sessionid", "authorization", "auth"}
        query = [(name, "[redacted]" if name.casefold() in sensitive else value)
                 for name, value in parse_qsl(parts.query, keep_blank_values=True)]
        safe_netloc = parts.netloc.rsplit("@", 1)[-1]
        return urlunsplit((parts.scheme, safe_netloc, parts.path,
                           urlencode(query, doseq=True), ""))

    def _robot_policy(self, url: str) -> dict[str, Any]:
        origin = self._origin(url)
        if origin in self._robots:
            return self._robots[origin]
        requested_robots_url = f"{origin}/robots.txt"
        current = requested_robots_url
        visited = set()
        response = None
        try:
            for _ in range(self.max_redirects + 1):
                if current in visited:
                    return self._cache_unknown(origin, requested_robots_url, None,
                                               "robots_redirect_loop")
                visited.add(current)
                current_origin = self._origin(current)
                response = None
                for attempt in range(self.robots_retries + 1):
                    self._wait(current_origin)
                    try:
                        response = self._session.get(
                            current, timeout=self.timeout, allow_redirects=False)
                        break
                    except requests.RequestException as exc:
                        # SSL/certificate failures and HTTP responses are not transient
                        # permission signals; do not retry them as network timeouts.
                        retryable = isinstance(
                            exc,
                            (requests.exceptions.ConnectTimeout,
                             requests.exceptions.ReadTimeout,
                             requests.exceptions.ConnectionError),
                        ) and not isinstance(exc, requests.exceptions.SSLError)
                        if not retryable or attempt >= self.robots_retries:
                            raise
                        if self.retry_backoff:
                            time.sleep(self.retry_backoff * (2 ** attempt))
                if response is None:
                    return self._cache_unknown(
                        origin, requested_robots_url, None, "robots_request_no_response", current)
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("Location")
                    if not location:
                        return self._cache_unknown(origin, requested_robots_url,
                                                   response.status_code,
                                                   "robots_redirect_missing_location", current)
                    target = urljoin(current, location)
                    if urlsplit(current).scheme.lower() == "https" and urlsplit(target).scheme.lower() != "https":
                        return self._cache_unknown(origin, requested_robots_url,
                                                   response.status_code,
                                                   "robots_https_downgrade_blocked", current)
                    current = target
                    continue
                break
            else:
                return self._cache_unknown(origin, requested_robots_url,
                                           response.status_code if response else None,
                                           "robots_redirect_limit", current)
        except requests.RequestException as exc:
            return self._cache_unknown(origin, requested_robots_url, None,
                                       f"robots_connection_failure:{type(exc).__name__}", current)

        status = response.status_code
        if status in (404, 410):
            parser = RobotFileParser(requested_robots_url)
            parser.parse([])
            policy = {"parser": parser, "status": status,
                      "robots_url": requested_robots_url,
                      "response_url": current,
                      "reason": f"robots_http_{status}_no_policy"}
        elif status == 200:
            lines = response.text.splitlines()
            directives = [line.split("#", 1)[0].strip() for line in lines]
            directives = [line for line in directives if line]
            recognized_only = all(line.partition(":")[0].strip().casefold() == "sitemap"
                                  for line in directives)
            has_agent = any(line.partition(":")[0].strip().casefold() == "user-agent"
                            for line in directives)
            if directives and not has_agent and not recognized_only:
                return self._cache_unknown(origin, requested_robots_url, status,
                                           "robots_malformed_content", current)
            parser = RobotFileParser(requested_robots_url)
            parser.parse(lines)
            policy = {"parser": parser, "status": status,
                      "robots_url": requested_robots_url,
                      "response_url": current, "reason": "robots_rules_loaded"}
        else:
            policy = {"parser": None, "status": status,
                      "robots_url": requested_robots_url,
                      "response_url": current,
                      "reason": f"robots_unexpected_http_status:{status}"}
        self._robots[origin] = policy
        return policy

    def _cache_unknown(self, origin: str, robots_url: str, status: int | None,
                       reason: str, response_url: str | None = None) -> dict[str, Any]:
        policy = {"parser": None, "status": status, "robots_url": robots_url,
                  "response_url": response_url or robots_url, "reason": reason}
        self._robots[origin] = policy
        return policy

    def diagnose(self, url: str, provider_id: str | None = None) -> dict[str, Any]:
        policy = self._robot_policy(url)
        parser = policy["parser"]
        if parser is None:
            decision = "unknown"
            reason = policy["reason"]
        else:
            from radar_patch.robots import robots_can_fetch
            allowed = robots_can_fetch(parser, USER_AGENT, url)
            decision = "allow" if allowed else "deny"
            reason = "robots_rule_allowed" if allowed else "robots_rule_disallowed"
        diagnostic = {
            "provider_id": provider_id,
            "requested_url": self._safe_url(url),
            "robots_url": self._safe_url(policy["robots_url"]),
            "robots_response_url": self._safe_url(policy["response_url"]),
            "http_status": policy["status"],
            "decision": decision,
            "reason": reason,
        }
        return diagnostic

    def check(self, url: str) -> str:
        """RobotsGate-compatible check; unreachable policy remains unknown/blocked."""
        return str(self.diagnose(url)["decision"])

    def _host_is_allowed(self, target: str, listing_url: str, allowed_hosts=()) -> bool:
        from radar_patch.robots import host_allowed
        return host_allowed(target, listing_url, allowed_hosts)

    def _http_429_wait(self, response, attempt: int) -> float | None:
        """Return a bounded Retry-After delay, or exponential fallback."""
        from email.utils import parsedate_to_datetime

        value = response.headers.get("Retry-After")
        delay = None
        if value:
            try:
                delay = max(0.0, float(value.strip()))
            except (TypeError, ValueError):
                try:
                    retry_at = parsedate_to_datetime(value)
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                    delay = max(
                        0.0,
                        (retry_at - datetime.now(timezone.utc)).total_seconds(),
                    )
                except (TypeError, ValueError, OverflowError):
                    delay = None

        if delay is not None:
            # Never retry earlier than an explicit server Retry-After.
            if delay > self.max_retry_after:
                return None
            return delay

        delay = self.http_retry_backoff * (2 ** attempt)
        return min(delay, self.max_retry_after)

    def get_checked(self, url: str, *, listing_url: str | None = None,
                    provider_id: str | None = None, allowed_hosts=(), **kwargs):
        """Fetch manually across redirects, checking host and robots policy at each hop."""
        current = url
        listing = listing_url or url
        visited = set()
        kwargs.pop("allow_redirects", None)
        kwargs.setdefault("timeout", self.timeout)
        for hop in range(self.max_redirects + 1):
            safe_current = self._safe_url(current)
            if current in visited:
                raise RobotsDenied(f"redirect_loop:{safe_current}")
            visited.add(current)
            if not self._host_is_allowed(current, listing, allowed_hosts):
                detail = {"provider_id": provider_id, "requested_url": safe_current,
                          "robots_url": self._safe_url(f"{self._origin(current)}/robots.txt"),
                          "http_status": None, "decision": "external",
                          "reason": "redirect_host_not_allowlisted"}
                self.policy_diagnostics.append(detail)
                raise RobotsDenied(f"preflight_blocked:{provider_id}:{safe_current}:redirect_host_not_allowlisted")
            diagnostic = self.diagnose(current, provider_id)
            self.policy_diagnostics.append({**diagnostic, "stage": "request" if hop == 0 else "redirect"})
            if diagnostic["decision"] != "allow":
                raise RobotsDenied(
                    f"preflight_blocked:{provider_id}:{safe_current}:{diagnostic['reason']}"
                    f":robots_url={diagnostic['robots_url']}:http_status={diagnostic['http_status']}"
                )
            origin = self._origin(current)
            parser = self._robots[origin]["parser"]
            crawl_delay = parser.crawl_delay(USER_AGENT) or parser.crawl_delay("*") or 0
            request_rate = parser.request_rate(USER_AGENT) or parser.request_rate("*")
            if request_rate and request_rate.requests:
                crawl_delay = max(crawl_delay, request_rate.seconds / request_rate.requests)
            response = None
            for attempt in range(self.http_retries + 1):
                # Apply the provider's crawl-delay between every request,
                # including retries, without double-waiting before request one.
                self._wait(origin, crawl_delay)
                response = self._session.get(
                    current, allow_redirects=False, **kwargs
                )
                if response.status_code != 429 or attempt >= self.http_retries:
                    break

                wait_seconds = self._http_429_wait(response, attempt)
                if wait_seconds is None:
                    break
                close_response = getattr(response, "close", None)
                if callable(close_response):
                    close_response()
                if wait_seconds > 0:
                    time.sleep(wait_seconds)

            if response.status_code not in (301, 302, 303, 307, 308):
                return response
            location = response.headers.get("Location")
            if not location:
                raise RobotsDenied(f"redirect_missing_location:{safe_current}")
            target = urljoin(current, location)
            if urlsplit(current).scheme.lower() == "https" and urlsplit(target).scheme.lower() != "https":
                raise RobotsDenied(f"redirect_https_downgrade_blocked:{self._safe_url(target)}")
            if not self._host_is_allowed(target, listing, allowed_hosts):
                detail = {"provider_id": provider_id, "requested_url": self._safe_url(target),
                          "robots_url": self._safe_url(f"{self._origin(target)}/robots.txt"),
                          "http_status": response.status_code, "decision": "external",
                          "reason": "redirect_host_not_allowlisted"}
                self.policy_diagnostics.append(detail)
                raise RobotsDenied(
                    f"redirect_host_not_allowlisted:{self._safe_url(target)}"
                    f":robots_url={detail['robots_url']}:http_status={response.status_code}"
                )
            current = target
        raise RobotsDenied(f"redirect_limit_exceeded:{self._safe_url(current)}")

    def get(self, url: str, **kwargs):
        return self.get_checked(url, listing_url=url, **kwargs)


def _database_match(record: dict[str, Any], db_path) -> bool:
    canonical = ChangeTracker.canonical_url(str(record["official_source_url"]))
    with connect(db_path) as con:
        if con.execute("SELECT 1 FROM opportunities WHERE official_source_url=?", (canonical,)).fetchone():
            return True
        identity = record.get("canonical_opportunity_identity") or record.get("opportunity_identity")
        if not identity:
            return False
        if con.execute(
            """SELECT 1 FROM opportunity_registry_metadata
               WHERE identity_key=? OR canonical_opportunity_identity=?""",
            (identity, identity),
        ).fetchone():
            return True
        collision = con.execute(
            """SELECT o.official_source_url FROM opportunities o
               JOIN opportunity_registry_metadata m ON m.opportunity_id=o.id
               WHERE m.source_provider_id=? AND lower(o.title)=lower(?) LIMIT 1""",
            (record.get("source_provider_id"), record.get("title")),
        ).fetchone()
        if collision and ChangeTracker.canonical_url(collision[0]) != canonical:
            record["deduplication_review"] = True
            record["deduplication_review_reason"] = "same_provider_title_matches_existing_different_url"
        return False


def _is_obvious_programme_page(record: dict[str, Any]) -> bool:
    """Reject known scheme-directory pages without call-specific evidence."""
    path = urlsplit(str(record.get("official_detail_url") or "")).path.lower()
    return "/schemes/" in path and not record.get("deadline_evidence_url")


def _write_new_json(prefix: str, payload: Any) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = ROOT / "data" / f"{prefix}_{stamp}.json"
    suffix = 1
    while path.exists():
        path = ROOT / "data" / f"{prefix}_{stamp}_{suffix}.json"
        suffix += 1
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
    return path


def _is_automatically_collectible(provider: dict[str, Any]) -> bool:
    """Only verified providers may enter automated collection."""
    return str(provider.get("verification_status", "")).strip().lower() == "verified"


def _run_batch(batch_name: str, artifact_prefix: str, db_path=DEFAULT_DB_PATH,
               max_pages_per_provider: int = 3, max_extractions: int = 5,
               rate_limit_seconds: float = 1.0, groq_max_retries: int = 3,
               provider_ids: set[str] | None = None) -> dict[str, Any]:
    """Run one bounded live pass over verified providers in one registry batch."""
    load_dotenv(ROOT / ".env")
    providers = [
        p for p in registered_providers(REGISTRY_FILE)
        if _is_automatically_collectible(p)
        and (
            (provider_ids is not None and p["provider_id"] in provider_ids)
            or (provider_ids is None and p.get("batch") == batch_name)
        )
    ]
    with closing(connect(db_path)) as adapter_con:
        initialize_adapter(adapter_con)
    session = RobotsRateLimitedSession(delay_seconds=rate_limit_seconds)

    def preflight(_connection, gate, provider_id, listing_url, url):
        with closing(connect(db_path)) as review_con:
            return adapter_preflight(review_con, gate, provider_id, listing_url, url)

    scraper = FundingScraper(timeout=(10, 30), session=session,
                             preflight=preflight, robots_gate=session)
    tracker = ChangeTracker(db_path)
    raw_records: list[dict[str, Any]] = []
    all_discovered_records: list[dict[str, Any]] = []
    report = {
        "batch": batch_name, "started_at": datetime.now(timezone.utc).isoformat(),
        "providers": {}, "inserted": 0, "existing_records": 0, "extraction_limited": 0,
        "errors": [], "groq": {"requests": 0, "usage": {"prompt_tokens": 0,
        "completion_tokens": 0, "total_tokens": 0}, "usage_metadata_status": "unavailable"},
    }
    discovery = RegistryDiscovery(scraper=scraper)
    for provider in providers:
        name = provider["provider_id"]
        stats = {"discovered": 0, "relevant": 0, "extracted": 0,
                 "duplicate": 0, "failed": 0, "inserted": 0, "existing_records": 0}
        report["providers"][name] = stats
        failures_before = len(scraper.failures)
        try:
            scraper._discovered_urls = set()
            scraper._skipped_keys = set()
            candidates = discovery.discover_provider(
                provider, max_candidates=max_pages_per_provider,
                max_source_pages=max_pages_per_provider)
            stats["discovered"] = scraper.discovered_count
            unique = deduplicate(candidates, scraper)
            stats["duplicate"] += len(candidates) - len(unique)
            relevant_records = [record for record in unique
                                if record.get("record_classification") == "individual_opportunity"
                                and not _is_obvious_programme_page(record)]
            stats["relevant"] = len(relevant_records)
            all_discovered_records.extend(unique)
            for record in relevant_records:
                if _database_match(record, db_path):
                    stats["existing_records"] += 1
                    report["existing_records"] += 1
                else:
                    raw_records.append(record)
        except Exception as exc:
            stats["failed"] += 1
            report["errors"].append({"provider_id": name, "stage": "discovery",
                                     "error": f"{type(exc).__name__}: {exc}"})
        for failure in scraper.failures[failures_before:]:
            stats["failed"] += 1
            report["errors"].append({"provider_id": name, "stage": "discovery",
                                     **failure})

    discovered_path = _write_new_json(f"{artifact_prefix}_discovered", all_discovered_records)
    report["discovered_candidates_file"] = str(discovered_path)
    to_extract = raw_records[:max_extractions]
    report["extraction_limited"] = max(0, len(raw_records) - len(to_extract))
    extractor = GroqExtractor(timeout=90, max_retries=0)
    budgeted_llm = BudgetedLLM(extractor.complete_adapter_json, max_calls=max_extractions)
    for candidate in to_extract:
        provider_id = candidate["source_provider_id"]
        try:
            with closing(connect(db_path)) as adapter_con:
                provider = next(p for p in providers if p["provider_id"] == provider_id)
                result = process_candidate(adapter_con, tracker, provider,
                                           candidate, budgeted_llm,
                                           run_id=report["started_at"], model=extractor.model)
            if result.get("skipped"):
                reason = result.get("reason", "candidate_skipped")
                report["errors"].append({"stage": "extraction", "provider_id": provider_id,
                                         "error": reason})
                if reason not in {"guidance", "programme_page", "other"}:
                    report["providers"][provider_id]["failed"] += 1
                continue
            report["providers"][provider_id]["extracted"] += 1
            outcome = result.get("tracker_outcome") or {}
            if outcome.get("created"):
                report["inserted"] += 1
                report["providers"][provider_id]["inserted"] += 1
            elif outcome:
                report["existing_records"] += 1
                report["providers"][provider_id]["existing_records"] += 1
        except BudgetExceeded as exc:
            report["extraction_limited"] = max(0, len(to_extract) - budgeted_llm.calls)
            report["errors"].append({"stage": "extraction_budget", "provider_id": provider_id,
                                     "error": str(exc)})
            break
        except Exception as exc:
            report["providers"][provider_id]["failed"] += 1
            report["errors"].append({"stage": "extraction_or_persistence", "provider_id": provider_id,
                                     "official_source_url": candidate.get("official_source_url"),
                                     "error": f"{type(exc).__name__}: {exc}"})
    report["groq"] = {
        "requests": extractor.request_count,
        "budgeted_calls": budgeted_llm.calls,
        "usage": extractor.usage,
        "usage_metadata_status": "available" if extractor.usage_metadata_available else "unavailable",
        "errors": [e["error"] for e in report["errors"] if e.get("stage") in {"extraction", "extraction_or_persistence", "extraction_budget"}],
    }
    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    report_path = _write_new_json(f"{artifact_prefix}_report", report)
    report["report_file"] = str(report_path)
    return report


def run_batch1(db_path=DEFAULT_DB_PATH, max_pages_per_provider: int = 3,
               max_extractions: int = 5, rate_limit_seconds: float = 1.0) -> dict[str, Any]:
    return _run_batch("india_national", "phase74_batch1", db_path,
                      max_pages_per_provider, max_extractions, rate_limit_seconds)


def run_batch2(db_path=DEFAULT_DB_PATH, max_pages_per_provider: int = 3,
               max_extractions: int = 5, rate_limit_seconds: float = 1.0) -> dict[str, Any]:
    """Run one bounded live pass over only the Indian state-level providers."""
    return _run_batch("india_state", "phase75_batch2", db_path,
                      max_pages_per_provider, max_extractions, rate_limit_seconds)


def run_batch3(db_path=DEFAULT_DB_PATH, rate_limit_seconds: float = 1.0,
               extraction_budget: int = 5) -> dict[str, Any]:
    """Run the bounded international provider pass and stop after Batch 3."""
    if not 0 <= extraction_budget <= 5:
        raise ValueError("Batch 3 extraction_budget must be between 0 and 5")
    return _run_batch("international", "phase76_batch3", db_path,
                      max_pages_per_provider=3, max_extractions=extraction_budget,
                      rate_limit_seconds=rate_limit_seconds, groq_max_retries=0)


def run_quality_improvement(db_path=DEFAULT_DB_PATH, rate_limit_seconds: float = 1.0,
                            extraction_budget: int = 5) -> dict[str, Any]:
    """Run Phase 7.7 once across all configured providers, without notifications."""
    if not 0 <= extraction_budget <= 5:
        raise ValueError("Phase 7.7 extraction_budget must be between 0 and 5")
    providers = [
        p for p in registered_providers(REGISTRY_FILE)
        if _is_automatically_collectible(p)
    ]
    return _run_batch("all_configured", "phase77_quality_improvement", db_path,
                      max_pages_per_provider=3, max_extractions=extraction_budget,
                      rate_limit_seconds=rate_limit_seconds, groq_max_retries=0,
                      provider_ids={p["provider_id"] for p in providers})


if __name__ == "__main__":
    print(json.dumps(run_batch1(), indent=2, ensure_ascii=False))
