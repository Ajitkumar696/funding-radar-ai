"""Run-level ML page classification for Funding Radar.

Predictions are advisory only. This module never changes candidate decisions.
"""
import json
import logging
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from ml.src.page_classifier import load_model, predict_pages
from storage.database import connect

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL = ROOT / "ml" / "models" / "page_classifier_demo.joblib"


def load_runtime(environ=None):
    """Load the configured model once for a pipeline run."""
    import os

    values = os.environ if environ is None else environ
    enabled = str(values.get("FUNDING_RADAR_ML_SHADOW", "")).strip().casefold()
    if enabled not in {"1", "true", "yes", "on"}:
        return None

    configured = str(values.get("FUNDING_RADAR_ML_MODEL", "")).strip()
    model_path = Path(configured) if configured else DEFAULT_MODEL

    try:
        model, metadata = load_model(model_path)
        return {
            "model": model,
            "metadata": metadata,
            "model_path": str(model_path),
            "status": "loaded",
        }
    except Exception as exc:
        logging.warning(
            "ML model unavailable; pipeline continues without ML: %s", exc
        )
        return {
            "model": None,
            "metadata": {},
            "model_path": str(model_path),
            "status": "unavailable",
            "error": type(exc).__name__,
        }


def record_predictions(db_path, candidates, run_id, runtime):
    """Predict and persist advisory classifications without modifying candidates."""
    if not runtime or runtime.get("model") is None:
        return 0

    eligible = []
    pages = []

    for candidate in candidates:
        title = str(candidate.get("title") or "").strip()
        source_text = str(candidate.get("source_text") or "").strip()
        page = f"{title}\n{source_text}".strip()

        if not page:
            continue

        eligible.append(candidate)
        pages.append(page)

    if not pages:
        return 0

    predictions = predict_pages(
        runtime["model"],
        pages,
        runtime.get("metadata"),
    )

    metadata = runtime.get("metadata") or {}
    model_version = str(metadata.get("model_version") or "unknown")
    dataset_type = str(metadata.get("dataset_type") or "unknown")
    production_ready = int(bool(metadata.get("production_ready", False)))
    now = datetime.now(timezone.utc).isoformat()

    with closing(connect(db_path)) as con:
        for candidate, prediction in zip(eligible, predictions):
            probabilities = prediction.get("class_probabilities")
            con.execute(
                """
                INSERT INTO fr_ml_predictions (
                    run_id, provider_id, source_url, title,
                    predicted_category, class_probabilities,
                    uncertain, manual_review_recommended,
                    model_version, dataset_type, production_ready,
                    advisory_only, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(run_id, source_url) DO UPDATE SET
                    predicted_category=excluded.predicted_category,
                    class_probabilities=excluded.class_probabilities,
                    uncertain=excluded.uncertain,
                    manual_review_recommended=excluded.manual_review_recommended,
                    created_at=excluded.created_at
                """,
                (
                    run_id,
                    str(candidate.get("source_provider_id") or ""),
                    str(candidate.get("official_source_url") or ""),
                    str(candidate.get("title") or ""),
                    prediction["predicted_category"],
                    json.dumps(probabilities, sort_keys=True) if probabilities else None,
                    int(prediction["uncertain"]),
                    int(prediction["manual_review_recommended"]),
                    model_version,
                    dataset_type,
                    production_ready,
                    now,
                ),
            )
        con.commit()

    return len(predictions)
