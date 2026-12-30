# -*- coding: utf-8 -*-
"""步骤 19/20 子步骤按需显示/实时进度/产物映射 与 类目中心工作流顺序进度 单元测试。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from core.substep_progress import (
    STATE_FILENAME,
    SubstepTracker,
    filter_substep_files,
    read_step_substeps_snapshot,
)
from tools.brand_monthly_split.config import OUTPUT_DIR_NAME, SubtaskStateStore
from webui import server as srv


def _touch(p: Path, text: str = "ok") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_substep_tracker_lifecycle_visibility_and_residual_guard(tmp_path: Path):
    cat_root = tmp_path / "DemoCat"
    step_dir = cat_root / "19_新老品四维分析"
    tracker = SubstepTracker(step_dir, 19)
    tracker.reset()

    # 主步骤 PENDING 时整块隐藏
    snap_pending = read_step_substeps_snapshot(
        cat_root, 19, main_status="PENDING", active=False, run_started=None, files=[], file_source="live"
    )
    assert snap_pending["visible"] is False

    # 模拟 19.1 完成，19.2 正在运行，19.6 跳过
    with tracker.stage("19.1"):
        pass
    tracker.start("19.2")
    tracker.skip("19.6", "未启用 AI 定向核验")

    live_files = [
        {"name": "19_新老品四维分析/innovation.json"},
        {"name": "19_新老品四维分析/summary.json"},
        {"name": f"19_新老品四维分析/{STATE_FILENAME}"},
    ]
    snap_run = read_step_substeps_snapshot(
        cat_root, 19, main_status="RUNNING", active=True, run_started="2020-01-01 00:00:00",
        files=live_files, file_source="live",
    )
    assert snap_run["visible"] is True
    assert snap_run["substeps"]["19.1"]["status"] == "DONE"
    assert snap_run["substeps"]["19.2"]["status"] == "RUNNING"
    assert snap_run["substeps"]["19.6"]["status"] == "SKIP"
    assert snap_run["substeps"]["19.2"]["file_count"] == 2  # innovation.json + summary.json，不含 substep_state.json

    # 进程非存活时，残留 RUNNING 自动判 INTERRUPTED（防止假闪动）
    snap_dead = read_step_substeps_snapshot(
        cat_root, 19, main_status="RUNNING", active=False, run_started=None,
        files=live_files, file_source="live",
    )
    assert snap_dead["substeps"]["19.2"]["status"] == "INTERRUPTED"

    # 异常抛出时 stage 自动记录 FAILED
    with pytest.raises(RuntimeError, match="boom"):
        with tracker.stage("19.3"):
            raise RuntimeError("boom")
    snap_fail = read_step_substeps_snapshot(
        cat_root, 19, main_status="FAILED", active=False, run_started=None,
        files=live_files, file_source="live",
    )
    assert snap_fail["visible"] is True
    assert snap_fail["substeps"]["19.3"]["status"] == "FAILED"
    assert "boom" in snap_fail["substeps"]["19.3"]["error"]


def test_substep_legacy_fallback_and_voc_pattern_matching(tmp_path: Path):
    cat_root = tmp_path / "LegacyCat"
    files = [
        {"name": "19_VOC报告/采集审计.csv"},
        {"name": "19_VOC报告/1_采集原始数据/pangolinfo_raw.jsonl"},
        {"name": "19_VOC报告/去重审计.csv"},
        {"name": "19_VOC报告/极速对齐分析/LegacyCat_极速痛点好评对齐报告.xlsx"},
        {"name": "19_VOC报告/极速对齐分析/极速痛点好评对齐结果.json"},
        {"name": "19_VOC报告/极速对齐分析/外部接口推送记录.json"},
        {"name": "19_VOC报告/VOC流水线摘要.json"},
        {"name": f"19_VOC报告/{STATE_FILENAME}"},
    ]
    assert len(filter_substep_files(files, "20.1")) == 2
    assert len(filter_substep_files(files, "20.2")) == 1
    assert len(filter_substep_files(files, "20.3")) == 1
    assert len(filter_substep_files(files, "20.4")) == 2
    assert len(filter_substep_files(files, "20.5")) == 0
    assert len(filter_substep_files(files, "20.7")) == 0
    assert len(filter_substep_files(files, "20.8")) == 4  # 对齐报告 + 对齐结果 + 推送记录 + 流水线摘要

    # 无 substep_state.json 的旧已完成类目：可选未产文件的 20.5/20.6/20.7 推为 SKIP，其余 DONE
    snap = read_step_substeps_snapshot(
        cat_root, 20, main_status="DONE", active=False, run_started=None,
        files=files, file_source="archive",
    )
    assert snap["visible"] is True
    assert snap["substeps"]["20.1"]["status"] == "DONE"
    assert snap["substeps"]["20.5"]["status"] == "SKIP"
    assert snap["substeps"]["20.7"]["status"] == "SKIP"
    assert snap["substeps"]["20.8"]["status"] == "DONE"
    assert snap["substeps"]["20.8"]["file_count"] == 4


def test_api_step_files_substep_filter_and_main_step_shows_all_live_files(tmp_path: Path, monkeypatch):
    """子步骤只显示本环节产物，点击主步骤卡片显示全部文件，且隐藏内部 substep_state.json。"""
    monkeypatch.setattr(srv, "PROJECT_ROOT", tmp_path)
    cat = "TestCat-US"
    cat_root = tmp_path / "data" / cat
    voc_dir = cat_root / "19_VOC报告"
    _touch(voc_dir / "采集审计.csv")
    _touch(voc_dir / "1_采集原始数据" / "pangolinfo_raw.jsonl")
    _touch(voc_dir / "去重审计.csv")
    _touch(voc_dir / "VOC流水线摘要.json", "{}")
    _touch(voc_dir / STATE_FILENAME, "{}")

    dummy = SimpleNamespace(
        _status_cfg=lambda f: {"CAT": cat, "DATA_ROOT": str(tmp_path / "data")},
    )
    # 主步骤 20 (source=auto，无归档自动回退 live)：显示全部 4 个业务文件，排除 substep_state.json
    all_res = srv.Handler._api_step_files(dummy, {"file": ["demo.yaml"], "step": ["20"], "source": ["auto"]})
    assert all_res["ok"] is True
    assert all_res["source"] == "live"
    all_names = {f["name"] for f in all_res["files"]}
    assert all_names == {
        "19_VOC报告/采集审计.csv",
        "19_VOC报告/1_采集原始数据/pangolinfo_raw.jsonl",
        "19_VOC报告/去重审计.csv",
        "19_VOC报告/VOC流水线摘要.json",
    }
    assert all(not n.endswith(STATE_FILENAME) for n in all_names)

    # 子步骤 20.1：仅返回采集相关 2 个文件
    sub1 = srv.Handler._api_step_files(dummy, {"file": ["demo.yaml"], "step": ["20.1"], "source": ["auto"]})
    assert sub1["ok"] is True and sub1["parent_step"] == 20
    assert {f["name"] for f in sub1["files"]} == {
        "19_VOC报告/采集审计.csv",
        "19_VOC报告/1_采集原始数据/pangolinfo_raw.jsonl",
    }

    # 子步骤 20.2：仅返回去重相关 1 个文件
    sub2 = srv.Handler._api_step_files(dummy, {"file": ["demo.yaml"], "step": ["20.2"], "source": ["auto"]})
    assert {f["name"] for f in sub2["files"]} == {"19_VOC报告/去重审计.csv"}

    # 所有子步骤文件集合必须是主步骤文件的子集
    assert {f["name"] for f in sub1["files"]} <= all_names
    assert {f["name"] for f in sub2["files"]} <= all_names


def test_hub_workflow_progress_follows_real_workflow_order(tmp_path: Path):
    """类目中心严格按 00..15 → 14.1..14.6 → 16..18 → 19(19.1..19.7) → 20(20.1..20.8) → 21 顺序显示。"""
    root = tmp_path / "IceCream"
    root.mkdir()

    # 1. 刚跑完步骤 15（00..15 DONE，16..21 PENDING，14.1..14.6 未开始）→ 必须显示 待续步骤14.1
    st = ["DONE"] * 16 + ["PENDING"] * 6
    cur, run_l, fail_l = srv._hub_workflow_progress(root, st, alive=False, live_started="", branch_only=False)
    assert cur == "待续步骤14.1" and run_l == [] and fail_l == []

    # 2. 14.1、14.2 DONE，14.3 尚未运行 → 显示 待续步骤14.3
    store = SubtaskStateStore(root / OUTPUT_DIR_NAME)
    store.mark("14.1", "DONE")
    store.mark("14.2", "DONE")
    cur, run_l, fail_l = srv._hub_workflow_progress(root, st, alive=False, live_started="", branch_only=False)
    assert cur == "待续步骤14.3"

    # 3. 14.3 中断（残留 RUNNING 但无存活进程）→ 显示 卡在步骤14.3(INTERRUPTED)，与运行台一致
    store.mark("14.3", "RUNNING")
    cur, run_l, fail_l = srv._hub_workflow_progress(root, st, alive=False, live_started="", branch_only=False)
    assert cur == "卡在步骤14.3(INTERRUPTED)"
    assert fail_l == ["14.3"]

    # 4. 14.1–14.6 全部完成后，16 仍 PENDING → 显示 待续步骤16
    for sid in ("14.3", "14.4", "14.5", "14.6"):
        store.mark(sid, "DONE")
    cur, run_l, fail_l = srv._hub_workflow_progress(root, st, alive=False, live_started="", branch_only=False)
    assert cur == "待续步骤16" and fail_l == []

    # 5. 步骤 19 运行中且当前子步骤为 19.4 → 精确显示 步骤19.4 运行中
    st19 = ["DONE"] * 19 + ["RUNNING", "PENDING", "PENDING"]
    t19 = SubstepTracker(root / "19_新老品四维分析", 19)
    t19.reset()
    t19.start("19.4")
    cur, run_l, fail_l = srv._hub_workflow_progress(root, st19, alive=True, live_started="2020-01-01 00:00:00", branch_only=False)
    assert cur == "步骤19.4 运行中" and run_l == ["19.4"]

    # 6. 步骤 20 运行中且当前子步骤为 20.3 → 精确显示 步骤20.3 运行中
    st20 = ["DONE"] * 20 + ["RUNNING", "PENDING"]
    t20 = SubstepTracker(root / "19_VOC报告", 20)
    t20.reset()
    t20.start("20.3")
    cur, run_l, fail_l = srv._hub_workflow_progress(root, st20, alive=True, live_started="2020-01-01 00:00:00", branch_only=False)
    assert cur == "步骤20.3 运行中" and run_l == ["20.3"]

    # 7. 兼容旧场景：14.x 无失败，主步骤 16 自身 INTERRUPTED → 保持 卡在步骤16(INTERRUPTED)
    root_old = tmp_path / "Legacy16"
    root_old.mkdir()
    st_old = ["DONE"] * 16 + ["INTERRUPTED"] + ["PENDING"] * 5
    cur, run_l, fail_l = srv._hub_workflow_progress(root_old, st_old, alive=False, live_started="", branch_only=False)
    assert cur == "卡在步骤16(INTERRUPTED)" and fail_l == ["16"]
