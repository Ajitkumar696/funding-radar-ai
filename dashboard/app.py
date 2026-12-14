"""Read-only dashboard/API for existing Funding Radar and V2.2 data."""
from __future__ import annotations

import os
import json
import re
import secrets
import logging
import traceback
import threading
from datetime import date, datetime, timezone
from contextlib import closing
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Response, BackgroundTasks, Header
from fastapi.responses import HTMLResponse
from dotenv import load_dotenv

from services import tls as _tls

from radar_patch import pipeline as v22_pipeline
from services.change_tracker import ChangeTracker
from services.registry_discovery import registered_providers
from storage.database import DEFAULT_DB_PATH, connect, table_exists

load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=True)

app = FastAPI(title="Funding Radar AI", version="0.2.2")
DB_PATH = os.getenv("FUNDING_RADAR_DB") or str(DEFAULT_DB_PATH)
RUNS_DIR = Path(__file__).resolve().parents[1] / "data" / "pipeline_runs"
_trigger_guard = threading.Lock()
_trigger_status = {"state": "idle", "error": None}


def _has_table(con, table: str) -> bool:
    return table_exists(con, table)


def _sanitize_monitoring_value(value, key=""):
    """Preserve monitoring structure while withholding credentials and local paths."""
    if isinstance(value, dict):
        safe = {}
        for name, item in value.items():
            if re.search(r"api[_-]?key|bot[_-]?token|secret|password|credential|authorization", str(name), re.I):
                safe[name] = "[redacted]"
            else:
                safe[name] = _sanitize_monitoring_value(item, str(name))
        return safe
    if isinstance(value, list):
        return [_sanitize_monitoring_value(item, key) for item in value]
    if isinstance(value, str):
        value = re.sub(r"(?i)\b[A-Z]:\\[^\s\"'<>]+", "[local path redacted]", value)
        value = re.sub(r"\\\\[^\\\s]+\\[^\s\"'<>]+", "[local path redacted]", value)
        return value
    return value


@app.on_event("startup")
def startup():
    ChangeTracker(DB_PATH)


def _run_scheduled_pipeline():
    """Run collection; n8n requests digest delivery after its success alert."""
    from main import run_pipeline
    return run_pipeline(
        max_pages_per_provider=3,
        max_groq_calls=5,
        send_notifications=False,
    )


def _run_triggered_pipeline():
    """Run the queued job once and retain status without leaking exception details."""
    _trigger_status.update(state="running", error=None)
    try:
        _run_scheduled_pipeline()
    except Exception:
        logging.error(
            "Queued Funding Radar pipeline execution failed:\n%s",
            traceback.format_exc(),
        )
        _trigger_status.update(state="failed", error="Pipeline execution failed; inspect server logs.")
    else:
        _trigger_status.update(state="idle", error=None)
    finally:
        _trigger_guard.release()


@app.post("/internal/run-daily", status_code=202)
def trigger_daily_run(
    background_tasks: BackgroundTasks,
    x_radar_token: str = Header(default="", alias="X-Radar-Token"),
):
    """Authenticated n8n trigger; collection runs in the background."""
    expected_token = os.getenv("RADAR_TOKEN", "").strip()

    if not expected_token:
        raise HTTPException(
            status_code=503,
            detail="Scheduled trigger is not configured",
        )

    if not secrets.compare_digest(x_radar_token, expected_token):
        raise HTTPException(status_code=401, detail="Invalid trigger token")

    if not _trigger_guard.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="A Funding Radar run is already queued or running")

    _trigger_status.update(state="queued", error=None)
    try:
        background_tasks.add_task(_run_triggered_pipeline)
    except Exception:
        _trigger_guard.release()
        _trigger_status.update(state="idle", error=None)
        logging.error("Could not queue Funding Radar pipeline execution")
        raise HTTPException(status_code=500, detail="Could not queue pipeline execution")
    return {
        "accepted": True,
        "message": "Funding Radar daily collection queued",
    }


@app.get("/health")
def health():
    monitoring = pipeline_monitoring()
    return {"status": "ok", "service": "funding-radar-ai",
            "pipeline_status": (_trigger_status["state"] if _trigger_status["state"] != "idle"
                                else monitoring["pipeline_status"]),
            "notification_status": monitoring["notification_status"]}


def pipeline_monitoring():
    """Read run artifacts and delivery queue without initializing or changing SQLite."""
    run_dir = RUNS_DIR
    runs = []
    if run_dir.exists():
        for path in run_dir.glob("*.json"):
            if path.name.endswith("-diagnostics.json"):
                continue
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(row, dict) and row.get("run_id"):
                    runs.append(row)
            except (OSError, ValueError):
                continue
    runs.sort(key=lambda item: item.get("started_at") or "", reverse=True)
    latest_success = next((run for run in runs if run.get("outcome") == "completed"), None)
    latest_failure = next((run for run in runs if run.get("outcome") in {"failed", "interrupted", "completed_with_errors"}), None)
    delivery_counts = None
    try:
        # DB_PATH may be a local SQLite path OR a PostgreSQL connection URL.
        with closing(connect(DB_PATH)) as con:
            if _has_table(con, "notification_deliveries"):
                row = con.execute("""SELECT
                    SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) pending,
                    SUM(CASE WHEN status='failed' AND error_message NOT LIKE 'UNCERTAIN_DELIVERY:%' THEN 1 ELSE 0 END) failed,
                    SUM(CASE WHEN status='failed' AND error_message LIKE 'UNCERTAIN_DELIVERY:%' THEN 1 ELSE 0 END) uncertain
                    FROM notification_deliveries WHERE channel='telegram'""").fetchone()
                delivery_counts = {
                    key: int(row[key] or 0)
                    for key in ("pending", "failed", "uncertain")
                }
    except Exception:
        delivery_counts = None
    latest = runs[0] if runs else None
    diagnostics = None
    if latest:
        diag_path = run_dir / f"{latest['run_id']}-diagnostics.json"
        try: diagnostics = json.loads(diag_path.read_text(encoding="utf-8"))
        except (OSError, ValueError): pass
    trigger_state = _trigger_status.get("state", "idle")
    effective_status = (
        trigger_state
        if trigger_state in {"queued", "running", "failed"}
        else ("unknown" if latest is None else latest.get("outcome", "unknown"))
    )
    return {"pipeline_status": effective_status,
            "trigger_state": trigger_state,
            "last_run": _sanitize_monitoring_value(latest),
            "last_successful_run": _sanitize_monitoring_value(latest_success),
            "last_failed_run": _sanitize_monitoring_value(latest_failure),
            "run_count": len(runs),
            "completed_run_count": sum(run.get("outcome") == "completed" for run in runs),
            "failed_run_count": sum(run.get("outcome") in {"failed", "interrupted", "completed_with_errors"}
                                     for run in runs),
            "provider_failures": _sanitize_monitoring_value(((latest or {}).get("counts") or {}).get("providers", {})),
            "run_diagnostics": _sanitize_monitoring_value(diagnostics),
            "notification_status": "unknown" if delivery_counts is None else ("pending" if any(delivery_counts.values()) else "clear"),
            "notification_deliveries": delivery_counts}


def _provider_health_status(health, now=None):
    """Classify a persisted provider failure using its UTC retry time."""
    if not health:
        return "no recorded failure"

    retry_after = health.get("retry_after")
    if not retry_after:
        return "retry time unavailable"

    try:
        retry_time = datetime.fromisoformat(
            str(retry_after).replace("Z", "+00:00")
        )
        if retry_time.tzinfo is None:
            retry_time = retry_time.replace(tzinfo=timezone.utc)

        current_time = now or datetime.now(timezone.utc)
        if current_time.tzinfo is None:
            current_time = current_time.replace(tzinfo=timezone.utc)

        return "cooldown" if retry_time > current_time else "retry due"
    except (TypeError, ValueError, OverflowError):
        return "retry time unavailable"


@app.get("/api/provider-status")
def provider_status():
    """Combine the configured provider directory with persisted Neon status."""
    providers = registered_providers()

    with closing(connect(DB_PATH)) as con:
        health_by_id = {}
        if _has_table(con, "provider_health"):
            rows = con.execute("""
                SELECT provider_id, origin, failure_class, last_error,
                       failed_at, retry_after, consecutive_failures
                FROM provider_health
            """).fetchall()
            health_by_id = {
                str(row["provider_id"]): dict(row)
                for row in rows
            }

        reviews_by_provider = {}
        if _has_table(con, "fr_review_queue"):
            rows = con.execute("""
                SELECT provider, COUNT(*) AS review_count
                FROM fr_review_queue
                GROUP BY provider
            """).fetchall()
            reviews_by_provider = {
                str(row["provider"]): int(row["review_count"] or 0)
                for row in rows if row["provider"] is not None
            }

        notices_by_provider = {}
        if _has_table(con, "fr_provider_notice"):
            rows = con.execute("""
                SELECT notice_key, provider_id, title,
                       notice_start_date, notice_end_date,
                       attachment_url, source_page_url, review_status
                FROM fr_provider_notice
                ORDER BY last_seen_at DESC
            """).fetchall()
            for row in rows:
                item = dict(row)
                notices_by_provider.setdefault(
                    str(item["provider_id"]), []
                ).append(item)

    result = []
    for provider in providers:
        provider_id = str(provider.get("provider_id") or "")
        if not provider_id:
            continue

        health = health_by_id.get(provider_id)
        result.append({
            "provider_id": provider_id,
            "name": provider.get("name") or provider.get("provider_name") or provider_id,
            "url": provider.get("url"),
            "batch": provider.get("batch"),
            "scraper_name": provider.get("scraper_name"),
            "health": health,
            "health_status": _provider_health_status(health),
            "review_count": reviews_by_provider.get(provider_id, 0),
            "notices": notices_by_provider.get(provider_id, []),
        })

    return {
        "provider_count": len(result),
        "providers": result,
    }


@app.get("/api/monitoring")
def monitoring():
    return pipeline_monitoring()


@app.post("/internal/send-daily-digest")
def send_daily_digest(
    x_radar_token: str = Header(default="", alias="X-Radar-Token"),
):
    """Send the daily digest after n8n has sent its completion message."""
    expected_token = os.getenv("RADAR_TOKEN", "").strip()

    if not expected_token:
        raise HTTPException(status_code=503, detail="Digest trigger is not configured")

    if not secrets.compare_digest(x_radar_token, expected_token):
        raise HTTPException(status_code=401, detail="Invalid trigger token")

    telegram_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    telegram_chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not telegram_token or not telegram_chat:
        raise HTTPException(status_code=503, detail="Telegram configuration is incomplete")

    try:
        from main import deliver_daily_digest
        from notifications.telegram_notifier import TelegramNotifier

        tracker = ChangeTracker(DB_PATH)
        notifier = TelegramNotifier(db_path=DB_PATH)
        delivered, failures = deliver_daily_digest(tracker, notifier)

        if failures:
            logging.error("Daily digest delivery reported %s failure(s)", len(failures))
            return {
                "status": "failed",
                "delivered": delivered,
                "failure_count": len(failures),
            }

        return {
            "status": "sent" if delivered else "already_sent_or_no_claim",
            "delivered": delivered,
        }
    except Exception:
        logging.exception("Daily digest endpoint failed")
        raise HTTPException(status_code=500, detail="Daily digest delivery failed")






@app.post("/internal/send-run-report")
def send_run_report(
    x_radar_token: str = Header(default="", alias="X-Radar-Token"),
):
    """Send currently open, verified funding opportunities to Telegram."""
    expected_token = os.getenv("RADAR_TOKEN", "").strip()
    if not expected_token:
        raise HTTPException(status_code=503, detail="Run report trigger is not configured")
    if not secrets.compare_digest(x_radar_token, expected_token):
        raise HTTPException(status_code=401, detail="Invalid trigger token")

    if not os.getenv("TELEGRAM_BOT_TOKEN", "").strip() or not os.getenv("TELEGRAM_CHAT_ID", "").strip():
        raise HTTPException(status_code=503, detail="Telegram configuration is incomplete")

    monitoring = pipeline_monitoring()
    run = monitoring.get("last_run") or {}
    run_id = str(run.get("run_id") or "").strip()

    if not run_id or run.get("outcome") != "completed":
        return {"status": "no_completed_run", "sent": False}

    try:
        records = opportunities(verification="verified", limit=500)

        category_names = {
            "grant": "Grants",
            "grants": "Grants",
            "fellowship": "Fellowships",
            "fellowships": "Fellowships",
            "startup": "Startup Funding",
            "startup funding": "Startup Funding",
            "collaboration": "Research Collaboration",
            "research collaboration": "Research Collaboration",
            "loan": "Loans",
            "loans": "Loans",
            "equity": "Equity Funding",
        }

        grouped = {}
        for row in records:
            status = str(row.get("current_status") or "unknown").lower()
            if status == "unknown":
                status = str(row.get("adapter_status") or "unknown").lower()

            if status not in {"open", "rolling"}:
                continue
            if row.get("record_classification") != "individual_opportunity":
                continue
            if not row.get("notification_eligible"):
                continue
            if not row.get("status_evidence_url"):
                continue
            if row.get("deadline_state") == "expired":
                continue
            if row.get("deduplication_review") or row.get("adapter_needs_review"):
                continue
            if not row.get("is_verified_funding_call"):
                continue

            title = str(row.get("title") or "").strip()
            provider = str(row.get("source_agency") or "").strip() or "Not specified"
            deadline = str(row.get("deadline") or "").strip() or "Not specified"
            funding = str(row.get("funding_amount") or "").strip() or "Not specified"

            source = str(
                row.get("official_detail_url")
                or row.get("official_source_url")
                or ""
            ).strip()

            if not title or not source.lower().startswith(("http://", "https://")):
                continue

            categories = row.get("funding_categories") or []
            category = "Other Funding Opportunities"
            for raw_category in categories:
                normalized = str(raw_category).strip().lower()
                if normalized in category_names:
                    category = category_names[normalized]
                    break
                if "fellowship" in normalized:
                    category = "Fellowships"
                    break
                if "grant" in normalized:
                    category = "Grants"
                    break
                if "startup" in normalized:
                    category = "Startup Funding"
                    break
                if "collaboration" in normalized:
                    category = "Research Collaboration"
                    break

            grouped.setdefault(category, []).append({
                "title": title,
                "provider": provider,
                "deadline": deadline,
                "funding": funding,
                "source": source,
            })

        category_order = [
            "Grants",
            "Fellowships",
            "Startup Funding",
            "Research Collaboration",
            "Loans",
            "Equity Funding",
            "Other Funding Opportunities",
        ]

        header = "FUNDING RADAR - CURRENTLY AVAILABLE OPPORTUNITIES"
        blocks = [header, ""]

        total = sum(len(items) for items in grouped.values())

        if total == 0:
            blocks.append("No currently open verified funding opportunities.")
        else:
            for category in category_order:
                items = grouped.get(category, [])
                if not items:
                    continue

                blocks.extend([category, ""])
                for item in items:
                    blocks.extend([
                        f"- {item['title']}",
                        f"  Provider: {item['provider']}",
                        f"  Deadline: {item['deadline']}",
                        f"  Funding: {item['funding']}",
                        f"  Source: {item['source']}",
                        "",
                    ])

        # Split on complete opportunity blocks to stay within Telegram limits.
        chunks = []
        current = header + "\n\n"

        for category in category_order:
            items = grouped.get(category, [])
            if not items:
                continue

            category_block = category + "\n\n"
            if len(current) + len(category_block) > 3500:
                chunks.append(current.rstrip())
                current = header + "\n\n"
            current += category_block

            for item in items:
                block = (
                    f"- {item['title']}\n"
                    f"  Provider: {item['provider']}\n"
                    f"  Deadline: {item['deadline']}\n"
                    f"  Funding: {item['funding']}\n"
                    f"  Source: {item['source']}\n\n"
                )
                if len(current) + len(block) > 3500:
                    chunks.append(current.rstrip())
                    current = header + "\n\n" + category_block
                current += block

        if total == 0:
            current += "No currently open verified funding opportunities.\n"

        if current.strip():
            chunks.append(current.rstrip())

        total_parts = len(chunks)
        if total_parts > 1:
            chunks = [
                f"{chunk}\n\n(Part {index}/{total_parts})"
                for index, chunk in enumerate(chunks, 1)
            ]

        now = datetime.now(timezone.utc).isoformat()

        with closing(connect(DB_PATH)) as con:
            con.execute("""
                CREATE TABLE IF NOT EXISTS run_report_deliveries (
                    run_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    external_message_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    error_message TEXT
                )
            """)
            cursor = con.execute("""
                INSERT INTO run_report_deliveries
                (run_id, status, created_at, updated_at)
                VALUES (?, 'sending', ?, ?)
                ON CONFLICT(run_id) DO NOTHING
            """, (run_id, now, now))
            con.commit()
            claimed = cursor.rowcount == 1

        if not claimed:
            return {
                "status": "already_attempted",
                "run_id": run_id,
                "sent": False,
            }

        from notifications.telegram_notifier import TelegramNotifier
        notifier = TelegramNotifier(db_path=DB_PATH)

        message_ids = []
        for chunk in chunks:
            result = notifier.send_text(chunk)
            message_ids.append(str(result["message_id"]))

        with closing(connect(DB_PATH)) as con:
            con.execute("""
                UPDATE run_report_deliveries
                SET status='sent', external_message_id=?, updated_at=?
                WHERE run_id=?
            """, (
                ",".join(message_ids),
                datetime.now(timezone.utc).isoformat(),
                run_id,
            ))
            con.commit()

        return {
            "status": "sent",
            "run_id": run_id,
            "opportunities": total,
            "parts": len(chunks),
            "sent": True,
        }

    except Exception:
        logging.exception("Available opportunities Telegram report failed")
        try:
            with closing(connect(DB_PATH)) as con:
                con.execute("""
                    UPDATE run_report_deliveries
                    SET status='failed',
                        error_message='Available opportunities report delivery failed',
                        updated_at=?
                    WHERE run_id=?
                """, (datetime.now(timezone.utc).isoformat(), run_id))
                con.commit()
        except Exception:
            logging.exception("Could not record run report failure")
        raise HTTPException(status_code=500, detail="Available opportunities report failed")


@app.get("/api/opportunity-filters")
def opportunity_filter_options():
    """Return filter values already present in the database; never seed categories."""
    ChangeTracker(DB_PATH)
    with closing(connect(DB_PATH)) as con:
        adapter_present = _has_table(con, "fr_call_state")
        adapter_status = "a.status AS adapter_status" if adapter_present else "NULL AS adapter_status"
        adapter_join = ("LEFT JOIN fr_call_state a ON a.opportunity_key=o.official_source_url"
                        if adapter_present else "")
        rows = con.execute(f"""SELECT o.verification_status,
                    COALESCE(m.funding_types,'[]') AS funding_types,
                    COALESCE(m.record_classification,'individual_opportunity') AS record_classification,
                    COALESCE(s.status,'unknown') AS stored_status,
                    {adapter_status}
             FROM opportunities o
             LEFT JOIN opportunity_registry_metadata m ON m.opportunity_id=o.id
             LEFT JOIN opportunity_state s ON s.opportunity_id=o.id
             {adapter_join}""").fetchall()
    categories, classifications, statuses, verification_values = set(), set(), set(), set()
    for row in rows:
        try:
            values = json.loads(row["funding_types"] or "[]")
        except (ValueError, TypeError):
            values = []
        if isinstance(values, list):
            categories.update(str(value) for value in values if value)
        classifications.add(str(row["record_classification"] or "individual_opportunity"))
        verification_values.add(str(row["verification_status"] or "unverified"))
        stored = str(row["stored_status"] or "unknown")
        adapter = str(row["adapter_status"] or "")
        statuses.add(stored if stored != "unknown" else adapter or "unknown")
    return {"categories": sorted(categories), "statuses": sorted(statuses),
            "classifications": sorted(classifications),
            "verification": sorted(verification_values)}


def _deadline_state(value: str | None, today: date) -> str:
    if value is None or not str(value).strip():
        return "no_deadline"
    try:
        deadline = date.fromisoformat(str(value)[:10])
    except ValueError:
        return "unknown"
    return "expired" if deadline < today else "upcoming"


@app.get("/api/opportunities")
def opportunities(status: Annotated[str | None, Query()] = None,
                  agency: Annotated[str | None, Query(max_length=120)] = None,
                  limit: Annotated[int, Query(ge=1, le=500)] = 100,
                  search: Annotated[str | None, Query(max_length=200)] = None,
                  category: Annotated[str | None, Query(max_length=80)] = None,
                  verification: Annotated[str | None, Query(max_length=20)] = None,
                  classification: Annotated[str | None, Query(max_length=60)] = None,
                  deadline: Annotated[str | None, Query(max_length=20)] = None,
                  available_only: bool = False,
                  response: Response = None):
    ChangeTracker(DB_PATH)
    sql = """SELECT o.*,COALESCE(m.funding_types,'[]') AS funding_types,
                    m.funding_amount,
                    COALESCE(s.status,'unknown') AS current_status,
                    p.title_evidence,p.summary_evidence,p.evidence_url,
                    COALESCE(m.record_classification,'individual_opportunity') AS record_classification,
                    COALESCE(m.notification_eligible,0) AS notification_eligible,
                    COALESCE(m.deduplication_review,0) AS deduplication_review,
                    m.status_evidence_url,
                    COALESCE(m.official_detail_url,o.official_source_url) AS official_detail_url,
                    COALESCE(a.needs_review,0) AS adapter_needs_review,
                    a.programme_id AS adapter_programme_id,a.status AS adapter_status
             FROM opportunities o LEFT JOIN opportunity_state s ON s.opportunity_id=o.id
             LEFT JOIN opportunity_source_evidence p ON p.opportunity_id=o.id
             LEFT JOIN opportunity_registry_metadata m ON m.opportunity_id=o.id
             LEFT JOIN fr_call_state a ON a.opportunity_key=o.official_source_url WHERE 1=1"""
    params = []
    with closing(connect(DB_PATH)) as con:
        adapter_present = _has_table(con, "fr_call_state") and _has_table(con, "fr_evidence")
    if status:
        if status not in {"open", "closed", "upcoming", "unknown", "withdrawn", "rolling", "expired"}:
            raise HTTPException(400, "Invalid status")
        if adapter_present:
            sql += " AND (CASE WHEN COALESCE(s.status,'unknown')<>'unknown' THEN s.status " \
                   "WHEN COALESCE(a.status,'')<>'' THEN a.status ELSE 'unknown' END)=?"
        else:
            sql += " AND COALESCE(s.status,'unknown')=?"
        params.append(status)
    if agency:
        sql += " AND lower(COALESCE(o.source_agency,''))=lower(?)"
        params.append(agency)
    if search and search.strip():
        escaped = search.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        sql += " AND (lower(COALESCE(o.title,'')) LIKE ? ESCAPE '\\' " \
               "OR lower(COALESCE(o.source_agency,'')) LIKE ? ESCAPE '\\' " \
               "OR lower(COALESCE(o.summary,'')) LIKE ? ESCAPE '\\')"
        pattern = f"%{escaped}%"
        params.extend((pattern, pattern, pattern))
    if not adapter_present:
        sql = sql.replace("COALESCE(a.needs_review,0) AS adapter_needs_review,\n                    a.programme_id AS adapter_programme_id,a.status AS adapter_status",
                          "0 AS adapter_needs_review,NULL AS adapter_programme_id,NULL AS adapter_status")
        sql = sql.replace("LEFT JOIN fr_call_state a ON a.opportunity_key=o.official_source_url", "")
    sql += " ORDER BY CASE WHEN o.deadline IS NULL THEN 1 ELSE 0 END,o.deadline,o.id"
    with closing(connect(DB_PATH)) as con:
        adapter_present = _has_table(con, "fr_evidence") and _has_table(con, "fr_call_state")
        rows = [dict(row) for row in con.execute(sql, params).fetchall()]
        evidence_by_key: dict[str, list[dict]] = {}
        row_keys = [row["official_source_url"] for row in rows if row.get("official_source_url")]
        if adapter_present and row_keys:
            placeholders = ",".join("?" for _ in row_keys)
            for item in con.execute(
                f"SELECT opportunity_key,field,value,quote FROM fr_evidence "
                f"WHERE opportunity_key IN ({placeholders}) ORDER BY opportunity_key,field", row_keys
            ).fetchall():
                evidence_by_key.setdefault(item["opportunity_key"], []).append(dict(item))
        for row in rows:
            key = row["official_source_url"]
            evidence = []
            if row.get("title_evidence"):
                evidence.append({"field": "title", "quote": row["title_evidence"],
                                 "source_url": row.get("evidence_url") or key})
            if row.get("summary_evidence"):
                evidence.append({"field": "summary", "quote": row["summary_evidence"],
                                 "source_url": row.get("evidence_url") or key})
            if adapter_present:
                adapter_evidence = evidence_by_key.get(key, [])
                for item in adapter_evidence:
                    item["source_url"] = key
                evidence.extend(adapter_evidence)
            application_evidence = next((item for item in evidence
                                         if item.get("field") == "application_url" and item.get("value")), None)
            row["application_url"] = application_evidence.get("value") if application_evidence else None
            row["application_url_evidence"] = application_evidence.get("quote") if application_evidence else None
            row["evidence"] = evidence
            programme_id = row["adapter_programme_id"]
            programme_verified = bool(
                not programme_id or (
                    adapter_present and con.execute(
                        "SELECT 1 FROM fr_programme WHERE id=? AND verification_status='verified'",
                        (programme_id,)).fetchone()
                )
            )
            row["is_verified_funding_call"] = bool(
                row["verification_status"] == "verified"
                and row["record_classification"] == "individual_opportunity"
                and row["notification_eligible"]
                and not row["adapter_needs_review"]
                and programme_verified
            )
            try:
                categories = json.loads(row.get("funding_types") or "[]")
            except (ValueError, TypeError):
                categories = []
            row["funding_categories"] = categories if isinstance(categories, list) else []
            row["deadline_state"] = _deadline_state(row.get("deadline"), date.today())

        if available_only:
            rows = [
                row for row in rows
                if row["record_classification"] == "individual_opportunity"
                and row["notification_eligible"]
                and row["current_status"] in {"open", "upcoming", "rolling"}
                and row["deadline_state"] != "expired"
                and bool(row.get("status_evidence_url"))
                and not row["deduplication_review"]
                and not row["adapter_needs_review"]
            ]
        if category:
            rows = [row for row in rows if category in row["funding_categories"]]
        if classification:
            rows = [row for row in rows if row["record_classification"] == classification]
        if verification:
            if verification not in {"verified", "unverified"}:
                raise HTTPException(400, "Invalid verification filter")
            rows = [row for row in rows
                    if row["is_verified_funding_call"] == (verification == "verified")]
        if deadline:
            if deadline not in {"upcoming", "expired", "no_deadline"}:
                raise HTTPException(400, "Invalid deadline filter")
            rows = [row for row in rows if row["deadline_state"] == deadline]
        total = len(rows)
        if response is not None:
            response.headers["X-Total-Count"] = str(total)
        return rows[:limit]


@app.get("/api/analytics")
def analytics():
    """Aggregate current SQLite records without inventing missing values."""
    ChangeTracker(DB_PATH)
    with closing(connect(DB_PATH)) as con:
        adapter_present = _has_table(con, "fr_call_state")
        programme_present = _has_table(con, "fr_programme")
        adapter_join = ("LEFT JOIN fr_call_state a ON a.opportunity_key=o.official_source_url"
                        if adapter_present else "")
        programme_join = ("LEFT JOIN fr_programme p ON p.id=a.programme_id"
                          if adapter_present and programme_present else "")
        adapter_review = "COALESCE(a.needs_review,0)" if adapter_present else "0"
        adapter_status = "COALESCE(a.status,'')" if adapter_present else "''"
        programme_status = "p.verification_status" if adapter_present and programme_present else "NULL"
        records = [dict(row) for row in con.execute(f"""
            SELECT o.official_source_url,o.verification_status,o.deadline,o.source_agency,
                   COALESCE(m.source_provider_id,o.source_agency,'Unknown provider') AS provider,
                   COALESCE(m.funding_types,'[]') AS funding_types,
                   COALESCE(m.record_classification,'individual_opportunity') AS record_classification,
                   COALESCE(m.notification_eligible,0) AS notification_eligible,
                   COALESCE(s.status,'unknown') AS stored_status,
                   {adapter_status} AS adapter_status,
                   {adapter_review} AS adapter_needs_review,
                   {programme_status} AS programme_verification,
                   COALESCE(m.deduplication_review,0) AS deduplication_review
              FROM opportunities o
              LEFT JOIN opportunity_registry_metadata m ON m.opportunity_id=o.id
              LEFT JOIN opportunity_state s ON s.opportunity_id=o.id
              {adapter_join} {programme_join}
        """).fetchall()]
        review_urls = set()
        if _has_table(con, "fr_review_queue"):
            review_urls.update(row[0] for row in con.execute("SELECT url FROM fr_review_queue"))

    categories: dict[str, int] = {}
    providers: dict[str, int] = {
        str(item["provider_id"]): 0
        for item in registered_providers()
        if item.get("provider_id")
    }
    verification: dict[str, int] = {}
    deadlines = {key: 0 for key in ("upcoming", "expired", "no_deadline", "unknown")}
    statuses: dict[str, int] = {}
    verified_calls = 0
    open_count = 0
    for row in records:
        provider = str(row.get("provider") or "Unknown provider")
        providers[provider] = providers.get(provider, 0) + 1
        verified_value = str(row.get("verification_status") or "unverified")
        verification[verified_value] = verification.get(verified_value, 0) + 1
        try:
            row_categories = json.loads(row.get("funding_types") or "[]")
        except (ValueError, TypeError):
            row_categories = []
        if isinstance(row_categories, list):
            for category_value in set(str(value) for value in row_categories if value):
                categories[category_value] = categories.get(category_value, 0) + 1
        deadline_state = _deadline_state(row.get("deadline"), date.today())
        deadlines[deadline_state] = deadlines.get(deadline_state, 0) + 1
        current_status = row.get("stored_status") or "unknown"
        if current_status == "unknown" and row.get("adapter_status"):
            current_status = row["adapter_status"]
        statuses[current_status] = statuses.get(current_status, 0) + 1
        open_count += current_status in {"open", "upcoming", "rolling"}
        programme_verified = row.get("programme_verification") == "verified"
        is_verified_call = bool(
            verified_value == "verified"
            and row.get("record_classification") == "individual_opportunity"
            and row.get("notification_eligible")
            and not row.get("adapter_needs_review")
            and programme_verified
        )
        verified_calls += is_verified_call
        if row.get("deduplication_review") or row.get("adapter_needs_review"):
            review_urls.add(row["official_source_url"])

    return {
        "total_opportunities": len(records), "verified_calls": int(verified_calls),
        "open_opportunities": int(open_count), "review_items": len(review_urls),
        "categories": dict(sorted(categories.items())), "providers": dict(sorted(providers.items())),
        "verification": dict(sorted(verification.items())),
        "deadlines": deadlines, "statuses": dict(sorted(statuses.items())),
    }


@app.get("/api/review-queue")
def review_queue(limit: int = Query(100, ge=1, le=500)):
    """Return one review item per URL while preserving every review reason."""
    ChangeTracker(DB_PATH)

    with closing(connect(DB_PATH)) as con:
        if not _has_table(con, "fr_review_queue"):
            return []

        rows = con.execute("""
            SELECT q.url, q.reason, q.provider, q.created_at,
                   o.id AS opportunity_id, o.title, o.official_source_url
            FROM fr_review_queue q
            LEFT JOIN opportunities o
              ON o.official_source_url = q.url
              OR EXISTS (
                  SELECT 1
                  FROM opportunity_registry_metadata m
                  WHERE m.opportunity_id = o.id
                    AND m.official_detail_url = q.url
              )
            ORDER BY q.created_at DESC, q.url
        """).fetchall()

        grouped = {}

        def merge_item(item):
            url = item.get("url") or item.get("official_source_url")
            if not url:
                return

            group = grouped.setdefault(url, {
                "url": url,
                "reason": "",
                "reasons": [],
                "provider": "",
                "providers": [],
                "created_at": None,
                "opportunity_id": None,
                "title": None,
                "official_source_url": None,
                "needs_review": True,
            })

            reason = item.get("reason")
            if reason and reason not in group["reasons"]:
                group["reasons"].append(reason)

            provider = item.get("provider")
            if provider and provider not in group["providers"]:
                group["providers"].append(provider)

            created_at = item.get("created_at")
            if created_at and (
                not group["created_at"]
                or str(created_at) > str(group["created_at"])
            ):
                group["created_at"] = created_at

            for field in ("opportunity_id", "title", "official_source_url"):
                if not group[field] and item.get(field) is not None:
                    group[field] = item[field]

        for row in rows:
            merge_item(dict(row))

        if _has_table(con, "fr_call_state"):
            supplemental = con.execute("""
                SELECT o.id AS opportunity_id, o.title,
                       o.official_source_url,
                       COALESCE(m.source_provider_id, a.provider) AS provider,
                       COALESCE(
                           m.deduplication_review_reason,
                           'adapter_needs_review'
                       ) AS reason,
                       a.needs_review
                FROM opportunities o
                JOIN opportunity_registry_metadata m
                  ON m.opportunity_id = o.id
                LEFT JOIN fr_call_state a
                  ON a.opportunity_key = o.official_source_url
                WHERE COALESCE(a.needs_review, 0) = 1
                   OR COALESCE(m.deduplication_review, 0) = 1
                ORDER BY o.id DESC
                LIMIT ?
            """, (limit,)).fetchall()

            for row in supplemental:
                item = dict(row)
                item["url"] = item.get("official_source_url")
                item["created_at"] = None
                merge_item(item)

    results = list(grouped.values())

    for item in results:
        item["reason"] = (
            item["reasons"][0] if item["reasons"] else ""
        )
        item["combined_reason"] = "; ".join(item["reasons"])
        item["provider"] = ", ".join(item["providers"])

    results.sort(
        key=lambda item: str(item.get("created_at") or ""),
        reverse=True,
    )
    return results[:limit]

@app.get("/api/estimated-windows")
def estimated_windows():
    with closing(connect(DB_PATH)) as con:
        if not _has_table(con, "fr_programme") or not _has_table(con, "fr_call_state"):
            return []
        return v22_pipeline.expected_windows(con)


@app.get("/api/events")
def events(limit: int = Query(100, ge=1, le=500)):
    ChangeTracker(DB_PATH)
    with closing(connect(DB_PATH)) as con:
        return [dict(r) for r in con.execute(
            "SELECT * FROM opportunity_events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]


@app.get("/", response_class=HTMLResponse)
def dashboard():
    template_path = Path(__file__).with_name("dashboard.html")
    try:
        content = template_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise HTTPException(500, "Dashboard interface is unavailable") from exc
    return content


