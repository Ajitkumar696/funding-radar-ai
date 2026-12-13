"""Reusable, advisory webpage classifier with explicit data-source safeguards."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import joblib
import pandas as pd
import sklearn
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline

ROOT = Path(__file__).resolve().parents[2]
DATASETS = {
    "demo": ROOT / "ml" / "dataset" / "funding_pages.csv",
    "real": ROOT / "ml" / "dataset" / "funding_pages_real.csv",
}
SUPPORTED_LABELS = {
    "individual_opportunity", "programme_page", "listing_page", "homepage",
    "guidance_page", "irrelevant",
}
ARTIFACT_VERSION = 1


def normalize_text(value):
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def canonical_source_url(value):
    """Normalize source identity for duplicate/leakage checks without network access."""
    parts = urlsplit(str(value or "").strip())
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        return ""
    host = parts.hostname.lower().rstrip(".")
    if parts.port:
        host = f"{host}:{parts.port}"
    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/")
    query = sorted((key, item) for key, item in parse_qsl(parts.query, keep_blank_values=True)
                   if key.casefold() not in {"utm_source", "utm_medium", "utm_campaign", "fbclid", "gclid"})
    return urlunsplit((parts.scheme.lower(), host, path, urlencode(query, doseq=True), ""))


def dataset_integrity_report(dataset):
    """Summarize actual classes, provider coverage and source identity conflicts."""
    if not {"text", "label"}.issubset(dataset.columns):
        raise ValueError("Dataset needs text and label columns")
    labels = dataset["label"].astype("string").fillna("").str.strip()
    report = {
        "rows": int(len(dataset)),
        "class_distribution": {str(key): int(value) for key, value in labels.value_counts().items()},
        "provider_distribution": {},
        "duplicate_canonical_urls": [],
        "conflicting_canonical_urls": [],
        "unreviewed_rows": [],
    }
    if "provider" in dataset:
        providers = dataset["provider"].astype("string").fillna("").str.strip()
        report["provider_distribution"] = {
            str(label): sorted(set(providers[labels == label]) - {""})
            for label in sorted(set(labels) - {""})
        }
    if "source_url" in dataset or "url" in dataset:
        source_column = "source_url" if "source_url" in dataset else "url"
        canonical = dataset[source_column].map(canonical_source_url)
        for key in sorted(set(canonical) - {""}):
            indexes = canonical[canonical == key].index.tolist()
            if len(indexes) > 1:
                row_labels = sorted(set(labels.loc[indexes]))
                item = {"canonical_url": key, "rows": [int(i) for i in indexes], "labels": row_labels}
                report["duplicate_canonical_urls"].append(item)
                if len(row_labels) > 1:
                    report["conflicting_canonical_urls"].append(item)
    if "reviewer_id" not in dataset or "reviewed_at_utc" not in dataset:
        report["unreviewed_rows"] = [int(i) for i in dataset.index]
    else:
        for index, row in dataset.iterrows():
            reviewer_value = row.get("reviewer_id")
            reviewed_value = row.get("reviewed_at_utc")
            reviewer = "" if pd.isna(reviewer_value) else str(reviewer_value).strip()
            reviewed_at = "" if pd.isna(reviewed_value) else str(reviewed_value).strip()
            try:
                parsed_reviewed_at = datetime.fromisoformat(reviewed_at.replace("Z", "+00:00"))
                valid_date = bool(reviewed_at) and parsed_reviewed_at.tzinfo is not None
            except ValueError:
                valid_date = False
            if not reviewer or not valid_date:
                report["unreviewed_rows"].append(int(index))
    return report


def validate_dataset(dataset, dataset_type="demo"):
    """Validate a frame, keeping unreviewed rows out of every model dataset."""
    if dataset_type not in DATASETS:
        raise ValueError("dataset_type must be 'demo' or 'real'")
    required = {"text", "label"}
    if not required.issubset(dataset.columns):
        raise ValueError(f"Missing required columns: {sorted(required - set(dataset.columns))}")
    data = dataset.copy()
    for column in ("text", "label"):
        if data[column].isna().any() or data[column].astype(str).str.strip().eq("").any():
            raise ValueError(f"Dataset contains missing or blank {column} values")
    labels = data["label"].astype(str).str.strip()
    if labels.eq("needs_review").any():
        raise ValueError("needs_review rows cannot be used as training labels")
    invalid = sorted(set(labels) - SUPPORTED_LABELS)
    if invalid:
        raise ValueError(f"Invalid labels: {invalid}")
    keys = data["text"].map(normalize_text)
    if keys.duplicated().any():
        duplicate_rows = data.loc[keys.duplicated(keep=False), "text"].tolist()
        raise ValueError(f"Duplicate text examples must be reviewed before training: {duplicate_rows}")
    data["text"] = data["text"].astype(str).str.strip()
    data["label"] = labels
    if dataset_type == "real":
        provenance = {"record_id", "provider", "source_url", "reviewer_id", "reviewed_at_utc"}
        missing = provenance - set(data.columns)
        if missing:
            raise ValueError(f"Real dataset missing provenance/review columns: {sorted(missing)}")
        for column in provenance:
            if data[column].isna().any() or data[column].astype(str).str.strip().eq("").any():
                raise ValueError(f"Real dataset contains unreviewed or missing provenance values in {column}")
        invalid_urls = [int(index) for index, value in data["source_url"].items()
                        if not canonical_source_url(value)]
        if invalid_urls:
            raise ValueError(f"Real dataset contains invalid source URLs at rows: {invalid_urls}")
        integrity = dataset_integrity_report(data)
        if integrity["conflicting_canonical_urls"]:
            raise ValueError("Real dataset contains conflicting labels for canonical source URLs: "
                             f"{integrity['conflicting_canonical_urls']}")
        if integrity["duplicate_canonical_urls"]:
            raise ValueError("Real dataset contains duplicate canonical source URLs: "
                             f"{integrity['duplicate_canonical_urls']}")
        if integrity["unreviewed_rows"]:
            raise ValueError(f"Real dataset contains unreviewed rows: {integrity['unreviewed_rows']}")
        for index, reviewed_at in data["reviewed_at_utc"].items():
            try:
                datetime.fromisoformat(str(reviewed_at).strip().replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"Invalid reviewed_at_utc at row {index}") from exc
    return data


def build_pipeline(classifier=None):
    """Build TF-IDF and classifier together so folds never share vocabulary."""
    estimator = classifier or LogisticRegression(max_iter=1500, class_weight="balanced", random_state=42)
    return Pipeline([
        ("tfidf", TfidfVectorizer(lowercase=True, stop_words="english", ngram_range=(1, 2),
                                   min_df=1, max_features=50000)),
        ("classifier", estimator),
    ])


def train_classifier(dataset_type, *, dataset=None, data_path=None, output_dir=None,
                     min_real_per_class=5, min_real_rows=30):
    """Train an explicitly selected dataset; refuse undersized real data."""
    if dataset_type not in DATASETS:
        raise ValueError("dataset_type must be 'demo' or 'real'")
    selected_path = Path(data_path) if data_path else DATASETS[dataset_type]
    if dataset is None:
        if not selected_path.exists():
            if dataset_type == "real":
                raise FileNotFoundError(
                    f"Real labelled dataset not found: {selected_path}. Run 07_export_labeling_data.py, "
                    "manually edit labeling_queue.csv, then run 08_import_labeled_data.py. "
                    "No synthetic-data fallback is used."
                )
            raise FileNotFoundError(f"Selected demo dataset not found: {selected_path}")
        try:
            dataset = pd.read_csv(selected_path)
        except pd.errors.EmptyDataError as exc:
            raise ValueError(
                "Real dataset file has no CSV headers or rows. Manually label queue rows and import them; "
                "no synthetic-data fallback is used."
            ) from exc
    if dataset_type == "real" and dataset.empty:
        raise ValueError(
            "Real labelled dataset contains zero approved examples (header only). "
            "Manually label eligible rows in labeling_queue.csv, then run 08_import_labeled_data.py. "
            "No synthetic-data fallback is used."
        )

    data = validate_dataset(dataset, dataset_type)
    counts = data["label"].value_counts()
    if dataset_type == "real":
        class_counts = {label: int(counts.get(label, 0)) for label in sorted(SUPPORTED_LABELS)}
        providers_per_class = data.assign(
            _provider=data["provider"].astype("string").str.strip()
        ).groupby("label")["_provider"].nunique()
        provider_counts = {label: int(providers_per_class.get(label, 0))
                           for label in sorted(SUPPORTED_LABELS)}
        insufficient = {label: count for label, count in class_counts.items()
                        if count < min_real_per_class}
        low_provider_coverage = {label: count for label, count in provider_counts.items()
                                 if count < 2}
        if len(data) < min_real_rows or insufficient or low_provider_coverage:
            raise ValueError(
                "Real dataset is insufficient for training. Requirements: at least "
                f"{min_real_per_class} reviewed examples for each supported class, {min_real_rows} "
                "reviewed examples total, and at least two distinct providers for each class. "
                f"Current rows={len(data)}; class_counts={class_counts}; "
                f"provider_counts={provider_counts}."
            )
    elif data["label"].nunique() < 2:
        raise ValueError("At least two distinct labels are needed to demonstrate training")

    from ml.src.evaluation import evaluate_dataset
    evaluation = evaluate_dataset(data, dataset_type)
    if dataset_type == "real" and not evaluation["scores"]:
        raise ValueError("Real data has no valid provider-separated evaluation split; training withheld")

    model = build_pipeline()
    model.fit(data["text"], data["label"])
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    directory = Path(output_dir) if output_dir else ROOT / "ml" / "models"
    directory.mkdir(parents=True, exist_ok=True)
    model_path = directory / f"page_classifier_{dataset_type}_{stamp}.joblib"
    metadata_path = model_path.with_suffix(".metadata.json")
    if model_path.exists() or metadata_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing model artifact: {model_path}")
    fingerprint = hashlib.sha256(data.to_csv(index=False).encode("utf-8")).hexdigest()
    metadata = {
        "artifact_version": ARTIFACT_VERSION,
        "model_version": f"phase8-{dataset_type}-{stamp}",
        "dataset_type": dataset_type,
        "dataset_kind": "synthetic demonstration" if dataset_type == "demo" else "manually reviewed real data",
        "dataset_version": f"sha256:{fingerprint}",
        "dataset_size": int(len(data)),
        "class_names": sorted(counts.index.tolist()),
        "class_distribution": {str(key): int(value) for key, value in counts.items()},
        "model_type": "LogisticRegression(class_weight=balanced) + TF-IDF",
        "training_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "scikit_learn_version": sklearn.__version__,
        "evaluation": {"status": "computed" if evaluation["scores"] else "insufficient_data",
                       "method": evaluation["grouping"], "scores": evaluation["scores"],
                       "warnings": evaluation["warnings"]},
        "production_ready": False,
        "source_dataset": str(selected_path),
    }
    with model_path.open("xb") as handle:
        joblib.dump(model, handle)
    try:
        with metadata_path.open("x", encoding="utf-8") as handle:
            json.dump(metadata, handle, indent=2)
    except Exception:
        model_path.unlink(missing_ok=True)
        raise
    return model_path, metadata
def load_model(model_path):
    """Load a compatible artifact; infer demo-only metadata for the known legacy model."""
    model_path = Path(model_path)
    metadata_path = model_path.with_suffix(".metadata.json")
    if not model_path.is_file():
        raise FileNotFoundError(f"Model artifact not found: {model_path}")
    legacy_without_sidecar = not metadata_path.is_file()
    metadata = json.loads(metadata_path.read_text(encoding="utf-8")) if not legacy_without_sidecar else {}
    if not legacy_without_sidecar:
        if metadata.get("artifact_version") != ARTIFACT_VERSION:
            raise ValueError("Unsupported model artifact version")
        if metadata.get("dataset_type") not in DATASETS:
            raise ValueError("Model metadata has an unsupported dataset type")
    model = joblib.load(model_path)
    if not isinstance(model, Pipeline) or [name for name, _ in model.steps] != ["tfidf", "classifier"]:
        raise ValueError("Incompatible model pipeline; expected TF-IDF and classifier steps")
    classes = set(map(str, getattr(model, "classes_", [])))
    if not classes or not classes.issubset(SUPPORTED_LABELS):
        raise ValueError("Model has missing or unsupported class names")
    if legacy_without_sidecar:
        metadata = {"artifact_version": 0, "model_version": "legacy-unversioned-demo",
                    "dataset_type": "demo", "class_names": sorted(classes),
                    "model_type": "legacy pipeline; metadata inferred",
                    "production_ready": False, "metadata_inferred": True}
    elif classes != set(metadata.get("class_names", [])):
        raise ValueError("Model classes do not match the metadata sidecar")
    return model, metadata
def predict_pages(model, pages, metadata=None):
    """Return predictions and optional class scores; scores are not calibrated confidence."""
    if isinstance(pages, str):
        pages = [pages]
    if not isinstance(pages, (list, tuple)) or not pages:
        raise ValueError("Provide at least one non-empty page string")
    if any(not isinstance(page, str) or not page.strip() for page in pages):
        raise ValueError("Every page input must be a non-empty string")
    predictions = model.predict(list(pages))
    output = []
    probabilities_supported = hasattr(model, "predict_proba")
    for index, (page, prediction) in enumerate(zip(pages, predictions)):
        probabilities = None
        if probabilities_supported:
            probabilities = {str(label): float(score) for label, score in
                             zip(model.classes_, model.predict_proba([page])[0])}
        uncertain = True if not probabilities else max(probabilities.values()) < 0.50
        output.append({
            "text": page,
            "predicted_category": str(prediction),
            "class_probabilities": probabilities,
            "uncertain": bool(uncertain),
            "manual_review_recommended": bool(uncertain),
            "score_note": "Scores are model outputs, not necessarily calibrated confidence." if probabilities else "No probabilities are available; treat the prediction as uncertain.",
            "model_metadata": metadata or {},
            "advisory_only": True,
        })
    return output














