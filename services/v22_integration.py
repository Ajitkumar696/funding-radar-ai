"""Bridge the hardened V2.2 adapter into Funding Radar's existing SQLite flow."""
from __future__ import annotations

import re
from contextlib import closing
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from radar_patch import migrate, pipeline
from radar_patch import classify as page_classifier
from radar_patch.provider_meta import META, provider_matches
from services.change_tracker import ChangeTracker
from storage.database import connect, table_exists


def initialize_adapter(con) -> None:
    """Apply idempotent adapter-only migrations and seed verified mappings."""
    migrate.apply(con)
    from radar_patch.programmes_seed import seed
    seed(con)


def preflight(con, gate, provider: str, listing_url: str, url: str) -> bool:
    return pipeline.preflight(con, gate, provider, listing_url, url)


def _status_evidence(result: dict[str, Any], text: str) -> str | None:
    status = result.get("status")
    if result.get("effective_deadline_quote"):
        return result["effective_deadline_quote"]
    if status in {"open", "upcoming"} and result.get("deadline_quote"):
        return result["deadline_quote"]
    patterns = {
        "withdrawn": r"[^.\n]{0,90}(?:withdrawn|cancelled|canceled)[^.\n]{0,90}",
        "closed": r"[^.\n]{0,90}(?:applications? (?:are |is )?(?:now )?closed|portal closed|no longer accepting)[^.\n]{0,90}",
        "rolling": r"[^.\n]{0,90}(?:rolling basis|open throughout|no fixed deadline)[^.\n]{0,90}",
    }
    pattern = patterns.get(status)
    match = re.search(pattern, text or "", re.I)
    if match:
        return re.sub(r"\s+", " ", match.group(0)).strip()
    return None


def _approved_provider_source(provider: dict[str, Any], url: str) -> bool:
    provider_id = str(provider.get("provider_id") or "")
    meta = META.get(provider_id)
    parts = urlsplit(str(url or ""))
    if provider.get("verification_status") != "verified" or not meta:
        return False
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return False
    hosts = set(meta.get("allowed_hosts") or ())
    for field in ("official_homepage", "official_funding_page"):
        host = urlsplit(str(provider.get(field) or "")).hostname
        if host:
            hosts.add(host)
    host = parts.hostname.lower().rstrip(".")
    return any(host == allowed.lower().rstrip(".") or host.endswith("." + allowed.lower().rstrip("."))
               for allowed in hosts)


def _valid_nih_api_metadata(provider: dict[str, Any], url: str,
                             metadata: dict[str, Any] | None) -> bool:
    """Trust only a numeric NIH notice returned by the official Grants.gov API."""
    if provider.get("provider_id") != "US-NIH" or not isinstance(metadata, dict):
        return False
    if metadata.get("source") != "grants.gov_api":
        return False
    if metadata.get("agency_code") != "HHS-NIH11":
        return False
    opportunity_id = str(metadata.get("opportunity_id") or "")
    if not opportunity_id.isdigit():
        return False
    parts = urlsplit(str(url or ""))
    if parts.scheme != "https" or parts.hostname != "www.grants.gov":
        return False
    return parts.path.rstrip("/").endswith("/" + opportunity_id)


def _nih_api_notification_suppression_reason(
    provider: dict[str, Any], metadata: dict[str, Any] | None
) -> str | None:
    """Only an explicitly posted NIH API notice may generate an alert."""
    if provider.get("provider_id") != "US-NIH":
        return None
    if not isinstance(metadata, dict) or metadata.get("source") != "grants.gov_api":
        return None
    status = str(metadata.get("api_status") or "").strip().casefold()
    if status == "posted":
        return None
    if status == "forecasted":
        return "grants_gov_forecasted_not_notifiable"
    return "grants_gov_api_status_unknown"


def deterministic_verification(provider: dict[str, Any], url: str, title: str,
                               title_quote: str | None, text: str,
                               page_kind: str, agency: str | None = None, source_metadata: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Verify only from registry approval, allowed host, page kind and source text."""
    provider_id = str(provider.get("provider_id") or "")
    meta = META.get(provider_id)
    if provider.get("verification_status") != "verified" or not meta:
        return False, "provider_not_registered_and_approved"
    parts = urlsplit(str(url or ""))
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return False, "invalid_official_source_url"
    if not _approved_provider_source(provider, url):
        return False, "source_host_not_approved_for_provider"
    trusted_nih_api = _valid_nih_api_metadata(provider, url, source_metadata)
    if page_kind != "individual_call" or (
        not trusted_nih_api and page_classifier.classify(title, text).kind != "individual_call"
    ):
        return False, "source_not_classified_as_individual_call"
    normalized_text = re.sub(r"\s+", " ", text or "").casefold()
    normalized_quote = re.sub(r"\s+", " ", title_quote or "").casefold().strip()
    if not any(re.search(r"\b" + term + r"\b", normalized_text)
               for term in ("grant", "funding", "fellowship", "sponsorship", "collaboration", "award")):
        return False, "funding_opportunity_evidence_missing"
    if not normalized_quote or normalized_quote not in normalized_text:
        return False, "title_evidence_missing_or_not_in_source"
    title_words = {word for word in re.findall(r"[\w]+", title.casefold()) if len(word) > 2}
    if not title_words.issubset(set(re.findall(r"[\w]+", normalized_quote))):
        return False, "title_not_supported_by_evidence_quote"
    ok, reason = provider_matches(provider_id, agency, title, text)
    if not ok:
        return False, f"provider_identity_failed:{reason}"
    return True, "approved_provider_official_individual_call_with_source_evidence"


def _ukri_notification_suppression_reason(provider_id: str, source_text: str) -> str | None:
    """Suppress alerts for UKRI invite-only and pre-announcement records only."""
    if provider_id != "UK-UKRI":
        return None

    normalized = str(source_text or "").casefold().replace("\u2010", "-").replace("\u2011", "-")
    patterns = (
        (r"\binvite[\s-]+only\b|\binvitation[\s-]+only\b|\bby invitation only\b",
         "ukri_invite_only"),
        (r"\bpre[\s-]+announcement\b", "ukri_pre_announcement"),
    )
    for pattern, reason in patterns:
        if re.search(pattern, normalized):
            return reason
    return None


def process_candidate(con, tracker: ChangeTracker, provider: dict[str, Any],
                      candidate: dict[str, Any], llm, *, run_id: str,
                      model: str = "groq", today: date | None = None) -> dict[str, Any]:
    url = str(candidate["official_source_url"])
    canonical = ChangeTracker.canonical_url(url)
    # Capture previous adapter evidence before process_page refreshes it. This
    # lets the canonical tracker compare changes without adding database columns.
    previous_evidence = {}
    if table_exists(con, "fr_evidence"):
        previous_evidence = {row["field"]: row["value"] for row in con.execute(
            "SELECT field,value FROM fr_evidence WHERE opportunity_key=? "
            "AND field IN ('application_url','amount_text')", (canonical,))}
    source_metadata = candidate.get("source_metadata") or {}
    trusted_nih_api = _valid_nih_api_metadata(provider, url, source_metadata)
    source_host_approved = _approved_provider_source(provider, url)
    result = pipeline.process_page(
        con, provider=provider["provider_id"], url=url,
        title=candidate.get("title", ""), text=candidate.get("source_text", ""),
        canonical_key=canonical, llm=llm, run_id=run_id, model=model, today=today,
        allow_unmapped_programme=source_host_approved,
        trusted_api_record=trusted_nih_api,
    )
    if result.get("skipped"):
        pipeline.queue(con, canonical,
                       "candidate_not_processed:" + str(result.get("reason") or "deterministic_validation_failed"),
                       provider.get("provider_id"))
        return result

    # DBT's official announcements listing is authoritative for its
    # explicitly labelled closing date and status. Preserve that evidence
    # instead of relying on extraction from the attached PDF.
    dbt_listing_trusted = False
    dbt_date_evidence = None
    dbt_status_evidence = None

    if provider.get("provider_id") == "IN-NAT-DBT":
        listing_url = str(candidate.get("source_page_url") or "")
        listing_text = str(candidate.get("source_text") or "")
        dbt_listing_trusted = _approved_provider_source(provider, listing_url)

        if dbt_listing_trusted:
            quote = str(candidate.get("date_evidence") or "").strip()
            raw_deadline = candidate.get("deadline")
            if quote and quote in listing_text and raw_deadline:
                try:
                    parsed_deadline = date.fromisoformat(str(raw_deadline)).isoformat()
                except ValueError:
                    parsed_deadline = None
                if parsed_deadline:
                    dbt_date_evidence = quote
                    result["effective_deadline"] = parsed_deadline
                    result["effective_deadline_quote"] = quote

            quote = str(candidate.get("status_evidence") or "").strip()
            listed_status = candidate.get("status")
            if (
                quote
                and quote in listing_text
                and listed_status in {"open", "closed", "withdrawn"}
            ):
                dbt_status_evidence = quote
                result["status"] = listed_status
                result["status_reason"] = "explicit status from official DBT announcements listing"

            if dbt_status_evidence:
                result["notify_ok"] = (
                    result["status"] == "open"
                    and not result.get("needs_review")
                )

    verified, verification_reason = deterministic_verification(
        provider, canonical, result.get("title", ""), result.get("title_quote"),
        candidate.get("source_text", ""), result.get("page_kind", ""), result.get("agency"),
        source_metadata=source_metadata)

    status = result.get("status")
    tracker_status = status if status in {"open", "closed", "withdrawn"} else "unknown"
    status_evidence = (
        dbt_status_evidence
        if dbt_status_evidence
        else _status_evidence(result, candidate.get("source_text", ""))
    )
    if tracker_status == "unknown" or not status_evidence:
        tracker_status, status_evidence = "unknown", None
    deadline = result.get("effective_deadline") if result.get("effective_deadline_quote") else None
    nih_suppression = _nih_api_notification_suppression_reason(provider, source_metadata)
    ukri_suppression = _ukri_notification_suppression_reason(
        provider["provider_id"], candidate.get("source_text", "")
    )
    record = {
        "title": result["title"],
        "source_agency": provider["provider_name"],
        "official_source_url": canonical,
        "official_detail_url": canonical,
        "source_provider_id": provider["provider_id"],
        "provider_batch": provider["batch"],
        "opportunity_identity": candidate.get("opportunity_identity"),
        "canonical_opportunity_identity": candidate.get("canonical_opportunity_identity"),
        "record_classification": "individual_opportunity",
        "notification_eligible": bool(
            verified
            and not result.get("needs_review")
            and result.get("notify_ok")
            and not ukri_suppression
            and not nih_suppression
        ),
        "discovered_at": candidate.get("discovered_at"),
        "funding_types": candidate.get("funding_types", []),
        "summary": None,
        "announced_date": None,
        "deadline": deadline,
        "status": tracker_status,
        "title_evidence": result.get("title_quote"),
        "summary_evidence": None,
        "date_evidence": result.get("effective_deadline_quote") if deadline else None,
        "status_evidence": status_evidence,
        "title_evidence_url": canonical,
        "deadline_evidence_url": (
            candidate.get("source_page_url")
            if dbt_listing_trusted and dbt_date_evidence and deadline
            else canonical if deadline else None
        ),
        "eligibility_evidence_url": canonical if result.get("eligibility") else None,
        "status_evidence_url": (
            candidate.get("source_page_url")
            if dbt_listing_trusted and dbt_status_evidence
            else canonical if status_evidence else None
        ),
        "funding_amount_evidence_url": canonical if result.get("amount_text") else None,
        "funding_amount": result.get("amount_text"),
        "funding_amount_evidence": result.get("amount_text_quote"),
        "previous_application_url": previous_evidence.get("application_url"),
        "application_url": result.get("application_url"),
        "application_url_evidence": result.get("application_url_quote"),
        "verification_status": "verified" if verified and not result.get("needs_review") else "unverified",
        "verified_at": datetime.now(timezone.utc).isoformat() if verified and not result.get("needs_review") else None,
    }
    outcome = tracker.apply(record)
    con.execute("""INSERT INTO fr_evidence(opportunity_key,field,value,quote) VALUES(?,?,?,?)
                   ON CONFLICT(opportunity_key,field) DO UPDATE SET value=excluded.value,quote=excluded.quote""",
                (canonical, "deterministic_verification", record["verification_status"], verification_reason))
    con.commit()
    result["tracker_outcome"] = outcome
    result["notification_eligible"] = record["notification_eligible"]
    result["notification_suppression_reason"] = (
        nih_suppression or ukri_suppression
    )
    result["deterministic_verification"] = {"verified": record["verification_status"] == "verified",
                                             "reason": verification_reason}
    return result


def recheck_lifecycle(db_path, today: date | None = None) -> int:
    """Recheck adapter dates and mirror transitions through the existing ChangeTracker."""
    tracker = ChangeTracker(db_path)
    with closing(connect(db_path)) as con:
        initialize_adapter(con)

        def mirror(key: str, old: str, new: str, reason: str) -> None:
            url = ChangeTracker.canonical_url(key)
            opportunity = con.execute(
                "SELECT * FROM opportunities WHERE official_source_url=?", (url,)
            ).fetchone()
            if not opportunity:
                raise RuntimeError(f"No existing opportunity matches adapter lifecycle key {key}")
            quote = con.execute(
                "SELECT quote FROM fr_evidence WHERE opportunity_key=? AND field='effective_deadline'", (key,)
            ).fetchone()
            if not quote:
                quote = con.execute(
                    "SELECT quote FROM fr_evidence WHERE opportunity_key=? AND field='deadline'", (key,)
                ).fetchone()
            if not quote or not quote[0]:
                raise RuntimeError(f"Lifecycle transition lacks deadline evidence for {key}")
            tracker.apply({
                "title": opportunity["title"], "source_agency": opportunity["source_agency"],
                "official_source_url": url, "status": new,
                "status_evidence": quote[0], "date_evidence": quote[0],
                "source_provider_id": con.execute(
                    "SELECT provider FROM fr_call_state WHERE opportunity_key=?", (key,)
                ).fetchone()[0],
                "official_detail_url": url, "record_classification": "individual_opportunity",
                "notification_eligible": False,
            })

        return pipeline.recheck_all(con, today=today, on_status_change=mirror)
