import sqlite3

from radar_patch import migrate
from ml.src import runtime


class FakeModel:
    classes_ = ["individual_opportunity", "listing_page"]

    def predict(self, pages):
        return ["individual_opportunity" for _ in pages]

    def predict_proba(self, pages):
        return [[0.85, 0.15] for _ in pages]


def test_load_runtime_loads_model_once_when_enabled(monkeypatch):
    calls = []
    model = FakeModel()

    def fake_load(path):
        calls.append(path)
        return model, {
            "model_version": "test-v1",
            "dataset_type": "demo",
            "production_ready": False,
        }

    monkeypatch.setattr(runtime, "load_model", fake_load)

    result = runtime.load_runtime({
        "FUNDING_RADAR_ML_SHADOW": "true"
    })

    assert result["status"] == "loaded"
    assert result["model"] is model
    assert len(calls) == 1


def test_load_runtime_disabled_does_not_load_model(monkeypatch):
    def unexpected_load(_path):
        raise AssertionError("Model must not load when ML is disabled")

    monkeypatch.setattr(runtime, "load_model", unexpected_load)

    assert runtime.load_runtime({}) is None


def test_load_runtime_failure_fails_open(monkeypatch):
    def broken_load(_path):
        raise OSError("model unavailable")

    monkeypatch.setattr(runtime, "load_model", broken_load)

    result = runtime.load_runtime({
        "FUNDING_RADAR_ML_SHADOW": "1"
    })

    assert result["status"] == "unavailable"
    assert result["model"] is None


def test_record_predictions_persists_advisory_rows_without_mutating_candidates(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "runtime.sqlite"

    con = sqlite3.connect(db_path)
    migrate.apply(con)
    con.close()

    monkeypatch.setattr(
        runtime,
        "connect",
        lambda _path: sqlite3.connect(db_path),
    )

    candidates = [
        {
            "title": "Research funding call",
            "source_provider_id": "IN-NAT-TEST",
            "official_source_url": "https://agency.test/call/1",
            "source_text": "Applications are invited for research funding.",
        }
    ]
    original = [dict(item) for item in candidates]

    runtime_state = {
        "model": FakeModel(),
        "metadata": {
            "model_version": "test-v1",
            "dataset_type": "demo",
            "production_ready": False,
        },
    }

    count = runtime.record_predictions(
        db_path,
        candidates,
        "test-run-1",
        runtime_state,
    )

    assert count == 1
    assert candidates == original

    con = sqlite3.connect(db_path)
    row = con.execute(
        """
        SELECT run_id, provider_id, source_url, predicted_category,
               uncertain, manual_review_recommended, production_ready,
               advisory_only
        FROM fr_ml_predictions
        """
    ).fetchone()
    con.close()

    assert row[0] == "test-run-1"
    assert row[1] == "IN-NAT-TEST"
    assert row[2] == "https://agency.test/call/1"
    assert row[3] == "individual_opportunity"
    assert row[4] == 0
    assert row[5] == 0
    assert row[6] == 0
    assert row[7] == 1


def test_record_predictions_does_nothing_without_model(tmp_path):
    assert runtime.record_predictions(
        tmp_path / "unused.sqlite",
        [],
        "test-run-2",
        {"model": None},
    ) == 0
