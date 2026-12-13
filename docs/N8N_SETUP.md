# n8n Cloud Trigger Setup

Funding Radar's Python API owns collection, Groq extraction, deterministic verification, SQLite persistence, deduplication, and Telegram delivery. n8n only starts the existing Python pipeline.

## One workflow

Configure one workflow:

`Manual Trigger → HTTP Request`

Set the HTTP Request node to:

- Method: `POST`
- URL: `https://<active-cloudflare-tunnel>/internal/run-daily`
- Header name: `X-Radar-Token`
- Header value: store the `RADAR_TOKEN` value as an n8n secret/credential.
- Request body: none
- Expected response: HTTP `202 Accepted`

The API queues the existing `run_pipeline()` function. HTTP 202 confirms acceptance only; it does not mean collection has finished. Check `/health` and `/api/monitoring` for run status. Python sends the configured Telegram digest; do not add a Telegram node to this workflow.

The API process and Cloudflare tunnel must remain running for n8n to reach the local service. Start the API from the project directory with:

```powershell
.\.venv\Scripts\python.exe -m uvicorn dashboard.app:app --host 127.0.0.1 --port 8000
```

## Schedule later

To automate after manually validating the workflow, replace Manual Trigger with Schedule Trigger:

- Timezone: `Asia/Kolkata`
- Frequency: Daily
- Time: `09:00`

Keep the local API server and Cloudflare tunnel running. Store tokens in n8n's credential/secret storage, never in workflow notes or exported JSON.
