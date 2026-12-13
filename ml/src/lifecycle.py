"""Evidence-first lifecycle analysis; read-only and advisory by design."""
from datetime import date, datetime
import re
import sqlite3
from pathlib import Path

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity


def parse_date(value):
    """Parse common explicit date formats; ambiguous/unrecognized values return None."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    value = str(value or "").strip()
    for pattern in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y",
                    "%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            continue
    return None


def _fresh(record, today):
    captured = record.get("evidence_at") or record.get("observed_at")
    try:
        timestamp = datetime.fromisoformat(str(captured).replace("Z", "+00:00")) if captured else None
    except ValueError:
        timestamp = None
    return timestamp is not None and 0 <= (today - timestamp.date()).days <= 30


def _evidence_text(record):
    fields = ("status_evidence", "date_evidence", "amount_evidence", "eligibility_evidence",
              "application_link_evidence", "description_evidence", "evidence")
    return " ".join(str(record.get(key) or "") for key in fields).strip()


def _explicit_status(record, today):
    if not _fresh(record, today):
        return None
    evidence = str(record.get("status_evidence") or "").casefold()
    status = str(record.get("status") or "").casefold()
    if status in {"closed", "withdrawn"} and re.search(
            r"closed|withdrawn|cancelled|canceled|no longer accepting", evidence):
        return "closed" if status == "closed" else "withdrawn"
    if status == "open" and re.search(r"open|accepting applications|applications are invited", evidence):
        return "open"
    return None


def analyze_transition(previous, current, *, today=None):
    """Compare snapshots; report changes only with current source evidence."""
    today = today or date.today()
    previous, current = previous or {}, current or {}
    changes = []

    def add(kind, evidence, details=None):
        changes.append({"change_type": kind, "evidence": str(evidence or ""),
                        "details": details or {}, "advisory_only": True,
                        "notification_authorized": False})

    evidence_is_fresh = _fresh(current, today)
    if not previous and current:
        call_evidence = str(current.get("evidence") or current.get("description_evidence") or "")
        page_type = current.get("page_classification")
        is_call = bool(re.search(r"grant|funding|fellowship|call for proposals|application", call_evidence, re.I))
        if (evidence_is_fresh and current.get("source_url")
                and page_type == "individual_opportunity" and is_call):
            add("new_funding_call", call_evidence)
        else:
            add("uncertain_change", "", {"reason": "New-call status lacks fresh, explicit page and funding evidence."})
        return changes

    old_status = _explicit_status(previous, today)
    new_status = _explicit_status(current, today)
    if old_status and new_status and old_status != new_status:
        if old_status in {"closed", "withdrawn"} and new_status == "open":
            add("opportunity_reopened", current.get("status_evidence"))
        elif new_status in {"closed", "withdrawn"}:
            add("opportunity_closed", current.get("status_evidence"))

    old_deadline, new_deadline = parse_date(previous.get("deadline")), parse_date(current.get("deadline"))
    if previous.get("deadline") and current.get("deadline") and (old_deadline is None or new_deadline is None):
        add("uncertain_change", current.get("date_evidence"), {"reason": "Deadline could not be parsed safely."})
    elif old_deadline and new_deadline and old_deadline != new_deadline:
        if evidence_is_fresh and current.get("date_evidence"):
            kind = "deadline_extended" if new_deadline > old_deadline else "deadline_changed"
            add(kind, current["date_evidence"], {"old": old_deadline.isoformat(), "new": new_deadline.isoformat()})
        else:
            add("uncertain_change", "", {"field": "deadline", "reason": "Changed deadline lacks fresh source evidence."})
    if (new_deadline and evidence_is_fresh and current.get("date_evidence")
            and 0 <= (new_deadline - today).days <= 14 and new_status == "open"):
        add("deadline_approaching", current["date_evidence"], {"days_remaining": (new_deadline - today).days})

    for field, event_type, evidence_field in (
        ("funding_amount", "funding_amount_changed", "amount_evidence"),
        ("eligibility", "eligibility_changed", "eligibility_evidence"),
        ("application_url", "application_link_changed", "application_link_evidence"),
    ):
        old_value, new_value = previous.get(field), current.get(field)
        if old_value and new_value and str(old_value).strip() != str(new_value).strip():
            evidence = current.get(evidence_field)
            if evidence_is_fresh and evidence:
                add(event_type, evidence, {"old": old_value, "new": new_value})
            else:
                add("uncertain_change", "", {"field": field, "reason": "Changed value lacks fresh supporting evidence."})

    old_text, new_text = str(previous.get("description") or "").strip(), str(current.get("description") or "").strip()
    if old_text and new_text and old_text != new_text:
        try:
            vectors = TfidfVectorizer().fit_transform([old_text, new_text])
            score = float(cosine_similarity(vectors[0:1], vectors[1:2])[0, 0])
        except ValueError:
            score = 0.0
        if score < 0.98:
            evidence = current.get("description_evidence") or current.get("evidence")
            if evidence_is_fresh and evidence:
                add("description_updated", evidence, {"text_similarity": round(score, 4)})
            else:
                add("uncertain_change", "", {"field": "description", "text_similarity": round(score, 4),
                                                "reason": "Changed description lacks fresh supporting evidence."})

    if not changes:
        if evidence_is_fresh and _evidence_text(current):
            add("no_meaningful_change", current.get("evidence") or _evidence_text(current))
        else:
            add("uncertain_change", "", {"reason": "No fresh current evidence was supplied; lifecycle state is unknown."})
    return changes


def read_event_history(db_path):
    """Read existing event history without initializing or mutating the database."""
    path = Path(db_path).resolve()
    uri = path.as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute("""
            SELECT e.id AS event_id, e.opportunity_id, e.event_type, e.old_value,
                   e.new_value, e.evidence, e.detected_at, o.title, o.official_source_url
            FROM opportunity_events e JOIN opportunities o ON o.id=e.opportunity_id
            ORDER BY e.opportunity_id, e.detected_at, e.id
        """).fetchall()
    return [dict(row) for row in rows]


def summarize_history(events):
    """Map persisted evidence-backed events to descriptive advisory lifecycle names."""
    mapping = {"new_opportunity": "new_opportunity_recorded", "deadline_changed": "deadline_changed",
               "status_changed": "status_transition_recorded", "details_changed": "description_updated",
               "title_changed": "title_updated", "announced_date_changed": "announcement_date_changed"}
    return [{**event, "lifecycle_assessment": mapping.get(event.get("event_type"), "uncertain_change"),
             "advisory_only": True, "notification_authorized": False,
             "evidence_present": bool(event.get("evidence"))} for event in events]

