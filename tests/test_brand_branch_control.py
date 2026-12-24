"""正式 14.x 分支的单步、重置与步骤 16 衔接。仅操作临时类目，外部服务均由替身提供。"""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import openpyxl
import pytest

from core.config import Config
from core.errors import StepDataError
from tools.brand_monthly_split import live_adapters as live, runner
from tools.brand_monthly_split.branch_control import branch_files
from tools.brand_monthly_split.config import (
    OUTPUT_DIR_NAME, SPLIT_FILENAME, STATE_FILE_NAME, STEP14_XLSX_REL, SUBTASK_IDS, SubtaskStateStore,
)


@pytest.fixture
def branch(tmp_path, monkeypatch):
    root = tmp_path / "Demo-US-202402"
    main = root / STEP14_XLSX_REL
    main.parent.mkdir(parents=True)
    cfg = Config({"CAT": root.name, "COMPETITOR_MONTH": "202402", "LLM_API_KEY": "test", "SITE": "美国"})
    ctx = SimpleNamespace(config=cfg, paths=SimpleNamespace(cat_root=root), mcp=Mock())
    asin, parent = "B0CRYHGHP5", "B0CRYPT73J"
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "AI已补充"
    sheet.append(["父ASIN", "变体ASIN", "品牌", "变体月销量", "变体月销额", "上架时间"])
    sheet.append([parent, asin, "Demo", 100, 3000, "2022-01-01"])
    book.save(main)
    book.close()
    (root / f"{root.name}-used-keywords.txt").write_text("[核心大词]\ncat feeder\n", encoding="utf8")
    (root / "15_选品报告确认.json").write_text('{"status":"confirmed"}')
    expand = Mock(return_value=[{"source_file": "ss.xlsx", "keyword": "cat feeder", "brand_query": "Demo",
                                 "records": [{"ASIN": asin, "父ASIN": parent, "品牌": "Demo", "商品标题": "Cat Feeder"}]}])
    verify = Mock(return_value=lambda a: dict(page_selected_asin=a, parent_asin=parent,
                  page_brand="Demo", child_asins=[asin], title="Cat Feeder", listed_date_raw="2022-01-01"))
    history = Mock(return_value=[dict(month="2024-02", asin=asin, parent_asin=parent, monthly_sales=100,
                                      listed_date_raw="2022-01-01", price=29, variant_count=1)])
    traffic = Mock(return_value=[])
    monkeypatch.setattr(live, "run_live_sellersprite_expand", expand)
    monkeypatch.setattr(live, "make_step10_page_fetcher", verify)
    monkeypatch.setattr(live, "make_llm_relevance_reviewer", lambda *a, **kw: lambda r: {"decision": "keep"})
    monkeypatch.setattr(live, "fetch_live_monthly_ss_records", history)
    monkeypatch.setattr(live, "fetch_live_monthly_traffic_records", traffic)
    return ctx, SubtaskStateStore(root / OUTPUT_DIR_NAME), (expand, verify, history, traffic)


def test_explicit_run_only_invalidates_later_stages_then_continues(branch):
    ctx, store, calls = branch
    path = runner.collect_after_review(ctx)
    assert path.is_file()
    events = []

    def before():
        events.append(store.is_done("14.6") and not path.exists())

    runner.run_branch_step(ctx, "14.3", before_run=before)
    assert events == [True]
    assert not path.exists()
    assert [store.is_done(s) for s in SUBTASK_IDS] == [True] * 3 + [False] * 3
    assert not (store.out_dir / "monthly_valid_variants_with_traffic.json").exists()
    assert store.get("14.3")["duration_sec"] >= 0 and store.get("14.3")["started_at"]
    assert [m.call_count for m in calls] == [1, 2, 1, 1]
    assert runner.collect_after_review(ctx).is_file()
    runner.collect_after_review(ctx, reuse_completed=True)
    assert [m.call_count for m in calls] == [1, 2, 2, 2]
    assert all(m.call_args.kwargs["fresh"] for m in calls)


@pytest.mark.parametrize("kind", ["bad_zip", "bad_columns"])
def test_invalid_main_does_not_invalidate_branch(branch, kind):
    ctx, store, _ = branch
    monthly = runner.collect_after_review(ctx)
    before = store.load()
    main = ctx.paths.cat_root / STEP14_XLSX_REL
    if kind == "bad_zip":
        main.write_bytes(b"invalid workbook")
    else:
        book = openpyxl.Workbook()
        book.active.title = "AI已补充"
        book.active.append(["ASIN", "Brand"])
        book.save(main)
        book.close()
    callback = Mock()
    with pytest.raises(StepDataError, match="主表无效"):
        runner.run_branch_step(ctx, "14.1", before_run=callback)
    callback.assert_not_called()
    assert monthly.is_file() and store.load() == before


def test_locked_file_and_callback_failure_restore_all_products(branch, monkeypatch):
    ctx, store, _ = branch
    monthly = runner.collect_after_review(ctx)
    original = {p: p.read_bytes() for p in store.out_dir.iterdir() if p.is_file()}
    callback = Mock(side_effect=RuntimeError("callback failure"))
    rename = Path.rename

    def locked(path, destination):
        if path == monthly:
            assert not (store.out_dir / "estimate_summary.json").exists()
            raise PermissionError("file locked")
        return rename(path, destination)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", locked)
        with pytest.raises(StepDataError, match="占用"):
            runner.run_branch_step(ctx, "14.5", before_run=callback)
        callback.assert_not_called()
        assert all(p.read_bytes() == contents for p, contents in original.items())
    with pytest.raises(RuntimeError, match="callback failure"):
        runner.run_branch_step(ctx, "14.5", before_run=callback)
    callback.assert_called_once()
    assert all(p.read_bytes() == contents for p, contents in original.items())
    assert not list(store.out_dir.glob(".reset-*"))


def test_registered_files_only_and_legacy_alternate_name(branch):
    ctx, store, _ = branch
    root = ctx.paths.cat_root
    monthly = runner.collect_after_review(ctx)
    assert branch_files(root, "14.6")[0] == monthly
    assert (store.out_dir / "monthly_valid_variants.json") in branch_files(root, "14.4")
    assert monthly not in branch_files(root, "14.5")
    data = store.load()
    for status in ("PENDING", "RUNNING", "FAILED"):
        data["subtasks"]["14.6"]["status"] = status
        store.save(data)
        assert not branch_files(root, "14.6")
    alt = monthly.with_name(monthly.stem + "-另存.xlsx")
    alt.write_bytes(b"legacy workbook")
    data.pop("branch")
    data["subtasks"]["14.6"] = {"outputs": {"monthly_workbook": str(alt), "junk": str(root / STEP14_XLSX_REL)}}
    store.save(data)
    assert branch_files(root, "14.6") == [alt]
    runner.reset_branch(ctx, "14.6")
    assert not alt.exists() and not monthly.exists()
    assert (root / STEP14_XLSX_REL).exists()


def test_explicit_legacy_reset_resumes_after_valid_prefix(branch, monkeypatch):
    ctx, store, _ = branch
    runner.collect_after_review(ctx)
    data = store.load()
    data.pop("branch")
    store.save(data)
    runner.reset_branch(ctx, "14.2")
    select = Mock(side_effect=AssertionError("14.1 已完成"))
    monkeypatch.setattr(runner, "run_brand_selection", select)
    assert runner.collect_after_review(ctx, reuse_completed=True).is_file()
    select.assert_not_called()


@pytest.mark.parametrize("error", [RuntimeError("failed"), KeyboardInterrupt()])
def test_failed_or_interrupted_collection_resumes_at_first_unfinished(branch, error):
    ctx, store, calls = branch
    calls[2].side_effect = error
    with pytest.raises(type(error)):
        runner.collect_after_review(ctx)
    assert store.is_done("14.3") and store.get("14.4")["status"] in {"FAILED", "INTERRUPTED"}
    calls[2].side_effect = None
    runner.collect_after_review(ctx)
    assert [m.call_count for m in calls] == [1, 1, 2, 1]


def test_missing_inputs_block_before_invalidation_and_legacy_prefix_is_supported(branch):
    ctx, store, calls = branch
    callback = Mock()
    with pytest.raises(StepDataError, match="14.1"):
        runner.run_branch_step(ctx, "14.4", before_run=callback)
    callback.assert_not_called()
    runner.collect_after_review(ctx)
    data = store.load()
    data.pop("branch")
    store.save(data)
    runner.run_branch_step(ctx, "14.6")
    assert [m.call_count for m in calls] == [1, 1, 1, 1]
    (store.out_dir / "monthly_valid_variants_with_traffic.json").unlink()
    with pytest.raises(StepDataError, match="14.5"):
        runner.run_branch_step(ctx, "14.6", before_run=callback)
    callback.assert_not_called()
    assert store.is_done("14.6")
    runner.collect_after_review(ctx)
    assert [m.call_count for m in calls] == [1, 1, 1, 2]


def test_new_keywords_expire_completed_branch(branch):
    ctx, store, calls = branch
    runner.collect_after_review(ctx)
    root = ctx.paths.cat_root
    (root / f"{root.name}-used-keywords.txt").write_text("[核心大词]\npet feeder\n", encoding="utf8")
    with pytest.raises(StepDataError, match="14.1"):
        runner.run_branch_step(ctx, "14.4")
    runner.collect_after_review(ctx, reuse_completed=True)
    assert [m.call_count for m in calls] == [2, 2, 2, 2]


def test_corrupt_monthly_workbook_only_reruns_estimation(branch):
    ctx, store, calls = branch
    path = runner.collect_after_review(ctx)
    path.write_bytes(b"truncated")
    path = runner.collect_after_review(ctx, reuse_completed=True)
    with path.open("rb") as f:
        assert f.read(2) == b"PK"
    assert store.is_done("14.6")
    assert [m.call_count for m in calls] == [1, 1, 1, 1]


def test_reset_removes_registered_products_but_preserves_sources(branch):
    ctx, store, calls = branch
    root, work = ctx.paths.cat_root, store.out_dir
    with pytest.raises(ValueError):
        runner.reset_branch(ctx, "14.0")
    assert runner.reset_branch(SimpleNamespace(paths=ctx.paths), "14.1") == []
    assert not work.exists()
    monthly = runner.collect_after_review(ctx)
    alt = monthly.with_name(monthly.stem + "-20261216-235959.xlsx")
    alt.write_bytes(b"copy")
    user_file = work / "manual.xlsx"
    user_file.write_bytes(b"manual")
    raw = work / "14_2_raw_exports" / "upload.xlsx"
    raw.parent.mkdir()
    raw.write_bytes(b"source")
    data = store.load()
    data["subtasks"]["14.6"]["outputs"].update(
        monthly_workbook=str(alt), arbitrary=str(root / STEP14_XLSX_REL), note=str(user_file))
    store.save(data)
    runner.reset_branch(ctx, "14.4")
    assert not alt.exists() and not (work / SPLIT_FILENAME).exists()
    assert user_file.read_bytes() == b"manual" and raw.read_bytes() == b"source"
    assert (root / STEP14_XLSX_REL).exists() and (root / "15_选品报告确认.json").exists()
    assert (work / "parent_child_map.json").exists()
    # 2026-12-24: 14.x 日志统一写主 pipeline-progress.log（不再写 work/run.log）。
    assert not (work / "run.log").exists()
    assert (root / "20_备份与监控" / "pipeline-progress.log").exists()
    assert json.loads((work / STATE_FILE_NAME).read_text(encoding="utf8"))["subtasks"]["14.4"]["status"] == "PENDING"
    runner.collect_after_review(ctx)
    assert [m.call_count for m in calls] == [1, 1, 2, 2]


def test_old_interrupted_branch_only_resumes_matching_input(branch, monkeypatch):
    ctx, store, calls = branch
    runner.collect_after_review(ctx)
    data = store.load()
    data.pop("branch")
    data["subtasks"]["14.2"]["status"] = "RUNNING"
    store.save(data)
    select = Mock(wraps=runner.run_brand_selection)
    monkeypatch.setattr(runner, "run_brand_selection", select)
    assert runner.collect_after_review(ctx, reuse_completed=True).is_file()
    select.assert_not_called()
    assert calls[0].call_count == 2
    data["subtasks"]["14.1"]["params_snapshot"].pop("months")
    store.save(data)
    assert runner.collect_after_review(ctx, reuse_completed=True).is_file()
    select.assert_called_once()


def test_reset_step16_keeps_branch_and_reuses_without_rerun(branch):
    """重置 16–21 后回到步骤 16：14.1–14.6 已完成且就绪 → 直接复用，不重跑。"""
    ctx, store, calls = branch
    runner.collect_after_review(ctx)
    assert all(store.is_done(s) for s in SUBTASK_IDS)
    runner.collect_after_review(ctx, reuse_completed=True)
    assert [m.call_count for m in calls] == [1, 1, 1, 1]
    assert all(store.is_done(s) for s in SUBTASK_IDS)


def test_legacy_no_fingerprint_all_done_is_reused(branch):
    """无 branch 指纹（老状态/被清过）但 6 个子任务都 DONE 且产物就绪 → 直接复用。"""
    ctx, store, calls = branch
    runner.collect_after_review(ctx)
    data = store.load()
    data.pop("branch")
    store.save(data)
    runner.collect_after_review(ctx, reuse_completed=True)
    assert [m.call_count for m in calls] == [1, 1, 1, 1]


def test_reset_each_subtask_resumes_from_that_subtask(branch):
    """14.1–14.6 任意子任务重置后，都能从该子任务续跑，上游不重跑。"""
    ctx, store, calls = branch
    runner.collect_after_review(ctx)
    runner.reset_branch(ctx, "14.2")
    runner.collect_after_review(ctx, reuse_completed=True)
    assert [m.call_count for m in calls] == [2, 2, 2, 2]
    assert all(store.is_done(s) for s in SUBTASK_IDS)

    runner.reset_branch(ctx, "14.3")
    runner.collect_after_review(ctx, reuse_completed=True)
    # 14.2 不重跑（expand 保持 2），14.3 及以后重跑
    assert [m.call_count for m in calls] == [2, 3, 3, 3]
    assert all(store.is_done(s) for s in SUBTASK_IDS)


def test_reset_14_1_reruns_whole_branch(branch):
    ctx, store, calls = branch
    runner.collect_after_review(ctx)
    runner.reset_branch(ctx, "14.1")
    runner.collect_after_review(ctx, reuse_completed=True)
    assert [m.call_count for m in calls] == [2, 2, 2, 2]
    assert all(store.is_done(s) for s in SUBTASK_IDS)


def test_web_expand_default_change_does_not_invalidate_completed_branch(branch):
    """仅 14.2 网页扩搜调优参数默认值变化（如 web_expand_keywords_limit 2→0）时，已完成分支直接复用不重跑。"""
    ctx, store, calls = branch
    runner.collect_after_review(ctx)
    data = store.load()
    # 模拟旧版已完成状态：params_snapshot 记着旧值 2/3，且 branch.input_sha256 为旧指纹
    for sid in SUBTASK_IDS:
        snap = data["subtasks"][sid].get("params_snapshot") or {}
        snap["web_expand_keywords_limit"] = 2
        snap["web_expand_pages"] = 3
        data["subtasks"][sid]["params_snapshot"] = snap
    data["branch"] = {"input_sha256": "legacy-hash-with-web-expand-2", "pending": False}
    store.save(data)
    runner.collect_after_review(ctx, reuse_completed=True)
    assert [m.call_count for m in calls] == [1, 1, 1, 1]
    assert all(store.is_done(s) for s in SUBTASK_IDS)


def test_step16_skips_browser_login_precheck_when_branch_reusable(branch, monkeypatch):
    """14.1–14.6 已完成可复用或仅剩纯本地 14.6 时，从步骤 16 跑不触发浏览器登录预检查。"""
    from core.orchestrator import PipelineRunner

    ctx, store, _ = branch
    runner.collect_after_review(ctx)
    orch = PipelineRunner.__new__(PipelineRunner)
    orch.config = ctx.config
    orch.ctx = ctx
    orch.log = Mock()
    cookie_spy = Mock()
    monkeypatch.setattr(orch, "_precheck_cookie", cookie_spy)

    # 1) 14.1–14.6 全部完成 → 无需任何登录态，_precheck_login([16]) 直接跳过
    assert orch._step16_expansion_login_needs() == (False, False, False)
    orch._precheck_login([16])
    cookie_spy.assert_not_called()

    # 2) 仅重置纯本地 14.6 → 仍无需浏览器
    runner.reset_branch(ctx, "14.6")
    assert orch._step16_expansion_login_needs() == (False, False, False)

    # 3) 重置 14.5 → 仅需卖家精灵，无需 COOKIE / 亚马逊
    runner.reset_branch(ctx, "14.5")
    assert orch._step16_expansion_login_needs() == (False, False, True)

    # 4) 重置 14.2 → 续跑需要全套登录态；但若单步跑步骤 16 且已有完好月表，直接复用无需浏览器
    runner.reset_branch(ctx, "14.2")
    assert orch._step16_expansion_login_needs() == (True, True, True)

    # 重建月表并模拟单步步骤 16（即便 14.2 状态为 RUNNING，也不重跑 14.x、不弹浏览器）
    runner.collect_after_review(ctx)
    data = store.load()
    data["subtasks"]["14.2"]["status"] = "RUNNING"
    store.save(data)
    orch.paths = ctx.paths
    orch._single_step_mode = True
    assert orch._step16_expansion_login_needs() == (False, False, False)


def test_reconfirm_step15_does_not_invalidate_completed_branch(branch):
    """重跑并重新确认步骤 15（改写 15_选品报告确认.json）不应作废已完成的 14.1–14.6。"""
    ctx, store, calls = branch
    runner.collect_after_review(ctx)
    (ctx.paths.cat_root / "15_选品报告确认.json").write_text(
        '{"status":"confirmed","confirmed_at":"2026-12-22T10:09:00"}', encoding="utf-8"
    )
    runner.collect_after_review(ctx, reuse_completed=True)
    assert [m.call_count for m in calls] == [1, 1, 1, 1]
    assert all(store.is_done(s) for s in SUBTASK_IDS)
