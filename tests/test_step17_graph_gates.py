import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from steps.step17_attr_annotation import Step17AttrAnnotation, compact_annotation_prompt  # noqa: E402
from tools.attr_stability.graph_extract import (  # noqa: E402
    _validate_strict_dag,
    select_strong_physical_gates,
)
from tools.attr_stability.graph_primitives import V3GateRule  # noqa: E402


def _sample_spec_attrs():
    return [
        {
            "name": "产品类型",
            "dim": "结构与规格",
            "shape": "single_enum",
            "typical_values": ["电动食物处理器", "迷你蒜泥器", "手动蔬菜切碎器"],
        },
        {
            "name": "供电方式",
            "dim": "技术方案",
            "shape": "single_enum",
            "typical_values": ["USB充电", "插电式", "手动", "电池供电"],
        },
        {
            "name": "充电接口类型",
            "dim": "技术方案",
            "shape": "single_enum",
            "typical_values": ["Type-C", "Micro-USB"],
        },
        {
            "name": "电池容量",
            "dim": "结构与规格",
            "shape": "numeric",
            "unit": "mAh",
            "typical_values": ["1200", "1500"],
        },
        {
            "name": "主体材质",
            "dim": "材料材质",
            "shape": "single_enum",
            "typical_values": ["Stainless Steel", "Plastic", "Glass"],
        },
        {
            "name": "杯体材质",
            "dim": "材料材质",
            "shape": "single_enum",
            "typical_values": ["Glass", "PP", "Tritan"],
        },
        {
            "name": "是否支持定时",
            "dim": "核心功能",
            "shape": "bool",
            "typical_values": ["是", "否"],
        },
        {
            "name": "定时时长",
            "dim": "结构与规格",
            "shape": "numeric",
            "unit": "s",
            "typical_values": ["30", "60"],
        },
    ]


def test_select_strong_physical_gates_filters_product_type_and_dirty_when():
    spec_attrs = _sample_spec_attrs()
    graph_data = {
        "gates": [
            {
                "parent": "产品类型",
                "child": "供电方式",
                "when_in": ["电动食物处理器", "迷你蒜泥器"],
                "reason": "电动款需要供电方式",
            },
            {
                "parent": "供电方式",
                "child": "充电接口类型",
                # 脏边：父属性供电方式却误写入了产品类型的枚举值
                "when_in": ["电动食物处理器", "迷你蒜泥器"],
                "reason": "脏值测试",
            },
            {
                "parent": "主体材质",
                "child": "杯体材质",
                "when_in": ["Glass", "Plastic"],
                "reason": "非物理/技术强门控父属性",
            },
            {
                "parent": "供电方式",
                "child": "电池容量",
                "when_in": ["USB充电", "电池供电"],
                "explicit_false_values": ["手动", "插电式"],
                "reverse_infer_parent": True,
                "reason": "只有蓄电款才有电池容量",
            },
            {
                "parent": "是否支持定时",
                "child": "定时时长",
                "when_in": ["是"],
                "reason": "支持定时才有时长",
            },
        ]
    }

    kept, stats = select_strong_physical_gates(spec_attrs, graph_data)
    assert stats["total"] == 5
    assert stats["filtered_product_type"] == 1
    assert stats["filtered_dirty_when"] == 1
    assert stats["filtered_non_physical"] == 1
    assert stats["kept"] == 2

    by_child = {g["child"]: g for g in kept}
    assert set(by_child) == {"电池容量", "定时时长"}
    assert by_child["电池容量"]["parent"] == "供电方式"
    assert by_child["电池容量"]["when_in"] == ["USB充电", "电池供电"]
    assert by_child["电池容量"]["explicit_false_values"] == ["手动", "插电式"]
    assert by_child["电池容量"]["reverse_infer_parent"] is True
    assert by_child["定时时长"]["parent"] == "是否支持定时"
    assert by_child["定时时长"]["explicit_false_values"] == ["否"]


def test_graph_extract_guardrails_rejects_leaked_product_type_when_in():
    final_attrs = _sample_spec_attrs()
    raw_gates = [
        V3GateRule(
            parent="供电方式",
            child="充电接口类型",
            when_in=["电动食物处理器", "迷你蒜泥器"],
            reason="误串入产品类型取值",
        ),
        V3GateRule(
            parent="供电方式",
            child="电池容量",
            when_in=["USB充电", "电池供电"],
            reason="合法物理依赖",
        ),
    ]
    res = _validate_strict_dag(raw_gates, [], final_attrs)
    surviving = [(g["parent"], g["child"]) for g in res["gates"]]
    assert surviving == [("供电方式", "电池容量")]
    assert res["stats"]["dropped_invalid"] >= 1


def test_step17_prompt_injection_and_vision_gap_filtering(tmp_path):
    step17_graph_dir = tmp_path / "16_产品属性标注"
    step17_graph_dir.mkdir(parents=True)
    graph_path = step17_graph_dir / "attr_graph.json"
    graph_path.write_text(
        json.dumps(
            {
                "gates": [
                    {
                        "parent": "产品类型",
                        "child": "供电方式",
                        "when_in": ["电动食物处理器"],
                        "reason": "应被过滤的产品类型边",
                    },
                    {
                        "parent": "供电方式",
                        "child": "电池容量",
                        "when_in": ["USB充电", "电池供电"],
                        "explicit_false_values": ["手动", "插电式"],
                        "reverse_infer_parent": True,
                        "reason": "仅电池/USB款具备电池容量",
                    },
                    {
                        "parent": "是否支持定时",
                        "child": "定时时长",
                        "when_in": ["是"],
                        "reason": "开启定时才有时长",
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    step = Step17AttrAnnotation()
    step._spec_attributes = _sample_spec_attrs()
    ctx = SimpleNamespace(
        resolve_artifact=lambda rel: str(tmp_path / rel),
    )

    gate_block, strong_gates, stats = step._build_graph_gate_block(ctx)
    assert stats["kept"] == 2
    assert len(strong_gates) == 2
    assert "本类目物理/技术强依赖关系（图谱指引）" in gate_block
    assert "**供电方式** → **电池容量**" in gate_block
    assert "产品类型" not in gate_block
    assert "若父属性为 `未明确`，**不得跳过子属性**" in gate_block

    compact = compact_annotation_prompt("# 步骤17通用属性标注核心规则\n基础规则", "## 属性\n- 电池容量", "", gate_block)
    assert "**供电方式** → **电池容量**" in compact

    plan_items = [
        {"xl_row": 2, "待补属性": ["电池容量", "定时时长"]},
        {"xl_row": 3, "待补属性": ["电池容量", "定时时长"]},
        {"xl_row": 4, "待补属性": ["电池容量"]},
    ]
    deliverable = [
        {"xl_row": 2, "attributes": {"供电方式": "手动", "是否支持定时": "否"}},
        {"xl_row": 3, "attributes": {"供电方式": "未明确", "是否支持定时": "未明确"}},
        {"xl_row": 4, "attributes": {"供电方式": "USB充电", "是否支持定时": "是"}},
    ]
    filtered, skipped = Step17AttrAnnotation._filter_vision_gaps_by_gates(
        plan_items, deliverable, strong_gates
    )
    assert skipped == 2
    by_row = {it["xl_row"]: it["待补属性"] for it in filtered}
    assert 2 not in by_row
    assert by_row[3] == ["电池容量", "定时时长"]
    assert by_row[4] == ["电池容量"]
