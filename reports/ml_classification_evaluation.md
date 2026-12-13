# ML page classification evaluation

Dataset type: **demo**  
Rows: **11**  
Evaluation split: **2-fold stratified cross-validation**

## Class distribution

- `individual_opportunity`: 3
- `homepage`: 2
- `programme_page`: 2
- `guidance_page`: 2
- `listing_page`: 2

Missing supported classes: irrelevant

## Warnings

- Synthetic-data metrics are demonstrations, not real-world performance evidence.
- Dataset is small; fold metrics are exploratory and unstable.

## Model metrics

### Logistic Regression

| Metric | Mean | Fold SD |
|---|---:|---:|
| accuracy | 0.450 | 0.050 |
| macro_precision | 0.500 | 0.100 |
| macro_recall | 0.450 | 0.050 |
| macro_f1 | 0.467 | 0.067 |

Per-class precision/recall/F1:

| Class | Precision | Recall | F1 | Support |
|---|---:|---:|---:|---:|
| guidance_page | 0.000 | 0.000 | 0.000 | 2 |
| homepage | 1.000 | 1.000 | 1.000 | 2 |
| individual_opportunity | 1.000 | 0.667 | 0.800 | 3 |
| listing_page | 0.000 | 0.000 | 0.000 | 2 |
| programme_page | 1.000 | 0.500 | 0.667 | 2 |

Confusion matrix (true rows, predicted columns):

```text
[[0, 0, 0, 2, 0], [0, 2, 0, 0, 0], [0, 0, 2, 1, 0], [2, 0, 0, 0, 0], [0, 0, 0, 1, 1]]
```

Prediction distribution: {"guidance_page": 2, "homepage": 2, "individual_opportunity": 2, "listing_page": 4, "programme_page": 1}
Uncertain cases: 11 (max class score below 0.50; model scores are not calibrated confidence)
### Multinomial Naive Bayes

| Metric | Mean | Fold SD |
|---|---:|---:|
| accuracy | 0.350 | 0.150 |
| macro_precision | 0.320 | 0.280 |
| macro_recall | 0.350 | 0.150 |
| macro_f1 | 0.300 | 0.233 |

Per-class precision/recall/F1:

| Class | Precision | Recall | F1 | Support |
|---|---:|---:|---:|---:|
| guidance_page | 0.000 | 0.000 | 0.000 | 2 |
| homepage | 1.000 | 0.500 | 0.667 | 2 |
| individual_opportunity | 0.333 | 0.667 | 0.444 | 3 |
| listing_page | 0.000 | 0.000 | 0.000 | 2 |
| programme_page | 1.000 | 0.500 | 0.667 | 2 |

Confusion matrix (true rows, predicted columns):

```text
[[0, 0, 1, 1, 0], [0, 1, 1, 0, 0], [1, 0, 2, 0, 0], [1, 0, 1, 0, 0], [0, 0, 1, 0, 1]]
```

Prediction distribution: {"guidance_page": 2, "homepage": 1, "individual_opportunity": 6, "listing_page": 1, "programme_page": 1}
Uncertain cases: 11 (max class score below 0.50; model scores are not calibrated confidence)
### Linear SVM

| Metric | Mean | Fold SD |
|---|---:|---:|
| accuracy | 0.450 | 0.050 |
| macro_precision | 0.500 | 0.100 |
| macro_recall | 0.450 | 0.050 |
| macro_f1 | 0.467 | 0.067 |

Per-class precision/recall/F1:

| Class | Precision | Recall | F1 | Support |
|---|---:|---:|---:|---:|
| guidance_page | 0.000 | 0.000 | 0.000 | 2 |
| homepage | 1.000 | 1.000 | 1.000 | 2 |
| individual_opportunity | 1.000 | 0.667 | 0.800 | 3 |
| listing_page | 0.000 | 0.000 | 0.000 | 2 |
| programme_page | 1.000 | 0.500 | 0.667 | 2 |

Confusion matrix (true rows, predicted columns):

```text
[[0, 0, 0, 2, 0], [0, 2, 0, 0, 0], [1, 0, 2, 0, 0], [2, 0, 0, 0, 0], [0, 0, 0, 1, 1]]
```

Prediction distribution: {"guidance_page": 3, "homepage": 2, "individual_opportunity": 2, "listing_page": 3, "programme_page": 1}
Uncertain cases: None (no predict_proba; require review of predictions)

Predictions are advisory. Synthetic scores are not real-world evidence; no metric alone establishes model quality or readiness.
