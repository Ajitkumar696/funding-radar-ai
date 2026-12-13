"""Leakage-aware model evaluation with provider grouping when it is supportable."""
from collections import Counter

import numpy as np
from sklearn.metrics import (accuracy_score, classification_report, confusion_matrix,
                             f1_score, precision_score, recall_score)
from sklearn.model_selection import (StratifiedKFold, StratifiedGroupKFold,
                                     cross_val_predict, cross_validate)
from sklearn.naive_bayes import MultinomialNB
from sklearn.svm import LinearSVC
from sklearn.metrics import make_scorer

from ml.src.page_classifier import (SUPPORTED_LABELS, build_pipeline,
                                    dataset_integrity_report, validate_dataset)
from ml.src.similarity import compare_records


def evaluate_dataset(dataset, dataset_type="demo", *, max_folds=5, near_duplicate_threshold=0.94):
    """Compare baselines; return warnings instead of forcing invalid evaluation."""
    data = validate_dataset(dataset, dataset_type)
    counts = data["label"].value_counts()
    labels = sorted(counts.index)
    integrity = dataset_integrity_report(data)
    result = {
        "dataset_type": dataset_type,
        "dataset_size": int(len(data)),
        "class_distribution": {str(key): int(value) for key, value in counts.items()},
        "provider_distribution": {
            label: {"provider_count": len(providers), "providers": providers}
            for label, providers in integrity["provider_distribution"].items()
        },
        "duplicate_canonical_urls": integrity["duplicate_canonical_urls"],
        "conflicting_canonical_urls": integrity["conflicting_canonical_urls"],
        "unreviewed_rows": integrity["unreviewed_rows"],
        "supported_classes_missing": sorted(SUPPORTED_LABELS - set(labels)),
        "scores": {},
        "warnings": [],
        "grouping": "stratified row folds",
    }
    if dataset_type == "demo":
        result["warnings"].append("Synthetic-data metrics are demonstrations, not real-world performance evidence.")
    if len(data) < 30 or int(counts.min()) < 5:
        result["warnings"].append("Dataset is small; fold metrics are exploratory and unstable.")
    records = data.to_dict("records")
    near_pairs = compare_records(records, possible_threshold=near_duplicate_threshold,
                                 strong_threshold=near_duplicate_threshold)
    if near_pairs:
        result["warnings"].append(
            f"Found {len(near_pairs)} duplicate or potential near-duplicate pairs; "
            "inspect before trusting scores."
        )
        result["near_duplicate_pairs"] = near_pairs
    groups = None
    if "provider" in data and data["provider"].astype("string").fillna("").str.strip().ne("").any():
        provider_values = data["provider"].astype("string").fillna("").str.strip()
        groups_per_class = data.assign(_provider=provider_values).groupby("label")["_provider"].nunique()
        group_folds = min(max_folds, int(groups_per_class.min()))
        if group_folds >= 2:
            groups = provider_values
            cv = StratifiedGroupKFold(n_splits=group_folds, shuffle=True, random_state=42)
            result["grouping"] = f"{group_folds}-fold StratifiedGroupKFold by provider"
        else:
            result["warnings"].append("Provider-grouped evaluation unavailable: a class appears under fewer than two providers.")
            return result
    else:
        folds = min(max_folds, int(counts.min()))
        if folds < 2:
            result["warnings"].append("Too few examples per class for stratified cross-validation; no metrics computed.")
            return result
        cv = StratifiedKFold(n_splits=folds, shuffle=True, random_state=42)
        result["grouping"] = f"{folds}-fold stratified cross-validation"

    scorers = {
        "accuracy": "accuracy",
        "macro_precision": make_scorer(precision_score, labels=labels, average="macro", zero_division=0),
        "macro_recall": make_scorer(recall_score, labels=labels, average="macro", zero_division=0),
        "macro_f1": make_scorer(f1_score, labels=labels, average="macro", zero_division=0),
    }
    models = {
        "Logistic Regression": build_pipeline(),
        "Multinomial Naive Bayes": build_pipeline(MultinomialNB()),
        "Linear SVM": build_pipeline(LinearSVC(class_weight="balanced", random_state=42)),
    }
    for name, pipeline in models.items():
        scores = cross_validate(pipeline, data["text"], data["label"], groups=groups,
                                cv=cv, scoring=scorers, error_score="raise")
        predictions = cross_val_predict(pipeline, data["text"], data["label"], groups=groups, cv=cv)
        result["scores"][name] = {
            metric: {"mean": float(np.mean(scores[f"test_{metric}"])),
                     "std": float(np.std(scores[f"test_{metric}"]))}
            for metric in scorers
        }
        result["scores"][name]["per_class"] = classification_report(
            data["label"], predictions, labels=labels, output_dict=True, zero_division=0)
        result["scores"][name]["confusion_matrix"] = confusion_matrix(
            data["label"], predictions, labels=labels).tolist()
        result["scores"][name]["label_order"] = labels
        result["scores"][name]["prediction_distribution"] = {
            str(k): int(v) for k, v in Counter(predictions).items()
        }
        result["scores"][name]["unsupported_prediction_count"] = int(
            sum(str(item) not in SUPPORTED_LABELS for item in predictions))
        if hasattr(pipeline, "predict_proba"):
            fold_probabilities = cross_val_predict(
                pipeline, data["text"], data["label"], groups=groups,
                cv=cv, method="predict_proba")
            result["scores"][name]["uncertain_case_count"] = int(
                np.sum(np.max(fold_probabilities, axis=1) < 0.50))
            result["scores"][name]["uncertainty_method"] = (
                "max class score below 0.50; model scores are not calibrated confidence")
        else:
            result["scores"][name]["uncertain_case_count"] = None
            result["scores"][name]["uncertainty_method"] = (
                "no predict_proba; require review of predictions")
    return result





