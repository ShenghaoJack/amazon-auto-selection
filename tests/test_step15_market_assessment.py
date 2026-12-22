import copy
import json
from pathlib import Path

import pandas as pd
import pytest

from core import step15_settings
from tools.step15_market_assessment import assess, key
from core.step15_trend_detail import trend_detail


def inputs(tmp_path):
    cat = "Demo-US-202610"
    months = [f"{year}-{month:02d}" for year in (2024, 2025, 2026) for month in range(1, 13)]
    records, monthly = [], {}
    for index in range(3):
        word = f"word{index}"
        records.append({"keyword": word, "monthly_search_volume": 40000, "cpc": 1.5,
                        "google_monthly_index": {m: 10 + (int(m[:4]) - 2024) for m in months}})
        monthly[word] = [{"month": m, "search_volume": 100 + (int(m[:4]) - 2024) * 10} for m in months]
    (tmp_path / f"{cat}-amazon-keyword-data.json").write_text(json.dumps(records), encoding="utf-8")
    (tmp_path / f"{cat}-amazon-monthly.json").write_text(json.dumps(monthly), encoding="utf-8")
    keywords = pd.DataFrame([{"关键词": r["keyword"], "站内月搜索量": r["monthly_search_volume"], "CPC": r["cpc"]} for r in records])
    frame = pd.DataFrame([
        {"父ASIN":"P1", "变体ASIN":"A", "品牌":"X", "BuyBox卖家":"S1", "卖家所属地":"US", "配送方式":"AMZ", "价格($)":50, "变体月销量":600, "变体月销额":90000, "评分":4.5, "评分数":2000, "上架天数":100},
        {"父ASIN":"P2", "变体ASIN":"B", "品牌":"Y", "BuyBox卖家":"S2", "卖家所属地":"CN", "配送方式":"FBA", "价格($)":50, "变体月销量":400, "变体月销额":10000, "评分":4.1, "评分数":50, "上架天数":1200},
    ])
    return frame, keywords, cat


def evaluate(tmp_path, frame, keywords, cat, rules=None, currency="USD", site="美国"):
    rows = assess(frame, keywords, tmp_path, cat, currency, site, rules or step15_settings.defaults(), "202610")
    assert len(rows) == 21
    return {r["指标"]: r for r in rows}


def test_calculation_groups_boundaries_and_google_caution(tmp_path):
    frame, words, cat = inputs(tmp_path)
    rows = evaluate(tmp_path, frame, words, cat)
    assert sum(r["板块"] == "市场需求" for r in rows.values()) == 11
    assert rows["核心词数量"]["实际值"] == 3 and rows["核心词数量"]["判定"] == "达标"
    assert rows["月需求量估算"]["实际值"] == 500 and rows["月需求量估算"]["判定"] == "达标"
    assert rows["类目GMV估算"]["判定"] == "达标"
    assert rows["趋势方向（站内）"]["判定"] == "达标"
    assert rows["趋势方向（Google）"]["判定"] == "达标"
    assert "指数相加" in rows["趋势方向（Google）"]["证据与限制"] or "指数之和" in rows["趋势方向（Google）"]["证据与限制"]
    assert rows["旺季月份"]["判定"] == "仅展示"
    assert rows["大卖占比"]["实际值"] == 90 and rows["大卖占比"]["判定"] == "不达标"
    assert rows["本土卖家占比"]["实际值"] == 90 and rows["本土卖家占比"]["判定"] == "不达标"
    assert rows["评论壁垒"]["实际值"] == 1025
    assert rows["老品占比"]["实际值"] == 10


def test_local_seller_threshold_and_market_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(step15_settings, "STANDARDS_DIR", tmp_path / "settings")
    frame, words, cat = inputs(tmp_path)
    frame["变体月销额"] = [20000, 80000]
    rows = evaluate(tmp_path, frame, words, cat)
    assert rows["本土卖家占比"]["实际值"] == 20 and rows["本土卖家占比"]["判定"] == "不达标"
    rules = step15_settings.defaults()
    rules[key("竞争格局", "本土卖家占比")]["limit"] = 21
    rules[key("竞争格局", "新卖家占比")]["limit2"] = 10
    assert evaluate(tmp_path, frame, words, cat, rules)["本土卖家占比"]["判定"] == "达标"
    visible = {k:v for k,v in rules.items() if "·" in k}
    step15_settings.save(tmp_path, visible, step15_settings.digest(step15_settings.load(tmp_path)))
    assert step15_settings.load(tmp_path)[key("竞争格局", "新卖家占比")]["limit2"] == 10


def test_missing_inputs_are_excluded_but_valid_samples_are_judged(tmp_path):
    frame, words, cat = inputs(tmp_path)
    frame.loc[0, "评分数"] = None
    frame.loc[0, "卖家所属地"] = None
    frame.loc[1, "评分"] = 0
    frame.loc[0, "配送方式"] = "FBA"
    rows = evaluate(tmp_path, frame, words, cat)
    assert rows["大卖占比"]["判定"] == "达标" and "1/2" in rows["大卖占比"]["证据与限制"]
    assert rows["本土卖家占比"]["判定"] == "达标" and rows["本土卖家占比"]["实际值"] == 0
    assert rows["评分"]["判定"] == "达标" and rows["评分"]["实际值"] == 4.5
    assert rows["评论壁垒"]["判定"] == "达标" and rows["评论壁垒"]["实际值"] == 50
    frame["变体月销额"] = [1, 2]
    assert evaluate(tmp_path, frame, words, cat)["类目GMV估算"]["判定"] == "不达标"
    assert evaluate(tmp_path, frame, words, cat, currency="EUR", site="德国")["平均客单价"]["判定"] == "数据不足"


def test_incomplete_core_metrics_and_months_are_not_declared_complete(tmp_path):
    frame, words, cat = inputs(tmp_path)
    words.loc[2, "CPC"] = None
    rows = evaluate(tmp_path, frame, words, cat)
    # 搜索量仍全部达标 -> 核心词数量=3(达标)；CPC竞价只排除缺CPC的词并按有效均值判定
    assert rows["核心词数量"]["判定"] == "达标" and rows["核心词数量"]["实际值"] == 3
    assert "有效CPC 2/3" in rows["CPC竞价"]["证据与限制"] and "均值 $1.5" in str(rows["CPC竞价"]["实际值"])
    assert rows["季节波动系数"]["判定"] == "达标"
    words.loc[2, "站内月搜索量"] = None
    rows_no_vol = evaluate(tmp_path, frame, words, cat)
    assert rows_no_vol["核心词数量"]["判定"] == "不达标" and rows_no_vol["核心词数量"]["实际值"] == 2
    words.loc[2, "站内月搜索量"] = 50000
    words.loc[2, "CPC"] = 1.5
    path = tmp_path / f"{cat}-amazon-monthly.json"
    series = json.loads(path.read_text(encoding="utf-8"))
    series["word0"] = [x for x in series["word0"] if x["month"] != "2025-12"]
    path.write_text(json.dumps(series), encoding="utf-8")
    row = evaluate(tmp_path, frame, words, cat)["季节波动系数"]
    assert row["判定"] == "达标" and "有效核心词 2/3" in row["证据与限制"]


def test_local_seller_depends_only_on_country_not_amz(tmp_path):
    frame, words, cat = inputs(tmp_path)
    frame["卖家所属地"] = ["CN", "US"]
    frame["配送方式"] = ["AMZ", "FBA"]
    row = evaluate(tmp_path, frame, words, cat)["本土卖家占比"]
    assert row["实际值"] == 10 and row["判定"] == "达标"
    assert row["单位"] == "%"
    assert "不根据AMZ" in row["证据与限制"]
    frame["卖家所属地"] = [None, None]
    assert evaluate(tmp_path, frame, words, cat)["本土卖家占比"]["判定"] == "数据不足"


def test_google_sum_uses_threshold_and_covers_available_keywords(tmp_path):
    frame, words, cat = inputs(tmp_path)
    rules = step15_settings.defaults()
    rules[key("市场需求", "趋势方向（Google）")]["limit"] = 50
    google = evaluate(tmp_path, frame, words, cat, rules)["趋势方向（Google）"]
    assert google["判定"] == "不达标"
    assert "合计：" in google["证据与限制"]
    assert "不等于实际搜索量" in google["证据与限制"]


def test_trend_excludes_incomplete_or_zero_prior_year_keyword_from_all_months(tmp_path):
    frame, words, cat = inputs(tmp_path)
    path = tmp_path / f"{cat}-amazon-monthly.json"
    series = json.loads(path.read_text(encoding="utf-8"))
    series["word1"] = [x for x in series["word1"] if x["month"] != "2025-09"]
    for row in series["word2"]:
        if row["month"] == "2025-10":
            row["search_volume"] = 0
    path.write_text(json.dumps(series), encoding="utf-8")
    row = evaluate(tmp_path, frame, words, cat)["趋势方向（站内）"]
    assert row["判定"] == "达标" and "有效核心词 1/3" in row["证据与限制"]
    detail = trend_detail(row)
    assert [word["name"] for word in detail["words"]] == ["word0"]
    assert detail["words"][0]["values"] == detail["total"]
    series["word0"] = [x for x in series["word0"] if x["month"] != "2025-08"]
    path.write_text(json.dumps(series), encoding="utf-8")
    row = evaluate(tmp_path, frame, words, cat)["趋势方向（站内）"]
    assert row["判定"] == "数据不足" and trend_detail(row) is None


def test_season_uses_monthly_keyword_totals_not_single_word_peak(tmp_path):
    frame, words, cat = inputs(tmp_path)
    path = tmp_path / f"{cat}-amazon-monthly.json"
    series = json.loads(path.read_text(encoding="utf-8"))
    for row in series["word0"]:
        row["search_volume"] = 10000
    for row in series["word1"]:
        row["search_volume"] = 2000 if row["month"] in ("2025-01", "2026-02") else 100
    for row in series["word2"]:
        row["search_volume"] = 100
    path.write_text(json.dumps(series), encoding="utf-8")
    rows = evaluate(tmp_path, frame, words, cat)
    season = rows["季节波动系数"]
    assert season["实际值"] == pytest.approx(12100 / 10200) and season["判定"] == "达标"
    assert "word1（参考）：20.00" in season["证据与限制"]
    assert "各词合计（以两年中较大值判定）" in season["证据与限制"]
    assert "合计" in season["原表标准"]
    assert rows["旺季月份"]["实际值"] == "无（未判定为季节性）"
    assert rows["淡季月份"]["实际值"] == "无（未判定为季节性）"


def test_season_combined_boundary_and_zero_word_valley(tmp_path):
    frame, words, cat = inputs(tmp_path)
    path = tmp_path / f"{cat}-amazon-monthly.json"
    series = json.loads(path.read_text(encoding="utf-8"))
    for word in series:
        for row in series[word]:
            row["search_volume"] = 100
    for row in series["word0"]:
        if row["month"] in ("2025-01", "2026-02"):
            row["search_volume"] = 550
    path.write_text(json.dumps(series), encoding="utf-8")
    row = evaluate(tmp_path, frame, words, cat)["季节波动系数"]
    assert row["实际值"] == 2.5 and row["判定"] == "达标"
    for row in series["word0"]:
        if row["month"] in ("2025-01", "2026-02"):
            row["search_volume"] = 551
    path.write_text(json.dumps(series), encoding="utf-8")
    rows = evaluate(tmp_path, frame, words, cat)
    assert rows["季节波动系数"]["判定"] == "不达标"
    assert rows["旺季月份"]["实际值"] != "无（未判定为季节性）"
    for row in series["word1"]:
        if row["month"] == "2025-02":
            row["search_volume"] = 0
    path.write_text(json.dumps(series), encoding="utf-8")
    row = evaluate(tmp_path, frame, words, cat)["季节波动系数"]
    assert "有效核心词 3/3" in row["证据与限制"]
    assert "谷值为0，单词峰谷比不可计算" in row["证据与限制"]
    assert row["判定"] == "不达标"


def test_review_barrier_displays_half_up_integer_but_judges_exact_average(tmp_path):
    frame, words, cat = inputs(tmp_path)
    frame["评分数"] = [5000, 4999]
    row = evaluate(tmp_path, frame, words, cat)["评论壁垒"]
    assert row["实际值"] == 5000 and isinstance(row["实际值"], int)
    assert row["判定"] == "达标"
    assert "按未取整均值判定" in row["证据与限制"]
    frame["评分数"] = [5001, 5000]
    row = evaluate(tmp_path, frame, words, cat)["评论壁垒"]
    assert row["实际值"] == 5001 and row["判定"] == "不达标"


def test_precision_changes_do_not_change_threshold_judgment(tmp_path):
    frame, words, cat = inputs(tmp_path)
    frame["变体月销量"] = [499, 500]
    frame["变体月销额"] = [59949, 40051]
    frame["评分"] = [4.199, 4.199]
    rules = step15_settings.defaults()
    rules[key("竞争格局", "本土卖家占比")]["limit"] = 60
    rows = evaluate(tmp_path, frame, words, cat, rules)
    assert rows["月需求量估算"]["实际值"] == 499.5 and rows["月需求量估算"]["判定"] == "不达标"
    assert rows["本土卖家占比"]["实际值"] == 59.949 and rows["本土卖家占比"]["判定"] == "达标"
    assert rows["评分"]["实际值"] == 4.199 and rows["评分"]["判定"] == "不达标"


def test_legacy_settings_migrate_without_overwriting_original(tmp_path, monkeypatch):
    monkeypatch.setattr(step15_settings, "STANDARDS_DIR", tmp_path / "settings")
    legacy = {k:v for k,v in step15_settings.defaults().items() if "·" not in k}
    legacy["平均评分数"]["limit"] = 4.6
    path = step15_settings.global_path(tmp_path)
    path.parent.mkdir()
    original = json.dumps({"version": 1, "rules": legacy}, ensure_ascii=False)
    path.write_text(original, encoding="utf-8")
    loaded = step15_settings.load(tmp_path)
    assert loaded["平均评分数"]["limit"] == 4.6
    assert loaded[key("竞争格局", "评分")]["limit"] == 4.6
    assert key("市场需求", "核心词数量") in loaded
    assert path.read_text(encoding="utf-8") == original
