"""跨类目复杂枚举/多选词表检测与净化单元测试。"""
from __future__ import annotations

import pathlib

from tools.attr_stability.attr_stability import lint_category_words
from tools.attr_stability.definition_review import definition_findings
from tools.attr_stability.enum_purify import (
    clean_enum_values_deterministic,
    dedupe_enum_values_deterministic,
    inspect_enum_vocab,
    purify_complex_enum_attrs,
)
from tools.attr_stability.hint_schema import (
    ensure_attr_hint_schema,
    merge_attr_schemas,
    validate_hint_schema,
)


def _mk_attr(name: str, hint: str, *, source: str = "llm", modified: bool = False) -> dict:
    return ensure_attr_hint_schema(
        {"name": name, "hint": hint, "source": source, "modified": modified},
        render=True,
    )


def test_enum_purify_module_has_zero_category_words():
    root = pathlib.Path(__file__).resolve().parents[1]
    for rel in (
        "tools/attr_stability/enum_purify.py",
        "tools/attr_stability/definition_review.py",
    ):
        text = (root / rel).read_text(encoding="utf-8")
        assert lint_category_words(text) == [], f"{rel} 含类目硬编码词"


def test_inspect_enum_vocab_cross_category_signals():
    # 场景 A：空气净化器（兄弟属性 供电方式 串味到 风机类型 + 同义后缀 + 档位数量词）
    power = _mk_attr("供电方式", "形态：多选；取值：插电 / USB供电 / 电池供电 / 内置电池；未明确填未明确")
    fan = _mk_attr(
        "风机类型",
        "形态：单选；取值：离心式 / 离心模式 / 轴流式 / USB供电风机 / 电池供电风机 / 三档可调；未明确填未明确",
    )
    clean_filter = _mk_attr("滤网材质", "形态：单选；取值：HEPA / 活性炭 / 初效滤网；未明确填未明确")
    siblings = [power, fan, clean_filter]

    info = inspect_enum_vocab(fan, siblings, bloat_threshold=12)
    assert info["flagged"] is True
    joined = "；".join(info["reasons"])
    assert "同义后缀重复" in joined
    assert "数量词" in joined
    assert "疑似混入其他属性维度" in joined and "供电方式" in joined

    # 干净属性不误报
    assert inspect_enum_vocab(clean_filter, siblings)["flagged"] is False
    assert inspect_enum_vocab(power, siblings)["flagged"] is False

    # 同子域兄弟属性（如 主体材质 vs 接触材质）共享材质词不应误判跨维度串味
    mat_body = _mk_attr("主体材质", "形态：多选；取值：304不锈钢 / ABS / PP / 陶瓷；未明确填未明确")
    mat_contact = _mk_attr("接触材质", "形态：多选；取值：304不锈钢 / ABS / PP / 硅胶；未明确填未明确")
    assert inspect_enum_vocab(mat_contact, [mat_body, mat_contact])["flagged"] is False
    assert inspect_enum_vocab(mat_body, [mat_body, mat_contact])["flagged"] is False


def test_inspect_enum_vocab_kitchen_appliance_category():
    # 场景 B：破壁机/搅拌机（数量词 + 同义后缀）
    gear_cnt = _mk_attr("搅拌档位数量", "形态：数值；无量纲纯数字；如 3、5；未明确填未明确")
    blend_mode = _mk_attr(
        "搅拌模式",
        "形态：多选；取值：点动模式 / 点动式 / 连续搅拌 / 脉冲模式 / 双模式 / 双温模式 / 三档可调；未明确填未明确",
    )
    info = inspect_enum_vocab(blend_mode, [gear_cnt, blend_mode], bloat_threshold=12)
    assert info["flagged"] is True
    assert info["dup_groups"]
    assert info["count_vals"] == ["双模式", "双温模式", "三档可调"]


def test_definition_findings_generalized_neg_bool_across_categories():
    # 吸尘器：bagless / 无尘袋 映射为「是」→ 应检出布尔极性反转
    a_bad = _mk_attr("是否带集尘袋", "形态：布尔；取值：是 / 否 / 未明确；出现 bagless 或 无尘袋 即判是")
    # 厨具：stainless 映射为「是」、无噪音 映射为「是」→ 不应误报
    a_ok1 = _mk_attr("是否不锈钢材质", "形态：布尔；取值：是 / 否 / 未明确；出现 stainless 即判是")
    a_ok2 = _mk_attr("是否静音设计", "形态：布尔；取值：是 / 否 / 未明确；出现 无噪音 即判是")
    # 自身带 -free / less 目标词的布尔属性 + 括号内排除范围限定 → 均不应误报极性反转
    a_ok3 = _mk_attr("是否BPA-free", "形态：布尔；取值：是 / 否 / 未明确；标注 BPA-free 或不含BPA判是，明确含BPA判否，未提及判未明确")
    a_ok4 = _mk_attr("是否带洗碗机清洗", "形态：布尔；取值：是 / 否 / 未明确；标注 dishwasher safe 或可机洗（不含水泵/电池）判是，明确不可机洗判否，未提及判未明确")
    a_ok5 = _mk_attr("是否PFOA-Free", "形态：布尔；取值：是 / 否 / 未明确；标注 PFOA-Free 或不含PFOA判是，未提及判未明确")
    a_ok6 = _mk_attr("是否带免手持", "形态：布尔；取值：是 / 否 / 未明确；含挂脖带、支架固定、hands-free判是；需手持、无免手持判否；未提及或模糊判未明确")
    a_ok7 = _mk_attr("是否防缠绕设计", "形态：布尔；取值：是 / 否 / 未明确；标注 tangle-free 或防缠绕判是；未提及判未明确")
    findings = definition_findings([a_bad, a_ok1, a_ok2, a_ok3, a_ok4, a_ok5, a_ok6, a_ok7])
    flagged_names = [f["属性"] for f in findings]
    assert flagged_names == ["是否带集尘袋"]
    assert any(i["类型"] == "布尔极性反转" for i in findings[0]["问题"])


def test_fix_bare_names_handles_core_and_extra_with_manual_protection():
    from steps.step16_attribute_annotation import _fix_bare_names

    attrs = [
        {"name": "核心", "hint": "形态：多选；取值：造型；未明确填未明确", "source": "llm"},
        {"name": "附加", "hint": "形态：多选；取值：定时；未明确填未明确", "source": "llm"},
        {"name": "核心", "hint": "人工保留", "source": "manual"},
    ]
    # 人工属性不会被改名，自动属性会被补齐对象名
    _fix_bare_names(attrs)
    assert attrs[0]["name"] == "核心功能组合"
    assert attrs[1]["name"] == "附加功能配置"
    assert attrs[2]["name"] == "核心"


def test_normalize_attr_values_maps_wu_and_placeholders_to_unknown_not_blank():
    from tools.attr_stability.attr_runner import _normalize_attr_values
    from tools.attr_stability.attr_stability import AttrSpec, RuleSource, gate_run

    rules = RuleSource(
        attrs={
            "电池容量": AttrSpec(name="电池容量", type="number", unit="mAh", values=[]),
            "附加配件": AttrSpec(name="附加配件", type="enum", values=["滤网", "刷头", "无"]),
            "供电方式": AttrSpec(name="供电方式", type="enum", values=["插电", "电池"]),
        },
        source_names={"标题", "五点描述"},
    )
    rows = {
        10: {
            "xl_row": 10,
            "attributes": {
                "电池容量": "无",
                "电池容量_来源": "五点描述",
                "电池容量_依据": "Corded design, no battery",
                "附加配件": "无",
                "附加配件_来源": "五点描述",
                "附加配件_依据": "No accessories",
                "供电方式": "N/A",
                "供电方式_来源": "标题",
                "供电方式_依据": "Standard",
            },
            "category_check": {"判定": "属于本类目"},
            "冲突": [],
            "跨列纠错": [],
            "词表外词": [],
        }
    }
    fixed = _normalize_attr_values(rows, rules)
    assert fixed == 2
    at = rows[10]["attributes"]
    # 数值列「无」和占位符「N/A」归一为「未明确」（非空串），不触发 required=True 空白硬拦
    assert at["电池容量"] == "未明确"
    assert at["供电方式"] == "未明确"
    # 词表显式允许「无」的枚举列保留「无」
    assert at["附加配件"] == "无"

    gate = gate_run([rows[10]], rules, tag="a1")
    assert gate.verdict == "PASS", f"不应因「无」或「N/A」被结构闸门拒收: {gate.issues}"
    assert gate.required_errors == 0
    assert not any("非法空值写法" in str(it.why) for it in gate.issues)


def test_modern_rules_passthrough_open_vocab_shape_and_aliases_cross_category():
    from tools.attr_stability.attr_runner import _normalize_attr_values
    from tools.attr_stability.attr_stability import RuleSource, attr_spec_from_modern, gate_run
    from tools.attr_stability.hint_schema import build_hint_schema, derive_rules_entry

    # 1. 通用必选属性「颜色」自动 open_vocab=True，且 derive_rules_entry 透传 vocab_policy=open
    color_schema = build_hint_schema({"name": "颜色", "hint": "形态：多选；取值：黑色 / 白色 / 银色；未明确填未明确"})
    assert color_schema["multi_enum"]["open_vocab"] is True
    color_rule = derive_rules_entry({"name": "颜色", "hint_schema": color_schema})
    assert color_rule["vocab_policy"] == "open"
    color_spec = attr_spec_from_modern(color_rule)
    assert color_spec.vocab_policy == "open"
    assert color_spec.shape == "multi"

    # 2. 跨类目开放枚举 + 别名表（如家电/厨电：材质别名、多选控制方式别名、text 属性去旧闭集）
    mat_attr = {
        "name": "内胆材质",
        "hint_schema": {
            "version": 1,
            "kind": "enum",
            "shape_raw": "单选",
            "guidance": "按材质填写",
            "unknown_values": ["未明确"],
            "blank_policy": "to_unknown",
            "not_applicable": {"allowed": False, "policy": "reject"},
            "enum": {
                "allowed_values": ["SUS304不锈钢", "陶瓷", "铝合金"],
                "open_vocab": True,
                "value_aliases": {"304不锈钢": "SUS304不锈钢", "食品级304": "SUS304不锈钢"},
            },
        },
    }
    ctrl_attr = {
        "name": "控制方式",
        "hint_schema": {
            "version": 1,
            "kind": "multi_enum",
            "shape_raw": "多选",
            "guidance": "多值用顿号",
            "unknown_values": ["未明确"],
            "blank_policy": "to_unknown",
            "not_applicable": {"allowed": False, "policy": "reject"},
            "multi_enum": {
                "allowed_values": ["触控", "旋钮", "APP远程"],
                "open_vocab": False,
                "separator": "、",
                "ordered": True,
                "canonical_order": ["触控", "旋钮", "APP远程"],
                "dedupe": True,
                "value_aliases": {"触摸控制": "触控", "手机APP": "APP远程"},
            },
        },
    }
    # 模拟旧 rules.json 残留 closed 枚举，但新 hint_schema 为 text
    motor_attr = {
        "name": "电机类型",
        "hint_schema": {
            "version": 1,
            "kind": "text",
            "shape_raw": "文本",
            "guidance": "按原文填写电机类型",
            "unknown_values": ["未明确"],
            "blank_policy": "to_unknown",
            "not_applicable": {"allowed": False, "policy": "reject"},
            "text": {"normalizer": "trim", "format": None, "units_allowed": [], "unit_required": False, "pattern": None, "examples": []},
        },
    }
    stale_motor_rule = {"name": "电机类型", "rule": "enum", "vocab_policy": "closed", "params": {"values": ["无刷电机"]}}

    r_mat = derive_rules_entry(mat_attr)
    r_ctrl = derive_rules_entry(ctrl_attr)
    r_motor = derive_rules_entry(motor_attr, existing_rule=stale_motor_rule)
    assert r_motor["vocab_policy"] == "open"

    rules = RuleSource(
        attrs={
            "颜色": color_spec,
            "内胆材质": attr_spec_from_modern(r_mat),
            "控制方式": attr_spec_from_modern(r_ctrl),
            "电机类型": attr_spec_from_modern(r_motor),
        },
        source_names={"标题", "五点描述"},
    )
    rows = {
        1: {
            "xl_row": 1,
            "attributes": {
                "颜色": "灰色",
                "颜色_来源": "标题",
                "颜色_依据": "Gray finish",
                "内胆材质": "304不锈钢",
                "内胆材质_来源": "五点描述",
                "内胆材质_依据": "304 stainless steel",
                "控制方式": "触摸控制、手机APP",
                "控制方式_来源": "五点描述",
                "控制方式_依据": "Touch & App control",
                "电机类型": "有刷电机",
                "电机类型_来源": "五点描述",
                "电机类型_依据": "Brushed motor",
            },
            "category_check": {"判定": "属于本类目"},
            "冲突": [],
            "跨列纠错": [],
            "词表外词": [],
        }
    }
    fixed = _normalize_attr_values(rows, rules)
    assert fixed == 2
    assert rows[1]["attributes"]["内胆材质"] == "SUS304不锈钢"
    assert rows[1]["attributes"]["控制方式"] == "触控、APP远程"

    new_vocab: list = []
    gate = gate_run([rows[1]], rules, tag="a1", new_vocab=new_vocab)
    assert gate.verdict == "PASS"
    assert gate.quality_errors == 0
    assert gate.errors == 0
    # open 属性的新值（灰色/有刷电机）被记入 new_vocab 候选而不判 quality error
    assert {x["词"] for x in new_vocab} >= {"灰色", "有刷电机"}


def test_dedupe_and_merge_attr_schemas_collapse_suffix_variants():
    cleaned, aliases = dedupe_enum_values_deterministic(
        ["连续模式", "连续式", "脉冲模式", "脉冲型", "定时方式", "定时设计"]
    )
    assert cleaned == ["连续模式", "脉冲模式", "定时方式"]
    assert aliases == {"连续式": "连续模式", "脉冲型": "脉冲模式", "定时设计": "定时方式"}

    a = _mk_attr("工作模式", "形态：多选；取值：连续模式 / 脉冲模式；未明确填未明确")
    b = _mk_attr("运行方式", "形态：多选；取值：连续式 / 脉冲型 / 间歇模式；未明确填未明确")
    merged = merge_attr_schemas(a, b)
    mcfg = merged["hint_schema"]["multi_enum"]
    assert mcfg["allowed_values"] == ["连续模式", "脉冲模式", "间歇模式"]
    assert mcfg["value_aliases"].get("连续式") == "连续模式"
    assert mcfg["value_aliases"].get("脉冲型") == "脉冲模式"


def test_clean_enum_values_deterministic_strips_count_and_sibling_bleed():
    power = _mk_attr("供电方式", "形态：多选；取值：插电 / USB供电 / 内置电池；未明确填未明确")
    vals, aliases = clean_enum_values_deterministic(
        ["磁驱", "磁驱设计", "传统电机", "重力自流", "USB供电泵", "插电式泵", "内置电池泵", "双模式"],
        attr_name="驱动方式",
        sibling_attrs=[power],
    )
    assert vals == ["磁驱", "传统电机", "重力自流"]
    assert aliases == {"磁驱设计": "磁驱"}


def test_purify_complex_enum_attrs_with_llm_and_manual_protection():
    power = _mk_attr("供电方式", "形态：多选；取值：插电 / USB供电 / 电池供电 / 内置电池；未明确填未明确")
    mode_cnt = _mk_attr("工作模式数量", "形态：数值；无量纲纯数字；按可选模式数量填写；未明确填未明确")
    complex_mode = _mk_attr(
        "工作模式",
        "形态：多选；取值：连续模式 / 连续式 / 感应模式 / 感应式 / 定时模式 / 间歇模式 / "
        "双模式 / 三模式 / 三档可调 / 瀑布式 / 涌泉式 / 气泡式 / 气泡模式；未明确填未明确",
    )
    manual_attr = _mk_attr(
        "人工定制模式",
        "形态：多选；取值：甲模式 / 甲式 / 乙模式 / 双模式；未明确填未明确",
        source="manual",
    )
    attrs = [power, mode_cnt, complex_mode, manual_attr]

    seen_prompts: list[str] = []

    class _FakeLLM:
        def chat_json(self, prompt: str, **kwargs):
            seen_prompts.append(prompt)
            return {
                "purified": [
                    {
                        "name": "工作模式",
                        "kind": "multi_enum",
                        "allowed_values": ["连续运行", "感应触发", "定时运行", "间歇运行"],
                        "open_vocab": True,
                        "value_aliases": {"连续模式": "连续运行", "连续式": "连续运行", "感应模式": "感应触发"},
                        "guidance": "仅记触发与运行时序模式，不记模式数量或外观形态，多值用顿号分隔",
                    }
                ]
            }

    new_attrs, audit = purify_complex_enum_attrs(attrs, llm=_FakeLLM(), cat_name="Demo Category")
    assert len(seen_prompts) == 1
    assert "供电方式" in seen_prompts[0] and "工作模式数量" in seen_prompts[0]
    assert "人工定制模式" not in seen_prompts[0].split("【待净化的复杂枚举属性】")[-1]

    assert len(audit) == 1
    assert audit[0]["属性"] == "工作模式" and audit[0]["方式"] == "llm"

    by_name = {a["name"]: a for a in new_attrs}
    purified = by_name["工作模式"]
    assert validate_hint_schema(purified["hint_schema"]) == []
    mcfg = purified["hint_schema"]["multi_enum"]
    assert mcfg["allowed_values"] == ["连续运行", "感应触发", "定时运行", "间歇运行"]
    assert mcfg["open_vocab"] is True
    assert mcfg["value_aliases"]["连续式"] == "连续运行"
    assert "参考取值：连续运行 / 感应触发 / 定时运行 / 间歇运行" in purified["hint"]
    assert "双模式" not in purified["hint"]

    # 净化后 definition_findings 对该属性归零；人工属性保持原样
    rem_findings = [f["属性"] for f in definition_findings(new_attrs)]
    assert "工作模式" not in rem_findings
    assert by_name["人工定制模式"]["hint"] == manual_attr["hint"]


def test_purify_complex_enum_attrs_falls_back_when_llm_fails():
    power = _mk_attr("供电方式", "形态：多选；取值：插电 / USB供电 / 内置电池；未明确填未明确")
    drive = _mk_attr(
        "驱动方式",
        "形态：单选；取值：传统电机 / 无刷磁驱 / 无刷磁驱设计 / 重力自流 / USB供电泵 / 插电式泵 / 内置电池泵 / 双模式；未明确填未明确",
    )

    class _BrokenLLM:
        def chat_json(self, prompt: str, **kwargs):
            raise RuntimeError("network timeout")

    new_attrs, audit = purify_complex_enum_attrs([power, drive], llm=_BrokenLLM(), cat_name="Demo")
    assert len(audit) == 1
    assert audit[0]["方式"] == "deterministic"
    by_name = {a["name"]: a for a in new_attrs}
    ecfg = by_name["驱动方式"]["hint_schema"]["enum"]
    assert ecfg["allowed_values"] == ["传统电机", "无刷磁驱", "重力自流"]
    assert ecfg["value_aliases"]["无刷磁驱设计"] == "无刷磁驱"
    assert validate_hint_schema(by_name["驱动方式"]["hint_schema"]) == []
    assert definition_findings(new_attrs) == []
