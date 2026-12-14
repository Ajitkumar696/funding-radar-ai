# Funding Radar AI

**An AI-powered funding opportunity discovery and monitoring platform for India and international research ecosystems.**

Funding Radar AI monitors official government portals, research organisations, startup agencies, innovation programmes and international funding providers. It discovers funding announcements, classifies candidate pages, extracts structured information using Groq, validates evidence, tracks changes and presents opportunities through a dashboard and API.

The platform is designed to help researchers, startups, universities, entrepreneurs and research organisations discover funding opportunities without manually checking multiple websites every day.

> **Important:** Provider registration does not guarantee successful crawling or the existence of an active funding opportunity. Only individually verified announcements with sufficient supporting evidence should be treated as confirmed opportunities.

---

## Table of Contents

- [Project Overview](#project-overview)
- [Core Features](#core-features)
- [System Architecture](#system-architecture)
- [Technology Stack](#technology-stack)
- [Funding Provider Coverage](#funding-provider-coverage)
- [AI-Powered Extraction](#ai-powered-extraction)
- [Opportunity Verification](#opportunity-verification)
- [Database Architecture](#database-architecture)
- [Dashboard and API](#dashboard-and-api)
- [Notifications](#notifications)
- [Automation](#automation)
- [Installation](#installation)
- [Environment Variables](#environment-variables)
- [Running the Application](#running-the-application)
- [Testing](#testing)
- [Deployment](#deployment)
- [Project Structure](#project-structure)
- [Data Quality and Provider Reliability](#data-quality-and-provider-reliability)
- [Security](#security)
- [Known Limitations](#known-limitations)
- [Future Improvements](#future-improvements)

---

## Project Overview

Funding Radar AI addresses the problem of fragmented funding information.

Funding announcements are distributed across government departments, research councils, biotechnology agencies, startup missions, universities and international funding organisations.

Manually monitoring these sources is time-consuming and makes it easy to miss application deadlines.

Funding Radar AI provides an automated monitoring pipeline:

1. Discover official funding announcements.
2. Identify relevant listing pages and individual calls.
3. Classify pages using deterministic rules.
4. Extract structured information using Groq.
5. Validate dates, URLs, amounts and supporting evidence.
6. Detect duplicate announcements.
7. Store verified information and change history.
8. Display available opportunities through a dashboard and API.
9. Deliver eligible notifications through Telegram.

The system prioritises evidence-backed funding announcements rather than simply collecting every page containing the words grant, fellowship or funding.

## Core Features

| Feature | Description |
|---|---|
| Multi-provider monitoring | Monitors configured Indian and international funding providers. |
| Official-source discovery | Discovers announcements from provider websites and supported listing pages. |
| AI extraction | Uses Groq to extract structured opportunity information. |
| Evidence validation | Checks extracted details against source evidence. |
| Deadline tracking | Tracks opening dates, closing dates and opportunity status. |
| Duplicate detection | Uses canonical identity and source information to avoid duplicate records. |
| Change tracking | Records meaningful changes to opportunity information. |
| Provider monitoring | Tracks provider failures, health and discovery diagnostics. |
| Review queue | Separates uncertain records and discovery issues for manual inspection. |
| Dashboard | Provides opportunity search, analytics and monitoring. |
| Telegram integration | Supports notifications and daily funding digests. |
| Automation support | Supports scheduled execution through authenticated API endpoints and n8n Cloud. |
| Experimental ML | Provides optional advisory classification and shadow evaluation. |

---

## System Architecture

```mermaid
flowchart TD
    A["Provider Registry"] --> B["Registry Discovery"]
    B --> C["Official Website Scrapers"]
    C --> D["Page Discovery"]
    D --> E["Candidate Classification"]
    E --> F["Groq AI Extraction"]
    F --> G["Structured Opportunity Data"]
    G --> H["Evidence and URL Validation"]
    H --> I{"Verification Result"}
    I -->|Verified| J["Opportunity Persistence"]
    I -->|Uncertain| K["Review Queue"]
    I -->|Not Relevant| L["Rejected Candidate"]
    J --> M["Database"]
    M --> N["Canonical Matching"]
    N --> O["Change Tracking"]
    O --> P["Daily Digest"]
    P --> Q["Telegram"]
    M --> R["FastAPI Dashboard"]
    M --> S["Analytics and API"]
    T["n8n Cloud Scheduler"] --> U["Authenticated Internal API"]
    U --> B
    U --> P
```

### Main processing stages

**1. Provider registry**

The curated provider registry is maintained in:

`config/provider_registry.yaml`

It contains provider IDs, official URLs, categories, supported funding types and discovery information.

**2. Discovery**

The discovery layer identifies relevant pages and links from configured official sources.

Main implementation:

- `services/registry_discovery.py`
- `scrapers/`
- Source-specific discovery clients

**3. Classification**

Rule-based classification helps distinguish individual funding calls from:

- General programme descriptions
- Scheme guidelines
- Recruitment advertisements
- Historical announcements
- Generic news articles
- Irrelevant notices

**4. AI extraction**

Groq extracts structured opportunity information from eligible candidate pages and supporting documents.

**5. Verification**

Extracted information is checked against source evidence, URLs, dates and other validation rules.

**6. Persistence and change tracking**

Verified records are stored and matched against existing opportunities. Meaningful changes are recorded as events.

**7. Delivery and presentation**

The dashboard, API and Telegram integration consume persisted opportunity information.

---

## Technology Stack

| Component | Technology |
|---|---|
| Programming language | Python |
| AI extraction | Groq API |
| AI model | Configurable through `GROQ_MODEL` |
| Backend | FastAPI |
| Database | SQLite and Neon PostgreSQL integration |
| Database access | Python `sqlite3` and PostgreSQL-compatible database integration |
| Web scraping | Python HTTP clients and HTML parsing |
| PDF extraction | pypdf |
| Configuration | YAML and environment variables |
| Testing | pytest |
| Dashboard | HTML, CSS and JavaScript |
| Notifications | Telegram Bot API |
| Workflow automation | n8n Cloud |
| Hosting | Render |

The application uses Python's built-in SQLite support for local storage. SQLAlchemy is not required by the SQLite implementation.

---

## Funding Provider Coverage

The curated provider registry is maintained in:

`config/provider_registry.yaml`

The project monitors providers across three broad categories.

### Indian national providers

| Provider ID | Organisation |
|---|---|
| `IN-NAT-ANRF` | Anusandhan National Research Foundation |
| `IN-NAT-DST` | Department of Science and Technology |
| `IN-NAT-BIRAC` | Biotechnology Industry Research Assistance Council |
| `IN-NAT-DBT` | Department of Biotechnology |
| `IN-NAT-ICAR` | Indian Council of Agricultural Research |
| `IN-NAT-CSIR` | Council of Scientific and Industrial Research |
| `IN-NAT-MEITY` | Ministry of Electronics and Information Technology |

### Indian state providers

| Provider ID | Organisation |
|---|---|
| `IN-OD-STARTUP-ODISHA` | Startup Odisha |
| `IN-MH-MSINS` | Maharashtra State Innovation Society |

### International providers

| Provider ID | Organisation |
|---|---|
| `US-NSF` | U.S. National Science Foundation |
| `US-NIH` | U.S. National Institutes of Health |
| `UK-UKRI` | UK Research and Innovation |
| `EU-EC-RESEARCH` | European Commission Research and Innovation |
| `JP-JSPS` | Japan Society for the Promotion of Science |
| `GB-WELLCOME` | Wellcome |

**Provider coverage is not equivalent to successful discovery.** Each provider has its own website structure, access restrictions, announcement formats and update frequency.

The registry also contains official funding URLs, supported funding categories and discovery metadata.

The legacy source configuration is:

`config/sources.yaml`

The curated provider registry is the primary configuration for registry-based discovery.

### Provider-specific reliability

Some providers may experience:

- HTTP 403 restrictions
- TLS or SSL errors
- Robots.txt restrictions
- Website redesigns
- Dynamic JavaScript rendering
- Missing or inconsistent PDF links
- Historical or expired announcements

For example, ICAR discovery must use authorized official publication channels. DBT discovery must account for its newer official website and announcement structure. Startup Odisha notices must be distinguished from actual funding calls.

A provider should not be marked healthy simply because it exists in the registry.

---

## AI-Powered Extraction

Funding Radar AI uses Groq to extract structured information from funding announcements.

The model can be configured using:

`GROQ_MODEL`

The extraction layer aims to identify:

| Field | Description |
|---|---|
| Opportunity title | Name of the funding announcement |
| Provider | Issuing government or research organisation |
| Funding category | Grant, fellowship, startup support, collaboration, etc. |
| Description | Summary of the funding opportunity |
| Opening date | Application opening date |
| Closing date | Application deadline |
| Funding amount | Available financial support, when stated |
| Applicant eligibility | Eligible applicants or organisations |
| Application URL | Official application destination |
| Source URL | Official announcement or supporting document |
| Evidence | Supporting source text and quotations |

The extractor does not independently establish whether a funding announcement is genuine or currently open.

Its output must pass deterministic validation.

### AI processing principles

- Missing information should not be invented.
- Unsupported amounts should remain unknown.
- Unsupported deadlines should not be guessed.
- Evidence should support the extracted fields.
- Generic programme pages should not automatically become individual funding opportunities.
- Uncertain results should remain reviewable.

---

## Opportunity Verification

Funding Radar AI separates discovered pages from verified funding opportunities.

A page can be successfully downloaded without containing an actual funding call.

The verification pipeline evaluates:

1. Funding relevance.
2. Individual-call evidence.
3. Source authenticity.
4. Application destination.
5. Deadline evidence.
6. Funding amount evidence, when available.
7. Extracted quotation support.
8. Duplicate identity.
9. Opportunity lifecycle and status.

### Opportunity classification

The system distinguishes between:

- Verified opportunities
- Uncertain candidates
- Review-required records
- Irrelevant pages
- Expired announcements
- Upcoming opportunities
- Currently open opportunities

An opportunity should only be described as open when its available date evidence supports that conclusion.

Programme pages, guidelines and general scheme descriptions should not be presented as active application calls without individual-call evidence.

---

## Database Architecture

Funding Radar AI uses SQLite for local operation and includes Neon PostgreSQL integration for hosted data storage.

### Local database

SQLite is accessed using Python's built-in `sqlite3` module.

The default local database path is:

`funding_radar.db`

It can be changed using:

`FUNDING_RADAR_DB`

### Production database

Neon PostgreSQL is used as the production database in the hosted architecture.

The production database contains application records such as:

- Opportunities
- Provider metadata
- Evidence
- Eligibility information
- Opportunity lifecycle state
- Change events
- Notification delivery state
- Daily digest claims
- Applicant profile information
- Review and operational metadata

The database schema has evolved as the application has developed.

SQLite and Neon must not be assumed to be automatically synchronised. The production database is the source of truth for hosted records.

### Database safety

- Back up the database before schema changes.
- Never reset the production database to resolve local development issues.
- Do not delete opportunities merely because their titles appear similar.
- Preserve distinct official opportunity identifiers.
- Verify migration compatibility before applying schema changes.
- Use the supported application database integration instead of manually editing production tables.

For SQLite backups, use the SQLite online backup API rather than copying an actively written database file.

Example:

```powershell
New-Item -ItemType Directory -Force data\backups | Out-Null

python -c "import sqlite3; src=sqlite3.connect('funding_radar.db'); dst=sqlite3.connect('data/backups/funding_radar-backup.db'); src.backup(dst); dst.close(); src.close()"
```

Replace the source path when `FUNDING_RADAR_DB` is configured.

---

## Dashboard and API

The dashboard is implemented using FastAPI.

Main files:

- `dashboard/app.py`
- `dashboard/dashboard.html`

The dashboard provides access to stored opportunities and operational information.

### Public routes

| Method | Endpoint | Description |
|---|---|---|
| GET | `/` | Dashboard interface |
| GET | `/health` | Application health and recorded pipeline status |
| GET | `/api/monitoring` | Pipeline runs, provider failures and monitoring information |
| GET | `/api/provider-status` | Provider health and discovery status |
| GET | `/api/opportunity-filters` | Available opportunity filter values |
| GET | `/api/opportunities` | Funding opportunity records |
| GET | `/api/analytics` | Opportunity analytics |
| GET | `/api/review-queue` | Review and deduplication queue |
| GET | `/api/estimated-windows` | Estimated programme windows, when available |
| GET | `/api/events` | Opportunity change history |
| GET | `/docs` | FastAPI OpenAPI documentation |

### Opportunity filters

`GET /api/opportunities` supports filters including:

- `status`
- `agency`
- `limit`
- `search`
- `category`
- `verification`
- `classification`
- `deadline`
- `available_only`

The API supports pagination/count reporting through the `X-Total-Count` response header.

### Provider monitoring

The provider monitoring interface is designed to show:

- Provider identity
- Health state
- Last failure
- Retry information
- Failure count
- Review count
- Notice information
- Relevant source links

Provider health represents recorded checks and discovery diagnostics. It should not be interpreted as a guarantee that every individual funding call has been discovered.

### Authentication

Read-only dashboard and API routes are publicly accessible unless protected externally.

Internal endpoints require:

`X-Radar-Token`

The token must match `RADAR_TOKEN`.

An unset internal token configuration returns `503`. An invalid token returns `401`.

---

## Notifications

Funding Radar AI supports Telegram integration.

The notifier is designed to deliver eligible funding information rather than every discovered webpage.

Telegram configuration requires:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`

### Notification capabilities

- Daily funding digest
- Currently open verified opportunity report
- Categorised funding announcements
- Opportunity change notifications, where supported by the configured pipeline

The scheduled internal collection endpoint disables automatic notification sending during collection. The daily digest endpoint handles delivery separately.

### Delivery safety

The application tracks notification and digest delivery state in its database.

It avoids repeatedly sending confirmed deliveries for the same India Standard Time date.

Uncertain transport outcomes are quarantined for manual review rather than blindly retried.

Messages exceeding the implementation's safety limit should fail instead of being silently truncated.

---

## Automation

Funding Radar AI supports external scheduling through authenticated FastAPI endpoints.

n8n Cloud can be used to schedule daily collection.

### Recommended schedule

| Setting | Value |
|---|---|
| Platform | n8n Cloud |
| Trigger | Schedule Trigger |
| Frequency | Daily |
| Time | 09:00 |
| Timezone | Asia/Kolkata |

### Internal endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/internal/run-daily` | Start daily collection |
| POST | `/internal/send-daily-digest` | Send the daily digest |
| POST | `/internal/send-run-report` | Send the latest run report |

All internal endpoints require the `X-Radar-Token` header.

### Recommended n8n workflow

```mermaid
flowchart TD
    A["Daily Schedule: 09:00 IST"] --> B["Start Collection"]
    B --> C["POST /internal/run-daily"]
    C --> D["Wait and Poll Monitoring API"]
    D --> E{"Run Completed?"}
    E -->|No| F["Wait and Retry"]
    F --> D
    E -->|Yes| G["POST /internal/send-daily-digest"]
    G --> H["Optional Run Report"]
    H --> I["Workflow Complete"]
```

The collection endpoint returns `202 Accepted` because processing runs in the background.

A `202` response does not mean collection has finished.

The automation must poll the monitoring endpoint with bounded retries and handle failures and timeouts.

Do not add an additional Telegram node that duplicates a digest already sent by the application.

The repository does not itself guarantee that a scheduled n8n workflow has been configured or is running.

---

## Installation

### Requirements

- Python 3.10 or later
- Git
- Windows PowerShell, Linux or macOS
- Groq API key for normal AI extraction
- Telegram bot credentials for notifications
- Neon credentials when using the hosted database integration

### Clone the repository

```bash
git clone https://github.com/Ajitkumar696/funding-radar-ai.git

cd funding-radar-ai
```

### Create a virtual environment

Windows PowerShell:

```powershell
py -3 -m venv .venv

.\.venv\Scripts\Activate.ps1
```

Linux/macOS:

```bash
python3 -m venv .venv

source .venv/bin/activate
```

### Install dependencies

```bash
python -m pip install --upgrade pip

pip install -r requirements.txt
```

### Configure environment variables

Copy the example file:

```powershell
Copy-Item .env.example .env
```

Edit `.env` locally.

Never commit credentials or share their values publicly.

---

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `GROQ_API_KEY` | For AI extraction | Groq API credential |
| `GROQ_MODEL` | Optional | Configured Groq model |
| `FUNDING_RADAR_GROQ_MAX_RETRIES` | Optional | Bounded retry setting for transient Groq failures |
| `TELEGRAM_BOT_TOKEN` | For Telegram | Telegram bot credential |
| `TELEGRAM_CHAT_ID` | For Telegram | Telegram destination |
| `RADAR_TOKEN` | For internal API | Shared authentication token |
| `FUNDING_RADAR_DB` | Optional | Local SQLite database path |
| `DATABASE_URL` | If required by the configured Neon integration | PostgreSQL connection configuration |
| `FUNDING_RADAR_ML_SHADOW` | Optional | Enables experimental ML shadow mode |

The exact environment variables depend on the configured runtime and database integration.

For hosted deployment, configure secrets in the hosting provider rather than committing them to GitHub.

---

## Running the Application

### Run the collection pipeline

```powershell
python main.py
```

The pipeline can make external provider and Groq requests. Depending on the configuration, it may also send Telegram notifications.

Use the following options where supported:

```powershell
python main.py --preview
```

Preview discovery and classification without performing normal persistence, Groq extraction or Telegram actions.

```powershell
python main.py --no-notifications
```

Run collection without sending notifications.

```powershell
python main.py --provider IN-NAT-ANRF --preview
```

Preview a specific provider.

Additional supported options include:

- `--provider`
- `--max-pages-per-provider`
- `--max-groq-calls`
- `--preview`
- `--no-notifications`

Run `python main.py --help` to inspect the current CLI options.

### Start the dashboard

```powershell
python -m uvicorn dashboard.app:app --host 127.0.0.1 --port 8000
```

Open:

http://127.0.0.1:8000

For local development, binding to `127.0.0.1` is recommended.

---

## Testing

The project uses pytest for automated testing.

Run the complete test suite:

```powershell
python -m pytest -q
```

Run an individual test file:

```powershell
python -m pytest -q tests/test_funding_scraper.py
```

Run with detailed output:

```powershell
python -m pytest -v
```

### Testing principles

Tests should cover:

- Provider registry loading
- URL validation
- Robots-aware discovery
- Scraper error handling
- Candidate classification
- Groq extraction validation
- Deadline and date handling
- PDF extraction
- Canonical opportunity matching
- Duplicate handling
- Database persistence
- Change tracking
- Notification safety
- Dashboard routes
- Provider health
- Review queue behaviour
- API authentication

External provider availability should not be required for deterministic unit tests.

Mock external HTTP requests and AI responses where appropriate.

A test result should only be reported after the corresponding test command has actually been executed.

---

## Deployment

### Render

The existing hosted application uses Render.

The web service should use:

**Build command**

```bash
pip install -r requirements.txt
```

**Start command**

```bash
uvicorn dashboard.app:app --host 0.0.0.0 --port $PORT
```

**Health check**

```text
/health
```

Configure environment variables in the Render service dashboard.

The deployment must use the correct database configuration and persistent storage strategy.

### Database persistence

SQLite files stored in temporary hosting storage may be lost after restarts or redeployments.

If SQLite is used in production, it requires persistent storage mounted at a stable path and `FUNDING_RADAR_DB` configured accordingly.

If Neon PostgreSQL is used, verify that the hosted application is using the intended production database integration.

Do not assume that a successful deployment means the database is correctly configured or persistent.

### Deployment verification

After deployment, verify:

1. The service responds successfully.
2. `/health` returns the expected status.
3. The dashboard loads.
4. Opportunity API requests return valid data.
5. Provider monitoring endpoints work.
6. The database contains the expected records.
7. Internal authentication works.
8. No secrets appear in logs or responses.
9. n8n can reach the service over HTTPS.

Deployment status should be confirmed from the live service, not inferred from the existence of configuration files.

---

## Data Quality and Provider Reliability

Reliable opportunity discovery is more important than simply increasing the number of scraped pages.

The project follows several data-quality principles:

### Official-source preference

Use official provider websites and authorised publication channels.

### Evidence-backed records

Opportunity details must be supported by the announcement or official documents.

### Deterministic dates

Use explicit source dates for opening and closing dates. Do not let an LLM guess deadlines.

### Correct classification

Do not classify every programme page, notice, guideline or PDF as an active funding opportunity.

### Canonical identity

Use reliable identifiers and canonical URLs to prevent duplicate records.

Different official grant identifiers must remain separate even when their titles look similar.

### Provider health

Distinguish between:

- Healthy
- Degraded
- Blocked
- Failed
- Not recently checked

A provider with an access failure should not be silently reported as healthy.

### Review queue

Uncertain candidates and data-quality problems should remain reviewable rather than being converted into verified opportunities.

### Access restrictions

The system must respect:

- Robots.txt
- TLS certificate validation
- Official website access restrictions
- Rate limits
- Source terms and conditions

It must not bypass access controls to force discovery.

---

## Security

Security practices include:

- Keep `.env` outside version control.
- Never expose Groq or Telegram credentials.
- Protect internal API routes using `RADAR_TOKEN`.
- Use HTTPS for external automation.
- Store production database credentials in secure environment configuration.
- Restrict access to database backups.
- Avoid exposing sensitive diagnostic information through public endpoints.
- Validate URLs and allowed hosts before downloading documents.
- Do not bypass TLS or robots restrictions.
- Back up production data before migrations.

Read-only API endpoints are not automatically private. Apply external authentication or access restrictions if the collected data should not be publicly accessible.

---

## Known Limitations

Funding Radar AI is an evolving prototype. Its results depend on the reliability and structure of external sources.

Current limitations include:

1. Some providers restrict automated access.
2. Dynamic JavaScript websites may require specialised discovery.
3. Provider website redesigns can break scrapers.
4. Some official documents contain incomplete or inconsistent dates.
5. Not every discovered programme has an individual active call.
6. PDF extraction quality depends on the source document.
7. AI extraction may require manual review.
8. Estimated programme windows are not guaranteed application deadlines.
9. Experimental ML modules are advisory and cannot independently approve notifications.
10. External scheduling and database persistence must be verified in the deployed environment.
11. A provider being registered does not guarantee current opportunity coverage.
12. Notification delivery depends on Telegram availability and configuration.

---

## Future Improvements

Planned development areas include:

- Improved listing-page-first provider discovery.
- Better official API integrations.
- Robust JavaScript-rendered website support.
- Expanded ICAR and DBT source discovery.
- Improved state-level funding coverage.
- More comprehensive provider health diagnostics.
- Stronger opportunity classification and evidence auditing.
- Better PDF and document extraction.
- More accurate deadline and lifecycle tracking.
- Expanded automated data-quality evaluation.
- ML-assisted classification evaluation.
- Improved applicant-profile filtering.
- More comprehensive notification personalisation.
- Operational dashboards and provider coverage reporting.

Machine learning will remain advisory until its accuracy and reliability are demonstrated through evaluation.

---

## Repository Structure

```text
funding-radar-ai/
│
├── config/
│   ├── provider_registry.yaml
│   └── sources.yaml
│
├── dashboard/
│   ├── app.py
│   └── dashboard.html
│
├── data/
│   ├── pipeline_runs/
│   └── runtime diagnostics
│
├── docs/
│   └── deployment and automation documentation
│
├── ml/
│   └── experimental ML modules
│
├── models/
│   └── opportunity.py
│
├── notifications/
│   └── Telegram integration
│
├── radar_patch/
│   └── extraction, classification and tracking logic
│
├── reports/
│   └── evaluation and audit reports
│
├── scrapers/
│   └── provider-specific scraping logic
│
├── scripts/
│   └── automation and utility scripts
│
├── services/
│   ├── registry_discovery.py
│   ├── provider health
│   └── supporting services
│
├── storage/
│   └── database and persistence logic
│
├── tests/
│   └── automated test suite
│
├── main.py
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md
```

---

## Project Goals

Funding Radar AI aims to become a reliable funding intelligence platform that reduces the effort required to monitor government, research and startup funding opportunities.

Its central objective is:

**Discover genuine funding opportunities, verify them using official evidence, track important changes and deliver timely information.**

The quality of an opportunity is more important than the number of pages collected.

---

## Author

**Ajit Kumar Panigrahi**

GitHub: [Ajitkumar696](https://github.com/Ajitkumar696)

Repository: [Funding Radar AI](https://github.com/Ajitkumar696/funding-radar-ai)

---

*Funding Radar AI — Discover. Verify. Track. Fund.*
