# tests/test_step16_typical_values.py  (2026-12-17)
from steps.step16_attribute_annotation import (
    _clean_typical_values,
    _merge_synonym_duplicates,
    _tv_parse_values,
    _tv_union_hints,
)


def _attr(name, hint, **kw):
    return dict(name=name, hint=hint, **kw)


def test_parse_typical_values_supports_both_labels_and_parentheses():
    h1 = "形态：单选；典型取值 不锈钢 / 陶瓷；证据..."
    h2 = "形态：多选；取值：瀑布式、水龙头式、未明确；按商品..."
    h3 = "形态：多选；典型取值 无联网（纯按键或重力式） / 2.4G+5G双频WiFi；证据..."
    assert _tv_parse_values(h1) == ["不锈钢", "陶瓷"]
    assert _tv_parse_values(h2) == ["瀑布式", "水龙头式", "未明确"]
    assert _tv_parse_values(h3) == ["无联网（纯按键或重力式）", "2.4G+5G双频WiFi"]


def test_clean_typical_values_drops_value_from_other_attribute():
    attrs = [
        _attr("联网方式", "形态：单选；依据标题/五点中的 WiFi / 2.4G / 5G / Bluetooth / APP 等描述。"
                         "典型取值 2.4G+5G双频WiFi / 仅2.4G WiFi"),
        _attr("供电方式", "形态：多选；依据 DC adapter / Type-C / USB / AA / D batteries / "
                         "rechargeable battery / 无需电源 等词。典型取值 电源适配器 / 无需电源 / AA电池 / "
                         "D电池 / 内置可充电电池 / USB充电 / Type-C / 2.4G+5G双频WiFi / 电池；多个用「、」分隔"),
    ]
    n = _clean_typical_values(attrs)
    assert n == 1
    tv = _tv_parse_values(attrs[1]["hint"])
    assert "2.4G+5G双频WiFi" not in tv
    for keep in ("AA电池", "Type-C", "内置可充电电池", "电源适配器"):
        assert keep in tv


def test_clean_typical_values_skips_bool_and_numeric_attributes():
    attrs = [
        _attr("是否防水", "形态：布尔；取值：是/否/未明确；按描述判定"),
        _attr("水箱容量", "形态：数值；单一单位：L；典型取值：1.5L、2.5L"),
    ]
    assert _clean_typical_values(attrs) == 0


def test_union_inherits_typical_values_from_merged_sources():
    primary = "形态：多选；典型取值 电源适配器 / 无需电源；其余说明"
    other = "形态：单选；典型取值 电源适配器 / AA电池"
    out = _tv_union_hints(primary, [other])
    assert _tv_parse_values(out) == ["电源适配器", "无需电源", "AA电池"]


def test_merge_synonym_duplicates_union_typical_values():
    a = _attr("是否带A功能", "形态：多选；取值：甲、乙", runs=3)
    b = _attr("是否带A", "形态：多选；取值：甲、丙", runs=2)
    out = _merge_synonym_duplicates([a, b])
    assert len(out) == 1
    vals = _tv_parse_values(out[0]["hint"])
    assert "甲" in vals and "乙" in vals and "丙" in vals


# ---- 2026-12-18 补充：布尔强制三态 / 并集跳过布尔 / 泛化名属性去跨属性值 ----
from steps.step16_attribute_annotation import (
    _normalize_bool_hints, _tv_shape, _tv_is_generic_name,
)


def test_normalize_bool_hints_fills_weimingque_and_strips_extra():
    a1 = _attr("是否带慢食", "形态：布尔；取值：是 / 否；依据xx")
    a2 = _attr("是否2合1", "形态：是否；典型取值 是 / 否")
    a3 = _attr("温控方式", "形态：布尔；取值：是 / 否 / 未明确；依据xx")
    a4 = _attr("水位提醒", "形态：布尔；依据xx")  # 无取值段
    n = _normalize_bool_hints([a1, a2, a3, a4])
    assert n == 3
    assert _tv_parse_values(a1["hint"]) == ["是", "否", "未明确"]
    assert _tv_parse_values(a2["hint"]) == ["是", "否", "未明确"]
    assert "取值：是 / 否 / 未明确" in a4["hint"]


def test_clean_typical_values_bool_keeps_only_three_states():
    a = _attr("是否带过滤", "形态：布尔；取值：是 / 否 / 未明确 / 活性炭 / 海绵 / 无")
    _clean_typical_values([a])
    assert _tv_parse_values(a["hint"]) == ["是", "否", "未明确"]


def test_union_skips_bool_primary():
    primary = "形态：布尔；取值：是 / 否 / 未明确；依据xx"
    out = _tv_union_hints(primary, ["典型取值 低水位提醒 / 缺水断电 / 无"])
    assert out == primary


def test_generic_name_attr_drops_values_present_in_other_attr():
    attrs = [
        _attr("缺水位保护", "形态：布尔；取值：是 / 否 / 未明确；依据缺水自动断电、低水位停机"),
        _attr("附加辅助", "形态：多选；取值：缺水自动断电、滤芯更换提醒、低水位停机、无；仅限附加功能"),
    ]
    _clean_typical_values(attrs)
    vals = _tv_parse_values(attrs[1]["hint"])
    assert "缺水自动断电" not in vals and "低水位停机" not in vals
    assert "滤芯更换提醒" in vals
    assert _tv_is_generic_name("核心") and _tv_is_generic_name("附加辅助")
    assert not _tv_is_generic_name("核心供水模式")
    assert _tv_shape(attrs[0]) == "bool"


# ---- 2026-12-18 round3: 布尔形态文案 / 数值单位归一 / 提示类泛化名 ----
from steps.step16_attribute_annotation import (
    _normalize_numeric_hints, _tv_is_generic_name as _tv_gn2,
)


def test_normalize_bool_hints_fixes_shape_text_for_yesno_names():
    a = _attr("是否带感应出水", "形态：单选；判定依据：感应或定时控制方式；典型取值：是、否、未明确；未明确填未明确")
    b = _attr("是否带过滤系统", "形态：单选；判定依据：过滤净化技术类型；典型取值：是、否、未明确；未明确填未明确")
    n = _normalize_bool_hints([a, b])
    assert n == 2
    assert "形态：布尔" in a["hint"] and "形态：单选" not in a["hint"]
    assert "形态：布尔" in b["hint"]
    assert _tv_parse_values(a["hint"]) == ["是", "否", "未明确"]


def test_normalize_numeric_hints_adds_declared_unit_and_dedupes():
    a = _attr("水箱容量", "形态：数值；单一单位：L；典型取值：1.8、2.2、1.8L、2.0L、3.5L；未明确填未明确")
    b = _attr("噪音", "形态：数值；单一单位：dB；典型取值：<20、≤25、25-30dB、超静音；未明确填未明确")
    c = _attr("单次充电续航时长", "形态：数值；单一单位：天；典型取值：20、30、20-30天、不适用；未明确填未明确")
    n = _normalize_numeric_hints([a, b, c])
    assert n == 3
    assert _tv_parse_values(a["hint"]) == ["1.8L", "2.2L", "2.0L", "3.5L"]
    assert _tv_parse_values(b["hint"]) == ["<20dB", "≤25dB", "25-30dB"]
    assert _tv_parse_values(c["hint"]) == ["20天", "30天", "20-30天", "不适用"]


def test_generic_name_now_covers_hint_suffix_names():
    assert _tv_gn2("附加提示") and _tv_gn2("附加提醒功能")
    assert _tv_gn2("附加提示功能") is True
    assert not _tv_gn2("低水位提醒")
