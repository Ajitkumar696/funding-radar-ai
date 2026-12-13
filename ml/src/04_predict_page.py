"""Predict page categories with a compatible saved model (advisory only)."""
import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))
import json
from pathlib import Path

from ml.src.page_classifier import load_model, predict_pages


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True, help="Model artifact .joblib path")
    parser.add_argument("--text", nargs="+", required=True, help="One or more page text inputs")
    args = parser.parse_args()
    model, metadata = load_model(args.model)
    if metadata.get("dataset_type") == "demo":
        print("WARNING: Model was trained on synthetic demo data; output is illustrative only.")
    for result in predict_pages(model, args.text, metadata):
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

