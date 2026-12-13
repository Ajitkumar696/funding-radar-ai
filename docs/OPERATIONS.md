# Funding Radar AI operations

## Manual run

From PowerShell, run from the project directory:

```powershell
Set-Location 'C:\Users\Ajit Kumar\OneDrive\Desktop\coading ninja\newproject\mldl\fdetect'
.\.venv\Scripts\python.exe main.py
```

The normal run keeps its existing defaults: all registry providers, up to 3 discovered detail pages per provider, up to 5 logical Groq calls, and Telegram delivery when both Telegram settings are configured. Use the following controls only when intentional:

```powershell
# Preview discovery for one provider. It still makes bounded HTTP requests to that provider,
# but does not initialize/write SQLite, call Groq, or send Telegram.
.\.venv\Scripts\python.exe main.py --provider IN-NAT-BIRAC --max-pages-per-provider 3 --preview

# Normal persistence/extraction for one provider, with Telegram explicitly disabled.
.\.venv\Scripts\python.exe main.py --provider IN-NAT-BIRAC --max-pages-per-provider 3 --max-groq-calls 2 --no-notifications
```

`--provider` can be repeated. Unknown provider IDs are rejected. Preview run-state and diagnostics files are still written under the selected run-state directory; preview does not write SQLite.

The pipeline uses a Windows process lock. Per-run state and diagnostics are written under `data/pipeline_runs/`. A process crash leaves a run marked `running`; the next run changes that record to `interrupted` and does not replay work whose external side effects are uncertain. Groq transient retries are bounded by `FUNDING_RADAR_GROQ_MAX_RETRIES` (default 2, maximum 5).

## Dashboard

```powershell
Set-Location 'C:\Users\Ajit Kumar\OneDrive\Desktop\coading ninja\newproject\mldl\fdetect'
.\.venv\Scripts\python.exe -m uvicorn dashboard.app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`. The current `/health` endpoint reports API availability only; it does not yet report pipeline or Telegram health.

## Optional Windows daily task

The setup preview verifies that the Windows machine timezone is `India Standard Time` before printing the 09:00 schedule command. It refuses to print a misleading IST command for another timezone. The scheduled wrapper sets the project working directory, uses the project virtualenv, and captures stdout/stderr under `data/logs/`.

```powershell
Set-Location 'C:\Users\Ajit Kumar\OneDrive\Desktop\coading ninja\newproject\mldl\fdetect'
.\scripts\Show-ScheduledTaskSetup.ps1
```

The script only prints instructions; it does not register or activate a task. After reviewing the printed command and explicitly deciding to enable automation, run it in an elevated PowerShell window. Check with `schtasks.exe /Query /TN "Funding Radar AI Daily" /V /FO LIST`; disable with `schtasks.exe /Change /TN "Funding Radar AI Daily" /DISABLE`; delete with `schtasks.exe /Delete /TN "Funding Radar AI Daily" /F`.

Scheduled executions load configured `.env` values through the existing application startup path and write run records to `data/pipeline_runs/`. Do not enable the task until provider access, credentials, notification behavior, and recovery have been reviewed. The database-specific OS lock prevents concurrent runs targeting the same resolved SQLite path, even when callers choose different run-state directories.

## SQLite backup

Before schema changes or operational recovery, use SQLite's online backup API rather than copying an actively written database file. Stop the pipeline first, then run a backup from PowerShell (replace the destination if retaining dated backups):

```powershell
New-Item -ItemType Directory -Force data\backups | Out-Null
\.venv\Scripts\python.exe -c "import sqlite3; src=sqlite3.connect('funding_radar.db'); dst=sqlite3.connect('data/backups/funding_radar-manual.db'); src.backup(dst); dst.close(); src.close()"
```

The example uses the default database path; if `FUNDING_RADAR_DB` points elsewhere, use that configured path as the source. Keep backups access-controlled because they contain collected opportunity records.
