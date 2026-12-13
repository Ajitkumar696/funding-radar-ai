"""Optional log-only integration for Funding Radar candidate dictionaries."""
import json
import logging
import os
from pathlib import Path

from ml.src.page_classifier import load_model, predict_pages
from ml.src.relevance import score_relevance

SHADOW_ENV = "FUNDING_RADAR_ML_SHADOW"
MODEL_ENV = "FUNDING_RADAR_ML_MODEL"


def shadow_enabled(environ=None):
    values = os.environ if environ is None else environ
    return str(values.get(SHADOW_ENV, "")).strip().casefold() in {"1", "true", "yes", "on"}


def assess_candidate(candidate, *, model=None, metadata=None):
    """Produce advisory data only. This function has no DB or notification interface."""
    text = str(candidate.get("source_text") or candidate.get("text") or candidate.get("summary") or "")
    title = str(candidate.get("title") or "")
    url = str(candidate.get("official_source_url") or candidate.get("source_url") or "")
    classification = None
    if model is not None and text.strip():
        classification = predict_pages(model, [f"{title}\n{text}"], metadata)[0]
    relevance = score_relevance(title=title, text=text,
                                provider=candidate.get("source_provider_id") or candidate.get("source_agency"),
                                funding_amount=candidate.get("funding_amount"),
                                deadline=candidate.get("deadline"),
                                page_classification=(classification or {}).get("predicted_category"))
    return {
        "source_url": url,
        "title": title,
        "classification": classification,
        "relevance": relevance,
        "mode": "shadow_advisory",
        "changes_production_decision": False,
        "writes_database": False,
        "sends_notifications": False,
    }


def log_candidate_advisory(candidate, *, logger=None, environ=None):
    """Log a candidate only when explicitly enabled; always return control to caller."""
    values = os.environ if environ is None else environ
    if not shadow_enabled(values):
        return None
    logger = logger or logging.getLogger(__name__)
    model = metadata = None
    configured_path = str(values.get(MODEL_ENV, "")).strip()
    if configured_path:
        try:
            model, metadata = load_model(Path(configured_path))
        except Exception as exc:
            logger.warning("ML shadow model unavailable; candidate continues unchanged: %s", exc)
    result = assess_candidate(candidate, model=model, metadata=metadata)
    logger.info("Funding Radar ML shadow advisory: %s", json.dumps(result, ensure_ascii=False, default=str))
    return result

