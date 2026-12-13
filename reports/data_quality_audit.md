# Funding Radar AI overall data quality audit

Audit date: 2026-12-06. This read-only audit covers saved Phase 7.4, 7.5, 7.6 and 7.7 reports plus every row in the existing SQLite database. No source record or event was deleted or changed.

## Dataset status

The database has **6 opportunities, 7 historical events, 6 lifecycle states, 5 evidence rows and 2 historical notification deliveries**. All 6 opportunities remain unverified. There are **0 usable verified individual calls** for downstream analysis. The call-shaped CSIR detail record is an individual opportunity, but is missing persisted deadline, amount, eligibility and current status evidence; it is also linked by canonical identity to a listing row.

| Classification | Records |
|---|---:|
| Individual opportunity | 1 |
| Programme page | 3 |
| Listing page | 1 |
| Homepage | 1 |
| Guidance page | 0 |
| Irrelevant | 0 |
| Manual review as primary class | 0 |

Review-required is tracked separately from page class. All six records need at least one quality correction or verification before use. The current `notification_eligible=1` metadata flag on CSIR record 4 does **not** make it notifiable: the opportunity is unverified and has no verified programme mapping. Effective notification-eligible count is zero.

## Provider inventory

| Provider | Records | Classifications | Review required |
|---|---:|---|---:|
| IN-NAT-ANRF | 1 | Homepage 1 | 1 |
| IN-NAT-DST | 0 | — | 0 |
| IN-NAT-BIRAC | 1 | Programme page 1 | 1 |
| IN-NAT-DBT | 0 | — | 0 |
| IN-NAT-ICAR | 0 | — | 0 |
| IN-NAT-CSIR | 2 | Listing 1, individual opportunity 1 | 2 |
| IN-NAT-MEITY | 0 | — | 0 |
| IN-KL-KSUM | 2 | Programme page 2 | 2 |
| IN-OD-STARTUP-ODISHA | 0 | — | 0 |
| IN-MH-MSINS | 0 | — | 0 |
| US-NSF | 0 | — | 0 |
| US-NIH | 0 | — | 0 |
| UK-UKRI | 0 | — | 0 |
| EU-EC-RESEARCH | 0 | — | 0 |
| JP-JSPS | 0 | — | 0 |
| GB-WELLCOME | 0 | — | 0 |

## Evidence and data quality

- Provider ID and official source URL are present for 6/6 records; titles are present for 6/6 and title quotes for 5/6.
- Structured funding amount with supporting evidence: 0/6. The BIRAC programme narrative says INR 50 lakhs and the historical CSIR call audit captured a ₹65 crore maximum, but neither is a verified structured amount on the individual opportunity record.
- Eligibility value with supporting evidence: 0/6. Two records have eligibility evidence URLs without an eligibility value.
- Opening date with evidence: 0/6. Current deadline plus source URL: 0/6. Two non-call records have old dates in stored fields; the CSIR individual call's historical 2026-09-15 deadline is missing from its current opportunity row.
- Status with supporting evidence: 1/6. The ANRF homepage record says the PM-ECRG deadline was 2026-12-02 but lifecycle state remains open on the 2026-12-06 audit date.
- Verified provider records: 0/6. Verified programme mappings: 0/6. Missing/contradictory fields and historic classifications leave all six requiring review.

The listing and detail entries for the CSIR EV battery call share the same canonical opportunity identity. Both old rows and their events remain intact; the duplicate pair is flagged for reconciliation. The old Phase 7.4.1 audit classified the CSIR detail as an individual funding opportunity with a 2026-09-15 deadline, but current persisted data does not retain that deadline. No current status is inferred from the expired date.

## Expired records and access failures

One individual opportunity has a historical captured deadline that is past (CSIR, 2026-09-15), but the canonical row lacks that date and needs a fresh allowed source review. The ANRF homepage record has a past 2026-12-02 date and a contradictory open status. The CSIR listing also stores a past 2026-09-15 date; it is not counted as an individual call.

Historical provider access failures across the saved runs:

- DBT: robots.txt retrieval raised `ConnectionError`.
- ICAR: robots.txt returned HTTP 403.
- Startup Odisha: robots.txt request raised an SSL/TLS error.
- NIH: robots.txt at `grants.nih.gov` returned HTTP 403.
- Wellcome: a linked guidance URL returned HTTP 404.

These restrictions/errors were respected. No TLS or robots bypass is recommended. Prior NSF extraction attempts were sent on generic guidance pages; Phase 7.7 corrected classification. The two Phase 7.6 HTTP 400 requests showed zero token counts in their report, but the responses had no usage metadata, so usage is unavailable rather than known to be zero.

## Database migration safety

The V2.2 additive migration ran twice against a SQLite backup copy of the actual database. `integrity_check` returned `ok`; all non-`fr_*` schemas and rows on the copy remained unchanged; the `fr_*` schema and rows were identical after the first and second application. The source database's schemas and rows were unchanged. Five additive adapter tables were created on the copy only. The production database was not migrated.

## Scheduling gap

No scheduler exists in the project. A later deployment step should call the existing bounded collection entry point and lifecycle recheck from one deployment-managed scheduler, configure its cadence and prevent overlapping runs. No parallel app, database or scheduler was added.

## Test results

- Focused adapter, notification and dashboard tests: 64 passed (three provider subtests passed).
- Focused dashboard tests: 4 passed.
- Full existing suite: 119 passed, 0 failed, 0 skipped (three provider subtests passed).

See [data_quality_audit.json](data_quality_audit.json) for per-record issues, provider counts, batch/access history and copy-migration results.
