# Existing ML evaluation audit

**Evaluation date:** 2026-12-10  
**Status:** preliminary experiment only; no production performance claim.

## Model and task

The supervised task is webpage classification into `individual_opportunity`, `programme_page`, `listing_page`, `homepage`, `guidance_page`, or `irrelevant`. The existing classifier is a scikit-learn pipeline with lowercased unigram/bigram TF-IDF features, English stop-word removal, and class-balanced Logistic Regression (`max_iter=1500`, fixed random seed). TF-IDF is fitted within each cross-validation fold. Existing comparison estimators are Multinomial Naive Bayes and class-balanced Linear SVM. Relevance is a named-rule baseline, similarity is TF-IDF cosine comparison, and lifecycle analysis is evidence-based deterministic logic; those modules are not trained models.

Training is explicit (`--dataset demo` or `--dataset real`). Demo data is synthetic. Real training requires manually reviewed data, minimum class/provider coverage, and a valid provider-separated evaluation. Model predictions are advisory only.

## Available labels and data quality

| File | Rows | Label status |
|---|---:|---|
| `ml/dataset/funding_pages.csv` | 11 | Synthetic; individual opportunity 3, homepage 2, programme page 2, listing page 2, guidance page 2; irrelevant 0 |
| `ml/dataset/funding_pages_real.csv` | 9 | Labeled; programme page 4, individual opportunity 3, homepage 1, listing page 1; guidance page 0, irrelevant 0 |
| `ml/dataset/collected_pages.csv` | 11 | Collection/review material; not a labeled training set |
| `ml/dataset/labeling_queue.csv` | 6 | Review queue; all six `manual_label` values are populated, but each equals `current_classification` |

The real dataset has normalized-text duplicate count 0, but one canonical source URL occurs twice with conflicting labels (`programme_page` and `individual_opportunity`). Both rows are from the same provider, so provider-grouped folds would keep them together; the conflict still needs human resolution. The labeling queue's six manual labels exactly match the unverified context classifications. Reviewer notes are present, but the CSV alone does not establish that labels were independently reviewed.

The training guard now requires `reviewer_id` and a timezone-aware ISO-8601 `reviewed_at_utc` for every real row, rejects canonical URL duplicates (including conflicting labels), and reports class/provider distributions. Current integrity check: all 9 checked-in real rows lack review provenance and are quarantined; one canonical URL has conflicting labels. The real set has four represented classes, is below the six-class/30-row training gate, and has only one provider for the homepage and listing classes. No real-data metrics are valid.

The labeling exporter/importer now carries reviewer identity and review timestamp. The importer rejects duplicate canonical URLs and writes those metadata columns atomically while preserving legacy rows. Legacy rows are retained but cannot enter training until independently reviewed and re-imported with review metadata. Reviewer fields are provenance assertions in a local CSV workflow, not cryptographic identity verification.

The evaluator now reports exact URL/text duplicates before returning for insufficient provider coverage; previously exact matches were filtered out of duplicate warnings, and provider-split early returns could hide that diagnostic.

## Evaluation method and preliminary synthetic results

Run from the repository root:

```powershell
.\.venv\Scripts\python.exe ml\src\05_evaluate_classifier.py --dataset demo
```

The 11 synthetic rows were evaluated with reproducible 2-fold stratified cross-validation (`shuffle=True`, `random_state=42`). Reported summary metrics are the mean and population standard deviation across folds. Per-class results and the confusion matrix below aggregate out-of-fold predictions. Only five classes are represented, with 2–3 examples per class; this is too small for stable estimates and does not represent provider-separated generalization.

| Existing estimator | Accuracy | Macro precision | Macro recall | Macro F1 |
|---|---:|---:|---:|---:|
| Logistic Regression | 0.450 ± 0.050 | 0.500 ± 0.100 | 0.450 ± 0.050 | 0.467 ± 0.067 |
| Multinomial Naive Bayes | 0.350 ± 0.150 | 0.320 ± 0.280 | 0.350 ± 0.150 | 0.300 ± 0.233 |
| Linear SVM | 0.450 ± 0.050 | 0.500 ± 0.100 | 0.450 ± 0.050 | 0.467 ± 0.067 |

Logistic Regression per-class out-of-fold metrics:

| Class | Precision | Recall | F1 | Support |
|---|---:|---:|---:|---:|
| guidance_page | 0.000 | 0.000 | 0.000 | 2 |
| homepage | 1.000 | 1.000 | 1.000 | 2 |
| individual_opportunity | 1.000 | 0.667 | 0.800 | 3 |
| listing_page | 0.000 | 0.000 | 0.000 | 2 |
| programme_page | 1.000 | 0.500 | 0.667 | 2 |

Confusion matrix (true rows, predicted columns; class order as above):

```text
[[0, 0, 0, 2, 0],
 [0, 2, 0, 0, 0],
 [0, 0, 2, 1, 0],
 [2, 0, 0, 0, 0],
 [0, 0, 0, 1, 1]]
```

These are actual outputs from the existing evaluation script, but they are synthetic-data demonstrations only. They are not evidence of real-world or production performance. The existing model comparison provides estimator baselines; no separate majority-class baseline was added.

## Real-data evaluation

Run from the repository root:

```powershell
.\.venv\Scripts\python.exe ml\src\05_evaluate_classifier.py --dataset real
```

Result: 9 rows; no metrics were computed. Provider-grouped evaluation is unavailable because at least one class appears under fewer than two providers. The dataset also has only four represented classes and includes the conflicting duplicate URL above. No accuracy, precision, recall, F1, or confusion matrix should be claimed for real data.

## Leakage, imbalance, and limitations

- The real-data evaluation is blocked rather than falling back to a row split. This avoids provider leakage for data with repeated provider pages.
- TF-IDF is inside the sklearn pipeline, so vocabulary fitting stays within each training fold.
- Exact normalized text duplicates are rejected during dataset validation. Exact source-URL duplicates were previously omitted from diagnostics; this evaluation-only issue is fixed and regression-tested.
- The synthetic set is very small, has no provider provenance, omits `irrelevant`, and uses hand-written examples. Two-fold metrics have high variance and should not guide deployment.
- Real data lacks two labels, has sparse class/provider coverage, and has one repeated URL with conflicting labels. Queue label provenance also needs human confirmation.
- `relevance.py`, `similarity.py`, and `lifecycle.py` are advisory rules/heuristics, not separately evaluated trained ML models.
- No model was trained or saved for this audit. No production pipeline behavior was changed.
