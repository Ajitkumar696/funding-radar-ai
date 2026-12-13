"""Narrow, read-only Phase 7.4.1 audit for the four Batch 1 records."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from storage.database import DEFAULT_DB_PATH, connect

ROOT = Path(__file__).resolve().parents[1]
JSON_OUTPUT = ROOT / "data" / "phase741_batch1_quality_report.json"
MARKDOWN_OUTPUT = ROOT / "data" / "phase741_batch1_quality_report.md"

# Facts transcribed from the original URLs during this audit. Keeping this small
# and explicit makes the report reproducible and prevents inference from titles.
SOURCE_FACTS = {
    "https://anrf.gov.in/": {
        "http_status": 200,
        "page_kind": "homepage",
        "page_title": "ANRF Home",
        "title_text": "Prime Minister Early Career Research Grant",
        "provider_text": "Anusandhan National Research Foundation",
        "summary_text": None,
        "eligibility_text": None,
        "funding_amount_text": None,
        "deadline_text": "02-December-2026 5 PM",
        "status_text": "now open",
        "evidence_note": "Homepage banner names the call and states an open-until date.",
    },
    "https://www.csir.res.in/en/news-call-for-proposals-announcements?page=1": {
        "http_status": 200,
        "page_kind": "listing/index page",
        "page_title": "Call for proposals/Announcements",
        "title_text": "Call For Proposals on India-EU TTC Call for RECYCLING OF EV BATTERIES",
        "provider_text": "Council of Scientific & Industrial Research",
        "summary_text": None,
        "eligibility_text": None,
        "funding_amount_text": None,
        "deadline_text": "15/09/2026",
        "status_text": None,
        "evidence_note": "The page is a table of calls with Details links; it is not the individual call page.",
    },
    "https://www.birac.nic.in/big.php": {
        "http_status": 200,
        "page_kind": "funding programme/category page",
        "page_title": "BIRAC",
        "title_text": "Biotechnology Ignition Grant (BIG) scheme",
        "provider_text": "Biotechnology Industry Research Assistance Council",
        "summary_text": "Flagship programme supporting young startups with early-stage grant-in-aid.",
        "eligibility_text": "Supports young startups; detailed eligibility is not stated on the captured page.",
        "funding_amount_text": "INR 50 Lakhs grant-in-aid for 18 months",
        "deadline_text": None,
        "status_text": None,
        "evidence_note": "The page describes the recurring BIG scheme and its calendar, not a dated individual call.",
    },
    "https://www.csir.res.in/en/News/Call-for-proposals/Announcements/call-proposals-india-eu-ttc-call-recycling-ev-batteries-last": {
        "http_status": 200,
        "page_kind": "individual funding opportunity",
        "page_title": "Call For Proposals on India-EU TTC Call for RECYCLING OF EV BATTERIES [Last Date: 15/09/2026]",
        "title_text": "Call For Proposals on India-EU TTC Call for RECYCLING OF EV BATTERIES",
        "provider_text": "Council of Scientific & Industrial Research",
        "summary_text": "India-EU Trade and Technology Council call focused on EV battery recycling.",
        "eligibility_text": None,
        "funding_amount_text": "₹65 crore per project maximum",
        "deadline_text": "15 September 2026 17:00 IST",
        "status_text": None,
        "evidence_note": "The detail page states the objective, submission window and financial support; it does not state open/closed status or applicant eligibility.",
    },
}


def _status(value: str | None) -> str:
    return "verified" if value else "unknown"


def _field(value: Any, source_value: str | None, *, evidence_url: str | None = None,
           require_stored: bool = True) -> dict[str, Any]:
    if source_value is None:
        return {"status": "unknown", "value": value, "evidence_url": evidence_url}
    if require_stored and value in (None, "", []):
        return {"status": "unverified", "value": value, "source_value": source_value,
                "evidence_url": evidence_url}
    if require_stored and not evidence_url:
        return {"status": "unverified", "value": value, "source_value": source_value,
                "evidence_url": None}
    return {"status": "verified", "value": value, "source_value": source_value,
            "evidence_url": evidence_url}


def classify_record(record: dict[str, Any], source: dict[str, Any]) -> str:
    url = str(record["official_source_url"]).lower()
    if source["page_kind"] in {"homepage", "listing/index page"}:
        return "Listing/index page"
    if source["page_kind"] == "funding programme/category page":
        return "Funding programme/category page"
    if source["page_kind"] == "individual funding opportunity":
        return "Individual funding opportunity"
    if not url.startswith("https://"):
        return "Irrelevant or unverifiable"
    return "Irrelevant or unverifiable"


def audit_record(record: dict[str, Any], metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    url = str(record["official_source_url"])
    source = SOURCE_FACTS.get(url, {})
    metadata = metadata or {}
    evidence = {
        "title": metadata.get("title_evidence_url") or url,
        "deadline": metadata.get("deadline_evidence_url"),
        "eligibility": metadata.get("eligibility_evidence_url"),
        "status": metadata.get("status_evidence_url"),
    }
    source_title = source.get("title_text")
    source_provider = source.get("provider_text")
    title_status = "verified" if source_title and str(record.get("title", "")).lower() in source_title.lower() else "unverified"
    provider_aliases = {"anrf": "anusandhan", "birac": "biotechnology industry research",
                        "csir": "council of scientific industrial"}
    agency = str(record.get("source_agency", "")).lower()
    provider_status = "verified" if source_provider and (
        any(token in source_provider.lower() for token in agency.split()[:3])
        or any(alias in source_provider.lower() for key, alias in provider_aliases.items() if key in agency)
    ) else "unverified"
    fields = {
        "title": {"status": title_status, "value": record.get("title"),
                  "source_value": source_title, "evidence_url": evidence["title"]},
        "provider": {"status": provider_status, "value": record.get("source_agency"),
                     "source_value": source_provider, "evidence_url": url},
        "summary": _field(record.get("summary"), source.get("summary_text"),
                           evidence_url=url if record.get("summary") else None),
        "eligibility": {"status": ("verified" if evidence["eligibility"] else "unverified")
                         if source.get("eligibility_text") else "unknown", "value": None,
                         "source_value": source.get("eligibility_text"),
                         "evidence_url": evidence["eligibility"]},
        "funding_amount": {"status": "unknown", "value": None,
                           "source_value": source.get("funding_amount_text"),
                           "evidence_url": url if source.get("funding_amount_text") else None},
        "application_deadline": _field(record.get("deadline"), source.get("deadline_text"),
                                        evidence_url=evidence["deadline"]),
        "status": {"status": ("verified" if evidence["status"] else "unverified")
                    if source.get("status_text") else "unknown",
                    "value": record.get("stored_status"),
                    "source_value": source.get("status_text"),
                    "evidence_url": evidence["status"]},
    }
    return {
        "record_id": record["id"],
        "official_source_url": url,
        "provider_id": metadata.get("source_provider_id"),
        "classification": classify_record(record, source),
        "source_page_title": source.get("page_title"),
        "source_http_status": source.get("http_status"),
        "source_evidence_note": source.get("evidence_note"),
        "fields": fields,
        "evidence_urls": evidence,
    }


def build_report(db_path=DEFAULT_DB_PATH) -> dict[str, Any]:
    with connect(db_path) as con:
        records = [dict(row) for row in con.execute(
            """select o.id,o.title,o.source_agency,o.official_source_url,o.summary,
                      o.announced_date,o.deadline,s.status as stored_status
               from opportunities o left join opportunity_state s on s.opportunity_id=o.id
               order by o.id""").fetchall()]
        metadata = {row["opportunity_id"]: dict(row) for row in con.execute(
            "select * from opportunity_registry_metadata").fetchall()}
    if len(records) != 4:
        raise ValueError(f"Phase 7.4.1 requires exactly four production records; found {len(records)}")
    audited = [audit_record(record, metadata.get(record["id"])) for record in records]
    title_groups: dict[str, list[int]] = {}
    for row in audited:
        title = row["fields"]["title"].get("source_value")
        if title:
            title_groups.setdefault(title.casefold(), []).append(row["record_id"])
    duplicate_groups = [
        {"record_ids": ids, "reason": "same source opportunity title across listing/detail URLs"}
        for ids in title_groups.values() if len(ids) > 1
    ]
    report = {
        "audit": "Phase 7.4.1 Batch 1 Data Quality Audit",
        "audited_at": datetime.now(timezone.utc).isoformat(),
        "scope": {"records": 4, "batch": "india_national", "mutations": False,
                  "groq": False, "telegram": False, "other_batches_started": False},
        "records": audited,
        "duplicates": duplicate_groups,
        "source_urls_checked": list(SOURCE_FACTS),
        "batch_report_files": sorted(str(path.relative_to(ROOT))
                                      for path in (ROOT / "data").glob("phase74_batch1_report_*.json")),
    }
    return report


def markdown_report(report: dict[str, Any]) -> str:
    lines = ["# Phase 7.4.1 — Batch 1 Data Quality Audit", "",
             "Read-only audit of the four Phase 7.4 production records. No records or schema were changed.", "",
             "| ID | Classification | Title | Provider | Deadline | Status |", "|---:|---|---|---|---|---|"]
    for row in report["records"]:
        fields = row["fields"]
        lines.append(f"| {row['record_id']} | {row['classification']} | {fields['title']['value']} "
                     f"| {fields['provider']['value']} | {fields['application_deadline']['status']} "
                     f"| {fields['status']['status']} |")
    lines += ["", "## Record findings", ""]
    for row in report["records"]:
        lines += [f"### Record {row['record_id']} — {row['classification']}", "",
                  f"Source: {row['official_source_url']}", "",
                  row.get("source_evidence_note") or "No source observation was available.", "",
                  "| Field | Status | Stored value | Source value | Evidence URL |",
                  "|---|---|---|---|---|"]
        for name, field in row["fields"].items():
            lines.append(f"| {name} | {field['status']} | {field.get('value') or 'unknown'} "
                         f"| {field.get('source_value') or 'unknown'} | {field.get('evidence_url') or 'none'} |")
        lines.append("")
    lines += ["## Duplicate assessment", "",
              "The CSIR listing record and CSIR individual call record refer to the same opportunity; the listing is not a separate opportunity.", "",
              "No other duplicate opportunity was identified."]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    report = build_report()
    JSON_OUTPUT.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    MARKDOWN_OUTPUT.write_text(markdown_report(report), encoding="utf-8")
    print(json.dumps({"json": str(JSON_OUTPUT), "markdown": str(MARKDOWN_OUTPUT)}, indent=2))
