"""Exercise the branch endpoints with isolated configs and no real pipeline processes."""
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import main
from core import step15_review
from tests.test_webui_auth import call
from tests.test_webui_status_cfg import _write_step_status
from tools.brand_monthly_split.config import OUTPUT_DIR_NAME, SUBTASK_IDS, SubtaskStateStore
from webui import auth, server


CAT = "Branch Test-US-202609"
FILE = f"data/{CAT}/config.yaml"


@pytest.fixture
def case(tmp_path, monkeypatch):
    config = tmp_path / FILE
    config.parent.mkdir(parents=True)
    config.write_text(
        f'CAT: "{CAT}"\nDATA_ROOT: "{config.parent.parent.as_posix()}"\n'
        'DRY_RUN: false\nSS_CDP_URL: "http://127.0.0.1:9222"\n', encoding="utf-8")
    _write_step_status(config.parent.parent, CAT, 15, "DONE", "2026-12-15 18:00:00")
    monkeypatch.setattr(server, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(server, "RUN_DIR", tmp_path / "runs")
    monkeypatch.setattr(server, "RING", server.RingLog())
    monkeypatch.setattr(server, "RUNNER", server.RunManager())
    monkeypatch.setattr(server, "_lock_live_started", lambda *a: (False, None, False))
    monkeypatch.setattr(auth, "DB_PATH", tmp_path / "auth.sqlite3")
    monkeypatch.setattr(auth, "owner_of", lambda cat: {})
    monkeypatch.setattr(step15_review, "decision_status", lambda root: "confirmed")
    start = Mock(return_value={"cat": CAT, "active": True, "pid": 200})
    short = Mock(return_value=SimpleNamespace(returncode=0, stdout="ok"))
    monkeypatch.setattr(server.RUNNER, "start", start)
    monkeypatch.setattr(server.subprocess, "run", short)
    h = server.Handler.__new__(server.Handler)
    h._user = {"role": "admin", "name": "tester", "csrf": "token"}
    return SimpleNamespace(config=config, root=config.parent, h=h, start=start, short=short,
                           body={"config_file": FILE, "step": "14.2", "overrides": {}})


def test_routes_authorization_commands_and_no_config_write(case, monkeypatch):
    before = case.config.read_bytes()
    monkeypatch.delenv("WEBUI_PUBLIC_ORIGIN", raising=False)
    monkeypatch.setattr(auth, "session", lambda _: case.h._user)
    monkeypatch.setattr(auth, "log_action", Mock())
    monkeypatch.setattr(server.Handler, "_log_security_event", Mock())
    with ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            def post(action, token="token"):
                code, _, raw = call(httpd.server_port, "/api/brand-subtask/" + action,
                                    method="POST", csrf=token, body=case.body)
                return code, json.loads(raw)
            for action in ("run", "reset"):
                assert post(action, "")[0] == 403
                case.h._user["role"] = "viewer"
                assert post(action)[0] == 403
                case.h._user["role"] = "admin"
            assert not case.start.called and not case.short.called
            code, result = post("run")
            assert code == 200 and result["run"]["dry_run"] is False
            code, result = post("reset")
            assert code == 200 and result["exit_code"] == 0
        finally:
            httpd.shutdown()
            thread.join()
    args = case.start.call_args.args
    assert args[0][-4:] == ["branch-step", "14.2", "--config", str(args[3])]
    assert args[4] == CAT and args[6] == "branch-step"
    assert case.start.call_args.kwargs["extra_env"]["PIPELINE_WORKBENCH_USER"] == "tester"
    assert case.short.call_args.args[0][-4:] == ["reset-branch", "14.2", "--config", str(case.config)]
    assert case.config.read_bytes() == before


@pytest.mark.parametrize("raw", [14.1, "14.1", 14.0, True, None, -1, 22])
def test_main_endpoints_never_convert_branch_to_step14(case, raw):
    for action in (case.h._api_run, case.h._api_reset_step):
        with pytest.raises(ValueError):
            action(dict(case.body, mode="step", step=raw))
    assert not case.start.called and not case.short.called


@pytest.mark.parametrize("raw", [14.1, 14, "14", "14.0", "14.7", "14.1/..", None, True])
def test_branch_uses_exact_string_id(case, raw):
    for action in (case.h._api_branch_run, case.h._api_branch_reset):
        with pytest.raises(ValueError):
            action(dict(case.body, step=raw))
    assert not case.start.called and not case.short.called


@pytest.mark.parametrize("decision", ["rejected", "pending", "missing"])
def test_branch_run_requires_current_review(case, monkeypatch, decision):
    if decision == "missing":
        _write_step_status(case.root.parent, CAT, 15, "PENDING", "2026-12-15 18:00:00")
    else:
        monkeypatch.setattr(step15_review, "decision_status", lambda _: decision)
    with pytest.raises(server.UserFacingError, match="步骤15"):
        case.h._api_branch_run(case.body)
    assert not case.start.called


def test_branch_blocks_dry_run_cross_category_and_active_task(case, monkeypatch):
    with pytest.raises(server.UserFacingError, match="离线"):
        case.h._api_branch_run(dict(case.body, overrides={"DRY_RUN": True}))
    with pytest.raises(ValueError, match="切换"):
        case.h._api_branch_run(dict(case.body, overrides={"CAT": "Other"}))
    monkeypatch.setattr(server, "_lock_live_started", lambda *a: (True, "2026-12-16 12:00:00", False))
    for action in (case.h._api_branch_run, case.h._api_branch_reset):
        with pytest.raises(server.UserFacingError, match="运行"):
            action(case.body)
    monkeypatch.setattr(case.h, "_can_run_cat", lambda _: False)
    for action in (case.h._api_branch_run, case.h._api_branch_reset):
        with pytest.raises(server.Forbidden):
            action(case.body)
    assert not case.start.called and not case.short.called


def test_branch_status_is_scoped_and_never_restarts_main_step16(case, monkeypatch):
    assert server._brand_branch_snapshot(case.root, False, None) == {}
    store = SubtaskStateStore(case.root / OUTPUT_DIR_NAME)
    store.save({"subtasks": {
        "14.1": {"status": "DONE", "params_snapshot": {"ignore": True},
                 "outputs": {"ignore": "path"}, "duration_sec": 3.5},
        "14.2": {"status": "RUNNING", "updated_at": "2026-12-15T23:59:59"},
        "14.3": {"status": "RUNNING", "updated_at": "2026-12-16T11:00:01"},
        "14.4": {"status": "RUNNING", "started_at": "2026-12-16T11:00:04"},
        "14.5": {"status": "FAILED", "error": "mock failure"},
    }})
    assert not any(s["status"] == "RUNNING" for s in server._brand_branch_snapshot(case.root, False, None).values())
    assert server._brand_branch_snapshot(case.root.parent / "Other", True, None) == {}
    _write_step_status(case.root.parent, CAT, 16, "RUNNING", "2026-12-16 11:00:00")
    monkeypatch.setattr(server.RUNNER, "snapshot", lambda *a: {
        "cat": CAT, "active": True, "started_at": "2026-12-16 11:00:00", "mode": "branch-step"})
    snap = case.h._api_status({"file": [FILE]}, "/api/status")
    assert snap["cat_running"] and snap["steps"][16]["status"] == "INTERRUPTED"
    assert len(snap["steps"]) == server.STEP_COUNT
    branch = snap["brand_branch"]
    assert set(branch) == set(SUBTASK_IDS)
    assert branch["14.1"]["duration_sec"] == 3.5
    assert set(branch["14.1"]) == {"status", "updated_at", "started_at", "duration_sec", "error"}
    assert branch["14.2"]["status"] == branch["14.3"]["status"] == "INTERRUPTED"
    assert branch["14.4"]["status"] == "RUNNING"
    assert branch["14.5"]["error"] == "mock failure"


@pytest.mark.parametrize("command", ["branch-step", "reset-branch"])
def test_cli_dispatches_with_lock_and_releases(case, monkeypatch, command):
    from core import orchestrator, run_lock, tempdir
    runner = Mock()
    runner.run_branch_step.return_value = 0
    monkeypatch.setattr(orchestrator, "PipelineRunner", lambda *a, **kw: runner)
    monkeypatch.setattr(main, "harden_streams", lambda: None)
    monkeypatch.setattr(tempdir, "install_tempdir", lambda: None)
    monkeypatch.setenv("PIPELINE_CONFIG_SOURCE", str(case.config))
    lock = Mock(holds_os_lock=True)
    acquire = Mock(return_value=lock)
    monkeypatch.setattr(run_lock, "acquire_run_lock", acquire)
    args = ["--config", str(case.config), command, "14.5"]
    assert main.main(args) == 0
    assert Path(acquire.call_args.args[0]) == case.root
    lock.release.assert_called_once()
    target = runner.run_branch_step if command == "branch-step" else runner.reset_branch
    target.assert_called_once_with("14.5")
    assert not runner.run_single.called and not runner.reset_steps_from.called
    acquire.side_effect = RuntimeError("busy")
    assert main.main(args) == 2
    target.assert_called_once()
    with pytest.raises(SystemExit):
        main.build_parser().parse_args([command, "14", "--config", str(case.config)])


def test_old_interruption_does_not_show_two_runs_on_same_canvas(case):
    store = SubtaskStateStore(case.root / OUTPUT_DIR_NAME)
    store.save({"subtasks": {
        "14.1": {"status":"DONE", "updated_at":"2026-12-16T22:48:00"},
        "14.2": {"status":"RUNNING", "updated_at":"2026-12-16T22:48:00"},
        "14.3": {"status":"RUNNING", "updated_at":"2026-12-16T19:57:56"},
    }})
    snapshot = server._brand_branch_snapshot(case.root, False, None)
    assert snapshot["14.2"]["status"] == "INTERRUPTED"
    assert snapshot["14.3"]["status"] == "PENDING"
    assert store.get("14.3")["status"] == "RUNNING"
