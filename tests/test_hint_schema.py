# -*- coding: utf-8 -*-
"""步骤 16 hint_schema v1 + cross_checks + 双指纹契约单元测试。"""
from __future__ import annotations

import json
from pathlib import Path
import pytest

from tools.attr_stability.cross_checks import check_row, load_cross_checks
from tools.attr_stability.hint_schema import (
    build_acceptance_report,
    build_hint_schema,
    compute_semantic_sha256,
    derive_rules_entry,
    ensure_attr_hint_schema,
    render_hint,
    render_hint_short,
    validate_hint_schema,
    validate_value,
)
from tools.attr_stability.spec_io import (
    commit_attr_spec,
    make_annotation_contract,
    verify_annotation_contract,
)


def test_build_hint_schema_number_defaults_and_range_review():
    attr = {
        "name": "单份出粮重量",
        "hint": "形态：数值；单一单位：g；范围如 6-7g，区间取最大（仅为示例，不限于此）",
    }
    hs = build_hint_schema(attr, sample_values=["6", "6-7g", "0g", "3.193938g", "10g"])
    assert validate_hint_schema(hs) == []
    assert hs["kind"] == "number"
    assert hs["blank_policy"] == "to_unknown"
    assert hs["not_applicable"] == {"allowed": False, "policy": "reject"}
    num = hs["number"]
    assert num["unit"] == "g"
    assert num["unit_required"] is True
    # 严禁默认 max：默认 keep + range_review_needed=True
    assert num["range_mode"] == "keep"
    assert num["range_review_needed"] is True
    # sample 候选经过清洗门（剔除 0g 和 6 位小数噪点）且仅放 typical_candidates，不进 typical_values
    assert hs["typical_values"] == []
    cand_vals = [c["value"] for c in hs["typical_candidates"]]
    assert "6g" in cand_vals and "10g" in cand_vals
    assert "0g" not in cand_vals and "3.193938g" not in cand_vals

    # 渲染 hint 不得包含未清洗 sample 候选或模板注入句
    rendered = render_hint({**attr, "hint_schema": hs})
    assert "仅为示例" not in rendered
    assert "3.193938g" not in rendered
    assert "保留区间" in rendered
    short = render_hint_short({**attr, "hint_schema": hs})
    assert "单位g" in short and "保留区间" in short


def test_counting_attribute_defaults_dimensionless():
    attr = {"name": "摄像头数量", "hint": "形态：数值；单位：个；填整数"}
    hs = build_hint_schema(attr)
    assert hs["kind"] == "number"
    assert hs["number"]["unit"] == ""
    assert hs["number"]["unit_kind"] == "dimensionless"
    assert hs["number"]["unit_required"] is False
    assert hs["number"]["allow_decimals"] is False

    res = validate_value("2", hs)
    assert res["ok"] is True and res["value"] == "2"


def test_validate_hint_schema_rejects_row_deletion_policies():
    hs = build_hint_schema({"name": "噪音", "hint": "形态：数值；单一单位：dB"})
    hs_bad_blank = {**hs, "blank_policy": "drop_row"}
    assert validate_hint_schema(hs_bad_blank)
    hs_bad_na = {**hs, "not_applicable": {"allowed": False, "policy": "exclude_row"}}
    assert validate_hint_schema(hs_bad_na)


def test_validate_value_lossless_fixes_and_no_silent_unknown():
    hs = build_hint_schema({"name": "噪音", "hint": "形态：数值；单一单位：dB；允许静音"})
    hs["number"]["max"] = 120

    # 无损：去比较符（带单位）
    r1 = validate_value("<=25dB", hs)
    assert r1["ok"] is True and r1["value"] == "25dB"
    assert "strip_compare_op" in r1["fixes"]

    # 裸数字缺少单位时（allow_unitless_input=False 默认阻断标红，不静默猜测）
    assert hs["number"]["allow_unitless_input"] is False
    r_bare = validate_value("25", hs)
    assert r_bare["ok"] is False and r_bare["blocking"] is True

    # 无损：千分位清洗
    hs_bat = build_hint_schema({"name": "电池容量", "hint": "形态：数值；单一单位：mAh"})
    r_bat = validate_value("5,000mAh", hs_bat)
    assert r_bat["ok"] is True and r_bat["value"] == "5000mAh"

    # 无损：别名与物理换算
    hs_deg = build_hint_schema({"name": "摄像头视角", "hint": "形态：数值；单一单位：度"})
    r_deg = validate_value("145°", hs_deg)
    assert r_deg["ok"] is True and r_deg["value"] == "145度"

    hs_wt = build_hint_schema({"name": "商品重量", "hint": "形态：数值；单一单位：g"})
    r_kg = validate_value("1.29kg", hs_wt)
    assert r_kg["ok"] is True and r_kg["value"] == "1290g"

    # 跨量纲（体积 ml 填进重量 g）不得静默置未明确，必须阻断标红
    r_bad_u = validate_value("15ml", hs_wt)
    assert r_bad_u["ok"] is False and r_bad_u["blocking"] is True
    assert r_bad_u["value"] == "15ml"

    # 超出量纲范围（200dB > 120）不得静默置未明确，必须阻断标红
    r_oob = validate_value("200dB", hs)
    assert r_oob["ok"] is False and r_oob["blocking"] is True
    assert r_oob["value"] == "200dB"


def test_multi_enum_canonical_order_aliases_and_compound_open_vocab():
    # 扁平多选默认闭集 + 排序去重 + 别名
    attr_flat = {
        "name": "过滤方式",
        "hint": "形态：多选；取值：活性炭 / 海绵 / 无纺布；未明确填未明确",
    }
    hs = build_hint_schema(attr_flat)
    assert hs["kind"] == "multi_enum"
    assert hs["multi_enum"]["open_vocab"] is False
    hs["multi_enum"]["value_aliases"] = {"高密度海绵": "海绵"}

    r_ok = validate_value("海绵、活性炭、高密度海绵", hs)
    assert r_ok["ok"] is True
    assert r_ok["value"] == "活性炭、海绵"
    assert "canonical_sort" in r_ok["fixes"]

    r_oov = validate_value("未知滤材", hs)
    assert r_oov["ok"] is False and r_oov["blocking"] is True

    # 含 `+` 复合材质在 v1 自动设 open_vocab=True，避免全表 OOV 阻断
    attr_comp = {
        "name": "主体材质",
        "hint": "形态：多选；取值：304不锈钢 / ABS / 不锈钢+ABS；未明确填未明确",
    }
    hs_comp = build_hint_schema(attr_comp)
    assert hs_comp["multi_enum"]["open_vocab"] is True

    # 颜色“单选 + 多色用顿号”矛盾自动升格为 multi_enum
    attr_color = {"name": "颜色", "hint": "形态：单选；多色用顿号分隔；取值：白色 / 黑色"}
    hs_color = build_hint_schema(attr_color)
    assert hs_color["kind"] == "multi_enum"


def test_cross_checks_exact_atoms_and_bool_number_conflicts():
    decl = load_cross_checks({
        "cross_checks": {
            "互斥": [
                {
                    "说明": "有App必须有联网方式",
                    "左": {"属性": "有无App", "等于": ["是"]},
                    "右": {"属性": "联网方式", "不得含原子": ["无联网"]},
                },
                {
                    "说明": "不带摄像头时摄像头数量不得大于0",
                    "左": {"属性": "是否带摄像头", "等于": ["否"]},
                    "右": {"属性": "摄像头数量", "数值等于": 0},
                },
                {
                    "说明": "精确原子匹配不误伤含无字的词",
                    "左": {"属性": "是否带过滤系统", "等于": ["是"]},
                    "右": {"属性": "过滤方式", "不得含原子": ["无"]},
                },
            ]
        }
    })
    # 有无App=是 + 联网方式=无联网 -> 必报冲突
    hits1 = check_row({"有无App": "是", "联网方式": "无联网"}, decl, xl_row=2)
    assert len(hits1) == 1 and hits1[0]["说明"] == "有App必须有联网方式"

    # 有无App=是 + 联网方式=2.4GHz Wi-Fi、蓝牙 -> 无冲突
    assert check_row({"有无App": "是", "联网方式": "2.4GHz Wi-Fi、蓝牙"}, decl) == []

    # 是否带摄像头=否 + 摄像头数量=1 -> 报冲突；=0 -> 无冲突
    hits2 = check_row({"是否带摄像头": "否", "摄像头数量": "1"}, decl, xl_row=5)
    assert len(hits2) == 1 and "摄像头" in hits2[0]["说明"]
    assert check_row({"是否带摄像头": "否", "摄像头数量": "0"}, decl) == []

    # 精确原子匹配：过滤方式=无纺布 不应被 不得含原子:["无"] 误伤
    assert check_row({"是否带过滤系统": "是", "过滤方式": "活性炭、无纺布"}, decl) == []


def test_dual_fingerprint_and_one_way_rules_derivation(tmp_path: Path):
    cat_root = tmp_path / "Cat Fountains-US-202612"
    cat_root.mkdir(parents=True)
    src = cat_root / "input.xlsx"
    src.write_bytes(b"dummy")

    attr_noise = ensure_attr_hint_schema({"name": "噪音", "hint": "形态：数值；单一单位：dB"})
    attr_app = ensure_attr_hint_schema({"name": "有无App", "hint": "形态：布尔；取值：是/否/未明确"})
    attr_net = ensure_attr_hint_schema({"name": "联网方式", "hint": "形态：单选；取值：2.4GHz Wi-Fi / 无联网"})
    spec_draft = {
        "cat": cat_root.name,
        "status": "confirmed",
        "attributes": [attr_noise, attr_app, attr_net],
        "cross_checks": {
            "互斥": [{
                "说明": "有App必须有联网方式",
                "左": {"属性": "有无App", "等于": ["是"]},
                "右": {"属性": "联网方式", "不得含原子": ["无联网"]},
            }]
        },
    }
    res = commit_attr_spec(cat_root, spec_draft)
    spec = res["spec"]
    rules = json.loads(Path(res["rules_path"]).read_text(encoding="utf-8-sig"))

    # rules 单向派生 + cross_checks 同步
    r_noise = next(a for a in rules["attributes"] if a["name"] == "噪音")
    assert r_noise["rule"] == "numeric" and r_noise["params"]["unit"] == "dB"
    assert "cross_checks" in rules and rules["cross_checks"]["互斥"][0]["说明"] == "有App必须有联网方式"

    rows = [{"xl_row": 2, "SKU": "S1"}]
    contract = make_annotation_contract(spec, rows, source_path=src)
    contract["completed"] = True
    deliverable = [{
        "xl_row": 2,
        "attributes": {
            "噪音": "25dB", "噪音_来源": "title",
            "有无App": "是", "有无App_来源": "title",
            "联网方式": "无联网", "联网方式_来源": "title",
        },
    }]
    result = {"annotation_contract": contract, "deliverable": deliverable}

    # 1. 非破坏性更新（只改 hint 文案与 typical_values）不改变 semantic_sha256 -> 不强制重跑 17
    spec_non_breaking = json.loads(json.dumps(spec, ensure_ascii=False))
    spec_non_breaking["attributes"][0]["hint"] += "（补充展示说明）"
    spec_non_breaking["attributes"][0]["hint_schema"]["typical_values"] = [
        {"value": "25dB", "source": "step17", "count": 10}
    ]
    assert compute_semantic_sha256(spec_non_breaking) == contract["semantic_sha256"]
    verify_annotation_contract(spec_non_breaking, rules, result, rows, source_path=src)

    # 2. 语义变更（改 unit）改变 semantic_sha256 -> 必须阻断要求重跑 17
    spec_breaking = json.loads(json.dumps(spec, ensure_ascii=False))
    spec_breaking["attributes"][0]["hint_schema"]["number"]["unit"] = "W"
    assert compute_semantic_sha256(spec_breaking) != contract["semantic_sha256"]
    with pytest.raises(ValueError, match="属性集内容已更新"):
        verify_annotation_contract(spec_breaking, rules, result, rows, source_path=src)

    # 3. 验收报告同时抓出跨属性冲突
    report = build_acceptance_report(spec, rules=rules, deliverable=deliverable)
    assert report["summary"]["cross_attribute_conflicts"] == 1
    assert report["cross_conflicts"][0]["说明"] == "有App必须有联网方式"


def test_step16_propose_cross_checks_has_no_50_attr_cap():
    import inspect
    from steps.step16_attribute_annotation import Step16AttributeAnnotation
    src = inspect.getsource(Step16AttributeAnnotation.run)
    assert "len(_physical_attrs) <= 50" not in src
    assert "self._propose_cross_checks(ctx, _physical_attrs)" in src


def test_real_hint_formats_strip_duplicates_and_extract_seeds():
    # 1. 数值属性：不重复“单一单位”，剥离无冒号“典型取值 ...”，清洗入 typical_candidates(source=llm)
    a_num = ensure_attr_hint_schema({
        "name": "运行噪音",
        "hint": "形态：数值；单一单位：dB；按商品宣称的运行噪音填写，未明确填未明确；典型取值 ≤25dB / <28dB / 30dB / 未明确",
    })
    assert a_num["hint"].count("单一单位：") == 1
    assert "典型取值" not in a_num["hint"]
    assert "≤25dB" not in a_num["hint"]
    cand = [c["value"] for c in a_num["hint_schema"]["typical_candidates"]]
    assert "25dB" in cand and "28dB" in cand and "30dB" in cand
    assert all(c["source"] == "llm" for c in a_num["hint_schema"]["typical_candidates"])

    # 2. 计数类“种”归为无量纲纯数字
    a_cnt = ensure_attr_hint_schema({
        "name": "出水模式数量",
        "hint": "形态：数值；单一单位：种；按标题明确列出的可切换模式数填1、2、3；典型取值 1种 / 2种 / 3种",
    })
    assert a_cnt["hint_schema"]["number"]["unit_kind"] == "dimensionless"
    assert a_cnt["hint_schema"]["number"]["unit_required"] is False
    assert "单一单位" not in a_cnt["hint"]

    # 3. 枚举/多选：无冒号“典型取值 ...”与“从...中选”均能抽出 allowed_values 且不重复取值段
    a_enum = ensure_attr_hint_schema({
        "name": "颜色",
        "hint": "形态：单选；优先提取主色，多色用、分隔，未明确填未明确；典型取值 银色 / 黑色 / 蓝色 / 白色",
    })
    assert a_enum["hint_schema"]["kind"] == "multi_enum"
    assert a_enum["hint_schema"]["multi_enum"]["allowed_values"] == ["银色", "黑色", "蓝色", "白色"]
    assert "典型取值" not in a_enum["hint"]

    a_from = ensure_attr_hint_schema({
        "name": "附加",
        "hint": "形态：多选；从LED夜灯、水位可视窗、低水位自动断电中选，多值用顿号，无则填未明确",
    })
    assert a_from["hint_schema"]["multi_enum"]["allowed_values"] == ["LED夜灯", "水位可视窗", "低水位自动断电"]


def test_text_derives_open_rule_clearing_stale_enum_values():
    attr_size = ensure_attr_hint_schema({
        "name": "商品尺寸",
        "hint": "形态：尺寸原样；按标题或参数三围填写",
    })
    old_rule = {"name": "商品尺寸", "rule": "enum", "params": {"values": ["8.3x8.3x4.9 in", "9x8x7 in"]}}
    derived = derive_rules_entry(attr_size, old_rule)
    assert derived["rule"] == "open"
    assert derived["vocab_policy"] == "open"
    assert "values" not in derived["params"]
    assert derived["params"]["normalizer"] == "size_lxwxh"


def test_propose_cross_checks_batches_large_attribute_sets():
    import inspect
    from steps.step16_attribute_annotation import Step16AttributeAnnotation
    src = inspect.getsource(Step16AttributeAnnotation._propose_cross_checks)
    assert "_build_xc_batches" in src
    assert "跨维开关配对" in src


def test_schema_overlap_3way_recall_and_hard_guardrails():
    from tools.attr_stability.hint_schema import (
        apply_schema_overlap_merges,
        find_schema_overlap_pairs,
    )

    attrs = [
        ensure_attr_hint_schema({"name": "供水驱动方式", "hint": "形态：单选；取值：USB供电 / 电池供电 / 插电泵驱动"}),
        ensure_attr_hint_schema({"name": "水泵驱动方式", "hint": "形态：多选；取值：USB供电 / 电池供电 / 无线充电泵"}),
        ensure_attr_hint_schema({"name": "是否带APP互联", "hint": "形态：布尔；取值：是/否/未明确"}),
        ensure_attr_hint_schema({"name": "联网控制方式", "hint": "形态：多选；取值：APP控制 / 2.4GHz Wi-Fi / 无联网"}),
        ensure_attr_hint_schema({"name": "电池容量", "hint": "形态：数值；单一单位：mAh"}),
        ensure_attr_hint_schema({"name": "续航时长", "hint": "形态：数值；单一单位：天"}),
        ensure_attr_hint_schema({"name": "人工保留项", "hint": "形态：单选；取值：USB供电 / 电池供电", "source": "manual"}),
    ]

    pairs = find_schema_overlap_pairs(attrs)
    pair_map = {(p["a"], p["b"]): p for p in pairs}

    # 路 1：取值交集召回
    k_val = tuple(sorted(("供水驱动方式", "水泵驱动方式")))
    assert k_val in pair_map and "value_overlap" in pair_map[k_val]["channels"]

    # 路 2：布尔↔枚举跨形态召回
    k_be = tuple(sorted(("是否带APP互联", "联网控制方式")))
    assert k_be in pair_map and "bool_enum_pair" in pair_map[k_be]["channels"]

    # 量纲不同（mAh vs 天）绝不被召回
    k_unit = tuple(sorted(("电池容量", "续航时长")))
    assert k_unit not in pair_map

    # 应用合并裁决：测试高置信合并、布尔让位非布尔、中置信拦截、量纲拦截、人工保护拦截
    decisions = [
        {"a": "供水驱动方式", "b": "水泵驱动方式", "action": "merge", "keep": "供水驱动方式", "confidence": "high", "reason": "同义重复"},
        {"a": "是否带APP互联", "b": "联网控制方式", "action": "merge", "keep": "是否带APP互联", "confidence": "high", "reason": "枚举已覆盖APP"},
        {"a": "电池容量", "b": "续航时长", "action": "merge", "keep": "电池容量", "confidence": "high", "reason": "错误合并测试"},
        {"a": "供水驱动方式", "b": "人工保留项", "action": "merge", "keep": "供水驱动方式", "confidence": "high", "reason": "人工保护测试"},
        {"a": "供水驱动方式", "b": "联网控制方式", "action": "merge", "keep": "供水驱动方式", "confidence": "medium", "reason": "存疑不自动合"},
    ]
    new_attrs, applied, suggestions = apply_schema_overlap_merges(attrs, decisions)
    names_after = {a["name"] for a in new_attrs}

    # 1. 高置信同义合并：水泵驱动方式并入供水驱动方式，allowed_values 并集且升级为 multi_enum
    assert "供水驱动方式" in names_after and "水泵驱动方式" not in names_after
    merged_drive = next(a for a in new_attrs if a["name"] == "供水驱动方式")
    assert merged_drive["hint_schema"]["kind"] == "multi_enum"
    assert set(merged_drive["hint_schema"]["multi_enum"]["allowed_values"]) >= {"USB供电", "电池供电", "插电泵驱动", "无线充电泵"}
    assert "水泵驱动方式" in merged_drive["aliases"]

    # 2. 布尔↔枚举合并：即使模型填 keep=是否带APP互联，护栏强制保留非布尔 联网控制方式
    assert "联网控制方式" in names_after and "是否带APP互联" not in names_after
    merged_net = next(a for a in new_attrs if a["name"] == "联网控制方式")
    assert "是否带APP互联" in merged_net["aliases"]

    # 3. 硬护栏拦截：不同量纲（mAh vs 天）、人工属性、中置信度均未被自动删除
    assert "电池容量" in names_after and "续航时长" in names_after
    assert "人工保留项" in names_after
    assert len(applied) == 2
    assert len(suggestions) == 3


def test_enum_numeric_spec_pollution_guardrails():
    from tools.attr_stability.hint_schema import (
        apply_schema_overlap_merges,
        units_compatible_for_merge,
    )

    # 护栏 1：禁止 enum/multi_enum 与 text 杂项自动合并
    a_power = ensure_attr_hint_schema({
        "name": "供电方式",
        "hint": "形态：多选；取值：插电供电 / 电池供电 / 4000mAh / 电池续航60天 / 30-45天 / USB供电",
    })
    a_text = ensure_attr_hint_schema({
        "name": "无线续航配置",
        "hint": "形态：文本；描述无线电池与续航配置",
    })
    assert units_compatible_for_merge(a_power, a_text) is False

    new_attrs, applied, suggestions = apply_schema_overlap_merges(
        [a_power, a_text],
        [{"a": "供电方式", "b": "无线续航配置", "action": "merge", "keep": "供电方式", "confidence": "high", "reason": "测试拦截"}],
    )
    assert len(new_attrs) == 2 and len(applied) == 0 and len(suggestions) == 1

    # 护栏 2：过滤纯数值+物理单位与前缀数值规格，但不误杀合法分类值（304不锈钢/2.4GHz Wi-Fi/360°）
    vals_power = a_power["hint_schema"]["multi_enum"]["allowed_values"]
    assert vals_power == ["插电供电", "电池供电", "USB供电"]

    a_safe = ensure_attr_hint_schema({
        "name": "综合分类",
        "hint": "形态：多选；取值：304不锈钢 / 2.4GHz Wi-Fi / 5GHz Wi-Fi / 360°多向流水 / 4级过滤 / 25dB / 2L / 容量3L",
    })
    vals_safe = a_safe["hint_schema"]["multi_enum"]["allowed_values"]
    assert vals_safe == ["304不锈钢", "2.4GHz Wi-Fi", "5GHz Wi-Fi", "360°多向流水", "4级过滤"]


    # 裸数字及纯数字+级/层/档等计数词也必须过滤，但不误伤 4级过滤 / 4档可调 / 304不锈钢
    a_filt = ensure_attr_hint_schema({
        "name": "过滤组件类型",
        "hint": "形态：多选；参考取值：活性炭 / 海绵 / 2级 / 3级 / 4层 / 8层 / 2 / 3 / 4 / 4级过滤 / 4档可调 / 304不锈钢",
    })
    assert a_filt["hint_schema"]["multi_enum"]["allowed_values"] == ["活性炭", "海绵", "4级过滤", "4档可调", "304不锈钢"]


def test_numeric_name_overlap_recall_and_unitless_policy():
    from tools.attr_stability.hint_schema import find_schema_overlap_pairs

    a1 = ensure_attr_hint_schema({"name": "电池续航时长", "hint": "形态：数值；单一单位：天"})
    a2 = ensure_attr_hint_schema({"name": "单次充电续航时长", "hint": "形态：数值；单一单位：天"})
    a_cnt = ensure_attr_hint_schema({"name": "出水模式数量", "hint": "形态：数值；计数无单位"})

    assert a1["hint_schema"]["number"]["allow_unitless_input"] is False
    assert a_cnt["hint_schema"]["number"]["allow_unitless_input"] is True

    pairs = find_schema_overlap_pairs([a1, a2, a_cnt])
    hit = [p for p in pairs if {p["a"], p["b"]} == {"电池续航时长", "单次充电续航时长"}]
    assert hit, f"expected numeric_name_overlap recall, got {pairs}"
    assert "numeric_name_overlap" in hit[0]["channels"]


def test_xc_screen_alias_fallback_and_merge_suggestions_persisted(tmp_path: Path):
    import openpyxl
    from types import SimpleNamespace
    from steps.step16_attribute_annotation import Step16AttributeAnnotation

    cat = "Cat Fountains-US-20261221"
    cat_root = tmp_path / cat
    std_dir = cat_root / "18_标准化"
    std_dir.mkdir(parents=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "属性标注"
    ws.append(["产品类型", "噪音"])
    ws.append(["无线款", "25dB"])
    ws.append(["插电款", "30dB"])
    wb.save(std_dir / f"{cat}-属性标注-标准化交付.xlsx")

    ctx = SimpleNamespace(
        paths=SimpleNamespace(cat_root=cat_root),
        resolve_artifact=lambda rel: str(cat_root / rel),
        log=lambda *a, **kw: None,
    )
    st = Step16AttributeAnnotation()
    st._cat = cat
    st.log = lambda *a, **kw: None

    # 新属性名「运行噪音」不在旧交付表列头中，但 aliases 包含旧列名「噪音」→ 应能参与实测过检
    attrs = [
        {"name": "产品类型", "aliases": []},
        {"name": "运行噪音", "aliases": ["噪音"]},
    ]
    rule = {
        "说明": "测试别名过检",
        "左": {"属性": "产品类型", "含": ["无线"]},
        "右": {"属性": "运行噪音", "不得含": ["100dB"]},
    }
    passed, suspect, basis = st._xc_screen(ctx, [rule], attrs=attrs)
    assert len(passed) == 1
    assert suspect == {}

    # 待人工复核合并建议写入 属性合并与删除审查.json
    st._merge_suggestions = [{"keep": "电池续航时长", "drop": "单次充电续航时长", "reason": "同量纲近义"}]
    review_file = st._write_merge_review(ctx, attrs)
    assert review_file is not None
    review_data = json.loads(Path(review_file).read_text(encoding="utf-8"))
    assert len(review_data["待人工复核合并建议"]) == 1
    assert review_data["待人工复核合并建议"][0]["keep"] == "电池续航时长"


def test_per_rule_xc_unchecked_reason_zero_cand_alert_and_post_step17_closure(tmp_path: Path):
    from tools.attr_stability.hint_schema import post_step17_screen_and_report

    cat = "Cat Fountains-US-20261221"
    cat_root = tmp_path / cat
    sug_dir = cat_root / "16_产品属性标注"
    sug_dir.mkdir(parents=True)

    spec = {
        "cat": cat,
        "status": "confirmed",
        "attributes": [
            ensure_attr_hint_schema({"name": "是否带App", "hint": "形态：是否"}),
            ensure_attr_hint_schema({"name": "联网方式", "hint": "形态：单选；可选值：Wi-Fi/蓝牙/无联网"}),
            ensure_attr_hint_schema({"name": "出水口数量", "hint": "形态：数值；计数无单位"}),
        ],
    }
    rules_path = cat_root / "cat_fountains.rules.json"
    rules_obj = {
        "attributes": [derive_rules_entry(a) for a in spec["attributes"]],
    }
    rules_path.write_text(json.dumps(rules_obj, ensure_ascii=False), encoding="utf-8")

    # Zero-candidate number attribute alert in build_acceptance_report
    rep0 = build_acceptance_report(spec, rules=rules_obj)
    assert rep0["summary"]["zero_candidate_number_count"] == 1
    assert rep0["summary"]["zero_candidate_number_attrs"] == ["出水口数量"]

    # Step 16 saved 2 unchecked statically-valid cross_checks candidates:
    # 1) valid 0-hit rule on deliverable; 2) false positive rule that hits deliverable
    sug_path = sug_dir / "跨属性约束建议.json"
    sug_path.write_text(
        json.dumps(
            {
                "cat": cat,
                "依据": "依据：旧表（10 行）；未过检 2 条",
                "候选": [
                    {
                        "说明": "有App不能无联网",
                        "左": {"属性": "是否带App", "等于": ["是"]},
                        "右": {"属性": "联网方式", "不得含": ["无联网"]},
                        "校验": "未过检（缺属性列 ['联网方式']）",
                        "静态自洽": True,
                    },
                    {
                        "说明": "有App不能用Wi-Fi（误报）",
                        "左": {"属性": "是否带App", "等于": ["是"]},
                        "右": {"属性": "联网方式", "不得含": ["Wi-Fi"]},
                        "校验": "未过检（缺属性列 ['联网方式']）",
                        "静态自洽": True,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    deliverable = [
        {"xl_row": 2, "attributes": {"是否带App": "是", "联网方式": "Wi-Fi", "出水口数量": "1"}},
        {"xl_row": 3, "attributes": {"是否带App": "否", "联网方式": "无联网", "出水口数量": "2"}},
    ]
    res = post_step17_screen_and_report(cat_root, spec, rules_path, deliverable)
    assert res["promoted_count"] == 1
    assert res["suspect_count"] == 1

    # Verify rules.json promoted ONLY the 0-hit rule
    updated_rules = json.loads(rules_path.read_text(encoding="utf-8"))
    promoted_rules = (updated_rules.get("cross_checks") or {}).get("互斥") or []
    assert len(promoted_rules) == 1
    assert promoted_rules[0]["说明"] == "有App不能无联网"

    # Verify 跨属性约束建议.json updated individual statuses
    updated_sug = json.loads(sug_path.read_text(encoding="utf-8"))
    assert updated_sug["候选"][0]["校验"] == "步骤17回检OK(0 命中)"
    assert updated_sug["候选"][1]["校验"] == "步骤17回检疑似误报(1 命中)"

    # Verify hint_schema验收报告.json was refreshed with real deliverable
    refreshed_rep = json.loads((sug_dir / "hint_schema验收报告.json").read_text(encoding="utf-8"))
    assert refreshed_rep["attributes"][0]["deliverable_checked"] == 2
    assert refreshed_rep["summary"]["blocking_total"] == 0


def test_step16_panel_api_p1_p2_p3_p4_contract_sync(tmp_path: Path, monkeypatch):
    import yaml
    from webui import server as ws_mod

    cat = "Cat Fountains-US-20261221"
    data_root = tmp_path / "data"
    cat_root = data_root / cat
    s16_dir = cat_root / "16_产品属性标注"
    s16_dir.mkdir(parents=True)

    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump({"CAT": cat, "DATA_ROOT": str(data_root)}, allow_unicode=True),
        encoding="utf-8",
    )

    initial_attrs = [
        ensure_attr_hint_schema({
            "name": "水箱容量",
            "dim": "结构与规格",
            "hint": "形态：数值；单一单位：L；按标称水箱容积填写",
            "aliases": ["容积"],
        }),
    ]
    committed = commit_attr_spec(str(cat_root), {"cat": cat, "status": "pending_confirm", "attributes": initial_attrs})
    (s16_dir / "hint_schema验收报告.json").write_text(
        json.dumps(build_acceptance_report(committed["spec"]), ensure_ascii=False), encoding="utf-8"
    )
    (s16_dir / "跨属性约束建议.json").write_text(
        json.dumps(
            {"cat": cat, "候选": [{"说明": "示例", "左": {"属性": "水箱容量"}, "右": {"属性": "材质"}, "校验": "未过检", "静态自洽": True}]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (s16_dir / "维度分组建议.json").write_text(
        json.dumps({"分组": [{"主题": "容量", "成员": ["水箱容量", "不存在的旧列"]}]}, ensure_ascii=False),
        encoding="utf-8",
    )

    # Create a lightweight handler instance bound to our tmp_path config
    handler = ws_mod.Handler.__new__(ws_mod.Handler)
    monkeypatch.setattr(ws_mod, "safe_config_path", lambda _f=None: cfg_path)
    monkeypatch.setattr(ws_mod, "push_cat", lambda *a, **kw: None)
    monkeypatch.setattr(handler, "_require_cat", lambda *a, **kw: None)

    # P1: GET /api/attr-spec returns hint_schema, aliases, acceptance_report, cross_checks_suggestions, filtered dimension_groups
    got = handler._api_attr_spec({"file": ["config.yaml"]})
    assert got["ok"] is True
    assert got["attributes"][0]["aliases"] == ["容积"]
    assert got["attributes"][0]["hint_schema"]["kind"] == "number"
    assert got["acceptance_report"]["total_attributes"] == 1
    assert got["acceptance_report"]["zero_candidate_number_attrs"] == ["水箱容量"]
    assert got["cross_checks_suggestions"]["total"] == 1
    assert got["cross_checks_suggestions"]["static_ok"] == 1
    # Invalid member filtered out -> group with <2 valid members excluded
    assert got["dimension_groups"] == []

    # P2 + P3 + P4: Edit hint on 水箱容量 + Add manual number attribute 额定功率
    saved = handler._api_attr_spec_save({
        "config_file": "config.yaml",
        "expected_revision": got["revision"],
        "attributes": [
            {"name": "水箱容量", "dim": "结构与规格", "hint": "形态：数值；单一单位：L；新增手改口径标记"},
            {"name": "额定功率", "dim": "技术方案", "hint": "形态：数值；单一单位：W；按标注功率填写"},
        ],
    })
    assert saved["ok"] is True
    assert saved["count"] == 2

    spec_after = json.loads(Path(committed["path"]).read_text(encoding="utf-8"))
    by_name = {a["name"]: a for a in spec_after["attributes"]}
    # P2: guidance & hint_short updated on edited hint
    assert "新增手改口径标记" in by_name["水箱容量"]["hint_schema"]["guidance"]
    assert by_name["水箱容量"].get("hint_short")
    # P3: manual added attribute has full hint_schema and derived numeric rule
    assert by_name["额定功率"]["hint_schema"]["kind"] == "number"
    assert by_name["额定功率"]["hint_schema"]["number"]["unit"] == "W"
    rules_after = json.loads(Path(committed["rules_path"]).read_text(encoding="utf-8"))
    rules_by_name = {r["name"]: r for r in rules_after["attributes"]}
    assert rules_by_name["额定功率"]["rule"] == "numeric"
    assert rules_by_name["额定功率"]["params"]["unit"] == "W"
    # P4: hint_schema验收报告.json refreshed to 2 attributes
    acc_after = json.loads((s16_dir / "hint_schema验收报告.json").read_text(encoding="utf-8"))
    assert acc_after["summary"]["total_attributes"] == 2


def test_generic_non_numeric_count_units_and_overmerge_guardrails():
    from tools.attr_stability.hint_schema import apply_schema_overlap_merges

    # 1) Dynamic non_numeric_allowed parsed from hint (no hardcoded category words)
    hs_dim = build_hint_schema({"name": "调光档位", "hint": "形态：数值；单一单位：lm；允许无级/不支持"})
    assert hs_dim["number"]["non_numeric_allowed"] == ["无级", "不支持"]
    assert validate_value("无级", hs_dim)["ok"] is True
    assert validate_value("不支持", hs_dim)["ok"] is True

    # 2) Generic count suffixes vs non-count words (参数/指数/系数)
    for cname in ("配件套数", "包装包数", "鞋袜双数", "每日餐数"):
        hs_c = build_hint_schema({"name": cname, "hint": "形态：数值；单一单位：套"})
        assert hs_c["number"]["unit_kind"] == "dimensionless", cname
        assert hs_c["number"]["allow_unitless_input"] is True, cname
    for non_c in ("性能参数", "显色指数", "防滑系数"):
        hs_nc = build_hint_schema({"name": non_c, "hint": "形态：数值；单一单位：Ra"})
        assert hs_nc["number"]["unit_kind"] == "simple", non_c
        assert hs_nc["number"]["allow_unitless_input"] is False, non_c

    # 3) Expanded physical units & measure words blocked in enum allowed_values
    a_gen = ensure_attr_hint_schema({
        "name": "包装规格",
        "hint": "形态：多选；参考取值：礼盒装 / 2套 / 3包 / 50ppm / 3000rpm / 4级过滤 / 304不锈钢",
    })
    assert a_gen["hint_schema"]["multi_enum"]["allowed_values"] == ["礼盒装", "4级过滤", "304不锈钢"]

    # 4) Over-merge guardrail boundary: 25 values allowed, 26 values downgraded to manual suggestion
    keep_25 = ensure_attr_hint_schema({
        "name": "主属性",
        "hint": "形态：多选；参考取值：" + " / ".join(f"选项{i}" for i in range(1, 21)),
    })
    drop_5 = ensure_attr_hint_schema({
        "name": "次属性5",
        "hint": "形态：多选；参考取值：" + " / ".join(f"新增{i}" for i in range(1, 6)),
    })
    drop_6 = ensure_attr_hint_schema({
        "name": "次属性6",
        "hint": "形态：多选；参考取值：" + " / ".join(f"新增{i}" for i in range(1, 7)),
    })
    new_ok, applied_ok, sugs_ok = apply_schema_overlap_merges(
        [keep_25, drop_5],
        [{"a": "主属性", "b": "次属性5", "action": "merge", "keep": "主属性", "confidence": "high", "reason": "25值边界"}],
    )
    assert len(applied_ok) == 1 and len(sugs_ok) == 0 and len(new_ok) == 1

    new_blk, applied_blk, sugs_blk = apply_schema_overlap_merges(
        [keep_25, drop_6],
        [{"a": "主属性", "b": "次属性6", "action": "merge", "keep": "主属性", "confidence": "high", "reason": "26值超限"}],
    )
    assert len(applied_blk) == 0 and len(sugs_blk) == 1 and len(new_blk) == 2
    assert "防过度合并护栏" in sugs_blk[0]["状态"]

    # Alias boundary: 12 allowed, 13 downgraded
    keep_al = ensure_attr_hint_schema({"name": "主别名", "hint": "形态：单选；可选值：A/B", "aliases": [f"al{i}" for i in range(12)]})
    drop_al = ensure_attr_hint_schema({"name": "额外别名", "hint": "形态：单选；可选值：A/C"})
    _, app_al, sug_al = apply_schema_overlap_merges(
        [keep_al, drop_al],
        [{"a": "主别名", "b": "额外别名", "action": "merge", "keep": "主别名", "confidence": "high", "reason": "13别名超限"}],
    )
    assert len(app_al) == 0 and len(sug_al) == 1
    assert "防过度合并护栏" in sug_al[0]["状态"]


def test_post_step17_insufficient_evidence_manual_lock_and_merge_sug_aggregation(tmp_path: Path):
    from types import SimpleNamespace
    from steps.step16_attribute_annotation import Step16AttributeAnnotation
    from tools.attr_stability.hint_schema import post_step17_screen_and_report

    cat = "Cat Fountains-US-20261221"
    cat_root = tmp_path / cat
    sug_dir = cat_root / "16_产品属性标注"
    sug_dir.mkdir(parents=True)

    spec = {
        "cat": cat,
        "status": "confirmed",
        "attributes": [
            ensure_attr_hint_schema({"name": "是否带App", "hint": "形态：是否"}),
            ensure_attr_hint_schema({"name": "联网方式", "hint": "形态：单选；可选值：Wi-Fi/蓝牙/无联网"}),
        ],
    }
    rules_path = cat_root / "cat_fountains.rules.json"
    rules_obj = {
        "attributes": [derive_rules_entry(a) for a in spec["attributes"]],
        "cross_checks": {"_来源": "人工", "互斥": []},
    }
    rules_path.write_text(json.dumps(rules_obj, ensure_ascii=False), encoding="utf-8")

    sug_path = sug_dir / "跨属性约束建议.json"
    sug_path.write_text(
        json.dumps(
            {
                "cat": cat,
                "候选": [
                    {
                        "说明": "有App不能无联网",
                        "左": {"属性": "是否带App", "等于": ["是"]},
                        "右": {"属性": "联网方式", "不得含": ["无联网"]},
                        "校验": "未过检（缺属性列）",
                        "静态自洽": True,
                    },
                    {
                        "说明": "无适用行规则",
                        "左": {"属性": "是否带App", "等于": ["不存在的值"]},
                        "右": {"属性": "联网方式", "不得含": ["无联网"]},
                        "校验": "未过检（缺属性列）",
                        "静态自洽": True,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    deliverable = [
        {"xl_row": 2, "attributes": {"是否带App": "是", "联网方式": "Wi-Fi"}},
    ]
    res = post_step17_screen_and_report(cat_root, spec, rules_path, deliverable)
    assert res["insufficient_count"] == 1
    assert res["locked_skipped_count"] == 1
    assert res["promoted_count"] == 0

    sug_after = json.loads(sug_path.read_text(encoding="utf-8"))
    assert sug_after["候选"][0]["已写入规则"] is False
    assert "人工锁定未覆盖" in sug_after["候选"][0]["校验"]
    assert sug_after["候选"][0]["步骤17适用行数"] == 1
    assert "证据不足" in sug_after["候选"][1]["校验"]
    assert sug_after["候选"][1]["步骤17适用行数"] == 0

    # Merge suggestions aggregation preserves all distinct reasons
    st = Step16AttributeAnnotation()
    st._cat = cat
    st.log = lambda *a, **kw: None
    st._merge_suggestions = [
        {"规范名": "核心供水模式", "建议并入": "出水控制方式", "状态": "中低置信度", "理由": "理由A"},
        {"规范名": "核心供水模式", "建议并入": "出水控制方式", "状态": "防过度合并护栏", "理由": "理由B"},
    ]
    ctx = SimpleNamespace(paths=SimpleNamespace(cat_root=cat_root))
    rf = st._write_merge_review(ctx, spec["attributes"])
    review = json.loads(Path(rf).read_text(encoding="utf-8"))
    assert len(review["待人工复核合并建议"]) == 1
    assert "理由A" in review["待人工复核合并建议"][0]["理由"]
    assert "理由B" in review["待人工复核合并建议"][0]["理由"]
    assert "防过度合并护栏" in review["待人工复核合并建议"][0]["状态"]


def test_reconcile_cross_checks_cleans_dangling_migrates_aliases_and_flags_locked(tmp_path):
    """C1：冷启动/改名后清理悬空 cross_checks 并归档、唯一别名自动迁移、人工锁定不删但验收报阻断。"""
    cat_root = tmp_path / "data" / "Cutting Boards-US-202608"
    cat_root.mkdir(parents=True)
    old_rules = {
        "category": cat_root.name,
        "attributes": [
            {"name": "产品类型", "rule": "enum", "params": {}},
            {"name": "主体材质", "rule": "enum", "params": {}},
            {"name": "是否可折叠", "rule": "enum", "params": {}},
            {"name": "结构形态", "rule": "enum", "params": {}},
        ],
        "cross_checks": {
            "_来源": "步骤16 自动生成",
            "互斥": [
                {
                    "说明": "产品类型与材质互斥",
                    "左": {"属性": "产品类型", "含": ["竹制"]},
                    "右": {"属性": "主体材质", "不得含": ["塑料"]},
                },
                {
                    "说明": "可折叠与一体式互斥",
                    "左": {"属性": "是否可折叠", "含": ["是"]},
                    "右": {"属性": "结构形态", "不得含": ["一体式"]},
                },
            ],
        },
    }
    rules_path = cat_root / "cutting_boards.rules.json"
    rules_path.write_text(json.dumps(old_rules, ensure_ascii=False), encoding="utf-8")

    # 新 spec：产品类型已删，主体材质/是否可折叠/结构形态分别通过唯一别名映射到新名
    new_attrs = [
        {"name": "砧板主体材质", "aliases": ["主体材质"], "hint": "形态：单选；取值：竹制 / 塑料"},
        {"name": "砧板是否可折叠", "aliases": ["是否可折叠"], "hint": "形态：布尔；取值：是 / 否 / 未明确"},
        {"name": "砧板结构形态", "aliases": ["结构形态"], "hint": "形态：单选；取值：一体式 / 折叠式"},
    ]
    for a in new_attrs:
        a["hint_schema"] = build_hint_schema(a)

    committed = commit_attr_spec(cat_root, {"cat": cat_root.name, "status": "pending_confirm", "attributes": new_attrs})
    rules_after = json.loads(Path(committed["rules_path"]).read_text(encoding="utf-8"))
    active = load_cross_checks(rules_after).get("互斥") or []
    assert len(active) == 1
    assert active[0]["左"]["属性"] == "砧板是否可折叠"
    assert active[0]["右"]["属性"] == "砧板结构形态"
    archived = rules_after["cross_checks"].get("_已失效规则") or []
    assert len(archived) == 1
    assert archived[0]["原规则"]["左"]["属性"] == "产品类型"
    assert "产品类型" in archived[0]["原因"]

    rep = build_acceptance_report(committed["spec"], rules=rules_after)
    assert rep["summary"]["invalid_cross_check_count"] == 0
    assert rep["summary"]["archived_invalid_cross_check_count"] == 1
    assert rep["summary"]["blocking_total"] == 0

    # 人工锁定含悬空引用：不静默删除，验收报告必须标红计入阻断
    rules_after["cross_checks"] = {
        "_来源": "人工",
        "_锁定": True,
        "互斥": [
            {
                "说明": "人工锁定悬空规则",
                "左": {"属性": "已删除旧列", "含": ["A"]},
                "右": {"属性": "砧板主体材质", "不得含": ["B"]},
            }
        ],
    }
    Path(committed["rules_path"]).write_text(json.dumps(rules_after, ensure_ascii=False), encoding="utf-8")
    committed2 = commit_attr_spec(cat_root, {"cat": cat_root.name, "status": "pending_confirm", "attributes": new_attrs})
    rules_locked = json.loads(Path(committed2["rules_path"]).read_text(encoding="utf-8"))
    assert len(load_cross_checks(rules_locked).get("互斥") or []) == 1
    rep_locked = build_acceptance_report(committed2["spec"], rules=rules_locked)
    assert rep_locked["summary"]["invalid_cross_check_count"] == 1
    assert rep_locked["summary"]["blocking_total"] >= 1


def test_prefixed_values_section_and_number_guidance_consistency():
    """C2 + P1：支持“按…取值：”句式、普通“如/例如”不误闭集、带单位数值 guidance 消除裸数/保留原文数值矛盾。"""
    hint_anti_slip = (
        "形态：单选；按防滑实现方式取值：硅胶包边、橡胶脚垫、纹理防滑背面、无防滑结构、未明确；未明确/空白填未明确"
    )
    hs = build_hint_schema({"name": "防滑结构", "hint": hint_anti_slip})
    assert hs["kind"] == "enum"
    assert hs["enum"]["allowed_values"] == ["硅胶包边", "橡胶脚垫", "纹理防滑背面", "无防滑结构"]
    assert "未明确" not in hs["enum"]["allowed_values"]
    assert hs["enum"]["open_vocab"] is False
    assert "硅胶包边" not in hs["guidance"]

    # 普通说明句里的“如A、B”保持开放，不误锁闭集
    hs_ex = build_hint_schema({"name": "适用场景", "hint": "形态：单选；按场景判定，如居家、户外"})
    assert hs_ex["enum"]["allowed_values"] == ["居家", "户外"]
    assert hs_ex["enum"]["open_vocab"] is True

    # 带单位数值属性：清理裸数示例与“保留原文数值”自相矛盾措辞
    hs_thick = build_hint_schema({"name": "厚度", "hint": "形态：数值；单一单位：mm；按原文换算或原值填写，如1、8、15，未明确填未明确"})
    rendered_thick = render_hint({"name": "厚度", "hint": "", "hint_schema": hs_thick})
    assert "如1、8、15" not in rendered_thick
    assert "单一单位：mm" in rendered_thick

    hs_max = build_hint_schema({"name": "最大尺寸", "hint": "形态：数值；单一单位：in；取套装中最大板的长边尺寸，保留原文数值，未明确填未明确"})
    rendered_max = render_hint({"name": "最大尺寸", "hint": "", "hint_schema": hs_max})
    assert "保留原文数值" not in rendered_max
    assert "统一换算为 in 并带单位输出" in rendered_max


def test_v2_dynamic_field_limits_includes_highlights_and_specs_without_truncation():
    """V2 动态字段上限：包含标题/亮点/五点/详细参数/SKU，按类目实际最大长度+200且防异常脏数据。"""
    import pandas as pd
    from tools.attr_stability.v2_pipeline import build_v2_sample, compute_dynamic_field_limits

    long_bullets = "A" * 2900 + "湿粮最长保鲜48小时"
    df = pd.DataFrame([
        {
            "价格($)": 159.99,
            "标题": "T" * 180,
            "亮点": "H" * 120,
            "五点描述": long_bullets,
            "详细参数": "S" * 1100 + "|厚度:15mm",
            "SKU": "SKU-001",
        }
    ])
    limits = compute_dynamic_field_limits(df, pad=200)
    assert limits["标题"] == 380
    assert limits["亮点"] == 320
    assert limits["五点"] == len(long_bullets) + 200
    assert limits["详细参数"] == len("S" * 1100 + "|厚度:15mm") + 200
    assert limits["SKU"] == 207

    sample = build_v2_sample(df, limits, max_chars=80000)
    assert "亮点:" + ("H" * 120) in sample
    assert "湿粮最长保鲜48小时" in sample
    assert "详细参数:" in sample and "厚度:15mm" in sample

    # 异常脏数据硬顶保护
    dirty_df = pd.DataFrame([{"五点描述": "X" * 20000}])
    assert compute_dynamic_field_limits(dirty_df, pad=200, hard_cap=8000)["五点"] == 8000


def test_comma_values_section_typical_prefix_and_polarity_clean_guard():
    """修复 3 处解析小坑：中文逗号 `，取值：`、典型取值如…、极性词不被跨属性清洗误删。"""
    from steps.step16_attribute_annotation import _clean_typical_values

    hs_comma = build_hint_schema({
        "name": "砧板适用食材",
        "hint": "形态：多选；多值用顿号，取值：肉类、蔬菜、水果、面包、未明确",
    })
    assert hs_comma["multi_enum"]["allowed_values"] == ["肉类", "蔬菜", "水果", "面包"]
    assert "肉类" not in hs_comma["guidance"]

    hs_typ = build_hint_schema({
        "name": "砧板耐温上限",
        "hint": "形态：数值；单一单位：°F；典型取值如350°F、482°F、500°F；未明确填未明确",
    })
    assert "典型取值" not in hs_typ["guidance"]
    assert len(hs_typ["typical_candidates"]) == 3

    attrs = [
        {"name": "断电记忆", "hint": "形态：单选；是否支持断电记忆；典型取值：支持 / 不支持 / 未明确"},
        {"name": "远程控制", "hint": "形态：单选；支持APP远程控制；典型取值：支持 / 不支持 / 未明确"},
    ]
    _clean_typical_values(attrs)
    assert "支持" in attrs[0]["hint"] and "不支持" in attrs[0]["hint"]


def test_high_price_diff_module1_and_module2_top3_bands_with_asin_verification():
    """模块 1 + 模块 2：保留最高 3 个价格段低频与有损归并候选，定向补查验证真实 ASIN 并过滤空泛词。"""
    from collections import Counter
    import pandas as pd
    from tools.attr_stability.v2_pipeline import (
        collect_retained_high_price_candidates,
        run_high_price_diff_gapfill,
        select_high_price_gapfill_samples,
    )

    agg = {
        "摄像头分辨率": {"runs": 1, "bands": {"$120-160"}, "dims": Counter({"规格适配": 1}), "innov": False, "hints": ["形态：单选；取值：1080P / 2K / 3MP"]},
        "摄像头夜视功能": {"runs": 1, "bands": {"$160-571"}, "dims": Counter({"核心功能": 1}), "innov": False, "hints": ["形态：单选；取值：红外夜视 / 全彩夜视 / 无"]},
        "低价噪音项": {"runs": 1, "bands": {"$13-28"}, "dims": Counter({"核心功能": 1}), "innov": False, "hints": ["形态：单选；取值：A / B"]},
    }
    raw_to_final = {"摄像头夜视功能": "是否带远程监控"}
    final_attrs = [
        {"name": "是否带远程监控", "dim": "核心功能", "hint": "形态：布尔；取值：是 / 否 / 未明确"},
        {"name": "温控保鲜方式", "dim": "技术方案", "hint": "形态：单选；取值：冰袋 / 半导体制冷"},
    ]
    high_bands = {"$80-120", "$120-160", "$160-571"}
    retained = collect_retained_high_price_candidates(agg, raw_to_final, final_attrs, high_bands)
    by_name = {c["name"]: c for c in retained}
    assert "摄像头分辨率" in by_name and by_name["摄像头分辨率"]["source_type"] == "high_band_low_freq"
    assert "摄像头夜视功能" in by_name and by_name["摄像头夜视功能"]["source_type"] == "lossy_bool_merge"
    assert by_name["摄像头夜视功能"]["closest_existing"] == "是否带远程监控"
    assert "低价噪音项" not in by_name

    # 构造 5 个价格段，验证模块 2 取最高 3 个价格段且优先未抽过的父体
    groups_parents = []
    for bi, (lbl, base_p) in enumerate([("$10-30", 20), ("$30-60", 45), ("$80-120", 99.99), ("$120-160", 159.99), ("$160-571", 217.0)]):
        rows = [
            {"父ASIN": f"B0B{bi}P{j:02d}", "价格($)": base_p + j, "标题": f"Feeder {bi}-{j}", "五点描述": "keep wet food fresh up to 48 hours"}
            for j in range(10)
        ]
        groups_parents.append((f"L0{bi+1}", lbl, pd.DataFrame(rows)))

    seen = {"B0B4P09", "B0B3P09"}
    hi, ctrl, hb = select_high_price_gapfill_samples(groups_parents, seen_asins=seen, top_bands_n=3, high_limit=24, control_limit=6)
    assert hb == {"$80-120", "$120-160", "$160-571"}
    assert len(hi) == 24
    assert len(ctrl) == 6
    # 未抽过的父体排在已抽过的前面
    first_asins = [r["父ASIN"] for _, r in hi[:6]]
    assert "B0B4P09" not in first_asins

    class _FakeLLM:
        def chat_json(self, prompt, **kwargs):
            return {
                "candidates": [
                    {
                        "name": "湿粮保鲜时长",
                        "dim": "规格适配",
                        "kind": "number",
                        "hint": "形态：数值；单一单位：小时；湿粮最长保鲜时长",
                        "question": "湿粮可保鲜多长时间？",
                        "closest_existing": "温控保鲜方式",
                        "gap_reason": "温控保鲜方式只记录制冷方案，无法比较 48 小时与 72 小时",
                        "evidence": [{"asin": "B0B2P09", "quote": "keep wet food fresh up to 48 hours"}],
                    },
                    {
                        "name": "高端设计",
                        "dim": "结构形态",
                        "kind": "text",
                        "hint": "高端外观",
                        "evidence": [{"asin": "B0B2P09", "quote": "premium"}],
                    },
                    {
                        "name": "幻觉属性",
                        "dim": "核心功能",
                        "kind": "bool",
                        "hint": "形态：布尔",
                        "evidence": [{"asin": "B0FAKE9999", "quote": "fake"}],
                    },
                ]
            }

    cands = run_high_price_diff_gapfill(
        _FakeLLM(),
        groups_parents,
        final_attrs,
        cat_name="Automatic Cat Feeders-US-202610",
        seen_asins=seen,
        retained_candidates=retained,
        top_bands_n=3,
        high_limit=24,
        control_limit=6,
    )
    cand_names = [c["name"] for c in cands]
    assert "湿粮保鲜时长" in cand_names
    assert "摄像头分辨率" in cand_names
    assert "摄像头夜视功能" in cand_names
    assert "高端设计" not in cand_names
    assert "幻觉属性" not in cand_names
    wet = next(c for c in cands if c["name"] == "湿粮保鲜时长")
    assert wet["status"] == "高价段有原文"
    assert wet["evidence"][0]["asin"] == "B0B2P09"
    assert wet["evidence"][0]["price"] == "$108.99"
    # 模块 1 无原文候选不得标为「高价段有原文」
    res = next(c for c in cands if c["name"] == "摄像头分辨率")
    assert res["status"] == "高价低频待核实"
    assert res["kind"]
    nv = next(c for c in cands if c["name"] == "摄像头夜视功能")
    assert nv["status"] == "归并降维待复核"
    assert nv["kind"]


def test_hp_cleanup_mid_bool_parent_dedup_control_filter_and_measure_merge():
    """回归：带对象前缀的布尔项不误报降维、同父体变体只计 1 次、仅对照组不获高价原文标签、通用量纲后缀合并但不误合并。"""
    import pandas as pd
    from tools.attr_stability.v2_pipeline import (
        collect_retained_high_price_candidates,
        run_high_price_diff_gapfill,
    )

    # 1) 模块 1：砧板是否* 不应触发 lossy_bool_merge，砧板双面可用与砧板是否双面可用去重
    agg = {
        "砧板是否可悬挂收纳": {"runs": 1, "bands": ["$70-90"], "dims": {"结构形态": 1}, "hints": ["形态：布尔；是否有挂孔"]},
        "砧板双面可用": {"runs": 1, "bands": ["$70-90"], "dims": {"结构形态": 1}, "hints": ["形态：布尔；双面可用"]},
        "砧板是否带集汁槽": {"runs": 1, "bands": ["$70-90"], "dims": {"结构形态": 1}, "hints": ["形态：布尔；带汁槽"]},
        "导热涂层工艺": {"runs": 1, "bands": ["$70-90"], "dims": {"技术方案": 1}, "hints": ["形态：单选；导热涂层类型"]},
    }
    raw_to_final = {
        "砧板是否可悬挂收纳": "砧板是否可悬挂",
        "砧板双面可用": "砧板是否双面可用",
        "砧板是否带集汁槽": "砧板是否带汁液槽",
        "导热涂层工艺": "导热涂层工艺",
    }
    final_attrs = [
        {"name": "砧板是否可悬挂", "dim": "结构形态", "hint": "形态：布尔；是否可悬挂"},
        {"name": "砧板是否双面可用", "dim": "结构形态", "hint": "形态：布尔；是否双面可用"},
        {"name": "砧板是否带汁液槽", "dim": "结构形态", "hint": "形态：布尔；是否带汁液槽", "aliases": ["砧板是否带集汁槽"]},
    ]
    retained = collect_retained_high_price_candidates(agg, raw_to_final, final_attrs, {"$70-90"})
    assert [c["name"] for c in retained] == ["导热涂层工艺"]
    assert retained[0]["status"] == "高价低频待核实"
    assert retained[0]["kind"] == "enum"

    # 2) 模块 2：同父体两变体计数=1、仅对照组引文不入高价候选、制冷维持时长+冷藏保鲜时长合并、汁槽深度/容量不合并
    high_df = pd.DataFrame([
        {"变体ASIN": "B0V1", "父ASIN": "B0P_SAME", "价格($)": 189.99, "标题": "Feeder A", "五点描述": "3 days cooling"},
        {"变体ASIN": "B0V2", "父ASIN": "B0P_SAME", "价格($)": 199.99, "标题": "Feeder B", "五点描述": "2 days cooling"},
    ])
    ctrl_df = pd.DataFrame([
        {"变体ASIN": "B0CTRL1", "父ASIN": "B0P_CTRL", "价格($)": 29.99, "标题": "Cheap Feeder", "五点描述": "basic"},
    ])
    groups = [("L01", "$20-40", ctrl_df), ("L02", "$160-220", high_df)]

    class _FakeLLM2:
        def chat_json(self, prompt, **kwargs):
            return {"candidates": [
                {
                    "name": "制冷维持时长", "dim": "核心功能", "kind": "number",
                    "hint": "形态：数值；单一单位：小时",
                    "closest_existing": "温控保鲜方式",
                    "evidence": [{"asin": "B0V1", "quote": "3 days cooling"}],
                },
                {
                    "name": "冷藏保鲜时长", "dim": "核心功能", "kind": "number",
                    "hint": "形态：数值；单一单位：小时",
                    "closest_existing": "温控保鲜方式",
                    "evidence": [{"asin": "B0V2", "quote": "2 days cooling"}],
                },
                {
                    "name": "仅对照特征", "dim": "核心功能", "kind": "bool",
                    "hint": "形态：布尔；是否基础款",
                    "evidence": [{"asin": "B0CTRL1", "quote": "basic"}],
                },
                {
                    "name": "汁槽深度", "dim": "规格适配", "kind": "number",
                    "hint": "形态：数值；单一单位：mm",
                    "evidence": [{"asin": "B0V1", "quote": "deep groove"}],
                },
                {
                    "name": "汁槽容量", "dim": "规格适配", "kind": "number",
                    "hint": "形态：数值；单一单位：ml",
                    "evidence": [{"asin": "B0V2", "quote": "holds 60ml"}],
                },
            ]}

    out = run_high_price_diff_gapfill(
        _FakeLLM2(), groups, [], cat_name="Demo", top_bands_n=1, high_limit=10, control_limit=2
    )
    by_name = {c["name"]: c for c in out}
    assert "仅对照特征" not in by_name
    assert "汁槽深度" in by_name and "汁槽容量" in by_name
    cool_names = [n for n in by_name if n in ("制冷维持时长", "冷藏保鲜时长")]
    assert len(cool_names) == 1
    cool = by_name[cool_names[0]]
    assert cool["status"] == "高价段有原文"
    assert len(cool["evidence"]) == 2
    assert cool["high_parent_count"] == 1  # 同父体 B0P_SAME 两变体只计 1 次


def test_ensure_attr_hint_schema_accepts_data_version_and_gapfill_merges_near_dups():
    """回归：ensure_attr_hint_schema 必须接收 data_version 且透传，高价补查跨批近义候选合并证据。"""
    import pandas as pd
    from tools.attr_stability.hint_schema import ensure_attr_hint_schema
    from tools.attr_stability.v2_pipeline import run_high_price_diff_gapfill

    res = ensure_attr_hint_schema(
        {"name": "储水容量", "hint": "形态：数值；单一单位：L"},
        sample_values=["2.5L", "3L"],
        data_version="Automatic Cat Feeders-US-202610",
        render=True,
    )
    assert res["hint_schema"]["provenance"]["data_version"] == "Automatic Cat Feeders-US-202610"
    assert len(res["hint_schema"]["typical_candidates"]) == 2
    # 区间样本值必须保留完整 lo-hi 区间，不得被截断成左端单值
    res_rng = ensure_attr_hint_schema(
        {"name": "适配粮粒尺寸", "hint": "形态：数值；单一单位：mm"},
        sample_values=["3-13mm", "5-18mm"],
        data_version="Automatic Cat Feeders-US-202610",
        render=True,
    )
    assert {c["value"] for c in res_rng["hint_schema"]["typical_candidates"]} == {"3-13mm", "5-18mm"}

    # 跨批近义合并（制冷保鲜时长 + 冷藏保鲜时长）
    rows = [
        {"父ASIN": f"B0HP{i:06d}", "价格($)": 200.0 - i, "标题": f"Wet Food Feeder {i}", "五点描述": "fresh 3 days"}
        for i in range(18)
    ]
    groups = [("L01", "$160-571", pd.DataFrame(rows))]
    call_idx = {"n": 0}

    class _TwoBatchLLM:
        def chat_json(self, prompt, **kwargs):
            call_idx["n"] += 1
            if call_idx["n"] == 1:
                return {"candidates": [{
                    "name": "制冷保鲜时长", "dim": "技术方案", "kind": "number",
                    "hint": "形态：数值；单一单位：小时",
                    "evidence": [{"asin": "B0HP000000", "quote": "fresh 3 days"}],
                }]}
            return {"candidates": [{
                "name": "冷藏保鲜时长", "dim": "技术方案", "kind": "number",
                "hint": "形态：数值；单一单位：小时",
                "evidence": [{"asin": "B0HP000015", "quote": "fresh 2 days"}],
            }]}

    cands = run_high_price_diff_gapfill(
        _TwoBatchLLM(), groups, [], cat_name="Demo", top_bands_n=1, high_limit=18, control_limit=0
    )
    assert len(cands) == 1
    assert {e["asin"] for e in cands[0]["evidence"]} == {"B0HP000000", "B0HP000015"}


def test_cjk_physical_unit_on_count_suffix_and_dimensionless_numeric_rule():
    from tools.attr_stability.numeric_values import normalize_numeric
    from tools.attr_stability.rule_pipeline import rule_configs

    # 1) 物理量单字中文单位（如"天"）不应因为属性名以"数"结尾被清空
    days_attr = {
        "name": "单次加水续航天数",
        "kind": "number",
        "hint": "形态：数值；单一单位：天",
    }
    hs_days = build_hint_schema(days_attr)
    assert hs_days["number"]["unit"] == "天"
    assert hs_days["number"]["unit_kind"] == "simple"
    assert hs_days["number"]["unit_required"] is True

    # 2) 纯计数无量纲 numeric 属性（unit="" 且 unit_required=False）在步骤18规则编译与数值标准化中不应报错
    count_attr = {
        "name": "出水模式数量",
        "kind": "number",
        "hint": "形态：数值（纯数字，如 2 / 3）",
    }
    hs_count = build_hint_schema(count_attr)
    assert hs_count["number"]["unit"] == ""
    assert hs_count["number"]["unit_required"] is False

    entry_days = derive_rules_entry({**days_attr, "hint_schema": hs_days})
    entry_count = derive_rules_entry({**count_attr, "hint_schema": hs_count})
    cfgs = {c["name"]: c for c in rule_configs({"attributes": [entry_days, entry_count]})}
    assert cfgs["单次加水续航天数"]["params"]["unit"] == "天"
    assert cfgs["出水模式数量"]["params"]["unit"] == ""
    assert cfgs["出水模式数量"]["params"]["quantity"] == "dimensionless"

    val, status = normalize_numeric("3种模式", {"unit": "", "unit_required": False})
    assert status == "normalized"
    assert val == "3"
    val_rng, status_rng = normalize_numeric("2-3", {"unit": "", "unit_required": False})
    assert status_rng == "normalized"
    assert val_rng == "2-3"

    # 3) apply_rule 执行链路也需正确产出无量纲单值与区间（避免 text[:-0] 截成空串）
    from tools.attr_stability.rule_pipeline import apply_rule
    out_single, st_single, _, issues_single = apply_rule(cfgs["出水模式数量"], "3", {})
    assert out_single == {"出水模式数量": 3}
    assert st_single != "待人工复核" and not issues_single
    out_rng, st_rng, _, issues_rng = apply_rule(cfgs["出水模式数量"], "2-3", {})
    assert out_rng == {"出水模式数量": "2-3"}
    assert "数值区间不可信" not in issues_rng
    out_days, st_days, _, _ = apply_rule(cfgs["单次加水续航天数"], "14天", {})
    assert out_days == {"单次加水续航天数": 14}
