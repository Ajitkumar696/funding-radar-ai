# Funding Radar ML Phase 8

The ML code is an **advisory layer**. Deterministic source validation, evidence, verification, change tracking, and existing notification gates remain the source of truth. ML never establishes that funding is genuine, open, or eligible.

## Data sources and manual labelling

### Separate ML page collector

`ml/src/09_collect_training_pages.py` gathers bounded pages from providers marked `verified` in the existing registry. This is separate from production discovery and writes only `ml/dataset/collected_pages.csv`. It uses an independent robots-aware HTTP fetcher; it does not use the database, Groq, Telegram, or production scraping pipeline.

```powershell
# Offline registry-only check: no HTTP/robots requests or file writes.
.\.venv\Scripts\python.exe ml/src/09_collect_training_pages.py --dry-run
# Bounded live preview: fetches pages and prints candidates, but writes no CSV.
.\.venv\Scripts\python.exe ml/src/09_collect_training_pages.py --preview --provider IN-NAT-ANRF --max-pages 5
# Normal bounded live collection: writes the configured CSV.
.\.venv\Scripts\python.exe ml/src/09_collect_training_pages.py --provider IN-NAT-ANRF --max-pages 5
# Optional output path for preview or normal collection.
.\.venv\Scripts\python.exe ml/src/09_collect_training_pages.py --preview --output ml/dataset/preview.csv
```

Options are `--provider PROVIDER_ID`, `--max-pages N`, `--output PATH`, `--dry-run`, and `--preview`; dry-run and preview are mutually exclusive. Dry-run is completely offline and writes no files. Preview performs bounded live fetching, displays candidate details and skip/access-failure reasons, and does not write CSV. Normal collection fetches pages and writes the configured CSV while preserving existing `manual_label` and `reviewer_notes`; new labels remain blank. `suggested_label` is advisory only. `pages_skipped` includes `access_failures`; URL duplicates are canonical URL collisions and content duplicates are identical extracted-text hashes. The collector applies provider host allowlists, robots policy, timeouts, HTML-only content, response-size limits, and redirect checks. Discovery is bounded and heuristic; some provider sites need custom adapters.

- `dataset/funding_pages.csv` is the synthetic demonstration set. Keep it separate and never cite its metrics as real-world performance.
- `dataset/labeling_queue.csv` is an exported review queue. The current six records have blank manual labels. The database classification column is context only.
- `dataset/funding_pages_real.csv` is created only after a human labels and imports rows. `needs_review` and blank labels are excluded. It must not include synthetic rows.
- `dataset/review_feedback.csv` is an append-only reviewer feedback log. Approved page-class decisions can be exported to a separate `funding_pages_feedback.csv`; this export is not silently merged into the real dataset.

### Manual review and import

```powershell
Set-Location 'C:\Users\Ajit Kumar\OneDrive\Desktop\coading ninja\newproject\mldl\fdetect'
.\.venv\Scripts\python.exe ml/src/07_export_labeling_data.py
# Open ml/dataset/labeling_queue.csv and manually review the source page.
# Enter individual_opportunity, programme_page, listing_page, homepage,
# guidance_page, irrelevant, or needs_review in manual_label; save as CSV.
.\.venv\Scripts\python.exe ml/src/08_import_labeled_data.py
```

The export connects with SQLite `mode=ro` and never calls schema initialization. Refreshing preserves human labels and reviewer notes by record ID. Import requires approved rows to contain source URL, text, provider, and record ID; malformed labels and conflicting duplicates stop the import without changing existing examples. Blank and `needs_review` rows are skipped. See [dataset/README.md](dataset/README.md) for collection and label definitions.

### Train, compare, evaluate, and predict

```powershell
# Explicitly choose synthetic demonstration training:
.\.venv\Scripts\python.exe ml/src/03_train_classifier.py --dataset demo

# Real training requires funding_pages_real.csv, all six labels, at least five rows
# per label, and at least 30 reviewed rows. It stops if those requirements are unmet:
.\.venv\Scripts\python.exe ml/src/03_train_classifier.py --dataset real

# Compare all supported baselines and write a reproducible Markdown report:
.\.venv\Scripts\python.exe ml/src/06_compare_models.py --dataset demo --report reports/ml_classification_evaluation.md

# Evaluate one selected dataset:
.\.venv\Scripts\python.exe ml/src/05_evaluate_classifier.py --dataset real

# Predict using a specific compatible artifact:
.\.venv\Scripts\python.exe ml/src/04_predict_page.py --model 'ml/models/page_classifier_demo_YYYYMMDDTHHMMSSZ.joblib' --text 'Reviewed page text goes here'
```

Model artifacts use TF-IDF inside an sklearn Pipeline, class-balanced Logistic Regression for the starter model, UTC versioned filenames, and JSON metadata sidecars. Existing artifacts are not overwritten. Linear SVM has no probability output; the classifier requests manual review when probabilities are unavailable. Probability-like scores are not calibrated confidence. Cross-validation is stratified and grouped by provider when counts support it; exact duplicates are rejected and near-duplicates are reported before scoring.

Real training is intentionally blocked until there are at least five examples from at least two providers in each of the six supported classes (30 examples minimum). Real evaluation also refuses unsupported splits, including provider-separated evaluation when a class occurs at only one provider. The current real dataset does not exist, so no real-data model or real-data score is available.

### Relevance, similarity, lifecycle, and feedback APIs

- `src/relevance.py` returns a versioned, explainable **rule-based baseline**, not a trained relevance model.
- `src/similarity.py` returns exact/possible matches with cosine scores and requires human review for fuzzy matches. It never merges.
- `src/lifecycle.py` compares structured snapshots and reads existing event history in read-only mode. Status/deadline findings require fresh evidence and are advisory only.
- `src/feedback.py` appends reviewer decisions while preserving original prediction, source, record ID, model version, and timestamp. Only approved page-class labels can be exported for future review/training.

### Shadow mode

Shadow logging is disabled by default. The only switch is `FUNDING_RADAR_ML_SHADOW=true`; optionally set `FUNDING_RADAR_ML_MODEL` to a compatible artifact. When enabled, `main.py` logs advisory output after existing discovery/deduplication gates. It does not filter candidates, persist predictions, alter verification, or authorize notifications. However, running `main.py` still executes the existing live scraper/Groq/persistence/notification pipeline according to its normal configuration. Do not use it as a unit-test command.

```powershell
$env:FUNDING_RADAR_ML_SHADOW = 'true'
$env:FUNDING_RADAR_ML_MODEL = 'ml/models/your_compatible_model.joblib'
# Only run the normal application when you intend its existing live behavior.
# Clear the advisory switch when finished:
Remove-Item Env:FUNDING_RADAR_ML_SHADOW
Remove-Item Env:FUNDING_RADAR_ML_MODEL -ErrorAction SilentlyContinue
```

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_ml_labeling_workflow.py tests/test_ml_pipeline.py tests/test_ml_phase8_modules.py -q
.\.venv\Scripts\python.exe -m pytest -q
```

No tests call live websites, Groq, or Telegram. The full suite completed with 146 passed, 3 warnings, and 3 subtests passed; warnings are existing framework deprecations.




