import json
import threading

import pytest

import main


def test_run_pipeline_records_unique_completed_runs_and_keeps_diagnostics(tmp_path, monkeypatch):
    diagnostics = []
    def fake_run(db_path, pages, calls, *, run_id, diagnostics_path, **kwargs):
        diagnostics_path.write_text(json.dumps({"run_id": run_id, "failed": []}), encoding="utf-8")
        diagnostics.append(diagnostics_path)
        return {"failed": 0, "skipped": 0, "persisted": 1}
    monkeypatch.setattr(main, "_run_pipeline", fake_run)
    first = main.run_pipeline(db_path=tmp_path / "test.db", state_dir=tmp_path, max_groq_calls=0)
    second = main.run_pipeline(db_path=tmp_path / "test.db", state_dir=tmp_path, max_groq_calls=0)
    assert first["run_id"] != second["run_id"]
    for result in (first, second):
        state = json.loads((tmp_path / f"{result['run_id']}.json").read_text(encoding="utf-8"))
        assert state["outcome"] == "completed"
        assert state["started_at"] and state["completed_at"]
        assert state["duration_seconds"] >= 0
        assert json.loads((tmp_path / f"{result['run_id']}-diagnostics.json").read_text(encoding="utf-8"))["run_id"] == result["run_id"]
    assert len(diagnostics) == 2


def test_run_pipeline_records_failure_without_marking_success(tmp_path, monkeypatch):
    def fail(*args, **kwargs): raise RuntimeError("injected interruption")
    monkeypatch.setattr(main, "_run_pipeline", fail)
    with pytest.raises(RuntimeError, match="injected interruption"):
        main.run_pipeline(db_path=tmp_path / "test.db", state_dir=tmp_path)
    records = list(tmp_path.glob("*.json"))
    state = json.loads(records[0].read_text(encoding="utf-8"))
    assert state["outcome"] == "failed"
    assert state["completed_at"] and state["duration_seconds"] >= 0
    assert state["failed"][0]["error"] == "RuntimeError: pipeline execution failed"
    assert "injected interruption" not in records[0].read_text(encoding="utf-8")


def test_run_lock_rejects_overlapping_run(tmp_path):
    with main.WindowsRunLock(tmp_path / "pipeline.lock"):
        with pytest.raises(main.PipelineAlreadyRunning):
            with main.WindowsRunLock(tmp_path / "pipeline.lock"):
                pass


def test_next_run_marks_previous_running_record_interrupted(tmp_path, monkeypatch):
    stale = {"run_id": "old", "started_at": "2026-12-09T00:00:00+00:00", "outcome": "running"}
    (tmp_path / "old.json").write_text(json.dumps(stale), encoding="utf-8")
    monkeypatch.setattr(main, "_run_pipeline", lambda *a, **k: {"failed": 0, "skipped": 0})
    main.run_pipeline(db_path=tmp_path / "test.db", state_dir=tmp_path, max_groq_calls=0)
    recovered = json.loads((tmp_path / "old.json").read_text(encoding="utf-8"))
    assert recovered["outcome"] == "interrupted"
    assert "not replayed" in recovered["failure_reason"]


def test_preview_selects_provider_without_database_groq_or_telegram(tmp_path, monkeypatch):
    db = tmp_path / "must-not-exist.sqlite3"
    provider = {"provider_id": "fixture-provider", "provider_name": "Fixture Agency",
                "verification_status": "verified", "url": "https://fixture.test/funding",
                "official_homepage": "https://fixture.test/",
                "official_funding_page": "https://fixture.test/funding",
                "batch": "fixture", "scraper_name": "fixture"}

    class Discovery:
        def __init__(self, scraper):
            scraper.discovered_count = 1
            scraper.skipped = []
            scraper.failures = []
        def discover_provider(self, selected, **kwargs):
            assert selected["provider_id"] == "fixture-provider"
            assert kwargs["max_candidates"] == 3
            assert kwargs["max_source_pages"] == 3
            assert kwargs["max_listing_pages"] == 3
            return [{"source_provider_id": selected["provider_id"],
                     "title": "Fixture grant call",
                     "official_source_url": "https://fixture.test/call/1",
                     "official_detail_url": "https://fixture.test/call/1",
                     "record_classification": "individual_opportunity", "deadline": None}]

    monkeypatch.setattr(main, "registered_providers", lambda: [provider])
    monkeypatch.setattr(main, "RegistryDiscovery", Discovery)
    monkeypatch.setattr(main, "ChangeTracker", lambda *_: pytest.fail("preview must not initialize SQLite"))
    monkeypatch.setattr(main, "connect", lambda *_: pytest.fail("preview must not open SQLite"))
    monkeypatch.setattr(main, "initialize_adapter", lambda *_: pytest.fail("preview must not migrate SQLite"))
    monkeypatch.setattr(main, "GroqExtractor", lambda **_: pytest.fail("preview must not initialize Groq"))
    monkeypatch.setattr(main, "process_candidate", lambda *_args, **_kwargs: pytest.fail("preview must not extract"))
    monkeypatch.setattr(main, "TelegramNotifier", lambda **_: pytest.fail("preview must not initialize Telegram"))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fixture")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "fixture")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    result = main.run_pipeline(db_path=db, state_dir=tmp_path / "runs",
                               provider_ids={"fixture-provider"}, preview=True)
    assert result["preview"] is True
    assert result["groq_requests"] == result["notified"] == 0
    assert [row["provider_id"] for row in result["candidates"]] == ["fixture-provider"]
    assert not db.exists()
    run_state = tmp_path / "runs" / f"{result['run_id']}.json"
    diagnostic_state = tmp_path / "runs" / f"{result['run_id']}-diagnostics.json"
    saved_state = json.loads(run_state.read_text(encoding="utf-8"))
    diagnostic = json.loads(diagnostic_state.read_text(encoding="utf-8"))
    assert saved_state["outcome"] == "completed"
    assert saved_state["counts"]["preview"] is True
    assert diagnostic == {"skipped": [], "failed": []}


def test_unknown_provider_is_rejected_before_database_initialization(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "registered_providers", lambda: [])
    monkeypatch.setattr(main, "ChangeTracker", lambda *_: pytest.fail("must reject before SQLite"))
    with pytest.raises(ValueError, match="Unknown provider IDs"):
        main._run_pipeline(db_path=tmp_path / "absent.sqlite3", provider_ids={"missing"}, preview=True)
    assert not (tmp_path / "absent.sqlite3").exists()


def test_preview_records_provider_failures_in_run_diagnostics(tmp_path, monkeypatch):
    provider = {"provider_id": "fixture-provider", "provider_name": "Fixture Agency",
                "verification_status": "verified", "url": "https://fixture.test/funding",
                "official_homepage": "https://fixture.test/",
                "official_funding_page": "https://fixture.test/funding",
                "batch": "fixture", "scraper_name": "fixture"}

    class BrokenDiscovery:
        def __init__(self, scraper):
            scraper.discovered_count = 0
            scraper.skipped = []
            scraper.failures = []
        def discover_provider(self, *_args, **_kwargs):
            raise RuntimeError("fixture discovery failure")

    monkeypatch.setattr(main, "registered_providers", lambda: [provider])
    monkeypatch.setattr(main, "RegistryDiscovery", BrokenDiscovery)
    result = main.run_pipeline(db_path=tmp_path / "preview-failure.sqlite3",
                               state_dir=tmp_path / "preview-failure-runs",
                               provider_ids={"fixture-provider"}, preview=True)
    diagnostic_path = tmp_path / "preview-failure-runs" / f"{result['run_id']}-diagnostics.json"
    diagnostic = json.loads(diagnostic_path.read_text(encoding="utf-8"))
    assert result["failed"] == 1 and result["outcome"] == "completed_with_errors"
    assert diagnostic["failed"][0]["stage"] == "discovery"
    assert diagnostic["failed"][0]["error"].startswith("RuntimeError")
    assert not (tmp_path / "preview-failure.sqlite3").exists()


def test_preview_discovers_programme_child_without_sqlite_groq_or_telegram(tmp_path, monkeypatch):
    provider = {"provider_id": "fixture-provider", "provider_name": "Fixture Agency",
                "verification_status": "verified", "url": "https://fixture.test/funding",
                "official_homepage": "https://fixture.test/",
                "official_funding_page": "https://fixture.test/funding",
                "batch": "fixture", "scraper_name": "fixture"}
    parent = "https://fixture.test/fixture/programme"
    child = "https://fixture.test/fixture/call-child"

    class Response:
        headers = {"Content-Type": "text/html"}
        status_code = 200
        def __init__(self, text, url):
            self.text, self.url = text, url
        def raise_for_status(self):
            return None

    class Session:
        def __init__(self):
            self.headers = {}
            self.calls = []
            self.routes = {
                provider["url"]: Response('<a href="/fixture/programme">Funding programme</a>',
                                           provider["url"]),
                parent: Response(
                    '<h1>Startup Funding Scheme</h1><main>Call for applications and funding scheme. '
                    'Eligible startups may receive funding.</main>'
                    '<a href="/fixture/call-child">Call for Proposals: Innovation Grant</a>', parent),
                child: Response(
                    "<h1>Innovation Grant Call 2027</h1><main>Call for proposals. "
                    "Eligible startups may apply. Deadline 15 January 2027.</main>", child),
            }
        def check(self, _url):
            return "allow"
        def get(self, url, **_kwargs):
            self.calls.append(url)
            return self.routes[url]

    session = Session()
    monkeypatch.setattr(main, "registered_providers", lambda: [provider])
    monkeypatch.setattr(main, "RobotsRateLimitedSession", lambda **_kwargs: session)
    monkeypatch.setattr(main, "ChangeTracker", lambda *_: pytest.fail("preview must not initialize SQLite"))
    monkeypatch.setattr(main, "connect", lambda *_: pytest.fail("preview must not open SQLite"))
    monkeypatch.setattr(main, "initialize_adapter", lambda *_: pytest.fail("preview must not migrate SQLite"))
    monkeypatch.setattr(main, "GroqExtractor", lambda **_kwargs: pytest.fail("preview must not initialize Groq"))
    monkeypatch.setattr(main, "process_candidate", lambda *_args, **_kwargs: pytest.fail("preview must not extract"))
    monkeypatch.setattr(main, "TelegramNotifier", lambda **_kwargs: pytest.fail("preview must not initialize Telegram"))

    db_path = tmp_path / "preview-no-db.sqlite3"
    result = main.run_pipeline(db_path=db_path, state_dir=tmp_path / "programme-preview",
                               provider_ids={provider["provider_id"]}, preview=True)

    assert result["groq_requests"] == result["notified"] == 0
    assert [row["official_source_url"] for row in result["candidates"]] == [child]
    assert parent not in [row["official_source_url"] for row in result["candidates"]]
    assert not db_path.exists()
    diagnostics = json.loads((tmp_path / "programme-preview" /
                              f"{result['run_id']}-diagnostics.json").read_text(encoding="utf-8"))
    assert any(row["child_url"] == child and row["classification"] == "individual_opportunity"
               for row in diagnostics["child_discoveries"])
    assert all("source_text" not in row for row in diagnostics["child_discoveries"])
    assert child in session.calls


def test_cli_exposes_safe_provider_and_preview_controls():
    args = main._parse_args(["--provider", "IN-NAT-BIRAC", "--provider", "US-NSF",
                             "--preview", "--max-pages-per-provider", "2", "--max-groq-calls", "4",
                             "--no-notifications"])
    assert args.providers == ["IN-NAT-BIRAC", "US-NSF"]
    assert args.preview and args.no_notifications
    assert args.max_pages_per_provider == 2 and args.max_groq_calls == 4


def test_database_lock_is_shared_across_different_state_directories(tmp_path, monkeypatch):
    db = tmp_path / "shared.sqlite3"
    entered, release = threading.Event(), threading.Event()

    def blocking_run(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=5)
        return {"failed": 0, "skipped": 0}

    monkeypatch.setattr(main, "_run_pipeline", blocking_run)
    first_result = []
    first = threading.Thread(target=lambda: first_result.append(
        main.run_pipeline(db_path=db, state_dir=tmp_path / "state-a", max_groq_calls=0)))
    first.start()
    assert entered.wait(timeout=5)
    try:
        with pytest.raises(main.PipelineAlreadyRunning):
            main.run_pipeline(db_path=db, state_dir=tmp_path / "state-b", max_groq_calls=0)
    finally:
        release.set()
        first.join(timeout=5)
    assert not first.is_alive()
    assert len(first_result) == 1


def test_scheduled_runner_and_preview_require_ist_and_capture_output():
    root = main.ROOT
    setup = (root / "scripts" / "Show-ScheduledTaskSetup.ps1").read_text(encoding="utf-8")
    runner = (root / "scripts" / "Run-FundingRadar.ps1").read_text(encoding="utf-8")
    assert "India Standard Time" in setup
    assert "schtasks.exe /Create" in setup
    assert "No scheduled task was created" in setup
    assert "Set-Location -LiteralPath $resolvedProject" in runner
    assert "data\\logs" in runner
    assert "*>> $logPath" in runner


def test_provider_and_page_budgets_groq_limit_and_notification_opt_out(tmp_path, monkeypatch, caplog):
    caplog.set_level("INFO")
    selected = {"provider_id": "fixture-provider", "provider_name": "Fixture Agency",
                "verification_status": "verified", "url": "https://fixture.test/funding",
                "official_homepage": "https://fixture.test/",
                "official_funding_page": "https://fixture.test/funding",
                "batch": "fixture", "scraper_name": "fixture"}
    other = dict(selected, provider_id="other-provider", provider_name="Other Agency")
    observed = {}

    class Discovery:
        def __init__(self, scraper):
            scraper.discovered_count = 1
            scraper.skipped = []
            scraper.failures = []
        def discover_provider(self, provider, **kwargs):
            observed["provider"] = provider["provider_id"]
            observed["page_limits"] = kwargs
            return [{"source_provider_id": provider["provider_id"], "title": "Grant call",
                     "official_source_url": "https://fixture.test/call/1",
                     "official_detail_url": "https://fixture.test/call/1"}]

    class NoNetworkGroq:
        model = "mock"
        request_count = 0
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        usage_metadata_available = False
        def __init__(self, **kwargs):
            observed["retries"] = kwargs.get("max_retries")
        def complete_adapter_json(self, _prompt):
            pytest.fail("the zero-call budget must prevent Groq transport")

    monkeypatch.setattr(main, "registered_providers", lambda: [selected, other])
    monkeypatch.setattr(main, "RegistryDiscovery", Discovery)
    monkeypatch.setattr(main, "GroqExtractor", NoNetworkGroq)
    monkeypatch.setattr(main, "process_candidate",
                        lambda _con, _tracker, _provider, _candidate, llm, **_kwargs: llm("fixture"))
    monkeypatch.setattr(main, "deliver_daily_digest",
                        lambda *_args, **_kwargs: pytest.fail("notifications were explicitly disabled"))
    monkeypatch.setenv("GROQ_API_KEY", "offline-fixture")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "offline-fixture")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "offline-fixture")
    monkeypatch.setenv("FUNDING_RADAR_GROQ_MAX_RETRIES", "0")

    result = main._run_pipeline(db_path=tmp_path / "bounded.sqlite3", max_pages_per_provider=2,
                                max_groq_calls=0, provider_ids={"fixture-provider"},
                                send_notifications=False,
                                diagnostics_path=tmp_path / "bounded-diagnostics.json")
    assert observed["provider"] == "fixture-provider"
    assert observed["page_limits"] == {"max_candidates": 2, "max_source_pages": 2,
                                        "max_listing_pages": 2}
    assert result["groq_budget_calls"] == result["groq_requests"] == 0
    assert result["notified"] == 0 and result["failed"] == 1
    assert "Telegram delivery explicitly disabled" in caplog.text
    assert "credentials absent" not in caplog.text

def test_preview_attributes_scrape_failures_to_provider(tmp_path, monkeypatch):
    provider = {
        "provider_id": "fixture-provider",
        "provider_name": "Fixture Agency",
        "verification_status": "verified",
        "url": "https://fixture.test/funding",
        "official_homepage": "https://fixture.test/",
        "official_funding_page": "https://fixture.test/funding",
        "batch": "fixture",
        "scraper_name": "fixture",
    }

    class DiscoveryWithScrapeFailure:
        def __init__(self, scraper):
            scraper.discovered_count = 0
            scraper.skipped = []
            scraper.failures = [{
                "provider_id": "fixture-provider",
                "official_source_url": "https://fixture.test/call",
                "failure_type": "fetch_failure",
                "error": "fixture HTTP 429",
            }]

        def discover_provider(self, *_args, **_kwargs):
            return []

    monkeypatch.setattr(main, "registered_providers", lambda: [provider])
    monkeypatch.setattr(main, "RegistryDiscovery", DiscoveryWithScrapeFailure)

    result = main.run_pipeline(
        db_path=tmp_path / "scrape-failure.sqlite3",
        state_dir=tmp_path / "scrape-failure-runs",
        provider_ids={"fixture-provider"},
        preview=True,
    )

    assert result["providers"]["fixture-provider"]["failed"] == 1
    assert result["failed"] == 1
    assert result["outcome"] == "completed_with_errors"

    diagnostic_path = (
        tmp_path / "scrape-failure-runs"
        / f"{result['run_id']}-diagnostics.json"
    )
    diagnostic = json.loads(diagnostic_path.read_text(encoding="utf-8"))
    assert len(diagnostic["failed"]) == 1
    assert diagnostic["failed"][0]["stage"] == "scrape"
    assert diagnostic["failed"][0]["provider_id"] == "fixture-provider"
