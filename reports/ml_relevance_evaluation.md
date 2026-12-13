# Funding relevance evaluation

## Status

A versioned, interpretable `rule_based_baseline` is implemented in `ml/src/relevance.py`. It is not a trained ML model. No real relevance labels or adjudicated evaluation set currently exist, so precision, recall, calibration, and an evidence-based operating threshold are unavailable.

## Signals

The baseline reports individual matched signals for grant/fellowship language, calls for proposals, startup/MSME terms, research/innovation terminology, eligibility/applicant context, structured funding amount, deadline evidence, provider context, and page classification context. The score is a bounded sum of configured weights. Scores in a midrange, missing text, or absence of relevant evidence recommend human review. The result states that it is not proof of a genuine funding opportunity.

## Limitations and next steps

Keyword and structured cues can be misleading, stale, or incomplete. A provider name does not validate an opportunity. Collect human decisions for relevant/not relevant outcomes across providers, include hard negatives, define adjudication guidance, then report precision/recall and review workload on provider-separated held-out records. Do not connect this heuristic to scraper suppression or notifications.
