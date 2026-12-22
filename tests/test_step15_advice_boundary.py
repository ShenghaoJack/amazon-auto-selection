# -*- coding: utf-8 -*-
"""步骤15 市场进入评估（4大业务维度×相对偏离度）边界判定与稳定输出校验测试。"""
from __future__ import annotations

import json
from types import SimpleNamespace

from tools.step15_indicator_assessment import (
    _summarize_assessment,
    advice,
    build_advice_prompt,
    summarize_four_dimensions,
)


def _row(section: str, name: str, val, status: str, std: str = "") -> dict:
    return {
        "板块": section,
        "指标": name,
        "原表标准": std,
        "实际值": val,
        "判定": status,
        "原表备注及口径": "",
    }


def _ice_cream_rows() -> list[dict]:
    """Ice Cream Machines-US-202610（B重度+C重度 → 暂不建议进入）。"""
    return [
        _row("市场需求", "核心词搜索量", "ice cream maker: 287220", "达标", "> 30000 次/月"),
        _row("市场需求", "核心词数量", 5, "达标", "> 2 个"),
        _row("市场需求", "CPC竞价", "最高 $1.92", "达标", "< 3 美元"),
        _row("市场需求", "平均客单价", 225.11, "达标", "> 35 美元"),
        _row("市场需求", "月需求量估算", 251.44, "不达标", "≥ 500 件/变体/月"),
        _row("市场需求", "类目GMV估算", 20200000.0, "达标", "≥ 100000 美元/月"),
        _row("市场需求", "趋势方向（站内）", 7.3, "达标", "> -20%"),
        _row("市场需求", "趋势方向（Google）", 3.0, "达标", "> -20%"),
        _row("市场需求", "旺季月份", "无", "仅展示", "仅展示"),
        _row("市场需求", "淡季月份", "无", "仅展示", "仅展示"),
        _row("市场需求", "季节波动系数", 2.3, "达标", "各词合计每年峰谷比 ≤ 2.5"),
        _row("竞争格局", "头部链接销售额占比", 45.1, "达标", "< 60%"),
        _row("竞争格局", "头部品牌集中度", 82.1, "不达标", "< 60%"),
        _row("竞争格局", "卖家集中度", 88.2, "不达标", "< 60%"),
        _row("竞争格局", "新卖家占比", "83 个卖家；新品销额占比 33.0%", "达标", "新品卖家数 > 10 或新品销额占比 > 20%"),
        _row("竞争格局", "大卖占比", 71.0, "不达标", "< 50%"),
        _row("竞争格局", "VC卖家占比", 83.4, "不达标", "< 20%"),
        _row("竞争格局", "本土卖家占比", 23.5, "不达标", "< 20%"),
        _row("竞争格局", "评论壁垒", 8494, "不达标", "< 5000 条评分"),
        _row("竞争格局", "评分", 4.2, "达标", "≥ 4.2 分"),
        _row("竞争格局", "老品占比", 35.2, "达标", "< 70%"),
    ]


def _dehumidifier_rows() -> list[dict]:
    """Dehumidifiers-US-202609（VC 51.3% ≥50%重度控盘 + 评论11275重度壁垒 → 暂不建议进入）。"""
    return [
        _row("市场需求", "核心词搜索量", "dehumidifier for bathroom: 78617", "达标", "> 30000 次/月"),
        _row("市场需求", "核心词数量", 4, "达标", "> 2 个"),
        _row("市场需求", "CPC竞价", "最高 $2.48", "达标", "< 3 美元"),
        _row("市场需求", "平均客单价", 207.11, "达标", "> 35 美元"),
        _row("市场需求", "月需求量估算", 797.0, "达标", "≥ 500 件/变体/月"),
        _row("市场需求", "类目GMV估算", 21700000.0, "达标", "≥ 100000 美元/月"),
        _row("市场需求", "趋势方向（站内）", 5.4, "达标", "> -20%"),
        _row("市场需求", "趋势方向（Google）", 10.6, "达标", "> -20%"),
        _row("市场需求", "旺季月份", "无", "仅展示", "仅展示"),
        _row("市场需求", "淡季月份", "无", "仅展示", "仅展示"),
        _row("市场需求", "季节波动系数", 2.0, "达标", "各词合计每年峰谷比 ≤ 2.5"),
        _row("竞争格局", "头部链接销售额占比", 12.4, "达标", "< 60%"),
        _row("竞争格局", "头部品牌集中度", 42.9, "达标", "< 60%"),
        _row("竞争格局", "卖家集中度", 63.3, "不达标", "< 60%"),
        _row("竞争格局", "新卖家占比", "64 个卖家；新品销额占比 16.1%", "达标", "新品卖家数 > 10 或新品销额占比 > 20%"),
        _row("竞争格局", "大卖占比", 58.5, "不达标", "< 50%"),
        _row("竞争格局", "VC卖家占比", 51.3, "不达标", "< 20%"),
        _row("竞争格局", "本土卖家占比", 36.5, "不达标", "< 20%"),
        _row("竞争格局", "评论壁垒", 11275, "不达标", "< 5000 条评分"),
        _row("竞争格局", "评分", 4.4, "达标", "≥ 4.2 分"),
        _row("竞争格局", "老品占比", 38.3, "达标", "< 70%"),
    ]


def _conditional_middle_rows() -> list[dict]:
    """典型中间态（VC 38% 中度 + 评论 7200 中度 + 新品窗口达标 → 有条件进入）。"""
    rows = _dehumidifier_rows()
    for r in rows:
        if r["指标"] == "VC卖家占比":
            r["实际值"] = 38.0
        elif r["指标"] == "评论壁垒":
            r["实际值"] = 7200
    return rows


def _single_heavy_with_window_rows() -> list[dict]:
    """单维重度但无评价壁垒 + 有新品窗口 → 有条件进入。"""
    rows = _dehumidifier_rows()
    for r in rows:
        if r["指标"] == "VC卖家占比":
            r["实际值"] = 55.0
        elif r["指标"] in ("大卖占比", "评论壁垒"):
            r["实际值"] = 25.0 if r["指标"] == "大卖占比" else 2000
            r["判定"] = "达标"
    return rows


def _healthy_rows() -> list[dict]:
    """需求健康、垄断最多轻度、壁垒无压力、本土超标仅作辅助提醒 → 可进入。"""
    rows = _dehumidifier_rows()
    for r in rows:
        if r["指标"] == "卖家集中度":
            r["实际值"] = 62.0  # 轻度超标
        elif r["指标"] in ("大卖占比", "VC卖家占比", "评论壁垒"):
            r["实际值"] = 10.0 if r["指标"] != "评论壁垒" else 1800
            r["判定"] = "达标"
    return rows


def test_four_dimension_boundaries_cover_all_tiers_and_vc50_redline():
    ice = _summarize_assessment(_ice_cream_rows())
    assert ice["判定边界参考"]["参考档位"] == "暂不建议进入"
    assert ice["四维度评估"]["B_垄断与自营控盘"]["评级"] == "重度"
    assert ice["四维度评估"]["C_评价与冷启动壁垒"]["评级"] == "重度"
    severe_blob = " ".join(ice["突出不达标项"])
    assert "VC/AMZ近似自营极端控盘(83.4%" in severe_blob
    assert "头部品牌集中度重度集中(82.1%" in severe_blob
    assert "卖家集中度极端垄断(88.2%" in severe_blob

    # 按新业务红线：VC 51.3% >= 50% 重度控盘 + 评论壁垒 11275 重度壁垒 -> 暂不建议进入
    deh = _summarize_assessment(_dehumidifier_rows())
    assert deh["四维度评估"]["B_垄断与自营控盘"]["评级"] == "重度"
    assert deh["四维度评估"]["C_评价与冷启动壁垒"]["评级"] == "重度"
    assert deh["判定边界参考"]["参考档位"] == "暂不建议进入"
    assert any("51.3%" in s for s in deh["突出不达标项"])

    # 中间态（B中度 + C中度 + 有新品窗口）-> 中风险条件进入
    mid = _summarize_assessment(_conditional_middle_rows())
    assert mid["四维度评估"]["B_垄断与自营控盘"]["评级"] == "中度"
    assert mid["四维度评估"]["C_评价与冷启动壁垒"]["评级"] == "中度"
    assert mid["判定边界参考"]["参考档位"] == "中风险条件进入"

    # 单维重度非极端（VC 55%）但评价无压力 + 有新品窗口 -> 下调为中风险条件进入
    single = _summarize_assessment(_single_heavy_with_window_rows())
    assert single["四维度评估"]["B_垄断与自营控盘"]["评级"] == "重度"
    assert single["四维度评估"]["C_评价与冷启动壁垒"]["评级"] == "无明显压力"
    assert single["判定边界参考"]["参考档位"] == "中风险条件进入"

    # 单维重度非极端 + 弱窗口 -> 仍留高风险条件进入
    single_weak = _single_heavy_with_window_rows()
    for r in single_weak:
        if r["指标"] == "新卖家占比":
            r["实际值"] = "35 个卖家；新品销额占比 10.2%"
    assert _summarize_assessment(single_weak)["判定边界参考"]["参考档位"] == "高风险条件进入"

    # 健康类目（含本土卖家 36.5% 辅助提醒 + 卖家集中度 62% 轻度超标）-> 可进入
    ok = _summarize_assessment(_healthy_rows())
    assert ok["四维度评估"]["B_垄断与自营控盘"]["评级"] == "轻度"
    assert ok["四维度评估"]["C_评价与冷启动壁垒"]["评级"] == "无明显压力"
    assert "本土卖家占比36.5%" in ok["四维度评估"]["D_新品窗口与本土身份"]["本土身份提醒"]
    assert ok["判定边界参考"]["参考档位"] == "可进入"

    missing = _summarize_assessment([_row("市场需求", "核心词数量", "", "数据不足")] * 6)
    assert missing["判定边界参考"]["参考档位"] == "数据不足无法判断"

    # Hair Dryers 红海边界：VC 48.2%(>=40%) + 卖家集中度 66.5% -> B重度，叠加评论壁垒 27026(5.4x) + 弱新品窗口(12.6%) -> 暂不建议进入
    hair_dryers = _dehumidifier_rows()
    for r in hair_dryers:
        if r["指标"] == "月需求量估算":
            r["实际值"], r["判定"] = 458.0, "不达标"
        elif r["指标"] == "卖家集中度":
            r["实际值"], r["判定"] = 66.5, "不达标"
        elif r["指标"] == "新卖家占比":
            r["实际值"], r["判定"] = "113 个卖家；新品销额占比 12.6%", "达标"
        elif r["指标"] == "大卖占比":
            r["实际值"], r["判定"] = 60.3, "不达标"
        elif r["指标"] == "VC卖家占比":
            r["实际值"], r["判定"] = 48.2, "不达标"
        elif r["指标"] == "评论壁垒":
            r["实际值"], r["判定"] = 27026, "不达标"
    hd = _summarize_assessment(hair_dryers)
    assert hd["四维度评估"]["B_垄断与自营控盘"]["评级"] == "重度"
    assert hd["四维度评估"]["C_评价与冷启动壁垒"]["评级"] == "重度"
    assert hd["四维度评估"]["D_新品窗口与本土身份"]["新品窗口"] == "弱窗口"
    assert hd["判定边界参考"]["参考档位"] == "暂不建议进入"
    assert any("评论壁垒极端高企(27026条≥20000)" in s for s in hd["突出不达标项"])

    # 维度 B 极端控盘（VC 72%）结合维度 C：叠加 C 中度(7200)但 D 有新品窗口 -> 放宽为高风险条件进入；
    # 若 D 为弱窗口 -> 仍为暂不建议进入；若 C 无压力且有窗口 -> 高风险条件进入
    ext_b_mid_c = _conditional_middle_rows()
    for r in ext_b_mid_c:
        if r["指标"] == "VC卖家占比":
            r["实际值"] = 72.0
    res_bm = _summarize_assessment(ext_b_mid_c)
    assert res_bm["判定边界参考"]["参考档位"] == "高风险条件进入"

    ext_b_weak = [dict(r) for r in ext_b_mid_c]
    for r in ext_b_weak:
        if r["指标"] == "新卖家占比":
            r["实际值"] = "30 个卖家；新品销额占比 11.0%"
    assert _summarize_assessment(ext_b_weak)["判定边界参考"]["参考档位"] == "暂不建议进入"

    ext_b_no_c = _single_heavy_with_window_rows()
    for r in ext_b_no_c:
        if r["指标"] == "VC卖家占比":
            r["实际值"] = 72.0
    res_bn = _summarize_assessment(ext_b_no_c)
    assert res_bn["四维度评估"]["C_评价与冷启动壁垒"]["评级"] == "无明显压力"
    assert res_bn["判定边界参考"]["参考档位"] == "高风险条件进入"


def test_prompt_json_structure_and_bare_label_rejection():
    ctx = SimpleNamespace(
        config={"CAT": "Dehumidifiers-US-202609", "SITE": "美国", "TRAFFIC_MONTH": "2026-09",
                "COMPETITOR_MONTH": "2026-09", "TREND_MONTH": "202609"},
        dry_run=False,
        log=SimpleNamespace(warning=lambda *a, **k: None),
    )
    rows = _dehumidifier_rows()
    prompt = build_advice_prompt(ctx, rows)
    payload = json.loads(prompt.split("\n", 1)[1])
    assert payload["判定边界参考"]["参考档位"] == "暂不建议进入"
    assert payload["四维度评估"]["B_垄断与自营控盘"]["评级"] == "重度"
    assert any("51.3%" in s for s in payload["突出不达标项"])

    replies = iter([
        {"建议": "有条件进入", "主要依据": [], "主要风险": [], "待验证": []},
        {
            "建议": "暂不建议进入：需求端9/9达标但竞争端VC/AMZ占比51.3%已构成重度控盘，且评论壁垒11275条叠加本土卖家36.5%，双维重度封锁下冷启动成本过高。",
            "主要依据": ["市场需求：...", "竞争格局：..."],
            "主要风险": ["自营重度控盘：VC占比51.3%超过50%红线。"],
            "待验证": ["核实AMZ自营价格带分布。"],
        },
    ])
    ctx.llm = lambda: SimpleNamespace(chat_json=lambda *a, **k: next(replies))
    out = advice(ctx, rows)
    ai_row = next(r for r in out if r["项目"] == "AI建议")
    assert ai_row["内容"].startswith("暂不建议进入：")
    assert len(ai_row["内容"]) > 40


def test_pdf_renders_four_dimension_breakdown_table():
    from core.step15_pdf import render_html

    rows = _ice_cream_rows()
    four_dim = summarize_four_dimensions(rows)
    assert four_dim["参考档位"] == "暂不建议进入"
    assert [d["维度"] for d in four_dim["维度明细"]] == [
        "A1. 需求底盘（规模与趋势）",
        "A2. 经营约束（CPC/客单/季节）",
        "B. 垄断与自营控盘",
        "C. 评价与冷启动壁垒",
        "D. 新品窗口与本土身份",
    ]
    assert four_dim["维度明细"][2]["评级"] == "极端"

    html = render_html("Ice_Cream_Machines-US-202610", {
        "指标": rows,
        "建议": [{"项目": "AI建议", "内容": "暂不建议进入：B与C双维重度封锁。"}],
        "趋势明细": {},
    })
    assert "四维度判定拆解" in html
    assert "A1. 需求底盘（规模与趋势）" in html
    assert "A2. 经营约束（CPC/客单/季节）" in html
    assert "B. 垄断与自营控盘" in html
    assert "C. 评价与冷启动壁垒" in html
    assert "D. 新品窗口与本土身份" in html
    assert "<td>极端</td>" in html
    assert "规则判定参考：暂不建议进入" in html
    assert "附录｜类目进入六档判定标准" in html
    assert "中风险条件进入" in html
    assert "暂不建议进入（当前）" in html
    assert len(four_dim["六档判定标准"]) == 6

    from pathlib import Path
    webui_html = Path("webui/index.html").read_text(encoding="utf-8")
    assert 'data["四维度拆解"]' in webui_html
    assert "四维度判定拆解" in webui_html
    assert "规则判定参考：" in webui_html
    assert 'fd["六档判定标准"]' in webui_html
    assert "附录｜类目进入六档判定标准" in webui_html


def test_operating_constraints_graded_separately_from_core_demand():
    # 核心需求 6/6 全健康 + 竞争可控 + 有新品窗口，仅 3 项经营约束（CPC/客单/季节）全不达标 -> A1健康 + A2高约束 -> 下调为中风险条件进入
    op3 = _healthy_rows()
    for r in op3:
        if r["指标"] in ("CPC竞价", "平均客单价", "季节波动系数"):
            r["判定"] = "不达标"
    res3 = _summarize_assessment(op3)
    assert res3["四维度评估"]["A_需求底盘"]["评级"] == "健康"
    assert res3["四维度评估"]["A2_经营约束"]["评级"] == "高约束"
    assert res3["判定边界参考"]["参考档位"] == "中风险条件进入"

    # 仅 2 项经营约束不达标 + 核心需求健康 + 竞争可控 -> A2中度约束 -> 中风险条件进入
    op2 = _healthy_rows()
    for r in op2:
        if r["指标"] in ("CPC竞价", "平均客单价"):
            r["判定"] = "不达标"
    res2 = _summarize_assessment(op2)
    assert res2["四维度评估"]["A_需求底盘"]["评级"] == "健康"
    assert res2["四维度评估"]["A2_经营约束"]["评级"] == "中度约束"
    assert res2["判定边界参考"]["参考档位"] == "中风险条件进入"

    # 3 项经营约束全不达标 + 叠加竞争中度（且有新品窗口） -> 放宽为高风险条件进入
    op3_mid = _conditional_middle_rows()
    for r in op3_mid:
        if r["指标"] in ("CPC竞价", "平均客单价", "季节波动系数"):
            r["判定"] = "不达标"
    res3_mid = _summarize_assessment(op3_mid)
    assert res3_mid["四维度评估"]["A2_经营约束"]["评级"] == "高约束"
    assert res3_mid["判定边界参考"]["参考档位"] == "高风险条件进入"


def test_isolated_review_barrier_2x_to_4x_downgraded_to_medium_when_big_and_old_pass():
    """切菜板场景：垄断无压力 + 大卖/老品均达标 + 新品窗口26.3%，仅孤立评论壁垒14769(2x~4x)应判中度→低风险条件进入。"""
    cb = _healthy_rows()
    for r in cb:
        if r["指标"] == "月需求量估算":
            r["实际值"], r["判定"] = 313.0, "不达标"
        elif r["指标"] == "卖家集中度":
            r["实际值"], r["判定"] = 28.4, "达标"
        elif r["指标"] == "大卖占比":
            r["实际值"], r["判定"] = 46.2, "达标"
        elif r["指标"] == "老品占比":
            r["实际值"], r["判定"] = 26.2, "达标"
        elif r["指标"] == "新卖家占比":
            r["实际值"], r["判定"] = "389 个卖家；新品销额占比 26.3%", "达标"
        elif r["指标"] == "本土卖家占比":
            r["实际值"], r["判定"] = 30.0, "不达标"
        elif r["指标"] == "评论壁垒":
            r["实际值"], r["判定"] = 14769, "不达标"
    res = _summarize_assessment(cb)
    assert res["四维度评估"]["B_垄断与自营控盘"]["评级"] == "无明显压力"
    assert res["四维度评估"]["C_评价与冷启动壁垒"]["评级"] == "中度"
    assert res["判定边界参考"]["参考档位"] == "低风险条件进入"
    # 本土卖家 30.0% 仅略超 20% 阈值，表述应克制，不得写“不再具备稀缺优势”
    local_tip = res["四维度评估"]["D_新品窗口与本土身份"]["本土身份提醒"]
    assert "略高于20%阈值" in local_tip and "不再具备稀缺优势" not in local_tip

    # 若同等评论壁垒 14769 叠加大卖占比超标，C升为重度（非极端），但B无压力且D有窗口26.3% -> 下调为中风险条件进入
    cb_big = [dict(r) for r in cb]
    for r in cb_big:
        if r["指标"] == "大卖占比":
            r["实际值"], r["判定"] = 55.0, "不达标"
    res_big = _summarize_assessment(cb_big)
    assert res_big["四维度评估"]["C_评价与冷启动壁垒"]["评级"] == "重度"
    assert res_big["判定边界参考"]["参考档位"] == "中风险条件进入"

    # 若评论壁垒达到极端 >=4x(20000)，即便大卖/老品达标仍维持极端 -> 高风险条件进入
    cb_ext = [dict(r) for r in cb]
    for r in cb_ext:
        if r["指标"] == "评论壁垒":
            r["实际值"], r["判定"] = 22000, "不达标"
    res_ext = _summarize_assessment(cb_ext)
    assert res_ext["四维度评估"]["C_评价与冷启动壁垒"]["评级"] == "重度"
    assert res_ext["判定边界参考"]["参考档位"] == "高风险条件进入"


def test_advice_locks_tier_to_rule_and_retries_on_mismatch():
    """回归：AI 擅自改档时必须重试纠正，若二次仍不符则强制对齐规则档位，杜绝与附录表冲突。"""
    rows = [
        _row("市场需求", "核心词搜索量", "cat feeder: 100000", "达标", "> 30000 次/月"),
        _row("市场需求", "核心词数量", 4, "达标", "> 2 个"),
        _row("市场需求", "CPC竞价", "最高 $1.50", "达标", "< 3 美元"),
        _row("市场需求", "平均客单价", 71.6, "达标", "> 35 美元"),
        _row("市场需求", "月需求量估算", 800, "达标", "≥ 500 件/变体/月"),
        _row("市场需求", "类目GMV估算", 17000000.0, "达标", "≥ 100000 美元/月"),
        _row("市场需求", "趋势方向（站内）", "上升", "达标", "上升"),
        _row("市场需求", "趋势方向（Google）", "上升", "达标", "上升"),
        _row("市场需求", "季节波动系数", 1.2, "达标", "< 2"),
        _row("竞争格局", "头部链接销售额占比", 20.0, "达标", "< 40%"),
        _row("竞争格局", "头部品牌集中度", 45.0, "达标", "< 55%"),
        _row("竞争格局", "卖家集中度", 45.0, "达标", "< 55%"),
        _row("竞争格局", "VC卖家占比", 24.3, "不达标", "< 20%"),
        _row("竞争格局", "大卖占比", 54.3, "不达标", "< 50%"),
        _row("竞争格局", "评论壁垒", 10676, "不达标", "< 5000"),
        _row("竞争格局", "老品占比", 35.0, "达标", "< 60%"),
        _row("竞争格局", "评分", 4.3, "达标", "≥ 4.0"),
        _row("竞争格局", "新卖家占比", 20.0, "达标", "≥ 10%"),
        _row("竞争格局", "新品销额占比", 34.9, "达标", "≥ 15%"),
    ]
    assert _summarize_assessment(rows)["判定边界参考"]["参考档位"] == "中风险条件进入"

    class Log:
        def warning(self, *args): pass

    # 1) 首次擅自升级为高风险 → 自动重试并带锁定提示，二次输出正确档位
    seen_prompts = []
    replies = iter([
        {"建议": "高风险条件进入：评论壁垒高，需核查。", "主要依据": ["市场需求：达标", "竞争格局：承压"], "主要风险": ["评论壁垒高"], "待验证": ["核查新品"]},
        {"建议": "中风险条件进入：单维重度但另一维可控且有窗口。", "主要依据": ["市场需求：达标", "竞争格局：承压"], "主要风险": ["评论壁垒高"], "待验证": ["核查新品"]},
    ])
    def _call(prompt, **kwargs):
        seen_prompts.append(prompt)
        return next(replies)
    ctx = SimpleNamespace(dry_run=False, config={}, log=Log(), llm=lambda: SimpleNamespace(chat_json=_call))
    out = advice(ctx, rows)
    assert len(seen_prompts) == 2
    assert "规则判定档位已锁定为「中风险条件进入」" in seen_prompts[1]
    assert out[1]["内容"].startswith("中风险条件进入：")

    # 2) 两次均擅自改档 → 兜底强制锁定为规则档位
    ctx2 = SimpleNamespace(
        dry_run=False, config={}, log=Log(),
        llm=lambda: SimpleNamespace(chat_json=lambda *a, **k: {
            "建议": "高风险条件进入：单维重度压力。",
            "主要依据": ["市场需求：达标", "竞争格局：承压"], "主要风险": [], "待验证": [],
        }),
    )
    out2 = advice(ctx2, rows)
    assert out2[1]["内容"].startswith("中风险条件进入：")

