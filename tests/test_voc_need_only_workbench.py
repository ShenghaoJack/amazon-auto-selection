# -*- coding: utf-8 -*-
"""步骤 20 精简模式（仅 Pangolinfo MCP + 痛点/好评/Need）与 WebUI 工作台接口单元测试。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest

from core.config import Config
from core.paths import Paths
from steps.base import StepContext
from steps.step19_voc import Step20Voc
from tools.voc import fast_aligned, pipeline as voc_pipeline
from tools.voc.asin_recovery import AsinRecovery


class _FakeLLM:
    """确定性离线 LLM Stub，覆盖提取、归并、语义裁判与精简 Need 提炼。"""

    def chat_json(self, prompt: str, *, temperature: float = 0.0, max_tokens: int = 2048, purpose: str = ""):
        if purpose.startswith("fast_ext"):
            return {
                "items": [
                    [0, "核心功能与效果", "出水流畅度", "+", "出水很顺畅"],
                    [0, "清洁与维护保养", "清洗便捷性", "-", "滤芯槽不好刷"],
                    [1, "核心功能与效果", "出水流畅度", "+", "水流稳定"],
                    [1, "清洁与维护保养", "清洗便捷性", "-", "死角难清理"],
                    [2, "耐用性与可靠性", "水泵寿命", "-", "用两周水泵停转"],
                ]
            }
        if purpose.startswith("fast_design"):
            if "出水流畅度" in prompt:
                return {"canonical": ["出水流畅度"], "map": {"出水顺畅度": "出水流畅度"}}
            if "清洗便捷性" in prompt:
                return {"canonical": ["清洗便捷性"], "map": {"拆洗方便性": "清洗便捷性"}}
            return {"canonical": ["水泵寿命"], "map": {}}
        if purpose.startswith("fast_tail"):
            return {"map": {}}
        if purpose.startswith("fast_judge"):
            return {"reject": []}
        if purpose.startswith("need_only_synth_"):
            return {
                "items": [
                    {"id": 0, "need_statement": "希望水流持续稳定且出水顺畅", "priority": "P2-卖点强化"},
                    {"id": 1, "need_statement": "希望整机易拆洗且无卫生死角", "priority": "P0-核心痛点"},
                ]
            }
        raise AssertionError(f"精简模式不应触发未预期的 LLM 调用: {purpose}")


def test_default_source_is_pangolinfo_only_and_skips_sellersprite_fallback(tmp_path: Path, monkeypatch):
    """默认仅启用 Pangolinfo MCP；且默认计划为先 positive 10页 + 后 critical 10页（sortBy=recent）。"""
    assert voc_pipeline.DEFAULT_SOURCE_PRIORITY == "pangolinfo"
    assert voc_pipeline.DEFAULT_PAGES_PER_PARENT == 20
    assert voc_pipeline.DEFAULT_STAR_MIX == "positive:10,critical:10"
    default_plan = voc_pipeline.build_collection_plan(
        voc_pipeline.DEFAULT_PAGES_PER_PARENT, voc_pipeline.DEFAULT_STAR_MIX
    )
    assert default_plan == [
        ("positive", "positive", [4, 5], 10),
        ("critical", "critical", [1, 2, 3], 10),
    ]

    cfg = Config({"CAT": "TestCat", "SITE": "美国", "PANGOLIN_MCP_KEY": "fake-key", "VOC_STAGE": "need_only"})
    col = voc_pipeline.Collector(str(tmp_path / "raw"), cfg, ["pangolinfo"], site="amz_us", log=lambda *_: None)
    assert col.sources == ["pangolinfo"]
    assert col.ss is None

    # 模拟 Pangolinfo 阶段后仍有未完成父体：collect_with_fallback 不得切入 sellersprite
    called_phases: list[str] = []

    def fake_collect_parents(parents, kids, pages_per_parent, star_mix):
        called_phases.append(col.source_phase)
        col.failed_parents["B0PARENT01"] = ["B0PARENT01", [], pages_per_parent, star_mix]

    monkeypatch.setattr(col, "collect_parents", fake_collect_parents)
    monkeypatch.setattr(col, "retry_failed", lambda: None)
    col.collect_with_fallback(["B0PARENT01"], {"B0PARENT01": []}, 5, voc_pipeline.DEFAULT_STAR_MIX)

    assert called_phases == ["pangolinfo"]
    stage_json = json.loads((tmp_path / "raw" / "采集来源阶段.json").read_text(encoding="utf-8"))
    assert stage_json["policy"] == "pangolinfo_only"
    assert stage_json["phase"] == "complete"

    # AsinRecovery 在单源 pangolinfo 下不得发起 sellersprite 跨源补抓
    plan = voc_pipeline.build_collection_plan(5, voc_pipeline.DEFAULT_STAR_MIX)
    catalog = {"products": [{"parent_asin": "B0PARENT01", "variant_asin": "B0CHILD001"}]}
    rec = AsinRecovery(col, tmp_path / "out", catalog, plan)
    rec.run([{"source": "pangolinfo", "parent_asin": "B0PARENT01", "queried_asin": "B0PARENT01",
              "source_stratum": "critical", "variant_asin": "", "asin_role": "unknown"}])
    assert rec.summary.get("pending_tasks", 0) == 0
    assert all(t["status"] == "skipped_single_source" for t in rec.tasks.values())


def test_fast_aligned_need_only_outputs_and_step20_validation(tmp_path: Path):
    """need_only 阶段仅输出痛点/好评对齐与 Need，跳过步骤18解法核查与老版14表V3工作簿校验。"""
    cat = "TestFountain"
    cat_dir = tmp_path / cat
    voc_dir = cat_dir / "19_VOC报告"
    fast_dir = voc_dir / "极速对齐分析"
    s18_dir = cat_dir / "18_标准化"
    s18_dir.mkdir(parents=True)
    import pandas as pd
    with pd.ExcelWriter(s18_dir / f"{cat}-属性标注-标准化交付.xlsx", engine="openpyxl") as w:
        pd.DataFrame([
            {"父ASIN": "B0P0000001", "变体ASIN": "B0C0000001", "品牌": "PetA", "产品类型": "饮水机", "细分产品类型": "不锈钢无线款", "新老品": "新品"},
            {"父ASIN": "B0P0000002", "变体ASIN": "B0C0000002", "品牌": "PetB", "产品类型": "饮水机", "细分产品类型": "塑料插电款", "新老品": "老品"},
        ]).to_excel(w, sheet_name="属性标注", index=False)

    reviews = [
        {"review_id": "R1", "parent_asin": "B0P0000001", "variant_asin": "B0C0000001",
         "star": 4, "review_title": "Good flow", "review_body": "Water flows smoothly, hard to clean filter slot."},
        {"review_id": "R2", "parent_asin": "B0P0000001", "variant_asin": "B0C0000001",
         "star": 3, "review_title": "Hard to wash", "review_body": "Steady water stream, corners are hard to scrub."},
        {"review_id": "R3", "parent_asin": "B0P0000002", "variant_asin": "B0C0000002",
         "star": 1, "review_title": "Pump died", "review_body": "Pump stopped after two weeks."},
    ]
    cfg = Config({"CAT": cat, "DATA_ROOT": str(tmp_path), "VOC_STAGE": "need_only", "VOC_FAST_NEED_MIN_MENTIONS": 2})

    summary = fast_aligned.run_fast_aligned(
        reviews, cfg, fast_dir, "美国", cat=cat, cat_dir=cat_dir,
        stage="need_only", log=lambda *_: None, llm_factory=lambda: _FakeLLM(),
    )

    assert summary["status"] == "complete"
    assert summary["voc_stage"] == "need_only"
    assert summary["needs_count"] == 2
    assert summary["step18_solution_checks"] == 0
    assert summary["unified_xlsx_path"] == ""
    assert not (fast_dir / f"{cat}_VOC全量分析与机会方案总表.xlsx").exists()

    xlsx_path = fast_dir / f"{cat}_极速痛点好评对齐报告.xlsx"
    assert xlsx_path.is_file()
    wb = openpyxl.load_workbook(xlsx_path, read_only=True)
    try:
        assert wb.sheetnames == ["按细分产品类型汇总", "10维大类汇总", "大类x小类_正负对齐", "高频Need汇总", "全量提取明细"]
    finally:
        wb.close()

    aligned = json.loads((fast_dir / "极速痛点好评对齐结果.json").read_text(encoding="utf-8"))
    assert len(aligned["needs"]) == 2
    assert aligned["needs"][0]["Need编号"] == "N001"
    assert aligned["needs"][1]["优先级"] == "P0-核心痛点"
    assert [s["细分产品类型"] for s in aligned["subtypes"]] == ["不锈钢无线款", "塑料插电款"]
    assert "不锈钢无线款" in aligned["by_subtype"]
    assert len(aligned["by_subtype"]["不锈钢无线款"]["needs"]) == 2
    assert aligned["by_subtype"]["塑料插电款"]["pain_mentions"] == 1

    # 写入流水线摘要，验证 Step20Voc.validate_artifacts 在无老版 14 表工作簿时通过
    (voc_dir / "VOC流水线摘要.json").write_text(json.dumps({
        "cat": cat,
        "voc_mode": "fast_aligned",
        "voc_stage": "need_only",
        "source_used": "pangolinfo",
        "unique_reviews": 3,
        "collection_pending_parents": [],
        "annotation_failed_reviews": 0,
        "asin_recovery": {"pending_tasks": 0},
        "fast_aligned": summary,
    }, ensure_ascii=False), encoding="utf-8")

    ctx = StepContext(config=cfg, paths=Paths(cfg))
    step = Step20Voc()
    step._cat = cat
    step._voc_stage = "need_only"
    assert step.artifacts == [f"19_VOC报告/极速对齐分析/{cat}_极速痛点好评对齐报告.xlsx"]
    step.validate_artifacts(ctx)  # 不应抛错


def test_webui_api_step20_voc_returns_structured_payload(tmp_path: Path):
    """WebUI /api/step20-voc 接口返回痛点、好评与 Need 结构化数据。"""
    from webui import server as srv

    cat = "DemoVoc"
    fast_dir = tmp_path / cat / "19_VOC报告" / "极速对齐分析"
    fast_dir.mkdir(parents=True)
    (fast_dir / "极速痛点好评对齐结果.json").write_text(json.dumps({
        "summary": {"voc_stage": "need_only", "reviews": 12, "aspects": 20, "praise_mentions": 11, "pain_mentions": 9},
        "categories": [{"大类": "功能表现与核心性能", "好评提及数": 11, "痛点提及数": 9, "合计提及数": 20, "痛点占比(%)": 45.0}],
        "subcategories": [{"大类": "功能表现与核心性能", "规范小类": "出水流畅度", "好评提及数": 11, "痛点提及数": 9, "合计提及数": 20, "痛点占比(%)": 45.0, "正负双侧对齐": "是"}],
        "needs": [{"Need编号": "N001", "优先级": "P1-重点改进", "大类": "功能表现与核心性能", "规范小类": "出水流畅度", "Need本质需求": "希望水流稳定顺畅", "痛点提及数": 9, "好评提及数": 11, "痛点占比(%)": 45.0}],
        "subtypes": [{"细分产品类型": "不锈钢无线款", "产品类型": "饮水机", "好评提及数": 11, "痛点提及数": 9, "合计提及数": 20, "痛点占比(%)": 45.0}],
        "by_subtype": {"不锈钢无线款": {"categories": [], "subcategories": [], "needs": []}},
    }, ensure_ascii=False), encoding="utf-8")
    (fast_dir / f"{cat}_极速痛点好评对齐报告.xlsx").write_bytes(b"xlsx-placeholder")

    dummy = SimpleNamespace(
        _require_cat=lambda c: None,
        _status_cfg=lambda f: {"CAT": cat, "DATA_ROOT": str(tmp_path)},
    )
    payload = srv.Handler._api_step20_voc(dummy, {"file": ["demo.yaml"]})
    assert payload["ok"] is True and payload["ready"] is True
    assert payload["voc_stage"] == "need_only"
    assert len(payload["categories"]) == 1
    assert len(payload["subcategories"]) == 1
    assert len(payload["needs"]) == 1
    assert len(payload["subtypes"]) == 1
    assert "不锈钢无线款" in payload["by_subtype"]
    assert "kind=voc_fast" in payload["xlsx_download"]


def test_resolve_parents_reads_unique_asin_summary_sheet_only(tmp_path: Path):
    """父/子 ASIN 清单仅从步骤19关联工作簿的「唯一ASIN属性汇总」sheet 读取，不再读步骤14/10。"""
    from tools.brand_monthly_split.config import OUTPUT_DIR_NAME, STANDARDIZED_FILENAME

    cat = "TestCat"
    cat_dir = tmp_path / cat
    # 故意放一份旧的步骤10 parents.txt，确认不会被读取
    cat_dir.mkdir(parents=True)
    (cat_dir / f"{cat}-parents.txt").write_text("B0OLDSTEP10\n", encoding="utf-8")

    with pytest.raises(FileNotFoundError, match="唯一ASIN属性汇总"):
        voc_pipeline.resolve_parents(str(cat_dir), cat)

    # 写入含双行表头的「唯一ASIN属性汇总」工作簿
    std_dir = cat_dir / OUTPUT_DIR_NAME
    std_dir.mkdir(parents=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "唯一ASIN属性汇总"
    ws.append(["基础与销量信息", "基础与销量信息", "基础与销量信息", "基础与销量信息", "基础与销量信息", "基础与销量信息"])
    ws.append(["父ASIN", "变体ASIN", "品牌", "商品标题", "变体月销量", "产品细分类型"])
    ws.append(["B0PAR00001", "B0CHD00001", "BrandA", "Fountain A", 120, "不锈钢无线款"])
    ws.append(["B0PAR00001", "B0CHD00002", "BrandA", "Fountain A2", 80, "不锈钢无线款"])
    ws.append(["B0PAR00002", "B0CHD00003", "BrandB", "Fountain B", 500, "塑料插电款"])
    wb.save(std_dir / STANDARDIZED_FILENAME)

    parents, kids, meta, src = voc_pipeline.resolve_parents(str(cat_dir), cat)
    assert parents == ["B0PAR00002", "B0PAR00001"]  # 按销量降序
    assert kids["B0PAR00001"] == ["B0CHD00001", "B0CHD00002"]
    assert kids["B0PAR00002"] == ["B0CHD00003"]
    assert meta["B0PAR00002"]["brand"] == "BrandB"
    assert "唯一ASIN属性汇总" in src
    assert "B0OLDSTEP10" not in parents

