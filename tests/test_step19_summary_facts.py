"""步骤 19 总结的事实由完整商品样本计算，不能随代表商品或模型措辞变化。"""

import pytest

from tools.product_innovation.analysis import analyze
from tools.product_innovation.growth import CONFIRMED, PENDING
from tools.product_innovation.summary_evidence import build_evidence


def _snapshot(new, old=(("其他", "O", 40),)):
    products, variants = {}, []
    for i, (value, family, price) in enumerate(old):
        asin = f"O{i}"
        products[asin] = dict(asin=asin, source_row=i, subtype="测试款", age="老品", family=family,
                              attrs={"方案": value}, brand="旧品牌", price=price)
    for i, (status, value, family) in enumerate(new):
        asin = f"N{i}"
        products[asin] = dict(asin=asin, source_row=len(old) + i, subtype="测试款", age="新品", family=family,
                              attrs={"方案": value}, brand="品牌" + family, price=40)
        variants.append(dict(asin=asin, family=family, subtype="测试款", status=status))
    snap = analyze(products, {"方案": "技术"}, variants, "2026-10")
    return dict(**snap, products=products, variants=variants)


def _item(snap):
    return next(e for e in build_evidence(snap)["evidence"].values() if e["value"] == "目标")


def test_same_parent_distinct_confirmed_products_and_family_trend():
    snap = _snapshot([(CONFIRMED, "目标", "A"), (CONFIRMED, "目标", "A"),
                      (CONFIRMED, "其他", "B"), ("未成长对照", "其他", "C")])
    snap["families"] = [dict(family="A", label="未起量")]
    e = _item(snap)
    assert "成长充分 2/3 款命中" in e["fact"]
    assert "1 个已知品牌、1 个已知父体" in e["fact"]
    assert "未起量" not in e["fact"] and "集中在一个父体" in e["limit"]
    assert "未成长对照 0/1 款命中" in e["fact"]


def test_confirmed_and_pending_not_confused_with_missing_controls():
    e = _item(_snapshot([(CONFIRMED, "目标", "A"), (PENDING, "目标", "B"), (PENDING, "目标", "C")]))
    assert "成长充分 1/1 款命中" in e["fact"] and "成长待核 2/2 款命中" in e["fact"]
    assert "无未成长对照样本" in e["fact"] and "缺少未成长对照" in e["limit"]
    assert e["action"] == "补充对照"


@pytest.mark.parametrize("values,expected", [
    (["未明确"], "未成长对照 1 款属性均未知"),
    (["未明确", "目标", "其他"], "未成长对照 1/3 款命中（1 款未知）"),
])
def test_unknown_control_attribute_distinct_from_absent_or_unmatched(values, expected):
    new = [(PENDING, "目标", "A")] + [("未成长对照", value, "C") for value in values]
    e = _item(_snapshot(new))
    assert "无成长充分样本" in e["fact"] and expected in e["fact"]


def test_old_comparison_only_known_same_band_independent_peers_counted_once():
    # 两款命中新品重复引用同一批老品。排除同父、缺父、未知属性、不同价位的老品。
    old = [("目标、其他", "F", 40), ("无识别", "G", 40), ("未明确", "H", 40),
           ("其他", "A", 40), ("其他", "", 40), ("其他", "I", 90)]
    snap = _snapshot([(CONFIRMED, "目标", "A"), (PENDING, "目标", "A")], old)
    e = _item(snap)
    assert e["peer_comparison"] == {"known": 2, "hits": 1}
    assert "属性已知 2 款，1 款命中" in e["fact"] and "老品也有该方案" in e["limit"]


def test_pending_only_peer_must_not_upgrade_confirmed_action():
    snap = _snapshot([(CONFIRMED, "目标", "A"), (CONFIRMED, "目标", "B"), (PENDING, "目标", "C"),
                      ("未成长对照", "其他", "D")])
    for ex in snap["deltas"][0]["examples"]:
        if ex["asin"] != "N2":
            ex["peers"] = []
    e = _item(snap)
    assert e["peer_comparison"] == {"known": 1, "hits": 0}
    assert e["action"] == "补充对照"


def test_estimated_quality_counts_combined_flags_by_row_and_distinct_month():
    snap = _snapshot([(CONFIRMED, "目标", "A")])
    snap["monthly"] = [
        dict(asin="N0", month="2026-08", confidence="conditional_incomplete|low_equal_fallback|share_capped"),
        dict(asin="N0", month="2026-08", confidence="low_equal_fallback|tier_band_fix"),
        dict(asin="N0", month="2026-09", confidence="low_equal_fallback"),
        dict(asin="N0", month="2026-10", confidence="other_low_equal_fallback"),
    ]
    pack = build_evidence(snap)
    assert pack["quality"]["estimated_rows"] == 3
    assert next(iter(pack["evidence"].values()))["examples"][0]["estimated_months"] == 2


def test_estimated_quality_recognizes_single_pass_low_estimated_and_excludes_exact_or_high():
    """新版单段式 14.6：low_estimated 计入低置信估算月；high/medium_ruler/exact_zero 不误计入。"""
    snap = _snapshot([(CONFIRMED, "目标", "A")])
    snap["monthly"] = [
        dict(asin="N0", month="2026-06", confidence="high|tier_midpoint"),
        dict(asin="N0", month="2026-07", confidence="exact_zero|parent_zero"),
        dict(asin="N0", month="2026-08", confidence="medium_ruler|group_ruler"),
        dict(asin="N0", month="2026-09", confidence="low_estimated|single_untiered_cap25"),
        dict(asin="N0", month="2026-10", confidence="conditional_incomplete|low_estimated|cat_month_ruler|untiered_cap49"),
    ]
    pack = build_evidence(snap)
    assert pack["quality"]["estimated_rows"] == 2
    assert next(iter(pack["evidence"].values()))["examples"][0]["estimated_months"] == 2

