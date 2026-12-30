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
    compile_standardization_plan,
    generate_standardization_plan,
    scan_standardization_candidates,
)
from tools.attr_stability.step18_workspace import Workspace  # noqa: E402
import webui.step18_api as s18_api  # noqa: E402


def _build_fixture(tmp_path: Path, legacy=True) -> Workspace:
    cat = "Automatic Cat Feeders-US-202610"
    root = tmp_path / cat
    step17 = root / "17_属性标注"
    step17.mkdir(parents=True)

    draft_spec = {
        "cat": cat,
        "status": "confirmed",
        "attributes": [
            {"name": "产品类型", "hint": "形态: 单选", "dim": "结构与规格", "shape": "single_enum"},
            {"name": "是否带摄像头", "hint": "形态: 是否", "dim": "核心功能", "shape": "bool"},
            {"name": "食碗材质", "hint": "形态: 单选", "dim": "材料材质", "shape": "single_enum"},
            {"name": "供电方式", "hint": "形态: 多选", "dim": "技术方案", "shape": "multi_enum"},
            {"name": "单值属性", "hint": "形态: 单选", "dim": "结构与规格", "shape": "single_enum"},
        ],
    }
    if not legacy:
        draft_spec["attributes"].pop(0)
    committed = commit_attr_spec(str(root), draft_spec)
    rules_path = root / "automatic_cat_feeders.rules.json"
    input_rows = [
        {"xl_row": 1, "变体ASIN": "B001", "标题": "WiFi Cat Feeder with Camera"},
        {"xl_row": 2, "变体ASIN": "B002", "标题": "Button Cat Feeder Stainless Bowl"},
        {"xl_row": 3, "变体ASIN": "B003", "标题": "Gravity Cat Feeder PP Plastic"},
    ]
    (step17 / "input.json").write_text(json.dumps({"rows": input_rows}, ensure_ascii=False), encoding="utf-8")
    contract = make_annotation_contract(
        committed["spec"], input_rows, source_path=root / "14_流量拆分/unused.xlsx", input_mode="snapshot"
    )
    contract["completed"] = True
    deliverable = [
        {
            "xl_row": 1,
            "attributes": {
                "产品类型": "干粮喂食器", "产品类型_来源": "文本", "产品类型_依据": "Cat Feeder",
                "是否带摄像头": "是", "是否带摄像头_来源": "文本", "是否带摄像头_依据": "Camera",
                "食碗材质": "不锈钢", "食碗材质_来源": "文本", "食碗材质_依据": "Stainless",
                "供电方式": "Type-C", "供电方式_来源": "文本", "供电方式_依据": "Type-C",
                "单值属性": "固定值", "单值属性_来源": "文本", "单值属性_依据": "x",
            },
        },
        {
            "xl_row": 2,
            "attributes": {
                "产品类型": "摄像头喂食器", "产品类型_来源": "文本", "产品类型_依据": "误标",
                "是否带摄像头": "否", "是否带摄像头_来源": "文本", "是否带摄像头_依据": "No camera",
                "食碗材质": "ABS塑料", "食碗材质_来源": "文本", "食碗材质_依据": "ABS",
                "供电方式": "电源适配器", "供电方式_来源": "文本", "供电方式_依据": "Adapter",
                "单值属性": "固定值", "单值属性_来源": "文本", "单值属性_依据": "x",
            },
        },
        {
            "xl_row": 3,
            "attributes": {
                "产品类型": "重力喂食器", "产品类型_来源": "文本", "产品类型_依据": "Gravity",
                "是否带摄像头": "未明确", "是否带摄像头_来源": "", "是否带摄像头_依据": "",
                "食碗材质": "PP塑料", "食碗材质_来源": "文本", "食碗材质_依据": "PP",
                "供电方式": "无需电源", "供电方式_来源": "文本", "供电方式_依据": "Gravity",
                "单值属性": "未明确", "单值属性_来源": "", "单值属性_依据": "",
            },
        },
    ]
    if not legacy:
        for row in deliverable:
            for key in ("产品类型", "产品类型_来源", "产品类型_依据"):
                del row["attributes"][key]
    (step17 / "稳定性结果.json").write_text(
        json.dumps({"annotation_contract": contract, "deliverable": deliverable}, ensure_ascii=False),
        encoding="utf-8",
    )
    return Workspace(root, spec_path=root / f"{cat}-attribute-spec.json", rules_path=rules_path)


def _wait_job(ws: Workspace, job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = s18_api.job_status(ws, job_id)
        if st["status"] in ("done", "failed", "cancelled"):
            return st
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} timed out")


@pytest.mark.parametrize("legacy", [True, False])
def test_std_plan_scan_generate_edit_apply_and_hierarchy(tmp_path, legacy):
    ws = _build_fixture(tmp_path, legacy)
    state0 = ws.open()

    # 1. 扫描过滤：纯布尔列与单值列被自动跳过，产品类型不进待清洗表
    scanned = scan_standardization_candidates(state0)
    clean_names = {c["attribute"] for c in scanned["clean"]}
    cand_names = {c["attribute"] for c in scanned["candidates"]}
    assert "是否带摄像头" in clean_names
    assert "单值属性" in clean_names
    assert cand_names == {"食碗材质", "供电方式"}

    class _FakeLLM:
        def __init__(self):
            self.calls = 0

        def chat_json(self, prompt, **_kwargs):
            self.calls += 1
            if "审查规则" in prompt:
                return {
                    "items": [
                        {
                            "attribute": "食碗材质",
                            "status": "needs_fix",
                            "dirty_summary": "ABS塑料(1)、PP塑料(1)、不锈钢(1)",
                            "proposal": "ABS塑料/PP塑料统一为塑料；保留不锈钢",
                            "mapping": {"ABS塑料": "塑料", "PP塑料": "塑料"},
                        },
                        {
                            "attribute": "供电方式",
                            "status": "needs_fix",
                            "dirty_summary": "Type-C(1)、电源适配器(1)、无需电源(1)",
                            "proposal": "Type-C归入电源适配器",
                            "mapping": {"Type-C": "电源适配器"},
                        },
                    ]
                }
            if "待复核标题" in prompt:
                return {"exceptions": []}
            if "重新定义一套" in prompt:
                return {"types": [
                    {"name": "摄像头智能喂食器", "parent_type": "智能喂食器", "role": "观察监测",
                     "requirements": [{"fact": "有摄像头", "attributes": ["是否带摄像头"]}]},
                    {"name": "按键定时干粮喂食器", "parent_type": "干粮自动喂食器", "role": "基础运行",
                     "requirements": [{"fact": "无摄像头", "attributes": ["是否带摄像头"]},
                                      {"fact": "插电运行", "attributes": ["供电方式"]}]},
                    {"name": "重力自流喂食器", "parent_type": "重力喂食器", "role": "专用工作原理",
                     "requirements": [{"fact": "重力供给", "attributes": ["供电方式"]}]},
                ], "rationale": "按主用途及实际工作方式归类"}
            if "待编译事实" in prompt:
                facts = json.loads(prompt.split("待编译事实\n", 1)[1].splitlines()[0])
                observed = {"有摄像头": "是", "无摄像头": "否", "插电运行": "插电供电", "重力供给": "无需电源"}
                return {"signals": [{"fact": f["id"], "attr": f["attributes"][0],
                                     "values": [observed[f["fact"]]]} for f in facts]}
            if "编译规则" in prompt:
                return {"mappings": {"供电方式": {"Type-C": "插电供电", "电源适配器": "插电供电"}}}
            pytest.fail("未预期的步骤 18 模型调用")

    llm = _FakeLLM()
    ver0 = state0["version"]

    # 2. 生成标准值建议表任务并落盘
    r1 = s18_api.start_std_plan(
        ws, {"expected_version": ver0}, {"CAT": ws.cat, "DATA_ROOT": str(tmp_path)}, client_factory=lambda _c: llm
    )
    st1 = _wait_job(ws, r1["job_id"])
    assert st1["status"] == "done"
    assert st1["result"]["needs_fix_count"] == 2
    plan = s18_api.load_std_plan(ws)
    assert plan is not None and not plan["stale"]
    assert len(plan["items"]) == 2

    # 3. 人工仅修改「供电方式」的方案文本，「食碗材质」保持默认（0 LLM 编译）
    edited_items = []
    for it in plan["items"]:
        cp = dict(it)
        if cp["attribute"] == "供电方式":
            cp["proposal"] = "Type-C和电源适配器统一改为插电供电"
            cp["edited"] = True
        edited_items.append(cp)

    r2 = s18_api.start_apply_std_plan(
        ws,
        {"expected_version": ver0, "items": edited_items},
        {"CAT": ws.cat, "DATA_ROOT": str(tmp_path)},
        client_factory=lambda _c: llm,
    )
    st2 = _wait_job(ws, r2["job_id"])
    assert st2["status"] == "done"
    applied1 = ws.apply(st2["result"]["id"], ver0)
    by_id = {r["id"]: r["attributes"] for r in applied1["rows"]}
    assert by_id["2"]["食碗材质"]["value"] == "塑料"
    assert by_id["3"]["食碗材质"]["value"] == "塑料"
    assert by_id["1"]["供电方式"]["value"] == "插电供电"
    assert by_id["2"]["供电方式"]["value"] == "插电供电"

    # 4. 全属性归纳二级产品类型（大类 + 细分）并生成纠偏对比报告
    ver1 = applied1["version"]
    r3 = s18_api.start_redefine_product_type(
        ws,
        {"expected_version": ver1, "hierarchy": True},
        {"CAT": ws.cat, "DATA_ROOT": str(tmp_path)},
        client_factory=lambda _c: llm,
    )
    st3 = _wait_job(ws, r3["job_id"])
    assert st3["status"] == "done"
    corr = st3["result"]["correction_report"]
    assert corr["has_hierarchy"] is True
    assert corr["changed_rows"] == 3
    if legacy:
        assert any(s["row_id"] == "2" and s["before"] == "摄像头喂食器" and s["after_subtype"] == "按键定时干粮喂食器"
                   for s in corr["sample_corrections"])
    else:
        assert not {"产品类型", "产品细分类型"} & {a["name"] for a in ws.open()["attributes"]}

    applied2 = ws.apply(st3["result"]["id"], ver1)
    by_id2 = {r["id"]: r["attributes"] for r in applied2["rows"]}
    assert by_id2["1"]["产品类型"]["value"] == "智能喂食器"
    assert by_id2["1"]["产品细分类型"]["value"] == "摄像头智能喂食器"
    assert by_id2["2"]["产品类型"]["value"] == "干粮自动喂食器"
    assert by_id2["2"]["产品细分类型"]["value"] == "按键定时干粮喂食器"

    # 5. 导出交付表验证两列均落盘
    exp = ws.export(applied2["version"])
    wb = openpyxl.load_workbook(ws.root / "18_标准化" / exp["filename"], read_only=True)
    rows_xl = list(wb["属性标注"].iter_rows(values_only=True))
    wb.close()
    hdr = list(rows_xl[0])
    assert hdr.count("产品类型") == hdr.count("产品细分类型") == 1
    assert rows_xl[1][hdr.index("产品类型")] == "智能喂食器"
    assert rows_xl[1][hdr.index("产品细分类型")] == "摄像头智能喂食器"


def test_std_plan_sends_all_values_beyond_40_and_allows_clearing_dirty_to_unknown():
    """高基数属性(>40个唯一值)必须全量传给大模型不截断，且允许将错位脏值(如 1g精度)清洗为 未明确。"""
    vals = [f"{i}g" for i in range(1, 50)] + ["1g精度", "约6g"]
    state = {
        "cat": "TestCat",
        "attributes": [{"name": "单份出粮重量", "dim": "结构与规格", "shape": "numeric", "unit": "g"}],
        "rows": [
            {"id": str(idx), "attributes": {"单份出粮重量": {"value": v}}}
            for idx, v in enumerate(vals, 1)
        ],
    }
    seen_prompts = []

    class _MockLLM:
        def chat_json(self, prompt, **_kw):
            seen_prompts.append(prompt)
            return {
                "items": [{
                    "attribute": "单份出粮重量",
                    "status": "needs_fix",
                    "dirty_summary": "1g精度(1)、约6g(1)",
                    "proposal": "统一为纯克数；非重量错位值归为未明确",
                    "mapping": {"1g精度": "未明确", "约6g": "6g"},
                }]
            }

    plan = generate_standardization_plan(_MockLLM(), state)
    assert len(seen_prompts) == 1
    assert "1g精度" in seen_prompts[0] and "约6g" in seen_prompts[0]
    item = plan["items"][0]
    assert item["mapping"]["1g精度"] == "未明确"
    assert item["mapping"]["约6g"] == "6g"

    # 零 LLM 复用 preset mapping 时也必须保留 -> 未明确 的清洗映射
    mappings, _ = compile_standardization_plan(None, state, plan["items"])
    assert mappings["单份出粮重量"]["1g精度"] == "未明确"
    assert mappings["单份出粮重量"]["约6g"] == "6g"

