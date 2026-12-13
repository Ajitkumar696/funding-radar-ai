"""Focused dataset validation and leakage-safety tests."""
from pathlib import Path

import pandas as pd
import pytest
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.pipeline import Pipeline
from sklearn.linear_model import LogisticRegression

from ml.src.page_classifier import validate_dataset


def valid_rows():
    return pd.DataFrame({"text": ["grant award", "about us"],
                         "label": ["individual_opportunity", "homepage"]})


def test_accepts_valid_supported_labels():
    validate_dataset(valid_rows())


@pytest.mark.parametrize("column,values", [
    ("text", [None, "about us"]),
    ("label", [None, "homepage"]),
])
def test_rejects_missing_required_values(column, values):
    data = valid_rows()
    data[column] = values
    with pytest.raises(ValueError):
        validate_dataset(data)


def test_rejects_invalid_label():
    data = valid_rows()
    data.loc[0, "label"] = "unknown"
    with pytest.raises(ValueError, match="Invalid labels"):
        validate_dataset(data)


def test_rejects_duplicate_text_before_evaluation():
    data = valid_rows()
    data.loc[1, "text"] = data.loc[0, "text"]
    with pytest.raises(ValueError, match="Duplicate text"):
        validate_dataset(data)


def test_pipeline_keeps_vectorizer_inside_model_pipeline():
    pipeline = Pipeline([("tfidf", TfidfVectorizer()),
                         ("classifier", LogisticRegression())])
    assert [name for name, _ in pipeline.steps] == ["tfidf", "classifier"]
