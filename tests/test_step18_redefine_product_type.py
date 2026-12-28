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


class _TypeModel:
    def __init__(self):
        self.prompts = []
        self.types = [
            {"name": "手动切碎器", "parent_type": "切碎器", "criteria": "供电方式=手动"},
            {"name": "电动切碎器", "parent_type": "切碎器", "criteria": "供电方式=插电式或USB充电"},
        ]
        self.failure = ""

    def chat_json(self, prompt, **kwargs):
        assert kwargs["temperature"] == 0
        self.prompts.append(prompt)
        if "重新定义一套" in prompt:
            return {"key_attributes": ["供电方式"], "types": self.types}
        if self.failure == "error":
            raise ValueError("模拟归类失败")
        first, second = sorted(t["name"] for t in self.types)
        return {"items": [
            {"row_id": str(i), "value": first if i == 3 else second, "basis": "按供电方式"}
            for i in range(1, 5) if not (self.failure == "missing" and i == 4)
        ]}


def test_cross_category_prompts_are_ordered_and_ignore_previous_classification():
    state = _make_sample_state()
    state["cat"] = "Desk Lamps-US"
    state["attributes"] = [{"name": n} for n in ("供电方式", "颜色", "品牌", "产品类型", "产品细分类型")]
    for i, row in enumerate(state["rows"]):
        row["input"]["标题"] = f"Desk lamp {i}"
        row["attributes"] = {k: {"value": v} for k, v in {
            "供电方式": "插电" if i == 2 else "电池", "颜色": "暖白", "品牌": "示例品牌",
            "产品类型": "旧一级占位", "产品细分类型": "旧二级占位",
        }.items()}
    llm = _TypeModel()
    llm.types = [
        {"priority": 7, "name": "电池灯", "parent_type": "移动灯", "criteria": "供电方式=电池"},
        {"priority": 7, "name": "插电灯", "parent_type": "台灯", "criteria": "供电方式=插电"},
    ]
    for _ in range(2):
        taxonomy = define_product_types_from_attrs(llm, state)
        assert [(t["priority"], t["name"]) for t in taxonomy["types"]] == [(1, "插电灯"), (2, "电池灯")]
        reclassify_product_types(llm, state, taxonomy)
        state["rows"].reverse()
        state["attributes"].reverse()
        for row in state["rows"]:
            row["attributes"] = dict(reversed(row["attributes"].items()))
        llm.types.reverse()
    definition, assignment = llm.prompts[:2]
    assert llm.prompts[2:] == [definition, assignment]
    assert "旧一级占位" not in definition + assignment and "旧二级占位" not in definition + assignment
    assert "核心用途" in definition and "独立配件" in definition and "不为凑数量" in definition
    assert "P1 大类=台灯，细分=插电灯" in assignment and "缺失不代表否定" in assignment
    assert build_product_type_profile(state)["combo_attributes"] == ["供电方式"]


def test_subtype_has_one_parent_and_one_boundary():
    llm = _TypeModel()
    first = llm.types[0]
    llm.types = [first, dict(first)]
    assert len(define_product_types_from_attrs(llm, _make_sample_state())["types"]) == 1
    for change in ({"parent_type": "其他大类"}, {"criteria": "供电方式=插电式"}):
        llm.types = [first, {**first, **change}]
        with pytest.raises(ValueError, match="手动切碎器"):
            define_product_types_from_attrs(llm, _make_sample_state())


def _classify(ws, llm, guidance=""):
    start = s18_api.start_redefine_product_type(
        ws, {"expected_version": ws.open()["version"], "hierarchy": True, "guidance": guidance},
        {"CAT": ws.cat, "DATA_ROOT": str(ws.root.parent)}, client_factory=lambda cfg: llm,
    )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = s18_api.job_status(ws, start["job_id"])
        if job["status"] not in ("pending", "running"):
            return job
        time.sleep(0.02)
    pytest.fail("分类预览超时")


def test_reuse_complete_classification_but_rebuild_preview_for_current_version(tmp_path):
    ws, llm = _build_workspace_fixture(tmp_path), _TypeModel()
    first = _classify(ws, llm)["result"]
    second = _classify(ws, llm)["result"]
    assert len(llm.prompts) == 2
    assert second["id"] != first["id"] and second["patches"] == first["patches"]
    applied = ws.apply(second["id"], second["base_version"])
    third = _classify(ws, llm)["result"]
    assert len(llm.prompts) == 2
    assert third["id"] not in (first["id"], second["id"])
    assert third["base_version"] == applied["version"] and not third["patches"]
    assert third["taxonomy"] == first["taxonomy"]
    assert _classify(ws, llm, "优先按动力归类")["status"] == "done"
    assert len(llm.prompts) == 4
    from webui.step18_dsh_chat import apply_cell_edit
    apply_cell_edit(ws, "1", "供电方式", "手动", applied["version"])
    assert _classify(ws, llm)["status"] == "done"
    assert len(llm.prompts) == 6


def test_concurrent_identical_requests_share_classification_not_proposals(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    ws, llm = _build_workspace_fixture(tmp_path), _TypeModel()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _classify(ws, llm), range(2)))
    assert all(job["status"] == "done" for job in results)
    assert len(llm.prompts) == 2
    assert results[0]["result"]["id"] != results[1]["result"]["id"]
    assert results[0]["result"]["patches"] == results[1]["result"]["patches"]


@pytest.mark.parametrize("failure", ["error", "missing"])
def test_failed_or_incomplete_classification_is_retried(tmp_path, failure):
    ws, llm = _build_workspace_fixture(tmp_path), _TypeModel()
    llm.failure = failure
    first = _classify(ws, llm)
    if failure == "error":
        assert first["status"] == "failed"
    else:
        assert first["result"]["warnings"][0]["row_id"] == "4"
    llm.failure = ""
    retry = _classify(ws, llm)
    assert retry["status"] == "done" and not retry["result"]["warnings"]
    assert len(llm.prompts) == 4


def test_define_product_types_auto_condenses_when_exceeding_limit():
    """初始归纳超过15个细分类型时，应自动触发二次收敛合并并控制在上限内。"""
    state = _make_sample_state()

    class _VerboseLLM:
        def __init__(self):
            self.prompts = []

        def chat_json(self, prompt, **_kwargs):
            self.prompts.append(prompt)
            if len(self.prompts) == 1:
                return {
                    "key_attributes": ["供电方式", "操作方式"],
                    "rationale": "初始拆分过细",
                    "types": [
                        {"priority": i, "name": f"细分款{i}", "parent_type": "食物处理器", "criteria": f"条件{i}"}
                        for i in range(1, 17)
                    ],
                }
            return {
                "rationale": "按供电方式收敛为3类",
                "types": [
                    {"priority": 1, "name": "插电食物处理器", "parent_type": "食物处理器", "criteria": "供电方式=插电式"},
                    {"priority": 2, "name": "无线充电食物处理器", "parent_type": "食物处理器", "criteria": "供电方式=USB充电"},
                    {"priority": 3, "name": "手动食物处理器", "parent_type": "食物处理器", "criteria": "供电方式=手动"},
                ],
            }

    llm = _VerboseLLM()
    taxonomy = define_product_types_from_attrs(llm, state)
    assert len(llm.prompts) == 2
    assert "收敛合并到 15 个以内" in llm.prompts[1]
    assert len(taxonomy["types"]) == 3
    assert taxonomy["rationale"] == "按供电方式收敛为3类"


def test_redefine_product_type_prunes_zero_sample_subtypes(tmp_path):
    """逐行分类后应自动剔除 0 样本细分类型、重排 priority，且全未明确时不清空分类清单。"""
    from tools.attr_stability.step18_model import prune_zero_sample_subtypes

    ws = _build_workspace_fixture(tmp_path)
    llm = _TypeModel()
    llm.types = [
        {"priority": 1, "name": "手动切碎器", "parent_type": "切碎器", "criteria": "供电方式=手动"},
        {"priority": 2, "name": "无人命中的配件", "parent_type": "配件", "criteria": "主体为独立配件"},
        {"priority": 3, "name": "插电切碎器", "parent_type": "切碎器", "criteria": "供电方式=插电式"},
    ]
    # _TypeModel 只会把行 3 分给 types[0]，其余行分给 types[1]；改为只命中 types[0] 与 types[2]
    orig_chat = llm.chat_json

    def _chat(prompt, **kwargs):
        if "重新定义一套" in prompt:
            return orig_chat(prompt, **kwargs)
        return {
            "items": [
                {"row_id": "1", "value": "插电切碎器", "basis": "供电方式=插电式"},
                {"row_id": "2", "value": "插电切碎器", "basis": "供电方式=插电式"},
                {"row_id": "3", "value": "手动切碎器", "basis": "供电方式=手动"},
                {"row_id": "4", "value": "插电切碎器", "basis": "供电方式=插电式"},
            ]
        }

    llm.chat_json = _chat
    res = _classify(ws, llm)
    assert res["status"] == "done"
    tax_types = res["result"]["taxonomy"]["types"]
    assert [(t["priority"], t["name"], t["count"]) for t in tax_types] == [
        (1, "手动切碎器", 1),
        (2, "插电切碎器", 3),
    ]
    # 缓存复用也返回裁剪后的 2 类
    res2 = _classify(ws, llm)
    assert res2["status"] == "done" and res2["result"]["classification_reused"] is True
    assert [t["name"] for t in res2["result"]["taxonomy"]["types"]] == ["手动切碎器", "插电切碎器"]

    # 边界：全部行均未明确时，不返回空 types
    all_unknown = prune_zero_sample_subtypes(
        {"types": llm.types, "has_hierarchy": True},
        {"1": ("未明确", "无证据")},
    )
    assert len(all_unknown["types"]) == 3


