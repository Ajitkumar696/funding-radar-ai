"""Phase 4: additive lifecycle state and source-backed change events."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

from storage.database import DEFAULT_DB_PATH, connect, initialize_database


TRACKING_SCHEMA = """
CREATE TABLE IF NOT EXISTS opportunity_state (
  opportunity_id INTEGER PRIMARY KEY REFERENCES opportunities(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'unknown'
    CHECK(status IN ('open','closed','withdrawn','unknown')),
  last_seen_at TEXT NOT NULL,
  status_evidence TEXT,
  date_evidence TEXT
);
CREATE TABLE IF NOT EXISTS opportunity_events (
  id INTEGER PRIMARY KEY,
  opportunity_id INTEGER NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,
  event_type TEXT NOT NULL,
  old_value TEXT,
  new_value TEXT,
  evidence TEXT,
  detected_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_opportunity_events_id
  ON opportunity_events(opportunity_id, detected_at);
CREATE TABLE IF NOT EXISTS opportunity_source_evidence (
  opportunity_id INTEGER PRIMARY KEY REFERENCES opportunities(id) ON DELETE CASCADE,
  title_evidence TEXT,
  summary_evidence TEXT,
  evidence_url TEXT,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS opportunity_registry_metadata (
  opportunity_id INTEGER PRIMARY KEY REFERENCES opportunities(id) ON DELETE CASCADE,
  source_provider_id TEXT NOT NULL,
  official_detail_url TEXT NOT NULL,
  discovered_at TEXT NOT NULL,
  funding_types TEXT NOT NULL DEFAULT '[]',
  identity_key TEXT UNIQUE,
  canonical_opportunity_identity TEXT,
  record_classification TEXT NOT NULL DEFAULT 'individual_opportunity',
  notification_eligible INTEGER NOT NULL DEFAULT 1,
  title_evidence_url TEXT,
  deadline_evidence_url TEXT,
  eligibility_evidence_url TEXT,
  status_evidence_url TEXT,
  eligibility TEXT,
  funding_amount TEXT,
  funding_amount_evidence_url TEXT,
  deduplication_review INTEGER NOT NULL DEFAULT 0,
  deduplication_review_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_registry_metadata_provider
  ON opportunity_registry_metadata(source_provider_id);
"""



def _title_comparison_key(value: str) -> str:
    """Ignore trailing deadline labels when comparing opportunity titles."""
    title = re.sub(
        r"\s*(?:[-|:\u2013\u2014]\s*)?(?:last\s+date|deadline)\b.*$",
        "",
        str(value or ""),
        flags=re.IGNORECASE,
    )
    return " ".join(title.casefold().split())


def _monetary_signature(value: str) -> tuple:
    """Compare numeric values in an extracted funding description."""
    numbers = re.findall(r"\d[\d,]*(?:\.\d+)?", str(value or ""))
    return tuple(number.replace(",", "") for number in numbers)


class ChangeTracker:
    def __init__(self, db_path=DEFAULT_DB_PATH):
        self.db_path = db_path
        initialize_database(db_path)
        with closing(connect(db_path)) as con:
            con.executescript(TRACKING_SCHEMA)
            columns = {row["name"] for row in con.execute(
                "PRAGMA table_info(opportunity_registry_metadata)")}
            additive_columns = {
                "canonical_opportunity_identity": "TEXT",
                "record_classification": "TEXT NOT NULL DEFAULT 'individual_opportunity'",
                "notification_eligible": "INTEGER NOT NULL DEFAULT 1",
                "eligibility": "TEXT",
                "funding_amount": "TEXT",
                "funding_amount_evidence_url": "TEXT",
                "deduplication_review": "INTEGER NOT NULL DEFAULT 0",
                "deduplication_review_reason": "TEXT",
            }
            for name, definition in additive_columns.items():
                if name not in columns:
                    con.execute(f"ALTER TABLE opportunity_registry_metadata ADD COLUMN {name} {definition}")
            con.commit()

    @staticmethod
    def canonical_url(url: str) -> str:
        parts = urlsplit(url.strip())
        query = sorted((key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                       if key.lower() not in {"utm_source", "utm_medium", "utm_campaign", "fbclid", "gclid"})
        path = parts.path or "/"
        if path != "/":
            path = path.rstrip("/")
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query, doseq=True), ""))

    def apply(self, record: dict[str, Any]) -> dict[str, Any]:
        if any(not str(record.get(key) or "").strip() for key in ("title", "official_source_url")):
            raise ValueError("title and official_source_url are required")
        now = datetime.now(timezone.utc).isoformat()
        url = str(record["official_source_url"]).strip()
        canonical = self.canonical_url(url)
        status = record.get("status")
        status_evidence = str(record.get("status_evidence") or "").strip() or None
        if status not in {"open", "closed", "withdrawn"} or not status_evidence:
            status, status_evidence = "unknown", None
        date_evidence = str(record.get("date_evidence") or "").strip() or None
        title_evidence = str(record.get("title_evidence") or "").strip() or None
        summary_evidence = str(record.get("summary_evidence") or "").strip() or None
        identity_key = str(record.get("opportunity_identity") or "").strip() or None
        canonical_identity = str(record.get("canonical_opportunity_identity") or "").strip() or None
        requested_verified = record.get("verification_status") == "verified" and bool(record.get("verified_at"))
        events: list[tuple[str, Any, Any, str | None]] = []
        with closing(connect(self.db_path)) as con:
            con.execute("BEGIN IMMEDIATE")
            matches = con.execute("SELECT * FROM opportunities").fetchall()
            row = next((item for item in matches
                        if self.canonical_url(item["official_source_url"]) == canonical), None)
            if row is None and canonical_identity:
                row = con.execute(
                    """SELECT o.* FROM opportunities o
                       JOIN opportunity_registry_metadata m ON m.opportunity_id=o.id
                       WHERE m.canonical_opportunity_identity=?
                       ORDER BY m.notification_eligible DESC, o.id DESC
                       LIMIT 1""", (canonical_identity,)
                ).fetchone()
            if row is None and identity_key:
                row = con.execute(
                    """SELECT o.* FROM opportunities o
                       JOIN opportunity_registry_metadata m ON m.opportunity_id=o.id
                       WHERE m.identity_key=?""", (identity_key,)
                ).fetchone()
            created = row is None
            changed_fields: dict[str, Any] = {}
            funding_amount_to_store = record.get("funding_amount")
            if created:
                summary_value = record.get("summary") if summary_evidence else None
                announced_value = record.get("announced_date") if date_evidence else None
                deadline_value = record.get("deadline") if date_evidence else None
                cursor = con.execute(
                    """INSERT INTO opportunities
                       (title,source_agency,official_source_url,summary,announced_date,deadline,
                        verification_status,verified_at,created_at,updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (record["title"], record.get("source_agency"), canonical, summary_value,
                     announced_value, deadline_value,
                     "verified" if requested_verified else "unverified",
                     record.get("verified_at") if requested_verified else None, now, now),
                )
                opportunity_id = int(cursor.lastrowid)
                events.append(("new_opportunity", None, record["title"], title_evidence))
                changed_fields.update({"title": record["title"], "summary": summary_value})
                if announced_value is not None:
                    changed_fields["announced_date"] = announced_value
                if deadline_value is not None:
                    changed_fields["deadline"] = deadline_value
            else:
                opportunity_id = int(row["id"])
                # Changes to factual fields require their matching source evidence.
                if (title_evidence and record["title"] != row["title"] and _title_comparison_key(record["title"]) != _title_comparison_key(row["title"])):
                    changed_fields["title"] = record["title"]
                    events.append(("title_changed", row["title"], record["title"], title_evidence))
                if summary_evidence and record.get("summary") is not None and record["summary"] != row["summary"]:
                    changed_fields["summary"] = record["summary"]
                    events.append(("details_changed", row["summary"], record["summary"], summary_evidence))
                for field in ("announced_date", "deadline"):
                    new_value = record.get(field)
                    if date_evidence and new_value is not None and new_value != row[field]:
                        changed_fields[field] = new_value
                        event_type = "deadline_changed" if field == "deadline" else "announced_date_changed"
                        events.append((event_type, row[field], new_value, date_evidence))

                # These values live in existing metadata/evidence tables. Only
                # record changes when the new value has source evidence.
                amount = record.get("funding_amount")
                amount_evidence = str(record.get("funding_amount_evidence") or "").strip()
                if amount and amount_evidence:
                    old_amount_row = con.execute(
                        "SELECT funding_amount FROM opportunity_registry_metadata WHERE opportunity_id=?",
                        (opportunity_id,),
                    ).fetchone()
                    old_amount = old_amount_row[0] if old_amount_row else None

                    if old_amount:
                        old_signature = _monetary_signature(old_amount)
                        new_signature = _monetary_signature(amount)

                        # Only report a financial change when both observations
                        # contain explicit monetary values and those values differ.
                        if old_signature and new_signature and old_signature != new_signature:
                            events.append((
                                "funding_amount_changed",
                                old_amount,
                                amount,
                                amount_evidence,
                            ))
                            funding_amount_to_store = amount
                        else:
                            # Wording-only, incomplete, or equivalent observations
                            # must not replace the established baseline.
                            funding_amount_to_store = old_amount
                    else:
                        funding_amount_to_store = amount


                old_application_url = record.get("previous_application_url")
                application_url = record.get("application_url")
                application_evidence = str(record.get("application_url_evidence") or "").strip()
                if (old_application_url and application_url and application_evidence
                        and str(old_application_url) != str(application_url)):
                    events.append(("application_link_changed", old_application_url,
                                   application_url, application_evidence))

                agency = record.get("source_agency")
                if agency and agency != row["source_agency"]:
                    changed_fields["source_agency"] = agency
            old_state = con.execute(
                "SELECT * FROM opportunity_state WHERE opportunity_id=?", (opportunity_id,)
            ).fetchone()
            old_status = old_state["status"] if old_state else "unknown"
            if not created and status != "unknown" and status != old_status:
                events.append(("status_changed", old_status, status, status_evidence))

            if changed_fields:
                assignments = ",".join(f"{field}=?" for field in changed_fields)
                values = list(changed_fields.values())
                con.execute(f"UPDATE opportunities SET {assignments},updated_at=? WHERE id=?",
                            (*values, now, opportunity_id))

            # New records take their initial state from this observation; do not emit a
            # second status event for the same insertion. Unknown observations preserve state.
            con.execute(
                """INSERT INTO opportunity_state
                   (opportunity_id,status,last_seen_at,status_evidence,date_evidence)
                   VALUES (?,?,?,?,?) ON CONFLICT(opportunity_id) DO UPDATE SET
                   status=CASE WHEN excluded.status='unknown' THEN opportunity_state.status ELSE excluded.status END,
                   last_seen_at=excluded.last_seen_at,
                   status_evidence=COALESCE(excluded.status_evidence,opportunity_state.status_evidence),
                   date_evidence=COALESCE(excluded.date_evidence,opportunity_state.date_evidence)""",
                (opportunity_id, status, now, status_evidence, date_evidence),
            )

            if title_evidence or summary_evidence:
                con.execute(
                    """INSERT INTO opportunity_source_evidence
                       (opportunity_id,title_evidence,summary_evidence,evidence_url,updated_at)
                       VALUES (?,?,?,?,?) ON CONFLICT(opportunity_id) DO UPDATE SET
                       title_evidence=COALESCE(excluded.title_evidence,opportunity_source_evidence.title_evidence),
                       summary_evidence=COALESCE(excluded.summary_evidence,opportunity_source_evidence.summary_evidence),
                       evidence_url=COALESCE(excluded.evidence_url,opportunity_source_evidence.evidence_url),
                       updated_at=excluded.updated_at""",
                    (opportunity_id, title_evidence, summary_evidence, canonical, now),
                )

            provider_id = str(record.get("source_provider_id") or "").strip()
            detail_url = str(record.get("official_detail_url") or canonical).strip()
            if provider_id:
                classification = str(record.get("record_classification") or "individual_opportunity")
                notification_eligible = int(record.get(
                    "notification_eligible", classification == "individual_opportunity"))
                con.execute(
                    """INSERT INTO opportunity_registry_metadata
                       (opportunity_id,source_provider_id,official_detail_url,discovered_at,
                        funding_types,identity_key,canonical_opportunity_identity,
                        record_classification,notification_eligible,title_evidence_url,
                        deadline_evidence_url,eligibility_evidence_url,status_evidence_url,
                        eligibility,funding_amount,funding_amount_evidence_url,
                        deduplication_review,deduplication_review_reason)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(opportunity_id) DO UPDATE SET
                         source_provider_id=excluded.source_provider_id,
                         official_detail_url=excluded.official_detail_url,
                         discovered_at=excluded.discovered_at,
                         funding_types=excluded.funding_types,
                         identity_key=COALESCE(excluded.identity_key,opportunity_registry_metadata.identity_key),
                         canonical_opportunity_identity=COALESCE(excluded.canonical_opportunity_identity,opportunity_registry_metadata.canonical_opportunity_identity),
                         record_classification=excluded.record_classification,
                         notification_eligible=excluded.notification_eligible,
                         title_evidence_url=COALESCE(excluded.title_evidence_url,opportunity_registry_metadata.title_evidence_url),
                         deadline_evidence_url=COALESCE(excluded.deadline_evidence_url,opportunity_registry_metadata.deadline_evidence_url),
                         eligibility_evidence_url=COALESCE(excluded.eligibility_evidence_url,opportunity_registry_metadata.eligibility_evidence_url),
                         status_evidence_url=COALESCE(excluded.status_evidence_url,opportunity_registry_metadata.status_evidence_url),
                         eligibility=COALESCE(excluded.eligibility,opportunity_registry_metadata.eligibility),
                         funding_amount=COALESCE(excluded.funding_amount,opportunity_registry_metadata.funding_amount),
                         funding_amount_evidence_url=COALESCE(excluded.funding_amount_evidence_url,opportunity_registry_metadata.funding_amount_evidence_url),
                         deduplication_review=MAX(excluded.deduplication_review,opportunity_registry_metadata.deduplication_review),
                         deduplication_review_reason=COALESCE(excluded.deduplication_review_reason,opportunity_registry_metadata.deduplication_review_reason)""",
                    (opportunity_id, provider_id, self.canonical_url(detail_url),
                     record.get("discovered_at") or now,
                     json.dumps(record.get("funding_types") or [], sort_keys=True), identity_key,
                     canonical_identity, classification, notification_eligible,
                     record.get("title_evidence_url"), record.get("deadline_evidence_url"),
                     record.get("eligibility_evidence_url"), record.get("status_evidence_url"),
                     record.get("eligibility"), funding_amount_to_store,
                     record.get("funding_amount_evidence_url"),
                     int(bool(record.get("deduplication_review"))),
                     record.get("deduplication_review_reason")),
                )

            event_rows = []
            for event_type, old, new, evidence in events:
                cursor = con.execute(
                    """INSERT INTO opportunity_events
                       (opportunity_id,event_type,old_value,new_value,evidence,detected_at)
                       VALUES (?,?,?,?,?,?)""",
                    (opportunity_id, event_type, None if old is None else str(old),
                     None if new is None else str(new), evidence, now),
                )
                event_rows.append({"id": int(cursor.lastrowid), "type": event_type,
                                   "old": old, "new": new, "evidence": evidence})
            con.commit()
        return {"opportunity_id": opportunity_id, "created": created,
                "updated": bool(not created and (
                    changed_fields or (status != "unknown" and status != old_status))),
                "events": event_rows}

    def pending_events(self, limit: int = 100, notifiable_only: bool = False) -> list[dict[str, Any]]:
        with closing(connect(self.db_path)) as con:
            notification_filter = ""
            if notifiable_only:
                adapter_tables = {row[0] for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('fr_call_state','fr_programme')")}
                notification_filter = (" AND o.verification_status='verified' "
                                       "AND COALESCE(m.record_classification,'individual_opportunity')='individual_opportunity'")
                if adapter_tables == {"fr_call_state", "fr_programme"}:
                    notification_filter += """ AND EXISTS (
                        SELECT 1 FROM fr_call_state a
                        WHERE a.opportunity_key=o.official_source_url
                          AND a.page_kind='individual_call' AND a.needs_review=0)"""
                else:
                    # Adapter state is required in addition to deterministic source verification.
                    notification_filter += " AND 1=0"
            rows = con.execute(f"""SELECT e.*,o.title,o.official_source_url,o.source_agency,
                    o.verification_status,COALESCE(m.record_classification,'individual_opportunity') AS record_classification,
                    COALESCE(m.notification_eligible,1) AS notification_eligible
              FROM opportunity_events e JOIN opportunities o ON o.id=e.opportunity_id
              LEFT JOIN opportunity_registry_metadata m ON m.opportunity_id=e.opportunity_id
              LEFT JOIN notification_deliveries n ON n.opportunity_id=e.opportunity_id
                AND n.channel='telegram' AND n.recipient='event:'||e.id AND n.status='sent'
              LEFT JOIN notification_deliveries uncertain ON uncertain.opportunity_id=e.opportunity_id
                AND uncertain.channel='telegram' AND uncertain.recipient='event:'||e.id
                AND uncertain.status='failed' AND uncertain.error_message LIKE 'UNCERTAIN_DELIVERY:%'
              WHERE n.id IS NULL AND COALESCE(m.notification_eligible,1)=1
                AND uncertain.id IS NULL
                {notification_filter}
              ORDER BY e.id LIMIT ?""", (limit,)).fetchall()
            return [dict(row) for row in rows]

    @staticmethod
    def digest_date(now: datetime | None = None) -> str:
        """Return the digest's local calendar date, independent of host timezone."""
        india = ZoneInfo("Asia/Kolkata")
        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        return instant.astimezone(india).date().isoformat()

    @staticmethod
    def _digest_events(con, digest_id: int) -> list[dict[str, Any]]:
        """Load the persisted digest snapshot with only currently eligible records."""
        rows = con.execute(
            """SELECT e.id AS event_id,e.event_type,e.old_value,e.new_value,e.evidence,
                      o.id AS opportunity_id,o.title,o.source_agency,o.official_source_url,
                      o.deadline,o.verification_status,m.funding_amount,m.funding_types,
                      COALESCE(m.notification_eligible,0) AS notification_eligible,
                      m.record_classification,
                      (SELECT value FROM fr_evidence f WHERE f.opportunity_key=o.official_source_url
                         AND f.field='application_url') AS application_url,
                      x.section
                 FROM daily_digest_events x
                 JOIN opportunity_events e ON e.id=x.event_id
                 JOIN opportunities o ON o.id=e.opportunity_id
                 JOIN opportunity_registry_metadata m ON m.opportunity_id=o.id
                 JOIN fr_call_state a ON a.opportunity_key=o.official_source_url
                 WHERE x.digest_id=? AND o.verification_status='verified'
                   AND m.notification_eligible=1
                   AND m.record_classification='individual_opportunity'
                   AND a.page_kind='individual_call' AND a.needs_review=0
                 ORDER BY x.section,e.id""", (digest_id,)
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                categories = json.loads(item.get("funding_types") or "[]")
            except (TypeError, ValueError):
                categories = []
            item["funding_categories"] = categories if isinstance(categories, list) else []
            result.append(item)
        return result

    def claim_daily_digest(self, now: datetime | None = None,
                           lease_seconds: int = 300) -> dict[str, Any]:
        """Atomically claim today's digest, or report sent/in-progress/quarantined state.

        A process that dies while status is ``sending`` is never blindly replayed:
        after its lease expires, the digest becomes uncertain and requires review.
        """
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now = now.astimezone(timezone.utc)
        digest_date = self.digest_date(now)
        now_text = now.isoformat()
        token = uuid4().hex
        lease_until = (now + timedelta(seconds=max(30, lease_seconds))).isoformat()
        with closing(connect(self.db_path)) as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT * FROM daily_digest_deliveries WHERE digest_date=?",
                              (digest_date,)).fetchone()
            if row is None:
                con.execute(
                    """INSERT INTO daily_digest_deliveries
                       (digest_date,status,created_at,updated_at)
                       VALUES (?,'pending',?,?)""", (digest_date, now_text, now_text))
                row = con.execute("SELECT * FROM daily_digest_deliveries WHERE digest_date=?",
                                  (digest_date,)).fetchone()

            if row["status"] == "sent":
                con.commit()
                return {"claimed": False, "status": "sent", "digest_date": digest_date,
                        "events": [], "digest_id": int(row["id"])}
            if row["status"] == "uncertain":
                con.commit()
                return {"claimed": False, "status": "uncertain", "digest_date": digest_date,
                        "events": [], "digest_id": int(row["id"])}
            if row["status"] == "sending":
                lease = datetime.fromisoformat(row["lease_until"]) if row["lease_until"] else None
                if lease and lease > now:
                    con.commit()
                    return {"claimed": False, "status": "in_progress", "digest_date": digest_date,
                            "events": [], "digest_id": int(row["id"])}
                con.execute(
                    """UPDATE daily_digest_deliveries SET status='uncertain',updated_at=?,
                       lease_until=NULL,claim_token=NULL,
                       error_message=COALESCE(error_message,'Process ended during delivery; outcome requires review.')
                       WHERE id=? AND status='sending'""", (now_text, row["id"]))
                con.commit()
                return {"claimed": False, "status": "uncertain", "digest_date": digest_date,
                        "events": [], "digest_id": int(row["id"])}

            digest_id = int(row["id"])
            adapter_tables = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name IN ('fr_call_state','fr_evidence')")}
            if adapter_tables == {"fr_call_state", "fr_evidence"}:
                eligible = con.execute(
                    """SELECT e.id,e.event_type
                       FROM opportunity_events e
                       JOIN opportunities o ON o.id=e.opportunity_id
                       JOIN opportunity_registry_metadata m ON m.opportunity_id=o.id
                       JOIN fr_call_state a ON a.opportunity_key=o.official_source_url
                       LEFT JOIN notification_deliveries sent ON sent.opportunity_id=o.id
                         AND sent.channel='telegram' AND sent.recipient='event:'||e.id
                         AND sent.status='sent'
                       LEFT JOIN notification_deliveries uncertain ON uncertain.opportunity_id=o.id
                         AND uncertain.channel='telegram' AND uncertain.recipient='event:'||e.id
                         AND uncertain.status='failed'
                         AND uncertain.error_message LIKE 'UNCERTAIN_DELIVERY:%'
                       WHERE e.event_type IN ('new_opportunity','title_changed','details_changed',
                                              'announced_date_changed','deadline_changed','status_changed',
                                              'funding_amount_changed','application_link_changed')
                         AND e.evidence IS NOT NULL AND trim(e.evidence)<>''
                         AND o.verification_status='verified' AND m.notification_eligible=1
                         AND m.record_classification='individual_opportunity'
                         AND a.page_kind='individual_call' AND a.needs_review=0
                         AND sent.id IS NULL AND uncertain.id IS NULL
                         AND NOT EXISTS (SELECT 1 FROM daily_digest_events x WHERE x.event_id=e.id)
                       ORDER BY e.id"""
                ).fetchall()
                for event in eligible:
                    section = "new" if event["event_type"] == "new_opportunity" else "update"
                    try:
                        con.execute(
                            "INSERT INTO daily_digest_events(digest_id,event_id,section,included_at) VALUES (?,?,?,?)",
                            (digest_id, event["id"], section, now_text))
                    except sqlite3.IntegrityError:
                        # A concurrent/previous digest already owns this event.
                        continue
            con.execute(
                """UPDATE daily_digest_deliveries SET status='sending',updated_at=?,attempted_at=?,
                   lease_until=?,claim_token=?,attempt_count=attempt_count+1,error_message=NULL
                   WHERE id=?""", (now_text, now_text, lease_until, token, digest_id))
            events = self._digest_events(con, digest_id)
            con.commit()
        return {"claimed": True, "status": "sending", "digest_date": digest_date,
                "digest_id": digest_id, "claim_token": token, "events": events}

    def finish_daily_digest(self, digest_date: str, claim_token: str, status: str,
                            *, external_message_id: str | None = None,
                            error_message: str | None = None,
                            now: datetime | None = None) -> bool:
        """Record a delivery outcome only for the active claim token."""
        if status not in {"sent", "failed", "uncertain"}:
            raise ValueError("invalid terminal daily digest status")
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now_text = now.astimezone(timezone.utc).isoformat()
        delivered_at = now_text if status == "sent" else None
        with closing(connect(self.db_path)) as con:
            cursor = con.execute(
                """UPDATE daily_digest_deliveries SET status=?,updated_at=?,delivered_at=?,
                   lease_until=NULL,claim_token=NULL,error_message=?,external_message_id=?
                   WHERE digest_date=? AND status='sending' AND claim_token=?""",
                (status, now_text, delivered_at, error_message, external_message_id,
                 digest_date, claim_token))
            con.commit()
            return cursor.rowcount == 1

    def daily_digest(self, digest_date: str) -> dict[str, Any] | None:
        """Inspect a digest and its immutable event membership."""
        with closing(connect(self.db_path)) as con:
            row = con.execute("SELECT * FROM daily_digest_deliveries WHERE digest_date=?",
                              (digest_date,)).fetchone()
            if not row:
                return None
            result = dict(row)
            result["events"] = self._digest_events(con, int(row["id"]))
            return result
