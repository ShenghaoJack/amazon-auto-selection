# -*- coding: utf-8 -*-
"""Regression & integration tests for Step 16 V4.4b graph-first extraction and review panel."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd

from core.config import Config
from steps.step16_attribute_annotation import (
    Step16AttributeAnnotation,
    normalize_step16_engine,
)
from tools.attr_stability.graph_extract import (
    V4GraphAttrItem,
    _anchor_numeric_unit,
    _mine_gate_counterexamples,
    apply_graph_review_actions,
    build_review_todo_items,
)
from tools.attr_stability.spec_io import load_attr_spec


def test_step16_engine_defaults_to_v4_and_supports_v2():
    assert normalize_step16_engine(None) == "v4"
    assert normalize_step16_engine("") == "v4"
    assert normalize_step16_engine("v4") == "v4"
    assert normalize_step16_engine("V2") == "v2"
    assert normalize_step16_engine("unknown") == "v4"
    cfg = Config({"CAT": "TestCat"})
    assert cfg.get("STEP16_ENGINE") == "v4"


def test_dimensionless_count_unit_guard():
    it_layer = V4GraphAttrItem(
        name="板体厚度层数", object="整机", aspect="层数", dim="结构与规格",
        shape="numeric", unit=None, typical_values=["3", "5"], evidence_terms=["3-ply"],
    )
    it_times = V4GraphAttrItem(
        name="单次充电使用次数", object="整机", aspect="续航", dim="结构与规格",
        shape="numeric", unit=None, typical_values=["30", "35"], evidence_terms=["30 times"],
    )
    dom = {"length": "inches", "time_long": "hours"}
    assert _anchor_numeric_unit(it_layer, dom).unit is None
    assert _anchor_numeric_unit(it_times, dom).unit is None


def test_counterexample_mining_blocks_child_terms_pollution():
    pool = pd.DataFrame([
        {
            "变体ASIN": "B0H3T3Q4ZS",
            "父ASIN": "P001",
            "标题": "Smart Feeder with 1080P Camera",
            "五点描述": "Manual angle adjustment only, no night vision. Cloud storage supported.",
            "详细参数": "",
            "SKU": "",
        },
        {
            "变体ASIN": "B0GHN9GMGX",
            "父ASIN": "P002",
            "标题": "Cat Feeder 4L, No Camera",
            "五点描述": "10s personal voice recording meal call.",
            "详细参数": "Camera: No",
            "SKU": "White - No Camera",
        },
    ])
    attrs = [
        {"name": "是否带摄像头", "evidence_terms": ["camera", "night vision"]},
        {"name": "是否带夜视", "evidence_terms": ["night vision"]},
        {"name": "视频存储方式", "evidence_terms": ["cloud storage"]},
        {"name": "是否支持录音", "evidence_terms": ["voice recording", "meal call"]},
    ]
    gates = [
        {"parent": "是否带摄像头", "child": "是否带夜视", "when_in": ["是"]},
        {"parent": "是否带摄像头", "child": "视频存储方式", "when_in": ["是"]},
        {"parent": "是否带摄像头", "child": "是否支持录音", "when_in": ["是"]},
    ]
    ce = _mine_gate_counterexamples(attrs, gates, pool)
    # "no night vision" must NOT pollute 是否带摄像头 -> 视频存储方式
    assert ("是否带摄像头", "视频存储方式") not in ce
    # "No Camera" + "voice recording" IS legitimately mined
    assert ("是否带摄像头", "是否支持录音") in ce
    assert "B0GHN9GMGX" in ce[("是否带摄像头", "是否支持录音")][0]


def test_build_review_todos_and_apply_actions():
    attrs = [
        {"name": "是否可作餐盘", "dim": "核心功能", "shape": "bool", "full_cov": 0.12, "hint": "可作餐盘", "aliases": []},
        {"name": "形状", "dim": "结构与规格", "shape": "single_enum", "full_cov": 0.97, "hint": "形状", "aliases": [],
         "gated_by": {"parent": "是否可作餐盘", "when_in": ["是"]}},
        {"name": "是否带支架", "dim": "结构与规格", "shape": "bool", "full_cov": 0.30, "hint": "支架", "aliases": []},
        {"name": "是否带收纳支架", "dim": "结构与规格", "shape": "bool", "full_cov": 0.15, "hint": "收纳支架", "aliases": []},
    ]
    graph = {
        "gates": [{"parent": "是否可作餐盘", "child": "形状", "when_in": ["是"]}],
        "verification": {"rejected_gates": []},
    }
    todos = build_review_todo_items(attrs, graph)
    kinds = {t["kind"] for t in todos}
    assert "gate_inversion" in kinds
    assert "similar_pair" in kinds
    graph["review_todos"] = todos

    inv_todo = next(t for t in todos if t["kind"] == "gate_inversion")
    pair_todo = next(t for t in todos if t["kind"] == "similar_pair")

    new_attrs, new_graph = apply_graph_review_actions(
        attrs,
        graph,
        [
            {"op": "unlink_gate", "child": "形状", "todo_id": inv_todo["id"], "resolution": "已解除"},
            {"op": "merge_attrs", "keep": "是否带支架", "drop": "是否带收纳支架", "todo_id": pair_todo["id"], "resolution": "已合并"},
            # Cycle attempt (self-loop) must be ignored
            {"op": "relink_gate", "parent": "形状", "child": "形状"},
        ],
    )
    names = [a["name"] for a in new_attrs]
    assert "是否带收纳支架" not in names
    shape_attr = next(a for a in new_attrs if a["name"] == "形状")
    assert "gated_by" not in shape_attr
    stand_attr = next(a for a in new_attrs if a["name"] == "是否带支架")
    assert "是否带收纳支架" in stand_attr["aliases"]
    assert new_graph["gates"] == []
    assert all(t["status"] == "resolved" for t in new_graph["review_todos"])


def test_step16_v4_run_respects_exclude_preserves_manual_and_writes_graph(tmp_path, monkeypatch):
    cat = "DemoCat-US-202612"
    cat_root = tmp_path / cat
    cat_root.mkdir(parents=True)

    # Mock V4 extraction output
    fake_out = {
        "attrs": [
            {"name": "产品类型", "dim": "结构与规格", "shape": "single_enum", "tier": "core", "full_cov": 1.0, "hint": "产品类型"},
            {"name": "是否耐热", "dim": "材料材质", "shape": "bool", "tier": "core", "full_cov": 0.4, "hint": "是否耐热"},
            {"name": "耐温上限", "dim": "结构与规格", "shape": "numeric", "unit": "°F", "tier": "core", "full_cov": 0.2, "hint": "耐温上限",
             "gated_by": {"parent": "是否耐热", "when_in": ["是"]}},
            {"name": "排除项A", "dim": "核心功能", "shape": "bool", "tier": "core", "full_cov": 0.1, "hint": "应被排除"},
        ],
        "attr_graph": {
            "gates": [{"parent": "是否耐热", "child": "耐温上限", "when_in": ["是"]}],
            "implies": [],
            "verification": {"verified_gate_count": 1, "rejected_gates": []},
        },
        "auto_gate": {"passed": True, "checks": {}, "failed_checks": []},
        "guardrail": {"calls": 10, "failed": 0},
        "stage1_root_count": 10,
        "dim_memory_hits": 0,
    }
    monkeypatch.setattr("tools.attr_stability.graph_extract.run_v4_graph_extract", lambda *a, **kw: fake_out)

    step = Step16AttributeAnnotation()
    step._cat = cat
    monkeypatch.setattr(step, "_build_price_band_groups", lambda _df: (pd.DataFrame([{"标题": "x"}]), {"$10-20": pd.DataFrame([{"标题": "x"}])}))

    ctx = MagicMock()
    ctx.dry_run = False
    ctx.config = Config({"CAT": cat, "STEP16_ENGINE": "v4", "STEP16_RUN_MODE": "rolling", "ATTR_EXCLUDE": "排除项A"})
    ctx.paths.cat_root = str(cat_root)
    ctx.paths.data_root = str(tmp_path)

    previous = {
        "cat": cat,
        "attributes": [
            {"name": "人工必留列", "hint": "人工自定义说明", "source": "manual", "modified": True},
            {"name": "产品类型", "hint": "人工改过的类型说明", "modified": True},
        ],
    }
    from tools.attr_stability.spec_io import spec_revision
    step._run_v4_graph(ctx, pd.DataFrame([{"标题": "x"}]), previous, spec_revision(None), "rolling")

    spec_path = cat_root / f"{cat}-attribute-spec.json"
    graph_path = cat_root / "16_产品属性标注" / "attr_graph.json"
    assert spec_path.is_file()
    assert graph_path.is_file()

    spec = load_attr_spec(str(spec_path))
    names = [a["name"] for a in spec["attributes"]]
    assert "排除项A" not in names
    assert "人工必留列" in names
    pt = next(a for a in spec["attributes"] if a["name"] == "产品类型")
    assert pt["hint"] == "人工改过的类型说明"
    assert pt["modified"] is True

    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    assert graph["engine"] == "v4.4b"
    assert len(graph["gates"]) == 1
    assert isinstance(graph["review_todos"], list)


def test_merge_seed_consensus_runs_with_match_semantic_pairs():
    from tools.attr_stability.graph_extract import _merge_seed_consensus

    a1 = V4GraphAttrItem(
        name="主体材质", object="整机", aspect="材质", dim="材料材质",
        shape="single_enum", typical_values=["不锈钢", "塑料"], evidence_terms=["stainless steel"],
    )
    b1 = V4GraphAttrItem(
        name="主体材质", object="整机", aspect="材质", dim="材料材质",
        shape="single_enum", typical_values=["不锈钢", "玻璃"], evidence_terms=["stainless steel"],
    )
    merged = _merge_seed_consensus([a1], [b1], ["stainless steel bowl"], min_single_cov=0.20)
    assert len(merged) == 1
    assert merged[0].name == "主体材质"


def test_api_attr_spec_preserves_v4_dim_and_metadata(tmp_path):
    """回归：/api/attr-spec 必须透传 V4 的 dim（含材料材质）与结构元数据，避免前端退回旧启发式分组。"""
    import webui.server as srv

    cat = "TestCat-US-202612"
    cat_dir = tmp_path / cat
    cat_dir.mkdir(parents=True)
    spec_path = cat_dir / f"{cat}-attribute-spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "cat": cat,
                "status": "pending",
                "engine": "v4.4b",
                "attributes": [
                    {
                        "name": "主体材质",
                        "hint": "形态: 单选; 典型取值: 不锈钢 / 塑料",
                        "dim": "材料材质",
                        "shape": "single_enum",
                        "tier": "core",
                        "full_cov": 0.62,
                        "aliases": ["机身材质"],
                        "gated_by": None,
                    },
                    {
                        "name": "杯体容量",
                        "hint": "形态: 数值; 单位: mL",
                        "dim": "结构与规格",
                        "shape": "numeric",
                        "unit": "mL",
                        "tier": "core",
                        "full_cov": 0.85,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    handler = srv.Handler.__new__(srv.Handler)
    handler._attr_spec_resolve = lambda _f=None: (cat, spec_path)
    handler._excluded_list = lambda _f=None: []
    handler._candidates_list = lambda _f=None: []
    handler._spec_runs_info = lambda _f=None: {}
    handler._stab_min_rate_info = lambda _f=None: {"value": 0.0, "off": True}

    res = handler._api_attr_spec({})
    by_name = {a["name"]: a for a in res["attributes"]}
    assert by_name["主体材质"]["dim"] == "材料材质"
    assert by_name["主体材质"]["shape"] == "single_enum"
    assert by_name["主体材质"]["aliases"] == ["机身材质"]
    assert by_name["杯体容量"]["dim"] == "结构与规格"
    assert by_name["杯体容量"]["unit"] == "mL"


def test_api_step16_graph_get_and_apply(tmp_path):
    """回归：/api/step16/graph 与 /api/step16/graph/apply 必须正常返回图谱且能原子应用修改。"""
    import webui.server as srv

    cat = "TestGraph-US-202612"
    cat_dir = tmp_path / cat
    step16_dir = cat_dir / "16_产品属性标注"
    step16_dir.mkdir(parents=True)
    spec_path = cat_dir / f"{cat}-attribute-spec.json"
    graph_path = step16_dir / "attr_graph.json"

    spec_path.write_text(
        json.dumps(
            {
                "cat": cat,
                "status": "pending_confirm",
                "engine": "v4.4b",
                "attributes": [
                    {
                        "name": "主体材质",
                        "hint": "形态: 单选",
                        "dim": "材料材质",
                        "shape": "single_enum",
                    },
                    {
                        "name": "杯体容量",
                        "hint": "形态: 数值",
                        "dim": "结构与规格",
                        "shape": "numeric",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    graph_path.write_text(
        json.dumps(
            {
                "engine": "v4.4b",
                "gates": [{"child": "杯体容量", "parent": "主体材质", "when": ["玻璃"]}],
                "review_todos": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    handler = srv.Handler.__new__(srv.Handler)
    handler._attr_spec_resolve = lambda _f=None: (cat, spec_path)
    handler._status_cfg = lambda _f=None: {"CAT": cat, "DATA_ROOT": str(tmp_path)}

    res = handler._api_step16_graph({})
    assert res["ok"] is True
    assert res["has_graph"] is True
    assert res["cat"] == cat
    assert isinstance(res["revision"], str) and res["revision"]
    assert len(res["attributes"]) == 2
    assert len(res["graph"]["gates"]) == 1

    apply_res = handler._api_step16_graph_apply({
        "expected_revision": res["revision"],
        "actions": [{"op": "update_attr", "name": "杯体容量", "dim": "技术方案"}],
        "confirm": False,
    })
    assert apply_res["ok"] is True
    updated = {a["name"]: a for a in apply_res["attributes"]}
    assert updated["杯体容量"]["dim"] == "技术方案"


def test_api_step16_graph_filters_to_strong_gates_and_relink(tmp_path):
    """回归：/api/step16/graph 降级为只返回物理/技术强依赖边（隐藏产品类型及脏边），relink_gate 同步回传 strong_gates。"""
    import webui.server as srv

    cat = "TestStrongView-US-202612"
    cat_dir = tmp_path / cat
    step16_dir = cat_dir / "16_产品属性标注"
    step16_dir.mkdir(parents=True)
    spec_path = cat_dir / f"{cat}-attribute-spec.json"
    graph_path = step16_dir / "attr_graph.json"

    spec_path.write_text(
        json.dumps(
            {
                "cat": cat,
                "status": "pending_confirm",
                "engine": "v4.4b",
                "attributes": [
                    {
                        "name": "产品类型",
                        "hint": "形态: 单选",
                        "dim": "结构与规格",
                        "shape": "single_enum",
                        "typical_values": ["电动款", "手动款"],
                    },
                    {
                        "name": "供电方式",
                        "hint": "形态: 单选",
                        "dim": "技术方案",
                        "shape": "single_enum",
                        "typical_values": ["USB充电", "插电式", "手动"],
                    },
                    {
                        "name": "充电接口类型",
                        "hint": "形态: 单选",
                        "dim": "技术方案",
                        "shape": "single_enum",
                        "typical_values": ["Type-C", "Micro-USB"],
                    },
                    {
                        "name": "电池容量",
                        "hint": "形态: 数值",
                        "dim": "结构与规格",
                        "shape": "numeric",
                        "unit": "mAh",
                    },
                    {
                        "name": "主体材质",
                        "hint": "形态: 单选",
                        "dim": "材料材质",
                        "shape": "single_enum",
                        "typical_values": ["不锈钢", "塑料"],
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    graph_path.write_text(
        json.dumps(
            {
                "engine": "v4.4b",
                "gates": [
                    {"parent": "产品类型", "child": "供电方式", "when_in": ["电动款"]},
                    {"parent": "供电方式", "child": "充电接口类型", "when_in": ["电动款"]},
                    {"parent": "供电方式", "child": "电池容量", "when_in": ["USB充电"]},
                ],
                "review_todos": [
                    {"id": "t1", "kind": "gate_inversion", "title": "产品类型todo", "payload": {"parent": "产品类型", "child": "供电方式"}},
                    {"id": "t2", "kind": "similar_pair", "title": "相似词todo", "payload": {"a": "供电方式", "b": "电源方式"}},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    handler = srv.Handler.__new__(srv.Handler)
    handler._attr_spec_resolve = lambda _f=None: (cat, spec_path)
    handler._status_cfg = lambda _f=None: {"CAT": cat, "DATA_ROOT": str(tmp_path)}

    res = handler._api_step16_graph({})
    assert res["ok"] is True
    assert [(g["parent"], g["child"]) for g in res["strong_gates"]] == [("供电方式", "电池容量")]
    assert res["gate_stats"]["filtered_product_type"] == 1
    assert res["gate_stats"]["filtered_dirty_when"] == 1
    assert "供电方式" in res["eligible_parents"]
    assert "产品类型" not in res["eligible_parents"]
    assert "主体材质" not in res["eligible_parents"]
    assert "电池容量" not in res["eligible_parents"]
    assert [t["id"] for t in res["graph"]["review_todos"]] == ["t2"]

    apply_res = handler._api_step16_graph_apply({
        "expected_revision": res["revision"],
        "actions": [{"op": "relink_gate", "parent": "供电方式", "child": "充电接口类型", "when_in": ["USB充电"]}],
        "confirm": False,
    })
    assert apply_res["ok"] is True
    by_child = {g["child"]: g for g in apply_res["strong_gates"]}
    assert set(by_child) == {"电池容量", "充电接口类型"}
    assert by_child["充电接口类型"]["explicit_false_values"] == ["插电式", "手动"]
