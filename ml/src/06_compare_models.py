"""Compare classification baselines and optionally write an evaluation report."""
import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))
import json
from pathlib import Path

import pandas as pd

from ml.src.evaluation import evaluate_dataset
from ml.src.page_classifier import DATASETS


def render_markdown(result):
    lines = [
        "# ML page classification evaluation",
        "",
        f"Dataset type: **{result['dataset_type']}**  ",
        f"Rows: **{result['dataset_size']}**  ",
        f"Evaluation split: **{result['grouping']}**",
        "",
        "## Class distribution",
        "",
    ]
    lines.extend(f"- `{label}`: {count}" for label, count in result["class_distribution"].items())
    if result["supported_classes_missing"]:
        lines.extend(["", "Missing supported classes: " + ", ".join(result["supported_classes_missing"])])
    lines.extend(["", "## Warnings", ""])
    lines.extend(f"- {warning}" for warning in result["warnings"])
    lines.extend(["", "## Model metrics", ""])
    if not result["scores"]:
        lines.append("No metrics computed because the dataset does not support a valid split.")
    for name, metrics in result["scores"].items():
        lines.extend([f"### {name}", "", "| Metric | Mean | Fold SD |", "|---|---:|---:|"])
        for metric in ("accuracy", "macro_precision", "macro_recall", "macro_f1"):
            item = metrics[metric]
            lines.append(f"| {metric} | {item['mean']:.3f} | {item['std']:.3f} |")
        lines.extend(["", "Per-class precision/recall/F1:", "", "| Class | Precision | Recall | F1 | Support |", "|---|---:|---:|---:|---:|"])
        for label in metrics["label_order"]:
            score = metrics["per_class"][label]
            lines.append(f"| {label} | {score['precision']:.3f} | {score['recall']:.3f} | {score['f1-score']:.3f} | {int(score['support'])} |")
        lines.extend(["", "Confusion matrix (true rows, predicted columns):", "", "```text", json.dumps(metrics["confusion_matrix"]), "```", ""])
        lines.append("Prediction distribution: " + json.dumps(metrics["prediction_distribution"], sort_keys=True))
        lines.append("Uncertain cases: " + str(metrics["uncertain_case_count"]) + " (" + metrics["uncertainty_method"] + ")")
    lines.extend(["", "Predictions are advisory. Synthetic scores are not real-world evidence; no metric alone establishes model quality or readiness."])
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=DATASETS, required=True)
    parser.add_argument("--report", type=Path, help="Optional Markdown report output")
    args = parser.parse_args()
    if not DATASETS[args.dataset].exists():
        raise FileNotFoundError(f"Selected dataset is absent: {DATASETS[args.dataset]}")
    result = evaluate_dataset(pd.read_csv(DATASETS[args.dataset]), args.dataset)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(render_markdown(result), encoding="utf-8")
        print("Report written to:", args.report)


if __name__ == "__main__":
    main()





