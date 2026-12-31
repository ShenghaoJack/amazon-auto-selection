"""扩搜入口、步骤 18 回填、分龄及新品证据回归。"""
from datetime import date, timedelta
import json

import openpyxl
import pytest

from core.config import Config
from core.paths import Paths
from core.traffic_fields import classify_lifecycle
from steps.base import StepContext
from steps.step17_attr_annotation import Step17AttrAnnotation
from steps.step19_innovation import STEP_DIR, Step19Innovation
from tools.brand_monthly_split.attributes import prepare_samples, publish_standardized, resolve_standardized
from tools.brand_monthly_split.config import OUTPUT_DIR_NAME, SPLIT_FILENAME, STEP14_SHEET, STEP14_XLSX_REL
from tools.product_innovation.analysis import analyze, _config, _distribution
from tools.product_innovation.growth import evaluate, PENDING, CONFIRMED
from tools.product_innovation.sources import attach_bsr, read_source


@pytest.mark.parametrize("days,age", [(-1, "未知"), (0, "新品"), (360, "新品"), (361, "老品")])
def test_age(days, age):
    end = date(2026, 10, 31)
    assert classify_lifecycle(end - timedelta(days=days), end) == (days, age)


def test_unknown_counts_in_denominator_and_absence_is_not_required():
    old = [{"attrs": {"是否防滑": flag, "识别方式": "无识别"}} for flag in ["是", "否", "未明确", ""]]
    d = _distribution(old, "是否防滑")
    assert (d["rate"], d["known"], d["hits"]) == (.25, 2, 1)
    no_id = _distribution(old, "识别方式")
    assert no_id["rate"] == 0 and no_id["known"] == 4
    assert _config(old, "识别方式", no_id, "2026-10")["decision"] == "不适用"
    assert _distribution([], "是否防滑")["rate"] is None


def samples():
    products = {}
    facts = []
    for asin, series in (("A", [80, 90, 100, 160, 200, 240]), ("B", [50, 50, 50, 40, 40, 40])):
        products[asin] = dict(asin=asin, brand="C", listed="2026-04-12", age="新品", subtype="双碗",
                              last_month="2026-10", price=29, attrs={"材质": "陶瓷"}, source_row=3)
        for i, units in enumerate(series):
            facts.append(dict(asin=asin, month=f"2026-{i+5:02d}", parent="P", sales=units,
                              rating=4.5, reviews=20+i*10, bsr=900-100*i, bsr_days=23, node="宠物",
                              price=29, revenue=29*units, confidence="high"))
    return products, facts


def test_growth_requires_individual_contribution_and_same_subtype():
    products, facts = samples()
    families, _, variants, events = evaluate(facts, products, "2026-10")
    assert families[0]["label"] == "稳定成长"
    assert [v["status"] for v in variants] == [CONFIRMED, "未成长对照"]
    assert all(x["delta"] == x["stock"] + x["added"] + x["lost"] for x in events)
    products["X"] = dict(asin="X", age="老品", subtype="单碗", brand="C", price=29,
                         attrs={"材质": "陶瓷"}, family="Q")
    data = analyze(products, {"材质": "材料"}, variants, "2026-10")
    assert len(data["matrix"]) == 8
    assert data["deltas"][0]["level"] == "待核"
    assert data["deltas"][0]["kind"] == "新细分观察"
    assert data["deltas"][0]["old_rate"] is None
    assert data["deltas"][0]["examples"][0]["peers"] == []
    assert len(data["overview"]) == 4
    assert next(r for r in data["overview"] if r["dim"] == "材料")["missing"] == 1


def test_low_bsr_coverage_and_parent_migration_are_visible():
    products, facts = samples()
    for f in facts:
        f.update(bsr_days=1)
    facts[0]["parent"] = "former"
    v = evaluate(facts, products, "2026-10")[2][0]
    # 对齐 newproduct_analysis 主口径：BSR/迁移作为风险提示可见，不一票否决稳定成长；低于4星才降级待核。
    assert v["status"] == CONFIRMED
    assert "BSR月均覆盖不足" in v["reasons"] and "父体迁移" in v["reasons"]
    for f in facts:
        if f["asin"] == "A":
            f["rating"] = 3.8
    v_low = evaluate(facts, products, "2026-10")[2][0]
    assert v_low["status"] == PENDING and "评分低于4星" in v_low["reasons"]


def test_bsr_incremental_cache_reuse_and_offline_replay(tmp_path):
    cache = tmp_path / "month.json"
    cache.write_text(json.dumps({"A": {"2026-01": {"大类BSR_月均": 999, "覆盖天数": 1}}}), encoding="utf-8")
    calls = []
    def fetch(tool, args):
        calls.append(args)
        assert tool == "keepa_trend" and args["asin"] in {"A", "B"}
        assert args["marketplace"] == "US"
        return {"data": {"ts": [1767225600, 1767312000], "series": {"bsr": [20, 10]}}}

    # 已缓存完整月份：重复执行不再调用MCP
    rows = [dict(asin="A", month="2026-01")]
    attach_bsr(rows, {"A": {"age": "新品"}}, cache, "US", fetch, print, [])
    assert rows[0]["bsr"] == 999 and rows[0]["bsr_days"] == 1
    assert len(calls) == 0

    # 新ASIN缺失缓存：仅补查缺失ASIN，再执行命中缓存
    rows_b = [dict(asin="B", month="2026-01")]
    attach_bsr(rows_b, {"B": {"age": "新品"}}, cache, "US", fetch, print, [])
    assert rows_b[0]["bsr"] == 15 and rows_b[0]["bsr_days"] == 2
    assert len(calls) == 1 and calls[0]["asin"] == "B"
    rows_b2 = [dict(asin="B", month="2026-01")]
    attach_bsr(rows_b2, {"B": {"age": "新品"}}, cache, "US", fetch, print, [])
    assert rows_b2[0]["bsr"] == 15
    assert len(calls) == 1

    # 离线回放仍读缓存
    rows_off = [dict(asin="A", month="2026-01")]
    attach_bsr(rows_off, {"A": {"age": "新品"}}, cache, "US", None, print, [])
    assert rows_off[0]["bsr"] == 999

    # 新增月份缺失时在线失败：不覆盖已有缓存，下次仍可重试
    warnings = []
    rows_new_month = [dict(asin="A", month="2026-02")]
    attach_bsr(rows_new_month, {"A": {"age": "新品"}}, cache, "US", lambda *_: {"error": "failed"}, print, warnings)
    assert rows_new_month[0]["bsr"] is None and warnings
    saved = json.loads(cache.read_text(encoding="utf-8"))
    assert saved["A"]["2026-01"]["大类BSR_月均"] == 999


def _book(path, sheets):
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook(write_only=True)
    for title, data in sheets.items():
        ws = wb.create_sheet(title)
        for row in data:
            ws.append(row)
    wb.save(path)


def test_branch_to_step19_and_legacy_main(tmp_path, monkeypatch):
    from unittest.mock import Mock
    cfg = Config(dict(CAT="T", DATA_ROOT=str(tmp_path), SITE="美国"))
    ctx = StepContext(cfg, Paths(cfg))
    mcp = Mock()
    mcp.call_raw.return_value = {"ts": [], "series": {"bsr": []}}
    monkeypatch.setattr(ctx, "mcp", lambda: mcp)
    s = Step19Innovation()
    assert s.skip_when(ctx)
    root = ctx.paths.cat_root
    header = ["父ASIN", "变体ASIN", "变体月销量", "上架时间", "标题", "五点描述", "详细参数", "图片链接", "SKU", "商品尺寸"]
    a = ["P", "A", 80, "2025-10-01", "A1", "描述", "参数", "图片", "1", "16 cm"]
    b = ["Q", "B", 40, "2026-04-01", "B1"]
    _book(root / STEP14_XLSX_REL, {STEP14_SHEET: [header, a, ["R", "C", 20]]})
    split = root / OUTPUT_DIR_NAME / SPLIT_FILENAME
    _book(split, {"2026-09": [header, a], "2026-10": [header, ["P", "A", 120, a[3], "A2"], b]})
    union = prepare_samples(root, union=True)
    with union.open("rb") as fh:
        book = openpyxl.load_workbook(fh)
        assert book[STEP14_SHEET].max_row == 4
        book.close()
    unique = prepare_samples(root)
    before = unique.stat().st_mtime_ns
    assert prepare_samples(root).stat().st_mtime_ns == before
    annotated = Step17AttrAnnotation()._load_rows(ctx, str(root / "17_属性标注"))
    assert len(annotated) == 2 and annotated[0]["标题"] == "A2" and annotated[0]["五点描述"] == "描述"
    spec = {"attributes": [{"name": "商品尺寸", "dim": "规格适配"}, {"name": "食碗材质", "dim": "材料材质"}]}
    (root / "T-attribute-spec.json").write_text(json.dumps(spec), encoding="utf-8")
    std = root / "18_标准化/T-属性标注-标准化交付.xlsx"
    _book(std, {"属性标注": [["变体ASIN", "产品类型", "产品细分类型", "商品尺寸", "食碗材质"],
                            ["A", "喂食器", "按键", "15cm", "陶瓷"], ["B", "喂食器", "未明确", "2cm", "塑料"]]})
    src = resolve_standardized(root)
    end, items, facts, dims, _ = read_source(src)
    assert end == date(2026, 10, 31)
    assert dims == {"商品尺寸(AI标注)": "结构", "食碗材质": "材料"}
    assert items["B"]["subtype"] == "" and items["A"]["attrs"]["商品尺寸(AI标注)"] == "15cm"
    assert sum(f["sales"] for f in facts) == 240
    assert publish_standardized(root, std) == src
    assert not s.skip_when(ctx)
    s.run(ctx)
    mcp.call_raw.assert_called_once_with("keepa_trend", {
        "marketplace": "US", "asin": "B", "metrics": ["bsr"],
        "dateRange": {"startDate": "2026-10-01", "endDate": "2026-10-31"},
    })
    result = json.loads((root / STEP_DIR / "innovation.json").read_text(encoding="utf-8"))
    assert len(result["matrix"]) == 4
    assert result["summary"]["untyped"] == 1 and result["summary"]["subtypes"] == 1
    assert all((root / path).is_file() for path in s.artifacts)
    wb = openpyxl.load_workbook(root / STEP_DIR / "新老品四维分析.xlsx", data_only=True)
    assert wb.sheetnames == ["细分概览", "四维架构与机会", "四维差异", "属性覆盖率", "新品成长", "品牌产品阶梯", "品牌四维演进"]
    assert wb["四维架构与机会"].max_column == 9
    assert wb["四维差异"].max_column == 13
    assert wb["属性覆盖率"].max_row == 4  # 2 行分组表头 + 2 个属性行
    assert wb["属性覆盖率"].cell(2, 5).value == "全量老品覆盖"
    assert wb["新品成长"].max_column == 12
    assert wb["品牌产品阶梯"].max_column == 13
    assert wb["品牌四维演进"].max_column == 10
    assert "brand_analysis" in result and isinstance(result["brand_analysis"]["brands"], list)
    wb.close()


def test_p0_p1_merge_share_numeric_spec_multivalue_and_review_tolerance():
    """验证 P0/P1 修复：merge_share 仅计 added 且 <=1、连续规格区间过滤、多值拆分、评分数微跌容差、小样本必备。"""
    from tools.product_innovation.growth import trend
    from tools.product_innovation.analysis import _difference

    # 1. merge_share: 存量暴涨 + 小体量新变体进入不应误判为疑似合并驱动，且 share <= 1.0
    series = {
        "2026-04": {"A": 200}, "2026-05": {"A": 260}, "2026-06": {"A": 320},
        "2026-07": {"A": 280}, "2026-08": {"A": 230}, "2026-09": {"A": 160},
        "2026-10": {"A": 1697, "B": 123},
    }
    tr = trend(series, "2026-10")
    assert tr["label"] != "疑似合并驱动"
    assert tr["merge_share"] is not None and 0 < tr["merge_share"] < 0.2

    # 2. 连续数值规格落入老品区间内不报差异，超出老品区间报规格突破；区间起点写 0 且上限未超老品也不算突破
    old_cap = {"2L": 5, "4L": 15, "6L": 10}
    assert _difference("储粮容量", "3L", old_cap, 30) is None
    assert _difference("储粮容量", "8L", old_cap, 30) == "规格突破"
    assert _difference("每餐份数调节范围", "0-24份", {"1-12份": 9, "1-50份": 2}, 24) is None
    assert _difference("每餐份数调节范围", "0-60份", {"1-12份": 9, "1-50份": 2}, 24) == "规格突破"

    # 3. 多值属性按原子项拆分统计，并支持三类属性(能力有无/方案选型/规格档位)判定
    old = [
        {"asin": f"O{i}", "brand": "B1", "family": f"F{i}", "last_month": "2026-10",
         "attrs": {
             "供电方式": "电源适配器、电池" if i < 4 else "电源适配器",
             "联网方式": "仅2.4G WiFi" if i < 3 else "2.4G+5G双频WiFi",
             "储粮容量": f"{i + 2}L",
         }}
        for i in range(5)
    ]
    d = _distribution(old, "供电方式")
    assert d["top"] == "电源适配器" and d["value_rate"] == 1.0
    # 五个样本全部包含同一供电方案，现有判定细分为锁定方案和多方案可选。
    assert _config(old, "供电方式", d, "2026-10")["decision"] == "必备方案"
    d_wifi = _distribution(old, "联网方式")
    c_wifi = _config(old, "联网方式", d_wifi, "2026-10")
    assert c_wifi["attr_kind"] == "方案选型" and c_wifi["decision"] == "必备方案" and c_wifi.get("multi_solution") is True
    d_cap = _distribution(old, "储粮容量")
    c_cap = _config(old, "储粮容量", d_cap, "2026-10")
    assert c_cap["attr_kind"] == "规格档位" and c_cap["decision"] == "主流规格带" and "2–6l" in c_cap["summary_text"].lower()

    # 4. 评分数单月微跌 <= 5 条不触发“评分数回退”
    products, facts = samples()
    facts[3]["reviews"] = facts[2]["reviews"] - 2  # 微跌 2 条
    v = evaluate(facts, products, "2026-10")[2][0]
    assert "评分数回退" not in v["reasons"]


def test_webui_step19_innovation_api(tmp_path, monkeypatch):
    """验证 /api/step19-innovation 能读取 innovation.json 并返回三大模块数据。"""
    import webui.server as srv

    cat = "TestCat-US-202610"
    s19 = tmp_path / cat / "19_新老品四维分析"
    s19.mkdir(parents=True)
    payload = {
        "summary": {"variants": 2, "old": 1, "new": 1, "subtypes": 1, "dimensions": {"功能": 1}},
        "counts": [{"subtype": "双碗", "old": 1, "new": 1}],
        "overview": [{"dim": "功能", "total": 1}],
        "matrix": [], "baseline": [], "combos": [], "variants": [], "deltas": [], "families": [], "cohorts": [],
    }
    (s19 / "innovation.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    (s19 / "新老品四维分析.xlsx").write_bytes(b"PK")
    brand_dir = tmp_path / cat / "14_品牌扩搜月度拆分"
    brand_dir.mkdir(parents=True)
    (brand_dir / "品牌扩搜-12个月变体销量拆分-属性标准化交付.xlsx").write_bytes(b"PK")
    (brand_dir / "品牌扩搜-12个月变体销量拆分.xlsx").write_bytes(b"PK")
    monkeypatch.setattr(srv, "cat_root_dir", lambda c, d="data": tmp_path / c)

    h = srv.Handler.__new__(srv.Handler)
    res = h._api_step19_innovation({"cat": [cat], "data_root": [str(tmp_path)]})
    assert res["ok"] is True and res["ready"] is True and res["has_xlsx"] is True
    assert res["has_brand_standardized"] is True and res["has_brand_split"] is True
    assert res["summary"]["variants"] == 2 and len(res["counts"]) == 1


def test_step17_dimension_grouping_and_step19_ai_verify(tmp_path):
    """验证步骤17按维度拆批（≤18属性/组）+ CallableProducer合并 + 步骤19后置AI定向核验与缓存。"""
    from steps.step17_attr_annotation import group_attributes_by_dimension
    from tools.attr_stability.attr_runner import CallableProducer
    from tools.product_innovation.verify import PSEUDO_LEVEL, VERDICT_PSEUDO, verify_pending_deltas

    # 1. 40 个属性按维度拆分，每组 <= 18
    spec_attrs = (
        [{"name": f"功能{i}", "dim": "核心功能"} for i in range(22)]
        + [{"name": f"结构{i}", "dim": "结构与规格"} for i in range(12)]
        + [{"name": f"材料{i}", "dim": "材料材质"} for i in range(6)]
    )
    groups = group_attributes_by_dimension(spec_attrs, [a["name"] for a in spec_attrs], max_attrs=18)
    assert len(groups) == 4  # 核心功能拆成 11+11，加结构12、材料6
    assert all(len(g["attributes"]) <= 18 for g in groups)
    assert [n for g in groups for n in g["attributes"]] == [a["name"] for a in spec_attrs]

    # 2. CallableProducer 多组调用后正确按 xl_row 合并 attributes
    calls = []
    def fake_llm(prompt):
        calls.append(prompt)
        # 分组后编号跨组全局唯一：核心功能组 p1，材料材质组 p2。
        if "功能1" in prompt:
            return {"rows": [{"xl_row": 2, "attributes": {"p1": ["是", "标题", "支持"]}}]}
        return {"rows": [{"xl_row": 2, "attributes": {"p2": ["不锈钢", "标题", "steel"]}}]}

    prod = CallableProducer(
        fn=fake_llm,
        rows=[{"xl_row": 2, "标题": "steel feeder"}],
        out_dir=str(tmp_path / "runs"),
        prefix="a",
        prompt_text="full",
        save_raw=False,
        compact_attributes=["功能1", "材料1"],
        attr_groups=[
            {"label": "核心功能", "attributes": ["功能1"], "prompt_text": "p_fn", "compact_prompt_text": "c_fn"},
            {"label": "材料材质", "attributes": ["材料1"], "prompt_text": "p_mat", "compact_prompt_text": "c_mat"},
        ],
    )
    out = prod.produce("a1")
    assert len(calls) == 2
    assert out[2]["attributes"]["功能1"] == "是" and out[2]["attributes"]["材料1"] == "不锈钢"

    # 3. 步骤19后置AI定向核验：识别伪创新并写入缓存，二次离线回放命中缓存
    src = tmp_path / "std.xlsx"
    _book(src, {"唯一ASIN属性汇总": [
        ["变体ASIN", "标题", "五点描述", "详细参数", "图片链接"],
        ["P1", "Single hopper feeder", "desc", "p", "https://img/1.jpg"],
        ["P2", "Single hopper feeder", "desc", "p", "https://img/2.jpg"],
    ]})
    deltas = [{
        "subtype": "按键", "dim": "结构", "attr": "双仓分储结构", "value": "单仓",
        "level": "待补对照证据", "status": "成长证据充分",
        "examples": [{"asin": "N1", "peers": [{"asin": "P1", "value": "未明确"}, {"asin": "P2", "value": "未明确"}]}],
    }]
    class _MockVision:
        def __init__(self):
            self.n = 0
        def vision(self, prompt, urls, **kw):
            self.n += 1
            return json.dumps({"results": [{"attr": "双仓分储结构", "verdict": "单仓", "matches_new": True, "source": "主图附图", "evidence": "主图为单仓"}]})

    mv = _MockVision()
    cache_p = tmp_path / "ai_peer_verify_cache.json"
    st1 = verify_pending_deltas(src, deltas, llm=mv, cache_path=cache_p, log=None)
    assert mv.n == 2 and st1["pseudo"] == 1
    assert deltas[0]["level"] == PSEUDO_LEVEL and deltas[0]["ai_verify"] == VERDICT_PSEUDO

    # 离线重跑命中缓存，不再调用 LLM
    deltas2 = [{
        "subtype": "按键", "dim": "结构", "attr": "双仓分储结构", "value": "单仓",
        "level": "待补对照证据", "status": "成长证据充分",
        "examples": [{"asin": "N1", "peers": [{"asin": "P1", "value": "未明确"}, {"asin": "P2", "value": "未明确"}]}],
    }]
    st2 = verify_pending_deltas(src, deltas2, llm=None, cache_path=cache_p, log=None)
    assert st2["asins_called"] == 0 and st2["cache_hits"] == 2 and deltas2[0]["level"] == PSEUDO_LEVEL


def test_brand_ladder_and_old_new_evolution(tmp_path):
    """验证品牌下不同细分产品类型的价格阶梯、跨细分四维升级与同细分老品→新品四维演进。"""
    from tools.product_innovation.brand_ladder import analyze_brands
    from tools.product_innovation.report import export

    dims = {
        "是否支持称重计量": "功能",
        "是否带夜视": "功能",
        "储粮容量": "结构",
        "食碗材质": "材料",
        "控制方式": "技术",
    }
    products = {
        "P1": dict(asin="P1", brand="PETX", subtype="按键定时", age="老品", price=50.0, listed="2023-01-10", family="F1",
                   attrs={"是否支持称重计量": "否", "是否带夜视": "否", "储粮容量": "4L", "食碗材质": "不锈钢", "控制方式": "按键面板"}),
        "P2": dict(asin="P2", brand="PETX", subtype="WiFi智能", age="老品", price=100.0, listed="2024-03-01", family="F2",
                   attrs={"是否支持称重计量": "否", "是否带夜视": "否", "储粮容量": "5L", "食碗材质": "不锈钢", "控制方式": "手机APP"}),
        "P3": dict(asin="P3", brand="PETX", subtype="WiFi智能", age="新品", price=120.0, listed="2026-04-01", family="F3", status=CONFIRMED,
                   attrs={"是否支持称重计量": "是", "是否带夜视": "否", "储粮容量": "6L", "食碗材质": "未明确", "控制方式": "手机APP"}),
        "P4": dict(asin="P4", brand="PETX", subtype="摄像头智能", age="新品", price=180.0, listed="2026-06-01", family="F4", status=CONFIRMED,
                   attrs={"是否支持称重计量": "否", "是否带夜视": "是", "储粮容量": "6L", "食碗材质": "不锈钢", "控制方式": "手机APP"}),
    }
    facts = [
        dict(asin="P1", month="2026-10", sales=500),
        dict(asin="P2", month="2026-10", sales=1000),
        dict(asin="P3", month="2026-10", sales=600),
        dict(asin="P4", month="2026-10", sales=400),
    ]
    variants = [
        dict(asin="P3", status=CONFIRMED),
        dict(asin="P4", status=CONFIRMED),
    ]
    ba = analyze_brands(products, dims, facts, variants)
    assert len(ba["brands"]) == 1
    b = ba["brands"][0]
    assert b["brand"] == "PETX" and b["subtypes_count"] == 3 and b["sales_total"] == 2500.0
    # 阶梯按均价升序：按键定时($50) → WiFi智能($110) → 摄像头智能($180)
    assert [r["subtype"] for r in ba["ladders"]] == ["按键定时", "WiFi智能", "摄像头智能"]
    assert [r["tier_rank"] for r in ba["ladders"]] == [1, 2, 3]
    # 跨细分四维升级：T1→T2 控制方式(按键面板→手机APP)，T2→T3 新增夜视
    step_keys = {(c["to_subtype"], c["dim"], c["attr"], c["change_type"]) for c in ba["step_ups"]}
    assert ("WiFi智能", "技术", "控制方式", "方案切换") in step_keys
    assert ("摄像头智能", "功能", "是否带夜视", "新增配置") in step_keys
    # 同细分老品→新品演进：WiFi智能新增称重计量、规格拓展6L；且食碗材质因新品"未明确"不应误报为配置精简
    evo_keys = {(e["subtype"], e["dim"], e["attr"], e["change_type"]) for e in ba["evolution"]}
    assert ("WiFi智能", "功能", "是否支持称重计量", "新品新增") in evo_keys
    assert ("WiFi智能", "结构", "储粮容量", "规格拓展") in evo_keys
    assert not any(e["attr"] == "食碗材质" and e["change_type"] == "配置精简" for e in ba["evolution"])
    # 跨细分矩阵：控制方式与是否带夜视标记 varies=True
    mat_map = {m["attr"]: m["varies"] for m in ba["attr_matrix"]}
    assert mat_map["控制方式"] is True and mat_map["是否带夜视"] is True

    out_xlsx = tmp_path / "out.xlsx"
    export({"counts": [], "matrix": [], "deltas": [], "baseline": [], "variants": [], "brand_analysis": ba}, out_xlsx)
    wb = openpyxl.load_workbook(out_xlsx, data_only=True)
    assert wb["品牌产品阶梯"].max_row == 4  # 1 表头 + 3 阶梯
    assert wb["品牌四维演进"].max_row >= 5
    wb.close()


def test_unscaled_variant_not_marked_as_growth_or_pending():
    """未起量(<100)即使相对涨幅>=20%（如2.7→3.7），变体结论应为「未起量」、复核结果应归入「未成长对照」。"""
    from tools.product_innovation.growth import evaluate

    months = ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]
    sales_seq = [2.0, 3.0, 3.0, 4.0, 4.0, 3.0]  # 首期roll3=2.67, 末期roll3=3.67 (+37.5%), 未起量(<100)
    facts = [
        dict(
            month=m, asin="B0TINY0001", parent="P0TINY", family="P0TINY",
            sales=s, price=29.9, rating=4.2, reviews=50, bsr=None, bsr_days=0,
        )
        for m, s in zip(months, sales_seq)
    ]
    products = {
        "B0TINY0001": dict(
            asin="B0TINY0001", brand="TinyBrand", subtype="重力喂食喂水一体机",
            age="新品", listed="2025-12-20", family="P0TINY", attrs={},
        )
    }
    _, _, variants, _ = evaluate(facts, products, end="2026-06")
    assert len(variants) == 1
    v = variants[0]
    assert v["scale_tier"] == "未起量(<100)"
    assert v["np_verdict"] == "未起量"
    assert v["status"] == "未成长对照"
    assert "未起量(<100)" in v["reasons"]


def test_deltas_deduplicated_across_confirmed_and_pending_with_three_levels():
    """同一属性=新品方案被成长证据充分和成长待核共同命中时只输出1行，且机会等级精简为优先关注/单品试水/待核。"""
    from tools.product_innovation.analysis import analyze
    from tools.product_innovation.growth import CONFIRMED, PENDING

    products = {
        "O1": dict(asin="O1", age="老品", subtype="干粮", brand="B1", price=50, family="FO1", source_row=1, attrs={"电池": "普通干电池"}),
        "O2": dict(asin="O2", age="老品", subtype="干粮", brand="B2", price=52, family="FO2", source_row=2, attrs={"电池": "普通干电池"}),
        "O3": dict(asin="O3", age="老品", subtype="干粮", brand="B3", price=55, family="FO3", source_row=3, attrs={"电池": "普通干电池"}),
        "N1": dict(asin="N1", age="新品", subtype="干粮", brand="NB1", price=51, family="FN1", source_row=4, attrs={"电池": "A型电池"}),
        "N2": dict(asin="N2", age="新品", subtype="干粮", brand="NB2", price=53, family="FN2", source_row=5, attrs={"电池": "A型电池"}),
        "N3": dict(asin="N3", age="新品", subtype="干粮", brand="NB3", price=54, family="FN3", source_row=6, attrs={"电池": "普通干电池"}),
    }
    variants = [
        dict(asin="N1", status=CONFIRMED),
        dict(asin="N2", status=PENDING),
        dict(asin="N3", status="未成长对照"),
    ]
    data = analyze(products, {"电池": "结构"}, variants, "2026-10")
    a_rows = [d for d in data["deltas"] if d["attr"] == "电池" and d["value"] == "A型电池"]
    # 合并为唯一 1 行，不再因 CONFIRMED / PENDING 拆成两行
    assert len(a_rows) == 1
    assert a_rows[0]["level"] == "优先关注"
    assert a_rows[0]["hits"] == 2 and a_rows[0]["brands"] == 2 and a_rows[0]["confirmed_hits"] == 1
    assert a_rows[0]["control_hits"] == 0 and a_rows[0]["control_n"] == 1
    assert set(a_rows[0]["asins"].split("、")) == {"N1", "N2"}


def test_brand_ladder_filters_zero_and_missing_drop_and_computes_price_delta():
    """品牌阶梯应过滤零值(如摄像头数量=0)、防止因文案未明确误报精简配置，并输出溢价幅度与品牌份额。"""
    from tools.product_innovation.brand_ladder import analyze_brands

    dims = {"摄像头数量": "结构", "是否可拆卸清洗": "功能", "联网方式": "技术"}
    products = {
        "A1": dict(asin="A1", brand="B1", subtype="基础款", age="老品", price=50.0, listed="2024-01-01", family="F1",
                   attrs={"摄像头数量": "0", "是否可拆卸清洗": "是", "联网方式": "无"}),
        "A2": dict(asin="A2", brand="B1", subtype="进阶款", age="新品", price=120.0, listed="2026-02-01", family="F2",
                   attrs={"摄像头数量": "1", "是否可拆卸清洗": "未明确", "联网方式": "WiFi"}),
    }
    facts = [
        dict(month="2026-10", asin="A1", sales=300.0),
        dict(month="2026-10", asin="A2", sales=700.0),
    ]
    ba = analyze_brands(products, dims, facts, [])
    assert ba["brands"][0]["sales_share"] == 1.0
    # T1 基准配置不应包含 摄像头数量=0
    t1 = ba["ladders"][0]
    assert "摄像头数量=0" not in (t1["dim_configs"].get("结构") or "")
    # T2 溢价幅度应为 +70
    t2 = ba["ladders"][1]
    assert t2["price_delta"] == 70.0
    # 「是否可拆卸清洗」在进阶款仅为"未明确"，不得误报为「精简配置」
    assert not any(c["attr"] == "是否可拆卸清洗" and c["change_type"] == "精简配置" for c in ba["step_ups"])
    # 联网方式=WiFi 应识别为新增配置且携带 price_delta=70
    wifi = [c for c in ba["step_ups"] if c["attr"] == "联网方式"]
    assert wifi and wifi[0]["change_type"] == "新增配置" and wifi[0]["price_delta"] == 70.0


def test_brand_evolution_shows_all_option_value_shares():
    """方案选型属性（如联网方式）在品牌演进/矩阵中应展示每个取值的占比（含次优值、显式无值及未明确）。"""
    from tools.product_innovation.brand_ladder import analyze_brands

    dims = {"联网方式": "技术"}
    products = {
        "O1": dict(asin="O1", brand="B1", subtype="RFID", age="老品", price=200.0, listed="2024-01-01", family="F1", attrs={"联网方式": "2.4G+5G双频WiFi"}),
        "O2": dict(asin="O2", brand="B1", subtype="RFID", age="老品", price=200.0, listed="2024-01-01", family="F2", attrs={"联网方式": "2.4G+5G双频WiFi"}),
        "O3": dict(asin="O3", brand="B1", subtype="RFID", age="老品", price=200.0, listed="2024-01-01", family="F3", attrs={"联网方式": "仅2.4G WiFi"}),
        "O4": dict(asin="O4", brand="B1", subtype="RFID", age="老品", price=200.0, listed="2024-01-01", family="F4", attrs={"联网方式": "仅2.4G WiFi"}),
        "O5": dict(asin="O5", brand="B1", subtype="RFID", age="老品", price=200.0, listed="2024-01-01", family="F9", attrs={"联网方式": "未明确"}),
        "N1": dict(asin="N1", brand="B1", subtype="RFID", age="新品", price=190.0, listed="2026-06-01", family="F5", attrs={"联网方式": "2.4G+5G双频WiFi"}),
        "N2": dict(asin="N2", brand="B1", subtype="RFID", age="新品", price=190.0, listed="2026-06-01", family="F6", attrs={"联网方式": "无联网（纯按键或重力式）"}),
        "N3": dict(asin="N3", brand="B1", subtype="RFID", age="新品", price=190.0, listed="2026-06-01", family="F7", attrs={"联网方式": "未明确"}),
        "N4": dict(asin="N4", brand="B1", subtype="RFID", age="新品", price=190.0, listed="2026-06-01", family="F8", attrs={"联网方式": "2.4G+5G双频WiFi"}),
    }
    ba = analyze_brands(products, dims, [], [])
    evos = [e for e in ba["evolution"] if e["attr"] == "联网方式"]
    assert len(evos) == 1
    assert "2.4G+5G双频WiFi(40%)" in evos[0]["old_val"] and "仅2.4G WiFi(40%)" in evos[0]["old_val"] and "未明确(20%)" in evos[0]["old_val"]
    assert "2.4G+5G双频WiFi(50%)" in evos[0]["new_val"]
    assert "无联网（纯按键或重力式）(25%)" in evos[0]["new_val"]
    assert "未明确(25%)" in evos[0]["new_val"]


def test_brand_ladder_tier_price_uses_sales_and_revenue_weighted_price():
    """Tier 价格应按销量(50%)+销额(50%)综合加权（无销量/销额时回退中位数），避免低销量高价打包款拉偏均价与阶梯排序。"""
    from tools.product_innovation.brand_ladder import analyze_brands, _tier_price

    dims = {"控制方式": "技术"}
    products = {
        "L1": dict(asin="L1", brand="PETX", subtype="基础款", age="老品", price=40.0, listed="2024-01-01", family="F1", attrs={"控制方式": "按键"}),
        "L2": dict(asin="L2", brand="PETX", subtype="基础款", age="老品", price=640.0, listed="2024-02-01", family="F2", attrs={"控制方式": "按键"}),
        "H1": dict(asin="H1", brand="PETX", subtype="智能款", age="新品", price=80.0, listed="2026-01-01", family="F3", attrs={"控制方式": "APP"}),
    }
    facts = [
        dict(asin="L1", month="2026-10", sales=1000.0, revenue=40000.0),
        dict(asin="L2", month="2026-10", sales=5.0, revenue=3200.0),
        dict(asin="H1", month="2026-10", sales=500.0, revenue=40000.0),
    ]
    ba = analyze_brands(products, dims, facts, [])
    ladders = ba["ladders"]
    # 若按算术均价：基础款=(40+640)/2=340 会排在智能款($80)之后；按销量+销额加权后基础款仍为 T1 且贴近主流价 $40
    assert [r["subtype"] for r in ladders] == ["基础款", "智能款"]
    s_l1, s_l2 = 1000.0 / 1005.0, 5.0 / 1005.0
    r_l1, r_l2 = 40000.0 / 43200.0, 3200.0 / 43200.0
    w_l1, w_l2 = (s_l1 + r_l1) / 2.0, (s_l2 + r_l2) / 2.0
    expected = round(40.0 * w_l1 + 640.0 * w_l2, 2)
    assert ladders[0]["price_avg"] == expected
    assert ladders[0]["price_avg"] < 70.0
    assert ladders[1]["price_avg"] == 80.0
    # 无销量/销额时回退中位数，避免被极端高价拉偏
    no_sales = [
        {"asin": "A", "price": 30.0},
        {"asin": "B", "price": 40.0},
        {"asin": "C", "price": 640.0},
    ]
    assert _tier_price(no_sales, {}, {}) == 40.0




