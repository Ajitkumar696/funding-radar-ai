# Funding Radar ML Phase 8 status

## Completion table

| Phase | Status | Evidence / remaining work |
|---|---|---|
| 8.1 Dataset preparation | Implemented; awaiting human work | Read-only SQLite exporter and strict CSV importer exist. Six candidates are queued with blank labels. No real labelled dataset exists. |
| 8.2 Page classification | Implemented experimentally | Reusable TF-IDF Pipeline, validation, versioned save/load, prediction, grouped evaluation, and three baselines. Evaluation is synthetic-only; no real model can train yet. |
| 8.3 Funding relevance | Implemented as a rule baseline | Explainable signal weights and uncertainty review. No independently labelled relevance benchmark. |
| 8.4 Similarity detection | Implemented as advisory | Exact URL/text checks plus TF-IDF cosine similarity and thresholds. No merge action; no adjudicated duplicate benchmark. |
| 8.5 Lifecycle analysis | Implemented as read-only advisory | Structured transition checks and historical event reader. No production writes or notification path; accuracy has not been benchmarked. |
| 8.6 Human feedback | Implemented as append-only CSV | Preserves original prediction, human decision, record/source, provider, model version, and timestamp. Approved page labels export separately. No feedback has been recorded. |
| 8.7 Scraper integration | Shadow hook implemented, disabled | `main.py` can log candidate advisories only when explicitly enabled. No filtering, persistence, verification, Groq input changes, or notification authorization. Not exercised on live services. |
| 8.8 Evaluation/versioning | Implemented experimentally | Model metadata, evaluation report generation, class/prediction distributions, and uncertainty counts. No real-data performance monitoring or production model validation. |

“Implemented” describes the code path and unit tests. It does not mean model quality or production readiness has been established.

## Architecture and data flow

1. Existing providers and deterministic discovery produce candidates; existing gates and deduplication remain in place.
2. Optional `FUNDING_RADAR_ML_SHADOW=true` imports a shadow helper lazily and logs a page prediction (only if a compatible model path is configured) plus a rule-based relevance assessment.
3. The shadow result is advisory and does not alter the candidate list. Existing Groq extraction, evidence validation, `ChangeTracker`, and verified Telegram conditions continue unchanged.
4. Existing SQLite opportunity/event data can be exported read-only to `dataset/labeling_queue.csv`.
5. A reviewer labels the page. The importer appends only reviewed examples to `funding_pages_real.csv` and preserves provenance.
6. Real training is an explicit command and is rejected until all six classes have at least five labelled rows and required provenance. Reports remain marked non-production-ready.

The ML code does not modify SQLite schema or production rows. It does not call the database schema initializer. No page prediction alone establishes authenticity, current status, eligibility, or notification permission.

## Dataset requirements and manual review

- `dataset/funding_pages.csv`: synthetic examples for demonstrations only.
- `dataset/labeling_queue.csv`: six exported records; all labels are blank pending human review.
- `dataset/funding_pages_real.csv`: not present until there are approved human labels.
- Labels: `individual_opportunity`, `programme_page`, `listing_page`, `homepage`, `guidance_page`, `irrelevant`, and `needs_review`. The last label is excluded from training.
- Approved imports require absolute HTTP(S) URL, page text, provider, and record ID. Exact repeats are skipped; conflicting duplicates stop the import.
- The starter real-training gate is minimum five rows and two distinct providers in every supported class, with 30 rows total. Evaluation additionally needs adequate provider coverage for group-separated folds.

See [ml/README.md](../ml/README.md) and [ml/dataset/README.md](../ml/dataset/README.md) for details.

## Commands (Windows PowerShell)

```powershell
Set-Location 'C:\Users\Ajit Kumar\OneDrive\Desktop\coading ninja\newproject\mldl\fdetect'
.\.venv\Scripts\python.exe ml/src/07_export_labeling_data.py
# Manually review ml/dataset/labeling_queue.csv and save it as CSV.
.\.venv\Scripts\python.exe ml/src/08_import_labeled_data.py
.\.venv\Scripts\python.exe ml/src/03_train_classifier.py --dataset demo
.\.venv\Scripts\python.exe ml/src/03_train_classifier.py --dataset real
.\.venv\Scripts\python.exe ml/src/06_compare_models.py --dataset demo --report reports/ml_classification_evaluation.md
.\.venv\Scripts\python.exe ml/src/05_evaluate_classifier.py --dataset real
.\.venv\Scripts\python.exe ml/src/04_predict_page.py --model 'ml/models/model_file.joblib' --text 'Page text to review'
.\.venv\Scripts\python.exe -m pytest tests/test_ml_labeling_workflow.py tests/test_ml_pipeline.py tests/test_ml_phase8_modules.py -q
```

Real training and evaluation commands will stop or withhold metrics while required real data is absent/insufficient. `main.py` is the existing live pipeline; if run, it may fetch pages, call Groq, persist records, or send notifications under its normal configuration. Do not run it merely to test shadow mode.

## Before production activation

Collect independently reviewed real pages from many providers and all six classes; resolve conflicts; adjudicate duplicate and lifecycle test sets; validate with provider-separated held-out data; review score calibration and uncertainty; measure false positives/negatives; and approve any integration separately. Until then, the classifier, relevance score, similarity pairs, and lifecycle findings are advisory only.


## Final validation record

- ML-focused tests: 27 passed.
- Full project suite: 146 passed, 3 warnings, 3 subtests passed. Warnings are existing FastAPI/OpenTelemetry deprecations.
- Production DB file SHA-256 was identical before and after tests. Six opportunities and seven historical events remain; schema and records were not changed.
- `labeling_queue.csv` contains six rows with six blank manual labels. `funding_pages_real.csv` is absent.
- Existing `page_classifier_demo.joblib` remains; no model artifact was overwritten or created by training.
- No live scraper, Groq, or Telegram run was performed.


