from fastapi import BackgroundTasks, HTTPException
import dashboard.app as dashboard


def test_n8n_trigger_rejects_invalid_token(monkeypatch):
    monkeypatch.setenv("RADAR_TOKEN", "test-secret")
    tasks = BackgroundTasks()

    try:
        dashboard.trigger_daily_run(tasks, x_radar_token="wrong")
    except HTTPException as exc:
        assert exc.status_code == 401
    else:
        raise AssertionError("Invalid token was accepted")

    assert not tasks.tasks


def test_n8n_trigger_requires_configuration(monkeypatch):
    monkeypatch.delenv("RADAR_TOKEN", raising=False)
    tasks = BackgroundTasks()

    try:
        dashboard.trigger_daily_run(tasks, x_radar_token="anything")
    except HTTPException as exc:
        assert exc.status_code == 503
    else:
        raise AssertionError("Missing token configuration was accepted")


def test_n8n_trigger_queues_pipeline(monkeypatch):
    monkeypatch.setenv("RADAR_TOKEN", "test-secret")
    called = []
    monkeypatch.setattr(
        dashboard,
        "_run_scheduled_pipeline",
        lambda: called.append(True),
    )

    tasks = BackgroundTasks()
    result = dashboard.trigger_daily_run(
        tasks,
        x_radar_token="test-secret",
    )

    assert result["accepted"] is True
    assert len(tasks.tasks) == 1
    tasks.tasks[0].func()
    assert called == [True]
    assert dashboard._trigger_status["state"] == "idle"


def test_duplicate_trigger_is_rejected_while_queued(monkeypatch):
    monkeypatch.setenv("RADAR_TOKEN", "test-secret")
    first, second = BackgroundTasks(), BackgroundTasks()
    dashboard.trigger_daily_run(first, x_radar_token="test-secret")
    try:
        dashboard.trigger_daily_run(second, x_radar_token="test-secret")
    except HTTPException as exc:
        assert exc.status_code == 409
    else:
        raise AssertionError("A second trigger was queued")
    assert len(first.tasks) == 1 and not second.tasks
    first.tasks[0].func()


def test_pipeline_exception_is_logged_and_releases_guard(monkeypatch):
    import traceback

    monkeypatch.setattr(
        dashboard,
        "_run_scheduled_pipeline",
        lambda: (_ for _ in ()).throw(RuntimeError("private details")),
    )

    logged = []
    monkeypatch.setattr(
        dashboard.logging,
        "error",
        lambda message, *args: logged.append(message % args if args else message),
    )

    dashboard._trigger_guard.acquire()
    dashboard._trigger_status.update(state="queued")

    dashboard._run_triggered_pipeline()

    assert len(logged) == 1
    assert "Queued Funding Radar pipeline execution failed" in logged[0]
    assert "RuntimeError" in logged[0]
    assert "private details" in logged[0]
    assert dashboard._trigger_status["state"] == "failed"
    assert "private details" not in str(dashboard._trigger_status)
    assert not dashboard._trigger_guard.locked()


def test_health_includes_queued_state(monkeypatch):
    monkeypatch.setattr(dashboard, "pipeline_monitoring", lambda: {
        "pipeline_status": "completed", "notification_status": "clear"})
    dashboard._trigger_status.update(state="queued")
    assert dashboard.health()["pipeline_status"] == "queued"
