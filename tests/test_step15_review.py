import pytest
from pathlib import Path
from openpyxl import Workbook
from core import step15_review as review
from core.manual_gates import blocking_gate, pending_gates


@pytest.fixture(autouse=True)
def isolate_standards(tmp_path, monkeypatch):
    from core import step15_settings
    monkeypatch.setattr(step15_settings, "STANDARDS_DIR", tmp_path / "workbench-settings")


def workbook(root, label="一"):
    from tools.step15_market_assessment import SPECS
    root.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active; ws.title = "选品指标判定"
    ws.append(["板块", "指标", "实际值", "原表标准", "判定", "证据与限制"])
    for section, name, *_ in SPECS:
        ws.append([section, name, 5, ">3", "达标", "样本数据" if label == "一" else label])
    ws = wb.create_sheet("AI市场建议"); ws.append(["项目", "内容"]); ws.append(["规则初判", "待确认"])
    wb.save(review.report_path(root)); wb.close()


def test_pending_gate_confirm_and_changed_report(tmp_path):
    root = tmp_path / "示例-US-202610"
    workbook(root); review.mark_pending(root)
    status = {8:"DONE", 9:"DONE", 15:"DONE", 16:"PENDING", 17:"PENDING", 18:"PENDING"}
    gate = pending_gates(root, status)[0]
    assert gate["kind"] == "market_report" and gate["after"] == 15
    assert blocking_gate(root, status, 16)["kind"] == "market_report"
    view = review.view(root)
    assert view["指标"][0]["证据与限制"] == "样本数据" and view["建议"][0]["内容"] == "待确认"
    review.confirm(root, view["revision"])
    assert not review.pending(root) and blocking_gate(root, status, 16) is None
    workbook(root, "二")
    assert review.pending(root)
    with pytest.raises(ValueError, match="变化"):
        review.confirm(root, view["revision"])
    review.confirm(root, review.view(root)["revision"])
    assert not review.pending(root)
    review.mark_pending(root)
    assert review.pending(root)


def test_legacy_report_is_flagged_and_cannot_be_confirmed(tmp_path):
    root = tmp_path / "旧版"
    root.mkdir()
    wb = Workbook(); ws = wb.active; ws.title = "选品指标判定"
    ws.append(["指标", "判定", "影响"]); ws.append(["旧指标", "待确认", "否决"])
    wb.create_sheet("AI市场建议").append(["项目", "内容"])
    wb.save(review.report_path(root)); wb.close()
    review.mark_pending(root)
    old = review.view(root)
    assert old["report_outdated"] is True
    with pytest.raises(ValueError, match="旧版指标报告"):
        review.confirm(root, old["revision"])
    assert review.pending(root)


def test_report_with_old_calculation_version_requires_regeneration(tmp_path):
    import json
    root = tmp_path / "旧计算口径"
    workbook(root)
    review.mark_pending(root)
    marker = review.marker(root)
    data = json.loads(marker.read_text(encoding="utf-8"))
    data.pop("assessment_version")
    marker.write_text(json.dumps(data), encoding="utf-8")
    result = review.view(root)
    assert result["report_outdated"]
    with pytest.raises(ValueError, match="旧版指标报告"):
        review.confirm(root, result["revision"])
    review.mark_pending(root)
    assert not review.view(root)["report_outdated"]


def test_missing_or_corrupt_review_fails_closed(tmp_path):
    root = tmp_path / "旧类目"; workbook(root)
    assert review.pending(root)
    review.mark_pending(root)
    review.marker(root).write_text("{broken", encoding="utf-8")
    assert review.pending(root)
    review.report_path(root).unlink()
    assert review.pending(root)


def test_step15_must_be_completed_before_later_steps(tmp_path):
    root = tmp_path / "类目"
    statuses = {8:"DONE", 9:"DONE", 15:"PENDING", 16:"PENDING", 17:"PENDING", 18:"PENDING"}
    assert blocking_gate(root, statuses, 15) is None
    gate = blocking_gate(root, statuses, 16)
    assert gate["kind"] == "prerequisite" and gate["after"] == 15


def test_resume_is_rejected_before_process_start_when_report_not_confirmed(monkeypatch, tmp_path):
    from unittest.mock import Mock
    from webui import server
    root = tmp_path / 'Demo-US-202610'
    workbook(root); review.mark_pending(root)
    handler = server.Handler.__new__(server.Handler)
    monkeypatch.setattr(server, 'safe_config_path', lambda _: tmp_path / 'config.yaml')
    monkeypatch.setattr(handler, '_status_cfg', lambda _: {'CAT': root.name, 'DATA_ROOT': str(tmp_path)})
    monkeypatch.setattr(handler, '_require_run', lambda _: None)
    monkeypatch.setattr(server, '_hist_status_snapshot', lambda _: ('', {15: {'status':'DONE'}}))
    start = Mock(); monkeypatch.setattr(server.RUNNER, 'start', start)
    with pytest.raises(server.UserFacingError, match='尚未确认'):
        handler._api_run_locked({'config_file':'demo', 'mode':'resume'})
    start.assert_not_called()


def test_frontend_reuses_existing_panel_and_gate_rules():
    text = (Path(__file__).resolve().parents[1] / "webui/index.html").read_text(encoding="utf-8")
    assert 'market_report:"secMarketReport"' in text
    assert '15: 15' in text and '15: { panel: "secMarketReport"' in text
    assert 'marketReportFile = file' in text and 'file !== selFile' in text
    assert '/api/step15-review/confirm' in text


def test_review_http_auth_and_confirmation(tmp_path, monkeypatch):
    import http.client, json, threading
    from http.server import ThreadingHTTPServer
    from webui import auth, server
    cat = "Demo-US-202610"
    root = tmp_path / "data" / cat
    workbook(root); review.mark_pending(root)
    (root / "config.yaml").write_text(f'CAT: "{cat}"\nDATA_ROOT: "{(tmp_path / "data").as_posix()}"\n', encoding="utf-8")
    monkeypatch.setattr(server, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(auth, "DB_PATH", tmp_path / "auth.sqlite3")
    monkeypatch.setattr(server.RUNNER, "active_for", lambda cat: False)
    monkeypatch.setattr(server, "_lock_live_started", lambda *a: (False, None, False))
    monkeypatch.delenv("WEBUI_PUBLIC_ORIGIN", raising=False)
    auth.create_user("admin", "test-password", "admin", actor="test", first=True)
    token = auth.login("admin", "test-password")
    csrf = auth.session(token)["csrf"]
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True); thread.start()
    port = httpd.server_port
    def call(method, path, body=None, signed=True):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        headers = {"Host": f"127.0.0.1:{port}"}
        if signed: headers.update({"Cookie": "wui_session=" + token, "X-CSRF-Token": csrf})
        if method == "POST": headers.update({"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"})
        conn.request(method, path, body=json.dumps(body or {}) if method == "POST" else None, headers=headers)
        resp = conn.getresponse(); data = json.loads(resp.read()); code = resp.status; conn.close()
        return code, data
    try:
        url = "/api/step15-review?file=data/" + cat + "/config.yaml"
        assert call("GET", url, signed=False)[0] == 401
        code, data = call("GET", url)
        assert code == 200 and data["指标"][0]["判定"] == "达标"
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        conn.request("GET", "/api/step15-review/pdf?file=data/" + cat + "/config.yaml&revision=" + data["revision"], headers={"Host": f"127.0.0.1:{port}", "Cookie": "wui_session=" + token})
        response = conn.getresponse()
        assert response.status == 200 and response.getheader("Content-Type") == "application/pdf"
        assert response.read().startswith(b"%PDF-")
        conn.close()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        conn.request("GET", "/api/step15-review/pdf?file=data/" + cat + "/config.yaml", headers={"Host": f"127.0.0.1:{port}", "Cookie": "wui_session=" + token})
        response = conn.getresponse()
        assert response.status == 200 and response.read().startswith(b"%PDF-")
        conn.close()
        settings_url = "/api/step15-settings?scope=global&file=data/" + cat + "/config.yaml"
        code, standards = call("GET", settings_url)
        assert code == 200 and len(standards["rules"]) == 21
        rules = {x["name"]: {k:x[k] for k in ("enabled", "standard", "limit", "limit2") if k in x} for x in standards["rules"]}
        rules["竞争格局·评分"]["limit"] = 4.6
        config_before = (root / "config.yaml").read_bytes()
        code, _ = call("POST", "/api/step15-settings/save", {"config_file":"data/"+cat+"/config.yaml", "scope":"global", "revision":standards["revision"], "rules":rules})
        assert code == 200 and (root / "config.yaml").read_bytes() == config_before
        assert call("POST", "/api/step15-review/confirm", {"config_file": "data/"+cat+"/config.yaml", "revision": data["revision"]})[0] == 400
        workbook(root, "重新计算")
        review.mark_pending(root)
        code, data = call("GET", url)
        code, _ = call("POST", "/api/step15-review/confirm", {"config_file": "data/"+cat+"/config.yaml", "revision": data["revision"]})
        assert code == 200 and not review.pending(root)
    finally:
        httpd.shutdown(); httpd.server_close(); thread.join()


def test_runner_stops_after_15_and_resumes_only_after_confirmation(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from core.config import Config
    from core.orchestrator import PipelineRunner
    runner = PipelineRunner(Config({"CAT": "Demo-US-202610", "DATA_ROOT": str(tmp_path), "DRY_RUN": True}))
    for name in ("snapshot_dir", "_log_price_source", "_report_interruptions", "_backfill_synced_steps", "_log_run_summary", "_precheck_login"):
        monkeypatch.setattr(runner, name, Mock())
    monkeypatch.setattr(runner, "_recheck_done_steps", lambda start: start)
    monkeypatch.setattr(runner, "_usage_suffix", lambda: "")
    monkeypatch.setattr(runner, "_precheck_step_login", lambda step: True)
    for n in range(15): runner.state.mark_done(n)
    calls = []
    def execute(step):
        calls.append(step.number)
        if step.number == 15:
            workbook(Path(runner.paths.cat_root))
            review.mark_pending(runner.paths.cat_root)
            runner.state.mark_done(15)
            return 0
        return 2
    monkeypatch.setattr(runner, "_run_one", execute)
    assert runner.run(from_step=15) == 3 and calls == [15]
    review.confirm(runner.paths.cat_root, review.view(runner.paths.cat_root)["revision"])
    assert runner.run(from_step=16) == 2 and calls == [15, 16]


@pytest.mark.parametrize("single,dry_run", [(True, False), (False, False), (False, True)])
def test_expansion_between_report_decision_and_attribute_input(tmp_path, monkeypatch, single, dry_run):
    from unittest.mock import Mock
    from core.config import Config
    from core.orchestrator import PipelineRunner
    from steps.step16_attribute_annotation import Step16AttributeAnnotation
    from tools.brand_monthly_split.config import STEP14_XLSX_REL, OUTPUT_DIR_NAME, SPLIT_FILENAME

    runner = PipelineRunner(Config({"CAT": "Demo-US-202610", "DATA_ROOT": str(tmp_path),
                                    "DRY_RUN": dry_run, "LLM_PRICES_MODE": "builtin"}))
    root = Path(runner.paths.cat_root)
    events = []
    for name in ("snapshot_dir", "_log_price_source", "_report_interruptions", "_backfill_synced_steps",
                 "_log_run_summary", "_sync_after_step", "_write_usage_summary", "_push_manual_confirmation_wecom"):
        monkeypatch.setattr(runner, name, Mock())
    monkeypatch.setattr(runner, "_recheck_done_steps", lambda start: start)
    monkeypatch.setattr(runner, "_hold_ss_workflow", lambda: events.append("hold"))
    monkeypatch.setattr(runner, "_precheck_step_login", lambda num: events.append(num) or True)
    monkeypatch.setattr("core.ss_auto_close.request_close", lambda *_: None)
    for n in range(16):
        runner.state.mark_done(n)
    workbook(root)
    review.mark_pending(root)
    revision = review.view(root)["revision"]
    main = root / STEP14_XLSX_REL
    main.parent.mkdir(parents=True, exist_ok=True)
    main.write_bytes(b"main")
    monthly = root / OUTPUT_DIR_NAME / SPLIT_FILENAME
    monthly.parent.mkdir(parents=True, exist_ok=True)
    monthly.write_bytes(b"old")

    def collect(ctx, *, reuse_completed, log=None):
        assert reuse_completed
        assert runner.state.status_of(16) == "PENDING"
        assert not review.pending(root)
        events.append("14.1-14.6")
        monthly.write_bytes(b"new")
        return monthly

    def samples(folder, union):
        assert union and monthly.read_bytes() == b"new"
        events.append("union")
        return monthly

    def extract(step, ctx):
        assert Path(step._split_path) == (main if dry_run else monthly)
        assert runner.state.status_of(16) == "RUNNING"
        events.append("attributes")
        (root / step.artifacts[0]).write_text('{"status":"pending"}', encoding="utf-8")

    monkeypatch.setattr("tools.brand_monthly_split.runner.collect_after_review", collect)
    monkeypatch.setattr("tools.brand_monthly_split.attributes.prepare_samples", samples)
    monkeypatch.setattr(Step16AttributeAnnotation, "run", extract)
    def start():
        return runner.run_single(16) if single else runner.run(from_step=16)

    assert start() == 3 and not events
    review.reject(root, revision)
    assert start() == 3 and not events
    review.confirm(root, revision)
    assert start() == (0 if single else 3)
    assert events == ([] if dry_run else ["hold"]) + [16] + ([] if dry_run else ["14.1-14.6", "union"]) + ["attributes"]
    assert runner.state.status_of(16) == "DONE"
    # 16 完成后的属性集确认停点，普通续跑不得重复扩搜。
    before = events[:]
    assert runner.run(from_step=16) == 3 and events == before


def test_failed_expansion_stops_before_attribute_input_even_with_old_monthly_file(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from core.config import Config
    from core.orchestrator import PipelineRunner
    from steps.step16_attribute_annotation import Step16AttributeAnnotation
    from tools.brand_monthly_split.config import OUTPUT_DIR_NAME, SPLIT_FILENAME

    runner = PipelineRunner(Config({"CAT": "Demo-US-202610", "DATA_ROOT": str(tmp_path),
                                    "DRY_RUN": False, "LLM_PRICES_MODE": "builtin"}))
    root = Path(runner.paths.cat_root)
    workbook(root)
    review.mark_pending(root)
    review.confirm(root, review.view(root)["revision"])
    for n in range(16):
        runner.state.mark_done(n)
    monthly = root / OUTPUT_DIR_NAME / SPLIT_FILENAME
    monthly.parent.mkdir(parents=True, exist_ok=True)
    monthly.write_bytes(b"old")
    for name in ("_precheck_login", "_hold_ss_workflow", "_backfill_synced_steps", "snapshot_dir",
                 "_log_price_source", "_report_interruptions", "_log_run_summary"):
        monkeypatch.setattr(runner, name, Mock())
    for target in ("core.notify.push_wecom", "core.notify.popup_critical", "core.ss_auto_close.request_close"):
        monkeypatch.setattr(target, Mock())
    monkeypatch.setattr("tools.brand_monthly_split.runner.collect_after_review",
                        Mock(side_effect=RuntimeError("14.4 采集失败")))
    read_input = Mock()
    monkeypatch.setattr(Step16AttributeAnnotation, "validate_upstream", read_input)
    assert runner.run_single(16) == 2
    assert runner.state.status_of(15) == "DONE" and runner.state.status_of(16) == "PENDING"
    assert not runner.state.steps.get(16, {}).get("start")
    read_input.assert_not_called()
    assert monthly.read_bytes() == b"old"
