"""Append-only human feedback log and explicit approved-feedback export."""
import csv
from datetime import datetime, timezone
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FEEDBACK_PATH = ROOT / "ml" / "dataset" / "review_feedback.csv"
FEEDBACK_COLUMNS = ["review_id", "record_id", "provider", "source_url", "input_text", "prediction_type",
                    "original_prediction", "original_score", "reviewer_decision", "reviewer_notes",
                    "model_version", "reviewed_at_utc"]
PAGE_LABELS = {"individual_opportunity", "programme_page", "listing_page", "homepage",
               "guidance_page", "irrelevant", "needs_review"}
DECISIONS = {
    "page_classification": PAGE_LABELS,
    "relevance": {"relevant", "not_relevant", "needs_review"},
    "duplicate": {"duplicate", "not_duplicate", "needs_review"},
    "lifecycle": {"new_funding_call", "new_funding_call_recorded", "new_opportunity_recorded", "deadline_extended",
                  "deadline_changed", "deadline_approaching", "opportunity_closed",
                  "opportunity_reopened", "funding_amount_changed", "eligibility_changed",
                  "application_link_changed", "description_updated", "no_meaningful_change",
                  "uncertain_change", "needs_review"},
}


def record_feedback(*, record_id, source_url, input_text, prediction_type,
                    original_prediction, reviewer_decision, model_version,
                    provider="", original_score="", reviewer_notes="", path=FEEDBACK_PATH,
                    reviewed_at=None):
    """Append a human decision while retaining the original prediction unchanged."""
    if prediction_type not in DECISIONS:
        raise ValueError(f"Unsupported prediction_type: {prediction_type!r}")
    if not str(source_url or "").strip() or not str(input_text or "").strip():
        raise ValueError("source_url and input_text are required for feedback provenance")
    if not str(record_id or "").strip():
        raise ValueError("record_id is required")
    if prediction_type == "page_classification" and not str(provider or "").strip():
        raise ValueError("provider is required for page-classification feedback")
    decision = str(reviewer_decision or "").strip()
    if decision not in DECISIONS[prediction_type]:
        raise ValueError(f"Invalid reviewer decision for {prediction_type}: {decision!r}")
    path = Path(path)
    if path.exists():
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            if csv.DictReader(handle).fieldnames != FEEDBACK_COLUMNS:
                raise ValueError("Existing feedback log has an incompatible schema; refusing to append")
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "review_id": f"review-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}",
        "record_id": str(record_id), "provider": str(provider or ""),
        "source_url": str(source_url), "input_text": str(input_text),
        "prediction_type": prediction_type,
        "original_prediction": json.dumps(original_prediction, ensure_ascii=False, sort_keys=True),
        "original_score": str(original_score), "reviewer_decision": decision,
        "reviewer_notes": str(reviewer_notes or ""), "model_version": str(model_version or "unknown"),
        "reviewed_at_utc": reviewed_at or datetime.now(timezone.utc).isoformat(),
    }
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FEEDBACK_COLUMNS)
        if path.stat().st_size == 0:
            writer.writeheader()
        writer.writerow(row)
    return row


def export_approved_page_feedback(feedback_path=FEEDBACK_PATH, output_path=None):
    """Create a distinct real-labelled CSV from reviewed page-classification decisions only."""
    feedback_path = Path(feedback_path)
    output_path = Path(output_path or ROOT / "ml" / "dataset" / "funding_pages_feedback.csv")
    if not feedback_path.exists():
        raise FileNotFoundError(feedback_path)
    if output_path.exists():
        raise FileExistsError(f"Refusing to overwrite feedback training export: {output_path}")
    candidates = []
    with feedback_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != FEEDBACK_COLUMNS:
            raise ValueError("Feedback log has an incompatible schema")
        for row in reader:
            label = row.get("reviewer_decision", "")
            if row.get("prediction_type") != "page_classification" or label not in PAGE_LABELS - {"needs_review"}:
                continue
            if not row.get("provider") or not row.get("record_id") or not row.get("source_url") or not row.get("input_text"):
                raise ValueError("Approved feedback lacks provider, record ID, source URL, or reviewed text")
            candidates.append({"text": row["input_text"], "label": label,
                               "record_id": row["record_id"], "provider": row["provider"],
                               "url": row["source_url"], "source_url": row["source_url"],
                               "title": "", "reviewer_notes": row.get("reviewer_notes", "")})

    seen_text, seen_ids, approved = {}, {}, []
    for row in candidates:
        text_key = " ".join(row["text"].split()).casefold()
        record_id = row["record_id"]
        duplicate = seen_text.get(text_key) or seen_ids.get(record_id)
        if duplicate:
            if (duplicate["label"] == row["label"] and
                    " ".join(duplicate["text"].split()).casefold() == text_key and
                    duplicate["record_id"] == record_id):
                continue
            raise ValueError(f"Conflicting duplicate reviewed feedback for record_id={record_id}")
        seen_text[text_key], seen_ids[record_id] = row, row
        approved.append(row)
    if not approved:
        return 0
    columns = ["text", "label", "record_id", "provider", "url", "source_url", "title", "reviewer_notes"]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(approved)
    return len(approved)

