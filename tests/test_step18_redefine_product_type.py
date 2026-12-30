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


def _rule(name, *facts, parent=None, role="基础运行"):
    return {"name": name, "parent_type": parent or name, "role": role,
            "requirements": [{"fact": fact, "attributes": ["供电方式"]} for fact in facts]}


class _TypeModel:
    """模拟模型的三项语义判断。逐行归类、优先级、样本数和证据均由正式实现计算。"""

    def __init__(self, types=None, conditions=None):
        self.prompts = []
        self.types = types or [
            _rule("手动切碎器", "手动机构", parent="切碎器"),
            _rule("电动切碎器", "电力驱动", parent="切碎器"),
        ]
        self.conditions = conditions or {
            "手动机构": [{"attr": "供电方式", "values": ["手动"]}],
            "电力驱动": [{"attr": "供电方式", "values": ["插电式", "USB充电"]}],
        }
        self.subjects = {}
        self.failure = ""

    def chat_json(self, prompt, **kwargs):
        assert kwargs["temperature"] == 0
        self.prompts.append(prompt)
        if "待复核标题" in prompt:
            part = json.loads(prompt.split("待复核标题\n", 1)[1].splitlines()[0])
            return {"exceptions": [{"id": i, **self.subjects[title]}
                                   for i, title in part.items() if title in self.subjects]}
        if "待编译事实" in prompt:
            if self.failure == "error":
                raise ValueError("模拟模型不可用")
            if self.failure == "invalid":
                return {"signals": "模型返回了残缺结果"}
            facts = json.loads(prompt.split("待编译事实\n", 1)[1].splitlines()[0])
            return {"signals": [{"fact": entry["id"], **condition} for entry in facts
                                for condition in self.conditions.get(entry["fact"], [])]}
        if "重新定义一套" in prompt:
            return {"types": self.types, "rationale": "按可核实的工作方式归类。"}
        pytest.fail("规则方案不应请求模型逐行猜测标签")


def _power_model():
    return _TypeModel(
        types=[
            _rule("台式插电食物处理器", "插电驱动"),
            _rule("便携无线迷你切碎器", "可充电"),
            _rule("手动机械切菜器", "手动机构"),
        ],
        conditions={
            "插电驱动": [{"attr": "供电方式", "values": ["插电式"]}],
            "可充电": [{"attr": "供电方式", "values": ["USB充电"]}],
            "手动机构": [{"attr": "供电方式", "values": ["手动"]}],
        },
    )


def test_define_and_reclassify_strict_taxonomy():
    state, llm = _make_sample_state(), _power_model()
    taxonomy = define_product_types_from_attrs(
        llm, state, key_attributes=["供电方式", "容器容量"], guidance="只保留三大类"
    )
    assert taxonomy["key_attributes"] == ["供电方式", "容器容量"]
    assert [t["name"] for t in taxonomy["types"]] == [
        "台式插电食物处理器", "便携无线迷你切碎器", "手动机械切菜器",
    ]
    assert any("只保留三大类" in prompt for prompt in llm.prompts)
    classified, warnings = reclassify_product_types(None, state, taxonomy)
    assert not warnings
    assert {rid: pair[0] for rid, pair in classified.items()} == {
        "1": "台式插电食物处理器", "2": "便携无线迷你切碎器", "3": "手动机械切菜器", "4": "台式插电食物处理器",
    }
    for row in state["rows"]:
        assert row["attributes"]["供电方式"]["value"] in classified[row["id"]][1]


def test_legacy_text_rules_keep_invalid_and_missing_model_rows_out_of_results():
    state = _make_sample_state()
    taxonomy = {"types": [{"name": "插电型", "criteria": "供电方式=插电式"}]}

    class LegacyClassifier:
        def chat_json(self, prompt, **kwargs):
            return {"items": [
                {"row_id": "1", "value": "插电型", "basis": "供电方式=插电式"},
                {"row_id": "2", "value": "自造非法分类", "basis": "不在清单中"},
                {"row_id": "4", "value": "插电型", "basis": "供电方式=插电式"},
            ]}

    classified, warnings = reclassify_product_types(LegacyClassifier(), state, taxonomy)
    assert set(classified) == {"1", "4"}
    problems = {item["row_id"]: item for item in warnings}
    assert set(problems) == {"2", "3"}
    assert problems["2"]["proposed_value"] == "自造非法分类"
    assert "未返回" in problems["3"]["reason"]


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

    fake_llm = _power_model()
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
    llm = _TypeModel(
        types=[_rule("电池灯", "电池", parent="移动灯"), _rule("插电灯", "插电", parent="台灯")],
        conditions={v: [{"attr": "供电方式", "values": [v]}] for v in ("插电", "电池")},
    )
    for _ in range(2):
        taxonomy = define_product_types_from_attrs(llm, state)
        order = [(t["priority"], t["name"]) for t in taxonomy["types"]]
        assert order == [(1, "电池灯"), (2, "插电灯")]
        classified, warnings = reclassify_product_types(None, state, taxonomy)
        assert not warnings and classified["3"][0] == "插电灯"
        assert all(classified[k][0] == "电池灯" for k in ("1", "2", "4"))
        state["rows"].reverse()
        state["attributes"].reverse()
        for row in state["rows"]:
            row["attributes"] = dict(reversed(row["attributes"].items()))
    assert len(llm.prompts) == 6 and llm.prompts[:3] == llm.prompts[3:]
    for prompt in llm.prompts:
        assert "旧一级占位" not in prompt and "旧二级占位" not in prompt
    assert "暖白" in llm.prompts[1] and "示例品牌" in llm.prompts[1]
    assert build_product_type_profile(state)["combo_attributes"] == ["供电方式"]


def test_same_role_preserves_plan_specificity_and_detects_cooccurrence_and_skips_empty_cols():
    from tools.attr_stability.product_type_rules import _cooccurrence_hints

    # 同 role 内：更高特异性的“感应模式”（命中更多多模式商品）不得被“定时模式”因总命中数更小而抢占。
    rows = []
    for i in range(1, 11):
        mode = "感应+定时多模式" if i <= 6 else ("定时供水" if i <= 8 else "连续循环")
        sep = "是" if i <= 5 else "否"
        no_filter = "是" if i <= 5 else "否"
        rows.append({
            "id": str(i),
            "input": {"标题": f"Device {i}"},
            "attributes": {
                "运行模式": {"value": mode},
                "分离水路": {"value": sep},
                "免耗材": {"value": no_filter},
                "空列": {"value": "未明确"},
                "容量": {"value": f"{i}L"},
            },
        })
    state = {
        "cat": "Water Units",
        "attributes": [
            {"name": "运行模式", "shape": "single_enum"},
            {"name": "分离水路", "shape": "bool"},
            {"name": "免耗材", "shape": "bool"},
            {"name": "空列", "shape": "single_enum"},
            {"name": "容量", "shape": "numeric"},
        ],
        "rows": rows,
    }
    hints = _cooccurrence_hints(rows, state["attributes"])
    assert any("分离水路=是(5)" in h and "免耗材=是(5)" in h for h in hints)
    assert all("容量=" not in h for h in hints)

    llm = _TypeModel(
        types=[
            {"name": "感应型", "parent_type": "主机", "role": "操控方式",
             "requirements": [{"fact": "含感应模式", "attributes": ["运行模式"]}]},
            {"name": "定时型", "parent_type": "主机", "role": "操控方式",
             "requirements": [{"fact": "含定时模式", "attributes": ["运行模式"]}]},
            {"name": "基础型", "parent_type": "主机", "role": "基础运行",
             "requirements": [{"fact": "连续循环", "attributes": ["运行模式"]}]},
        ],
        conditions={
            "含感应模式": [{"attr": "运行模式", "values": ["感应+定时多模式"]}],
            "含定时模式": [{"attr": "运行模式", "values": ["感应+定时多模式", "定时供水"]}],
            "连续循环": [{"attr": "运行模式", "values": ["连续循环"]}],
        },
    )
    tax = define_product_types_from_attrs(llm, state)
    assert [t["name"] for t in tax["types"]] == ["感应型", "定时型", "基础型"]
    plan_prompt = next(p for p in llm.prompts if "重新定义一套" in p)
    assert "高共现同源特征" in plan_prompt
    assert "空列" not in plan_prompt.split("\n完整观测\n", 1)[1]
    classified, warnings = reclassify_product_types(None, state, tax)
    assert not warnings
    assert all(classified[str(i)][0] == "感应型" for i in range(1, 7))
    assert all(classified[str(i)][0] == "定时型" for i in (7, 8))
    assert all(classified[str(i)][0] == "基础型" for i in (9, 10))


def test_cross_batch_compile_tolerates_empty_values_and_preserves_core_axis_order(monkeypatch):
    from tools.attr_stability import product_type_rules

    # 模拟多包编译（每列一包），模型对当前包无匹配值的字段返回 values=[] 不应中断任务；
    # 同时验证核心角色内保留模型按类目主轴排出的顺序（如 专用工作原理 在 专用介质 之前），基础运行仍兜底在最后。
    batches = product_type_rules._catalog_batches
    monkeypatch.setattr(product_type_rules, "_catalog_batches", lambda candidates: batches(candidates, budget=120))

    state = {
        "cat": "Dehumidifiers",
        "attributes": [
            {"name": "除湿方式", "shape": "single_enum"},
            {"name": "吸湿材料", "shape": "single_enum"},
            {"name": "供电方式", "shape": "single_enum"},
            {"name": "超高基数尺寸", "shape": "raw_size"},
        ],
        "rows": [
            {"id": str(i), "input": {"标题": f"Unit {i}"}, "attributes": {
                "除湿方式": {"value": "压缩机式" if i <= 40 else "氯化钙吸湿"},
                "吸湿材料": {"value": "未明确" if i <= 40 else "氯化钙"},
                "供电方式": {"value": "插电式" if i <= 40 else "无需供电"},
                "超高基数尺寸": {"value": f"{i}x{i}cm"},
            }} for i in range(1, 75)
        ],
    }

    class _CrossBatchModel(_TypeModel):
        def chat_json(self, prompt, **kwargs):
            if "待编译事实" in prompt:
                facts = json.loads(prompt.split("待编译事实\n", 1)[1].splitlines()[0])
                packet = json.loads(prompt.split("本包实测值\n", 1)[1].splitlines()[0])
                in_pkg = {c["name"] for c in packet}
                # 确认传入本包的每个 fact 仅列出本包存在的属性
                for f in facts:
                    assert set(f["attributes"]).issubset(in_pkg)
                sigs = []
                for f in facts:
                    for attr in f["attributes"]:
                        if f["fact"] == "压缩机" and attr == "除湿方式":
                            sigs.append({"fact": f["id"], "attr": attr, "values": ["压缩机式"], "terms": []})
                        elif f["fact"] == "被动吸湿" and attr == "吸湿材料":
                            sigs.append({"fact": f["id"], "attr": attr, "values": ["氯化钙"], "terms": []})
                        elif f["fact"] == "被动吸湿" and attr == "除湿方式":
                            sigs.append({"fact": f["id"], "attr": attr, "values": [], "terms": []})
                        elif f["fact"] == "插电基础" and attr == "供电方式":
                            sigs.append({"fact": f["id"], "attr": attr, "values": ["插电式"], "terms": []})
                return {"signals": sigs}
            return super().chat_json(prompt, **kwargs)

    llm = _CrossBatchModel(types=[
        {"name": "普通插电型", "parent_type": "除湿机", "role": "基础运行",
         "requirements": [{"fact": "插电基础", "attributes": ["供电方式"]}]},
        {"name": "压缩机除湿机", "parent_type": "除湿机", "role": "专用工作原理",
         "requirements": [{"fact": "压缩机", "attributes": ["除湿方式"]}]},
        {"name": "吸湿盒", "parent_type": "除湿机", "role": "专用介质",
         "requirements": [{"fact": "被动吸湿", "attributes": ["除湿方式", "吸湿材料"]}]},
    ])
    tax = define_product_types_from_attrs(llm, state)
    assert [t["name"] for t in tax["types"]] == ["压缩机除湿机", "吸湿盒", "普通插电型"]
    # 确认 74 个不同尺寸在 _plan 中被摘要压缩，未原样全量塞入
    plan_prompts = [p for p in llm.prompts if "重新定义一套" in p]
    assert any("其余" in p and "高基数取值已省略" in p for p in plan_prompts)
    # 确认 74 条标题跨并发分批核对也能正常完成
    assert len([p for p in llm.prompts if "待复核标题" in p]) == 2
    classified, warnings = reclassify_product_types(None, state, tax)
    assert not warnings
    assert all(classified[str(i)][0] == "压缩机除湿机" for i in range(1, 41))
    assert all(classified[str(i)][0] == "吸湿盒" for i in range(41, 75))


def test_subset_subtype_precedes_superset_within_same_tier():
    # 同层级内，即使模型先把更宽泛的“竹木砧板(1个条件)”排在更具体的“竹木多件套砧板(2个AND条件)”前面，
    # 真子集前置保护也须把“竹木多件套砧板”提升到前面，避免被宽泛规则完全遮蔽为 0 样本。
    state = {
        "cat": "Cutting Boards",
        "attributes": [
            {"name": "主体材质", "shape": "single_enum"},
            {"name": "套装数量", "shape": "single_enum"},
        ],
        "rows": [
            {"id": "1", "input": {"标题": "Bamboo Board"}, "attributes": {"主体材质": {"value": "竹木"}, "套装数量": {"value": "1件"}}},
            {"id": "2", "input": {"标题": "Bamboo Board Set of 3"}, "attributes": {"主体材质": {"value": "竹木"}, "套装数量": {"value": "3件套"}}},
            {"id": "3", "input": {"标题": "Bamboo Board Unknown Pack"}, "attributes": {"主体材质": {"value": "竹木"}, "套装数量": {"value": "未明确"}}},
        ],
    }
    llm = _TypeModel(
        types=[
            {"name": "竹木砧板", "parent_type": "竹木砧板", "role": "核心结构与材质",
             "requirements": [{"fact": "竹木材质", "attributes": ["主体材质"]}]},
            {"name": "竹木多件套砧板", "parent_type": "竹木砧板", "role": "核心结构与材质",
             "requirements": [{"fact": "竹木材质", "attributes": ["主体材质"]},
                              {"fact": "多件套", "attributes": ["套装数量"]}]},
        ],
        conditions={
            "竹木材质": [{"attr": "主体材质", "values": ["竹木"]}],
            "多件套": [{"attr": "套装数量", "values": ["3件套"]}],
        },
    )
    tax = define_product_types_from_attrs(llm, state)
    assert [t["name"] for t in tax["types"]] == ["竹木多件套砧板", "竹木砧板"]
    classified, warnings = reclassify_product_types(None, state, tax)
    assert not warnings
    assert {rid: lbl for rid, (lbl, _) in classified.items()} == {
        "1": "竹木砧板",
        "2": "竹木多件套砧板",
        "3": "竹木砧板",
    }


def test_subtype_has_one_parent_and_one_boundary():
    llm = _TypeModel()
    first = llm.types[0]
    llm.types = [first, dict(first)]
    assert len(define_product_types_from_attrs(llm, _make_sample_state())["types"]) == 1
    for change in ({"parent_type": "其他大类"}, {"requirements": _rule("对照", "电力驱动")["requirements"]}):
        llm.types = [first, {**first, **change}]
        with pytest.raises(ValueError, match="手动切碎器"):
            define_product_types_from_attrs(llm, _make_sample_state())


def test_all_required_facts_need_positive_row_evidence():
    # 通用的“支持识别”可来自两种技术。芯片门控还要求开盖动作，两者均须有本行证据。
    features = [
        ("是", "Reads a microchip", "未明确", "自动开盖", "设备"),
        ("是", "visual recognition without RFID", "未明确", "自动开盖", "设备"),
        ("是", "", "未明确", "未明确", "RFID device"),
        ("否", "", "未明确", "按键开启", "设备"),
        ("未明确", "", "项圈标签", "感应开启、自动开盖", "设备"),
        ("未明确", "", "未明确", "按键开启", "设备"),
    ]
    state = {"cat": "Access Devices", "attributes": [{"name": x} for x in ("是否支持识别", "识别方式", "开启方式")],
             "rows": [
                 {"id": str(i), "input": {"标题": title}, "attributes": {
                     "是否支持识别": {"value": recog, "basis": basis},
                     "识别方式": {"value": method}, "开启方式": {"value": opener},
                 }} for i, (recog, basis, method, opener, title) in enumerate(features, 1)
             ]}
    llm = _TypeModel(types=[
        {"name": "芯片门控设备", "parent_type": "启闭设备", "role": "身份准入",
         "requirements": [{"fact": "芯片识别", "attributes": ["是否支持识别", "识别方式"]},
                          {"fact": "自动开盖", "attributes": ["开启方式"]}]},
        {"name": "普通按键设备", "parent_type": "启闭设备", "role": "基础运行",
         "requirements": [{"fact": "明确无识别", "attributes": ["是否支持识别"]},
                          {"fact": "按键开启", "attributes": ["开启方式"]}]},
    ], conditions={
        "芯片识别": [{"attr": "是否支持识别", "values": ["是"], "terms": ["RFID", "microchip"]},
                   {"attr": "识别方式", "values": ["项圈标签"]}],
        "自动开盖": [{"attr": "开启方式", "values": ["自动开盖"]}],
        "明确无识别": [{"attr": "是否支持识别", "values": ["否"]}],
        "按键开启": [{"attr": "开启方式", "values": ["按键开启"]}],
    })
    tax = define_product_types_from_attrs(llm, state)
    result, warnings = reclassify_product_types(None, state, tax)
    assert not warnings
    assert {rid: v for rid, (v, _) in result.items()} == {
        "1": "芯片门控设备", "2": "未明确", "3": "未明确", "4": "普通按键设备", "5": "芯片门控设备", "6": "未明确",
    }
    assert "microchip" in result["1"][1].casefold() and "自动开盖" in result["1"][1]
    assert "项圈标签" in result["5"][1]


def test_separately_sold_accessories_require_an_exact_title_quote():
    state, llm = _make_sample_state(), _TypeModel()
    state["rows"][0]["input"]["标题"] = "Replacement jar for a food processor"
    state["rows"][1]["input"]["标题"] = "Food processor bundle with a replacement jar"
    llm.subjects = {"Replacement jar for a food processor": {"kind": "独立配件", "quote": "Replacement jar"}}
    tax = define_product_types_from_attrs(llm, state)
    values, warnings = reclassify_product_types(None, state, tax)
    assert not warnings and values["1"][0] == "独立配件" and "Replacement jar" in values["1"][1]
    assert values["2"][0] == "电动切碎器"
    llm.subjects["Replacement jar for a food processor"]["quote"] = "invented quote"
    with pytest.raises(ValueError):
        define_product_types_from_attrs(llm, state)


def test_classification_fingerprint_reacts_to_source_evidence_but_not_old_output():
    state = _make_sample_state()
    state["source_id"] = "same-source"
    key = s18_api._classification_key(state, {}, {})
    state["rows"][0]["attributes"]["产品类型"]["value"] = "覆盖旧判定"
    assert s18_api._classification_key(state, {}, {}) == key
    state["rows"][0]["attributes"]["供电方式"]["basis"] = "修订后的规格原文"
    assert s18_api._classification_key(state, {}, {}) != key


def test_definition_sees_rare_attribute_values_and_hints_across_batches(monkeypatch):
    from tools.attr_stability import product_type_rules

    # 用小预算让同一列的唯一值跨包，最后一包的稀有值仍须参与全表归纳和归类。
    batches = product_type_rules._catalog_batches
    monkeypatch.setattr(product_type_rules, "_catalog_batches", lambda candidates: batches(candidates, budget=165))
    state = {"cat": "Pumps", "attributes": [{"name": "运行条件", "hint": "按铭牌注明的运行介质判定"}],
             "rows": [{"id": str(i), "input": {"标题": "Pump"},
                       "attributes": {"运行条件": {"value": f"实测介质-{i:03d}"}}} for i in range(45)]}
    llm = _TypeModel(
        types=[{"name": "专用介质泵", "parent_type": "泵", "role": "专用介质",
                "requirements": [{"fact": "特定介质", "attributes": ["运行条件"]}]}],
        conditions={"特定介质": [{"attr": "运行条件", "values": ["实测介质-044"]}]},
    )
    taxonomy = define_product_types_from_attrs(llm, state)
    packets = [json.loads(prompt.split("\n完整观测\n", 1)[1].splitlines()[0])
               for prompt in llm.prompts if "\n完整观测\n" in prompt]
    assert len(packets) > 1
    assert [pair for packet in packets for col in packet for pair in col["values"]] == [
        [f"实测介质-{i:03d}", 1] for i in range(45)
    ]
    assert all("按铭牌注明的运行介质判定" in col["hint"] for packet in packets for col in packet)
    classified, warnings = reclassify_product_types(None, state, taxonomy)
    assert not warnings and classified["44"][0] == "专用介质泵"
    assert all(classified[str(i)][0] == "未明确" for i in range(44))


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
    assert len(llm.prompts) == 3
    assert second["id"] != first["id"] and second["patches"] == first["patches"]
    applied = ws.apply(second["id"], second["base_version"])
    third = _classify(ws, llm)["result"]
    assert len(llm.prompts) == 3
    assert third["id"] not in (first["id"], second["id"])
    assert third["base_version"] == applied["version"] and not third["patches"]
    assert third["taxonomy"] == first["taxonomy"]
    assert _classify(ws, llm, "优先按动力归类")["status"] == "done"
    assert len(llm.prompts) == 6
    from webui.step18_dsh_chat import apply_cell_edit
    apply_cell_edit(ws, "1", "供电方式", "手动", applied["version"])
    assert _classify(ws, llm)["status"] == "done"
    assert len(llm.prompts) == 9


def test_concurrent_identical_requests_share_classification_not_proposals(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    ws, llm = _build_workspace_fixture(tmp_path), _TypeModel()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _classify(ws, llm), range(2)))
    assert all(job["status"] == "done" for job in results)
    assert len(llm.prompts) == 3
    assert results[0]["result"]["id"] != results[1]["result"]["id"]
    assert results[0]["result"]["patches"] == results[1]["result"]["patches"]


@pytest.mark.parametrize("failure", ["error", "invalid"])
def test_failed_or_incomplete_classification_is_retried(tmp_path, failure):
    ws, llm = _build_workspace_fixture(tmp_path), _TypeModel()
    original = ws.open()["version"]
    llm.failure = failure
    first = _classify(ws, llm)
    assert first["status"] == "failed"
    assert ws.open()["version"] == original
    failed_calls = len(llm.prompts)
    llm.failure = ""
    retry = _classify(ws, llm)
    assert retry["status"] == "done" and not retry["result"]["warnings"]
    assert not retry["result"]["classification_reused"]
    assert len(llm.prompts) == failed_calls + 3


def test_define_product_types_auto_condenses_when_exceeding_limit():
    class VerboseModel(_TypeModel):
        oversized = True

        def chat_json(self, prompt, **kwargs):
            result = super().chat_json(prompt, **kwargs)
            if "types" in result and self.oversized:
                self.oversized = False
                return {"types": [_rule(f"过细的类型{i}", "手动机构") for i in range(16)]}
            return result

    llm = VerboseModel()
    taxonomy = define_product_types_from_attrs(llm, _make_sample_state())
    assert len(llm.prompts) == 4
    assert "15" in llm.prompts[2] and "上次" in llm.prompts[2]
    assert {t["name"] for t in taxonomy["types"]} == {"手动切碎器", "电动切碎器"}


def test_redefine_product_type_prunes_zero_sample_subtypes(tmp_path):
    """逐行分类后应自动剔除 0 样本细分类型、重排 priority，且全未明确时不清空分类清单。"""
    from tools.attr_stability.step18_model import prune_zero_sample_subtypes

    ws, llm = _build_workspace_fixture(tmp_path), _TypeModel()
    llm.types.insert(1, _rule("试拟的双动力款", "手动机构", "电力驱动", parent="切碎器"))
    res = _classify(ws, llm)
    assert res["status"] == "done", res["message"]
    tax_types = res["result"]["taxonomy"]["types"]
    assert [(t["priority"], t["name"], t["count"]) for t in tax_types] == [
        (1, "手动切碎器", 1), (2, "电动切碎器", 3),
    ]
    res2 = _classify(ws, llm)
    assert res2["status"] == "done" and res2["result"]["classification_reused"]
    assert res2["result"]["taxonomy"] == res["result"]["taxonomy"]

    # 边界：全部行均未明确时，不返回空 types
    all_unknown = prune_zero_sample_subtypes(
        {"types": llm.types, "has_hierarchy": True},
        {"1": ("未明确", "无证据")},
    )
    assert len(all_unknown["types"]) == 3


def test_explicit_negation_veto_blocks_weak_or_signal():
    """明确具名否定（如 联网监控方式=无联网）必须一票否决同事实的弱旁证 OR 命中，但缺失（未明确）仍允许旁证补位。"""
    state = {
        "cat": "Cat Fountains",
        "attributes": [
            {"name": "联网监控方式", "hint": "WiFi/蓝牙/无联网"},
            {"name": "智能监测", "hint": "缺水推送/饮水监测"},
            {"name": "出水控制方式", "hint": "APP控制/感应/定时"},
            {"name": "供水方式", "hint": "循环过滤/重力"},
            {"name": "过滤结构", "hint": "无滤网/活性炭滤芯"},
        ],
        "rows": [
            {
                "id": "B0WIFI",
                "input": {"标题": "Smart WiFi Cat Water Fountain"},
                "attributes": {
                    "联网监控方式": {"value": "2.4GHz WiFi"},
                    "智能监测": {"value": "缺水推送"},
                    "出水控制方式": {"value": "APP控制"},
                    "供水方式": {"value": "循环过滤"},
                    "过滤结构": {"value": "活性炭滤芯"},
                },
            },
            {
                # 真实反例 B0BFHF32VX：联网监控方式=无联网，但智能监测=缺水推送
                "id": "B0BFHF32VX",
                "input": {"标题": "LED Low Water Reminder Cat Fountain"},
                "attributes": {
                    "联网监控方式": {"value": "无联网"},
                    "智能监测": {"value": "缺水推送"},
                    "出水控制方式": {"value": "未明确"},
                    "供水方式": {"value": "循环过滤"},
                    "过滤结构": {"value": "活性炭滤芯"},
                },
            },
            {
                # 缺失（未明确）不是否定：允许由 APP控制 旁证归入联网类
                "id": "B0MISSING_NET",
                "input": {"标题": "App Control Cat Water Fountain"},
                "attributes": {
                    "联网监控方式": {"value": "未明确"},
                    "智能监测": {"value": "未明确"},
                    "出水控制方式": {"value": "APP控制"},
                    "供水方式": {"value": "循环过滤"},
                    "过滤结构": {"value": "活性炭滤芯"},
                },
            },
            {
                # 正向“无”字结构方案（无滤网）绝不能被当成否定误拦截
                "id": "B0FILTERLESS",
                "input": {"标题": "Filterless Cat Fountain"},
                "attributes": {
                    "联网监控方式": {"value": "无联网"},
                    "智能监测": {"value": "未明确"},
                    "出水控制方式": {"value": "未明确"},
                    "供水方式": {"value": "循环过滤"},
                    "过滤结构": {"value": "无滤网"},
                },
            },
        ],
    }

    # 故意让模拟模型把 智能监测=缺水推送 编进联网事实 OR，且不返回 contradicts，验证确定性自动护栏仍能拦截 B0BFHF32VX
    llm = _TypeModel(
        types=[
            {
                "name": "智能联网饮水机",
                "parent_type": "宠物饮水机",
                "role": "操控方式",
                "requirements": [
                    {"fact": "具备联网远程控制", "attributes": ["联网监控方式", "出水控制方式", "智能监测"]},
                ],
            },
            {
                "name": "免滤网饮水机",
                "parent_type": "宠物饮水机",
                "role": "专用工作原理",
                "requirements": [
                    {"fact": "采用无滤网结构", "attributes": ["过滤结构"]},
                ],
            },
            {
                "name": "基础循环饮水机",
                "parent_type": "宠物饮水机",
                "role": "基础运行",
                "requirements": [
                    {"fact": "基础循环供水", "attributes": ["供水方式"]},
                ],
            },
        ],
        conditions={
            "具备联网远程控制": [
                {"attr": "联网监控方式", "values": ["2.4GHz WiFi"]},
                {"attr": "出水控制方式", "values": ["APP控制"]},
                {"attr": "智能监测", "values": ["缺水推送"]},
            ],
            "采用无滤网结构": [{"attr": "过滤结构", "values": ["无滤网"]}],
            "基础循环供水": [{"attr": "供水方式", "values": ["循环过滤"]}],
        },
    )
    tax = define_product_types_from_attrs(llm, state)
    classified, warnings = reclassify_product_types(None, state, tax)
    assert not warnings
    assert classified["B0WIFI"][0] == "智能联网饮水机"
    assert classified["B0MISSING_NET"][0] == "智能联网饮水机"
    assert classified["B0BFHF32VX"][0] == "基础循环饮水机"  # 被 联网监控方式=无联网 一票否决，回落真实类型！
    assert classified["B0FILTERLESS"][0] == "免滤网饮水机"  # “无滤网”正向结构不受影响
    smart = next(t for t in tax["types"] if t["name"] == "智能联网饮水机")
    assert smart.get("none_of")
    assert "且排除（联网监控方式=无联网）" in smart["criteria"]


def test_order_active_protects_specific_subtype_from_near_superset_eclipse():
    """同层内若更具体细分 B 有 >=85% 样本落在更宽泛细分 A 中（即便因 1 条缺失非严格真子集），B 仍应排在 A 前避免被遮蔽。"""
    from tools.attr_stability.product_type_rules import _order_active

    broad = {"name": "宽泛无动力款", "role": "专用工作原理"}
    specific = {"name": "特异双仓分离款", "role": "专用工作原理"}
    fallback = {"name": "基础常规款", "role": "基础运行"}
    active = [(0, broad), (1, specific), (2, fallback)]
    # specific 10 条里有 9 条（90%）落在 broad 50 条内，1 条独立（非严格真子集）
    hit_sets = {
        "宽泛无动力款": {f"R{i}" for i in range(50)},
        "特异双仓分离款": {f"R{i}" for i in range(9)} | {"R99"},
        "基础常规款": {f"R{i}" for i in range(100)},
    }
    ordered = _order_active(active, hit_sets)
    assert [t["name"] for _, t in ordered] == ["特异双仓分离款", "宽泛无动力款", "基础常规款"]


