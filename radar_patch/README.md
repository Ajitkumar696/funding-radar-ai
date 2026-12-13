# radar_patch v2.1 (adapter layer for the EXISTING Funding Radar)

Adds only `fr_*` tables to your current SQLite file. Never alters your tables. Does not own a DB, a scheduler, or a registry.

## Integrate (4 steps)
1. Add this folder to your path. At startup: `migrate.apply(con); programmes_seed.seed(con)` using YOUR connection.
2. In `provider_meta.py`, rename keys to match your registry ids; fill `allowed_hosts` for ksum, msins, startup_odisha.
3. In your fetch loop, call `pipeline.preflight(con, gate, provider, listing_url, url)` BEFORE fetching every discovered URL;
   skip the URL if it returns False. (`gate = robots.RobotsGate()`; pass `ca_bundles={"https://host": "/path.pem"}` for broken SSL chains.)
4. After fetching, replace your classify+extract step with `pipeline.process_page(...)`. Wrap your Groq client as
   `llm(prompt) -> text` or `(text, usage_dict)`. Feed the returned dict into your existing upsert/ChangeTracker/dedup,
   and send Telegram alerts only when `result["notify_ok"]` is true.

Daily: `pipeline.recheck_all(con)`. Dashboard: show `pipeline.expected_windows(con)` under an "Estimated, unconfirmed" label.
Scheduling: your existing scheduler stays; `api_hook.py` is an optional token-protected endpoint for n8n Cloud.

Tests: `python -m pytest tests` (44 offline tests).


## v2.1 changes (from review)
- `allowed_hosts` in provider_meta.py is now honoured by `pipeline.preflight()`.
- Identity check is strict: the extracted agency itself must contain a whole-word provider alias. Page text is used only if no agency was extracted (title + first 800 chars). Unknown providers are flagged `provider_unconfigured`.
- Ambiguous programme match, or extension wording without a confident revised date, sets needs_review and blocks `notify_ok`.
- Extension dates need an explicit connector (to/till/until/up to/by/is/:). "extended from X to Y" resolves to Y; "earlier X" is ignored.
- International providers (nsf, nih, ukri, jsps, wellcome, european_commission) have aliases and hosts. Rename keys to match your registry.
- `migrate.dry_run_check(db)`: applies the migration to a COPY and proves your tables are unchanged. CLI: `python migrate.py check /path/to/funding_radar.db`
- `migrate.sync_report / delete_orphan_state` (dry-run by default) keep fr_call_state aligned with your opportunities table.
- `safety.BudgetedLLM(llm, max_calls)` caps Groq calls on first live runs.

## Safe first run
1. `python migrate.py check /path/to/prod.db` (read-only on the original).
2. Copy the DB, point Funding Radar at the copy, unset TELEGRAM_* env vars, wrap your Groq client in `BudgetedLLM(..., max_calls=20)`.
3. Compare `notify_ok` results and the review queue against what you expect before touching production.

## v2.2 hardening
- Guidance titles / guidance-dominant pages are rejected before Groq even if they contain one generic call phrase. Individual-call classification requires stronger evidence when guidance language is present.
- A call with no unique programme mapping is placed in review and cannot trigger Telegram automatically. Add a verified programme rule or approve it through your existing human-review workflow.
- `pipeline.recheck_all(con, on_status_change=...)` now exposes each lifecycle transition to your existing ChangeTracker. Wire this callback to your existing event/upsert layer; without it, recheck updates adapter state only and is NOT a replacement for your existing lifecycle history.
- Migration dry-run compares existing table schemas AND row contents on a SQLite backup copy, rather than only row counts.

### Integration safety note
This ZIP is still an adapter, not a complete merge into your Funding Radar. Before enabling it, map its `provider_meta` IDs and allowed hosts to the exact domains in your existing registry, then wire `process_page` results and `recheck_all` callbacks into your existing SQLite upsert/ChangeTracker transaction. Do not run a live migration until that integration is tested against a backup copy of your actual database. Unmapped programmes intentionally require review; this is safer than auto-notifying an incorrectly classified call.
