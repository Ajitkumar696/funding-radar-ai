# Funding Radar AI ML readiness assessment

Assessment date: 2026-12-06. This is a readiness review only; no model, labels or training dataset were created.

## Available labelled records

There are six stored opportunity rows. Their current page-class metadata distribution is one individual opportunity, three programme pages, one listing page and one homepage. Those values are pipeline classifications, not independently reviewed gold labels. All six opportunity rows have `verification_status=unverified`; five lifecycle states are `unknown` and the single `open` state conflicts with a deadline that has passed. Two historical Telegram deliveries and seven events exist, but these are event history, not reliable supervised labels for opportunity quality or current status.

**Usable verified individual opportunities: 0.** One CSIR record is a genuine individual call by page type, but its persisted record lacks a current deadline, amount, eligibility and status evidence, and shares canonical identity with a listing row. It should not be included as a clean training example until reviewed.

## Missing values and features

For the six stored records:

| Feature | Missing / total |
|---|---:|
| Provider ID / official URL | 0 / 6 |
| Title | 0 / 6 |
| Title evidence quote | 1 / 6 |
| Structured funding amount and evidence | 6 / 6 |
| Eligibility value and evidence | 6 / 6 |
| Opening date and evidence | 6 / 6 |
| Current deadline with evidence URL | 6 / 6 |
| Evidence-supported current status | 5 / 6 |
| Verified programme mapping | 6 / 6 |

Potential future features include provider ID, source-page classification, verified title and text evidence, funding amount/currency, eligibility criteria, application dates, programme mapping, historical status observations, and source/document metadata. Features should be assembled only from evidence-backed fields; unknown values must stay missing.

## Leakage and data risks

- Listing and detail URLs for the CSIR call have the same canonical identity. Random row splitting could put the same call in train and test.
- Provider names, hostnames, IDs, and programme names can become shortcuts for the label and obscure poor generalization to unseen providers.
- Current page text can include later deadlines, closure notices or outcomes. A status model must use timestamped snapshots and only features available at prediction time.
- Existing `verification_status`, review flags and extraction metadata encode human/pipeline decisions. They may leak the target if used without a defined prediction task.
- Historical lifecycle events and notification outcomes are sparse and selection-biased; they do not establish that an opportunity was valid, open or eligible.
- Estimated funding windows are forecasts, not observed calls or historical outcome labels, and must never be training targets.

## Readiness and recommendation

There is not enough reliable labelled data for supervised learning. There are zero verified individual-call records, no usable class distribution for a real task, and critical fields have 100% missingness across the current records.

First collect and manually verify a larger, source-backed corpus. A practical initial target is **page classification** (individual opportunity vs programme/listing/guidance/homepage/irrelevant), with human-reviewed labels and a separate manual-review outcome. A later status target should use timestamped opportunity snapshots and well-defined open/closed/withdrawn labels.

Evaluate with a provider-grouped split and a time-based holdout. Keep all URLs/canonical identities for one call in the same split, report per-class precision/recall and a confusion matrix, and compare to a simple rules baseline. Do not train or report a model score until the reviewed dataset is large enough to populate every evaluated class credibly.
