# -*- coding: utf-8 -*-
"""步骤 16/17 负向边界、400字截断五点护栏与数值/单位硬校验回归测试。"""
from __future__ import annotations

import json
from pathlib import Path

import openpyxl

from tools.attr_stability.boundary_guard import (
    audit_rules_pollution,
    backfill_incomplete_bullets,
    enforce_negative_boundaries,
    enforce_numeric_guard,
    guard_incomplete_text_negatives,
    is_bullets_incomplete,
)
from tools.attr_stability.numeric_values import normalize_numeric
from tools.attr_stability.spec import aggregate_hints, build_dedupe_merge_prompt


def test_negative_boundary_spec_rules_audit_and_post_enforcement():
    """验证负向边界全链路：spec 聚合保留 -> rules.json 串味扫描清理 -> 标注后单值/多值拦截。"""
    merged = aggregate_hints([
        {
            "name": "供电方式",
            "hint": "形态：多选；依据电源适配器/电池",
            "exclude": "不含联网通信方式（WiFi/蓝牙）",
            "exclude_keywords": ["WiFi", "2.4G", "5G", "蓝牙"],
        },
        {
            "name": "供电方式",
            "hint": "形态：多选",
            "exclude_keywords": ["Bluetooth", "wifi"],
        },
    ])
    assert len(merged) == 1
    assert merged[0]["exclude"] == "不含联网通信方式（WiFi/蓝牙）"
    assert set(merged[0]["exclude_keywords"]) == {"WiFi", "2.4G", "5G", "蓝牙", "Bluetooth"}
    prompt = build_dedupe_merge_prompt(merged)
    assert "exclude_keywords" in prompt

    spec_attrs = [
        {"name": "供电方式", "exclude": "不含WiFi", "exclude_keywords": ["WiFi", "2.4G", "5G"]},
        {"name": "联网方式"},
        {"name": "单份出粮重量", "exclude": "不含称重精度与餐份数", "exclude_keywords": ["精度", "portion", "份/餐"]},
    ]
    rules_doc = {
        "attributes": [
            {"name": "供电方式", "rule": "enum", "params": {"values": ["电源适配器", "电池", "2.4G+5G双频WiFi"]}},
            {"name": "联网方式", "rule": "enum", "params": {"values": ["2.4G+5G双频WiFi", "仅2.4G WiFi"]}},
        ]
    }
    audit = audit_rules_pollution(spec_attrs, rules_doc, remove_polluted=True)
    assert len(audit["excluded_hits"]) == 1
    assert audit["excluded_hits"][0]["value"] == "2.4G+5G双频WiFi"
    assert audit["removed_count"] == 1
    assert "2.4G+5G双频WiFi" not in rules_doc["attributes"][0]["params"]["values"]

    deliverable = [
        {
            "xl_row": 2,
            "attributes": {
                "供电方式": "电源适配器、2.4G+5G双频WiFi",
                "供电方式_来源": "五点描述",
                "供电方式_依据": "adapter and 5G WiFi",
                "单份出粮重量": "1g精度",
                "单份出粮重量_来源": "五点描述",
                "单份出粮重量_依据": "gram-level scales",
            },
        },
        {
            "xl_row": 3,
            "attributes": {
                "供电方式": "2.4G+5G双频WiFi",
                "供电方式_来源": "标题",
                "供电方式_依据": "5G WiFi",
                "单份出粮重量": "6g",
                "单份出粮重量_来源": "五点描述",
                "单份出粮重量_依据": "6g per portion",
            },
        },
    ]
    hits = enforce_negative_boundaries(deliverable, spec_attrs)
    assert len(hits) == 3
    # 多值只剥离脏 token，保留干净的「电源适配器」
    assert deliverable[0]["attributes"]["供电方式"] == "电源适配器"
    assert deliverable[0]["attributes"]["单份出粮重量"] == "未明确"
    assert deliverable[0]["attributes"]["单份出粮重量_来源"] == ""
    assert "负向边界拦截" in deliverable[0]["attributes"]["单份出粮重量_依据"]
    # 单值全命中则置为未明确
    assert deliverable[1]["attributes"]["供电方式"] == "未明确"
    assert deliverable[1]["attributes"]["单份出粮重量"] == "6g"

    # 自冲突防误杀：温控方式 hint 典型取值含「多档位」，宽泛排除词「档位」不得误杀「多档位」；
    # 短 ASCII 词「L」不得误杀「L/min」
    self_conflict_spec = [
        {"name": "温控方式", "hint": "形态：单选；典型取值：多档位/无级调节", "exclude_keywords": ["档位", "是否带加热"]},
        {"name": "风量", "hint": "形态：数值；典型取值：120 L/min", "exclude_keywords": ["L"]},
    ]
    sc_deliv = [
        {"xl_row": 9, "attributes": {"温控方式": "多档位", "风量": "120 L/min"}},
    ]
    sc_hits = enforce_negative_boundaries(sc_deliv, self_conflict_spec)
    assert sc_hits == []
    assert sc_deliv[0]["attributes"]["温控方式"] == "多档位"
    assert sc_deliv[0]["attributes"]["风量"] == "120 L/min"


def test_incomplete_bullets_backfill_and_negative_inference_guard(tmp_path: Path):
    """验证空五点/400字截断检测、从步骤10/14上游完整文本回补，以及仍残缺行的防误判否定护栏。"""
    trunc_400 = ("A" * 396) + "feed"  # 正好 400 字且半词截断
    assert is_bullets_incomplete("") == (True, "empty")
    assert is_bullets_incomplete(trunc_400) == (True, "truncated_400")
    assert is_bullets_incomplete("Full bullet description with WiFi 2.4G & 5G.") == (False, "")

    # 构造上游 10_竞品抓取/results.jsonl 与 14_流量拆分 表
    s10 = tmp_path / "10_竞品抓取"
    s10.mkdir(parents=True)
    full_text = "Complete 5 bullets: supports 2.4G and 5G dual-band WiFi, stainless steel bowl, 3L hopper." * 6
    (s10 / "results.jsonl").write_text(
        json.dumps({"asin": "B0RECOVER1", "五点描述": full_text}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    s14 = tmp_path / "14_流量拆分"
    s14.mkdir(parents=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "AI已补充"
    ws.append(["父ASIN", "变体ASIN", "五点描述"])
    ws.append(["P2", "B0RECOVER2", full_text])
    wb.save(s14 / "流量拆分数据-需人工补充.xlsx")

    rows = [
        {"xl_row": 2, "变体ASIN": "B0RECOVER1", "五点描述": trunc_400},
        {"xl_row": 3, "变体ASIN": "B0RECOVER2", "五点描述": ""},
        {"xl_row": 4, "变体ASIN": "B0STILL400", "五点描述": trunc_400},
    ]
    audit = backfill_incomplete_bullets(rows, cat_root=tmp_path)
    assert audit["empty_before"] == 1
    assert audit["truncated_before"] == 2
    assert audit["backfilled"] == 2
    assert rows[0]["五点描述"] == full_text
    assert rows[1]["五点描述"] == full_text
    assert audit["still_incomplete"] == {4: "truncated_400"}

    # 残缺行：依据为“未提及”的否定值应降级为未明确；原文显式写出“gravity/non-electric”的应保留
    deliverable = [
        {
            "xl_row": 4,
            "attributes": {
                "联网方式": "无联网（纯按键或重力式）",
                "联网方式_来源": "五点描述",
                "联网方式_依据": "五点未提及WiFi或APP",
                "供电方式": "无需电源",
                "供电方式_来源": "标题",
                "供电方式_依据": "Gravity Feeder, non-electric",
                "是否带锁盖": "否",
                "是否带锁盖_来源": "",
                "是否带锁盖_依据": "",
            },
        }
    ]
    guarded = guard_incomplete_text_negatives(deliverable, audit["still_incomplete"])
    guarded_attrs = {g["attribute"] for g in guarded}
    assert guarded_attrs == {"联网方式", "是否带锁盖"}
    assert deliverable[0]["attributes"]["联网方式"] == "未明确"
    assert deliverable[0]["attributes"]["是否带锁盖"] == "未明确"
    assert deliverable[0]["attributes"]["供电方式"] == "无需电源"


def test_numeric_unit_normalization_and_hard_guard():
    """验证重量 oz/约Xg/括号换算值归一，以及 1g精度 / 12 Portions/Meal 硬拦截。"""
    params = {
        "unit": "g",
        "quantity": "weight",
        "unit_factors": {"g": 1.0, "克": 1.0, "kg": 1000.0, "ozw": 28.3495},
    }
    assert normalize_numeric("约6g", params)[0] == "6g"
    assert normalize_numeric("7-9g", params) == ("7-9g", "ok")
    assert normalize_numeric("1/16 Cup (7g)", params) == ("7g", "ok")
    assert normalize_numeric("1/16 cup≈7g", params) == ("7g", "ok")
    oz_val, oz_st = normalize_numeric("0.35oz", params)
    assert oz_st == "ok" and oz_val.endswith("g") and 9.9 <= float(oz_val[:-1]) <= 10.0
    assert normalize_numeric("1g精度", params)[1] == "failed"
    assert normalize_numeric("12 Portions/Meal", params)[1] == "failed"

    rules_attrs = {
        "单份出粮重量": {"rule": "numeric", "params": params},
        "碗口直径": {"rule": "numeric", "params": {"unit": "cm", "quantity": "length"}},
    }
    deliverable = [
        {"xl_row": 2, "attributes": {"单份出粮重量": "0.35oz", "单份出粮重量_来源": "五点", "单份出粮重量_依据": "0.35oz", "碗口直径": "23cm、25cm"}},
        {"xl_row": 3, "attributes": {"单份出粮重量": "约6g", "单份出粮重量_来源": "五点", "单份出粮重量_依据": "约6g", "碗口直径": "14cm、16cm、18cm"}},
        {"xl_row": 4, "attributes": {"单份出粮重量": "1g精度", "单份出粮重量_来源": "五点", "单份出粮重量_依据": "gram-level scales", "碗口直径": "未明确"}},
        {"xl_row": 5, "attributes": {"单份出粮重量": "12 Portions/Meal", "单份出粮重量_来源": "五点", "单份出粮重量_依据": "12 portions", "碗口直径": "未明确"}},
    ]
    res = enforce_numeric_guard(deliverable, rules_attrs, clear_failed=True, normalize_values=True)
    assert len(res["normalized"]) == 2
    assert len(res["failed"]) == 2
    assert deliverable[0]["attributes"]["单份出粮重量"] == "9.92g"
    assert deliverable[0]["attributes"]["碗口直径"] == "23cm、25cm"
    assert deliverable[1]["attributes"]["单份出粮重量"] == "6g"
    assert deliverable[1]["attributes"]["碗口直径"] == "14cm、16cm、18cm"
    assert deliverable[2]["attributes"]["单份出粮重量"] == "未明确"
    assert deliverable[3]["attributes"]["单份出粮重量"] == "未明确"


def test_units_table_expanded_quantities_and_zero_collisions():
    """验证补全后的全物理量单位表无跨物理量键冲突，且温度/时间/流量/角度/能量/扭矩/光学/存储等均可解析换算。"""
    from tools.attr_stability.units import QUANTITY_UNITS, convert, parse_measure

    # 1. 零键冲突不变量：任何单位键不得同时出现在两个物理量里
    seen: dict[str, str] = {}
    for q, table in QUANTITY_UNITS.items():
        for u in table:
            assert u not in seen, f"单位 {u!r} 同时出现在 {seen[u]} 和 {q}"
            seen[u] = q

    # 2. 温度仿射换算（°F ↔ °C）
    assert round(convert(95, "℉", "°C"), 4) == 35.0
    assert round(convert(35, "°C", "℉"), 4) == 95.0
    assert normalize_numeric("95℉", {"unit": "°C", "quantity": "temperature"}) == ("35°C", "ok")
    assert normalize_numeric("95℉-131℉", {"unit": "°C", "quantity": "temperature"}) == ("35-55°C", "ok")

    # 3. 高频补全单位解析与换算
    assert parse_measure("30天")[1] == "time"
    assert round(convert(30, "天", "小时"), 4) == 720.0
    assert parse_measure("2.5茶匙")[1] == "volume"
    assert parse_measure("2 mil")[1] == "length"
    assert parse_measure("0.3μm")[1] == "length"
    assert parse_measure("120 L/min")[1] == "airflow"
    assert parse_measure("50 pints/day")[1] == "airflow"
    assert parse_measure("140度")[1] == "angle"
    assert parse_measure("50 N·m")[1] == "torque"
    assert parse_measure("500 lm")[1] == "luminous_flux"
    assert parse_measure("300 gsm")[1] == "areal_density"
    assert round(convert(1, "TB", "GB"), 4) == 1024.0
    assert round(convert(1, "Gbps", "Mbps"), 4) == 1000.0
    assert round(convert(200, "万像素", "MP"), 4) == 2.0
    assert parse_measure("2.4GHz")[1] == "frequency"
    assert parse_measure("4节")[1] == "count"


def test_multivalue_order_normalized_before_majority_vote():
    """多值属性顿号词序颠倒（如 电源适配器、D电池 vs D电池、电源适配器）应判为一致，不产生假冲突空值。"""
    from tools.attr_stability.attr_stability import _key_of, majority, union_cells

    assert _key_of("电源适配器、D电池") == _key_of("D电池、电源适配器")
    runs = {
        "a1": {25: {"attributes": {"供电方式": "电源适配器、D电池"}}},
        "a2": {25: {"attributes": {"供电方式": "D电池、电源适配器"}}},
    }
    u = union_cells(runs, ["a1", "a2"])
    cell = u["25|attr.供电方式"]
    assert cell["agree"] is True
    assert cell["no_majority"] is False
    assert cell["mode"] == "电源适配器、D电池"
    m = majority(runs, ["a1", "a2"])
    assert m["25|attr.供电方式"]["agree"] is True


def test_conflict_adjudication_segmented_quote_comparative_prompt_and_empty_fallback(tmp_path: Path):
    """验证 a3 省略号分段引用验真、对比式仲裁注入候选分歧，以及终局表决空值兜底为未明确。"""
    from tools.attr_stability import AttrSpec, RuleSource
    from tools.attr_stability.attr_runner import CallableProducer
    from tools.attr_stability.attr_stability import union_cells
    from tools.attr_stability.boundary_guard import fill_unresolved_empty_to_unknown
    from tools.attr_stability.conflict_adjudication import _accepted, adjudicate

    # 1. 带省略号分段引用应通过验真，编造依据仍被拒收
    src_row = {"标题": "", "亮点": "", "五点描述": "Dual Power Supply: powered by 3 D batteries and supports wall power supply.", "详细参数": "", "SKU": ""}
    ok = _accepted({"value": "电源适配器、D电池", "source": "五点描述", "basis": "Dual Power Supply... supports wall power supply"}, src_row)
    assert ok is not None and ok["source"] == "五点描述"
    bad = _accepted({"value": "电源适配器", "source": "五点描述", "basis": "completely invented text"}, src_row)
    assert bad is None

    # 2. 对比式仲裁 prompt 应包含「候选分歧」及两遍提名
    seen_prompts = []
    def model(prompt):
        seen_prompts.append(prompt)
        return {"rows": [{"xl_row": 1, "attributes": {"供电方式": {"value": "电源适配器、D电池", "source": "五点描述", "basis": "Dual Power Supply... supports wall power supply"}}}]}

    runs = {
        "a1": {1: {"attributes": {"供电方式": "电源适配器、D电池", "供电方式_依据": "Dual Power Supply"}}},
        "a2": {1: {"attributes": {"供电方式": "电源适配器", "供电方式_依据": "wall power supply"}}},
    }
    rules = RuleSource()
    rules.attrs = {"供电方式": AttrSpec(name="供电方式", values=[])}
    prod = CallableProducer(model, [{"xl_row": 1, **src_row}], str(tmp_path), "a", "规则", workers=1)
    cells = union_cells(runs, ["a1", "a2"])
    stats = adjudicate(cells, runs, prod, rules, log=lambda _m: None)
    assert len(seen_prompts) == 1 and "候选分歧" in seen_prompts[0]
    assert stats["resolved_cells"] == 1
    assert cells["1|attr.供电方式"]["mode"] == "电源适配器、D电池"

    # 3. 终局表决仍留空的格兜底为未明确，并把候选值写入依据留痕
    deliv = [{"xl_row": 2, "attributes": {"食盆数量": "", "食盆数量_来源": "", "食盆数量_依据": "原有依据"}}]
    mock_cells = {"2|attr.食盆数量": {"values": [{"value": "1", "by": ["a1"]}, {"value": "2", "by": ["a2"]}]}}
    filled = fill_unresolved_empty_to_unknown(deliv, mock_cells)
    assert len(filled) == 1
    assert deliv[0]["attributes"]["食盆数量"] == "未明确"
    assert "表决分歧待复核(候选：1 / 2)" in deliv[0]["attributes"]["食盆数量_依据"]


def test_numeric_guard_default_preserves_unusual_units():
    """默认 clear_failed=False：非常规单位表述仅记入失败提示，不清空原值。"""
    rules_attrs = {
        "单份出粮重量": {"rule": "numeric", "params": {"unit": "g", "quantity": "weight"}},
    }
    deliverable = [
        {"xl_row": 2, "attributes": {"单份出粮重量": "12 Portions/Meal", "单份出粮重量_来源": "五点描述", "单份出粮重量_依据": "12 Portions/Meal"}},
        {"xl_row": 3, "attributes": {"单份出粮重量": "1g精度", "单份出粮重量_来源": "五点描述", "单份出粮重量_依据": "1g精度"}},
    ]
    res = enforce_numeric_guard(deliverable, rules_attrs)
    assert len(res["failed"]) == 2
    assert all(item["cleared"] is False for item in res["failed"])
    assert deliverable[0]["attributes"]["单份出粮重量"] == "12 Portions/Meal"
    assert deliverable[1]["attributes"]["单份出粮重量"] == "1g精度"


def test_bullets_backfill_real_root_sources_and_online_fetcher_and_gapfill_no_truncation(tmp_path: Path):
    """验证从根目录真实产物与在线 fetcher 回补完整五点，以及 gapfill 默认不截断超长五点。"""
    from tools.attr_stability.gapfill import (
        build_block_gap_prompt,
        build_gap_fill_prompt,
        build_vision_prompt,
    )

    trunc_400 = ("A" * 396) + "feed"
    full_a = "Root results full bullet text " * 20 + "TAIL_A"
    full_b = "Variant texts full bullet text " * 20 + "TAIL_B"
    full_c = "Detail xlsx full bullet text " * 20 + "TAIL_C"
    full_d = "Online fetched full bullet text " * 20 + "TAIL_D"

    (tmp_path / "Cat-US-202610-results.jsonl").write_text(
        json.dumps({"asin": "B0ROOT0001", "bullets": [full_a]}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (tmp_path / "Cat-US-202610-variant-texts.jsonl").write_text(
        json.dumps({"variant_asin": "B0VAR00002", "bullets": full_b}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "变体明细"
    ws.append(["父ASIN", "变体ASIN", "五点描述"])
    ws.append(["P3", "B0XLSX0003", full_c])
    wb.save(tmp_path / "Cat-US-202610-父项变体明细.xlsx")
    wb.close()

    rows = [
        {"xl_row": 2, "变体ASIN": "B0ROOT0001", "五点描述": trunc_400},
        {"xl_row": 3, "变体ASIN": "B0VAR00002", "五点描述": ""},
        {"xl_row": 4, "变体ASIN": "B0XLSX0003", "五点描述": trunc_400},
        {"xl_row": 5, "变体ASIN": "B0ONLN0004", "五点描述": trunc_400},
    ]
    fetched_asins: list[str] = []
    def _fake_fetcher(asin: str) -> str:
        fetched_asins.append(asin)
        return full_d if asin == "B0ONLN0004" else ""

    audit = backfill_incomplete_bullets(rows, cat_root=tmp_path, fetcher=_fake_fetcher)
    assert audit["backfilled"] == 3
    assert audit["online_backfilled"] == 1
    assert fetched_asins == ["B0ONLN0004"]
    assert audit["still_incomplete"] == {}
    assert rows[0]["五点描述"] == full_a
    assert rows[1]["五点描述"] == full_b
    assert rows[2]["五点描述"] == full_c
    assert rows[3]["五点描述"] == full_d

    long_bullets = ("B" * 3500) + " END_MARKER_NO_CUT"
    sample_row = {"xl_row": 9, "标题": "Feeder", "五点描述": long_bullets, "详细参数": "k:v"}
    assert "END_MARKER_NO_CUT" in build_gap_fill_prompt(sample_row, ["材质"])
    assert "END_MARKER_NO_CUT" in build_vision_prompt(sample_row, ["材质"])
    assert "END_MARKER_NO_CUT" in build_block_gap_prompt([{"xl_row": 9, "待补属性": ["材质"]}], {9: sample_row})




