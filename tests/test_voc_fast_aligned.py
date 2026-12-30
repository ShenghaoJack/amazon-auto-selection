# -*- coding: utf-8 -*-
"""Unit tests for Step 20 fast_aligned full 6-stage VOC engine (reliability + Stage 5-6)."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from core.config import Config
from tools.voc import annotate
from tools.voc.fast_aligned import VERSION, run_fast_aligned


class _MockFastLLM:
    """Deterministic mock LLM covering extract, split-retry, consolidate, judge, and Stage 5 chain."""

    def __init__(self, *, fail_large_extract: bool = False, fail_judge: bool = False):
        self.calls: list[str] = []
        self.fail_large_extract = fail_large_extract
        self.fail_judge = fail_judge

    def chat_json(self, prompt: str, temperature: float = 0.1, max_tokens: int = 4096, purpose: str = ""):
        self.calls.append(purpose)
        if purpose.startswith("fast_extract_"):
            # Count reviews in prompt
            rev_lines = [ln for ln in prompt.splitlines() if ln.startswith("[")]
            if self.fail_large_extract and len(rev_lines) >= 4:
                raise RuntimeError("simulated truncation on large batch")
            items = []
            for idx, ln in enumerate(rev_lines):
                if "rotor jams" in ln:
                    items.append([idx, "核心功能与效果", "转子卡粮", "-", "频繁卡粮不出粮"])
                    items.append([idx, "核心功能与效果", "定时出粮准确性", "+", "按时出粮很省心"])
                elif "Metal bowl" in ln:
                    items.append([idx, "核心功能与效果", "传感器抗干扰", "-", "金属碗干扰传感器致门反复开合"])
                    items.append([idx, "核心功能与效果", "远程喂食控制", "+", "可通过手机远程喂食"])
                elif "bluetooth" in ln:
                    items.append([idx, "核心功能与效果", "出粮顺畅度", "+", "混冻干未卡粮"])
                    items.append([idx, "核心功能与效果", "蓝牙连接", "-", "蓝牙无法被手机识别"])
                    items.append([idx, "核心功能与效果", "WiFi连接稳定性", "-", "经常断连无法重连"])
                    items.append([idx, "核心功能与效果", "App远程控制", "+", "App远程手动喂食方便"])
                else:
                    items.append([idx, "核心功能与效果", "出粮顺畅度", "-", "大颗粒卡粮"])
            return {"items": items}
        if purpose.startswith("fast_design_"):
            return {
                "canonical": ["出粮顺畅度", "定时出粮准确性", "RFID识别", "App远程控制", "WiFi连接稳定性"],
                "map": {
                    "转子卡粮": "出粮顺畅度",
                    "出粮顺畅度": "出粮顺畅度",
                    "定时出粮准确性": "定时出粮准确性",
                    "传感器抗干扰": "RFID识别",       # Intentional bad merge for judge
                    "蓝牙连接": "WiFi连接稳定性",     # Intentional bad merge for judge
                    "远程喂食控制": "App远程控制",     # Valid semantic merge
                    "App远程控制": "App远程控制",
                    "WiFi连接稳定性": "WiFi连接稳定性",
                },
            }
        if purpose.startswith("fast_judge_"):
            if self.fail_judge:
                raise RuntimeError("simulated judge timeout")
            rejects = []
            for line in prompt.splitlines():
                if not line.startswith("["):
                    continue
                idx = int(line.split("]", 1)[0][1:])
                if "传感器抗干扰" in line and "RFID识别" in line:
                    rejects.append([idx, "未提RFID属脑补"])
                elif "蓝牙连接" in line and "WiFi连接稳定性" in line:
                    rejects.append([idx, "蓝牙非WiFi"])
            return {"reject": rejects}
        if purpose.startswith("chain_map_attrs_"):
            return {"map": {"0": ["是否防卡粮"], "1": ["控制方式"]}}
        if purpose.startswith("chain_synth_"):
            out = []
            for ln in prompt.splitlines():
                if ln.startswith("[") and "| " in ln:
                    idx = int(ln.split("]", 1)[0][1:])
                    out.append({
                        "id": idx,
                        "need_statement": f"用户需求{idx}",
                        "solution_status": "未有效解决",
                        "existing_solutions": "现有防卡粮配置痛点比仍高",
                        "open_gap": "中小混合粮场景未解决",
                        "innovation_point": "弹性拨粮轮+扭矩反转",
                        "proposal_to_verify": "连续出粮500次卡粮率<=1%",
                        "priority": "P0-核心突破",
                    })
            return {"items": out}
        return {}


def _sample_reviews():
    return [
        {
            "review_id": "R1",
            "parent_asin": "B0PARENT01",
            "variant_asin": "B0CHILD001",
            "star": 2,
            "review_title": "Jams often",
            "review_body": "Timer works great but rotor jams constantly.",
        },
        {
            "review_id": "R2",
            "parent_asin": "B0PARENT01",
            "variant_asin": "B0CHILD002",
            "star": 1,
            "review_title": "Sensor issue",
            "review_body": "Metal bowl interferes with sensor. Remote phone feed works.",
        },
        {
            "review_id": "R3",
            "parent_asin": "B0PARENT02",
            "variant_asin": "B0CHILD003",
            "star": 4,
            "review_title": "Mostly good",
            "review_body": "Dispenses smoothly, app feed is nice, bluetooth failed.",
        },
        {
            "review_id": "R4",
            "parent_asin": "B0PARENT01",
            "variant_asin": "B0CHILD001",
            "star": 1,
            "review_title": "Stuck",
            "review_body": "Large kibble gets stuck every morning.",
        },
    ]


def _write_step18_fixture(cat_dir: Path, cat: str):
    s18_dir = cat_dir / "18_标准化"
    s18_dir.mkdir(parents=True, exist_ok=True)
    df18 = pd.DataFrame([
        {"父ASIN": "B0PARENT01", "变体ASIN": "B0CHILD001", "品牌": "BrandA", "价格($)": 59.9, "变体月销额": 12000, "新老品": "老品", "产品类型": "定时干粮喂食器", "是否防卡粮": "是", "控制方式": "按键式"},
        {"父ASIN": "B0PARENT01", "变体ASIN": "B0CHILD002", "品牌": "BrandA", "价格($)": 89.9, "变体月销额": 8000, "新老品": "新品", "产品类型": "RFID识别喂食器", "是否防卡粮": "否", "控制方式": "APP"},
        {"父ASIN": "B0PARENT02", "变体ASIN": "B0CHILD003", "品牌": "BrandB", "价格($)": 99.9, "变体月销额": 20000, "新老品": "新品", "产品类型": "摄像头智能喂食器", "是否防卡粮": "是", "控制方式": "APP"},
    ])
    with pd.ExcelWriter(s18_dir / f"{cat}-属性标注-标准化交付.xlsx", engine="openpyxl") as w:
        df18.to_excel(w, sheet_name="属性标注", index=False)


def test_fast_aligned_full_6_stage_and_zero_call_resume(tmp_path: Path):
    cat = "CatFeeders"
    _write_step18_fixture(tmp_path, cat)
    cfg = Config({
        "CAT": cat,
        "SITE": "美国",
        "VOC_STAGE": "full",
        "VOC_FAST_WORKERS": 2,
        "VOC_FAST_BATCH": 10,
        "VOC_FAST_NEED_MIN_MENTIONS": 2,
    })
    mock_llm = _MockFastLLM()
    reviews = _sample_reviews()
    out_dir = tmp_path / "19_VOC报告" / "极速对齐分析"

    summary = run_fast_aligned(
        reviews, cfg, out_dir, "美国", cat=cat, cat_dir=tmp_path,
        log=lambda _m: None, llm_factory=lambda: mock_llm,
    )

    assert summary["status"] == "complete"
    assert summary["version"] == VERSION
    assert summary["reviews"] == 4
    assert summary["aspects"] == 9
    assert summary["rejected_pairs"] == 2
    assert summary["reverted_rows"] == 2
    assert summary["needs_count"] >= 2
    assert summary["step18_solution_checks"] >= 1
    assert summary["degraded_batches"] == []

    # Verify 6-Sheet unified master Excel + 100% brand match + judge corrections
    unified_xlsx = out_dir / f"{cat}_VOC全量分析与机会方案总表.xlsx"
    assert unified_xlsx.is_file()
    xl = pd.ExcelFile(unified_xlsx)
    assert xl.sheet_names == [
        "1_10维大类汇总",
        "2_大小类对齐与Need方案",
        "3_已有解法核查_步骤18实证",
        "4_品牌x大小类痛点好评",
        "5_ASINx大小类痛点好评",
        "6_全量逐条明细_含品牌Need",
    ]
    df_detail = xl.parse("6_全量逐条明细_含品牌Need")
    assert (df_detail["品牌"] != "未匹配品牌").all()
    by_raw = dict(zip(df_detail["原始小类"], df_detail["规范小类"]))
    assert by_raw["转子卡粮"] == "出粮顺畅度"
    assert by_raw["远程喂食控制"] == "App远程控制"
    assert by_raw["传感器抗干扰"] == "传感器抗干扰"
    assert by_raw["蓝牙连接"] == "蓝牙连接"

    # Verify 0-token compatible label derivation
    derived = annotate.derive_labels_from_opportunity(reviews, out_dir, "美国")
    assert derived is not None
    labels, stats = derived
    assert len(labels) == 4
    assert stats["derived_from_opportunity"] is True

    # Verify FULL cache resume across Steps 1, 2, 3, and 5 -> ZERO LLM calls on 2nd run!
    mock_llm2 = _MockFastLLM()
    summary2 = run_fast_aligned(
        reviews, cfg, out_dir, "美国", cat=cat, cat_dir=tmp_path,
        log=lambda _m: None, llm_factory=lambda: mock_llm2,
    )
    assert summary2["aspects"] == 9
    assert summary2["needs_count"] == summary["needs_count"]
    assert mock_llm2.calls == []


def test_extract_auto_split_and_judge_graceful_degradation(tmp_path: Path):
    cat = "CatFeeders"
    cfg = Config({
        "CAT": cat,
        "SITE": "美国",
        "VOC_FAST_WORKERS": 2,
        "VOC_FAST_BATCH": 4,
        "VOC_FAST_CHAIN_ENABLED": False,
    })
    # Large 4-review batch fails -> auto-splits into 2+2 and succeeds; judge fails -> graceful degrade
    mock_llm = _MockFastLLM(fail_large_extract=True, fail_judge=True)
    out_dir = tmp_path / "极速对齐分析"

    summary = run_fast_aligned(
        _sample_reviews(), cfg, out_dir, "美国", cat=cat,
        log=lambda _m: None, llm_factory=lambda: mock_llm,
    )
    assert summary["status"] == "complete"
    assert summary["failed_batches"] == []
    # When judge degrades, R3's 蓝牙连接 & WiFi连接稳定性 both map to WiFi连接稳定性(-) and per-review dedup merges them (9 -> 8)
    assert summary["aspects"] == 8
    assert summary["per_review_deduped_rows"] == 1
    assert any(d.startswith("judge:") for d in summary["degraded_batches"])


def test_step19_validate_artifacts_supports_fast_aligned(tmp_path: Path):
    from types import SimpleNamespace
    from steps.step19_voc import Step19Voc

    cat = "CatFeeders"
    step_dir = tmp_path / "19_VOC报告"
    fast_dir = step_dir / "极速对齐分析"
    fast_dir.mkdir(parents=True)
    (step_dir / f"{cat}-VOC报告.xlsx").write_bytes(b"X" * 12_000)
    (step_dir / "VOC流水线摘要.json").write_text(
        json.dumps({"voc_mode": "fast_aligned", "unique_reviews": 4}), encoding="utf-8"
    )
    (fast_dir / "极速对齐摘要.json").write_text(
        json.dumps({"status": "complete", "reviews": 4, "failed_batches": []}), encoding="utf-8"
    )
    (fast_dir / f"{cat}_极速痛点好评对齐报告.xlsx").write_bytes(b"Y" * 100)

    cfg = Config({"CAT": cat, "VOC_MODE": "fast_aligned"})
    ctx = SimpleNamespace(
        config=cfg,
        paths=SimpleNamespace(cat_root=str(tmp_path)),
        resolve_artifact=lambda rel: str(tmp_path / rel),
    )
    Step19Voc().validate_artifacts(ctx)


def test_cross_category_sub_unification_and_prompt_guardrails():
    from tools.voc.fast_aligned import (
        EXTRACT_SYSTEM_PREFIX,
        SYNTH_CHAIN_PROMPT,
        _extract_single_chunk,
        _unify_cross_category_subs,
    )

    # 1. Verify prompt guardrails for bilateral Need + title importance + anti-hallucination
    assert "中性与双边覆盖" in SYNTH_CHAIN_PROMPT
    assert "严禁强加高频样本中未普遍存在的窄限定" in SYNTH_CHAIN_PROMPT
    assert "标题与正文同等重要" in EXTRACT_SYSTEM_PREFIX
    assert "严禁脑补具体功能" in EXTRACT_SYSTEM_PREFIX

    # 2. Verify title and body are both explicitly formatted in extraction prompt
    captured_prompts: list[str] = []

    class _CaptureLLM:
        def chat_json(self, prompt: str, **_kw):
            captured_prompts.append(prompt)
            return {"items": []}

    _extract_single_chunk(
        [{"review_title": "Very cheap", "review_body": "Slow shipping", "star": 1}],
        "美国",
        lambda: _CaptureLLM(),
        "0",
    )
    assert len(captured_prompts) == 1
    assert "[标题: Very cheap] 正文: Slow shipping" in captured_prompts[0]

    # 3. Verify identical canonical subcategory across different categories unifies to dominant category
    items = [
        {"category": "尺寸规格与适配", "sub": "储粮容量", "raw_sub": "储粮容量", "polarity": "positive", "exp": "容量大"},
        {"category": "尺寸规格与适配", "sub": "储粮容量", "raw_sub": "储粮容量", "polarity": "negative", "exp": "容量偏小"},
        {"category": "核心功能与效果", "sub": "储粮容量", "raw_sub": "储粮容量", "polarity": "positive", "exp": "储粮够用"},
        {"category": "核心功能与效果", "sub": "出粮顺畅度", "raw_sub": "出粮顺畅度", "polarity": "negative", "exp": "卡粮"},
    ]
    dom_map, moved = _unify_cross_category_subs(items, log=lambda _m: None)
    assert dom_map == {"储粮容量": "尺寸规格与适配"}
    assert moved == 1
    assert all(it["category"] == "尺寸规格与适配" for it in items if it["sub"] == "储粮容量")
    assert items[3]["category"] == "核心功能与效果"


def test_generic_effect_protected_and_excluded_from_need_chain(tmp_path: Path):
    from tools.voc.fast_aligned import (
        DESIGN_TAXONOMY_PROMPT,
        JUDGE_PREFIX,
        MAP_TAIL_PROMPT,
        _consolidate_strict,
        _run_opportunity_chain,
    )

    assert "跨维度错位（红线必驳）" in JUDGE_PREFIX
    assert "严禁跨维度或跨概念硬塞" in DESIGN_TAXONOMY_PROMPT
    assert "严禁跨维度吸收" in MAP_TAIL_PROMPT

    class _TryMergeGenericLLM:
        def chat_json(self, prompt: str, purpose: str = "", **_kw):
            if purpose.startswith("fast_design_"):
                return {
                    "canonical": ["整体运行稳定性", "定时准确性"],
                    "map": {
                        "整体运行效果": "整体运行稳定性",  # Should be blocked by hard guardrail
                        "定时准确": "定时准确性",
                    },
                }
            if purpose.startswith("chain_synth_"):
                out = []
                for ln in prompt.splitlines():
                    if ln.startswith("[") and "| " in ln:
                        idx = int(ln.split("]", 1)[0][1:])
                        out.append({"id": idx, "need_statement": f"需求{idx}", "priority": "P1-重点改进"})
                return {"items": out}
            return {}

    # 6 distinct raw_subs so Stage A runs (>5)
    items = [
        {"category": "核心功能与效果", "raw_sub": "整体运行效果", "polarity": "positive", "exp": "很好用"},
        {"category": "核心功能与效果", "raw_sub": "整体运行效果", "polarity": "positive", "exp": "不错"},
        {"category": "核心功能与效果", "raw_sub": "定时准确", "polarity": "positive", "exp": "按时运行"},
        {"category": "核心功能与效果", "raw_sub": "定时准确", "polarity": "negative", "exp": "时间跑偏"},
        {"category": "核心功能与效果", "raw_sub": "子项A", "polarity": "positive", "exp": "A好"},
        {"category": "核心功能与效果", "raw_sub": "子项B", "polarity": "positive", "exp": "B好"},
        {"category": "核心功能与效果", "raw_sub": "子项C", "polarity": "positive", "exp": "C好"},
        {"category": "核心功能与效果", "raw_sub": "子项D", "polarity": "positive", "exp": "D好"},
    ]
    llm = _TryMergeGenericLLM()
    cat_maps, degraded = _consolidate_strict(items, lambda: llm, tmp_path, workers=1, log=lambda _m: None)
    assert degraded == []
    # Generic review sub MUST stay "整体运行效果", never merged into "整体运行稳定性"
    assert cat_maps["核心功能与效果"]["整体运行效果"] == "整体运行效果"
    assert cat_maps["核心功能与效果"]["定时准确"] == "定时准确性"

    # Generic review sub MUST be excluded from Need chain even when mentions >= min_mentions
    df_detail = pd.DataFrame([
        {"大类": "核心功能与效果", "规范小类": "整体运行效果", "极性": "好评", "简短中文体验": "很好用", "子ASIN": "B1"},
        {"大类": "核心功能与效果", "规范小类": "整体运行效果", "极性": "好评", "简短中文体验": "不错", "子ASIN": "B2"},
        {"大类": "核心功能与效果", "规范小类": "定时准确性", "极性": "好评", "简短中文体验": "按时运行", "子ASIN": "B1"},
        {"大类": "核心功能与效果", "规范小类": "定时准确性", "极性": "痛点", "简短中文体验": "时间跑偏", "子ASIN": "B2"},
    ])
    sub_rows = [
        {"大类": "核心功能与效果", "规范小类": "整体运行效果", "好评提及数": 2, "痛点提及数": 0, "合计提及数": 2, "痛点占比(%)": 0.0, "涉及父ASIN数": 2, "涉及子ASIN数": 2, "代表痛点摘要": "", "代表好评摘要": "很好用"},
        {"大类": "核心功能与效果", "规范小类": "定时准确性", "好评提及数": 1, "痛点提及数": 1, "合计提及数": 2, "痛点占比(%)": 50.0, "涉及父ASIN数": 2, "涉及子ASIN数": 2, "代表痛点摘要": "时间跑偏", "代表好评摘要": "按时运行"},
    ]
    chain_rows, _sol, _deg = _run_opportunity_chain(
        df_detail, sub_rows, None, [], lambda: llm, tmp_path, min_mentions=2, workers=1, log=lambda _m: None
    )
    need_subs = [r["规范小类"] for r in chain_rows]
    assert "定时准确性" in need_subs
    assert "整体运行效果" not in need_subs


def test_long_review_dedicated_lane_no_truncation(tmp_path: Path):
    from tools.voc.fast_aligned import LONG_REVIEW_NOTE, _extract_batches

    captured: list[str] = []

    class _CaptureLaneLLM:
        def chat_json(self, prompt: str, **_kw):
            captured.append(prompt)
            return {"items": [[0, "核心功能与效果", "定时准确性", "+", "按时稳定运行"]]}

    long_tail_marker = "UNIQUE_TAIL_DETAIL_BATTERY_AND_WARRANTY"
    long_body = ("A detailed review segment about daily usage. " * 25) + long_tail_marker  # ~1160 chars (>900)
    reviews = [
        {"review_id": "S1", "star": 5, "review_title": "Good", "review_body": "Short review."},
        {"review_id": "L1", "star": 4, "review_title": "In-depth", "review_body": long_body},
    ]
    items, failed, long_cnt = _extract_batches(
        reviews, "美国", lambda: _CaptureLaneLLM(), tmp_path / "ext_cache.jsonl",
        batch_size=25, long_review_chars=600, long_batch_size=6, long_max_chars=3000,
        workers=2, log=lambda _m: None,
    )
    assert failed == []
    assert long_cnt == 1
    assert len(items) == 2
    assert len(captured) == 2  # 1 short batch + 1 dedicated long batch
    long_prompts = [p for p in captured if LONG_REVIEW_NOTE in p]
    short_prompts = [p for p in captured if LONG_REVIEW_NOTE not in p]
    assert len(long_prompts) == 1 and len(short_prompts) == 1
    # Verify the >900-char tail is preserved intact in the dedicated long-review lane!
    assert long_tail_marker in long_prompts[0]
    assert "Short review." in short_prompts[0]


def test_ultra_long_review_segmented_zero_truncation_and_dedup(tmp_path: Path):
    from tools.voc.fast_aligned import _extract_batches

    captured: list[str] = []

    class _UltraMockLLM:
        def chat_json(self, prompt: str, **_kw):
            captured.append(prompt)
            items = []
            cur_idx = -1
            for ln in prompt.splitlines():
                if ln.startswith("[") and "] (" in ln:
                    cur_idx = int(ln.split("]", 1)[0][1:])
                if cur_idx < 0:
                    continue
                if "SEG_START_MARKER" in ln:
                    items.append([cur_idx, "核心功能与效果", "定时稳定性", "+", "定时运行稳定"])
                if "SEG_MID_MARKER" in ln:
                    items.append([cur_idx, "核心功能与效果", "定时稳定性", "+", "定时运行稳定(重复应去重)"])
                    items.append([cur_idx, "清洁与维护保养", "清洗便捷性", "-", "碗边难洗易生锈"])
                if "SEG_END_MARKER" in ln:
                    items.append([cur_idx, "价格与性价比", "整体性价比", "-", "价格偏高不值"])
            return {"items": items}

    p1 = "SEG_START_MARKER. " + ("Paragraph one details about daily feeding performance. " * 45) + "\n\n"
    p2 = "SEG_MID_MARKER. " + ("Paragraph two details about cleaning and rim rust issues. " * 45) + "\n\n"
    p3 = "SEG_END_MARKER. " + ("Paragraph three final verdict on price and value. " * 30)
    ultra_rev = {"review_id": "ULTRA1", "star": 3, "review_title": "Mega review", "review_body": p1 + p2 + p3}

    items, failed, long_cnt = _extract_batches(
        [ultra_rev], "美国", lambda: _UltraMockLLM(), tmp_path / "ultra_cache.jsonl",
        batch_size=25, long_review_chars=600, long_batch_size=6, long_max_chars=3000,
        workers=2, log=lambda _m: None,
    )
    assert failed == []
    assert long_cnt == 1
    full_prompt = "\n".join(captured)
    # All 3 sections (start, middle, end of >6000 char review) must reach the LLM with 0 truncation!
    assert "SEG_START_MARKER" in full_prompt
    assert "SEG_MID_MARKER" in full_prompt
    assert "SEG_END_MARKER" in full_prompt
    assert "第1/" in full_prompt
    # All extracted items share the exact same review_key and duplicate (cat, raw_sub, pol) is deduplicated!
    assert len({it["review_key"] for it in items}) == 1
    subs = [it["raw_sub"] for it in items]
    assert subs == ["定时稳定性", "清洗便捷性", "整体性价比"]
    # Verify 500-char sentence-boundary overlap context is attached to segment 2+
    assert "[前文衔接(仅供理解上下文，勿重复提取):" in full_prompt

    # Verify post-consolidation per-review dedup collapses synonym raw_subs merged into same canonical sub
    from tools.voc.fast_aligned import _dedup_per_review_after_unify
    merged_items = [
        {"review_key": "R_ULTRA", "category": "尺寸规格与适配", "raw_sub": "储粮容量", "sub": "储粮容量", "polarity": "positive", "exp": "6L大容量"},
        {"review_key": "R_ULTRA", "category": "尺寸规格与适配", "raw_sub": "大容量储粮", "sub": "储粮容量", "polarity": "positive", "exp": "25杯大容量"},
        {"review_key": "R_ULTRA", "category": "尺寸规格与适配", "raw_sub": "食盆尺寸", "sub": "储粮容量", "polarity": "negative", "exp": "容量不足"},
        {"review_key": "R_OTHER", "category": "尺寸规格与适配", "raw_sub": "储粮容量", "sub": "储粮容量", "polarity": "positive", "exp": "另一条评论"},
    ]
    deduped, removed = _dedup_per_review_after_unify(merged_items, log=lambda _m: None)
    assert removed == 1
    assert len(deduped) == 3


def test_pack_batches_by_character_budget():
    from tools.voc.fast_aligned import _pack_batches_by_budget

    # 6 heavy long reviews of 2800 chars each with budget=10000 -> must split into 3 + 3 (8400 chars each)
    heavy = [{"review_title": "T", "review_body": "x" * 2799} for _ in range(6)]
    b_heavy = _pack_batches_by_budget(heavy, max_items=6, max_total_chars=10000)
    assert [len(b) for b in b_heavy] == [3, 3]

    # 6 light long reviews of 700 chars each with budget=10000 -> stays 1 batch of 6 (4200 chars)
    light = [{"review_title": "T", "review_body": "x" * 699} for _ in range(6)]
    b_light = _pack_batches_by_budget(light, max_items=6, max_total_chars=10000)
    assert [len(b) for b in b_light] == [6]

    # 20 medium reviews of 550 chars each with budget=8000 -> capped at 14 + 6 instead of 20 in one batch
    med = [{"review_title": "T", "review_body": "x" * 549} for _ in range(20)]
    b_med = _pack_batches_by_budget(med, max_items=25, max_total_chars=8000)
    assert [len(b) for b in b_med] == [14, 6]

    # Verify config.py registers all new VOC_FAST_* keys with matching defaults
    cfg = Config({})
    assert cfg.get("VOC_FAST_SHORT_BATCH_CHARS") == 8000
    assert cfg.get("VOC_FAST_LONG_CHARS") == 600
    assert cfg.get("VOC_FAST_LONG_BATCH") == 6
    assert cfg.get("VOC_FAST_LONG_BATCH_CHARS") == 10000
    assert cfg.get("VOC_FAST_LONG_MAX_CHARS") == 3000


def test_nlp_pre_cleaning_strips_noise_and_preserves_meaning(tmp_path: Path):
    from tools.voc.fast_aligned import _extract_batches, clean_review_text

    # 1. HTML tags/entities, emojis, zero-width chars, URLs, media boilerplate, repeated punct
    dirty = (
        "The media could not be loaded. <p>Works great!!!😀❤️👍 "
        "Price &amp; value: $199.99 &lt; $250 (< 5 min setup, 2.4GHz Wi-Fi).<br/>"
        "See https://example.com/pic.jpg \u200b\ufeff\u00a0"
        "¡Muy bien! 很好用!!!!!</p>"
    )
    cleaned = clean_review_text(dirty)
    assert "😀" not in cleaned and "❤️" not in cleaned and "👍" not in cleaned
    assert "<p>" not in cleaned and "</p>" not in cleaned and "<br" not in cleaned
    assert "The media could not be loaded" not in cleaned
    assert "https://example.com" not in cleaned
    assert "\u200b" not in cleaned and "\ufeff" not in cleaned and "\u00a0" not in cleaned
    assert "Price & value: $199.99 < $250 (< 5 min setup, 2.4GHz Wi-Fi)." in cleaned
    assert "¡Muy bien! 很好用!!" in cleaned

    # 2. Verify extraction receives cleaned text while preserving original review_key
    captured: list[str] = []

    class _CapCleanLLM:
        def chat_json(self, prompt: str, **_kw):
            captured.append(prompt)
            return {"items": [[0, "核心功能与效果", "定时稳定性", "+", "定时稳定"]]}

    rev = {
        "review_id": "R_DIRTY_1",
        "star": 5,
        "review_title": "Love it!!😻<b>Great</b>",
        "review_body": "The media could not be loaded.<br>Works &amp; feeds on time👍👍",
    }
    items, failed, _ = _extract_batches(
        [rev], "美国", lambda: _CapCleanLLM(), tmp_path / "clean_cache.jsonl",
        workers=1, log=lambda _m: None,
    )
    assert failed == []
    assert len(items) == 1
    assert items[0]["review_key"].endswith("R_DIRTY_1")
    assert "😻" not in captured[0] and "👍" not in captured[0] and "<b>" not in captured[0]
    assert "The media could not be loaded" not in captured[0]
    assert "Works & feeds on time" in captured[0]
