"""Print out-of-fold metrics for an explicitly selected dataset."""
import argparse
import json
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd
from ml.src.evaluation import evaluate_dataset
from ml.src.page_classifier import DATASETS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=DATASETS, required=True)
    args = parser.parse_args()
    data_path = DATASETS[args.dataset]
    if not data_path.exists():
        raise FileNotFoundError(f"Selected dataset is absent: {data_path}")
    result = evaluate_dataset(pd.read_csv(data_path), args.dataset)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.dataset == "demo":
        print("WARNING: Synthetic-data metrics are not real-world performance evidence.")
    if not result["scores"]:
        print("No performance metrics were computed because the dataset is too small for a valid split.")


if __name__ == "__main__":
    main()
