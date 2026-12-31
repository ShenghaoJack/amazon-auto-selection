"""步骤 19 的统计测试。输入保持原样，按具体方案、商品、家族分别计数。"""
from copy import deepcopy
import json

import pytest

from tools.product_innovation import refresh_metrics
from tools.product_innovation.analysis import (
    _config, _difference, _distribution, analyze, update_signals,
    sales_rev_maps,
)
from tools.product_innovation.brand_ladder import analyze_brands
from tools.product_innovation.growth import CONFIRMED, EARLY, PENDING
from tools.product_innovation.verify import PSEUDO_LEVEL


def _item(asin, attrs, age="老品", *, brand="B", family=None, subtype="标准款"):
    return dict(asin=asin, age=age, brand=brand, family=family or asin, subtype=subtype,
                price=29, source_row=3, attrs=attrs, last_month="2026-10")


@pytest.mark.parametrize("name,value", [
    ("自动监测", "否"), ("远程控制", "不支持"), ("附加能力", "无预约功能"),
    ("再生方式", "不可再生"), ("清洁拆装方式", "不可拆洗"), ("过滤介质", "无滤材"),
    ("防水等级", "不防水"), ("折叠功能", "不能折叠"), ("远程操控", "无法远程操控"),
    ("联网方式类型", "无联网"), ("供电方式", "无需供电"), ("摄像头数量", "0个"),
    ("识别方式", "无识别"), ("识别方式", "无识别（仅手动）"), ("电池容量", "无电池"),
    ("电池类型", "无内置电池"), ("过滤方式", "无滤芯"), ("水泵", "无泵"),
    ("防溅防漏结构", "无防溅水结构"), ("支撑能力", "不含支脚"), ("是否含灯", "不带灯"),
    ("辅助照明", "未配备"), ("Camera", "No"), ("是否可折叠", "否"),
])
def test_known_absence_cannot_be_required_or_a_new_capability(name, value):
    old = [_item(str(i), {name: value}, brand=str(i % 5)) for i in range(22)]
    before = deepcopy(old)
    for group in (old[:4], old):
        dist = _distribution(group, name)
        assert dist["values"] == {value: len(group)}
        assert (dist["known_rate"], dist["rate"], dist["top"]) == (1, 0, "")
        assert _config(group, name, dist, "2026-10")["decision"] == "不适用"
        assert _difference(name, value, {}, len(group)) is None
    assert before == old


@pytest.mark.parametrize("name,value", [
    ("电机", "无刷电机"), ("调速", "无级调速"), ("泵体安装结构", "无泵重力式"),
    ("安装方式", "无工具安装"), ("开盖方式", "无接触开盖"), ("涂层", "不粘涂层"),
    ("泵体", "无线泵"), ("过滤方式", "无纺布"), ("材质", "不锈钢"),
    ("供电方式", "无线感应供电"), ("电机", "无刷电机设计"), ("连接", "无线功能"), ("香型", "无香"), ("单次用量", "0-24份"),
    ("低温档", "0°C"), ("功率", "0.3W"),
])
def test_real_solutions_and_nonzero_ranges_are_preserved(name, value):
    d = _distribution([_item("a", {name: value})], name)
    assert d["hits"] == 1 and d["top"] == value and d["value_rate"] == 1


def test_mixed_values_known_positive_denominators_and_weighting():
    k = "识别方式"
    rows = [_item(str(i), {k: v}, brand=str(i)) for i, v in enumerate(
        ("未标注", "无识别", "未明确、未知", "无识别、人脸、人脸", "人脸、指纹"))]
    dist = _distribution(rows, k)
    assert (dist["hits"], dist["known"], dist["rate"], dist["known_rate"]) == (2, 3, .4, .6)
    assert dist["values"] == {"无识别": 2, "人脸": 2, "指纹": 1}
    assert dist["top"] == "人脸" and dist["top_brands"] == 2
    assert _config(rows, k, dist, "2026-10")["decision"] == "可选"
    assert _distribution(rows[:1], k)["known"] == 0
    assert _distribution([], k)["known_rate"] is None


def test_module_and_top_have_separate_brand_and_family_counts():
    k = "开盖方式"
    sample = [_item(str(i), {k: "翻盖" if i < 3 else "滑盖"}, brand=b, family=f) for i, (b, f)
              in enumerate([("Ax", "p"), (" AX ", "p"), ("By", "q"), ("C", "r"), ("D", "s")])]
    dist = _distribution(sample, k)
    cfg = _config(sample, k, dist, "2026-10")
    assert (dist["top"], dist["top_brands"], dist["top_families"]) == ("翻盖", 2, 2)
    assert cfg["decision"] == "必备方案" and cfg.get("multi_solution") is True
    assert (cfg["brands"], cfg["families"]) == (4, 4)
    assert len(analyze_brands({p["asin"]: p for p in sample}, {k: "结构"}, [], [])["brands"]) == 4


def test_brand_comparison_requires_observations_on_both_sides():
    k = "辅助照明"
    products = {
        "A": _item("A", {k: "未知"}),
        "B": _item("B", {k: "是"}, "新品"),
        "C": _item("C", {k: "未标注"}, subtype="基础款"),
    }
    products["C"]["price"] = 10
    result = analyze_brands(products, {k: "功能"}, [], [])
    assert not result["step_ups"] and not result["evolution"]
    products["A"]["attrs"][k] = "否"
    assert analyze_brands(products, {k: "功能"}, [], [])["evolution"][0]["change_type"] == "新品新增"


def test_family_ties_follow_actual_variant_migration():
    from tools.newproduct_analysis.config import AnalysisConfig
    from tools.newproduct_analysis.stages import merge_family_chains

    # X 先进入 Z，再进入 A。两父体同月开始活跃，不能按字母或遍历顺序推断迁移。
    cfg = AnalysisConfig(months=("2025-12", "2026-01", "2026-02"), reference_month="2026-02")
    facts = [dict(asin="X", brand="B", parent=p, month=m)
             for p, m in zip(("P", "Z", "A"), cfg.months)]
    all_rows = facts + [dict(asin="other", brand="B", parent="A", month="2026-01")]
    for rows in (facts, list(reversed(facts))):
        families = merge_family_chains(rows, cfg, all_rows)
        assert {tuple(r["chain"]) for r in families} == {("Z", "P"), ("A",)}


def _case():
    dims = {"控温": "功能", "开盖方式": "结构", "提醒": "功能"}
    states = [CONFIRMED, PENDING, "未成长对照", EARLY, "末月未观察到"]
    common = {"控温": "否", "开盖方式": "滑盖", "提醒": "无提醒功能"}
    products = {"O": _item("O", common), "U": _item("U", common, "未知"),
                "T": _item("T", common, "老品", subtype="")}
    variants = []
    for i, state in enumerate(states):
        asin = f"N{i}"
        variants.append({"asin": asin, "status": state})
        products[asin] = _item(asin, {"控温": "是" if i < 2 else "否",
                                      "开盖方式": "翻盖" if i == 0 else "滑盖",
                                      "提醒": "闹钟" if i == 0 else "未明确"},
                               "新品", family="同一父体")
    data = analyze(products, dims, variants, "2026-10")
    return products, variants, data


def test_signal_unions_exclude_pseudo_and_keep_every_sample():
    products, _, data = _case()
    sub, = data["counts"]
    assert sub["total"] == 7 and sub["unknown"] == sub["old"] == 1
    assert sub["new"] == 5 and data["summary"]["untyped"] == 1
    assert data["summary"]["total"] == 8
    assert all(sub[k] == 1 for k in ("confirmed", "pending", "controls", "early", "missing_last"))
    assert (sub["signal_count"], sub["signal_asins"], sub["signal_families"]) == (3, 2, 1)
    feature = next(d for d in data["deltas"] if d["attr"] == "提醒")
    assert (feature["new_count"], feature["new_known"], feature["new_n"]) == (1, 1, 5)
    assert feature["group_known"] == 1 and feature["control_known"] == 0
    temp = next(d for d in data["deltas"] if d["attr"] == "控温")
    assert (temp["hits"], temp["confirmed_hits"]) == (2, 1)
    temp["level"] = PSEUDO_LEVEL
    update_signals(data, products)
    assert (sub["signal_count"], sub["signal_asins"], sub["signal_families"]) == (2, 1, 1)
    assert data["summary"]["signal_asins"] == 1
    assert sum(m["signal_asins"] for m in data["matrix"]) == 2
    assert data["summary"]["dimensions"]["功能"] == 1
    for row in [data["overview"][0], data["matrix"][0]]:
        assert row["signal_asins"] == 1 and row["signal_count"] == 1
        assert "控温" not in row.get("observations", row.get("examples"))


def test_legacy_api_preserves_verification_and_never_rewrites_files(tmp_path, monkeypatch):
    import webui.server as srv
    products, variants, data = _case()
    data.update(products=list(products.values()), variants=variants)
    data["summary"].pop("metrics_version")
    data["summary"]["as_of"] = "2026-10-31"
    data["matrix"][0]["required"] = "提醒=无提醒功能"
    data["deltas"][0].update(level=PSEUDO_LEVEL, ai_evidence="已核验")
    before = deepcopy(data)
    result = refresh_metrics(data)
    assert data == before and refresh_metrics(result) is result
    assert result["summary"]["metrics_replayed"] and result["summary"]["signal_asins"] == 1
    assert result["deltas"][0]["level"] == PSEUDO_LEVEL
    assert result["deltas"][0]["ai_evidence"] == "已核验"
    assert refresh_metrics({"matrix": []}) == {"matrix": []}
    assert refresh_metrics({**data, "variants": []})["summary"] == data["summary"]

    for mismatch in ({"attrs": 4}, {"rows": 12}, {"variants": 7}):
        clipped = {**data, "summary": {**data["summary"], **mismatch}}
        assert refresh_metrics(clipped) is clipped
    unrecognized = deepcopy(data)
    unrecognized["variants"][0]["status"] = "旧版未分组"
    assert refresh_metrics(unrecognized) is unrecognized

    cat = "Sample-US-202610"
    folder = tmp_path / cat / "19_新老品四维分析"
    folder.mkdir(parents=True)
    path = folder / "innovation.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(srv, "cat_root_dir", lambda c, d="data": tmp_path / c)
    handler = srv.Handler.__new__(srv.Handler)
    response = handler._api_step19_innovation({"cat": [cat], "data_root": [str(tmp_path)]})
    assert response["summary"]["signal_count"] == 2
    assert response["counts"][0]["total"] == 7
    assert "无提醒功能" not in response["matrix"][0]["required"]
    assert json.loads(path.read_text(encoding="utf-8")) == before


def test_step19_analysis_uses_sales_and_revenue_weighted_attribute_shares():
    """四维架构/缺口卡片与基线分布应按销量50%+销额50%加权，而不是变体等权计数。"""
    dims = {"安全防护设计": "功能"}
    products = {}
    for i, (act, sales) in enumerate((("防宠物偷食锁", 9000.0), ("防宠物偷食锁", 100.0),
                                      ("普通防护", 100.0), ("普通防护", 100.0)), 1):
        products[f"OLD{i}"] = dict(
            asin=f"OLD{i}", age="老品", brand=f"B{i}", family=f"F{i}", subtype="智能款",
            price=100.0, listed="2024-01-01", source_row=i, last_month="2026-10",
            attrs={"安全防护设计": act},
        )
    products["NEW1"] = dict(
        asin="NEW1", age="新品", brand="NB", family="NF", subtype="智能款",
        price=120.0, listed="2026-06-01", source_row=5, last_month="2026-10",
        attrs={"安全防护设计": "防宠物偷食锁"},
    )
    facts = [
        dict(asin=f"OLD{i}", month="2026-10", sales=sales, revenue=sales * 100.0)
        for i, sales in enumerate((9000.0, 100.0, 100.0, 100.0), 1)
    ] + [dict(asin="NEW1", month="2026-10", sales=5000.0, revenue=600000.0)]
    variants = [{"asin": "NEW1", "subtype": "智能款", "status": CONFIRMED}]
    sales_map, rev_map = sales_rev_maps(facts)
    data = analyze(products, dims, variants, "2026-10", sales_by_asin=sales_map, rev_by_asin=rev_map)
    base = next(b for b in data["baseline"] if b["subtype"] == "智能款" and b["attr"] == "安全防护设计")
    old = base["old"]
    assert old.get("weighted_by") == "sales_and_revenue"
    assert old["values"]["防宠物偷食锁"] == 2
    assert abs(old["value_shares"]["防宠物偷食锁"] - (9100.0 / 9300.0)) < 1e-4
    assert base["old"]["value_rate"] > 0.95
    assert "防宠物偷食锁(98%)" in base["summary_text"]
    matrix = next(m for m in data["matrix"] if m["subtype"] == "智能款" and m["dim"] == "功能")
    assert "防宠物偷食锁(98%)" in (matrix["required_multi"] + matrix["common"] + matrix["required"])
    # 未传销量/销额映射时保持旧等权行为，兼容直接调用 analyze 的历史调用方
    plain = analyze(products, dims, variants, "2026-10")
    plain_base = next(b for b in plain["baseline"] if b["subtype"] == "智能款" and b["attr"] == "安全防护设计")
    assert abs(plain_base["old"]["value_rate"] - 0.5) < 1e-6


def test_refresh_metrics_upgrades_v2_snapshot_to_weighted_baseline():
    """旧 metrics_version=2 快照在内存重放时升级为加权口径并保留AI核验结论。"""
    dims = {"安全防护设计": "功能"}
    products = {
        "O1": dict(asin="O1", age="老品", brand="B1", family="F1", subtype="智能款",
                   price=100.0, listed="2024-01-01", source_row=1, last_month="2026-10",
                   attrs={"安全防护设计": "防宠物偷食锁"}),
        "O2": dict(asin="O2", age="老品", brand="B2", family="F2", subtype="智能款",
                   price=100.0, listed="2024-01-01", source_row=2, last_month="2026-10",
                   attrs={"安全防护设计": "普通防护"}),
        "N1": dict(asin="N1", age="新品", brand="NB", family="NF", subtype="智能款",
                   price=120.0, listed="2026-06-01", source_row=3, last_month="2026-10",
                   attrs={"安全防护设计": "智能感应锁"}),
    }
    monthly = [
        dict(asin="O1", month="2026-10", sales=9000.0, revenue=900000.0),
        dict(asin="O2", month="2026-10", sales=100.0, revenue=10000.0),
        dict(asin="N1", month="2026-10", sales=5000.0, revenue=600000.0),
    ]
    variants = [{"asin": "N1", "subtype": "智能款", "status": CONFIRMED}]
    data = analyze(products, dims, variants, "2026-10")
    legacy = deepcopy({
        **data,
        "products": list(products.values()),
        "variants": variants,
        "monthly": monthly,
    })
    legacy["summary"]["metrics_version"] = 2
    legacy["summary"]["brand_ladder_version"] = 7
    legacy["summary"]["as_of"] = "2026-10-31"
    upgraded = refresh_metrics(legacy)
    assert upgraded["summary"]["metrics_version"] == 4
    base = next(b for b in upgraded["baseline"] if b["attr"] == "安全防护设计")
    assert base["old"].get("weighted_by") == "sales_and_revenue"
    assert base["old"]["value_rate"] > 0.95
    assert "防宠物偷食锁(99%)" in base["summary_text"]


def test_step19_weighting_uses_12_month_totals_and_shows_no_data_when_all_zero():
    """加权汇总12个月销量+销额；12个月销量/销额全为0或缺失时直接标记无数据。"""
    dims = {"安全防护设计": "功能"}
    products = {
        "O1": dict(asin="O1", age="老品", brand="B1", family="F1", subtype="智能款",
                   price=100.0, listed="2024-01-01", source_row=1, last_month="2026-10",
                   attrs={"安全防护设计": "防宠物偷食锁"}),
        "O2": dict(asin="O2", age="老品", brand="B2", family="F2", subtype="智能款",
                   price=100.0, listed="2024-01-01", source_row=2, last_month="2026-10",
                   attrs={"安全防护设计": "普通防护"}),
        "N1": dict(asin="N1", age="新品", brand="NB", family="NF", subtype="智能款",
                   price=120.0, listed="2026-06-01", source_row=3, last_month="2026-10",
                   attrs={"安全防护设计": "智能感应锁"}),
    }
    # 09月 O2 历史销量极高、10月 O1 高：12个月合计加权由 O2 主导
    monthly = [
        dict(asin="O1", month="2026-09", sales=1.0, revenue=100.0),
        dict(asin="O2", month="2026-09", sales=99999.0, revenue=9999900.0),
        dict(asin="O1", month="2026-10", sales=9000.0, revenue=900000.0),
        dict(asin="O2", month="2026-10", sales=100.0, revenue=10000.0),
        dict(asin="N1", month="2026-10", sales=5000.0, revenue=600000.0),
    ]
    variants = [{"asin": "N1", "subtype": "智能款", "status": CONFIRMED}]
    sales_map, rev_map = sales_rev_maps(monthly)
    assert sales_map == {"O1": 9001.0, "O2": 100099.0, "N1": 5000.0}
    assert rev_map == {"O1": 900100.0, "O2": 10009900.0, "N1": 600000.0}
    data = analyze(products, dims, variants, "2026-10", sales_by_asin=sales_map, rev_by_asin=rev_map)
    base = next(b for b in data["baseline"] if b["subtype"] == "智能款" and b["attr"] == "安全防护设计")
    old = base["old"]
    assert abs(old["value_shares"]["防宠物偷食锁"] - 0.0825) < 1e-3
    assert abs(old["value_shares"]["普通防护"] - 0.9175) < 1e-3
    assert old["top"] == "普通防护"
    assert "普通防护(92%)" in base["summary_text"]

    # 12个月销量/销额全为0或缺失 → 直接显示无数据
    zero_monthly = [
        dict(asin="O1", month="2026-09", sales=0.0, revenue=0.0),
        dict(asin="O2", month="2026-09", sales=0.0, revenue=0.0),
        dict(asin="O1", month="2026-10", sales=0.0, revenue=0.0),
        dict(asin="O2", month="2026-10", sales=None, revenue=None),
        dict(asin="N1", month="2026-10", sales=0.0, revenue=0.0),
    ]
    zero_sales, zero_rev = sales_rev_maps(zero_monthly)
    no_data = analyze(products, dims, variants, "2026-10", sales_by_asin=zero_sales, rev_by_asin=zero_rev)
    nd = next(b for b in no_data["baseline"] if b["subtype"] == "智能款" and b["attr"] == "安全防护设计")
    assert nd["old"].get("no_data") is True and nd["old"].get("weighted_by") == "sales_and_revenue"
    assert nd["old"]["value_rate"] is None and nd["old"].get("value_shares") == {}
    assert nd["decision"] == "无数据" and nd["summary_text"] == "无数据"
    mat = next(m for m in no_data["matrix"] if m["subtype"] == "智能款" and m["dim"] == "功能")
    assert "安全防护设计" in mat["no_data"]
    assert "安全防护设计" not in (mat["required"] + mat["required_multi"] + mat["common"] + mat["specs"])
    delta = next(d for d in no_data["deltas"] if d["attr"] == "安全防护设计")
    assert delta["old_no_data"] is True and delta["old_rate"] is None


def test_brand_ladder_uses_12_month_weighting_and_displays_no_data_when_all_zero():
    """品牌阶梯同样按12个月销量+销额加权；全周期销量/销额全0/缺失时属性显示无数据。"""
    dims = {"安全防护设计": "功能"}
    products = {
        "O1": dict(asin="O1", age="老品", brand="B1", family="F1", subtype="智能款",
                   price=100.0, listed="2024-01-01", source_row=1, last_month="2026-10",
                   attrs={"安全防护设计": "防宠物偷食锁"}),
        "O2": dict(asin="O2", age="老品", brand="B1", family="F2", subtype="智能款",
                   price=100.0, listed="2024-01-01", source_row=2, last_month="2026-10",
                   attrs={"安全防护设计": "普通防护"}),
    }
    facts = [
        dict(asin="O1", month="2026-09", sales=1.0, revenue=100.0),
        dict(asin="O2", month="2026-09", sales=99999.0, revenue=9999900.0),
        dict(asin="O1", month="2026-10", sales=9000.0, revenue=900000.0),
        dict(asin="O2", month="2026-10", sales=100.0, revenue=10000.0),
    ]
    ba = analyze_brands(products, dims, facts, [])
    cfg = ba["ladders"][0]["dim_configs"]["功能"]
    assert "普通防护(92%)" in cfg
    cells = next(m for m in ba["attr_matrix"] if m["attr"] == "安全防护设计")["cells"]
    assert "无数据" not in cells[0]["display"]

    zero_facts = [
        dict(asin="O1", month="2026-09", sales=0.0, revenue=0.0),
        dict(asin="O2", month="2026-09", sales=0.0, revenue=0.0),
        dict(asin="O1", month="2026-10", sales=0.0, revenue=0.0),
        dict(asin="O2", month="2026-10", sales=None, revenue=None),
    ]
    zero_ba = analyze_brands(products, dims, zero_facts, [])
    assert zero_ba["ladders"][0]["dim_configs"]["功能"] == ""
    cells = next(m for m in zero_ba["attr_matrix"] if m["attr"] == "安全防护设计")["cells"]
    assert cells[0]["display"] == "无数据"


def test_step19_delta_exposes_cleaned_matching_brand_names():
    """四维差异表应返回命中品牌展示名（清洗页面噪声、按品牌键去重），供页面直接显示具体品牌。"""
    dims = {"安全防护设计": "功能"}
    products = {
        "O1": dict(asin="O1", age="老品", brand="See more PETSDA products", family="F1", subtype="智能款",
                   price=100.0, listed="2024-01-01", source_row=1, last_month="2026-10",
                   attrs={"安全防护设计": "普通防护"}),
        "N1": dict(asin="N1", age="新品", brand="BrandA", family="NF1", subtype="智能款",
                   price=120.0, listed="2026-06-01", source_row=2, last_month="2026-10",
                   attrs={"安全防护设计": "智能感应锁"}),
        "N2": dict(asin="N2", age="新品", brand="BrandB", family="NF2", subtype="智能款",
                   price=120.0, listed="2026-06-01", source_row=3, last_month="2026-10",
                   attrs={"安全防护设计": "智能感应锁"}),
    }
    facts = [
        dict(asin="O1", month="2026-10", sales=500.0, revenue=50000.0),
        dict(asin="N1", month="2026-10", sales=300.0, revenue=36000.0),
        dict(asin="N2", month="2026-10", sales=200.0, revenue=24000.0),
    ]
    variants = [
        {"asin": "N1", "subtype": "智能款", "status": CONFIRMED},
        {"asin": "N2", "subtype": "智能款", "status": CONFIRMED},
    ]
    sales_map, rev_map = sales_rev_maps(facts)
    data = analyze(products, dims, variants, "2026-10", sales_by_asin=sales_map, rev_by_asin=rev_map)
    delta = next(d for d in data["deltas"] if d["attr"] == "安全防护设计" and d["value"] == "智能感应锁")
    assert delta["brands"] == 2
    assert delta["brand_names"] == ["BrandA", "BrandB"]


def test_step19_variant_sales_series_and_refresh_upgrade():
    """新品变体应带当前ASIN逐月销量序列；旧快照在内存刷新时补齐该序列且不修改原对象。"""
    from tools.product_innovation.growth import evaluate

    products = {
        "N1": dict(asin="N1", age="新品", brand="B1", family="F1", subtype="智能款",
                   price=100.0, listed="2026-06-01", last_month="2026-10"),
    }
    facts = [
        dict(asin="N1", month="2026-08", parent="P1", sales=30.0, rating=4.5, reviews=20,
             bsr=900, bsr_days=23, price=100.0, revenue=3000.0),
        dict(asin="N1", month="2026-09", parent="P1", sales=20.0, rating=4.5, reviews=25,
             bsr=850, bsr_days=23, price=100.0, revenue=2000.0),
        dict(asin="N1", month="2026-10", parent="P1", sales=40.0, rating=4.5, reviews=30,
             bsr=800, bsr_days=23, price=100.0, revenue=4000.0),
    ]
    _, _, variants, _ = evaluate(facts, products, "2026-10")
    var = next(v for v in variants if v["asin"] == "N1")
    assert var["sales_series"] == [
        {"month": "2026-08", "sales": 30.0},
        {"month": "2026-09", "sales": 20.0},
        {"month": "2026-10", "sales": 40.0},
    ]
    assert var["last_sales"] == 40.0
    # 旧快照缺少 sales_series 时由 refresh_metrics 补齐，且不修改传入对象
    legacy = deepcopy({
        "summary": {
            "metrics_version": 4, "brand_ladder_version": 8, "as_of": "2026-10-31",
            "variants": 1, "attrs": 1, "rows": 3,
        },
        "products": list(products.values()),
        "variants": [{k: v for k, v in var.items() if k != "sales_series"}],
        "monthly": facts,
        "baseline": [], "counts": [], "matrix": [], "deltas": [], "brand_analysis": {},
    })
    before = deepcopy(legacy)
    upgraded = refresh_metrics(legacy)
    assert legacy == before
    got = upgraded["variants"][0]
    assert got["sales_series"] == var["sales_series"]


def test_brand_evolution_values_use_12_month_sales_revenue_weighting():
    """品牌同细分老品→新品演进中的老品/新品方案百分比也按12个月销量+销额加权。"""
    dims = {"安全防护设计": "功能", "是否带夜视": "功能"}
    products = {
        "O1": dict(asin="O1", age="老品", brand="B1", family="F1", subtype="智能款", price=100.0,
                   listed="2024-01-01", source_row=1, last_month="2026-10",
                   attrs={"安全防护设计": "防宠物偷食锁", "是否带夜视": "是"}),
        "O2": dict(asin="O2", age="老品", brand="B1", family="F2", subtype="智能款", price=100.0,
                   listed="2024-01-01", source_row=2, last_month="2026-10",
                   attrs={"安全防护设计": "普通防护", "是否带夜视": "否"}),
        "N1": dict(asin="N1", age="新品", brand="B1", family="NF1", subtype="智能款", price=120.0,
                   listed="2026-06-01", source_row=3, last_month="2026-10",
                   attrs={"安全防护设计": "智能感应锁", "是否带夜视": "是"}),
    }
    facts = [
        dict(asin="O1", month="2026-10", sales=100.0, revenue=10000.0),
        dict(asin="O2", month="2026-10", sales=9000.0, revenue=900000.0),
        dict(asin="N1", month="2026-10", sales=5000.0, revenue=600000.0),
    ]
    ba = analyze_brands(products, dims, facts, [])
    evo = next(e for e in ba["evolution"] if e["attr"] == "安全防护设计")
    assert "普通防护(99%)" in evo["old_val"]
    assert "防宠物偷食锁(1%)" in evo["old_val"]
    assert "智能感应锁(100%)" in evo["new_val"]
    # 能力有无列：老品“是”按销量+销额加权为1%，不是等权50%
    night = next(e for e in ba["evolution"] if e["attr"] == "是否带夜视")
    assert night["old_val"] == "是 (1%)"
    assert night["new_val"] == "是 (100%)"


def test_step19_overview_price_avg_uses_12_month_sales_revenue_weighting():
    """总览表价格带(均价)应按12个月销量50%+销额50%加权，而不是价格算术平均。"""
    from tools.product_innovation import _enrich_counts_market_metrics
    products = {
        "O1": dict(asin="O1", subtype="智能款", age="老品", price=40.0),
        "O2": dict(asin="O2", subtype="智能款", age="老品", price=640.0),
        "N1": dict(asin="N1", subtype="智能款", age="新品", price=80.0),
    }
    facts = [
        dict(asin="O1", month="2026-10", sales=1000.0, revenue=40000.0),
        dict(asin="O2", month="2026-10", sales=5.0, revenue=3200.0),
        dict(asin="N1", month="2026-10", sales=500.0, revenue=40000.0),
    ]
    counts = [dict(subtype="智能款", old=2, new=1)]
    _enrich_counts_market_metrics(counts, products, facts)
    w_o1 = (1000.0 / 1505.0 + 40000.0 / 83200.0) / 2.0
    w_o2 = (5.0 / 1505.0 + 3200.0 / 83200.0) / 2.0
    w_n1 = (500.0 / 1505.0 + 40000.0 / 83200.0) / 2.0
    expected = round(40.0 * w_o1 + 640.0 * w_o2 + 80.0 * w_n1, 2)
    assert counts[0]["price_avg"] == expected
    assert counts[0]["price_avg"] < 100.0
    assert abs(counts[0]["price_avg"] - (40.0 + 640.0 + 80.0) / 3.0) > 100.0
    # 无有效销量/销额时回退中位数（与品牌阶梯Tier均价同一兼容口径）
    empty_counts = [dict(subtype="智能款")]
    _enrich_counts_market_metrics(empty_counts, products, [])
    assert empty_counts[0]["price_avg"] == 80.0
