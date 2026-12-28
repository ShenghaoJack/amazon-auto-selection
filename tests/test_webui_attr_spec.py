# 单元测试: 属性集规格 Web API(2026-09-21, Phase 1)
# ---------------------------------------------------------------------------
# GET  /api/attr-spec           读取步骤16 属性集规格(不存在则 exists=False + 空清单)
# POST /api/attr-spec/save      保存人工编辑(增/删/改名/改说明), 状态回落 pending_confirm
# POST /api/attr-spec/confirm   人工确认(status → confirmed), 进入步骤17 的前置
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CAT = "Demo Cat-US-202609"


def _load_server():
    spec = importlib.util.spec_from_file_location("webui_server_attrspec", ROOT / "webui" / "server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def server(ws_tmp):
    s = _load_server()
    s.PROJECT_ROOT = Path(ws_tmp)
    return s


def _mk(ws_tmp, cat: str = CAT) -> Path:
    root = Path(ws_tmp)
    d = root / "data" / cat
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.yaml").write_text(
        f'CAT: "{cat}"\nDATA_ROOT: "{(root / "data").as_posix()}"\n', encoding="utf-8")
    return d


def _spec_path(ws_tmp, cat: str = CAT) -> Path:
    return Path(ws_tmp) / "data" / cat / f"{cat}-attribute-spec.json"


def _handler(server):
    handler = server.Handler.__new__(server.Handler)
    handler._user = {"name": "isolated-test", "role": "admin"}
    return handler


def _file_q(cat: str = CAT) -> dict:
    return {"file": [f"data/{cat}/config.yaml"]}


def _write_spec(ws_tmp, attrs: list[dict], status: str = "pending_confirm"):
    p = _spec_path(ws_tmp)
    p.write_text(json.dumps({"cat": CAT, "status": status, "attributes": attrs},
                            ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def test_get_attr_spec_empty(server, ws_tmp):
    _mk(ws_tmp)
    h = _handler(server)
    out = h._api_attr_spec(_file_q())
    assert out["ok"] is True and out["cat"] == CAT
    assert out["exists"] is False and out["status"] == "" and out["attributes"] == []


def test_get_attr_spec_with_file(server, ws_tmp):
    _mk(ws_tmp)
    _write_spec(ws_tmp, [
        {"name": "材质", "hint": "不锈钢/陶瓷", "source": "llm", "modified": False, "runs": 3},
        {"name": "容量", "hint": "", "source": "manual", "modified": True, "runs": 1},
    ])
    h = _handler(server)
    out = h._api_attr_spec(_file_q())
    assert out["exists"] is True and out["status"] == "pending_confirm"
    assert [a["name"] for a in out["attributes"]] == ["材质", "容量"]
    assert out["attributes"][0]["source"] == "llm" and out["attributes"][0]["runs"] == 3
    assert out["attributes"][0]["modified"] is False
    assert out["attributes"][1]["modified"] is True


def test_legacy_innovation_marks_are_hidden_without_changing_the_spec(server, ws_tmp):
    root = _mk(ws_tmp)
    path = _write_spec(ws_tmp, [
        {"name": "功能模式数量", "hint": "模式", "innovative": True},
        {"name": "新技术", "hint": "识别", "innovative": True},
        {"name": "未知", "hint": "待核对", "innovative": True},
    ])
    original = path.read_bytes()
    side = root / "16_产品属性标注" / "属性-价格段.json"
    side.parent.mkdir(parents=True)
    side.write_text(json.dumps({"价格段顺序": ["A", "B", "C", "D"],
                                "属性价格段": {"功能模式数量": ["A", "B", "C"],
                                              "新技术": ["C", "D"]}}, ensure_ascii=False),
                    encoding="utf-8")
    attrs = {a["name"]: a for a in _handler(server)._api_attr_spec(_file_q())["attributes"]}
    assert attrs["功能模式数量"]["innovative"] is False
    assert attrs["新技术"]["innovative"] is False
    assert attrs["未知"]["innovative"] is False
    assert path.read_bytes() == original
    assert "高价/新品新技术" not in (ROOT / "webui" / "index.html").read_text(encoding="utf-8")


def test_save_creates_pending_spec(server, ws_tmp):
    _mk(ws_tmp)
    h = _handler(server)
    out = h._api_attr_spec_save({"config_file": f"data/{CAT}/config.yaml",
                                 "attributes": [{"name": "材质", "hint": "不锈钢/陶瓷"},
                                                {"name": "容量", "hint": ""}]})
    assert out["ok"] is True and out["count"] == 2 and out["status"] == "pending_confirm"
    spec = json.loads(_spec_path(ws_tmp).read_text(encoding="utf-8"))
    assert spec["cat"] == CAT and spec["status"] == "pending_confirm"
    by_name = {a["name"]: a for a in spec["attributes"]}
    assert by_name["材质"]["source"] == "manual" and by_name["材质"]["modified"] is True
    assert by_name["材质"]["hint"] == "不锈钢/陶瓷"


def test_save_preserves_provenance_and_marks_modified(server, ws_tmp):
    _mk(ws_tmp)
    _write_spec(ws_tmp, [
        {"name": "材质", "hint": "旧说明", "source": "llm", "modified": False, "runs": 3},
        {"name": "产品类型", "hint": "原始", "source": "llm", "modified": False, "runs": 3},
    ])
    h = _handler(server)
    # 改「材质」的 hint, 删掉「产品类型」, 新增「容量」
    h._api_attr_spec_save({"config_file": f"data/{CAT}/config.yaml",
                           "expected_revision": h._api_attr_spec(_file_q())["revision"],
                           "attributes": [{"name": "材质", "hint": "新说明"},
                                          {"name": "容量", "hint": "30/50/100ml"}]})
    spec = json.loads(_spec_path(ws_tmp).read_text(encoding="utf-8"))
    by_name = {a["name"]: a for a in spec["attributes"]}
    assert set(by_name) == {"材质", "容量"}
    assert by_name["材质"]["source"] == "llm" and by_name["材质"]["runs"] == 3   # 保留出处
    assert by_name["材质"]["modified"] is True                                    # hint 变了
    assert by_name["容量"]["source"] == "manual" and by_name["容量"]["modified"] is True


def test_save_rejects_empty_and_duplicate_names(server, ws_tmp):
    _mk(ws_tmp)
    h = _handler(server)
    with pytest.raises(ValueError):
        h._api_attr_spec_save({"config_file": f"data/{CAT}/config.yaml",
                               "attributes": [{"name": "  ", "hint": "x"}]})
    with pytest.raises(ValueError):
        h._api_attr_spec_save({"config_file": f"data/{CAT}/config.yaml",
                               "attributes": [{"name": "材质"}, {"name": "材质"}]})
    with pytest.raises(ValueError):
        h._api_attr_spec_save({"config_file": f"data/{CAT}/config.yaml",
                               "attributes": "不是列表"})


def test_dimensions_survive_edit_rename_group_and_confirmation(server, ws_tmp):
    _mk(ws_tmp)
    attrs = [{"name": key, "hint": "按原文", "dim": dim} for key, dim in [
        ("提醒", "核心功能"), ("开合方式", "结构形态"), ("粒径", "规格适配"),
        ("碗体", "材料材质"), ("识别方式", "技术方案")]]
    attrs.append({"name": "控制组", "group_members": [
        {"name": "联网", "dim": "技术方案"}, {"name": "开关", "dim": "结构形态"}]})
    path = _write_spec(ws_tmp, attrs)
    handler = _handler(server)
    result = handler._api_attr_spec(_file_q())
    assert result["dimension_labels"]["结构形态"] == result["dimension_labels"]["规格适配"] == "结构与规格"
    edited = result["attributes"]
    assert [a["dim"] for a in edited[:5]] == [a["dim"] for a in attrs[:5]]
    assert edited[-1]["group_members"][0]["dim"] == "技术方案"
    edited[0]["hint"] = "按描述"
    edited[1]["name"] = "外壳开合方式"
    edited[-1]["group_members"][1]["dim"] = "核心功能"
    edited.append({"name": "涂层", "dim": "材料材质"})
    file = _file_q()["file"][0]
    saved = handler._api_attr_spec_save({"config_file": file, "attributes": edited,
                                         "expected_revision": result["revision"]})
    handler._api_attr_spec_confirm({"config_file": file, "expected_revision": saved["revision"]})
    final = json.loads(path.read_text(encoding="utf-8"))
    assert final["status"] == "confirmed"
    assert [a.get("dim") for a in final["attributes"][:5]] == [a["dim"] for a in attrs[:5]]
    assert final["attributes"][-2]["group_members"][1]["dim"] == "核心功能"
    assert final["attributes"][-1]["dim"] == "材料材质"


def test_confirm_sets_confirmed(server, ws_tmp):
    _mk(ws_tmp)
    _write_spec(ws_tmp, [{"name": "材质", "hint": "x", "source": "llm", "modified": False, "runs": 3}])
    h = _handler(server)
    out = h._api_attr_spec_confirm({"config_file": f"data/{CAT}/config.yaml",
                                    "expected_revision": h._api_attr_spec(_file_q())["revision"]})
    assert out["ok"] is True and out["status"] == "confirmed"
    assert json.loads(_spec_path(ws_tmp).read_text(encoding="utf-8"))["status"] == "confirmed"


def test_confirm_requires_existing_and_nonempty(server, ws_tmp):
    _mk(ws_tmp)
    h = _handler(server)
    with pytest.raises(ValueError):
        h._api_attr_spec_confirm({"config_file": f"data/{CAT}/config.yaml"})   # 尚无 spec
    _write_spec(ws_tmp, [])
    with pytest.raises(ValueError):
        h._api_attr_spec_confirm({"config_file": f"data/{CAT}/config.yaml"})   # 空属性集


def test_save_after_confirm_resets_to_pending(server, ws_tmp):
    _mk(ws_tmp)
    _write_spec(ws_tmp, [{"name": "材质", "hint": "x", "source": "llm", "modified": False, "runs": 3}],
                status="confirmed")
    h = _handler(server)
    h._api_attr_spec_save({"config_file": f"data/{CAT}/config.yaml",
                           "expected_revision": h._api_attr_spec(_file_q())["revision"],
                           "attributes": [{"name": "材质", "hint": "改"}]})
    assert json.loads(_spec_path(ws_tmp).read_text(encoding="utf-8"))["status"] == "pending_confirm"


def test_high_price_candidates_clear_and_repopulate_without_contract_summary():
    """最后一项隐藏后彻底清空，下一类目缺少验收摘要也应独立刷新候选区。"""
    playwright = pytest.importorskip("playwright.sync_api")
    html = (ROOT / "webui" / "index.html").read_text(encoding="utf-8")
    render = html[html.index("function renderAttrMergeReview("):html.index("function updateAttrStatus(")]
    with playwright.sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Local Chromium is required")
        browser = pw.chromium.launch(executable_path=pw.chromium.executable_path)
        page = browser.new_page()
        page.set_content('<section id="secAttr"><div class="card-body"></div></section>')
        page.add_script_tag(content="""
            const $ = id => document.getElementById(id), esc = String, toast = () => {};
            let attrData;
        """ + render)
        refresh = "data => { attrData = data; renderAttrMergeReview(); }"
        page.evaluate(refresh, {"acceptance_report": {}, "high_price_candidates": [{"name": "保温时长"}]})
        box = page.locator("#attrHighPriceCands")
        box.locator("summary").click()
        box.get_by_text("本次隐藏", exact=True).click()
        assert box.is_hidden() and box.inner_html() == ""
        assert page.evaluate("attrData.high_price_candidates") == []

        page.evaluate(refresh, {"high_price_candidates": [{"name": "滤芯寿命"}]})
        assert box.is_visible() and "滤芯寿命" in box.text_content()
        assert "保温时长" not in box.text_content()
        page.evaluate(refresh, {})
        assert box.is_hidden() and box.inner_html() == ""
        browser.close()


def test_attr_spec_normalizes_old_hp_status_and_save_blocks_alias_or_invalid_schema(server, ws_tmp, monkeypatch):
    """回归：旧高价候选 JSON 的无原文错误标签在读取时自动纠正；保存时阻断别名重复与非法 schema 且保留原版本。"""
    root = _mk(ws_tmp)
    _write_spec(ws_tmp, [
        {
            "name": "砧板是否带汁液槽",
            "hint": "形态：布尔；取值：是 / 否 / 未明确",
            "dim": "结构形态",
            "source": "llm",
            "modified": False,
            "runs": 3,
            "aliases": ["砧板是否带集汁槽"],
        }
    ])
    s16_dir = root / "16_产品属性标注"
    s16_dir.mkdir(parents=True, exist_ok=True)
    (s16_dir / "高价差异化候选.json").write_text(json.dumps({
        "candidates": [
            {"name": "无原文低频项", "dim": "核心功能", "source_type": "high_band_low_freq", "status": "高价段有证据", "evidence": []},
            {"name": "无原文降维项", "dim": "核心功能", "source_type": "lossy_bool_merge", "status": "高价段有证据", "evidence": []},
            {"name": "砧板是否带集汁槽", "dim": "结构形态", "source_type": "lossy_bool_merge", "status": "高价段有证据", "evidence": []},
            {
                "name": "湿粮保鲜时长", "dim": "核心功能", "kind": "number",
                "hint": "形态：数值；单一单位：小时；湿粮保鲜时长",
                "source_type": "high_price_gapfill", "status": "高价段有证据",
                "evidence": [
                    {"asin": "B0A1", "parent_asin": "B0P1", "price": "$159.99", "quote": "3 days"},
                    {"asin": "B0A2", "parent_asin": "B0P1", "price": "$169.99", "quote": "3 days"},
                ],
            },
        ]
    }, ensure_ascii=False), encoding="utf-8")
    h = _handler(server)
    resp = h._api_attr_spec(_file_q())
    hp = resp["high_price_candidates"]
    # 别名已滤除，有原文的排第一，且状态全部纠正
    assert [c["name"] for c in hp] == ["湿粮保鲜时长", "无原文降维项", "无原文低频项"]
    assert hp[0]["status"] == "高价段有原文" and hp[0]["high_parent_count"] == 1
    assert hp[1]["status"] == "归并降维待复核" and hp[1]["kind"]
    assert hp[2]["status"] == "高价低频待核实" and hp[2]["kind"]

    # 1) 别名重复建列必须被拒绝且旧 spec 不被破坏
    before_text = _spec_path(ws_tmp).read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="同义别名"):
        h._api_attr_spec_save({
            "config_file": f"data/{CAT}/config.yaml",
            "expected_revision": resp["revision"],
            "attributes": [
                {"name": "砧板是否带汁液槽", "hint": "形态：布尔；取值：是 / 否 / 未明确", "dim": "结构形态"},
                {"name": "砧板是否带集汁槽", "hint": "形态：布尔；取值：是 / 否 / 未明确", "dim": "结构形态"},
            ],
        })
    assert _spec_path(ws_tmp).read_text(encoding="utf-8") == before_text

    # 2) schema 构造异常时不得静默吞错
    import tools.attr_stability.hint_schema as hs_mod
    monkeypatch.setattr(hs_mod, "validate_hint_schema", lambda _s: ["模拟非法 schema"])
    with pytest.raises(ValueError, match="结构化定义无效"):
        h._api_attr_spec_save({
            "config_file": f"data/{CAT}/config.yaml",
            "expected_revision": resp["revision"],
            "attributes": [
                {"name": "砧板是否带汁液槽", "hint": "形态：布尔；取值：是 / 否 / 未明确", "dim": "结构形态"},
                {"name": "湿粮保鲜时长", "hint": "形态：数值；单一单位：小时", "dim": "核心功能"},
            ],
        })
    assert _spec_path(ws_tmp).read_text(encoding="utf-8") == before_text
    monkeypatch.undo()

    # 3) 正常采纳保存后 spec + rules.json 同步生成有效 schema
    saved = h._api_attr_spec_save({
        "config_file": f"data/{CAT}/config.yaml",
        "expected_revision": resp["revision"],
        "attributes": [
            {"name": "砧板是否带汁液槽", "hint": "形态：布尔；取值：是 / 否 / 未明确", "dim": "结构形态"},
            {"name": "湿粮保鲜时长", "hint": "形态：数值；单一单位：小时；湿粮保鲜时长", "dim": "核心功能"},
        ],
    })
    assert saved["ok"] is True
    updated_spec = json.loads(_spec_path(ws_tmp).read_text(encoding="utf-8"))
    wet_attr = next(a for a in updated_spec["attributes"] if a["name"] == "湿粮保鲜时长")
    assert wet_attr["hint_schema"]["kind"] == "number"
    assert wet_attr["hint_schema"]["number"]["unit"] == "小时"
    rules_files = list(root.glob("*.rules.json"))
    assert rules_files
    rules_obj = json.loads(rules_files[0].read_text(encoding="utf-8"))
    assert any(a["name"] == "湿粮保鲜时长" for a in rules_obj.get("attributes", []))


def test_step18_panel_refreshes_step17_source_after_monthly_export(server, ws_tmp):
    import openpyxl
    from core.config import Config
    from core.paths import Paths
    from steps.base import StepContext
    from steps.step17_attr_annotation import REQUIRED_INPUT_FIELDS, Step17AttrAnnotation
    from tools.attr_stability.spec_io import make_annotation_contract
    from tools.brand_monthly_split.config import STEP14_SHEET, STEP14_XLSX_REL, UNIQUE_REL, monthly_path

    root = _mk(ws_tmp)
    handler = _handler(server)
    query = {**_file_q(), "include_job": ["0"]}
    spec = {"cat": CAT, "definition_revision": "v1", "status": "confirmed",
            "attributes": [{"name": "碗体", "dim": "材料材质"}]}
    _spec_path(ws_tmp).write_text(json.dumps(spec), encoding="utf-8")
    rules = {"attributes": [{"name": "碗体", "rule": "enum", "params": {"values": ["金属", "塑料"]}}]}
    (root / "sample.rules.json").write_text(json.dumps(rules), encoding="utf-8")
    for enabled, rel, material in [(False, STEP14_XLSX_REL, "金属"), (True, UNIQUE_REL, "塑料")]:
        config = {"CAT": CAT, "DATA_ROOT": str(root.parent)}
        (root / "config.yaml").write_text(json.dumps(config), encoding="utf-8")
        cfg = Config(config)
        source = root / rel
        source.parent.mkdir(parents=True)
        workbook = openpyxl.Workbook()
        workbook.active.title = STEP14_SHEET
        workbook.active.append(list(REQUIRED_INPUT_FIELDS))
        workbook.active.append([material for _ in REQUIRED_INPUT_FIELDS])
        workbook.save(source)
        if enabled:
            workbook.active.title = "2026-10"
            workbook.save(monthly_path(root))
        workbook.close()

        out = root / "17_属性标注"
        ctx = StepContext(cfg, Paths(cfg))
        step = Step17AttrAnnotation()
        rows = step._load_rows(ctx, str(out))
        assert rows[0]["标题"] == material
        contract = make_annotation_contract(spec, rows, source_path=source)
        contract["completed"] = True
        row = {"xl_row": 2, "attributes": {"碗体": material, "碗体_来源": "标题", "碗体_依据": material}}
        (out / "稳定性结果.json").write_text(json.dumps({"deliverable": [row],
            "annotation_contract": contract}), encoding="utf-8")
        step._verify_result_contract(ctx)
        panel = handler._api_std_workspace(query)
        assert panel["ready"] and panel["stale"] == enabled
        if enabled:
            ws = handler._std_workspace(query["file"][0])
            ws.refresh(ws.open()["version"])
            panel = handler._api_std_workspace(query)
        assert not panel["stale"]
        assert panel["attributes"][0]["values"][0]["value"] == material


def test_attr_spec_requires_cat(server, ws_tmp):
    # 配置缺 CAT(如根模板占位) → 拒绝(不写到占位目录)
    root = Path(ws_tmp)
    (root / "config.yaml").write_text('CAT: ""\n', encoding="utf-8")
    h = _handler(server)
    with pytest.raises(ValueError):
        h._api_attr_spec({"file": ["config.yaml"]})
    with pytest.raises(ValueError):
        h._api_attr_spec_save({"config_file": "config.yaml", "attributes": [{"name": "x"}]})


def test_save_split_target_allowed_after_old_alias_owner_removed(server, ws_tmp):
    """回归：DSH split 把旧属性换成旧 alias 同名的新属性后，旧 spec 的别名不应再挡保存。"""
    _mk(ws_tmp)
    old_hint = (
        "形态：单选；按是否支持抬高或档位调节判定；取值：固定高度 / 多档可调 / 加高支架 / 不可调 / "
        "3档可调 / 4档可调 / 4档高度可调 / 3档可调高度；未明确/空白填未明确"
    )
    _write_spec(ws_tmp, [
        {"name": "饮水高度带调性", "hint": old_hint, "dim": "结构与规格", "source": "llm",
         "modified": False, "runs": 3, "aliases": ["饮水高度可调性"]},
        {"name": "饮水台高度", "hint": "形态：数值；单一单位：in；记录饮水面离地高度，未标注填未明确",
         "dim": "结构与规格", "source": "llm", "modified": False, "runs": 3},
    ])
    h = _handler(server)
    rev = h._api_attr_spec(_file_q())["revision"]
    new_hint = (
        "形态：单选（闭集：固定高度/多档可调/加高支架；缺失填未明确）。"
        "边界：档位数归「高度调节档数」；离地高度数值归「饮水台高度」"
    )
    count_hint = (
        "形态：数值；单一单位：档（输出须带单位 档）；记录多档可调支架/升降结构的档位数量，"
        "如3档、4档；范围规则：保留区间（如 lo-hi）"
    )
    old_attr = {"name": "饮水高度带调性", "hint": old_hint, "dim": "结构与规格"}
    platform = {"name": "饮水台高度",
                "hint": "形态：数值；单一单位：in；记录饮水面离地高度，未标注填未明确",
                "dim": "结构与规格"}

    # 旧属性还在提交里 → 同名 alias 仍按重复建列拦截
    with pytest.raises(ValueError, match="同义别名"):
        h._api_attr_spec_save({
            "config_file": f"data/{CAT}/config.yaml", "expected_revision": rev,
            "attributes": [old_attr, platform,
                           {"name": "饮水高度可调性", "hint": new_hint, "dim": "结构与规格"}],
        })

    # split：旧属性被移除，新目标是旧 alias 同名 → 放行
    saved = h._api_attr_spec_save({
        "config_file": f"data/{CAT}/config.yaml", "expected_revision": rev,
        "attributes": [
            {"name": "饮水高度可调性", "hint": new_hint, "dim": "结构与规格", "is_new": True},
            {"name": "高度调节档数", "hint": count_hint, "dim": "结构与规格", "is_new": True},
            platform,
        ],
    })
    assert saved["ok"] is True and saved["count"] == 3
    disk = json.loads(_spec_path(ws_tmp).read_text(encoding="utf-8"))
    assert {a["name"] for a in disk["attributes"]} == {"饮水高度可调性", "高度调节档数", "饮水台高度"}


def test_save_split_target_allowed_when_alias_owner_edited_in_same_save(server, ws_tmp):
    """回归：旧属性保留但同名改写了口径/说明时，可拆出新属性并移除过时 alias。"""
    _mk(ws_tmp)
    old_hint = (
        "形态：单选；按是否支持抬高或档位调节判定；取值：固定高度 / 多档可调 / 加高支架 / 不可调 / "
        "3档可调 / 4档可调 / 4档高度可调 / 3档可调高度；未明确/空白填未明确"
    )
    new_hint = (
        "形态：单选（闭集：固定高度/多档可调/加高支架；缺失填未明确）。"
        "边界：档位数归「高度调节档数」；离地高度数值归「饮水台高度」"
    )
    platform = {"name": "饮水台高度",
                "hint": "形态：数值；单一单位：in；记录饮水面离地高度，未标注填未明确",
                "dim": "结构与规格"}
    _write_spec(ws_tmp, [
        {"name": "饮水高度带调性", "hint": old_hint, "dim": "结构与规格", "source": "llm",
         "modified": False, "runs": 3, "aliases": ["饮水高度可调性", "高度带调性"]},
        platform,
    ])
    h = _handler(server)
    rev = h._api_attr_spec(_file_q())["revision"]

    # 旧属性仍在提交里，但 hint 已被改写（口径收窄）→ 放行新属性「饮水高度可调性」
    # 并移除旧属性里过时的同名 alias，后续再次保存不能继续被旧别名拦截。
    attrs = [
        {"name": "饮水高度带调性", "hint": new_hint, "dim": "结构与规格"},
        {"name": "饮水高度可调性", "hint": new_hint, "dim": "结构与规格", "is_new": True},
        platform,
    ]
    saved = h._api_attr_spec_save({
        "config_file": f"data/{CAT}/config.yaml", "expected_revision": rev,
        "attributes": attrs,
    })
    assert saved["ok"] is True and saved["count"] == 3
    disk = json.loads(_spec_path(ws_tmp).read_text(encoding="utf-8"))
    by_name = {a["name"]: a for a in disk["attributes"]}
    assert set(by_name) == {"饮水高度带调性", "饮水高度可调性", "饮水台高度"}
    assert by_name["饮水高度带调性"]["aliases"] == ["高度带调性"]
    assert "饮水高度可调性" in by_name

    # 用新 revision 原样再保存一次，仍应成功。
    again = h._api_attr_spec_save({
        "config_file": f"data/{CAT}/config.yaml", "expected_revision": saved["revision"],
        "attributes": attrs,
    })
    assert again["ok"] is True and again["count"] == 3


def test_save_preserves_is_new_for_manually_added_attribute(server, ws_tmp):
    """回归：手动新增或高价候选一键加入的属性保存后仍保留 is_new=True。"""
    _mk(ws_tmp)
    _write_spec(ws_tmp, [
        {"name": "材质", "hint": "形态：单选；取值：塑料 / 不锈钢 / 未明确", "source": "llm", "modified": False, "runs": 3},
    ])
    h = _handler(server)
    rev = h._api_attr_spec(_file_q())["revision"]
    h._api_attr_spec_save({
        "config_file": f"data/{CAT}/config.yaml",
        "expected_revision": rev,
        "attributes": [
            {"name": "材质", "hint": "形态：单选；取值：塑料 / 不锈钢 / 未明确", "is_new": False},
            {"name": "无线续航", "hint": "形态：数值；单一单位：天；电池续航", "is_new": True},
        ],
    })
    disk = json.loads(_spec_path(ws_tmp).read_text(encoding="utf-8"))
    by_name = {a["name"]: a for a in disk["attributes"]}
    assert by_name["无线续航"].get("is_new") is True
    assert not by_name["材质"].get("is_new")
    reloaded = {a["name"]: a for a in h._api_attr_spec(_file_q())["attributes"]}
    assert reloaded["无线续航"]["is_new"] is True
    assert reloaded["材质"]["is_new"] is False
