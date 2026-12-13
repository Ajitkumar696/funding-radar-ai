from pathlib import Path
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer

# 1. Load dataset
PROJECT_ROOT = Path(__file__).resolve().parents[2]
csv_path = PROJECT_ROOT / "ml" / "dataset" / "funding_pages.csv"

dataset = pd.read_csv(csv_path)

# 2. Separate input and target
X = dataset["text"]
y = dataset["label"]

print("Input features (X):")
print(X.head())

print("\nTarget labels (y):")
print(y.head())

# 3. Convert text into numerical features using TF-IDF
tfidf = TfidfVectorizer(
    lowercase=True,
    stop_words="english"
)

X_tfidf = tfidf.fit_transform(X)

# 4. Inspect the numerical representation
print("\nTF-IDF matrix shape:")
print(X_tfidf.shape)

print("\nWords learned by TF-IDF:")
print(tfidf.get_feature_names_out())

print("\nNumerical representation of first webpage:")
print(X_tfidf[0].toarray())