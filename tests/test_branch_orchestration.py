"""Branch-only actions with real category files and state. All online adapters are fakes."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core import step15_review as review
from core.config import Config
from core.orchestrator import PipelineRunner
from core.state import RunState
from steps.ids import PIPELINE_STEP_NUMBERS
from steps.registry import get_steps
from tests.test_brand_monthly_split import _create_step14_workbook
from tests.test_step15_review import workbook
from tools.attr_stability.export_state import export_operation
from tools.brand_monthly_split import live_adapters as live
from tools.brand_monthly_split.config import (
    OUTPUT_DIR_NAME, SPLIT_FILENAME, STANDARDIZED_FILENAME, STEP14_XLSX_REL, SUBTASK_IDS,
    SubtaskStateStore,
)


@pytest.fixture
def flow(tmp_path, monkeypatch):
    monkeypatch.setattr("core.step15_settings.STANDARDS_DIR", tmp_path / "standards")
    cat = "Branch Review-US-202402"
    runner = PipelineRunner(Config({
        "CAT": cat, "DATA_ROOT": str(tmp_path), "DRY_RUN": False,
        "COMPETITOR_MONTH": "202402", "LLM_PRICES_MODE": "builtin",
    }))
    root = Path(runner.paths.cat_root)
    assert root.resolve().parent == tmp_path.resolve()
    for n in PIPELINE_STEP_NUMBERS:
        runner.state.mark_done(n)
    workbook(root)
    review.mark_pending(root)
    review.confirm(root, review.view(root)["revision"])
    main = root / STEP14_XLSX_REL
    _create_step14_workbook(main, [{
        "父ASIN": "B0CRYPT73J", "变体ASIN": "B0CRYHGHP5", "品牌": "A",
        "变体月销量": 100, "变体月销额": 3000, "上架时间": "2022-01-01",
    }])
    (root / f"{cat}-used-keywords.txt").write_text("[核心大词]\ncat feeder\n", encoding="utf-8")
    work = root / OUTPUT_DIR_NAME
    work.mkdir(exist_ok=True)
    keep = [main, review.report_path(root), review.marker(root)]
    for step in get_steps():
        if step.number >= 16:
            step.bind_cat(runner.ctx)
            path = root / step.artifacts[0]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"{}" if path.suffix == ".json" else b"old artifact")
            keep.append(path)
    for name in (STANDARDIZED_FILENAME, "user-note.txt"):
        path = work / name
        path.write_bytes(b"untouched")
        keep.append(path)
    for name in ("_hold_ss_workflow", "_release_ss_workflow"):
        monkeypatch.setattr(runner, name, Mock())
    monkeypatch.setattr(runner, "_precheck_step_login", Mock(return_value=True))
    monkeypatch.setattr(runner, "_run_one", Mock(side_effect=AssertionError("unexpected main step")))
    for name in ("popup_critical", "push_wecom"):
        monkeypatch.setattr("core.notify." + name, Mock())
    expand = Mock(return_value=[{
        "source_file": "ss.xlsx", "keyword": "cat feeder", "brand_query": "A",
        "records": [{"ASIN": "B0CRYHGHP5", "父ASIN": "B0CRYPT73J", "品牌": "A", "商品标题": "Cat Feeder"}],
    }])
    monkeypatch.setattr(live, "run_live_sellersprite_expand", expand)
    for name in ("make_step10_page_fetcher", "fetch_live_monthly_ss_records",
                 "fetch_live_monthly_traffic_records", "make_llm_relevance_reviewer"):
        monkeypatch.setattr(live, name, Mock(side_effect=AssertionError("unexpected collection")))
    monkeypatch.setattr(runner.ctx, "mcp", Mock(side_effect=AssertionError("unexpected MCP request")))
    return SimpleNamespace(runner=runner, root=root, main=main, work=work, expand=expand,
                           store=SubtaskStateStore(work), keep={p: p.read_bytes() for p in keep})


def _seed_old_branch(flow):
    """A finished branch from an earlier run, including an alternate workbook filename."""
    outputs = {
        "14.1": ("brand_whitelist", "brand_whitelist.json"),
        "14.2": ("candidates_normalized", "candidates_normalized.csv"),
        "14.3": ("verified_asins", "verified_asins.csv"),
        "14.4": ("monthly_valid_variants", "monthly_valid_variants.json"),
        "14.5": ("monthly_traffic_csv", "monthly_traffic.csv"),
        "14.6": ("monthly_workbook", SPLIT_FILENAME.replace(".xlsx", "-20261211-105238.xlsx")),
    }
    paths = {}
    for sid, (key, name) in outputs.items():
        paths[sid] = flow.work / name
        paths[sid].write_bytes(b'{"brands":[{"brand":"A"}]}' if name.endswith(".json") else b"old")
        flow.store.mark(sid, "DONE", outputs={key: str(paths[sid])})
    return paths


def _assert_main(runner, pending_from=None):
    state = RunState(runner.state.status_file, runner.state.duration_csv)
    for n in PIPELINE_STEP_NUMBERS:
        expected = "PENDING" if pending_from is not None and n >= pending_from else "DONE"
        assert runner.state.status_of(n) == state.status_of(n) == expected
    runner._run_one.assert_not_called()


def test_branch_run_rechecks_report_and_never_implicitly_runs_other_steps(flow):
    runner = flow.runner
    paths = _seed_old_branch(flow)
    review.mark_pending(flow.root)
    revision = review.view(flow.root)["revision"]
    assert runner.run_branch_step("14.2") == 3
    review.reject(flow.root, revision)
    assert runner.run_branch_step("14.2") == 3
    review.confirm(flow.root, revision)
    workbook(flow.root, "报告更新")
    assert runner.run_branch_step("14.2") == 3
    _assert_main(runner)
    runner._precheck_step_login.assert_not_called()
    assert all(path.is_file() for path in paths.values())
    review.mark_pending(flow.root)
    review.confirm(flow.root, review.view(flow.root)["revision"])
    assert runner.run_branch_step("14.1") == 0
    runner._precheck_step_login.assert_not_called()
    flow.expand.assert_not_called()
    assert flow.store.is_done("14.1")
    assert all(flow.store.get(sid)["status"] == "PENDING" for sid in SUBTASK_IDS[1:])
    # 仅重跑扩搜子步骤不再清空步骤16+既有状态/产物，已完成卡片保持DONE。
    _assert_main(runner)


def test_rerun_single_subtask_keeps_upstream_and_files_of_16_to_21(flow):
    paths = _seed_old_branch(flow)
    upstream = paths["14.1"].read_bytes()
    for count in (1, 2):
        assert flow.runner.run_branch_step("14.2") == 0
        assert flow.expand.call_count == count and flow.expand.call_args.kwargs["fresh"]
        assert paths["14.1"].read_bytes() == upstream
        assert paths["14.2"].read_bytes() != b"old"
        assert flow.store.is_done("14.1") and flow.store.is_done("14.2")
        assert all(flow.store.get(sid)["status"] == "PENDING" and not paths[sid].exists()
                   for sid in SUBTASK_IDS[2:])
        # 仅重跑扩搜子步骤保留步骤16+状态与既有产物（由用户按需再重跑下游）。
        _assert_main(flow.runner)
        assert all(p.read_bytes() == before for p, before in flow.keep.items())
    assert flow.runner._hold_ss_workflow.call_count == flow.runner._release_ss_workflow.call_count == 2


def test_branch_reset_clears_branch_and_downstream_main_outputs(flow):
    """重置分支(14.x)：更早分支保留；该子任务及之后的分支产物删除；
    16–21 的产物与状态一并清除（下游有运行步骤，不能只标待执行）；15 及更早主流程产物保留。"""
    paths = _seed_old_branch(flow)
    down = []
    for step in get_steps():
        if step.number >= 16:
            step.bind_cat(flow.runner.ctx)
            down.append(flow.root / step.artifacts[0])
    down_set = set(down)
    protected = {p: b for p, b in flow.keep.items() if p not in down_set}
    flow.runner.reset_branch("14.4")
    for sid, path in paths.items():
        assert path.is_file() == flow.store.is_done(sid) == (sid in SUBTASK_IDS[:3])
    for p in down:
        assert not p.exists(), f"下游产物未清除: {p}"
    assert all(p.exists() and p.read_bytes() == before for p, before in protected.items())
    _assert_main(flow.runner, 16)


def test_invalid_id_and_busy_export_leave_category_intact(flow):
    paths = _seed_old_branch(flow)
    before = flow.store.path.read_bytes()
    for method in (flow.runner.run_branch_step, flow.runner.reset_branch):
        with pytest.raises(ValueError):
            method("14.7")
    with export_operation(flow.root, "V1"), pytest.raises(ValueError, match="导出"):
        flow.runner.reset_branch("14.3")
    _assert_main(flow.runner)
    assert flow.store.path.read_bytes() == before
    assert all(p.is_file() for p in paths.values())


@pytest.mark.parametrize("reason", ["no_main", "missing_prerequisite", "login_unavailable"])
def test_failed_preconditions_cannot_reset_outputs_or_status(flow, reason):
    paths = _seed_old_branch(flow)
    if reason == "no_main":
        flow.main.unlink()
    elif reason == "missing_prerequisite":
        paths.pop("14.1").unlink()
    else:
        flow.runner._precheck_step_login.return_value = False
    before = flow.store.path.read_bytes()
    assert flow.runner.run_branch_step("14.2") == 2
    assert flow.store.path.read_bytes() == before
    assert all(p.is_file() for p in paths.values())
    flow.expand.assert_not_called()
    _assert_main(flow.runner)


@pytest.mark.parametrize("number", [14, 15, 16])
def test_explicit_main_reset_uses_review_boundary(flow, number):
    paths = _seed_old_branch(flow)
    flow.runner.reset_steps_from(number)
    _assert_main(flow.runner, number)
    assert flow.main.is_file() == (number > 14)
    assert review.report_path(flow.root).is_file() == (number > 15)
    for sid, path in paths.items():
        assert path.is_file() == flow.store.is_done(sid) == (number == 16)
    assert (flow.work / "user-note.txt").read_bytes() == b"untouched"
