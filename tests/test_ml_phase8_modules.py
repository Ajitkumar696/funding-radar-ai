"""Phase 8 reusable ML module tests; all fixtures are synthetic and local."""
import csv
import hashlib
import json
import sqlite3
from datetime import date

import pandas as pd
import pytest

from ml.src import feedback, lifecycle, page_classifier, relevance, shadow_mode, similarity
from ml.src.evaluation import evaluate_dataset


DEMO = pd.DataFrame({
    "text": ["Research grant for laboratories apply by July.",
             "Organization homepage and mission information.",
             "Individual award applications close next month.",
             "About our organization and public programs."],
    "label": ["individual_opportunity", "homepage",
              "individual_opportunity", "homepage"],
})


def test_classifier_validates_needs_review_duplicate_and_real_provenance():
    needs_review = DEMO.copy()
    needs_review.loc[0, "label"] = "needs_review"
    with pytest.raises(ValueError, match="needs_review"):
        page_classifier.validate_dataset(needs_review)
    duplicate = pd.concat([DEMO, DEMO.iloc[[0]]], ignore_index=True)
    with pytest.raises(ValueError, match="Duplicate text"):
        page_classifier.validate_dataset(duplicate)
    real = DEMO.assign(provider="provider-a", record_id=["1", "2", "3", "4"],
                       source_url=[f"https://provider.test/{i}" for i in range(4)],
                       reviewer_id="reviewer-1", reviewed_at_utc="2026-12-10T08:00:00+00:00")
    assert len(page_classifier.validate_dataset(real, "real")) == 4
    with pytest.raises(ValueError, match="provenance"):
        page_classifier.validate_dataset(DEMO, "real")


def test_real_training_is_blocked_when_dataset_is_too_small(tmp_path):
    data = DEMO.assign(provider="provider-a", record_id=["1", "2", "3", "4"],
                       source_url=[f"https://provider.test/{i}" for i in range(4)],
                       reviewer_id="reviewer-1", reviewed_at_utc="2026-12-10T08:00:00+00:00")
    with pytest.raises(ValueError, match="insufficient"):
        page_classifier.train_classifier("real", dataset=data, output_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_real_training_missing_dataset_never_falls_back_to_demo(tmp_path):
    missing = tmp_path / "missing_real.csv"
    with pytest.raises(FileNotFoundError, match="No synthetic-data fallback") as error:
        page_classifier.train_classifier("real", data_path=missing, output_dir=tmp_path)
    assert "manually edit labeling_queue.csv" in str(error.value)
    assert list(tmp_path.iterdir()) == []


def test_real_training_empty_dataset_explains_manual_labels(tmp_path):
    empty = tmp_path / "funding_pages_real.csv"
    empty.write_text("text,label,record_id,provider,source_url\n", encoding="utf-8")
    with pytest.raises(ValueError, match="zero approved examples") as error:
        page_classifier.train_classifier("real", data_path=empty, output_dir=tmp_path / "models")
    assert "Manually label" in str(error.value)
    assert not (tmp_path / "models").exists()


def test_real_training_reports_all_class_and_provider_counts(tmp_path):
    data = DEMO.assign(provider="provider-a", record_id=["1", "2", "3", "4"],
                       source_url=[f"https://provider.test/{i}" for i in range(4)],
                       reviewer_id="reviewer-1", reviewed_at_utc="2026-12-10T08:00:00+00:00")
    with pytest.raises(ValueError, match="class_counts") as error:
        page_classifier.train_classifier("real", dataset=data, output_dir=tmp_path)
    message = str(error.value)
    assert "provider_counts" in message
    assert "two distinct providers" in message
    assert all(label in message for label in page_classifier.SUPPORTED_LABELS)
    assert list(tmp_path.iterdir()) == []


def test_real_training_rejects_blank_and_needs_review_rows(tmp_path):
    for label in ("", "needs_review"):
        data = DEMO.assign(provider="provider-a", record_id=["1", "2", "3", "4"],
                           source_url=[f"https://provider.test/{i}" for i in range(4)],
                           reviewer_id="reviewer-1", reviewed_at_utc="2026-12-10T08:00:00+00:00")
        data.loc[0, "label"] = label
        with pytest.raises(ValueError):
            page_classifier.train_classifier("real", dataset=data, output_dir=tmp_path / (label or "blank"))


def test_train_load_predict_and_compatibility(tmp_path):
    model_path, metadata = page_classifier.train_classifier("demo", dataset=DEMO, output_dir=tmp_path)
    model, loaded_metadata = page_classifier.load_model(model_path)
    prediction = page_classifier.predict_pages(model, "Research funding grant", loaded_metadata)[0]
    assert metadata["dataset_type"] == "demo"
    assert prediction["predicted_category"] in page_classifier.SUPPORTED_LABELS
    assert set(prediction["class_probabilities"]) == set(model.classes_)
    assert prediction["advisory_only"]
    with pytest.raises(ValueError, match="non-empty"):
        page_classifier.predict_pages(model, [""])
    sidecar = model_path.with_suffix(".metadata.json")
    altered = json.loads(sidecar.read_text(encoding="utf-8"))
    altered["class_names"] = ["irrelevant"]
    sidecar.write_text(json.dumps(altered), encoding="utf-8")
    with pytest.raises(ValueError, match="do not match"):
        page_classifier.load_model(model_path)


def test_legacy_demo_artifact_remains_loadable_when_present():
    legacy = page_classifier.ROOT / "ml" / "models" / "page_classifier_demo.joblib"
    if legacy.exists():
        _, metadata = page_classifier.load_model(legacy)
        assert metadata["dataset_type"] == "demo"
        assert metadata["metadata_inferred"]


def test_model_evaluation_uses_pipelines_and_reports_demo_warning():
    results = evaluate_dataset(DEMO, "demo", max_folds=2)
    assert results["scores"]
    assert "Synthetic-data metrics" in results["warnings"][0]
    assert all("confusion_matrix" in row for row in results["scores"].values())
    assert all("prediction_distribution" in row for row in results["scores"].values())


def test_model_evaluation_reports_exact_source_duplicates_and_conflicting_labels():
    data = pd.DataFrame({
        "text": ["Grant call with unique details A", "Grant call with unique details B",
                 "Organization homepage A", "Organization homepage B"],
        "label": ["individual_opportunity", "programme_page", "homepage", "homepage"],
        "source_url": ["https://agency.test/shared", "https://agency.test/shared",
                       "https://agency.test/home-a", "https://agency.test/home-b"],
    })
    result = evaluate_dataset(data, "demo", max_folds=2)
    pairs = result["near_duplicate_pairs"]
    assert any(pair["match_type"] == "exact_duplicate" for pair in pairs)
    assert any("duplicate or potential near-duplicate" in warning for warning in result["warnings"])


def test_model_evaluation_withholds_scores_without_provider_separation():
    data = DEMO.assign(provider="single-provider", record_id=["1", "2", "3", "4"],
                       source_url=[f"https://source.test/{i}" for i in range(4)],
                       reviewer_id="reviewer-1", reviewed_at_utc="2026-12-10T08:00:00+00:00")
    result = evaluate_dataset(data, "real", max_folds=2)
    assert result["scores"] == {}
    assert any("fewer than two providers" in warning for warning in result["warnings"])


def test_real_dataset_integrity_reports_and_rejects_conflicting_canonical_urls():
    data = DEMO.assign(provider="provider-a", record_id=["1", "2", "3", "4"],
                       source_url=["https://provider.test/call?utm_source=x",
                                   "https://provider.test/call", "https://provider.test/3",
                                   "https://provider.test/4"],
                       reviewer_id="reviewer-1", reviewed_at_utc="2026-12-10T08:00:00+00:00")
    report = page_classifier.dataset_integrity_report(data)
    assert len(report["duplicate_canonical_urls"]) == 1
    assert report["conflicting_canonical_urls"]
    assert report["class_distribution"]["homepage"] == 2
    assert report["provider_distribution"]["homepage"] == ["provider-a"]
    with pytest.raises(ValueError, match="conflicting labels for canonical source URLs"):
        page_classifier.validate_dataset(data, "real")


def test_real_dataset_quarantines_missing_review_provenance():
    data = DEMO.assign(provider="provider-a", record_id=["1", "2", "3", "4"],
                       source_url=[f"https://provider.test/{i}" for i in range(4)],
                       reviewer_id="", reviewed_at_utc="")
    report = page_classifier.dataset_integrity_report(data)
    assert report["unreviewed_rows"] == [0, 1, 2, 3]
    with pytest.raises(ValueError, match="unreviewed or missing provenance"):
        page_classifier.validate_dataset(data, "real")
    data["reviewer_id"] = "reviewer-1"
    data["reviewed_at_utc"] = "2026-12-10T08:00:00+00:00"
    data.loc[0, "reviewer_id"] = pd.NA
    assert page_classifier.dataset_integrity_report(data)["unreviewed_rows"] == [0]


def test_checked_in_real_dataset_integrity_is_reported_and_training_quarantined():
    data = pd.read_csv(page_classifier.DATASETS["real"])
    report = page_classifier.dataset_integrity_report(data)
    assert report["rows"] == 9
    assert report["class_distribution"] == {
        "programme_page": 4, "individual_opportunity": 3, "homepage": 1, "listing_page": 1}
    assert len(report["unreviewed_rows"]) == 9
    assert len(report["conflicting_canonical_urls"]) == 1
    with pytest.raises(ValueError, match="review columns"):
        page_classifier.validate_dataset(data, "real")


def test_relevance_is_explainable_and_explicitly_rule_based():
    scored = relevance.score_relevance(title="Research grant call", text="Startups may apply by July",
                                       provider="Test provider", deadline="2027-07-01")
    assert scored["method"] == "rule_based_baseline"
    assert scored["trained_model"] is False
    assert scored["signals"]
    assert scored["not_proof_of_genuine_funding"] is True
    empty = relevance.score_relevance()
    assert empty["score"] == 0
    assert empty["manual_review_recommended"]


def test_similarity_flags_exact_and_possible_pairs_without_merging():
    pairs = similarity.compare_records([
        {"record_id": "a", "title": "Research innovation grant", "description": "Startups apply for research funding", "source_url": "https://agency.test/call"},
        {"record_id": "b", "title": "Research innovation grant", "description": "Startups apply for research funding", "source_url": "https://agency.test/call?utm_source=mail"},
        {"record_id": "c", "title": "Research grant for innovation", "description": "Startups can apply for research funding", "source_url": "https://other.test/call"},
    ], possible_threshold=0.50, strong_threshold=0.90)
    assert pairs[0]["match_type"] == "exact_duplicate"
    assert all(row["automatic_merge"] is False for row in pairs)
    assert any(row["match_type"] in {"possible_duplicate", "strong_text_similarity"} for row in pairs)
    with pytest.raises(ValueError, match="Thresholds"):
        similarity.compare_records([], possible_threshold=0.9, strong_threshold=0.8)


def test_lifecycle_requires_fresh_evidence_and_parses_deadline_changes():
    today = date(2027, 1, 1)
    old = {"status": "open", "status_evidence": "Applications are now open", "evidence_at": "2027-01-01T10:00:00+00:00",
           "deadline": "2027-01-20"}
    current = {"status": "closed", "status_evidence": "Applications are now closed",
               "evidence_at": "2027-01-01T11:00:00+00:00", "deadline": "2027-02-01",
               "date_evidence": "Deadline extended to 1 February 2027"}
    events = lifecycle.analyze_transition(old, current, today=today)
    kinds = {event["change_type"] for event in events}
    assert {"opportunity_closed", "deadline_extended"}.issubset(kinds)
    assert all(event["notification_authorized"] is False for event in events)
    stale = lifecycle.analyze_transition({}, {"status": "open", "status_evidence": "Applications are open"}, today=today)
    assert stale[0]["change_type"] == "uncertain_change"
    assert lifecycle.parse_date("not a date") is None


def test_history_reader_is_read_only_and_summarizes_events(tmp_path):
    db = tmp_path / "history.sqlite"
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE opportunities(id INTEGER PRIMARY KEY,title TEXT,official_source_url TEXT); CREATE TABLE opportunity_events(id INTEGER PRIMARY KEY,opportunity_id INTEGER,event_type TEXT,old_value TEXT,new_value TEXT,evidence TEXT,detected_at TEXT); INSERT INTO opportunities VALUES(1,'Call','https://agency.test/call'); INSERT INTO opportunity_events VALUES(1,1,'deadline_changed','2027-01-01','2027-02-01','Deadline extension notice','2027-01-02T00:00:00Z');")
    con.commit(); con.close()
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    history = lifecycle.read_event_history(db)
    summary = lifecycle.summarize_history(history)
    assert summary[0]["lifecycle_assessment"] == "deadline_changed"
    assert summary[0]["evidence_present"]
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_feedback_keeps_original_prediction_and_exports_only_approved_labels(tmp_path):
    log = tmp_path / "feedback.csv"
    row = feedback.record_feedback(record_id="42", source_url="https://source.test/42",
                                  input_text="Reviewed page text", prediction_type="page_classification",
                                  original_prediction={"label": "homepage"}, original_score=0.52,
                                  reviewer_decision="individual_opportunity", model_version="phase8-test", provider="Test Provider",
                                  reviewer_notes="Human checked", path=log,
                                  reviewed_at="2027-01-01T00:00:00+00:00")
    feedback.record_feedback(record_id="43", source_url="https://source.test/43",
                             input_text="Pending", prediction_type="page_classification",
                             original_prediction="homepage", reviewer_decision="needs_review",
                             model_version="phase8-test", provider="Test Provider", path=log)
    assert json.loads(row["original_prediction"]) == {"label": "homepage"}
    output = tmp_path / "approved-feedback.csv"
    assert feedback.export_approved_page_feedback(log, output) == 1
    with output.open(encoding="utf-8", newline="") as handle:
        approved = list(csv.DictReader(handle))
    assert approved[0]["label"] == "individual_opportunity"
    assert approved[0]["record_id"] == "42"
    with pytest.raises(FileExistsError):
        feedback.export_approved_page_feedback(log, output)


def test_shadow_advisory_is_disabled_by_default_and_never_authorizes_actions():
    candidate = {"title": "Research grant", "official_source_url": "https://agency.test/call",
                 "source_text": "Startups can apply for this funding call."}
    assert shadow_mode.log_candidate_advisory(candidate, environ={}) is None
    result = shadow_mode.assess_candidate(candidate)
    assert result["mode"] == "shadow_advisory"
    assert result["writes_database"] is False
    assert result["sends_notifications"] is False
    assert result["changes_production_decision"] is False
    active = shadow_mode.log_candidate_advisory(candidate, environ={"FUNDING_RADAR_ML_SHADOW": "true"})
    assert active["relevance"]["method"] == "rule_based_baseline"







def test_lifecycle_new_call_requires_explicit_fresh_evidence():
    now = {"source_url": "https://agency.test/call", "page_classification": "individual_opportunity",
           "evidence": "New grant call: applications are invited", "evidence_at": "2027-01-01T10:00:00+00:00"}
    event = lifecycle.analyze_transition({}, now, today=date(2027, 1, 1))[0]
    assert event["change_type"] == "new_funding_call"
    ungrounded = lifecycle.analyze_transition({}, {"source_url": now["source_url"],
        "page_classification": "individual_opportunity", "evidence": "Grant call"}, today=date(2027, 1, 1))[0]
    assert ungrounded["change_type"] == "uncertain_change"


def test_feedback_conflicting_review_exports_are_rejected(tmp_path):
    log, export = tmp_path / "feedback.csv", tmp_path / "approved.csv"
    common = dict(record_id="7", source_url="https://agency.test/7", provider="Provider",
                  input_text="Same reviewed page", prediction_type="page_classification",
                  original_prediction="homepage", model_version="m1", path=log)
    feedback.record_feedback(**common, reviewer_decision="homepage")
    feedback.record_feedback(**common, reviewer_decision="individual_opportunity")
    with pytest.raises(ValueError, match="Conflicting duplicate"):
        feedback.export_approved_page_feedback(log, export)
    assert not export.exists()


def test_similarity_handles_empty_text_records_safely():
    assert similarity.compare_records([]) == []
    assert similarity.compare_records([{"record_id": "a"}, {"record_id": "b"}]) == []


def test_lifecycle_malformed_description_becomes_reviewable_uncertainty():
    result = lifecycle.analyze_transition(
        {"description": "!!!"},
        {"description": "???", "description_evidence": "Changed source page"},
        today=date(2027, 1, 1),
    )
    assert result[0]["change_type"] == "uncertain_change"
