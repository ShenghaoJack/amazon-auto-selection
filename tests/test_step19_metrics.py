"""步骤 19 的统计测试。输入保持原样，按具体方案、商品、家族分别计数。"""
from copy import deepcopy
import json

import pytest

from tools.product_innovation import refresh_metrics
from tools.product_innovation.analysis import (
    _config, _difference, _distribution, analyze, update_signals,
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
        assert _config(group, name, dist, "2026-10")["decision"] == "描述或缺少正例"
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
    assert cfg["decision"] == "小样本必备·多方案可选"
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
