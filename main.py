from __future__ import annotations

from services import tls as _tls

import json
import logging
import os
import time
import uuid
import argparse
import hashlib
from datetime import datetime, timezone
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env", override=True)

"""Phase 7: Funding Radar orchestration."""

from notifications.telegram_notifier import TelegramNotifier
from scrapers.funding_scraper import FundingScraper, OUTPUT_FILE
from services.change_tracker import ChangeTracker
from services.provider_health import (
    initialize_provider_health, active_cooldown,
    record_provider_failure, record_provider_success,
)
from services.groq_extractor import GroqExtractor
from storage.database import DEFAULT_DB_PATH as STORAGE_DEFAULT_DB_PATH
from storage.database import connect
from services.live_collection import RobotsRateLimitedSession, _database_match
from services.registry_discovery import RegistryDiscovery, deduplicate, registered_providers
from services.v22_integration import initialize_adapter, preflight as adapter_preflight, process_candidate
from radar_patch.extract import BudgetExceeded
from radar_patch.safety import BudgetedLLM

ROOT = Path(__file__).resolve().parent


def _configured_database_path() -> Path:
    return Path(os.getenv("FUNDING_RADAR_DB") or STORAGE_DEFAULT_DB_PATH)


DEFAULT_DB_PATH = _configured_database_path()
CANDIDATES_FILE = OUTPUT_FILE
NOTIFIABLE_EVENT_TYPES = {"new_opportunity", "deadline_changed", "status_changed",
                          "funding_amount_changed", "application_link_changed"}


class PipelineAlreadyRunning(RuntimeError):
    """Raised when another process currently owns the pipeline lock."""


class WindowsRunLock:
    """Cross-platform, process-wide, non-blocking pipeline lock."""

    def __init__(self, path: Path):
        self.path = path
        self.handle = None
        self._windows = os.name == "nt"

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+b")

        try:
            self.handle.seek(0, os.SEEK_END)
            if self.handle.tell() == 0:
                self.handle.write(b"0")
                self.handle.flush()

            self.handle.seek(0)

            if self._windows:
                import msvcrt
                msvcrt.locking(
                    self.handle.fileno(), msvcrt.LK_NBLCK, 1
                )
            else:
                import fcntl
                fcntl.flock(
                    self.handle.fileno(),
                    fcntl.LOCK_EX | fcntl.LOCK_NB,
                )

            return self

        except (OSError, ImportError) as exc:
            self.handle.close()
            self.handle = None
            raise PipelineAlreadyRunning(
                "Funding Radar pipeline is already running"
            ) from exc

    def __exit__(self, *_):
        if self.handle:
            try:
                self.handle.seek(0)
                if self._windows:
                    import msvcrt
                    msvcrt.locking(
                        self.handle.fileno(), msvcrt.LK_UNLCK, 1
                    )
                else:
                    import fcntl
                    fcntl.flock(
                        self.handle.fileno(), fcntl.LOCK_UN
                    )
            finally:
                self.handle.close()
                self.handle = None


def _write_run_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def persist_records(records: list[dict[str, Any]], tracker: ChangeTracker) -> dict[str, Any]:
    persisted = 0
    updated = 0
    failures = []
    for record in records:
        try:
            outcome = tracker.apply(record)
            persisted += 1
            updated += bool(outcome.get("updated"))
        except Exception as exc:
            logging.exception("Could not persist extracted opportunity: %s",
                              record.get("official_source_url"))
            failures.append({"stage": "persistence", "candidate": record,
                             "error": f"{type(exc).__name__}: {exc}"})
    return {"persisted": persisted, "updated": updated, "failed": failures}


def deliver_pending_notifications(tracker: ChangeTracker,
                                  notifier: TelegramNotifier) -> tuple[int, list[dict[str, Any]]]:
    notified = 0
    failures = []
    for event in tracker.pending_events(notifiable_only=True):
        if event.get("event_type") not in NOTIFIABLE_EVENT_TYPES or not event.get("evidence"):
            continue
        try:
            delivered = notifier.send_event(event)
        except Exception as exc:
            failures.append({"stage": "notification", "event": event,
                             "error": f"{type(exc).__name__}: {exc}"})
            continue
        if delivered:
            notified += 1
        else:
            failures.append({"stage": "notification", "event": event,
                             "error": (getattr(notifier, "last_error", None)
                                       or "Telegram delivery failed; see notification_deliveries")})
    return notified, failures


def split_daily_digest(message: str, limit: int = 4000) -> list[str]:
    """Split a digest on real line boundaries within Telegram's message limit."""
    if not isinstance(message, str):
        raise TypeError("Digest message must be text")
    if limit < 100:
        raise ValueError("Telegram message limit must be at least 100 characters")
    if len(message) <= limit:
        return [message]

    capacity = limit - 32
    chunks = []
    current = []

    for original_line in message.splitlines():
        line_parts = [
            original_line[i:i + capacity]
            for i in range(0, max(1, len(original_line)), capacity)
        ]
        for line in line_parts:
            candidate = "\n".join(current + [line])
            if current and len(candidate) > capacity:
                chunks.append("\n".join(current))
                current = [line]
            else:
                current.append(line)

    if current:
        chunks.append("\n".join(current))

    total = len(chunks)
    result = [
        f"{chunk}\n\n(Part {index}/{total})"
        for index, chunk in enumerate(chunks, 1)
    ]

    if any(len(part) > limit for part in result):
        raise ValueError("Unable to split digest within Telegram's message limit")

    return result

def deliver_daily_digest(tracker: ChangeTracker, notifier: TelegramNotifier,
                         now: datetime | None = None) -> tuple[int, list[dict[str, Any]]]:
    """Deliver the one India-local digest; uncertain claims are never replayed."""
    claim = tracker.claim_daily_digest(now)
    if not claim.get("claimed"):
        if claim.get("status") == "uncertain":
            return 0, [{"stage": "daily_digest", "digest_date": claim["digest_date"],
                        "error": "Digest delivery outcome is uncertain and requires manual review."}]
        return 0, []

    digest_date = claim["digest_date"]
    token = claim["claim_token"]
    try:
        message = notifier.format_daily_digest(digest_date, claim["events"])
    except Exception as exc:
        reason = f"Digest formatting failed: {type(exc).__name__}: {exc}"
        tracker.finish_daily_digest(digest_date, token, "failed", error_message=reason, now=now)
        return 0, [{"stage": "daily_digest", "digest_date": digest_date, "error": reason}]
    parts = split_daily_digest(message)
    message_ids = []

    for index, part in enumerate(parts):
        try:
            response = notifier.send_text(part)
            message_id = response.get("message_id")
            if message_id is None:
                raise RuntimeError("Telegram response omitted the message receipt")
            message_ids.append(str(message_id))
        except Exception as exc:
            # Once any earlier part was delivered, retrying the whole digest
            # could duplicate those alerts. Quarantine the entire digest.
            uncertain = bool(message_ids) or notifier.uncertain_delivery(exc)
            status = "uncertain" if uncertain else "failed"
            reason = f"{type(exc).__name__}: {exc}"[:900]
            tracker.finish_daily_digest(
                digest_date, token, status,
                error_message=("UNCERTAIN_DELIVERY: " if uncertain else "") + reason,
                external_message_id=",".join(message_ids) or None,
                now=now,
            )
            return 0, [{
                "stage": "daily_digest",
                "digest_date": digest_date,
                "error": reason,
                "delivered_parts": len(message_ids),
                "total_parts": len(parts),
            }]

    recorded = tracker.finish_daily_digest(
        digest_date, token, "sent",
        external_message_id=",".join(message_ids), now=now)
    if not recorded:
        # Do not retry: Telegram has already confirmed delivery, and a lost claim
        # means local reconciliation is required to avoid a duplicate message.
        return 1, [{"stage": "daily_digest", "digest_date": digest_date,
                    "error": "Telegram confirmed delivery but the active claim could not be recorded."}]
    return 1, []


def write_diagnostics(path: Path, skipped: list[dict[str, Any]],
                      failures: list[dict[str, Any]],
                      rejected: list[dict[str, Any]] | None = None,
                      child_discoveries: list[dict[str, Any]] | None = None,
                      preflight: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    try:
        diagnostic = {"skipped": skipped, "failed": failures}
        if rejected:
            diagnostic["rejected"] = rejected
        if child_discoveries:
            diagnostic["child_discoveries"] = child_discoveries
        if preflight:
            diagnostic["preflight"] = preflight
        path.write_text(json.dumps(diagnostic,
                                   indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        return {"stage": "diagnostics", "path": str(path),
                "error": f"{type(exc).__name__}: {exc}"}
    return None


def _retain_candidates_for_comparison(candidates: list[dict[str, Any]], db_path,
                                      failures: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Run duplicate diagnostics while retaining known candidates for re-extraction."""
    retained = []
    for row in candidates:
        try:
            _database_match(row, db_path)
        except Exception as exc:
            failures.append({"stage": "database_match", "provider_id": row.get("source_provider_id"),
                             "official_source_url": row.get("official_source_url"),
                             "error": f"{type(exc).__name__}: {exc}"})
        retained.append(row)
    return retained


def _groq_retry_count() -> int:
    """Validate retry configuration without printing or exposing credentials."""
    raw = os.getenv("FUNDING_RADAR_GROQ_MAX_RETRIES", "2").strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("FUNDING_RADAR_GROQ_MAX_RETRIES must be an integer from 0 to 5") from exc
    if not 0 <= value <= 5:
        raise ValueError("FUNDING_RADAR_GROQ_MAX_RETRIES must be from 0 to 5")
    return value


def _run_pipeline(db_path=DEFAULT_DB_PATH, max_pages_per_provider: int = 3,
                  max_groq_calls: int = 5, run_id: str = "",
                  diagnostics_path: Path | None = None,
                  provider_ids: set[str] | None = None, preview: bool = False,
                  send_notifications: bool = True):
    """Run the existing application entry point through the V2.2 adapter gate."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if max_pages_per_provider < 1 or max_groq_calls < 0:
        raise ValueError("page and Groq budgets must be non-negative (page budget at least one)")
    retry_count = _groq_retry_count()
    if not preview and not os.getenv("GROQ_API_KEY", "").strip():
        raise RuntimeError("GROQ_API_KEY is required before pipeline discovery can start")
    providers = registered_providers()
    if provider_ids:
        unknown = set(provider_ids) - {provider["provider_id"] for provider in providers}
        if unknown:
            raise ValueError(f"Unknown provider IDs: {', '.join(sorted(unknown))}")
        providers = [provider for provider in providers if provider["provider_id"] in provider_ids]
    if not providers:
        raise ValueError("No providers selected")

    # Persistent cooldown state is used in preview and production.
    if not preview:
        initialize_provider_health(db_path)

    tracker = None
    if not preview:
        tracker = ChangeTracker(db_path)
        with closing(connect(db_path)) as con:
            initialize_adapter(con)

    session = RobotsRateLimitedSession(delay_seconds=1.0, timeout=(10, 30))
    preflight_diagnostics: list[dict[str, Any]] = []

    def preflight(_connection, gate, provider_id, listing_url, url):
        if preview:
            from radar_patch.provider_meta import allowed_hosts_for
            from radar_patch.robots import preflight as robots_preflight
            decision, _reason = robots_preflight(
                gate, url, listing_url, allowed_hosts_for(provider_id))
            if decision != "allow":
                diagnose = getattr(gate, "diagnose", None)
                if decision in {"deny", "unknown"} and callable(diagnose):
                    details = diagnose(url, provider_id)
                else:
                    parts = urlsplit(url)
                    safe_url = getattr(session, "_safe_url", lambda value: value)(url)
                    robots_url = getattr(session, "_safe_url", lambda value: value)(
                        f"{parts.scheme.lower()}://{parts.netloc.lower()}/robots.txt")
                    details = {
                        "provider_id": provider_id,
                        "requested_url": safe_url,
                        "robots_url": robots_url,
                        "robots_response_url": None,
                        "http_status": None,
                        "decision": decision,
                        "reason": _reason,
                    }
                details["reason"] = _reason
                preflight_diagnostics.append(details)
            return decision == "allow"
        with closing(connect(db_path)) as review_con:
            allowed = adapter_preflight(review_con, gate, provider_id, listing_url, url)
        if not allowed:
            diagnose = getattr(gate, "diagnose", None)
            if callable(diagnose):
                preflight_diagnostics.append(diagnose(url, provider_id))
        return allowed

    scraper = FundingScraper(timeout=(10, 30), session=session,
                             preflight=preflight, robots_gate=session)
    scraper.preflight_diagnostics = preflight_diagnostics
    discovery = RegistryDiscovery(scraper=scraper)
    candidates, failures = [], []
    provider_stats = {}
    provider_notices = []
    for provider in providers:
        provider_id = provider["provider_id"]
        preflight_start = len(preflight_diagnostics)
        policy_start = len(getattr(session, "policy_diagnostics", []))

        cooldown = None if preview else active_cooldown(db_path, provider_id)
        if cooldown:
            provider_stats[provider_id] = {
                "discovered": 0,
                "relevant": 0,
                "failed": 0,
                "status": "temporarily_unavailable",
                "retry_after": cooldown["retry_after"],
                "failure_class": cooldown["failure_class"],
            }
            logging.warning(
                "Provider %s skipped until %s (%s)",
                provider_id, cooldown["retry_after"], cooldown["failure_class"]
            )
            continue

        try:
            scraper._discovered_urls = set()
            scraper._skipped_keys = set()
            rows = discovery.discover_provider(
                provider, max_candidates=max_pages_per_provider,
                max_source_pages=max_pages_per_provider,
                max_listing_pages=max_pages_per_provider)

            # Separate provider notices from actual funding opportunities.
            if provider_id == "IN-OD-STARTUP-ODISHA":
                try:
                    from services.startup_odisha_notices import (
                        discover_notices, persist_notices,
                    )
                    found_notices = discover_notices(scraper, provider)
                    provider_notices.extend(found_notices)

                    if not preview and found_notices:
                        with closing(connect(db_path)) as notice_con:
                            persist_notices(notice_con, found_notices)

                    logging.info(
                        "Startup Odisha provider notices discovered: %s",
                        len(found_notices),
                    )
                except Exception as notice_exc:
                    logging.warning(
                        "Startup Odisha notice-feed discovery failed: %s",
                        notice_exc,
                    )
                    failures.append({
                        "stage": "notice_feed",
                        "provider_id": provider_id,
                        "error": f"{type(notice_exc).__name__}: {notice_exc}"[:500],
                    })
            # Only treat an unknown robots policy on the provider's own
            # registered host as a provider-level outage. Explicit robots
            # denials and failures on unrelated child hosts do not trigger it.
            provider_diagnostics = [
                *preflight_diagnostics[preflight_start:],
                *list(getattr(session, "policy_diagnostics", []))[policy_start:],
            ]
            provider_host = urlsplit(str(provider.get("url") or "")).netloc.casefold()
            unknown_policy = next(
                (
                    item for item in provider_diagnostics
                    if item.get("provider_id") == provider_id
                    and item.get("decision") == "unknown"
                    and provider_host
                    and urlsplit(str(item.get("requested_url") or "")).netloc.casefold()
                    == provider_host
                ),
                None,
            )

            discovered_count = (
                len(rows) if provider_id == "US-NIH"
                else scraper.discovered_count
            )
            provider_stats[provider_id] = {
                "discovered": discovered_count,
                "relevant": len(rows),
                "failed": 0,
                "status": "checked",
            }

            if unknown_policy:
                reason = str(unknown_policy.get("reason") or "robots_policy_unknown")
                parts = urlsplit(str(provider.get("url") or ""))
                origin = (
                    f"{parts.scheme.lower()}://{parts.netloc.lower()}"
                    if parts.scheme and parts.netloc else None
                )
                cooled = False
                if not preview:
                    cooled = record_provider_failure(
                        db_path, provider_id, origin, reason
                    )
                provider_stats[provider_id]["status"] = (
                    "temporarily_unavailable" if cooled else "policy_unknown"
                )
                if cooled:
                    provider_stats[provider_id]["failure_class"] = (
                        "robots_server_error"
                        if "robots_unexpected_http_status:5" in reason.casefold()
                        else "robots_policy_unknown"
                    )
                failures.append({
                    "stage": "provider_policy",
                    "provider_id": provider_id,
                    "error": reason[:500],
                })
                logging.warning(
                    "Provider %s robots policy is unknown: %s",
                    provider_id, reason,
                )
            elif not preview:
                record_provider_success(db_path, provider_id)

            candidates.extend(rows)
        except Exception as exc:
            error_text = f"{type(exc).__name__}: {exc}"
            parts = urlsplit(str(provider.get("url") or ""))
            origin = (
                f"{parts.scheme.lower()}://{parts.netloc.lower()}"
                if parts.scheme and parts.netloc else None
            )
            diagnostic_reason = next(
                (
                    item.get("reason")
                    for item in reversed(preflight_diagnostics)
                    if item.get("provider_id") == provider_id
                    and item.get("reason")
                ),
                None,
            )
            if diagnostic_reason:
                error_text = f"{error_text} | {diagnostic_reason}"

            cooled = False
            if not preview:
                cooled = record_provider_failure(
                    db_path, provider_id, origin, error_text
                )
            provider_stats[provider_id] = {
                "discovered": 0, "relevant": 0, "failed": 1,
                "status": "temporarily_unavailable" if cooled else "failed",
            }
            failures.append({"stage": "discovery", "provider_id": provider_id,
                             "error": error_text})
    candidates = deduplicate(candidates, scraper)

    # Attribute scrape failures to their provider in both preview and
    # production runs. The global failure list is still assembled below.
    for scrape_failure in scraper.failures:
        failed_provider = scrape_failure.get("provider_id")
        if failed_provider in provider_stats:
            provider_stats[failed_provider]["failed"] += 1

    if preview:
        preview_candidates = [{
            "provider_id": row.get("source_provider_id"),
            "title": row.get("title"),
            "official_source_url": row.get("official_source_url"),
            "classification": row.get("record_classification"),
            "deadline": row.get("deadline"),
        } for row in candidates]
        preview_skipped = list(scraper.skipped)
        preview_failures = [*failures,
                            *({"stage": "scrape", **row} for row in scraper.failures)]
        error_file = diagnostics_path or (ROOT / "data" / "pipeline_runs" / f"{run_id}-diagnostics.json")
        error_file.parent.mkdir(parents=True, exist_ok=True)
        diagnostic_failure = write_diagnostics(error_file, preview_skipped, preview_failures,
                                                list(getattr(scraper, "rejected", [])),
                                                list(getattr(scraper, "child_discoveries", [])),
                                                [*preflight_diagnostics,
                                                 *getattr(session, "policy_diagnostics", [])])
        if diagnostic_failure:
            preview_failures.append(diagnostic_failure)
        return {"preview": True, "discovered": sum(p["discovered"] for p in provider_stats.values()),
                "relevant": len(preview_candidates), "skipped": len(preview_skipped),
                "failed": len(preview_failures),
                "providers": provider_stats, "candidates": preview_candidates,
                "provider_notices": provider_notices,
                "groq_requests": 0, "notified": 0}

    # A database match is a reason to compare this observation, not to discard it.
    # ChangeTracker.apply() owns canonical reuse/deduplication.
    candidates = _retain_candidates_for_comparison(candidates, db_path, failures)
    # Run-level ML classification is advisory only. It cannot change
    # extraction, deterministic verification, persistence, or notifications.
    ml_prediction_count = 0
    ml_status = "disabled"
    if os.getenv("FUNDING_RADAR_ML_SHADOW", "").strip().casefold() in {"1", "true", "yes", "on"}:
        try:
            from ml.src.runtime import load_runtime, record_predictions

            ml_runtime = load_runtime()
            ml_status = ml_runtime.get("status", "unavailable") if ml_runtime else "disabled"

            if ml_runtime and ml_runtime.get("model") is not None:
                try:
                    ml_prediction_count = record_predictions(
                        db_path, candidates, run_id, ml_runtime
                    )
                    logging.info(
                        "ML shadow predictions saved: %s",
                        ml_prediction_count,
                    )
                except Exception:
                    ml_status = "prediction_failed"
                    logging.exception(
                        "ML prediction failed; candidates continue unchanged"
                    )
        except Exception:
            ml_status = "unavailable"
            logging.exception(
                "ML runtime failed; candidates continue unchanged"
            )
    extractor = GroqExtractor(timeout=90, max_retries=retry_count)
    budgeted_llm = BudgetedLLM(extractor.complete_adapter_json, max_calls=max_groq_calls)
    extracted = persisted = updated = notified = 0
    skipped = list(scraper.skipped)
    for candidate in candidates:
        try:
            provider = next(p for p in providers if p["provider_id"] == candidate["source_provider_id"])
            with closing(connect(db_path)) as con:
                result = process_candidate(con, tracker, provider, candidate, budgeted_llm,
                                           run_id=run_id, model=extractor.model)
            if result.get("skipped"):
                skipped.append({"official_source_url": candidate["official_source_url"],
                                "reason": result.get("reason")})
                continue
            extracted += 1
            outcome = result.get("tracker_outcome") or {}
            persisted += 1
            updated += int(bool(outcome.get("updated")))
        except BudgetExceeded as exc:
            failures.append({"stage": "extraction_budget", "error": str(exc)})
            break
        except Exception as exc:
            failures.append({"stage": "extract_or_persist",
                             "official_source_url": candidate.get("official_source_url"),
                             "error": f"{type(exc).__name__}: {exc}"})
    failures.extend({"stage": "scrape", **row} for row in scraper.failures)

    notified = 0
    telegram_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    telegram_chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not send_notifications:
        logging.info("Telegram delivery explicitly disabled for this run")
    elif telegram_token and telegram_chat:
        notifier = TelegramNotifier(db_path=db_path)
        notified, notification_failures = deliver_daily_digest(tracker, notifier)
        failures.extend(notification_failures)
    elif telegram_token or telegram_chat:
        missing = "TELEGRAM_CHAT_ID" if telegram_token else "TELEGRAM_BOT_TOKEN"
        failures.append({"stage": "notification_config",
                         "error": f"Both Telegram settings are required; {missing} is missing."})
    else:
        logging.warning("Telegram credentials absent; notification delivery skipped")

    counts = {"discovered": sum(p["discovered"] for p in provider_stats.values()),
              "relevant": sum(p["relevant"] for p in provider_stats.values()),
              "skipped": len(skipped), "extracted": extracted, "persisted": persisted,
              "updated": updated, "failed": len(failures), "notified": notified,
              "ml_predictions": ml_prediction_count, "ml_status": ml_status,
              "groq_requests": extractor.request_count, "groq_budget_calls": budgeted_llm.calls,
              "groq_usage": extractor.usage,
              "groq_usage_metadata_status": "available" if extractor.usage_metadata_available else "unavailable",
              "providers": provider_stats}
    logging.info("Phase 2â€“7 counts: %s", counts)
    error_file = diagnostics_path or (ROOT / "data" / "pipeline_runs" / f"{run_id}-diagnostics.json")
    diagnostic_failure = write_diagnostics(error_file, skipped, failures,
                                            list(getattr(scraper, "rejected", [])),
                                            list(getattr(scraper, "child_discoveries", [])),
                                            [*preflight_diagnostics,
                                             *getattr(session, "policy_diagnostics", [])])
    if diagnostic_failure:
        logging.error("Could not save pipeline diagnostics to %s: %s",
                      error_file, diagnostic_failure["error"])
        counts["failed"] += 1
        failures.append(diagnostic_failure)
    return counts


def run_pipeline(db_path=DEFAULT_DB_PATH, max_pages_per_provider: int = 3,
                 max_groq_calls: int = 5, state_dir: Path | None = None,
                 provider_ids: set[str] | list[str] | None = None,
                 preview: bool = False, send_notifications: bool = True):
    """Run once under a process lock and preserve an atomic per-run status record."""
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid.uuid4().hex[:8]
    directory = Path(state_dir) if state_dir is not None else ROOT / "data" / "pipeline_runs"
    database_key = hashlib.sha256(str(Path(db_path).resolve()).casefold().encode("utf-8")).hexdigest()[:24]
    lock_path = Path(db_path).resolve().parent / ".funding_radar_locks" / f"database-{database_key}.lock"
    state_path = directory / f"{run_id}.json"
    diagnostics_path = directory / f"{run_id}-diagnostics.json"
    started = datetime.now(timezone.utc).isoformat()
    start_clock = time.monotonic()
    with WindowsRunLock(lock_path):
        # A process crash releases the OS lock; reconcile leftover run markers
        # without replaying work whose external side effects are uncertain.
        for stale_path in directory.glob("*.json"):
            if stale_path.name.endswith("-diagnostics.json") or stale_path == state_path:
                continue
            try:
                previous = json.loads(stale_path.read_text(encoding="utf-8"))
                if previous.get("outcome") == "running":
                    previous.update({"outcome": "interrupted", "completed_at": datetime.now(timezone.utc).isoformat(),
                                     "failure_reason": "Process ended before the run could record completion; unfinished work was not replayed."})
                    _write_run_state(stale_path, previous)
            except (OSError, ValueError, TypeError):
                logging.warning("Could not reconcile prior run record %s", stale_path)
        state = {"run_id": run_id, "started_at": started, "completed_at": None,
                 "duration_seconds": None, "outcome": "running", "counts": None,
                 "skipped": [], "failed": []}
        _write_run_state(state_path, state)
        try:
            counts = _run_pipeline(db_path, max_pages_per_provider, max_groq_calls,
                                  run_id=run_id, diagnostics_path=diagnostics_path,
                                  provider_ids=set(provider_ids) if provider_ids else None,
                                  preview=preview, send_notifications=send_notifications)
            state.update({"counts": counts, "skipped": counts.get("skipped", []),
                          "failed": counts.get("failed", 0),
                          "outcome": "completed_with_errors" if counts.get("failed") else "completed"})
            return {**counts, "run_id": run_id, "outcome": state["outcome"]}
        except BaseException as exc:
            state.update({"outcome": "failed", "failed": [{"stage": "run",
                          "error": f"{type(exc).__name__}: pipeline execution failed"}]})
            raise
        finally:
            state["completed_at"] = datetime.now(timezone.utc).isoformat()
            state["duration_seconds"] = round(time.monotonic() - start_clock, 3)
            _write_run_state(state_path, state)


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Run Funding Radar AI collection once")
    parser.add_argument("--provider", action="append", dest="providers",
                        help="Provider ID to include; repeat to select several")
    parser.add_argument("--max-pages-per-provider", type=int, default=3)
    parser.add_argument("--max-groq-calls", type=int, default=5)
    parser.add_argument("--preview", action="store_true",
                        help="Discover and classify only; no SQLite, Groq, or Telegram actions")
    parser.add_argument("--no-notifications", action="store_true",
                        help="Persist and extract normally but skip Telegram delivery")
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = _parse_args()
    print(json.dumps(run_pipeline(max_pages_per_provider=args.max_pages_per_provider,
                                 max_groq_calls=args.max_groq_calls,
                                 provider_ids=args.providers, preview=args.preview,
                                 send_notifications=not args.no_notifications), indent=2))




