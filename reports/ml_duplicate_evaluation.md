# Funding duplicate/similarity evaluation

## Status

`ml/src/similarity.py` implements normalized text checks, URL canonicalization that removes common tracking parameters while retaining meaningful query parameters, and TF-IDF cosine similarity with configurable thresholds. Existing `canonical_opportunity_identity` can provide an explainable identity match. Exact matches and fuzzy matches have separate result types.

Every result is a suggestion. Fuzzy pairs request human review; programme/listing/homepage context is flagged because similar umbrella descriptions can refer to different calls. `automatic_merge` is always false. The module has no database-write interface.

## Evaluation limits

No human-adjudicated duplicate benchmark is available. Thresholds have only unit-level synthetic fixtures, not real precision/recall. Similar descriptions do not establish that two records refer to the same individual call. Build a reviewer-labelled set of same-call pairs and hard non-duplicate programme/call pairs, then tune thresholds on provider-separated data.
