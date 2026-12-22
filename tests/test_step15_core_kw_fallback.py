from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from core import step15_settings
from tools.step15_indicator_assessment import summarize_four_dimensions
from tools.step15_market_assessment import assess


def _make_soda_makers_inputs(tmp_path: Path, *, high_volume: bool = True):
    cat = "Soda Makers-US-20261126-RECENT30"
    months = [f"{year}-{month:02d}" for year in (2024, 2025, 2026) for month in range(1, 13)]
    raw_words = [
        ("soda streaming machine", 95422 if high_volume else 25000, 4.8),
        ("carbonated water machine", 11379, 4.19),
        ("sparkling water maker", 21830, 4.8),
        ("soda maker", 16674, 4.64),
    ]
    records, monthly = [], {}
    for word, vol, cpc in raw_words:
        records.append(
            {
                "keyword": word,
                "monthly_search_volume": vol,
                "cpc": cpc,
                "google_monthly_index": {m: 30 + (int(m[:4]) - 2024) * 5 for m in months},
            }
        )
        monthly[word] = [
            {"month": m, "search_volume": 1000 + (int(m[:4]) - 2024) * 100 + int(m[5:]) * 10}
            for m in months
        ]
    (tmp_path / f"{cat}-amazon-keyword-data.json").write_text(json.dumps(records), encoding="utf-8")
    (tmp_path / f"{cat}-amazon-monthly.json").write_text(json.dumps(monthly), encoding="utf-8")
    keywords = pd.DataFrame(
        [{"关键词": w, "站内月搜索量": v, "CPC": c} for w, v, c in raw_words]
    )
    frame = pd.DataFrame(
        [
            {
                "父ASIN": "P1",
                "变体ASIN": "A1",
                "品牌": "BrandA",
                "BuyBox卖家": "SellerA",
                "卖家所属地": "US",
                "配送方式": "FBA",
                "价格($)": 118.59,
                "变体月销量": 154,
                "变体月销额": 2900000,
                "评分": 4.4,
                "评分数": 1476,
                "上架天数": 400,
            }
        ]
    )
    return frame, keywords, cat


def test_high_cpc_core_keywords_still_display_volumes_cpc_and_trends(tmp_path: Path):
    frame, keywords, cat = _make_soda_makers_inputs(tmp_path, high_volume=True)
    rows = assess(frame, keywords, tmp_path, cat, "USD", "美国", step15_settings.defaults(), "202610")
    by = {r["指标"]: r for r in rows}

    # 核心词搜索量应展示所有搜索量达标的大词（> 30000），排除未达标词
    assert "soda streaming machine: 95422" in str(by["核心词搜索量"]["实际值"])
    assert "sparkling water maker: 21830" not in str(by["核心词搜索量"]["实际值"])
    assert by["核心词搜索量"]["判定"] == "达标"

    # 核心词数量按所有搜索量达标大词计数 = 1（<= 2 阈值 -> 不达标）
    assert by["核心词数量"]["实际值"] == 1
    assert by["核心词数量"]["判定"] == "不达标"

    # CPC竞价展示搜索量达标大词各自CPC及均值（4.8 >= 3 -> 不达标）
    assert "均值 $4.8" in str(by["CPC竞价"]["实际值"])
    assert "soda streaming machine: $4.8" in str(by["CPC竞价"]["实际值"])
    assert by["CPC竞价"]["判定"] == "不达标"

    # 站内趋势、Google 趋势、季节波动系数、旺淡季均基于步骤8生效核心词正常计算，不再全部数据不足
    assert by["趋势方向（站内）"]["判定"] == "达标"
    assert by["趋势方向（Google）"]["判定"] == "达标"
    assert by["季节波动系数"]["判定"] == "达标"
    assert by["旺季月份"]["判定"] == "仅展示"
    assert by["淡季月份"]["判定"] == "仅展示"

    # 四维度拆解里 A2 应如实报告 CPC竞价 不达标，而非「均达标」
    dims = summarize_four_dimensions(rows)
    a2 = next(d for d in dims["维度明细"] if d["维度"].startswith("A2."))
    assert "CPC竞价" in a2["核心证据"] and "不达标项" in a2["核心证据"]


def test_low_volume_high_cpc_core_keywords_show_actual_volumes_and_fail(tmp_path: Path):
    frame, keywords, cat = _make_soda_makers_inputs(tmp_path, high_volume=False)
    rows = assess(frame, keywords, tmp_path, cat, "USD", "美国", step15_settings.defaults(), "202610")
    by = {r["指标"]: r for r in rows}

    assert "soda streaming machine: 25000" in str(by["核心词搜索量"]["实际值"])
    assert by["核心词搜索量"]["判定"] == "不达标"
    assert by["CPC竞价"]["判定"] == "不达标"


def test_four_dimensions_does_not_claim_all_passed_when_items_missing():
    rows = [
        {"板块": "市场需求", "指标": "核心词搜索量", "实际值": "x: 50000", "判定": "达标", "原表标准": "> 30000 次/月"},
        {"板块": "市场需求", "指标": "核心词数量", "实际值": 3, "判定": "达标", "原表标准": "> 2 个"},
        {"板块": "市场需求", "指标": "月需求量估算", "实际值": 600, "判定": "达标", "原表标准": "≥ 500 件/变体/月"},
        {"板块": "市场需求", "指标": "类目GMV估算", "实际值": 500000, "判定": "达标", "原表标准": "≥ USD 0.1M/月"},
        {"板块": "市场需求", "指标": "趋势方向（站内）", "实际值": "", "判定": "数据不足", "原表标准": "> -20.0%"},
        {"板块": "市场需求", "指标": "趋势方向（Google）", "实际值": "", "判定": "数据不足", "原表标准": "> -20.0%"},
        {"板块": "市场需求", "指标": "CPC竞价", "实际值": "", "判定": "数据不足", "原表标准": "< USD 3"},
        {"板块": "市场需求", "指标": "平均客单价", "实际值": 118.59, "判定": "达标", "原表标准": "> USD 35"},
        {"板块": "市场需求", "指标": "季节波动系数", "实际值": "", "判定": "数据不足", "原表标准": "≤ 2.5"},
    ]
    dims = summarize_four_dimensions(rows)
    by_dim = {d["维度"]: d for d in dims["维度明细"]}
    a2_ev = by_dim["A2. 经营约束（CPC/客单/季节）"]["核心证据"]
    assert "均达标" not in a2_ev
    assert "已达标：平均客单价" in a2_ev
    assert "数据不足：CPC竞价、季节波动系数" in a2_ev
    a1_ev = by_dim["A1. 需求底盘（规模与趋势）"]["核心证据"]
    assert "均达标" not in a1_ev
    assert "数据不足：趋势方向（站内）、趋势方向（Google）" in a1_ev
