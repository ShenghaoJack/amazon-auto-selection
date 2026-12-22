import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest

from core import ss_lock
from core.config import Config
from core.errors import WaitingForHuman
from core.paths import Paths
from steps import _ss_accounts as accounts
from steps.base import StepContext
from steps.step11_traffic_source import Step11TrafficSource
from steps.step12_competitor_submit import Step12CompetitorSubmit
from steps.step13_competitor_download import Step13CompetitorDownload
from tools.kwgen_hybrid.engine import HybridPipeline
from tools.kwgen_hybrid.glue import CachedCalls, LiveLLM


def test_realistic_judge_timeout_repairs_a_batch_of_30():
    engine = HybridPipeline(None, None)
    engine.audit = {"errors": []}
    calls = []
    def ask(rows):
        calls.append([row["id"] for row in rows])
        if len(calls) == 1:
            raise TimeoutError("offline injected timeout")
        return {"judgments": [decision(row["id"]) for row in rows]}
    rows = [{"id": i} for i in range(1, 31)]
    assert len(engine._judge_with_repair(rows, ask)) == 30
    assert [len(batch) for batch in calls] == [30, 15, 15]
    assert calls[1] + calls[2] == calls[0] and not engine.audit["errors"]


def test_partial_keyword_result_only_updates_audit_files(tmp_path, monkeypatch):
    from core.errors import StepDataError
    from steps.step04_keywords import Step04Keywords
    from tools.kwgen_hybrid import glue
    cat = "Offline-US"
    cfg = Config({"CAT": cat, "DATA_ROOT": str(tmp_path), "DRY_RUN": False,
                  "LLM_API_KEY": "fake", "SS_MCP_KEY": "fake", "TREND_MONTH": "202610"})
    ctx = StepContext(cfg, Paths(cfg))
    root = Path(ctx.paths.cat_root)
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{cat}-dual-details-filtered.jsonl").write_text('{"title":"sample"}\n', encoding="utf-8")
    monkeypatch.setattr(glue, "read_config", lambda path: ({"SITE": "US"}, cfg))
    monkeypatch.setattr(glue, "resolve_site", lambda *args: "US")
    monkeypatch.setattr("core.mcp.MCPClient", MagicMock())
    monkeypatch.setattr(glue, "ExperimentLLM", MagicMock())
    monkeypatch.setattr(ctx, "usage", lambda: None)
    summary = {"status": "partial", "errors": 1, "pending_review": 30}
    monkeypatch.setattr(glue.HybridPipeline, "run", lambda *a, **k: {
        "core": [], "summary": summary, "longtail": {}, "entities": {}})
    step = Step04Keywords()
    step.validate_upstream(ctx)
    for artifact in step.artifacts:
        (root / artifact).write_bytes(b"previous completed result")
    with pytest.raises(StepDataError, match="partial"):
        step.run(ctx)
    assert all((root / artifact).read_bytes() == b"previous completed result" for artifact in step.artifacts)
    assert all((root / artifact).exists() for artifact in step.extra_archive_files)


def test_group_workbook_rejects_foreign_asin_even_when_parent_or_filename_matches(tmp_path):
    from steps._export_guard import workbook_state
    path = tmp_path / "B000000001.xlsx"
    df = pd.DataFrame({"ASIN": ["B000000001", "B000000002"], "父ASIN": ["B000000001"] * 2})
    df.to_excel(path, index=False)
    assert workbook_state(path, expected_asins=["B000000001"]) == "mismatch"
    assert workbook_state(path, expected_asins=list(df["ASIN"])) == "nonempty"


def test_port_allocation_serializes_concurrent_users(tmp_path, monkeypatch):
    registry = tmp_path / "ports.json"
    monkeypatch.setattr(ss_lock, "_ports_file", lambda: registry)
    monkeypatch.setattr(ss_lock, "port_in_use", lambda port: False)
    names = ["Alice", "Bob", "alice", "Cara", "BOB", "Alice"] * 2
    with ThreadPoolExecutor(max_workers=8) as pool:
        ports = list(pool.map(ss_lock.pick_port, names))
    mapping = json.loads(registry.read_text(encoding="utf-8"))["users"]
    assert ports == [mapping[name.casefold()] for name in names]
    assert len(set(ports)) == len(mapping) == 3


def test_account_selection_matches_resource_metadata():
    cfg = {"SS_ACCOUNT": "legacy", "SS_ACCOUNTS": [
        {"account": "backup"}, {"account": "real-main", "is_main": True}]}
    assert ss_lock.primary_account(cfg) == "real-main"
    cfg["SS_ACTIVE_ACCOUNT"] = "backup1"
    assert ss_lock.primary_account(cfg) == accounts.account_plan(cfg)[0]["account"] == "backup"


def test_visible_login_challenge_stops_before_submission(monkeypatch):
    browser, page = MagicMock(), MagicMock()
    monkeypatch.setattr(accounts, "_server_identity_verified", lambda *args: False)
    monkeypatch.setattr("core.browser.BrowserAutomation.reset_login_verified", lambda _: None)
    page.locator.return_value.first.is_visible.return_value = True
    with pytest.raises(WaitingForHuman, match="人工验证"):
        accounts.login_as_account(browser, page, {"account": "sample", "password": "dummy"})
    browser._fill_sellersprite_form.assert_not_called()


def test_chrome_switches_from_qr_to_username_form_offline(tmp_path, monkeypatch):
    from core.browser import BrowserAutomation, find_chrome_path
    from playwright.sync_api import sync_playwright
    driver = BrowserAutomation(Config({}), profile_dir=str(tmp_path), dry_run=False)
    html = """<div id="sms"><input name="account"><input placeholder="验证码"></div>
              <button onclick="document.querySelector('form').hidden=false; document.querySelector('#sms').hidden=true">
                Password Login</button>
              <form hidden onsubmit="event.preventDefault(); window.submitted = this.username.value === 'test-user'
                  && this.password.value === 'test-password'">
                <input name="username"><input type="password" name="password">
                <button type="submit">Sign in</button></form>"""
    monkeypatch.setattr(driver, "goto", lambda page, url: page.set_content(html))
    monkeypatch.setattr(accounts, "_server_identity_verified",
                        lambda page, *args: page.evaluate("window.submitted === true"))
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_chrome_path(), headless=True)
        try:
            page = browser.new_page()
            assert accounts.login_as_account(driver, page, {"account": "test-user", "password": "test-password"}) is page
            assert page.evaluate("window.submitted === true")
        finally:
            browser.close()


def decision(ident):
    return {"id": ident, "brand": False, "relation": "same_product", "language": "en",
            "dimension": "其他", "is_longtail": False, "reason": "matches product"}


def test_judge_repairs_only_invalid_ids_and_resumes_after_restart(tmp_path):
    path = tmp_path / "cache.json"
    namespace = {"model": "offline"}
    llm = LiveLLM(None, CachedCalls(path, namespace))
    engine = HybridPipeline(llm, None)
    engine.audit = {"errors": []}
    rows = [{"id": i} for i in range(1, 5)]
    calls = []

    def partial(batch):
        ids = [r["id"] for r in batch]
        calls.append(ids)
        if len(calls) == 1:
            return {"judgments": [decision(1), decision(2), decision(2), decision(3)]}
        if ids == [4]:
            raise TimeoutError()
        return {"judgments": [decision(i) for i in ids]}

    saved, persist = llm.judge_checkpoint("original prompt")
    assert set(engine._judge_with_repair(rows, partial, saved, persist)) == {1, 2, 3}
    assert calls == [[1, 2, 3, 4], [2], [4]]
    assert engine.audit["errors"][0]["ids"] == [4]
    restarted = LiveLLM(None, CachedCalls(path, namespace))
    saved, persist = restarted.judge_checkpoint("original prompt")
    def complete(batch):
        assert batch == [{"id": 4}]
        return {"judgments": [decision(4)]}
    assert set(engine._judge_with_repair(rows, complete, saved, persist)) == {1, 2, 3, 4}
    assert restarted.judge_checkpoint("different prompt")[0] == []


@pytest.mark.parametrize("error", ["401 authentication failed", "429 quota"])
def test_judge_auth_and_quota_do_not_trigger_split_retry(error):
    engine = HybridPipeline(None, None)
    engine.audit = {"errors": []}
    ask = MagicMock(side_effect=RuntimeError(error))
    assert engine._judge_with_repair([{"id": 1}], ask) == {}
    ask.assert_called_once()


def test_steps_11_to_13_offline_preserve_all_60_asins(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPELINE_SS_LOCK_DIR", str(tmp_path / "locks"))
    cfg = Config({"CAT": "Offline-US", "DRY_RUN": True, "DATA_ROOT": str(tmp_path),
                  "SS_ACCOUNT": "sample", "TRAFFIC_MONTH": "202610", "BATCH_VARIANT": 20,
                  "SS_PROFILE": str(tmp_path / "profile")})
    ctx = StepContext(cfg, Paths(cfg))
    asins = [f"B{i:09d}" for i in range(60)]
    root = Path(ctx.paths.cat_root)
    root.mkdir(parents=True, exist_ok=True)
    for kind in ("parents", "variants"):
        (root / f"{cfg.cat}-{kind}.txt").write_text("\n".join(asins), encoding="utf-8")
    traffic, submit, download = Step11TrafficSource(), Step12CompetitorSubmit(), Step13CompetitorDownload()
    for step in (traffic, submit, download):
        step.validate_upstream(ctx)
        step.run(ctx)
        assert not step.missing_artifacts(ctx)
    groups = json.loads(Path(ctx.resolve_artifact(submit.artifacts[0])).read_text(encoding="utf-8"))["groups"]
    assert [g["asins"] for g in groups] == [asins[i:i+20] for i in range(0, 60, 20)]
    submit.run(ctx)
    assert json.loads(Path(ctx.resolve_artifact(submit.artifacts[0])).read_text(encoding="utf-8"))["groups"] == groups
    for g in groups:
        output = Path(ctx.paths.step_dir(13)) / f"组{g['group']}.xlsx"
        assert list(pd.read_excel(output)["ASIN"]) == g["asins"]
    for step, col in ((traffic, "父ASIN"), (download, "ASIN")):
        values = list(pd.read_excel(ctx.resolve_artifact(step.artifacts[0]))[col])
        assert len(values) == 60 and set(values) == set(asins)
