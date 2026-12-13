# Funding Radar ML Phase 8 implementation and evaluation

## Current status

The reusable ML modules and their tests are implemented in advisory mode. No real labelled dataset exists yet; `funding_pages.csv` remains an 11-row synthetic demonstration set, and all six rows in `labeling_queue.csv` still have blank manual labels. There are no real-data training or evaluation results, and no production-readiness claim is made.

## Files created

- `ml/__init__.py`, `ml/src/__init__.py`: package markers for reusable ML modules.
- `ml/src/page_classifier.py`: dataset validation, explicit dataset selection, TF-IDF pipelines, training, versioned artifacts, compatibility checks, and predictions.
- `ml/src/evaluation.py`: cross-validation, grouped-by-provider evaluation when supported, class metrics, confusion matrices, prediction distribution, and uncertainty counts.
- `ml/src/relevance.py`: interpretable rule-based relevance baseline.
- `ml/src/similarity.py`: exact URL/text checks and TF-IDF cosine candidate pairs; no merge operations.
- `ml/src/lifecycle.py`: evidence-first deterministic snapshot analysis and read-only history reader.
- `ml/src/feedback.py`: append-only reviewer decisions and separate export of approved page labels.
- `ml/src/shadow_mode.py`: optional log-only candidate advisory helper.
- `tests/test_ml_phase8_modules.py`: unit coverage for the new reusable modules.
- `reports/ml_phase8_status.md`, `reports/ml_relevance_evaluation.md`, `reports/ml_duplicate_evaluation.md`, `reports/ml_lifecycle_evaluation.md`: Phase status and evaluation limitations.
- `reports/ml_classification_evaluation.md`: generated synthetic-only model comparison report.

## Files modified

- `ml/src/03_train_classifier.py`: now delegates to the shared classifier and requires `--dataset demo|real`.
- `ml/src/04_predict_page.py`: loads compatible artifacts and predicts caller-supplied text.
- `ml/src/05_evaluate_classifier.py`, `ml/src/06_compare_models.py`: explicit dataset selection and shared leakage-aware evaluation/reporting.
- `ml/src/08_import_labeled_data.py`: strict source URL/provenance validation; skips unreviewed rows and does not create an empty real dataset.
- `main.py`: adds a disabled-by-default environment-gated shadow advisory log call after existing candidate discovery and deduplication. It cannot change candidate eligibility, persistence, verification, extraction, or notifications.
- `ml/README.md`, `ml/dataset/README.md`: commands, data separation, reviewer workflow, safety boundaries.

The Phase 8.1 exporter, queue, and earlier tests remain in place. No production database schema or rows, scraper rules, Groq extraction logic, dashboard, or Telegram code were changed. Existing model files were retained.

## Architecture and safety

The existing production flow remains the source of truth: scraper discovery and deterministic gates run first, then existing Groq extraction, evidence validation, `ChangeTracker` persistence, and verified notification gates. If `FUNDING_RADAR_ML_SHADOW=true`, `main.py` lazily imports an advisory helper after candidate discovery/deduplication and logs output. The default is off. The helper has no database or notifier interface and its result never filters candidates or authorizes actions. The normal `main.py` pipeline still has its existing live side effects if someone explicitly runs it; unit tests do not run it against live services.

The label exporter opens the database with SQLite URI `mode=ro` and reuses `storage.database.DEFAULT_DB_PATH` for configuration. It does not call the schema initializer. The importer requires approved text, absolute HTTP(S) source URL, provider and record ID; `needs_review` is not trainable. Synthetic and real files have distinct paths and training requires an explicit selection. Model files use timestamped names and are never silently overwritten.

## Models and evaluation method

The classifier uses TF-IDF inside sklearn Pipelines and compares Logistic Regression, Multinomial Naive Bayes, and Linear SVM. Logistic Regression and Linear SVM use balanced class weights. Random seeds are fixed. Exact duplicate text is rejected before evaluation; near-duplicate pairs are reported. Evaluation uses stratified folds, and uses `StratifiedGroupKFold` by provider where class/provider counts allow. Metrics include accuracy, macro precision/recall/F1, per-class precision/recall/F1, confusion matrices, prediction distribution, and uncertain cases. Linear SVM has no probability output and therefore requests human review.

Real training is blocked unless the real dataset contains at least five reviewed rows and two distinct providers for each of the six supported classes (at least 30 rows total) and required provenance. Provider-separated evaluation is separately withheld when a class appears under fewer than two providers. These thresholds are conservative starter criteria, not guarantees of statistical sufficiency.

## Classification results

`reports/ml_classification_evaluation.md` was generated with `--dataset demo`. It reports two-fold stratified CV over 11 synthetic rows; `irrelevant` is absent. Exploratory macro-F1 was 0.467 for Logistic Regression, 0.300 for Multinomial Naive Bayes, and 0.467 for Linear SVM. Accuracy was 0.455, 0.364, and 0.455 respectively. Macro precision was 0.500, 0.320, and 0.500; macro recall was 0.450, 0.350, and 0.450. These tiny synthetic-data results do not demonstrate real-world quality or establish a reliable winner. The report contains each class report, confusion matrix, prediction distribution, and uncertainty count. No real-data result is available.

## Relevance, similarity, lifecycle, and feedback evaluation

- Relevance is a named rule-based baseline with weighted, explainable funding signals. No human-rated relevance set exists, so precision/recall or calibration cannot be measured. It is not a trained model and cannot establish legitimacy.
- Similarity uses normalized exact matching and TF-IDF cosine thresholds. Fuzzy matches are suggestions for review; the module never merges. There is no manually adjudicated duplicate benchmark, so no real duplicate recall/precision is reported.
- Lifecycle analysis parses structured dates and requires fresh current evidence for status, deadline, and text-change findings. It also reads existing `opportunity_events` read-only. The inspected production DB had seven historical events (six new-record events and one status transition), all with stored evidence. This is historical workflow evidence, not an evaluation set for lifecycle accuracy. The analyzer never writes events or notifications.
- Feedback is an append-only CSV that records original output, reviewer decision, source, record ID, model version, and review timestamp. Approved page-class feedback is exported to a separate file; feedback is not automatically applied to model training.

## Production readiness and limitations

Not ready for production activation. The only classifier scores use synthetic data, no `funding_pages_real.csv` currently exists, and the six production candidates remain unlabelled. Relevance thresholds, near-duplicate thresholds, lifecycle logic, and uncertain-case thresholds need human review and evaluation against independently labelled real cases. Shadow integration is disabled by default and has not been run against live services. No model can determine whether a page is genuine, currently open, eligible, or safe to notify.

## Tests run

- ML-focused: `.\.venv\Scripts\python.exe -m pytest tests/test_ml_labeling_workflow.py tests/test_ml_pipeline.py tests/test_ml_phase8_modules.py -q` — **27 passed**.
- Full suite: `.\.venv\Scripts\python.exe -m pytest -q` — **146 passed, 3 warnings, 3 subtests passed**. The three warnings are existing FastAPI/OpenTelemetry deprecations.
- No live website, Groq, or Telegram calls were made by the ML workflow or tests.

The production database SHA-256 was `9BEDF5CE662980A9978AD45EE4DA0E6C4B6B7CA9391B4F7B98B952227D606D1D` both before and after the test run. It still has six opportunities and seven historical events. No database schema objects were changed. The six queue rows remain blank-labeled, and `funding_pages_real.csv` remains absent. The existing `page_classifier_demo.joblib` artifact remains available; no model was trained or replaced during this implementation.

## Next steps

Manually inspect every queue record and source page, label it with a reviewer and date, and use a second reviewer for ambiguity. Collect pages across many providers and all six classes, preserve source provenance, and remove duplicates. Build provider-separated validation and adjudicated relevance/duplicate/lifecycle benchmarks. Only after measured real-data results should thresholds or possible activation be discussed.







