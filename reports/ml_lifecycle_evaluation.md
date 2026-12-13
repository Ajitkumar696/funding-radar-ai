# Funding lifecycle evaluation

## Status

`ml/src/lifecycle.py` provides deterministic snapshot comparisons for explicit current evidence and a read-only reader for existing `opportunity_events`. It can describe recorded new calls, deadline changes/extensions/approach, closures/reopenings, funding amount, eligibility, application link, description changes, no meaningful change, and uncertainty. Unparseable dates, missing support, stale evidence, and ambiguous changes produce `uncertain_change` or are withheld. The module never writes events or notifications.

The existing database contained seven historical events at inspection: six new-record events and one status transition; all seven included evidence text. This is a small operational history, not labelled ground truth. A historical “open” snippet is not treated as proof of current availability.

## Evaluation limits and next steps

There is no independently reviewed lifecycle benchmark and no measured accuracy. Reviewers should label event type and evidence sufficiency across timestamped before/after snapshots. Verify explicit dates and status with current provider evidence, retain source URLs, and evaluate missed/false transitions before any production use. Existing notification safeguards remain authoritative.
