from pathlib import Path
import pandas as pd

# ==========================================
# 1. LOAD DATASET
# ==========================================

# Find the project root directory
PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Locate the CSV dataset
csv_path = PROJECT_ROOT / "ml" / "dataset" / "funding_pages.csv"

# Read CSV file
dataset = pd.read_csv(csv_path)

print("=" * 50)
print("FUNDING RADAR - ML DATASET INSPECTION")
print("=" * 50)

# ==========================================
# 2. DISPLAY FIRST FIVE ROWS
# ==========================================

print("\nFirst five rows:")
print(dataset.head())

# ==========================================
# 3. DATASET SHAPE AND COLUMNS
# ==========================================

print("\nDataset shape:", dataset.shape)

print("\nColumn names:")
print(dataset.columns.tolist())

# ==========================================
# 4. LABEL DISTRIBUTION
# ==========================================

print("\nLabel distribution:")
print(dataset["label"].value_counts())

# ==========================================
# 5. CHECK MISSING VALUES
# ==========================================

print("\nMissing values per column:")
print(dataset.isnull().sum())

# ==========================================
# 6. CHECK DUPLICATE TEXT
# ==========================================

print("\nDuplicate text rows:")
print(dataset["text"].duplicated().sum())

# ==========================================
# 7. CHECK DUPLICATE COMPLETE ROWS
# ==========================================

print("\nDuplicate complete rows:")
print(dataset.duplicated().sum())

# ==========================================
# 8. DISPLAY UNIQUE LABELS
# ==========================================

print("\nUnique labels:")
print(dataset["label"].unique())

# ==========================================
# 9. DATASET SIZE
# ==========================================

print("\nTotal examples:", len(dataset))

print("Number of categories:", dataset["label"].nunique())

print("\nExamples per category:")
print(dataset["label"].value_counts())

# ==========================================
# 10. FINAL SUMMARY
# ==========================================

print("\n" + "=" * 50)
print("DATASET INSPECTION COMPLETED")
print("=" * 50)