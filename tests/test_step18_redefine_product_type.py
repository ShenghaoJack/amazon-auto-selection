import json
import sys
import time
from pathlib import Path

import openpyxl
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.attr_stability.spec_io import commit_attr_spec, make_annotation_contract  # noqa: E402
from tools.attr_stability.step18_model import (  # noqa: E402
    build_product_type_profile,
    define_product_types_from_attrs,
    reclassify_product_types,
)
from tools.attr_stability.step18_workspace import Workspace  # noqa: E402
import webui.step18_api as s18_api  # noqa: E402


def _make_sample_state():
    return {
        "cat": "Food Processors-US-202608",
        "attributes": [
            {"name": "产品类型", "dim": "结构与规格", "shape": "single_enum"},
            {"name": "供电方式", "dim": "技术方案", "shape": "single_enum"},
            {"name": "容器容量", "dim": "结构与规格", "shape": "numeric"},
            {"name": "操作方式", "dim": "技术方案", "shape": "multi_enum"},
            {"name": "颜色", "dim": "结构与规格", "shape": "multi_enum"},
            {"name": "商品尺寸", "dim": "结构与规格", "shape": "raw_size"},
        ],
        "rows": [
            {
                "id": "1",
                "input": {"xl_row": 1, "标题": "Cuisinart 14-Cup Electric Food Processor"},
                "attributes": {
                    "产品类型": {"value": "电动食物处理器"},
                    "供电方式": {"value": "插电式"},
                    "容器容量": {"value": "3.3L"},
                    "操作方式": {"value": "按键式"},
                    "颜色": {"value": "Silver"},
                    "商品尺寸": {"value": "10x8x15 in"},
                },
            },
            {
                "id": "2",
                "input": {"xl_row": 2, "标题": "Mini USB Cordless Garlic Chopper 250ml"},
                "attributes": {
                    "产品类型": {"value": "迷你蒜泥器"},
                    "供电方式": {"value": "USB充电"},
                    "容器容量": {"value": "0.25L"},
                    "操作方式": {"value": "按压式"},
                    "颜色": {"value": "White"},
                    "商品尺寸": {"value": "3x3x5 in"},
                },
            },
            {
                "id": "3",
                "input": {"xl_row": 3, "标题": "Manual Pull String Vegetable Chopper"},
                "attributes": {
                    "产品类型": {"value": "手动蔬菜切碎器"},
                    "供电方式": {"value": "手动"},
                    "容器容量": {"value": "0.9L"},
                    "操作方式": {"value": "拉绳式"},
                    "颜色": {"value": "Green"},
                    "商品尺寸": {"value": "5x5x4 in"},
                },
            },
            {
                "id": "4",
                "input": {"xl_row": 4, "标题": "Hamilton Beach 10-Cup Food Processor"},
                "attributes": {
                    "产品类型": {"value": "绞肉切碎机"},
                    "供电方式": {"value": "插电式"},
                    "容器容量": {"value": "2.4L"},
                    "操作方式": {"value": "旋钮式"},
                    "颜色": {"value": "Black"},
                    "商品尺寸": {"value": "9x8x14 in"},
                },
            },
        ],
    }


def test_build_product_type_profile_auto_and_locked():
    state = _make_sample_state()

    prof_auto = build_product_type_profile(state)
    assert prof_auto["total_rows"] == 4
    assert "产品类型" not in prof_auto["combo_attributes"]
    assert "颜色" not in prof_auto["combo_attributes"]
    assert "商品尺寸" not in prof_auto["combo_attributes"]
    assert "供电方式" in prof_auto["combo_attributes"]
    assert len(prof_auto["top_combos"]) == 4

    prof_locked = build_product_type_profile(state, key_attributes=["供电方式", "操作方式"])
    assert prof_locked["locked_key_attributes"] == ["供电方式", "操作方式"]
    assert prof_locked["combo_attributes"] == ["供电方式", "操作方式"]

    no_pt = {"cat": "X", "attributes": [{"name": "颜色"}], "rows": state["rows"]}
    prof_without_type = build_product_type_profile(no_pt)
    assert prof_without_type["total_rows"] == 4
    assert "产品类型" not in prof_without_type["combo_attributes"]


def test_define_and_reclassify_strict_taxonomy():
    state = _make_sample_state()

    class _FakeLLM:
        def __init__(self):
            self.prompts = []

        def chat_json(self, prompt, **_kwargs):
            self.prompts.append(prompt)
            if "重新定义一套" in prompt:
                return {
                    "key_attributes": ["供电方式", "容器容量"],
                    "rationale": "按动力与容量明确区分台式电动、便携无线与手动款",
                    "types": [
                        {"name": "台式插电食物处理器", "criteria": "供电方式=插电式"},
                        {"name": "便携无线迷你切碎器", "criteria": "供电方式=USB充电 且 容器容量<=0.5L"},
                        {"name": "手动机械切菜器", "criteria": "供电方式=手动"},
                    ],
                }
            return {
                "items": [
                    {"row_id": "1", "value": "台式插电食物处理器", "basis": "供电方式=插电式, 容器容量=3.3L"},
                    {"row_id": "2", "value": "便携无线迷你切碎器", "basis": "供电方式=USB充电, 容器容量=0.25L"},
                    {"row_id": "3", "value": "自造非法分类", "basis": "不在清单中"},
                    {"row_id": "4", "value": "台式插电食物处理器", "basis": "供电方式=插电式, 容器容量=2.4L"},
                ]
            }

    llm = _FakeLLM()
    taxonomy = define_product_types_from_attrs(
        llm, state, key_attributes=["供电方式", "容器容量"], guidance="只保留三大类"
    )
    assert taxonomy["key_attributes"] == ["供电方式", "容器容量"]
    assert [t["name"] for t in taxonomy["types"]] == [
        "台式插电食物处理器",
        "便携无线迷你切碎器",
        "手动机械切菜器",
    ]
    assert "只保留三大类" in llm.prompts[0]

    classified, warnings = reclassify_product_types(llm, state, taxonomy, batch=20)
    assert classified["1"][0] == "台式插电食物处理器"
    assert classified["2"][0] == "便携无线迷你切碎器"
    assert classified["4"][0] == "台式插电食物处理器"
    assert "3" not in classified
    assert len(warnings) == 1
    assert warnings[0]["row_id"] == "3"
    assert warnings[0]["proposed_value"] == "自造非法分类"


def _build_workspace_fixture(tmp_path: Path) -> Workspace:
    cat = "Food Processors-US-202608"
    root = tmp_path / cat
    step17 = root / "17_属性标注"
    step17.mkdir(parents=True)

    draft_spec = {
        "cat": cat,
        "status": "confirmed",
        "attributes": [
            {"name": "产品类型", "hint": "形态: 单选", "dim": "结构与规格", "shape": "single_enum"},
            {"name": "供电方式", "hint": "形态: 单选", "dim": "技术方案", "shape": "single_enum"},
            {"name": "操作方式", "hint": "形态: 多选", "dim": "技术方案", "shape": "multi_enum"},
        ],
    }
    committed = commit_attr_spec(str(root), draft_spec)
    spec_committed = committed["spec"]
    rules_path = root / "food_processors.rules.json"
    rules_obj = json.loads(rules_path.read_text(encoding="utf-8-sig"))
    for d in rules_obj.get("attributes") or []:
        if d.get("name") == "产品类型":
            d.setdefault("params", {})["values"] = ["电动食物处理器", "迷你蒜泥器", "手动蔬菜切碎器", "绞肉切碎机"]
        elif d.get("name") == "供电方式":
            d.setdefault("params", {})["values"] = ["插电式", "USB充电", "手动"]
        elif d.get("name") == "操作方式":
            d.setdefault("params", {})["values"] = ["按键式", "按压式", "拉绳式", "旋钮式"]
    rules_path.write_text(json.dumps(rules_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    input_rows = [
        {"xl_row": 1, "变体ASIN": "B001", "标题": "Cuisinart Electric Food Processor"},
        {"xl_row": 2, "变体ASIN": "B002", "标题": "Mini USB Garlic Chopper"},
        {"xl_row": 3, "变体ASIN": "B003", "标题": "Manual Pull Vegetable Chopper"},
        {"xl_row": 4, "变体ASIN": "B004", "标题": "Electric Meat Chopper"},
    ]
    (step17 / "input.json").write_text(json.dumps({"rows": input_rows}, ensure_ascii=False), encoding="utf-8")

    contract = make_annotation_contract(
        spec_committed, input_rows, source_path=root / "14_流量拆分/unused.xlsx", input_mode="snapshot"
    )
    contract["completed"] = True
    deliverable = [
        {
            "xl_row": 1,
            "attributes": {
                "产品类型": "电动食物处理器", "产品类型_来源": "文本", "产品类型_依据": "Food Processor",
                "供电方式": "插电式", "供电方式_来源": "文本", "供电方式_依据": "Corded Electric",
                "操作方式": "按键式", "操作方式_来源": "文本", "操作方式_依据": "Button",
            },
        },
        {
            "xl_row": 2,
            "attributes": {
                "产品类型": "迷你蒜泥器", "产品类型_来源": "文本", "产品类型_依据": "Garlic Chopper",
                "供电方式": "USB充电", "供电方式_来源": "文本", "供电方式_依据": "USB Rechargeable",
                "操作方式": "按压式", "操作方式_来源": "文本", "操作方式_依据": "One Touch",
            },
        },
        {
            "xl_row": 3,
            "attributes": {
                "产品类型": "手动蔬菜切碎器", "产品类型_来源": "文本", "产品类型_依据": "Manual Chopper",
                "供电方式": "手动", "供电方式_来源": "文本", "供电方式_依据": "Manual",
                "操作方式": "拉绳式", "操作方式_来源": "文本", "操作方式_依据": "Pull Cord",
            },
        },
        {
            "xl_row": 4,
            "attributes": {
                "产品类型": "绞肉切碎机", "产品类型_来源": "文本", "产品类型_依据": "Meat Chopper",
                "供电方式": "插电式", "供电方式_来源": "文本", "供电方式_依据": "110V Corded",
                "操作方式": "旋钮式", "操作方式_来源": "文本", "操作方式_依据": "Dial",
            },
        },
    ]
    (step17 / "稳定性结果.json").write_text(
        json.dumps({"annotation_contract": contract, "deliverable": deliverable}, ensure_ascii=False),
        encoding="utf-8",
    )
    return Workspace(root, spec_path=root / f"{cat}-attribute-spec.json", rules_path=rules_path)


def test_start_redefine_product_type_preview_apply_export_and_retry(tmp_path):
    ws = _build_workspace_fixture(tmp_path)
    summary0 = ws.summary()
    ver0 = summary0["version"]

    class _FakeFactoryLLM:
        def chat_json(self, prompt, **_kwargs):
            if "重新定义一套" in prompt:
                return {
                    "key_attributes": ["供电方式"],
                    "rationale": "以动力源区分三大产品形态",
                    "types": [
                        {"name": "台式插电食物处理器", "criteria": "供电方式=插电式"},
                        {"name": "便携无线迷你切碎器", "criteria": "供电方式=USB充电"},
                        {"name": "手动机械切菜器", "criteria": "供电方式=手动"},
                    ],
                }
            return {
                "items": [
                    {"row_id": "1", "value": "台式插电食物处理器", "basis": "供电方式=插电式"},
                    {"row_id": "2", "value": "便携无线迷你切碎器", "basis": "供电方式=USB充电"},
                    {"row_id": "3", "value": "手动机械切菜器", "basis": "供电方式=手动"},
                    {"row_id": "4", "value": "台式插电食物处理器", "basis": "供电方式=插电式"},
                ]
            }

    fake_llm = _FakeFactoryLLM()
    res = s18_api.start_redefine_product_type(
        ws,
        {"expected_version": ver0, "key_attributes": ["供电方式"], "guidance": "按动力区分"},
        {"CAT": ws.cat, "DATA_ROOT": str(tmp_path)},
        client_factory=lambda _cfg: fake_llm,
    )
    assert res["ok"] is True
    job_id = res["job_id"]

    deadline = time.time() + 10
    status_obj = None
    while time.time() < deadline:
        st = s18_api.job_status(ws, job_id)
        if st["status"] in ("done", "failed", "cancelled"):
            status_obj = st
            break
        time.sleep(0.05)
    assert status_obj is not None and status_obj["status"] == "done"

    page = s18_api.preview_page(ws, job_id, page=0)
    tax = page["result"]["taxonomy"]
    assert tax["key_attributes"] == ["供电方式"]
    assert {t["name"]: t["count"] for t in tax["types"]} == {
        "台式插电食物处理器": 2,
        "便携无线迷你切碎器": 1,
        "手动机械切菜器": 1,
    }
    assert page["total"] == 4

    proposal_id = status_obj["result"]["id"]
    applied = ws.apply(proposal_id, ver0)
    pt_vals = {r["id"]: r["attributes"]["产品类型"] for r in applied["rows"]}
    assert pt_vals["1"]["value"] == "台式插电食物处理器"
    assert pt_vals["1"]["source"] == "关键属性归纳"
    assert pt_vals["4"]["value"] == "台式插电食物处理器"
    pt_def = next(d for d in applied["definitions"]["attributes"] if d["name"] == "产品类型")
    assert pt_def["params"]["values"] == ["台式插电食物处理器", "便携无线迷你切碎器", "手动机械切菜器"]

    exported = ws.export(applied["version"])
    xlsx_path = ws.root / "18_标准化" / exported["filename"]
    assert xlsx_path.is_file()
    wb = openpyxl.load_workbook(xlsx_path, read_only=True)
    ws_sheet = wb["属性标注"]
    rows_xl = list(ws_sheet.iter_rows(values_only=True))
    pt_col = rows_xl[0].index("产品类型")
    assert [r[pt_col] for r in rows_xl[1:]] == [
        "台式插电食物处理器",
        "便携无线迷你切碎器",
        "手动机械切菜器",
        "台式插电食物处理器",
    ]
    wb.close()

    # retry_job 也应能按同一请求参数重跑（此处使用真实 Config/client_factory 前只验证分派逻辑，mock start_redefine_product_type）
    called = {}
    orig_start = s18_api.start_redefine_product_type
    def _fake_retry_start(w, req, cfg):
        called["args"] = (w, req, cfg)
        return {"ok": True}

    try:
        s18_api.start_redefine_product_type = _fake_retry_start
        ret = s18_api.retry_job(ws, job_id, applied["version"], {"CAT": ws.cat})
        assert ret == {"ok": True}
        assert called["args"][1]["key_attributes"] == ["供电方式"]
        assert called["args"][1]["guidance"] == "按动力区分"
        assert called["args"][1]["expected_version"] == applied["version"]
    finally:
        s18_api.start_redefine_product_type = orig_start
