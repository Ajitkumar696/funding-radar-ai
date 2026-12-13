# Funding Radar AI

Funding Radar AI discovers public funding announcements from configured government, research, startup and international providers. It classifies candidate pages, extracts evidence-backed opportunity details with Groq, stores records and change history in SQLite, and exposes a FastAPI dashboard/API. Telegram delivery and external scheduling are optional integrations.

This repository is an evolving prototype. A provider being listed does not mean every page is crawled successfully or that a listed programme is currently open. Render and n8n deployment are not configured in this repository; follow the deployment notes and verify the resulting services before relying on them.

## Architecture

```mermaid
flowchart TD
  A[config/provider_registry.yaml] --> B[RegistryDiscovery and web scrapers]
  B --> C[Page discovery and candidate classification]
  C --> D[Groq structured extraction]
  D --> E[Quote, URL, amount and deadline checks]
  E --> F{Supported individual call?}
  F -->|verified/eligible| G[SQLite via sqlite3]
  F -->|uncertain or non-call| H[Review metadata / not eligible]
  G --> I[Canonical matching and change events]
  I --> J[IST daily digest claim]
  J --> K[Telegram Bot API]
  G --> L[FastAPI dashboard and JSON API]
  M[n8n Cloud schedule and HTTP requests] --> N[FastAPI internal endpoints]
  N --> B
  N --> J
```

The CLI entry point is `main.py`. Discovery loads `config/provider_registry.yaml` and uses `services/registry_discovery.py`, `scrapers/`, and supporting source-specific/API clients. Rule-based classification rejects guidance and generic programme pages as individual calls where possible. Groq (`GROQ_MODEL`, or the extractor's built-in default) returns structured fields with quotes. Deterministic validation checks quoted evidence and application URLs; provider-specific checks and metadata auditing also validate amount/deadline signals. Missing or unsupported values are not treated as verified facts. `services/change_tracker.py` and `radar_patch/` match records, track state/evidence and meaningful changes, and persist through Python's standard `sqlite3` module. Telegram sends a categorized digest for the Asia/Kolkata date; the dashboard reads the same configured database. Optional ML modules are experimental/advisory and do not independently authorize a verified notification.

## Configured funding providers

The active curated registry is `config/provider_registry.yaml` (15 entries). Its categories and IDs are:

| Registry group | Provider IDs |
| --- | --- |
| India national | `IN-NAT-ANRF` (Anusandhan National Research Foundation), `IN-NAT-DST` (Department of Science and Technology), `IN-NAT-BIRAC` (Biotechnology Industry Research Assistance Council), `IN-NAT-DBT` (Department of Biotechnology), `IN-NAT-ICAR` (Indian Council of Agricultural Research), `IN-NAT-CSIR` (Council of Scientific and Industrial Research), `IN-NAT-MEITY` (Ministry of Electronics and Information Technology) |
| India state | `IN-OD-STARTUP-ODISHA` (Startup Odisha), `IN-MH-MSINS` (Maharashtra State Innovation Society) |
| International | `US-NSF` (U.S. National Science Foundation), `US-NIH` (U.S. National Institutes of Health), `UK-UKRI` (UK Research and Innovation), `EU-EC-RESEARCH` (European Commission Research and Innovation), `JP-JSPS` (Japan Society for the Promotion of Science), `GB-WELLCOME` (Wellcome) |

The registry contains official home/funding URLs, discovery notes, supported funding types and eligibility geography. These are provider-level entries, not assertions that an individual call is open. `config/sources.yaml` is a separate legacy source list with seven entries (ANRF, DST, BIRAC, DBT, ICAR, CSIR and MeitY); current registry discovery reads `provider_registry.yaml`.

## API and dashboard

All routes below are defined in `dashboard/app.py`. There is no general user login or API-key requirement on the read-only dashboard/API routes. Protect the public service appropriately if its records should not be public. Internal routes require the `X-Radar-Token` header matching `RADAR_TOKEN`; unset token configuration returns `503`, and an invalid token returns `401`.

| Method | Path | Authentication | Purpose |
| --- | --- | --- | --- |
| `GET` | `/` | None | Serves `dashboard/dashboard.html`. |
| `GET` | `/health` | None | Service status plus latest recorded pipeline and notification status; not a live probe of providers, Groq or Telegram. |
| `GET` | `/api/monitoring` | None | Run counts, latest run/diagnostics, provider failures and recorded notification counts. |
| `GET` | `/api/opportunity-filters` | None | Filter values present in stored records. |
| `GET` | `/api/opportunities` | None | Opportunity records and evidence. Supports `status`, `agency`, `limit` (1–500), `search`, `category`, `verification`, `classification`, `deadline`, and `available_only` query filters; response includes `X-Total-Count`. |
| `GET` | `/api/analytics` | None | Aggregate counts by provider, category, verification, deadline and status. |
| `GET` | `/api/review-queue` | None | Review-queue and deduplication/review items; optional `limit` (1–500, default 100). |
| `GET` | `/api/estimated-windows` | None | Estimated programme windows when adapter programme state is available; otherwise an empty list. |
| `GET` | `/api/events` | None | Recent opportunity change events; optional `limit` (1–500, default 100). |
| `POST` | `/internal/run-daily` | `X-Radar-Token` | Queues collection in the background and returns `202`; rejects a concurrent queued/running job with `409`. This scheduled path disables notifications during collection. Acceptance is not completion. |
| `POST` | `/internal/send-daily-digest` | `X-Radar-Token` | Claims/sends the daily digest from persisted eligible events. Requires Telegram settings. |
| `POST` | `/internal/send-run-report` | `X-Radar-Token` | Sends the currently open verified opportunity report for the latest completed run; requires Telegram settings. |

FastAPI also provides its generated OpenAPI documentation at `/docs` and `/openapi.json` unless disabled by the hosting configuration.

## Windows local setup

Use Python 3.10 or later and PowerShell:

```powershell
Set-Location 'C:\path\to\Funding-Radar-AI'
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` locally with credentials (never commit or paste its contents). The variables `GROQ_API_KEY` and `GROQ_MODEL` are used for extraction; Telegram requires both Telegram variables. For the scheduled internal endpoint, set a strong random `RADAR_TOKEN` both in the API environment and n8n's secret/credential storage. The API loads `.env` from the project root. In Render, configure environment variables in the service dashboard instead.

### Environment variables

| Variable | Required / default | Meaning |
| --- | --- | --- |
| `GROQ_API_KEY` | Required for normal pipeline; not needed for preview | Groq credential. |
| `GROQ_MODEL` | Optional; extractor default if blank | Model name sent to Groq. |
| `FUNDING_RADAR_GROQ_MAX_RETRIES` | Optional; default `2`, valid `0`–`5` | Bounded transient Groq retry setting. |
| `TELEGRAM_BOT_TOKEN` | Optional for collection; pair with chat ID to deliver | Telegram bot credential. |
| `TELEGRAM_CHAT_ID` | Optional for collection; pair with bot token | Telegram destination. If only one Telegram value is configured, delivery configuration is incomplete. |
| `RADAR_TOKEN` | Required to enable internal scheduled endpoints | Shared secret checked against `X-Radar-Token` for the three internal POST routes. |
| `FUNDING_RADAR_DB` | Optional; defaults to `funding_radar.db` in the project root | SQLite database path. Pipeline and dashboard must use the same persistent path. |
| `FUNDING_RADAR_ML_SHADOW` | Optional; off unless `1`, `true`, `yes` or `on` | Enables optional ML shadow advice in the pipeline. This does not make ML authoritative. |

No credential values are included in this README. `.env.example` lists the primary variables; the table also includes runtime variables read directly by application code.

### Run locally

Run collection once (makes external provider and Groq requests; Telegram may send if configured):

```powershell
.\.venv\Scripts\python.exe main.py
```

Useful CLI options are `--provider PROVIDER_ID` (repeatable), `--max-pages-per-provider N` (default 3), `--max-groq-calls N` (default 5), `--preview` (discovery/classification only; no SQLite, Groq or Telegram action), and `--no-notifications`.

Start the dashboard/API in another PowerShell window:

```powershell
.\.venv\Scripts\python.exe -m uvicorn dashboard.app:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>. For local access only, bind to `127.0.0.1`. A hosted service must bind to `0.0.0.0` and use Render's `$PORT` (see below).

### Tests

Run the repository suite with:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The repository contains focused tests for discovery, verification, change tracking, notifications, database behavior, dashboard routes, n8n triggers and ML support. Test outcomes depend on the current checkout; no test run is claimed by this README update.

## n8n Cloud automation

The repository includes no exported n8n workflow, and `docs/N8N_SETUP.md` describes an earlier manual-trigger/tunnel setup. The intended hosted arrangement is n8n Cloud calling the Render HTTPS URL directly; Cloudflare Quick Tunnels are unnecessary once the Render service is deployed and reachable. Configure a Schedule Trigger for every day at **09:00, timezone `Asia/Kolkata`**.

The API's `/internal/run-daily` response is `202 Accepted` and the collection runs in a background task. Therefore, a robust workflow must not treat that response as completion. Use an HTTP Request node to start the run, then poll `GET https://<render-service>.onrender.com/api/monitoring` with a bounded wait/retry loop until the run completes or times out. After completion, use an authenticated HTTP Request node for `POST https://<render-service>.onrender.com/internal/send-daily-digest`; optionally call `/internal/send-run-report` if that separate report is desired. The application owns Telegram delivery for these endpoints; do not add an extra Telegram send for the same digest. Send `X-Radar-Token` from n8n secret/credential storage and configure the same `RADAR_TOKEN` on Render. Add failure handling/alerting in n8n as needed.

The code does not persist the internal trigger's in-memory queued/running state across restarts, and `/api/monitoring` reflects recorded run artifacts. Validate the polling logic against real hosted behavior before relying on it; the repository does not include a ready-made n8n workflow or confirm that this automation is active.

## Render deployment (not yet verified)

There is no `render.yaml`, Dockerfile or Procfile in the inspected repository. Deployment is therefore a manual setup and is not claimed to be complete. Connect the GitHub repository in Render, create a Python web service, and configure the build/start settings. Build command (Render build setting):

```text
pip install -r requirements.txt
```

Start command:

```text
uvicorn dashboard.app:app --host 0.0.0.0 --port $PORT
```

Set the environment variables needed by the deployed features: `GROQ_API_KEY`, optionally `GROQ_MODEL`, `FUNDING_RADAR_GROQ_MAX_RETRIES`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `RADAR_TOKEN`, and `FUNDING_RADAR_DB`. Use a generated private value for `RADAR_TOKEN`; never put secrets in GitHub or workflow exports. Configure the Render health check path as `/health`.

**SQLite persistence:** the default project directory database is not a safe assumption for durable hosted storage. The service needs a persistent disk mounted at a stable path, with `FUNDING_RADAR_DB` set to a database file under that mount and the same path used by the API and pipeline. Confirm that the selected Render plan supports the required persistent disk and backup policy. SQLite persistence is not solved by Render Free, and this repository contains no verified Render disk configuration. No Render service, URL, health check or deployment has been verified as live.

## Database, backups and logs

SQLite is accessed with `sqlite3`; SQLAlchemy is not used. The schema includes schemes/opportunities, eligibility and evidence, opportunity lifecycle/change events, notification delivery state, provider metadata and daily digest claims/membership. Database initialization/migrations are additive; back up before schema changes. Do not copy an actively written database file as a backup. Stop collection and use SQLite's online backup API:

```powershell
New-Item -ItemType Directory -Force data\backups | Out-Null
.\.venv\Scripts\python.exe -c "import sqlite3; src=sqlite3.connect('funding_radar.db'); dst=sqlite3.connect('data/backups/funding_radar-manual.db'); src.backup(dst); dst.close(); src.close()"
```

If `FUNDING_RADAR_DB` is set, substitute its actual path as the source. Protect backups because they contain collected records. Hosted backups and restore procedures must be configured for the chosen persistent storage; they are not provided automatically by this code.

Pipeline run state and diagnostics are written under `data/pipeline_runs/`; additional discovery/diagnostic artifacts may be under `data/`. Review these files and the service's standard output/error logs when investigating failed runs. Monitoring redacts credential-like fields and local paths, but still treat operational output as internal data.

## Security and operational notes

- Keep `.env`, API credentials, Telegram credentials, `RADAR_TOKEN`, and database/backups out of version control. `.gitignore` excludes `.env` and `*.db` files.
- Use a long random `RADAR_TOKEN`, compare it only through secret storage, and rotate it if exposed. Internal routes use constant-time token comparison; the read-only API routes are unauthenticated.
- Use HTTPS for n8n-to-Render requests. Do not put tokens in URL query strings, screenshots, workflow notes or exported workflows.
- Scraping is subject to provider availability, robots rules, page changes and source terms. Respect each official provider's requirements and review source failures.
- `/health` is an application/status summary, not an external dependency probe. `/api/monitoring` uses local run records and delivery state.
- Telegram digest delivery tracks claims in SQLite. Confirmed sends are not sent again for the same IST date; confirmed failures may be retried. Uncertain outcomes are quarantined for manual review, so delivery is at-most-once for uncertain transport outcomes, not exactly-once. Messages exceeding the implementation's 4,000-character safety limit fail rather than being silently truncated.
- The Windows scheduled-task helper prints setup instructions; it does not register a task. On Windows, its 09:00 schedule uses host local time. The n8n Cloud schedule is configured separately in `Asia/Kolkata`.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Pipeline exits before discovery | Set `GROQ_API_KEY`; check `FUNDING_RADAR_GROQ_MAX_RETRIES` is an integer from 0 to 5. |
| No Telegram delivery | Configure both Telegram variables; inspect run diagnostics and notification state. Normal CLI runs send notifications unless `--no-notifications` is set; the internal scheduled collection disables notifications and uses the digest endpoint separately. |
| Internal endpoint returns `503` | `RADAR_TOKEN` is not configured, or Telegram settings are missing for a Telegram endpoint. |
| Internal endpoint returns `401` | Verify the n8n `X-Radar-Token` secret matches the Render `RADAR_TOKEN`; do not print either value while debugging. |
| Trigger returns `409` | A run is already queued or running. Wait and inspect `/api/monitoring`. |
| Dashboard appears empty or stale | Confirm pipeline and dashboard share `FUNDING_RADAR_DB`; inspect run artifacts and `/api/monitoring`. |
| Render loses records after restart | Verify a persistent disk is attached and `FUNDING_RADAR_DB` points inside its mount; confirm the plan supports persistence. |
| Provider discovery fails or finds no calls | Check provider reachability, current page layout, source registry URL and recorded provider diagnostics. Coverage is not guaranteed. |

## Repository layout

```text
.
├── config/                 # Curated provider registry and legacy source list
├── dashboard/              # FastAPI application and HTML dashboard
├── data/                   # Runtime reports, run diagnostics and local artifacts
├── docs/                   # Operations and n8n setup notes
├── ml/                     # Experimental classifier, evaluation and shadow modules
├── models/                 # Opportunity data model
├── notifications/          # Telegram notifier
├── radar_patch/            # Classification, extraction pipeline, state and migrations
├── reports/                # Evaluation and audit reports
├── scrapers/               # Provider page scraping and parsing
├── scripts/                # Windows pipeline/scheduled-task helpers
├── services/               # Discovery, Groq, change tracking, provider health and clients
├── storage/                # SQLite schema, connections and persistence helpers
├── tests/                  # Unit and integration tests
├── main.py                 # CLI and pipeline orchestration
├── requirements.txt        # Pinned Python dependencies
├── .env.example            # Blank environment-variable template
└── README.md
```

Local `.env`, SQLite databases, backups, virtual environments, caches and generated runtime files may also exist in a developer checkout; they are excluded from the documented source layout and must not be committed as secrets or local state.


