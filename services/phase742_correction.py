"""Additive Phase 7.4.2 metadata correction for the four audited records."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from services.change_tracker import ChangeTracker
from storage.database import DEFAULT_DB_PATH, connect

CLASSIFICATIONS = {
    "https://anrf.gov.in/": ("IN-NAT-ANRF", "homepage", False,
                             "IN-NAT-ANRF:prime minister early career research grant"),
    "https://www.csir.res.in/en/news-call-for-proposals-announcements?page=1": (
        "IN-NAT-CSIR", "listing_page", False,
        "IN-NAT-CSIR:call for proposals on india eu ttc call for recycling of ev batteries"),
    "https://www.birac.nic.in/big.php": ("IN-NAT-BIRAC", "programme_page", False,
                                          "IN-NAT-BIRAC:biotechnology ignition grant scheme big"),
    "https://www.csir.res.in/en/News/Call-for-proposals/Announcements/call-proposals-india-eu-ttc-call-recycling-ev-batteries-last": (
        "IN-NAT-CSIR", "individual_opportunity", True,
        "IN-NAT-CSIR:call for proposals on india eu ttc call for recycling of ev batteries"),
}


def apply_corrections(db_path=DEFAULT_DB_PATH) -> dict[str, int]:
    # Initializes only the additive metadata columns/table; it does not replace data.
    ChangeTracker(db_path)
    now = datetime.now(timezone.utc).isoformat()
    updated = 0
    with connect(db_path) as con:
        rows = {row["official_source_url"]: row for row in con.execute(
            "select id,title,created_at,official_source_url from opportunities")}
        for url, (provider_id, classification, eligible, canonical_identity) in CLASSIFICATIONS.items():
            record = rows.get(url)
            if record is None:
                raise ValueError(f"Required audited record not found: {url}")
            existing = con.execute(
                "select * from opportunity_registry_metadata where opportunity_id=?",
                (record["id"],)).fetchone()
            existing_dict = dict(existing) if existing else {}
            identity_key = existing_dict.get("identity_key") or re.sub(
                r"[^a-z0-9]+", " ", str(record["title"]).lower()).strip()
            identity_key = existing_dict.get("identity_key") or f"{provider_id}:{identity_key}"
            deadline_evidence = (url if classification == "individual_opportunity"
                                 else existing_dict.get("deadline_evidence_url"))
            con.execute(
                """INSERT INTO opportunity_registry_metadata
                   (opportunity_id,source_provider_id,official_detail_url,discovered_at,
                    funding_types,identity_key,canonical_opportunity_identity,
                    record_classification,notification_eligible,title_evidence_url,
                    deadline_evidence_url,eligibility_evidence_url,status_evidence_url)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(opportunity_id) DO UPDATE SET
                     source_provider_id=excluded.source_provider_id,
                     official_detail_url=excluded.official_detail_url,
                     canonical_opportunity_identity=excluded.canonical_opportunity_identity,
                     record_classification=excluded.record_classification,
                     notification_eligible=excluded.notification_eligible,
                     title_evidence_url=COALESCE(opportunity_registry_metadata.title_evidence_url,excluded.title_evidence_url),
                     deadline_evidence_url=COALESCE(excluded.deadline_evidence_url,opportunity_registry_metadata.deadline_evidence_url),
                     eligibility_evidence_url=COALESCE(opportunity_registry_metadata.eligibility_evidence_url,excluded.eligibility_evidence_url),
                     status_evidence_url=COALESCE(opportunity_registry_metadata.status_evidence_url,excluded.status_evidence_url)""",
                (record["id"], provider_id, url, existing_dict.get("discovered_at") or record["created_at"] or now,
                 existing_dict.get("funding_types") or json.dumps([]), identity_key, canonical_identity,
                 classification, int(eligible), existing_dict.get("title_evidence_url") or url,
                 deadline_evidence, existing_dict.get("eligibility_evidence_url"),
                 existing_dict.get("status_evidence_url")),
            )
            updated += 1
        con.commit()
    return {"records_corrected": updated}


if __name__ == "__main__":
    print(apply_corrections())
