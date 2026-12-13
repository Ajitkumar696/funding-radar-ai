"""Train an explicitly chosen demo or real dataset through the reusable ML module."""
import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from ml.src.page_classifier import train_classifier


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=("demo", "real"), required=True,
                        help="demo is synthetic; real is manually reviewed")
    args = parser.parse_args()
    try:
        model_path, metadata = train_classifier(args.dataset)
    except (FileNotFoundError, ValueError) as exc:
        parser.error(f"Training not started: {exc}")
    print(f"Training source: {metadata['dataset_kind']}")
    print(f"Examples: {metadata['dataset_size']}; classes: {metadata['class_names']}")
    print("Model:", model_path)
    print("Metadata:", model_path.with_suffix(".metadata.json"))
    print("The saved model is advisory and not production-ready.")


if __name__ == "__main__":
    main()
