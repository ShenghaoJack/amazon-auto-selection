import json
import sys
from datetime import date, datetime
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.traffic_fields import classify_lifecycle, parse_listed_date_local  # noqa: E402
from tools.brand_monthly_split.config import (  # noqa: E402
    SubtaskStateStore,
    TaskConfig,
    sales_window,
)
from tools.brand_monthly_split.runner import run_isolated_pipeline  # noqa: E402
from tools.brand_monthly_split.s14_1_brands import run_brand_selection  # noqa: E402
from tools.brand_monthly_split.s14_2_expand import (  # noqa: E402
    build_expand_batches,
    ingest_expand_exports,
    validate_batch_provenance,
)
from tools.brand_monthly_split.s14_3_verify import (  # noqa: E402
    _normalize_cached_llm_keep,
    run_identity_verification,
    verify_candidate_record,
)
from tools.brand_monthly_split.s14_4_history import run_history_restore  # noqa: E402
from tools.brand_monthly_split.s14_6_estimate import (  # noqa: E402
    estimate_family_month,
    largest_remainder_round,
    parse_sales_tier,
    run_plan_e_estimation,
)


def _create_step14_workbook(path: Path, rows: list[dict], columns: list[str] | None = None) -> list[str]:
    cols = columns or [
        "父ASIN", "变体ASIN", "标题", "五点描述", "主图", "图片链接",
        "品牌", "价格", "月销量", "流量词", "流量词数", "流量占比",
        "变体月销量", "变体月销额", "评分", "商品标题", "配送方式", "上架时间",
        "上架天数", "新老品", "变体数",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "AI已补充"
    ws.append(cols)
    for r in rows:
        ws.append([r.get(c, "") for c in cols])
    wb.save(path)
    wb.close()
    return cols


def test_lifecycle_boundary_and_local_timezone_month_split():
    ref = date(2026, 10, 31)
    # =360 天算新品，361 天算老品，缺失算未知
    d_360, s_360 = parse_listed_date_local("2025-11-05")
    assert s_360 == "2025-11-05"
    days_360, label_360 = classify_lifecycle(d_360, ref)
    assert days_360 == 360
    assert label_360 == "新品"

    d_361, _ = parse_listed_date_local("2025-11-04")
    days_361, label_361 = classify_lifecycle(d_361, ref)
    assert days_361 == 361
    assert label_361 == "老品"

    d_miss, s_miss = parse_listed_date_local("")
    assert d_miss is None and s_miss == ""
    assert classify_lifecycle(d_miss, ref) == (None, "未知")
    assert classify_lifecycle(date(2026, 11, 1), ref) == (-1, "未知")

    # 本机时区时间戳切月
    local_dt = datetime(2026, 7, 31, 23, 50, 0).astimezone()
    ts_ms = int(local_dt.timestamp() * 1000)
    parsed_d, parsed_iso = parse_listed_date_local(ts_ms)
    assert parsed_d == local_dt.date()
    assert parsed_iso == local_dt.date().isoformat()


def test_config_resolves_step08_keywords_and_step02_scope_with_override(tmp_path):
    cat = "TestFeeder-US-202608"
    cat_root = tmp_path / cat
    cat_root.mkdir()
    (cat_root / f"{cat}-used-keywords.txt").write_text(
        "# comment\n[核心大词]\ncat feeder\nautomatic cat feeder\n[长尾词]\nsmall feeder\n",
        encoding="utf-8",
    )
    (cat_root / f"filter-{cat}-prompt.json").write_text(
        json.dumps({
            "产品": "自动宠物喂食器",
            "hard_exclude": ["cat litter box"],
            "related_title": ["cat feeder"],
            "related_bullets": ["timed feeding"],
            "accessories": ["desiccant bag"],
            "consumables": ["desiccant"],
        }, ensure_ascii=False),
        encoding="utf-8",
    )

    cfg = TaskConfig.build(cat, cat_root, reference_date="2026-10-31")
    assert cfg.keywords == ["cat feeder", "automatic cat feeder"]
    assert cfg.keywords_source == f"{cat}-used-keywords.txt"
    assert cfg.product_scope["product_scope"] == "自动宠物喂食器"
    assert cfg.product_scope["accessories"] == ["desiccant bag"]

    # 人工在关键词清单面板保存后，优先读取 filter-<CAT>-core-words.txt 的 [核心大词]（忽略 [仅注入]）
    (cat_root / f"filter-{cat}-core-words.txt").write_text(
        "[核心大词]\nfood chopper\nvegetable chopper\n[仅注入]\nmini food processor\n",
        encoding="utf-8",
    )
    cfg_manual = TaskConfig.build(cat, cat_root, reference_date="2026-10-31")
    assert cfg_manual.keywords == ["food chopper", "vegetable chopper"]
    assert cfg_manual.keywords_source == f"filter-{cat}-core-words.txt"

    cfg_over = TaskConfig.build(
        cat, cat_root,
        reference_date="2026-10-31",
        keywords=["custom feeder"],
        product_scope={"product_scope": "自定义范围", "hard_exclude": ["toy"]},
    )
    assert cfg_over.keywords == ["custom feeder"]
    assert cfg_over.keywords_source == "manual_override"
    assert cfg_over.product_scope["product_scope"] == "自定义范围"
    assert cfg_over.product_scope_source == "manual_override"


def test_step14_sales_threshold_distinguishes_blank_from_zero():
    from core.traffic_fields import parse_monthly_sales_min
    assert [parse_monthly_sales_min(v) for v in (None, "", 0, "0", "2.5")] == [10, 10, 0, 0, 2.5]


def test_after_review_fetches_again_despite_workbooks_and_done_checkpoints(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from core.config import Config
    from tools.brand_monthly_split import live_adapters as live
    from tools.brand_monthly_split.config import STANDARDIZED_FILENAME, monthly_path
    from tools.brand_monthly_split.runner import collect_after_review

    cat = "Demo-US-202402"
    root = tmp_path / cat
    # 旧配置曾显式关闭两个开关，也必须执行新流程。
    cfg = Config({"CAT": cat, "COMPETITOR_MONTH": "202402", "LLM_API_KEY": "test", "MONTHLY_SALES_MIN": "",
                  "BRAND_MONTHLY_SPLIT_ENABLED": False, "BRAND_MONTHLY_SPLIT_LIVE": False})
    ctx = SimpleNamespace(config=cfg, paths=SimpleNamespace(cat_root=root), mcp=Mock())
    task = TaskConfig.build(cat, root)
    assert (task.months[0], task.months[-1], task.reference_date) == ("2023-03", "2024-02", "2024-02-29")
    asin, parent = "B0CRYHGHP5", "B0CRYPT73J"
    _create_step14_workbook(task.step14_xlsx, [
        {"父ASIN": parent, "变体ASIN": asin, "品牌": "A", "变体月销量": 100, "变体月销额": 3000,
         "上架时间": "2022-01-01"}])
    (root / f"{cat}-used-keywords.txt").write_text("[核心大词]\ncat feeder\n", encoding="utf-8")
    task.out_dir.mkdir()
    (task.out_dir / STANDARDIZED_FILENAME).write_bytes(b"old data")
    expand = Mock(return_value=[{"source_file": "ss.xlsx", "keyword": "cat feeder", "brand_query": "A",
                                "records": [{"ASIN": asin, "父ASIN": parent, "品牌": "A", "商品标题": "Cat Feeder"}]}])
    fetch = Mock(return_value=dict(page_selected_asin=asin, parent_asin=parent, page_brand="A",
                                   child_asins=[asin], title="Cat Feeder", price=29, listed_date_raw="2022-01-01"))
    verify = Mock(return_value=fetch)
    history = Mock(side_effect=[[dict(month="2024-02", asin=asin, parent_asin=parent, monthly_sales=n,
                                     child_sales_tier=f"{(n // 100) * 100}+",
                                     listed_date_raw="2022-01-01", price=29, variant_count=1)] for n in (150, 250)])
    traffic = Mock(return_value=[])
    monkeypatch.setattr(live, "run_live_sellersprite_expand", expand)
    monkeypatch.setattr(live, "make_step10_page_fetcher", verify)
    monkeypatch.setattr(live, "make_llm_relevance_reviewer", lambda *a, **k: lambda r: {"decision": "keep"})
    monkeypatch.setattr(live, "fetch_live_monthly_ss_records", history)
    monkeypatch.setattr(live, "fetch_live_monthly_traffic_records", traffic)
    for count, expected in enumerate((150, 250), 1):
        path = collect_after_review(ctx)
        assert path == monthly_path(root)
        for adapter in (expand, verify, history, traffic):
            assert adapter.call_count == count and adapter.call_args.kwargs["fresh"]
        assert fetch.call_count == count
        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        header, row = list(book["2024-02"].values)
        book.close()
        assert row[header.index("变体月销量")] == expected


def test_14_6_offline_tool_replays_specified_month(tmp_path, monkeypatch):
    from tools.brand_monthly_split.config import monthly_path
    root = tmp_path / "Demo-US-202610"
    task = TaskConfig.build(root.name, root, months=["2026-10"])
    work = task.out_dir
    work.mkdir(parents=True)
    cache = {"families_by_month": {"2026-10": {
        "P1": {"parent_asin": "P1", "parent_monthly_sales": 8, "children": [
            {"asin": "A1", "listed_date": "2025-11-05", "price": 12, "delivery": "FBA"},
        ]},
        "P2": {"parent_asin": "P2", "parent_monthly_sales": 0, "children": [
            {"asin": "A2", "child_sales_tier_raw": "100+"},
        ]},
    }}}
    (work / "monthly_valid_variants_with_traffic.json").write_text(json.dumps(cache), encoding="utf-8")
    monkeypatch.setattr("tools.brand_monthly_split.live_adapters.build_live_context", None)
    path = Path(run_isolated_pipeline(task, only="14.6")["14.6"]["files"]["monthly_workbook"])
    assert path == monthly_path(root)
    summary = json.loads((work / "estimate_summary.json").read_text(encoding="utf-8"))
    assert summary["reference_date"] == "2026-10-31"
    assert summary["month_summaries"][0]["kept_rows"] == 1
    assert summary["manual_row_count"] == 0
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    header, row = list(book["2026-10"].values)
    book.close()
    assert row[header.index("变体ASIN")] == "A1"
    assert row[header.index("新老品")] == "新品"
    assert row[header.index("变体月销量")] == 8


def test_14_1_brand_selection_new_old_60_cutoff_and_unknown_excluded(tmp_path):
    xlsx_path = tmp_path / "14_流量拆分/流量拆分数据-需人工补充.xlsx"
    # reference_date=2026-10-31: 2025-11-05 是 360天(新品), 2025-11-04 是 361天(老品)
    rows = [
        {"父ASIN": "P1", "变体ASIN": "N1", "品牌": "BrandNewA", "变体月销量": 70, "变体月销额": 700, "上架时间": "2025-11-05"},
        {"父ASIN": "P2", "变体ASIN": "N2", "品牌": "BrandNewB", "变体月销量": 30, "变体月销额": 1000, "上架时间": "2026-01-01"},
        {"父ASIN": "P3", "变体ASIN": "O1", "品牌": "BrandOldA", "变体月销量": 80, "变体月销额": 800, "上架时间": "2025-11-04"},
        {"父ASIN": "P4", "变体ASIN": "O2", "品牌": "BrandOldB", "变体月销量": 20, "变体月销额": 400, "上架时间": "2024-05-01"},
        {"父ASIN": "P5", "变体ASIN": "U1", "品牌": "BrandUnk", "变体月销量": 999, "变体月销额": 9999, "上架时间": ""},
        {"父ASIN": "P6", "变体ASIN": "E1", "品牌": "", "变体月销量": 500, "变体月销额": 5000, "上架时间": "2026-01-01"},
    ]
    _create_step14_workbook(xlsx_path, rows)

    out_dir = tmp_path / "14_品牌扩搜月度拆分"
    res = run_brand_selection(xlsx_path, out_dir, reference_date="2026-10-31", cum_threshold=0.60)
    wl = res["brand_whitelist"]
    brands = {b["brand"]: b for b in wl["brands"]}

    # 新品: 销量60%选 N1(70/100), 销额60%选 N2(1000/1700=58.8%不够60%) + N1 → 两品牌都入选
    # 老品: 销量60%选 O1(80/100), 销额60%选 O1(800/1200=66.7%) → BrandOldA 入选, BrandOldB 不入选
    # 未知生命周期 U1 不得参与筛选
    assert set(brands) == {"BrandNewA", "BrandNewB", "BrandOldA"}
    assert "BrandUnk" not in brands
    assert wl["stats"]["unknown_lifecycle"] == 1
    assert wl["stats"]["skipped_empty_brand"] == 1
    assert Path(res["files"]["cum_share_detail"]).is_file()
    assert Path(res["files"]["unknown_lifecycle"]).is_file()


def test_14_2_expand_batches_limit_and_provenance_fallback(tmp_path):
    brands = [f"B{i:02d}" for i in range(1, 23)]
    kws = ["kw1", "kw2", "kw3", "kw4"]

    batches = build_expand_batches(kws, brands, batch_limit=20, mode="auto")
    assert len(batches) == 2
    assert len(batches[0]["brands"]) == 20
    assert len(batches[1]["brands"]) == 2

    pairs = build_expand_batches(kws, brands, batch_limit=20, mode="pair")
    assert len(pairs) == 88

    # 缺少 keyword/brand_query 的批量导出应判定溯源不完整
    assert validate_batch_provenance([{"asin": "B000000001"}]) is False
    assert validate_batch_provenance([{"asin": "B000000001", "keyword": "kw1", "brand_query": "B01"}]) is True

    out_dir = tmp_path / "14_品牌扩搜月度拆分"
    ing = ingest_expand_exports(
        [
            {
                "source_file": "ss_batch_1.xlsx",
                "keyword": "cat feeder",
                "brand_query": "HWONMTE",
                "batch_id": "B001",
                "records": [
                    {"ASIN": "B0CRYHGHP5", "父ASIN": "B0CRYPT73J", "品牌": "HWONMTE", "商品标题": "Automatic Cat Feeder", "月销量": 3432, "子体销量": "2K+", "变体数": 8, "上架时间": "2024-03-12"},
                ],
            },
            {
                "source_file": "ss_batch_2.xlsx",
                "keyword": "automatic cat feeder",
                "brand_query": "HWONMTE",
                "batch_id": "B002",
                "records": [
                    {"ASIN": "B0CRYHGHP5", "父ASIN": "B0CRYPT73J", "品牌": "HWONMTE", "商品标题": "Automatic Cat Feeder"},
                ],
            },
        ],
        out_dir,
    )
    assert ing["raw_count"] == 2
    assert ing["unique_count"] == 1
    assert ing["duplicate_count"] == 1
    assert ing["provenance_complete"] is True
    assert ing["candidates"][0]["matched_keywords"] == ["cat feeder", "automatic cat feeder"]


def test_14_3_identity_verification_rules_and_llm_guardrail(tmp_path):
    scope = {
        "product_scope": "自动猫粮喂食器",
        "hard_exclude": ["cat litter box"],
        "related_title": ["cat feeder", "food dispenser"],
        "related_bullets": ["timed feeding"],
        "accessories": ["replacement bowl", "desiccant bag"],
        "consumables": ["desiccant"],
    }

    # 1. 页面改选：LLM 返回 keep 也不能推翻页面改选复核状态
    r_resel = verify_candidate_record(
        {"asin": "B0INPUT001", "brand_query": "BrandA", "title": "Automatic Cat Feeder"},
        product_scope=scope,
        page_snapshot={
            "page_selected_asin": "B0OTHER999",
            "parent_asin": "B0PARENT01",
            "child_asins": ["B0OTHER999"],
            "page_brand": "BrandA",
            "title": "Automatic Cat Feeder",
            "bullets": ["timed feeding"],
        },
        llm_reviewer=lambda _rec: {"decision": "keep", "reason": "强制通过测试"},
    )
    assert r_resel["asin_reselected"] is True
    assert r_resel["input_asin"] == "B0INPUT001"
    assert r_resel["page_selected_asin"] == "B0OTHER999"
    assert r_resel["status"] == "review"

    # 2. 品牌冲突排除
    r_brand = verify_candidate_record(
        {"asin": "B0BRAND002", "brand_query": "TargetBrand"},
        product_scope=scope,
        page_snapshot={"page_selected_asin": "B0BRAND002", "page_brand": "OtherBrand", "title": "Automatic Cat Feeder"},
    )
    assert r_brand["status"] == "excluded"
    assert "brand_conflict" in r_brand["flags"]

    # 3. Haul / 404 属于身份硬排除；配件词只作为疑点，未复核前进入 review。
    r_haul = verify_candidate_record(
        {"asin": "B0HAUL0003", "brand_query": "TargetBrand"},
        product_scope=scope,
        page_snapshot={"page_selected_asin": "B0HAUL0003", "page_brand": "TargetBrand", "title": "Cat Feeder", "is_haul": True},
    )
    assert r_haul["status"] == "excluded" and "haul" in r_haul["flags"]

    r_acc = verify_candidate_record(
        {"asin": "B0ACC00004", "brand_query": "TargetBrand"},
        product_scope=scope,
        page_snapshot={"page_selected_asin": "B0ACC00004", "page_brand": "TargetBrand", "title": "Stainless Steel Replacement Bowl for Cat Feeder"},
    )
    assert r_acc["status"] == "review"
    assert "irrelevant_or_accessory" in r_acc["flags"]

    # 4. 复用步骤10 HTML 解析（且按变体数=5 但页面仅2子体时绝不造假占位ASIN）
    html = """
    <html><body>
      <span id="productTitle">Smart Automatic Cat Feeder 4L</span>
      <div id="feature-bullets"><ul><li>Timed feeding schedule</li></ul></div>
      <a id="bylineInfo">Brand: HWONMTE</a>
      <script>
        P.register('twister-js-init-dpx-data', function() {
          return { dataToReturn: {"parentAsin":"B0CRYPT73J","currentAsin":"B0CRYHGHP5","dimensionToAsinMap":{"0_0":"B0CRYHGHP5","0_1":"B0CRY22222"}} };
        });
      </script>
    </body></html>
    """
    ver_res = run_identity_verification(
        [{"asin": "B0CRYHGHP5", "brand_query": "HWONMTE", "variant_count": 5, "page_snapshot": {"html": html}}],
        tmp_path / "14_品牌扩搜月度拆分",
        product_scope=scope,
    )
    assert len(ver_res["verified"]) == 1
    assert ver_res["verified"][0]["parent_asin"] == "B0CRYPT73J"
    assert set(ver_res["verified"][0]["child_asins"]) == {"B0CRYHGHP5", "B0CRY22222"}
    assert len(ver_res["parent_child_map"]["B0CRYPT73J"]["children"]) == 2


def test_14_3_bullet_only_feature_is_a_hint_and_llm_can_keep():
    scope = {
        "product_scope": "自动猫粮喂食器",
        "hard_exclude": ["camera"],
        "related_title": ["automatic cat feeder"],
    }
    seen = []
    result = verify_candidate_record(
        {"asin": "B0CAMERA01", "brand_query": "BrandA"},
        product_scope=scope,
        page_snapshot={
            "page_selected_asin": "B0CAMERA01",
            "page_brand": "BrandA",
            "category_path": "Pet Supplies > Feeding & Watering Supplies > Automatic Feeders",
            "title": "Automatic Cat Feeder with WiFi",
            "bullets": ["Built-in camera lets you check your pet during meals."],
        },
        llm_reviewer=lambda rec: seen.append(rec) or {"decision": "keep", "reason": "摄像头是喂食器功能"},
    )
    assert result["status"] == "verified"
    assert result["llm_decision"] == "keep"
    assert "scope_term_bullets_only" not in result["flags"]
    assert "llm_rescued_from_rule" in result["flags"]
    assert "不代表标题与五点矛盾" in seen[0]["rule_hint"]


def test_14_3_resume_retries_cached_llm_failures(tmp_path):
    import json

    out_dir = tmp_path / "14_品牌扩搜月度拆分"
    out_dir.mkdir()
    failed = {
        "input_asin": "B0RETRYCK1",
        "page_selected_asin": "B0RETRYCK1",
        "asin": "B0RETRYCK1",
        "parent_asin": "B0RETRYCK1",
        "child_asins": ["B0RETRYCK1"],
        "target_brand": "BrandA",
        "page_brand": "BrandA",
        "title": "Automatic Cat Feeder with Camera",
        "bullets": "",
        "status": "review",
        "flags": ["irrelevant_or_accessory"],
        "reason": "LLM复核失败，转人工复核: TimeoutError",
        "llm_decision": "review",
        "llm_reason": "LLM复核重试3次仍失败，转人工复核: TimeoutError",
    }
    (out_dir / "verify_checkpoint.jsonl").write_text(
        json.dumps(failed, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    calls = []

    result = run_identity_verification(
        [{"asin": "B0RETRYCK1", "brand_query": "BrandA"}],
        out_dir,
        product_scope={"product_scope": "自动猫粮喂食器", "hard_exclude": ["camera"]},
        llm_reviewer=lambda _rec: calls.append("called") or {
            "decision": "keep", "reason": "摄像头是喂食器功能"
        },
        resume=True,
    )
    assert calls == ["called"]
    assert result["verified"][0]["llm_decision"] == "keep"
    assert result["verified"][0]["status"] == "verified"


def test_14_3_old_checkpoint_llm_keep_clears_legacy_conflict_flag():
    result = _normalize_cached_llm_keep({
        "status": "review",
        "llm_decision": "keep",
        "flags": ["title_bullet_conflict"],
        "reason": "标题与五点疑似冲突(五点含 camera)",
    })
    assert result["status"] == "verified"
    assert "title_bullet_conflict" not in result["flags"]
    assert "llm_rescued_from_rule" in result["flags"]


def test_14_3_llm_reviewer_retries_transient_failures(monkeypatch):
    from types import SimpleNamespace
    import tools.brand_monthly_split.live_adapters as la_mod

    class FlakyLLM:
        def __init__(self):
            self.calls = 0

        def chat_json(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls < 3:
                raise TimeoutError("temporary network failure")
            return {"decision": "keep", "reason": "核心商品带摄像头功能"}

    fake_llm = FlakyLLM()
    monkeypatch.setattr(la_mod.time, "sleep", lambda _delay: None)
    reviewer = la_mod.make_llm_relevance_reviewer(
        SimpleNamespace(llm=lambda: fake_llm),
        {"product_scope": "自动猫粮喂食器"},
    )
    result = reviewer({"asin": "B0RETRY01", "title": "Automatic Cat Feeder", "bullets": "Camera"})
    assert fake_llm.calls == 3
    assert result["decision"] == "keep"


def test_14_4_history_restore_handles_parent_switch_future_listing_and_incomplete(tmp_path):
    verified = [
        {"asin": "B0CRYHGHP5", "parent_asin": "B0DXZVKL4R", "page_brand": "HWONMTE", "title": "Feeder A", "listed_date_raw": "2024-03-12"},
        {"asin": "B0NEWCHILD", "parent_asin": "B0DXZVKL4R", "page_brand": "HWONMTE", "title": "Feeder B", "listed_date_raw": "2026-09-10"},
    ]
    # 模拟用户截图真实场景：2026-08 父ASIN=B0CRYPT73J(变体数8)、2026-09 换父ASIN=B0DXZVKL4R(变体数5)
    # 且 B0NEWCHILD 2026-09-10 才上架，不能进 2026-08
    ss_rows = [
        {"month": "2026-08", "asin": "B0CRYHGHP5", "parent_asin": "B0CRYPT73J", "monthly_sales": 3432, "child_sales_tier": "2K+", "variant_count": 8, "traffic_count": 120, "listed_date_raw": "2024-03-12"},
        {"month": "2026-09", "asin": "B0CRYHGHP5", "parent_asin": "B0DXZVKL4R", "monthly_sales": 2574, "child_sales_tier": "1K+", "variant_count": 5, "traffic_count": 90, "listed_date_raw": "2024-03-12"},
        {"month": "2026-09", "asin": "B0NEWCHILD", "parent_asin": "B0DXZVKL4R", "monthly_sales": 2574, "child_sales_tier": "300+", "variant_count": 5, "traffic_count": 30, "listed_date_raw": "2026-09-10"},
    ]

    res = run_history_restore(verified, ss_rows, ["2026-08", "2026-09"], tmp_path / "14_品牌扩搜月度拆分")
    by_m = res["data"]["families_by_month"]

    # 2026-08 使用历史父 B0CRYPT73J，仅 B0CRYHGHP5 有效（B0NEWCHILD 未上架），variant_count=8 > 1 → 成员不完整
    assert "B0CRYPT73J" in by_m["2026-08"]
    fam_08 = by_m["2026-08"]["B0CRYPT73J"]
    assert fam_08["parent_source"] == "historical_ss"
    assert [c["asin"] for c in fam_08["children"]] == ["B0CRYHGHP5"]
    assert fam_08["member_completeness"] == "incomplete"

    # 2026-09 自动切换到新父 B0DXZVKL4R，两子体都有效，变体数=5 > 2 → 标记不完整且不虚构占位
    fam_09 = by_m["2026-09"]["B0DXZVKL4R"]
    assert {c["asin"] for c in fam_09["children"]} == {"B0CRYHGHP5", "B0NEWCHILD"}
    assert fam_09["member_completeness"] == "incomplete"


def test_14_4_backfills_listed_date_across_12_months(tmp_path):
    # 2025-11 导出缺少上架时间，但 2026-08 有上架时间 → 2025-11 自动全量补充，且尚未到上架月的将来款仍拦截
    verified = [
        {"asin": "A_BACKFILL", "parent_asin": "P1", "page_brand": "BrandA", "title": "Feeder", "listed_date_raw": ""},
        {"asin": "A_FUTURE", "parent_asin": "P1", "page_brand": "BrandA", "title": "Feeder New", "listed_date_raw": ""},
    ]
    ss_rows = [
        {"month": "2025-11", "asin": "A_BACKFILL", "parent_asin": "P1", "monthly_sales": 200, "child_sales_tier": "100+", "variant_count": 2, "listed_date_raw": ""},
        {"month": "2026-08", "asin": "A_BACKFILL", "parent_asin": "P1", "monthly_sales": 300, "child_sales_tier": "300+", "variant_count": 2, "listed_date_raw": "2024-03-12"},
        {"month": "2026-05", "asin": "A_FUTURE", "parent_asin": "P1", "monthly_sales": 250, "child_sales_tier": "100+", "variant_count": 2, "listed_date_raw": "2026-03-15"},
    ]
    res = run_history_restore(verified, ss_rows, ["2025-11", "2026-05", "2026-08"], tmp_path / "14_品牌扩搜月度拆分")
    by_m = res["data"]["families_by_month"]

    ch_nov = by_m["2025-11"]["P1"]["children"][0]
    assert ch_nov["asin"] == "A_BACKFILL"
    assert ch_nov["listed_date"] == "2024-03-12"
    assert ch_nov["listed_source"] == "ss_12m_backfill:2026-08"
    assert ch_nov["listed_date_backfilled"] is True

    # A_FUTURE 2026-03-15 上架，虽然在 2025-11 时全量补充了日期，但必须因晚于 2025-11 月末被正确拦截，只在 2026-05 进入
    nov_asins = [c["asin"] for c in by_m["2025-11"]["P1"]["children"]]
    assert "A_FUTURE" not in nov_asins
    may_asins = {c["asin"] for c in by_m["2026-05"]["P1"]["children"]}
    assert may_asins == {"A_BACKFILL", "A_FUTURE"}


def test_14_6_plan_e_math_tiers_rounding_and_12m_workbook(tmp_path):
    assert parse_sales_tier("2K+") == (2000.0, "2K+")
    assert parse_sales_tier("300+") == (300.0, "300+")
    assert parse_sales_tier("100+") == (100.0, "100+")
    assert parse_sales_tier("-") == (None, "")
    assert largest_remainder_round([33.4, 33.4, 33.2], 100) == [33, 33, 34] or sum(largest_remainder_round([33.4, 33.4, 33.2], 100)) == 100

    # 1. 双信号 30/70 + 取整精确配平
    children_dual = [
        {"asin": "C1", "traffic_count": 60, "child_sales_tier_raw": "300+", "tier_month": "2026-08"},
        {"asin": "C2", "traffic_count": 40, "child_sales_tier_raw": "100+", "tier_month": "2026-08"},
    ]
    r_dual = estimate_family_month(children_dual, 100)
    assert r_dual["status"] == "plan_e_30_70"
    assert sum(r["estimated_sales"] for r in r_dual["rows"]) == 100
    # C1 分数 = 0.3*(0.6) + 0.7*(0.75) = 0.18 + 0.525 = 0.705 → 71 or 70
    by_a = {r["asin"]: r["estimated_sales"] for r in r_dual["rows"]}
    assert by_a["C1"] == 71 and by_a["C2"] == 29

    # 2. 单信号缺失（仅有档位 → 权重 100% 归一化到档位）
    r_single = estimate_family_month(
        [
            {"asin": "C1", "traffic_count": None, "child_sales_tier_raw": "300+"},
            {"asin": "C2", "traffic_count": None, "child_sales_tier_raw": "100+"},
        ],
        100,
    )
    assert r_single["status"] == "single_tier_only"
    assert {r["asin"]: r["estimated_sales"] for r in r_single["rows"]} == {"C1": 75, "C2": 25}

    # 3. 双信号缺失等权兜底，单月 0 销量保留并进入审计。
    r_eq = estimate_family_month(
        [
            {"asin": "C1", "traffic_count": None, "child_sales_tier_raw": ""},
            {"asin": "C2", "traffic_count": None, "child_sales_tier_raw": ""},
            {"asin": "C3", "traffic_count": None, "child_sales_tier_raw": ""},
        ],
        2,
    )
    assert r_eq["status"] == "equal_weight_fallback"
    assert [row["estimated_sales"] for row in r_eq["rows"]] == [1, 1, 0]
    assert any(a["status"].startswith("kept_zero_sales") for a in r_eq["audit"])

    # 4. 父体0销量/缺失不当0
    assert [r["estimated_sales"] for r in estimate_family_month(children_dual, 0)["rows"]] == [0, 0]
    assert estimate_family_month(children_dual, None)["status"] == "missing_parent_sales"

    # 5. 端到端 12 个月工作簿输出（列名与步骤14 AI已补充完全一致）
    cat = "Automatic Cat Feeders-US-202608"
    cat_root = tmp_path / cat
    step14_cols = _create_step14_workbook(
        cat_root / "14_流量拆分/流量拆分数据-需人工补充.xlsx",
        [
            {"父ASIN": "P1", "变体ASIN": "B0CRYHGHP5", "品牌": "HWONMTE", "变体月销量": 100, "变体月销额": 3999, "上架时间": "2024-03-12"},
        ],
    )
    (cat_root / f"{cat}-used-keywords.txt").write_text("[核心大词]\ncat feeder\n", encoding="utf-8")
    (cat_root / f"filter-{cat}-prompt.json").write_text(
        json.dumps({"产品": "自动喂食器", "related_title": ["cat feeder"]}, ensure_ascii=False),
        encoding="utf-8",
    )

    cfg = TaskConfig.build(cat, cat_root, reference_date="2026-10-31")
    out_full = run_isolated_pipeline(
        cfg,
        expand_sources=[{
            "source_file": "ss.xlsx",
            "keyword": "cat feeder",
            "brand_query": "HWONMTE",
            "records": [{"ASIN": "B0CRYHGHP5", "父ASIN": "B0CRYPT73J", "品牌": "HWONMTE", "商品标题": "Automatic Cat Feeder"}],
        }],
        monthly_ss_records=[
            {"month": "2026-08", "asin": "B0CRYHGHP5", "parent_asin": "B0CRYPT73J", "monthly_sales": 100, "child_sales_tier": "2K+", "variant_count": 1, "traffic_count": 50, "listed_date_raw": "2024-03-12", "price": 39.99},
            {"month": "2026-09", "asin": "B0CRYHGHP5", "parent_asin": "B0DXZVKL4R", "monthly_sales": 0, "child_sales_tier": "1K+", "variant_count": 1, "traffic_count": 30, "listed_date_raw": "2024-03-12", "price": 39.99},
        ],
        llm_reviewer=lambda _r: {"decision": "keep", "reason": "离线测试"},
    )

    wb_path = Path(out_full["14.6"]["files"]["monthly_workbook"])
    wb = openpyxl.load_workbook(wb_path, read_only=True)
    assert wb.sheetnames == sales_window("202610")[0]
    assert list(next(wb["2026-08"].iter_rows(values_only=True))) == step14_cols
    rows_08 = list(wb["2026-08"].iter_rows(values_only=True))[1:]
    assert len(rows_08) == 1
    # 活跃变体的单月零销必须保留，历史档位不能把父体零销量修正成正销量。
    rows_09 = list(wb["2026-09"].iter_rows(values_only=True))[1:]
    assert len(rows_09) == 1
    assert rows_09[0][step14_cols.index("变体月销量")] == 0
    wb.close()

    # 校验断点状态文件独立落盘且全部 DONE
    store = SubtaskStateStore(cfg.out_dir)
    for sid in ("14.1", "14.2", "14.3", "14.4", "14.5", "14.6"):
        assert store.is_done(sid)
    # resume=True 下再次运行应直接跳过已完成步骤；only="14.6" 可单跑 14.6
    re_run = run_isolated_pipeline(cfg, resume=True)
    assert re_run == {}
    only_res = run_isolated_pipeline(cfg, only="14.6")
    assert "14.6" in only_res

    # 2026-12-24: 14.x 日志已并入主 pipeline-progress.log，不再另写 run.log。
    run_log_path = Path(cfg.cat_root) / "20_备份与监控" / "pipeline-progress.log"
    assert run_log_path.is_file()
    assert not (cfg.out_dir / "run.log").exists()
    log_txt = run_log_path.read_text(encoding="utf-8")
    for tag in ("[RUNNER]", "[14.1]", "[14.2]", "[14.3]", "[14.4]", "[14.5]", "[14.6]"):
        assert tag in log_txt


def test_live_adapters_step10_cache_and_mcp_monthly_fetch(tmp_path):
    from types import SimpleNamespace
    import steps.step10_variants as s10_mod
    from tools.brand_monthly_split.live_adapters import (
        fetch_live_monthly_ss_records,
        make_step10_page_fetcher,
    )

    cat = "TestLive-US-202608"
    cat_root = tmp_path / cat
    cat_root.mkdir()
    out_dir = cat_root / "14_品牌扩搜月度拆分"

    # 1. 步骤10缓存命中 + 未命中走 _fetch_one 兜底（含 404 跳过）
    (cat_root / f"{cat}-results.jsonl").write_text(
        json.dumps({
            "request_asin": "B0CACHED01",
            "ok": True,
            "parent_asin": "B0PARENT01",
            "variant_asins": ["B0CACHED01", "B0CACHED02"],
            "title": "Cached Feeder",
            "bullets": ["Timed"],
            "final_url": "https://www.amazon.com/dp/B0CACHED01",
        }, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    calls_http = []
    orig_fetch_one = s10_mod.Step10Variants._fetch_one

    def _fake_fetch_one(self, ctx, http, asin, attempts=4):
        calls_http.append(asin)
        if asin == "B0MISSING4":
            return {"request_asin": asin, "ok": False, "status": "skipped_page_not_found"}
        return {
            "request_asin": asin,
            "ok": True,
            "parent_asin": "B0LIVEP01",
            "variant_asins": [asin],
            "title": "Live Feeder",
            "bullets": ["App Control"],
            "final_url": f"https://www.amazon.com/dp/{asin}",
        }

    class _FakeMCP:
        def __init__(self):
            self.calls = []

        def competitor_lookup(self, month, chunk):
            self.calls.append((month, list(chunk)))
            return [
                {
                    "asin": a,
                    "parentAsin": "B0HISTP1",
                    "units": 200,
                    "subUnits": "300+",
                    "variationCount": 2,
                    "availableDate": 1710201600000,
                    "price": 39.99,
                    "trafficKeywords": 45,
                }
                for a in chunk
            ]

    fake_mcp = _FakeMCP()
    fake_ctx = SimpleNamespace(
        config={"SITE": "美国", "COMPETITOR_MONTH": ""},
        http=lambda: object(),
        mcp=lambda: fake_mcp,
    )

    s10_mod.Step10Variants._fetch_one = _fake_fetch_one
    try:
        fetcher = make_step10_page_fetcher(fake_ctx, cat_root, cat)
        s_cached = fetcher("B0CACHED01")
        assert s_cached["relation_source"] == "step10_local_cache"
        assert s_cached["parent_asin"] == "B0PARENT01"

        s_live = fetcher("B0LIVEDP01")
        assert s_live["relation_source"] == "step10_live_http"
        assert s_live["parent_asin"] == "B0LIVEP01"

        s_404 = fetcher("B0MISSING4")
        assert s_404["status_code"] == 404
        assert calls_http == ["B0LIVEDP01", "B0MISSING4"]
    finally:
        s10_mod.Step10Variants._fetch_one = orig_fetch_one

    # 2. 网页按月导出（不走 MCP 兜底）+ 二次调用命中本地月度缓存
    from tools.brand_monthly_split import live_adapters as _la
    browser_calls = []
    def _fake_browser_exports(_ctx, pending_months, _out_dir, *, log=None, fresh=False, on_month_done=None):
        browser_calls.append({m: list(v) for m, v in pending_months.items()})
        return {
            m: [
                {
                    "asin": a,
                    "parent_asin": "B0HISTP1",
                    "month": m,
                    "monthly_sales": 200.0,
                    "child_sales_tier": "300+",
                    "variation_count": 2,
                    "price": 39.99,
                }
                for a in asins_m
            ]
            for m, asins_m in pending_months.items()
        }
    orig_browser_exports = _la._browser_month_exports
    _la._browser_month_exports = _fake_browser_exports
    try:
        recs1 = fetch_live_monthly_ss_records(fake_ctx, ["B0CACHED01", "B0LIVEDP01"], ["2026-08", "2026-09"], out_dir)
        assert len(recs1) == 4
        assert len(browser_calls) == 1
        assert len(fake_mcp.calls) == 0  # 已移除 MCP 兜底，不再调用 MCP
        assert recs1[0]["child_sales_tier"] == "300+"
        assert recs1[0]["parent_asin"] == "B0HISTP1"

        recs2 = fetch_live_monthly_ss_records(fake_ctx, ["B0CACHED01", "B0LIVEDP01"], ["2026-08", "2026-09"], out_dir)
        assert len(recs2) == 4
        assert len(browser_calls) == 1  # 命中缓存，不再重复导出
        assert len(fake_mcp.calls) == 0
    finally:
        _la._browser_month_exports = orig_browser_exports


def test_load_local_monthly_traffic_dir_and_dedup(tmp_path):
    from tools.brand_monthly_split.live_adapters import load_local_monthly_traffic_dir

    tr_dir = tmp_path / "monthly_traffic"
    tr_dir.mkdir()

    # 1. Excel 含 "全部流量词" 与同月重复变体，保留更大者
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["父ASIN", "变体ASIN", "全部流量词", "流量词"])
    ws.append(["B0P1", "B0C1", 15, "cat feeder"])
    ws.append(["B0P1", "B0C1", 60, "automatic cat feeder, cat feeder"])
    ws.append(["B0P1", "B0C2", 40, "timed feeder"])
    wb.save(tr_dir / "2026-08.xlsx")
    wb.close()

    # 2. JSON {"items": [...]} 含 "流量词数"
    (tr_dir / "2026-09.json").write_text(
        json.dumps({"items": [{"变体ASIN": "B0C1", "父ASIN": "B0P1", "流量词数": 25}]}, ensure_ascii=False),
        encoding="utf-8",
    )

    # 3. 子目录 <YYYY-MM>/合并-*.xlsx
    sub_m = tr_dir / "2026-10"
    sub_m.mkdir()
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.append(["父ASIN", "子ASIN", "流量词数"])
    ws2.append(["B0P1", "B0C2", 88])
    wb2.save(sub_m / "合并-2026-10.xlsx")
    wb2.close()

    recs = load_local_monthly_traffic_dir(tr_dir)
    by_ma = {(r["month"], r["asin"]): r for r in recs}
    assert by_ma[("2026-08", "B0C1")]["traffic_count"] == 60.0
    assert by_ma[("2026-08", "B0C1")]["traffic_words"] == "automatic cat feeder, cat feeder"
    assert by_ma[("2026-08", "B0C2")]["traffic_count"] == 40.0
    assert by_ma[("2026-09", "B0C1")]["traffic_count"] == 25.0
    assert by_ma[("2026-10", "B0C2")]["traffic_count"] == 88.0


def test_step14_5_merges_monthly_traffic_into_14_6_plan_e(tmp_path):
    cat = "Automatic Cat Feeders-US-202608"
    cat_root = tmp_path / cat
    cols = _create_step14_workbook(
        cat_root / "14_流量拆分/流量拆分数据-需人工补充.xlsx",
        [
            {"父ASIN": "P1", "变体ASIN": "B0CHILD001", "品牌": "HWONMTE", "变体月销量": 100, "变体月销额": 3999, "上架时间": "2024-03-12"},
        ],
    )
    (cat_root / f"{cat}-used-keywords.txt").write_text("[核心大词]\ncat feeder\n", encoding="utf-8")
    (cat_root / f"filter-{cat}-prompt.json").write_text(
        json.dumps({"产品": "自动喂食器", "related_title": ["cat feeder"]}, ensure_ascii=False),
        encoding="utf-8",
    )

    cfg = TaskConfig.build(cat, cat_root, reference_date="2026-10-31", months=["2026-08"])
    out = run_isolated_pipeline(
        cfg,
        expand_sources=[{
            "source_file": "ss.xlsx",
            "keyword": "cat feeder",
            "brand_query": "HWONMTE",
            "records": [{"ASIN": "B0CHILD001", "父ASIN": "B0PARENT01", "品牌": "HWONMTE", "商品标题": "Automatic Cat Feeder"}],
        }],
        page_fetcher=lambda asin: {
            "page_selected_asin": asin,
            "parent_asin": "B0PARENT01",
            "child_asins": ["B0CHILD001", "B0CHILD002"],
            "page_brand": "HWONMTE",
            "title": "Automatic Cat Feeder",
            "bullets": ["Timed feeding"],
        },
        monthly_ss_records=[
            {"month": "2026-08", "asin": "B0CHILD001", "parent_asin": "B0PARENT01", "monthly_sales": 100, "child_sales_tier": "300+", "variant_count": 2, "listed_date_raw": "2024-03-12", "price": 39.99},
            {"month": "2026-08", "asin": "B0CHILD002", "parent_asin": "B0PARENT01", "monthly_sales": 100, "child_sales_tier": "100+", "variant_count": 2, "listed_date_raw": "2024-03-12", "price": 39.99},
        ],
        monthly_traffic_records=[
            {"month": "2026-08", "asin": "B0CHILD001", "parent_asin": "B0PARENT01", "traffic_count": 60, "traffic_words": "cat feeder, auto feeder"},
            {"month": "2026-08", "asin": "B0CHILD002", "parent_asin": "B0PARENT01", "traffic_count": 40, "traffic_words": "small cat feeder"},
        ],
        llm_reviewer=lambda _r: {"decision": "keep", "reason": "离线测试"},
    )

    assert Path(out["14.5"]["files"]["monthly_valid_variants_with_traffic"]).is_file()
    assert Path(out["14.5"]["files"]["monthly_traffic_csv"]).is_file()
    assert out["14.5"]["stats"]["2026-08"]["ss_traffic_month"] == 2

    # 14.6 应命中 plan_e_30_70 (C1=0.3*0.6 + 0.7*0.75 = 70.5 → 71, C2=29) 且导出表包含流量词与流量词数
    wb_aud = openpyxl.load_workbook(out["14.6"]["files"]["audit_workbook"], read_only=True)
    aud_rows = list(wb_aud["审计明细"].iter_rows(values_only=True))
    aud_hdr = aud_rows[0]
    by_child = {dict(zip(aud_hdr, r))["child_asin"]: dict(zip(aud_hdr, r)) for r in aud_rows[1:]}
    wb_aud.close()
    assert by_child["B0CHILD001"]["status"] == "kept|plan_e_30_70"
    assert by_child["B0CHILD001"]["rounded_sales"] == 71
    assert by_child["B0CHILD002"]["rounded_sales"] == 29

    wb_main = openpyxl.load_workbook(out["14.6"]["files"]["monthly_workbook"], read_only=True)
    m_rows = list(wb_main["2026-08"].iter_rows(values_only=True))
    wb_main.close()
    assert m_rows[0] == tuple(cols)
    main_by_a = {dict(zip(cols, r))["变体ASIN"]: dict(zip(cols, r)) for r in m_rows[1:]}
    assert main_by_a["B0CHILD001"]["流量词数"] == 60
    assert main_by_a["B0CHILD001"]["流量词"] == "cat feeder, auto feeder"
    assert main_by_a["B0CHILD002"]["流量词数"] == 40


def test_fetch_live_monthly_traffic_reuses_step11_and_cache(tmp_path):
    from types import SimpleNamespace
    import steps.step11_traffic_source as s11_mod
    from tools.brand_monthly_split.live_adapters import fetch_live_monthly_traffic_records

    cat = "TestTraffic-US-202608"
    cat_root = tmp_path / cat
    step11_dir = cat_root / "11_查流量来源"
    step11_dir.mkdir(parents=True)
    out_dir = cat_root / "14_品牌扩搜月度拆分"

    # 步骤11同月已跑完父ASIN: B0P1（有结果）与 B0P_COVERED（已在 parents.txt 查询过）
    (cat_root / f"{cat}-parents.txt").write_text("B0P1\nB0P_COVERED\n", encoding="utf-8")
    wb11 = openpyxl.Workbook()
    ws11 = wb11.active
    ws11.append(["父ASIN", "变体ASIN", "全部流量词"])
    ws11.append(["B0P1", "B0C1", 55])
    wb11.save(step11_dir / "合并-11_查流量来源.xlsx")
    wb11.close()

    real_calls = []
    orig_run_real = s11_mod.Step11TrafficSource._run_real

    def _fake_run_real(self, ctx, groups, site, month, timeout, screenshot_every, download_dir):
        real_calls.append((site, month, [list(g) for g in groups]))
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["父ASIN", "变体ASIN", "全部流量词", "流量词"])
        for g in groups:
            for pa in g:
                ws.append([pa, f"{pa}_CH", 77, "kw_live"])
        wb.save(Path(download_dir) / f"mock-{month}.xlsx")
        wb.close()
        self._completed_names = {f"mock-{month}.xlsx"}

    fake_ctx = SimpleNamespace(
        config={"CAT": cat, "SITE": "美国", "TRAFFIC_MONTH": "2026-08", "BATCH_PARENT": 20, "DOWNLOAD_TIMEOUT": 60},
        dry_run=False,
        log=SimpleNamespace(info=lambda *_a, **_k: None, warning=lambda *_a, **_k: None, error=lambda *_a, **_k: None),
    )

    s11_mod.Step11TrafficSource._run_real = _fake_run_real
    try:
        recs1 = fetch_live_monthly_traffic_records(
            fake_ctx,
            {
                "2026-08": ["B0P1", "B0P_COVERED", "B0P_NEW"],
                "2026-09": ["B0P1"],
            },
            ["2026-08", "2026-09"],
            out_dir,
            cat_root=cat_root,
        )
        # 2026-08 只补查未被步骤11覆盖的 B0P_NEW；2026-09 全查 B0P1
        assert real_calls == [
            ("美国", "2026-08", [["B0P_NEW"]]),
            ("美国", "2026-09", [["B0P1"]]),
        ]
        by_ma = {(r["month"], r["asin"]): r for r in recs1}
        assert by_ma[("2026-08", "B0C1")]["traffic_count"] == 55.0
        assert by_ma[("2026-08", "B0P_NEW_CH")]["traffic_count"] == 77.0
        assert by_ma[("2026-09", "B0P1_CH")]["traffic_words"] == "kw_live"

        # 二次调用全部命中 14_5_monthly_traffic/<month>.json 缓存，不再调 _run_real
        recs2 = fetch_live_monthly_traffic_records(
            fake_ctx,
            {"2026-08": ["B0P1", "B0P_COVERED", "B0P_NEW"], "2026-09": ["B0P1"]},
            ["2026-08", "2026-09"],
            out_dir,
            cat_root=cat_root,
        )
        assert len(recs2) == len(recs1)
        assert len(real_calls) == 2
    finally:
        s11_mod.Step11TrafficSource._run_real = orig_run_real


def test_extract_parents_prunes_single_and_zero_sales():
    from tools.brand_monthly_split.s14_5_traffic import extract_parents_by_month

    mv = {
        "families_by_month": {
            "2026-08": {
                "P_MULTI_POS": {"parent_monthly_sales": 120, "children": [{"asin": "C1"}, {"asin": "C2"}]},
                "P_SINGLE_POS": {"parent_monthly_sales": 500, "children": [{"asin": "C3"}]},
                "P_MULTI_ZERO": {"parent_monthly_sales": 0, "children": [{"asin": "C4"}, {"asin": "C5"}]},
                "P_MULTI_NONE": {"parent_monthly_sales": None, "children": [{"asin": "C6"}, {"asin": "C7"}]},
            },
            "2026-09": {
                "P_NEW_MULTI": {"parent_monthly_sales": 50, "children": [{"asin": "C8"}, {"asin": "C9"}]},
            },
        }
    }
    pruned = extract_parents_by_month(mv, ["2026-08", "2026-09"])
    assert pruned == {
        "2026-08": ["P_MULTI_POS"],
        "2026-09": ["P_NEW_MULTI"],
    }
    unpruned = extract_parents_by_month(
        mv, ["2026-08", "2026-09"], multi_variant_only=False, positive_sales_only=False
    )
    assert set(unpruned["2026-08"]) == {"P_MULTI_POS", "P_SINGLE_POS", "P_MULTI_ZERO", "P_MULTI_NONE"}


def test_llm_relevance_reviewer_logs_and_falls_back_to_review():
    from types import SimpleNamespace
    from tools.brand_monthly_split.live_adapters import make_llm_relevance_reviewer

    logs: list[str] = []

    class _FailLLM:
        def __init__(self):
            self.calls = 0

        def chat_json(self, *args, **kwargs):
            self.calls += 1
            raise RuntimeError("rate limit exhausted after retries")

    fail_llm = _FailLLM()
    ctx = SimpleNamespace(llm=lambda: fail_llm)
    reviewer = make_llm_relevance_reviewer(ctx, {"product_scope": "自动猫粮喂食器"}, log=logs.append)
    res = reviewer({"asin": "B0FAILTEST", "page_brand": "BrandA", "title": "Cat Feeder", "bullets": ""})
    assert res["decision"] == "review"
    assert fail_llm.calls == 3
    assert "LLM复核重试3次仍失败" in res["reason"]
    assert sum("后重试" in line for line in logs) == 2
    assert any("B0FAILTEST" in line and "LLM复核重试耗尽" in line for line in logs)


def test_14_4_browser_month_exports_switches_backup_account_on_quota(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import steps._ss_accounts as ss_acc
    import steps.step12_competitor_submit as s12_mod
    import steps.step13_competitor_download as s13_mod
    from tools.brand_monthly_split.live_adapters import _browser_month_exports

    out_dir = tmp_path / "14_品牌扩搜月度拆分"
    export_dir = out_dir / "14_4_raw_exports"
    logs: list[str] = []
    submitted: list[tuple[str, str]] = []
    cur_acct = {"name": ""}

    class _FakeBrowser:
        def __init__(self, acct_name: str):
            self.acct_name = acct_name
        def __enter__(self):
            cur_acct["name"] = self.acct_name
            return self
        def __exit__(self, *args):
            return False
        def new_page(self):
            return object()
        def set_download_dir(self, page, path):
            return None

    class _Cfg:
        def __init__(self):
            self.data = {"SITE": "美国", "COMPETITOR_MONTH": "2026-10"}
        def get(self, k, default=None):
            return self.data.get(k, default)
        def set(self, k, v):
            self.data[k] = v

    ctx = SimpleNamespace(
        config=_Cfg(),
        paths=SimpleNamespace(profile_ss_backup=lambda idx: tmp_path / f"b{idx}"),
        browser=lambda kind, **kw: _FakeBrowser("backup" if kw.get("use_cdp") is False else "main"),
    )

    monkeypatch.setattr(ss_acc, "account_plan", lambda _c: [
        {"kind": "main", "account": "main@test", "note": "主号"},
        {"kind": "backup", "index": 1, "account": "bak@test", "note": "备1"},
    ])
    monkeypatch.setattr(ss_acc, "wait_until_window", lambda _ctx, log_fn, cfg=None: log_fn("窗口已就绪"))
    monkeypatch.setattr(ss_acc, "login_as_account", lambda b, page, acct: page)

    def _fake_submit(self, _ctx, _b, _page, site, chunk, is_first_group=False):
        m = _ctx.config.get("COMPETITOR_MONTH")
        if m == "2026-07":
            raise RuntimeError("网络抖动单月失败")
        if cur_acct["name"] == "main" and m == "2026-09":
            raise ss_acc.QuotaExhausted("当天剩余0次")
        task = f"task-{cur_acct['name']}-{m}"
        submitted.append((cur_acct["name"], m))
        return task

    def _fake_download(self, _ctx, _b, _page, dl_dir, tasks, earliest, latest):
        for t in tasks:
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["ASIN", "父ASIN", "月销量", "子体销量", "变体数"])
            ws.append([f"A_{t['month']}", "P1", 100, "100+", 2])
            wb.save(Path(dl_dir) / f"{t['task_name']}.xlsx")
            wb.close()

    monkeypatch.setattr(s12_mod.Step12CompetitorSubmit, "_submit_group_real", _fake_submit)
    monkeypatch.setattr(s13_mod.Step13CompetitorDownload, "_download_real", _fake_download)
    monkeypatch.setattr(s13_mod.Step13CompetitorDownload, "_extract_zips", lambda self, _c, _d: None)

    # 1) 正常主备切换：2026-08 主号完成；2026-09 主号耗尽配额后由备1完成
    out = _browser_month_exports(
        ctx,
        {"2026-08": ["P1"], "2026-09": ["P1"]},
        out_dir,
        log=logs.append,
    )
    assert ("main", "2026-08") in submitted
    assert ("backup", "2026-09") in submitted
    assert out["2026-08"][0]["asin"] == "A_2026-08"
    assert out["2026-09"][0]["asin"] == "A_2026-09"
    assert any("配额耗尽" in l and "切换下一账号" in l for l in logs)

    # 2) 单月异常不得静默跳过标 DONE，必须显式抛出 StepFailedError
    import pytest
    from core.errors import StepFailedError
    with pytest.raises(StepFailedError, match="2026-07"):
        _browser_month_exports(
            ctx,
            {"2026-07": ["P1"], "2026-08": ["P1"]},
            out_dir,
            log=logs.append,
        )


def test_14_4_excludes_14_3_excluded_and_irrelevant_historical_siblings(tmp_path):
    scope = {
        "product_scope": "自动猫粮喂食器",
        "hard_exclude": ["water fountain", "slow feeder bowl"],
        "related_title": ["automatic cat feeder", "gravity feeder"],
        "accessories": ["replacement bowl"],
        "consumables": ["desiccant"],
    }
    verified = [
        {"asin": "B0FEEDER01", "parent_asin": "P1", "page_brand": "BrandA", "title": "Automatic Cat Feeder 4L", "listed_date_raw": "2024-03-12"},
    ]
    pcm = {"P1": {"parent_asin": "P1", "children": ["B0FEEDER01"]}}
    ss_rows = [
        # 14.3 已核验排除的 ASIN，不能因历史月“展示所有变体”复活
        {"month": "2026-08", "asin": "B0EXC143", "parent_asin": "P1", "monthly_sales": 500, "child_sales_tier": "100+", "variant_count": 6, "listed_date_raw": "2024-03-12", "title": "Automatic Cat Feeder Excluded"},
        # 正常核验通过的喂食器主款（含 with Stainless Steel Bowl，不可误杀）
        {"month": "2026-08", "asin": "B0FEEDER01", "parent_asin": "P1", "monthly_sales": 500, "child_sales_tier": "300+", "variant_count": 6, "listed_date_raw": "2024-03-12", "title": "Automatic Cat Feeder and Water Dispenser with Stainless Steel Bowl"},
        # 未经过 14.3 的同父体历史喂食器（保留）
        {"month": "2026-08", "asin": "B0FEEDER02", "parent_asin": "P1", "monthly_sales": 500, "child_sales_tier": "100+", "variant_count": 6, "listed_date_raw": "2024-03-12", "title": "Automatic Cat Feeder 6L Dual Bowl"},
        # 通用配件/替换件（必须剔除）
        {"month": "2026-08", "asin": "B0BOWL001", "parent_asin": "P1", "monthly_sales": 500, "child_sales_tier": "50+", "variant_count": 6, "listed_date_raw": "2024-03-12", "title": "PAPIFEED 2 Pack Cat Bowls, Stainless Steel Dry Food Bowl for Cats, Suitable for PAPIFEED Automatic Cat Feeder"},
        {"month": "2026-08", "asin": "B0BOWL002", "parent_asin": "P1", "monthly_sales": 500, "child_sales_tier": "50+", "variant_count": 6, "listed_date_raw": "2024-03-12", "title": "Stainless Steel Bowl for Automatic Cat Feeder, Easy Clean"},
        {"month": "2026-08", "asin": "B0RFIDBWL", "parent_asin": "P1", "monthly_sales": 500, "child_sales_tier": "50+", "variant_count": 6, "listed_date_raw": "2024-03-12", "title": "Automatic Microchip RFID Replacement Cat Feeder Bowl"},
        {"month": "2026-08", "asin": "B0ICEPACK", "parent_asin": "P1", "monthly_sales": 500, "child_sales_tier": "50+", "variant_count": 6, "listed_date_raw": "2024-03-12", "title": "2 Pcs Replacement Ice Packs for Automatic Cat Feeder Wet Food"},
        # LLM 语义排除的非目标产品（跨两月出现，LLM 只应被调用 1 次并缓存）
        {"month": "2026-08", "asin": "B0LLMBAD1", "parent_asin": "P1", "monthly_sales": 500, "child_sales_tier": "50+", "variant_count": 6, "listed_date_raw": "2024-03-12", "title": "Pet Hydration Station Smart Pump Module"},
        {"month": "2026-09", "asin": "B0LLMBAD1", "parent_asin": "P1", "monthly_sales": 400, "child_sales_tier": "50+", "variant_count": 6, "listed_date_raw": "2024-03-12", "title": "Pet Hydration Station Smart Pump Module"},
    ]

    llm_calls: list[str] = []

    def _fake_llm(rec: dict) -> dict:
        llm_calls.append(rec["asin"])
        if rec["asin"] == "B0LLMBAD1":
            return {"decision": "exclude", "reason": "饮水机水泵非喂食器"}
        return {"decision": "keep", "reason": "自动猫粮喂食器"}

    cache_path = tmp_path / "14_4_relevance_cache.json"
    res = run_history_restore(
        verified,
        ss_rows,
        ["2026-08", "2026-09"],
        tmp_path,
        parent_child_map=pcm,
        excluded_asins={"B0EXC143"},
        product_scope=scope,
        llm_reviewer=_fake_llm,
        relevance_cache_path=cache_path,
    )
    children_08 = {c["asin"] for c in res["data"]["families_by_month"]["2026-08"]["P1"]["children"]}
    assert children_08 == {"B0FEEDER01", "B0FEEDER02"}
    # LLM 按唯一 ASIN 去重只查 B0FEEDER02 与 B0LLMBAD1 各 1 次，且落盘缓存
    assert sorted(llm_calls) == ["B0FEEDER02", "B0LLMBAD1"]
    assert cache_path.is_file()

    offline = run_history_restore(
        verified, ss_rows, ["2026-08", "2026-09"], tmp_path, parent_child_map=pcm,
        excluded_asins={"B0EXC143"}, product_scope=scope, relevance_cache_path=cache_path,
    )
    assert offline["data"]["families_by_month"] == res["data"]["families_by_month"]

    # 失败的 LLM review 缓存不能锁死 ASIN；显式重跑时应重新调用审核器。
    cache_path.write_text(json.dumps({
        "B0FEEDER02": {"decision": "review", "reason": "LLM复核重试3次仍失败，转人工复核: TimeoutError"},
        "B0LLMBAD1": {"decision": "exclude", "reason": "饮水机水泵非喂食器"},
    }, ensure_ascii=False), encoding="utf-8")
    retry_calls: list[str] = []
    run_history_restore(
        verified,
        ss_rows,
        ["2026-08", "2026-09"],
        tmp_path,
        parent_child_map=pcm,
        excluded_asins={"B0EXC143"},
        product_scope=scope,
        llm_reviewer=lambda rec: retry_calls.append(rec["asin"]) or {
            "decision": "keep", "reason": "Automatic Cat Feeder 主机"
        },
        relevance_cache_path=cache_path,
    )
    assert retry_calls == ["B0FEEDER02"]
    assert json.loads(cache_path.read_text(encoding="utf-8"))["B0FEEDER02"]["decision"] == "keep"

    # 检查审计表状态
    import csv
    audit_rows = list(csv.DictReader((tmp_path / "monthly_audit_status.csv").open(encoding="utf-8-sig")))
    status_by_a = {(r["month"], r["asin"]): r["status"] for r in audit_rows}
    assert status_by_a[("2026-08", "B0EXC143")] == "excluded_in_14_3"
    assert status_by_a[("2026-08", "B0BOWL001")] == "excluded_irrelevant"
    assert status_by_a[("2026-08", "B0BOWL002")] == "excluded_irrelevant"
    assert status_by_a[("2026-08", "B0RFIDBWL")] == "excluded_irrelevant"
    assert status_by_a[("2026-08", "B0ICEPACK")] == "excluded_irrelevant"
    assert status_by_a[("2026-08", "B0LLMBAD1")] == "excluded_irrelevant"


def test_14_3_and_14_4_rule_plus_llm_rescues_main_unit_and_excludes_accessories(tmp_path, monkeypatch):
    import tools.brand_monthly_split.__main__ as cli_mod

    scope = {
        "product_scope": "自动猫粮喂食器",
        "hard_exclude": ["water fountain"],
        "related_title": ["automatic cat feeder", "cat food dispenser"],
        "accessories": ["desiccant bag"],
        "consumables": ["desiccant"],
    }

    # 1. 14.3: 词表命中先进入 review，LLM 可确认主体为主机并通过；配件身份由 LLM 裁决。
    #    品牌冲突等身份硬锁仍不可被 LLM keep 推翻。
    host_cand = {"asin": "B0WITHBAG1", "brand_query": "PETLIBRO"}
    host_snap = {
        "page_selected_asin": "B0WITHBAG1",
        "parent_asin": "P1",
        "child_asins": ["B0WITHBAG1", "B0BAG_HIST"],
        "page_brand": "PETLIBRO",
        "title": "PETLIBRO Automatic Cat Feeders, Cat Food Dispenser with Desiccant Bag",
        "bullets": ["Timed feeding"],
    }
    r_no_llm = verify_candidate_record(host_cand, product_scope=scope, page_snapshot=host_snap)
    assert r_no_llm["status"] == "review"
    assert r_no_llm["llm_decision"] == ""

    llm_seen: list[tuple[str, str]] = []

    def _llm(rec: dict) -> dict:
        llm_seen.append((rec["asin"], rec.get("rule_hint") or ""))
        if rec["asin"] in ("B0WITHBAG1", "B0BAG_HIST"):
            return {"decision": "keep", "reason": "主体为自动喂食器主机"}
        return {"decision": "exclude", "reason": "独立配件或无关品类"}

    r_with_llm = verify_candidate_record(
        host_cand, product_scope=scope, page_snapshot=host_snap, llm_reviewer=_llm
    )
    assert r_with_llm["status"] == "verified"
    assert "llm_rescued_from_rule" in r_with_llm["flags"]
    assert llm_seen[0] == ("B0WITHBAG1", "命中配件词: desiccant bag")

    # 纯替换件句式也提交 LLM 作最终语义判定
    calls_before = len(llm_seen)
    r_hard_acc = verify_candidate_record(
        {"asin": "B0ICE0001", "brand_query": "PETLIBRO"},
        product_scope=scope,
        page_snapshot={
            "page_selected_asin": "B0ICE0001",
            "page_brand": "PETLIBRO",
            "title": "2 Pcs Replacement Ice Packs for Automatic Cat Feeder",
        },
        llm_reviewer=_llm,
    )
    assert r_hard_acc["status"] == "excluded"
    assert len(llm_seen) == calls_before + 1
    assert llm_seen[-1][1]

    # 品牌冲突硬锁不被 LLM keep 推翻
    r_brand_lock = verify_candidate_record(
        {"asin": "B0BRANDERR", "brand_query": "PETLIBRO"},
        product_scope=scope,
        page_snapshot={
            "page_selected_asin": "B0BRANDERR",
            "page_brand": "OtherBrand",
            "title": "PETLIBRO Automatic Cat Feeders, Cat Food Dispenser with Desiccant Bag",
        },
        llm_reviewer=lambda _r: {"decision": "keep", "reason": "试图放行"},
    )
    assert r_brand_lock["status"] == "excluded"
    assert "brand_conflict" in r_brand_lock["flags"]

    # 2. 14.4: 历史兄弟 B0BAG_HIST 命中 desiccant bag 但经 LLM 救回；B0SOLOBAG 被 LLM 确认排除
    res_14_4 = run_history_restore(
        [r_with_llm],
        [
            {"month": "2026-08", "asin": "B0WITHBAG1", "parent_asin": "P1", "monthly_sales": 200, "child_sales_tier": "100+", "variant_count": 3, "listed_date_raw": "2024-01-01", "title": host_snap["title"]},
            {"month": "2026-08", "asin": "B0BAG_HIST", "parent_asin": "P1", "monthly_sales": 200, "child_sales_tier": "100+", "variant_count": 3, "listed_date_raw": "2024-01-01", "title": "Automatic Cat Feeder with Desiccant Bag 4L"},
            {"month": "2026-08", "asin": "B0SOLOBAG", "parent_asin": "P1", "monthly_sales": 200, "child_sales_tier": "50+", "variant_count": 3, "listed_date_raw": "2024-01-01", "title": "Pet Food Desiccant Bag Pack for Feeder"},
        ],
        ["2026-08"],
        tmp_path / "hist_llm",
        parent_child_map={"P1": {"parent_asin": "P1", "children": ["B0WITHBAG1", "B0BAG_HIST"]}},
        product_scope=scope,
        llm_reviewer=_llm,
    )
    kept_08 = {c["asin"] for c in res_14_4["data"]["families_by_month"]["2026-08"]["P1"]["children"]}
    assert kept_08 == {"B0WITHBAG1", "B0BAG_HIST"}

    # 3. 启用在线复核且已配置密钥时挂载 LLM。候选、月度记录和模型均由本地提供。
    import pytest
    import tools.brand_monthly_split.live_adapters as la_mod
    from tools.brand_monthly_split.runner import run_isolated_pipeline

    with pytest.raises(SystemExit):
        cli_mod.main(["--cat", "Demo-US-202608", "--no-llm-review"])
    with pytest.raises(SystemExit):
        cli_mod.main(["--cat", "Demo-US-202608", "--use-llm-review"])

    from types import SimpleNamespace
    factory_calls: list[str] = []
    monkeypatch.setattr(la_mod, "build_live_context", lambda cat, root: SimpleNamespace(
        dry_run=True, config={"LLM_API_KEY": "mock-key"},
    ))
    monkeypatch.setattr(
        la_mod,
        "make_llm_relevance_reviewer",
        lambda _ctx, _scope, log=None: factory_calls.append("called") or (lambda _rec: {"decision": "keep", "reason": "ok"}),
    )

    cat_d = "DemoHardcodedLLM-US-202608"
    root_d = tmp_path / cat_d
    root_d.mkdir()
    _create_step14_workbook(
        root_d / "14_流量拆分/流量拆分数据-需人工补充.xlsx",
        [{"父ASIN": "P1", "变体ASIN": "B0ONLY1", "品牌": "BrandX", "变体月销量": 100, "变体月销额": 1000, "上架时间": "2024-01-01"}],
    )
    (root_d / f"{cat_d}-used-keywords.txt").write_text("[核心大词]\ncat feeder\n", encoding="utf-8")
    (root_d / f"filter-{cat_d}-prompt.json").write_text(
        json.dumps({"产品": "自动喂食器", "related_title": ["cat feeder"]}, ensure_ascii=False),
        encoding="utf-8",
    )
    cfg_d = TaskConfig.build(cat_d, root_d, reference_date="2026-10-31", months=["2026-08"])
    run_isolated_pipeline(
        cfg_d,
        live_history=True,
        expand_sources=[{
            "source_file": "ss.xlsx",
            "keyword": "cat feeder",
            "brand_query": "BrandX",
            "records": [{"ASIN": "B0ONLY1", "父ASIN": "P1", "品牌": "BrandX", "商品标题": "Automatic Cat Feeder"}],
        }],
        monthly_ss_records=[
            {"month": "2026-08", "asin": "B0ONLY1", "parent_asin": "P1", "monthly_sales": 100, "child_sales_tier": "100+", "variant_count": 2, "listed_date_raw": "2024-01-01"},
            {"month": "2026-08", "asin": "B0ONLY2", "parent_asin": "P1", "monthly_sales": 100, "child_sales_tier": "50+", "variant_count": 2, "listed_date_raw": "2024-01-01", "title": "Automatic Cat Feeder Mini"},
        ],
    )
    assert factory_calls == ["called"]
    # 已配置密钥也不能让离线回放意外调起在线复核。
    run_isolated_pipeline(cfg_d, only="14.3")
    assert factory_calls == ["called"]


def test_14_3_14_4_14_6_step14_full_alignment(tmp_path):
    from tools.brand_monthly_split.live_adapters import _normalize_export_row

    cat = "Automatic Cat Feeders-US-202610"
    cat_root = tmp_path / cat
    cat_root.mkdir()
    (cat_root / "config.yaml").write_text("SITE: 美国\nMONTHLY_SALES_MIN: 10\n", encoding="utf-8")
    (cat_root / f"{cat}-used-keywords.txt").write_text("[核心大词]\ncat feeder\n", encoding="utf-8")
    (cat_root / f"filter-{cat}-prompt.json").write_text(
        json.dumps({"产品": "自动猫粮喂食器", "related_title": ["cat feeder"]}, ensure_ascii=False),
        encoding="utf-8",
    )

    # 77列对齐 Step14 典型列结构（含 价格($)、prime价格($)、卖家精灵-父ASIN、子体销量、评分数 等）
    cols_77 = [
        "父ASIN", "变体ASIN", "标题", "五点描述", "图片链接", "主图", "来源ASIN", "文本来源", "A+图片链接",
        "SKU", "详细参数", "品牌", "品牌链接", "商品标题", "亮点", "商品详情页链接", "商品主图",
        "卖家精灵-父ASIN", "类目路径", "大类目", "大类BSR", "月销量", "子体销量", "变体数",
        "价格($)", "prime价格($)", "评分数", "评分", "FBA($)", "上架时间", "上架天数", "配送方式",
        "BuyBox卖家", "卖家所属地", "流量词", "流量词数", "流量占比", "变体月销量", "变体月销额", "新老品",
    ]
    _create_step14_workbook(
        cat_root / "14_流量拆分/流量拆分数据-需人工补充.xlsx",
        [{
            "父ASIN": "P1", "变体ASIN": "B0HOST0001", "品牌": "BrandZ",
            "变体月销量": 200, "变体月销额": 7998.0, "上架时间": "2024-03-12",
            "价格($)": 39.99,
        }],
        columns=cols_77,
    )

    long_bullet = "B" * 620
    # 步骤10明细与 results.jsonl（含超过400字符的五点与全图/A+/价格）
    wb_det = openpyxl.Workbook()
    ws_det = wb_det.active
    ws_det.title = "变体明细"
    ws_det.append(["来源ASIN", "父ASIN", "变体ASIN", "文本来源", "图片链接", "A+图片链接", "标题", "五点描述"])
    ws_det.append([
        "B0HOST0001", "P1", "B0HOST0001", "自有",
        "https://img/1.jpg;https://img/2.jpg",
        "https://aplus/1.jpg;https://aplus/2.jpg",
        "Step10 Cat Feeder Host",
        long_bullet,
    ])
    wb_det.save(cat_root / f"{cat}-父项变体明细.xlsx")
    wb_det.close()

    (cat_root / f"{cat}-results.jsonl").write_text(
        json.dumps({
            "request_asin": "B0HOST0001",
            "ok": True,
            "parent_asin": "P1",
            "variant_asins": ["B0HOST0001", "B0SIB00002", "B0SIB00003"],
            "title": "Step10 Cat Feeder Host",
            "bullets": [long_bullet],
            "images": ["https://img/1.jpg", "https://img/2.jpg", "https://img/3.jpg"],
            "aplus_images": ["https://aplus/1.jpg", "https://aplus/2.jpg"],
            "price": 39.99,
            "brand": "BrandZ",
        }, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    # 模拟 14.4 卖家精灵原始导出（含全部 66 列，其中 价格($)/prime价格/配送方式=NA/BuyBox卖家/评分数/SKU）
    raw_08 = [
        _normalize_export_row({
            "ASIN": "B0HOST0001", "父ASIN": "P1", "品牌": "BrandZ", "商品标题": "SS Cat Feeder 1",
            "月销量": 100, "子体销量": 300, "变体数": 3, "上架时间": "2024-03-12",
            "价格($)": 39.99, "评分数": 500, "评分": 4.2, "FBA($)": 6.5, "大类BSR": 1200,
            "SKU": "SKU-01", "详细参数": "4L", "配送方式": "NA",
            "BuyBox卖家": "Amazon.com", "卖家所属地": "", "商品主图": "https://ss/1.jpg",
        }, "2026-08"),
        _normalize_export_row({
            "ASIN": "B0SIB00002", "父ASIN": "P1", "品牌": "BrandZ", "商品标题": "SS Cat Feeder 2",
            "月销量": 150, "子体销量": 100, "变体数": 3, "上架时间": "2024-03-12",
            "价格($)": "", "prime价格($)": 44.50, "评分数": 680, "评分": 4.6, "FBA($)": 7.1,
            "配送方式": "FBM", "BuyBox卖家": "SellerPro", "卖家所属地": "CN",
            "商品主图": "https://ss/2.jpg",
        }, "2026-08"),
        _normalize_export_row({
            "ASIN": "B0SIB00003", "父ASIN": "P1", "品牌": "BrandZ", "商品标题": "SS Cat Feeder 3",
            "月销量": 120, "子体销量": 50, "变体数": 3, "上架时间": "2024-03-12",
            "价格($)": 49.99, "评分数": "", "评分": "", "配送方式": "NA",
            "BuyBox卖家": "SellerPro", "卖家所属地": "", "商品主图": "https://ss/3.jpg",
        }, "2026-08"),
        # 低销量 <= 10 父体组应被 _clean_rows 规则过滤
        _normalize_export_row({
            "ASIN": "B0LOW00009", "父ASIN": "P_LOW", "品牌": "BrandZ", "商品标题": "Cat Feeder Low Sales",
            "月销量": 8, "子体销量": 10, "变体数": 1, "上架时间": "2024-03-12", "价格($)": 29.99,
        }, "2026-08"),
    ]

    cfg = TaskConfig.build(cat, cat_root, reference_date="2026-10-31", months=["2026-08"])
    out = run_isolated_pipeline(
        cfg,
        expand_sources=[{
            "source_file": "ss.xlsx",
            "keyword": "cat feeder",
            "brand_query": "BrandZ",
            "records": [
                {"ASIN": "B0HOST0001", "父ASIN": "P1", "品牌": "BrandZ", "商品标题": "SS Cat Feeder 1"},
                {"ASIN": "B0LOW00009", "父ASIN": "P_LOW", "品牌": "BrandZ", "商品标题": "Cat Feeder Low Sales"},
            ],
        }],
        monthly_ss_records=raw_08,
        monthly_traffic_records=[
            {"month": "2026-08", "asin": "B0HOST0001", "parent_asin": "P1", "traffic_count": 50},
            {"month": "2026-08", "asin": "B0SIB00002", "parent_asin": "P1", "traffic_count": 30},
            {"month": "2026-08", "asin": "B0SIB00003", "parent_asin": "P1", "traffic_count": 20},
        ],
        llm_reviewer=lambda _r: {"decision": "keep", "reason": "feeder host"},
    )

    wb = openpyxl.load_workbook(out["14.6"]["files"]["monthly_workbook"], read_only=True, data_only=True)
    rows_08 = list(wb["2026-08"].iter_rows(values_only=True))
    wb.close()
    assert list(rows_08[0]) == cols_77
    by_a = {dict(zip(cols_77, r))["变体ASIN"]: dict(zip(cols_77, r)) for r in rows_08[1:]}

    # 1. 分支保留低销父组，不能复用主线 >10 件的过滤阈值。
    assert by_a["B0LOW00009"]["月销量"] == 8
    assert set(by_a) == {"B0HOST0001", "B0SIB00002", "B0SIB00003", "B0LOW00009"}

    # 2. 77列关键字段与步骤10/14全量对齐，五点不被400字截断
    r1 = by_a["B0HOST0001"]
    assert r1["卖家精灵-父ASIN"] == "P1"
    assert r1["五点描述"] == long_bullet
    assert len(r1["五点描述"]) == 620
    assert r1["图片链接"] == "https://img/1.jpg, https://img/2.jpg, https://img/3.jpg"
    assert r1["主图"] == "https://img/1.jpg"
    assert r1["A+图片链接"] == "https://aplus/1.jpg;https://aplus/2.jpg"
    assert r1["来源ASIN"] == "B0HOST0001"
    assert r1["文本来源"] == "自有"
    assert r1["SKU"] == "SKU-01"
    assert r1["大类BSR"] == 1200
    assert r1["子体销量"] == 300
    assert r1["价格($)"] == 39.99
    assert r1["变体月销额"] == round(r1["变体月销量"] * 39.99, 2)

    # 3. 父级月销量、评分、评分数统一取最大有效值
    assert r1["月销量"] == 150
    assert by_a["B0SIB00002"]["月销量"] == 150
    assert by_a["B0SIB00003"]["月销量"] == 150
    assert r1["评分"] == 4.6 and by_a["B0SIB00003"]["评分"] == 4.6
    assert r1["评分数"] == 680 and by_a["B0SIB00003"]["评分数"] == 680

    # 4. prime价格回退 + 物流清洗（BuyBox含Amazon→AMZ；同BuyBox同步卖家所属地；NA清除→未知）
    assert by_a["B0SIB00002"]["价格($)"] == 44.50
    assert r1["配送方式"] == "AMZ"
    assert by_a["B0SIB00003"]["配送方式"] == "未知"
    assert by_a["B0SIB00003"]["卖家所属地"] == "CN"  # 通过同 BuyBox卖家 SellerPro 同步

    # 5. 审计工作簿含人工待补充表（收录配送方式="未知" 的 B0SIB00003）
    wb_aud = openpyxl.load_workbook(out["14.6"]["files"]["audit_workbook"], read_only=True, data_only=True)
    assert "人工待补充表" in wb_aud.sheetnames
    man_rows = list(wb_aud["人工待补充表"].iter_rows(values_only=True))
    wb_aud.close()
    man_hdr = list(man_rows[0])
    man_asins = {dict(zip(man_hdr, r))["变体ASIN"] for r in man_rows[1:]}
    assert man_asins == {"B0SIB00003", "B0LOW00009"}


def test_s14_4_listed_date_conflict_and_fallback_future_exclusion(tmp_path):
    """验证 14.4 两条上架日校验：
    1. 跨月上架日不一致（如 2025-06-09 vs 2025-09-03）自动统一为最早有效日并记录冲突审计；
    2. 12 个月缺失上架日的子体通过 fallback_listed_dates 回填真实上架日（2026-11-02）后，
       自动拦截早于上架日的月份（not_yet_listed），不再错分老父体历史销量。
    """
    verified = [
        {"asin": "B0FCLS2GV3", "parent_asin": "B0FCLVSHNF", "page_brand": "BrandA", "title": "Cat Feeder A"},
        {"asin": "B0HQ6GMM49", "parent_asin": "B0CRYPT73J", "page_brand": "BrandB", "title": "Cat Feeder B"},
    ]
    monthly_ss = [
        # B0FCLS2GV3 两月出现冲突上架日
        {"month": "2026-09", "asin": "B0FCLS2GV3", "parent_asin": "B0FCLVSHNF", "monthly_sales": 50, "listed_date_raw": "2025-06-09"},
        {"month": "2026-10", "asin": "B0FCLS2GV3", "parent_asin": "B0FCLVSHNF", "monthly_sales": 60, "listed_date_raw": "2025-09-03"},
        # B0HQ6GMM49 两月均缺上架日，但实际在 2026-11-02 才上架
        {"month": "2026-09", "asin": "B0HQ6GMM49", "parent_asin": "B0CRYPT73J", "monthly_sales": 500, "listed_date_raw": ""},
        {"month": "2026-10", "asin": "B0HQ6GMM49", "parent_asin": "B0CRYPT73J", "monthly_sales": 600, "listed_date_raw": ""},
    ]
    res = run_history_restore(
        verified,
        monthly_ss,
        ["2026-09", "2026-10"],
        tmp_path,
        parent_child_map={
            "B0FCLVSHNF": {"children": ["B0FCLS2GV3"]},
            "B0CRYPT73J": {"children": ["B0HQ6GMM49"]},
        },
        fallback_listed_dates={"B0HQ6GMM49": "2026-11-02"},
        reference_date="2026-10-31",
    )
    doc = res["data"]
    # 1. B0FCLS2GV3 跨月统一为 2025-06-09，且记录冲突审计（未跨 360 天边界）
    assert len(doc["listed_date_conflicts"]) == 1
    c0 = doc["listed_date_conflicts"][0]
    assert c0["asin"] == "B0FCLS2GV3"
    assert c0["unified_date"] == "2025-06-09"
    assert c0["candidates"] == ["2025-06-09", "2025-09-03"]
    assert c0["crosses_lifecycle"] is False
    for m in ("2026-09", "2026-10"):
        ch = doc["families_by_month"][m]["B0FCLVSHNF"]["children"][0]
        assert ch["listed_date"] == "2025-06-09"
        assert ch["listed_source"].startswith("ss_12m_unified_earliest:")

    # 2. B0HQ6GMM49 被 fallback_meta 回填 2026-11-02 并从 2026-09/2026-10 全部排除
    assert doc["fallback_listed_backfilled_asins"] == ["B0HQ6GMM49"]
    assert doc["fallback_excluded_future_asins"] == ["B0HQ6GMM49"]
    for m in ("2026-09", "2026-10"):
        assert "B0CRYPT73J" not in doc["families_by_month"][m]


def test_14_3_llm_reviewer_reuses_step10_rules_and_guards():
    from types import SimpleNamespace
    from tools.brand_monthly_split.live_adapters import make_llm_relevance_reviewer

    prompts_seen: list[str] = []

    class _Step10MockLLM:
        def chat_json(self, prompt, **kwargs):
            prompts_seen.append(prompt)
            if "Automatic Cat Feeder Combo" in prompt:
                return {
                    "judgments": [{
                        "index": 0,
                        "unit_scope": "other",
                        "keep": False,
                        "reason": "跨类目组合款（饮水机+喂食器）",
                        "exclusion_quote": "Cat Water Fountain and Automatic Cat Feeder Combo",
                    }]
                }
            if "Pack of 2" in prompt:
                # 仅以包装数量为由剔除 -> parse_judgments 应防误杀并转为 review
                return {
                    "judgments": [{
                        "index": 0,
                        "unit_scope": "other",
                        "keep": False,
                        "reason": "两件装",
                        "exclusion_quote": "Pack of 2",
                    }]
                }
            return {
                "judgments": [{
                    "index": 0,
                    "unit_scope": "target",
                    "keep": True,
                    "reason": "目标类目饮水机主机附赠滤芯",
                }]
            }

    scope = {
        "category": "Cat Fountains-US-202612",
        "product_scope": "猫咪饮水机整机",
        "related_title": ["cat water fountain"],
        "accessories": ["replacement filter"],
        "达标关键词": ["cat water fountain"],
    }
    reviewer = make_llm_relevance_reviewer(SimpleNamespace(llm=lambda: _Step10MockLLM()), scope)

    # 1. 跨类目 Combo -> 走步骤 10 规则与 parse_judgments -> excluded
    r_combo = verify_candidate_record(
        {"asin": "B0COMBO001", "brand_query": "BrandA"},
        product_scope=scope,
        page_snapshot={
            "page_selected_asin": "B0COMBO001",
            "page_brand": "BrandA",
            "category_path": "Pet Supplies > Cats > Fountains",
            "title": "Cat Water Fountain and Automatic Cat Feeder Combo, Set of 2",
            "bullets": ["Includes 1 automatic feeder and 1 water fountain"],
        },
        llm_reviewer=reviewer,
    )
    assert r_combo["status"] == "excluded"
    assert r_combo["llm_decision"] == "exclude"
    assert "跨类目组合款（Bundle/Combo）必须剔除" in prompts_seen[-1]
    assert "达标关键词/相关标题词" in prompts_seen[-1]

    # 2. 仅以包装数量为由剔除 -> 被 parse_judgments 护栏拦下并转 review
    r_pack = verify_candidate_record(
        {"asin": "B0PACK0002", "brand_query": "BrandA"},
        product_scope=scope,
        page_snapshot={
            "page_selected_asin": "B0PACK0002",
            "page_brand": "BrandA",
            "title": "Stainless Steel Cat Water Fountain (Pack of 2)",
            "bullets": ["Quiet pump fountain"],
        },
        llm_reviewer=reviewer,
    )
    assert r_pack["status"] == "review"
    assert r_pack["llm_decision"] == "review"

    # 3. 纯替换件前置硬规则 0 Token 直接排除
    calls_before = len(prompts_seen)
    r_acc = verify_candidate_record(
        {"asin": "B0ACC00003", "brand_query": "BrandA"},
        product_scope=scope,
        page_snapshot={
            "page_selected_asin": "B0ACC00003",
            "page_brand": "BrandA",
            "title": "Replacement Filters for Cat Water Fountain",
            "bullets": ["8 pack replacement filters"],
        },
        llm_reviewer=reviewer,
    )
    assert r_acc["status"] == "excluded"
    assert len(prompts_seen) == calls_before

    # 4. 同类目主机+附赠滤芯 -> 保留 verified
    r_host = verify_candidate_record(
        {"asin": "B0HOST0004", "brand_query": "BrandA"},
        product_scope=scope,
        page_snapshot={
            "page_selected_asin": "B0HOST0004",
            "page_brand": "BrandA",
            "title": "Stainless Steel Cat Water Fountain with 6 Replacement Filters",
            "bullets": ["3.2L quiet pump fountain with extra filters"],
        },
        llm_reviewer=reviewer,
    )
    assert r_host["status"] == "verified"
    assert r_host["llm_decision"] == "keep"


def test_step14_2_amazon_web_expand_uses_all_core_keywords_and_5_pages(tmp_path):
    """14.2 亚马逊前台搜索第二路默认使用全部核心词 × 白名单品牌 × 各5页，显式传正整数 kw_limit 仍兼容。"""
    from tools.brand_monthly_split.config import TaskConfig
    from tools.brand_monthly_split.live_adapters import build_amazon_brand_search_tasks

    cfg = TaskConfig(cat="Demo-US-202612", cat_root=str(tmp_path), reference_date="2026-12-21")
    assert cfg.web_expand_keywords_limit == 0
    assert cfg.web_expand_pages == 5

    kws = ["cat water fountain", "pet water fountain", "wireless cat fountain", "stainless cat fountain"]
    brands = ["BrandA", "BrandB"]

    tasks_all = build_amazon_brand_search_tasks(kws, brands, kw_limit=cfg.web_expand_keywords_limit, pages=cfg.web_expand_pages)
    assert len(tasks_all) == len(kws) * len(brands)
    assert {t["keyword"] for t in tasks_all} == set(kws)
    assert all(t["pages"] == 5 for t in tasks_all)
    assert tasks_all[0]["query"] == "BrandA cat water fountain"

    tasks_cap = build_amazon_brand_search_tasks(kws, brands, kw_limit=2, pages=5)
    assert len(tasks_cap) == 2 * len(brands)
    assert {t["keyword"] for t in tasks_cap} == {"cat water fountain", "pet water fountain"}


def test_step09_14_2_extract_title_skips_brand_heading_compare_and_badges():
    """回归：Amazon 搜索卡在主标题 <h2> 前含品牌 <h2> / Compare / 徽标时，必须提取真实商品标题。"""
    from steps.step09_search_collect import _extract_result_items

    html = '''
    <div data-component-type="s-search-result" data-asin="B0B5ZGGWBQ">
      <h2><span>PETLIBRO</span></h2>
      <a href="/dp/B0B5ZGGWBQ"><span>Compare</span></a>
      <h2 aria-label="PETLIBRO Automatic Cat Feeder with Camera, 1080P HD Video with Night Vision">
        <a href="/dp/B0B5ZGGWBQ"><span>PETLIBRO Automatic Cat Feeder with Camera, 1080P HD Video with Night Vision</span></a>
      </h2>
    </div>
    <div data-component-type="s-search-result" data-asin="B0CX8VKMD9">
      <h2><span>Compare</span></h2>
      <span>Amazon&#39;s Choice: Overall Pick</span>
      <img alt="PETLIBRO Polar Wet Food Automatic Cat Feeder, Semiconductor Cooling" src="x.jpg" />
      <a href="/dp/B0CX8VKMD9"></a>
    </div>
    '''
    items = _extract_result_items(html)
    by_asin = {it["asin"]: it["title"] for it in items}
    assert by_asin["B0B5ZGGWBQ"] == "PETLIBRO Automatic Cat Feeder with Camera, 1080P HD Video with Night Vision"
    assert by_asin["B0CX8VKMD9"] == "PETLIBRO Polar Wet Food Automatic Cat Feeder, Semiconductor Cooling"


def test_step10_extract_page_brand_and_s14_3_retry_review(tmp_path):
    """回归：步骤10提取嵌套 bylineInfo 品牌，且 14.3 retry_review 仅重核 review 队列并保留已核验/已排除断点。"""
    from steps.step10_variants import _extract_page_brand
    from tools.brand_monthly_split.s14_3_verify import _parse_html_snapshot

    # 1) 嵌套 <a><span>Visit the PETLIBRO Store</span></a>、po-brand、规格表与泛化品牌过滤
    html_nested = '<div id="bylineInfo_feature_div"><a id="bylineInfo" href="/s"><span>Visit the PETLIBRO Store</span></a></div>'
    assert _extract_page_brand(html_nested) == "PETLIBRO"
    assert _parse_html_snapshot(html_nested, "B0FDKQGRCK")["page_brand"] == "PETLIBRO"

    html_po = '<tr class="a-spacing-small po-brand"><td class="a-span3">Brand</td><td class="a-span9"><span>PETKIT</span></td></tr>'
    assert _extract_page_brand(html_po) == "PETKIT"

    html_th = '<tr><th>Brand</th><td>Catit</td></tr>'
    assert _extract_page_brand(html_th) == "Catit"

    html_generic = '<a id="bylineInfo">Brand: Generic</a>'
    assert _extract_page_brand(html_generic) == ""

    # 1b) See more ... products、script 噪声截断、Premium Byline 与 Top Brand 模板
    html_see_more = '<a id="bylineInfo">See more GIOTOHUN products</a>'
    assert _extract_page_brand(html_see_more) == "GIOTOHUN"

    html_script_leak = (
        '<div id="bylineInfo_feature_div"><span>Brand: Generic</span>'
        '<script>(function(f){var x=1;})();</script><div>Search this page</div></div>'
    )
    assert _extract_page_brand(html_script_leak) == ""

    html_premium = (
        '<div id="premiumBylineInfo_feature_div">'
        '<img id="brandLogoHiResByline" title="Visit the PETLIBRO Store" />'
        '</div>'
    )
    assert _extract_page_brand(html_premium) == "PETLIBRO"

    html_top_brand = '<div class="a-section"><h2>Top Brand: Cheerble</h2></div>'
    assert _extract_page_brand(html_top_brand) == "Cheerble"

    # 2) 14.3 断点重核：仅重抓 review 队列 + 脏 page_brand 的 brand_conflict，干净的 verified 与 excluded 保持断点命中不重抓
    candidates = [
        {"asin": "B0VERIFIED1", "brand_query": "PETLIBRO", "title": "PETLIBRO Cat Water Fountain", "page_brand": "PETLIBRO"},
        {"asin": "B0EXCLUDED1", "brand_query": "PETLIBRO", "title": "OtherBrand Cat Water Fountain", "page_brand": "OtherBrand"},
        {"asin": "B0REVIEW001", "brand_query": "PETLIBRO", "title": "PETLIBRO Cordless Cat Water Fountain"},
        {"asin": "B0DIRTYBC01", "brand_query": "PETLIBRO", "title": "GIOTOHUN Cat Water Fountain"},
    ]
    fetched_first: list[str] = []

    def fetcher_v1(asin: str) -> dict:
        fetched_first.append(asin)
        return {
            "status_code": 200,
            "page_selected_asin": asin,
            "parent_asin": asin,
            "child_asins": [asin],
            "title": next(c["title"] for c in candidates if c["asin"] == asin),
            "bullets": ["automatic cat water fountain"],
            "page_brand": "",  # 模拟旧步骤10快照缺 page_brand
            "relation_source": "step10_live_http",
        }

    scope = {"related_title": ["cat water fountain"]}
    res1 = run_identity_verification(
        candidates[:3], tmp_path, product_scope=scope, target_brands=["PETLIBRO", "GIOTOHUN"],
        page_fetcher=fetcher_v1, resume=False,
    )
    assert (len(res1["verified"]), len(res1["excluded"]), len(res1["review"])) == (1, 1, 1)

    # 模拟旧版断点里写入了未清洗的 "See more GIOTOHUN products" 导致误判 brand_conflict
    ckpt = tmp_path / "verify_checkpoint.jsonl"
    with ckpt.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "input_asin": "B0DIRTYBC01",
            "page_selected_asin": "B0DIRTYBC01",
            "asin": "B0DIRTYBC01",
            "parent_asin": "B0DIRTYBC01",
            "child_asins": ["B0DIRTYBC01"],
            "relation_source": "step10_live_http",
            "target_brand": "PETLIBRO",
            "page_brand": "See more GIOTOHUN products",
            "title": "GIOTOHUN Cat Water Fountain",
            "bullets": "automatic cat water fountain",
            "status": "excluded",
            "flags": ["brand_conflict"],
            "reason": "非目标品牌冲突",
        }, ensure_ascii=False) + "\n")

    fetched_retry: list[str] = []

    def fetcher_v2(asin: str) -> dict:
        fetched_retry.append(asin)
        brand_map = {"B0REVIEW001": "PETLIBRO", "B0DIRTYBC01": "See more GIOTOHUN products"}
        return {
            "status_code": 200,
            "page_selected_asin": asin,
            "parent_asin": asin,
            "child_asins": [asin],
            "title": next(c["title"] for c in candidates if c["asin"] == asin),
            "bullets": ["automatic cat water fountain"],
            "page_brand": brand_map[asin],
            "relation_source": "step10_live_http",
        }

    res2 = run_identity_verification(
        candidates, tmp_path, product_scope=scope, target_brands=["PETLIBRO", "GIOTOHUN"],
        page_fetcher=fetcher_v2, resume=True, retry_review=True,
    )
    assert fetched_retry == ["B0REVIEW001", "B0DIRTYBC01"]
    assert (len(res2["verified"]), len(res2["excluded"]), len(res2["review"])) == (3, 1, 0)
    by_asin = {r["input_asin"]: r for r in res2["verified"]}
    assert by_asin["B0DIRTYBC01"]["page_brand"] == "GIOTOHUN"


def test_14_6_tier_anchored_ruler_reconciliation_and_audit_sync(tmp_path):
    """验证 14.6 档位中点、三级双全标尺换算、全年无档位封顶 49、无档位无流量置 0 及主表/审计同源。"""
    from tools.brand_monthly_split.s14_6_estimate import _tier_band_midpoint

    # 校验用户确认的档位区间与中点（含 100+=[100,200)→150、500+=[500,1000)→750、1000+=[1000,2000)→1500）
    assert _tier_band_midpoint(50) == (50, 100, 75)
    assert _tier_band_midpoint(100) == (100, 200, 150)
    assert _tier_band_midpoint(200) == (200, 300, 250)
    assert _tier_band_midpoint(500) == (500, 1000, 750)
    assert _tier_band_midpoint(1000) == (1000, 2000, 1500)

    # 场景汇总（覆盖 3 个月）：
    # - 2026-06:
    #   * P_GAP (3737): A1 有 300+(350) + 50 流量 → 组内标尺 7.0;
    #     A2 无档位 + 10 流量 → 70 封顶 49; A3 无档位 + 5 流量 → 35; 差额 3303 不硬塞。
    #   * P_DUAL (2000): B1 有 300+(350)+50 流量, B2 有 100+(150)+25 流量 → 合并标尺 500/75=6.6667;
    #     B3 当月无档位(即使 05 月有档位也不跨月放宽) + 10 流量 → 67 封顶 49。
    #   * P_CROSS (1000): C1 有 300+(350) 但当月流量为空; C2 当月无档位 + 5 流量 →
    #     回退同父体 05 月双全标尺 ((350+150)/(70+20)=5.5556) → 得 28（<=49 不触发封顶）。
    #   * P_CAT (1000): D1 有 300+(350) 但全年流量均空; D2 当月无档位 + 5 流量 →
    #     回退同月全类目中位标尺 (7.0) → 得 35; D3 当月无档位且无流量 → 直接置 0。
    #   * P_NO_TR (2400): F1 有 500+(750) + 100 流量; F2 无档位且无流量 → 直接置 0，且跳过标尺（审计标尺来源=none）。
    #   * P_100_EXACT (150): G1 有 100+ 初算恰为 150 ∈ [100,200)，不得触发无意义的 tier_band_fix。
    families_by_month = {
        "2026-05": {
            "P_DUAL": {
                "parent_asin": "P_DUAL", "parent_monthly_sales": 1000, "expected_variant_count": 3,
                "children": [
                    {"asin": "B1", "traffic_count": 50, "child_sales_tier_raw": "300+", "price": 20},
                    {"asin": "B2", "traffic_count": 25, "child_sales_tier_raw": "100+", "price": 20},
                    {"asin": "B3", "traffic_count": 20, "child_sales_tier_raw": "100+", "price": 20},
                ],
            },
            "P_CROSS": {
                "parent_asin": "P_CROSS", "parent_monthly_sales": 800, "expected_variant_count": 2,
                "children": [
                    {"asin": "C1", "traffic_count": 70, "child_sales_tier_raw": "300+", "price": 20},
                    {"asin": "C2", "traffic_count": 20, "child_sales_tier_raw": "100+", "price": 20},
                ],
            },
            "P_CAT": {
                "parent_asin": "P_CAT", "parent_monthly_sales": 900, "expected_variant_count": 3,
                "children": [
                    {"asin": "D1", "traffic_count": None, "child_sales_tier_raw": "300+", "price": 20},
                    {"asin": "D2", "traffic_count": None, "child_sales_tier_raw": "100+", "price": 20},
                    {"asin": "D3", "traffic_count": None, "child_sales_tier_raw": "200+", "price": 20},
                ],
            },
        },
        "2026-06": {
            "P_GAP": {
                "parent_asin": "P_GAP", "parent_monthly_sales": 3737, "expected_variant_count": 6,
                "children": [
                    {"asin": "B09BJDNZJ5", "traffic_count": 50, "child_sales_tier_raw": "300+", "price": 30},
                    {"asin": "B0FD7RSRKR", "traffic_count": 10, "child_sales_tier_raw": "", "price": 30},
                    {"asin": "B0HH752SLF", "traffic_count": 5, "child_sales_tier_raw": "", "price": 30},
                ],
            },
            "P_DUAL": {
                "parent_asin": "P_DUAL", "parent_monthly_sales": 2000, "expected_variant_count": 3,
                "children": [
                    {"asin": "B1", "traffic_count": 50, "child_sales_tier_raw": "300+", "price": 20},
                    {"asin": "B2", "traffic_count": 25, "child_sales_tier_raw": "100+", "price": 20},
                    {"asin": "B3", "traffic_count": 10, "child_sales_tier_raw": "", "price": 20},
                ],
            },
            "P_CROSS": {
                "parent_asin": "P_CROSS", "parent_monthly_sales": 1000, "expected_variant_count": 2,
                "children": [
                    {"asin": "C1", "traffic_count": None, "child_sales_tier_raw": "300+", "price": 20},
                    {"asin": "C2", "traffic_count": 5, "child_sales_tier_raw": "", "price": 20},
                ],
            },
            "P_CAT": {
                "parent_asin": "P_CAT", "parent_monthly_sales": 1000, "expected_variant_count": 3,
                "children": [
                    {"asin": "D1", "traffic_count": None, "child_sales_tier_raw": "300+", "price": 20},
                    {"asin": "D2", "traffic_count": 5, "child_sales_tier_raw": "", "price": 20},
                    {"asin": "D3", "traffic_count": None, "child_sales_tier_raw": "", "price": 20},
                ],
            },
            "P_BUDGET": {
                "parent_asin": "P_BUDGET", "parent_monthly_sales": 400, "expected_variant_count": 3,
                "children": [
                    {"asin": "E1", "traffic_count": 50, "child_sales_tier_raw": "300+", "price": 20},
                    {"asin": "E2", "traffic_count": 6, "child_sales_tier_raw": "", "price": 20},
                    {"asin": "E3", "traffic_count": 4, "child_sales_tier_raw": "", "price": 20},
                ],
            },
            "P_NO_TR": {
                "parent_asin": "P_NO_TR", "parent_monthly_sales": 2400, "expected_variant_count": 2,
                "children": [
                    {"asin": "F1", "traffic_count": 100, "child_sales_tier_raw": "500+", "price": 20},
                    {"asin": "F2", "traffic_count": None, "child_sales_tier_raw": "", "price": 20},
                ],
            },
            "P_100_EXACT": {
                "parent_asin": "P_100_EXACT", "parent_monthly_sales": 150, "expected_variant_count": 1,
                "children": [
                    {"asin": "G1", "traffic_count": 20, "child_sales_tier_raw": "100+", "price": 20},
                ],
            },
        },
        "2026-07": {
            "P_CAT": {
                "parent_asin": "P_CAT", "parent_monthly_sales": 900, "expected_variant_count": 3,
                "children": [
                    {"asin": "D1", "traffic_count": None, "child_sales_tier_raw": "300+", "price": 20},
                    {"asin": "D2", "traffic_count": None, "child_sales_tier_raw": "100+", "price": 20},
                    {"asin": "D3", "traffic_count": None, "child_sales_tier_raw": "300+", "price": 20},
                ],
            },
            "P_BUDGET": {
                "parent_asin": "P_BUDGET", "parent_monthly_sales": 500, "expected_variant_count": 3,
                "children": [
                    {"asin": "E1", "traffic_count": 50, "child_sales_tier_raw": "300+", "price": 20},
                    {"asin": "E2", "traffic_count": 30, "child_sales_tier_raw": "100+", "price": 20},
                    {"asin": "E3", "traffic_count": 20, "child_sales_tier_raw": "100+", "price": 20},
                ],
            },
            "P_NO_TR": {
                "parent_asin": "P_NO_TR", "parent_monthly_sales": 800, "expected_variant_count": 2,
                "children": [
                    {"asin": "F1", "traffic_count": 100, "child_sales_tier_raw": "500+", "price": 20},
                    {"asin": "F2", "traffic_count": 10, "child_sales_tier_raw": "50+", "price": 20},
                ],
            },
        },
    }

    out = run_plan_e_estimation(
        {"families_by_month": families_by_month},
        ["2026-05", "2026-06", "2026-07"],
        tmp_path,
        reference_date="2026-08-01",
    )

    wb_main = openpyxl.load_workbook(out["files"]["monthly_workbook"], read_only=True, data_only=True)
    rows_06 = list(wb_main["2026-06"].iter_rows(values_only=True))
    hdr = list(rows_06[0])
    main_06 = {r[hdr.index("变体ASIN")]: (r[hdr.index("变体月销量")], r[hdr.index("流量占比")]) for r in rows_06[1:]}
    wb_main.close()

    # 1) P_GAP: 有档位取 350，无档位按组内标尺 7.0 换算且全年无档位封顶 49，差额 3303 不硬塞
    assert main_06["B09BJDNZJ5"][0] == 350
    assert main_06["B0FD7RSRKR"][0] == 49
    assert main_06["B0HH752SLF"][0] == 35

    # 2) P_DUAL: 2 个有档位合并加权标尺 (350+150)/(50+25)=6.6667，B3 当月无档位一律封顶 49（不参考 05 月档位）
    assert main_06["B1"][0] == 350
    assert main_06["B2"][0] == 150
    assert main_06["B3"][0] == 49

    # 3) P_CROSS: C1 有档位无流量仍取 350；C2 回退同父体 05 月双全标尺 (350+150)/(70+20)=5.5556 → 5*5.5556=28
    assert main_06["C1"][0] == 350
    assert main_06["C2"][0] == 28

    # 4) P_CAT: D1 取 350；D2 回退 06 月全类目双全中位标尺 (7.0) → 5*7=35；D3 当月无档位且无流量 → 直接置 0
    assert main_06["D1"][0] == 350
    assert main_06["D2"][0] == 35
    assert main_06["D3"][0] == 0

    # 5) P_BUDGET: E1 有 300+ 一律直接取中点 350（标尺 350/50=7.0）；父体 400 - 350 = 余量 50，
    #    E2(6*7=42) 与 E3(4*7=28) 合计 70 > 50，按 3:2 缩回余量 → 30 与 20
    assert main_06["E1"][0] == 350
    assert main_06["E2"][0] == 30
    assert main_06["E3"][0] == 20

    # 6) P_NO_TR: F1 500+ 修正为 750；F2 无档位无流量置 0；全组无有流量无档位变体 → 跳过标尺
    assert main_06["F1"][0] == 750
    assert main_06["F2"][0] == 0

    # 7) P_100_EXACT: G1 100+ 初算 150 已在 [100,200) 内，保留 150 且不打 tier_band_fix
    assert main_06["G1"][0] == 150

    # 8) 校验「审计明细」final_sales/final_share 与主表同源一致，且「档位锚定与差额审计」正确记录标尺来源与未分配差额
    wb_aud = openpyxl.load_workbook(out["files"]["audit_workbook"], read_only=True, data_only=True)
    det_rows = list(wb_aud["审计明细"].iter_rows(values_only=True))
    dhdr = list(det_rows[0])
    det_06 = {
        r[dhdr.index("child_asin")]: (r[dhdr.index("final_sales")], r[dhdr.index("final_share")], r[dhdr.index("confidence")])
        for r in det_rows[1:] if r[dhdr.index("month")] == "2026-06"
    }
    for asin, (msales, mshare) in main_06.items():
        assert det_06[asin][0] == msales
        assert abs(float(det_06[asin][1]) - float(mshare)) < 1e-6
    assert "untiered_cap49" in det_06["B0FD7RSRKR"][2]
    assert "parent_hist_ruler" in det_06["C2"][2]
    assert "cat_month_ruler" in det_06["D2"][2]
    assert "untiered_no_traffic_zero" in det_06["D3"][2]
    assert "untiered_no_traffic_zero" in det_06["F2"][2]
    assert "parent_rem_scaled" in det_06["E2"][2]
    assert "tier_band_fix" not in det_06["G1"][2]

    rec_rows = list(wb_aud["档位锚定与差额审计"].iter_rows(values_only=True))
    rhdr = list(rec_rows[0])
    rec_06 = {r[rhdr.index("父体ASIN")]: dict(zip(rhdr, r)) for r in rec_rows[1:] if r[rhdr.index("月份")] == "2026-06"}
    assert rec_06["P_GAP"]["标尺来源"] == "group_ruler"
    assert rec_06["P_GAP"]["未分配差额"] == 3737 - (350 + 49 + 35)
    assert rec_06["P_CROSS"]["标尺来源"] == "parent_hist_ruler"
    assert "完整家族" in rec_06["P_CROSS"]["说明"]
    assert rec_06["P_CAT"]["标尺来源"] == "cat_month_ruler"
    assert rec_06["P_BUDGET"]["未分配差额"] == 0
    assert rec_06["P_NO_TR"]["标尺来源"] == "none"
    assert rec_06["P_NO_TR"]["标尺(件/流量词)"] is None
    wb_aud.close()


def test_14_6_cat_global_ruler_and_no_ruler_fallback(tmp_path):
    """覆盖全局类目标尺（cat_global_ruler）与全类目无双全标尺（ruler=None）兜底分支。"""
    # 场景 A: 05 月有双全记录 (1000+→1500, 流量 100 → 标尺 15.0)；06 月无任何双全记录，回退 cat_global_ruler
    out_global = run_plan_e_estimation(
        {
            "families_by_month": {
                "2026-05": {
                    "P_REF": {
                        "parent_asin": "P_REF", "parent_monthly_sales": 1500, "expected_variant_count": 1,
                        "children": [{"asin": "R1", "traffic_count": 100, "child_sales_tier_raw": "1000+", "price": 20}],
                    },
                },
                "2026-06": {
                    "P_TARGET": {
                        "parent_asin": "P_TARGET", "parent_monthly_sales": 1000, "expected_variant_count": 2,
                        "children": [
                            {"asin": "T1", "traffic_count": None, "child_sales_tier_raw": "300+", "price": 20},
                            {"asin": "T2", "traffic_count": 5, "child_sales_tier_raw": "", "price": 20},
                        ],
                    },
                },
            }
        },
        ["2026-05", "2026-06"],
        tmp_path / "global_ruler",
        reference_date="2026-07-01",
    )
    wb_g = openpyxl.load_workbook(out_global["files"]["audit_workbook"], read_only=True, data_only=True)
    det_g = list(wb_g["审计明细"].iter_rows(values_only=True))
    dh_g = list(det_g[0])
    t2 = next(dict(zip(dh_g, r)) for r in det_g[1:] if r[dh_g.index("child_asin")] == "T2")
    assert t2["final_sales"] == 49  # 5 * 15 = 75，全年无档位封顶 49
    assert "cat_global_ruler" in t2["confidence"]
    assert "untiered_cap49" in t2["confidence"]
    wb_g.close()

    # 场景 B: 全类目全周期均无双全记录（ruler=None），有流量的无档位变体保守封顶 49
    out_none = run_plan_e_estimation(
        {
            "families_by_month": {
                "2026-06": {
                    "P_NONE": {
                        "parent_asin": "P_NONE", "parent_monthly_sales": 1000, "expected_variant_count": 2,
                        "children": [
                            {"asin": "N1", "traffic_count": None, "child_sales_tier_raw": "300+", "price": 20},
                            {"asin": "N2", "traffic_count": 10, "child_sales_tier_raw": "", "price": 20},
                        ],
                    },
                },
            }
        },
        ["2026-06"],
        tmp_path / "no_ruler",
        reference_date="2026-07-01",
    )
    wb_n = openpyxl.load_workbook(out_none["files"]["audit_workbook"], read_only=True, data_only=True)
    det_n = list(wb_n["审计明细"].iter_rows(values_only=True))
    dh_n = list(det_n[0])
    n2 = next(dict(zip(dh_n, r)) for r in det_n[1:] if r[dh_n.index("child_asin")] == "N2")
    assert n2["final_sales"] == 49
    assert "untiered_cap49" in n2["confidence"]
    wb_n.close()


def test_14_6_single_untiered_variant_capped_at_25(tmp_path):
    """单变体无有效子体档位（空 / 0+）且父体月销 >25 时直接给 25（不参考其他月份占比）；父体月销 <=25 时保持原值。"""
    out = run_plan_e_estimation(
        {
            "families_by_month": {
                "2026-05": {
                    # 即便该父体在 05 月有多个成员、S2 历史上占比很低（~1%），06 月单变体仍直接看当月子体销量给 25
                    "P_EMPTY": {
                        "parent_asin": "P_EMPTY", "parent_monthly_sales": 5000, "expected_variant_count": 2,
                        "children": [
                            {"asin": "S2_BIG", "traffic_count": 100, "child_sales_tier_raw": "1000+", "price": 20},
                            {"asin": "S2", "traffic_count": 1, "child_sales_tier_raw": "", "price": 20},
                        ],
                    },
                },
                "2026-06": {
                    "P_ZERO_PLUS": {
                        "parent_asin": "P_ZERO_PLUS", "parent_monthly_sales": 1111, "expected_variant_count": 1,
                        "children": [{"asin": "S1", "traffic_count": 20, "child_sales_tier_raw": "0+", "price": 20}],
                    },
                    "P_EMPTY": {
                        "parent_asin": "P_EMPTY", "parent_monthly_sales": 1111, "expected_variant_count": 2,
                        "children": [{"asin": "S2", "traffic_count": None, "child_sales_tier_raw": "", "price": 20}],
                    },
                    "P_LOW": {
                        "parent_asin": "P_LOW", "parent_monthly_sales": 20, "expected_variant_count": 1,
                        "children": [{"asin": "S3", "traffic_count": None, "child_sales_tier_raw": "", "price": 20}],
                    },
                },
            }
        },
        ["2026-05", "2026-06"],
        tmp_path / "single_cap",
        reference_date="2026-07-01",
    )
    wb_m = openpyxl.load_workbook(out["files"]["monthly_workbook"], read_only=True, data_only=True)
    m_rows = list(wb_m["2026-06"].iter_rows(values_only=True))
    mh = list(m_rows[0])
    by_asin = {r[mh.index("变体ASIN")]: (r[mh.index("变体月销量")], r[mh.index("流量占比")]) for r in m_rows[1:]}
    wb_m.close()

    assert by_asin["S1"][0] == 25
    assert abs(by_asin["S1"][1] - round(25 / 1111, 6)) < 1e-6
    assert by_asin["S2"][0] == 25
    assert by_asin["S3"][0] == 20

    wb_a = openpyxl.load_workbook(out["files"]["audit_workbook"], read_only=True, data_only=True)
    det = list(wb_a["审计明细"].iter_rows(values_only=True))
    dh = list(det[0])
    det_map = {r[dh.index("child_asin")]: dict(zip(dh, r)) for r in det[1:] if r[dh.index("month")] == "2026-06"}
    assert det_map["S1"]["final_sales"] == 25
    assert "single_untiered_cap25" in det_map["S1"]["confidence"]
    assert det_map["S2"]["final_sales"] == 25
    assert "single_untiered_cap25" in det_map["S2"]["confidence"]
    assert "share_capped" not in det_map["S2"]["confidence"]
    assert det_map["S3"]["final_sales"] == 20
    assert "single_untiered_cap25" not in det_map["S3"]["confidence"]

    rec = list(wb_a["档位锚定与差额审计"].iter_rows(values_only=True))
    rh = list(rec[0])
    rec_map = {r[rh.index("父体ASIN")]: dict(zip(rh, r)) for r in rec[1:] if r[rh.index("月份")] == "2026-06"}
    assert rec_map["P_ZERO_PLUS"]["未分配差额"] == 1111 - 25
    assert rec_map["P_EMPTY"]["未分配差额"] == 1111 - 25
    assert "P_LOW" not in rec_map
    wb_a.close()


def test_14_6_tiered_exceeds_parent_drops_untiered_with_traffic(tmp_path):
    """有档位一律取中点；当有档位子体合计超过父体月销时，即使第三个无档位子体有流量词也不算标尺、直接置 0。"""
    # parent=210: U1(100+→一律中点 150) + U2(50+→一律中点 75) = 225 > 210（即便 U1/U2 都有流量词且初算原本在区间内）；
    # U3(无档位, 有流量词) → 不算标尺、直接置 0，且全周期总销量为 0，导出主表自动仅保留 U1/U2。
    out = run_plan_e_estimation(
        {
            "families_by_month": {
                "2026-06": {
                    "P_OVER": {
                        "parent_asin": "P_OVER", "parent_monthly_sales": 210, "expected_variant_count": 3,
                        "children": [
                            {"asin": "U1", "traffic_count": 20, "child_sales_tier_raw": "100+", "price": 20},
                            {"asin": "U2", "traffic_count": 10, "child_sales_tier_raw": "50+", "price": 20},
                            {"asin": "U3", "traffic_count": 10, "child_sales_tier_raw": "", "price": 20},
                        ],
                    },
                },
            }
        },
        ["2026-06"],
        tmp_path / "over_parent",
        reference_date="2026-07-01",
    )
    wb_m = openpyxl.load_workbook(out["files"]["monthly_workbook"], read_only=True, data_only=True)
    m_rows = list(wb_m["2026-06"].iter_rows(values_only=True))
    mh = list(m_rows[0])
    by_asin = {r[mh.index("变体ASIN")]: r[mh.index("变体月销量")] for r in m_rows[1:]}
    wb_m.close()

    assert by_asin == {"U1": 150, "U2": 75}  # U3 置 0 且全周期为 0，主表仅保留 U1/U2

    wb_a = openpyxl.load_workbook(out["files"]["audit_workbook"], read_only=True, data_only=True)
    det = list(wb_a["审计明细"].iter_rows(values_only=True))
    dh = list(det[0])
    det_map = {r[dh.index("child_asin")]: dict(zip(dh, r)) for r in det[1:]}
    assert det_map["U1"]["final_sales"] == 150
    assert det_map["U2"]["final_sales"] == 75
    assert det_map["U3"]["final_sales"] == 0
    assert "untiered_parent_exhausted_zero" in det_map["U3"]["confidence"]

    rec = list(wb_a["档位锚定与差额审计"].iter_rows(values_only=True))
    rh = list(rec[0])
    rec_row = dict(zip(rh, rec[1]))
    assert rec_row["标尺来源"] == "none"
    assert rec_row["标尺(件/流量词)"] is None
    assert rec_row["修正后合计"] == 225
    assert rec_row["未分配差额"] == -15
    assert "无档位变体置0" in rec_row["说明"]
    wb_a.close()


def test_14_6_untiered_multi_variant_groups_scheme_a_and_dual_empty(tmp_path):
    """全无档位多变体组：双空当月置0（全周期全0自动从主表剔除、父体审计留痕）；有流量按同父体历史>同月类目>全局标尺换算并封顶49且受父体余量约束；单变体维持封顶25。"""
    families_by_month = {
        "2026-05": {
            # 提供同父体历史标尺（1500/1500 = 1.0 件/词）与同月双全样本
            "P_HIST": {
                "parent_asin": "P_HIST", "parent_monthly_sales": 7451, "expected_variant_count": 3,
                "children": [
                    {"asin": "H_MAIN", "traffic_count": 1500, "child_sales_tier_raw": "1000+", "price": 50},
                    {"asin": "H1", "traffic_count": 10, "child_sales_tier_raw": "", "price": 50},
                    {"asin": "H2", "traffic_count": 20, "child_sales_tier_raw": "", "price": 50},
                ],
            },
            # 另一父体当月全双空，但 M1 在 06 月有 500+ 档位 → 05 月置 0 不删整变体，M2 全周期 0 主表自动剔除
            "P_RECOVER": {
                "parent_asin": "P_RECOVER", "parent_monthly_sales": 721, "expected_variant_count": 2,
                "children": [
                    {"asin": "M1", "traffic_count": None, "child_sales_tier_raw": "", "price": 40},
                    {"asin": "M2", "traffic_count": None, "child_sales_tier_raw": "", "price": 40},
                ],
            },
        },
        "2026-06": {
            # 锚点类目当月标尺：300+(350) / 70 = 5.0 件/词
            "P_ANCHOR": {
                "parent_asin": "P_ANCHOR", "parent_monthly_sales": 400, "expected_variant_count": 1,
                "children": [{"asin": "ANC1", "traffic_count": 70, "child_sales_tier_raw": "300+", "price": 50}],
            },
            # 1) 全无档位有流量，命中同父体历史标尺(1.0)优先于同月类目标尺(5.0)：3*1=3, 13*1=13（而非瓜分7348）
            "P_HIST": {
                "parent_asin": "P_HIST", "parent_monthly_sales": 7348, "expected_variant_count": 3,
                "children": [
                    {"asin": "H1", "traffic_count": 3, "child_sales_tier_raw": "", "price": 50},
                    {"asin": "H2", "traffic_count": 13, "child_sales_tier_raw": "", "price": 50},
                ],
            },
            # 2) 全无档位有流量+双空混合，无父体历史 → 回退同月类目标尺(5.0)：2*5=10, 13*5=65→封顶49, 无流量→0
            "P_CAT_CAP": {
                "parent_asin": "P_CAT_CAP", "parent_monthly_sales": 7688, "expected_variant_count": 3,
                "children": [
                    {"asin": "C_LOW", "traffic_count": 2, "child_sales_tier_raw": "", "price": 50},
                    {"asin": "C_CAP", "traffic_count": 13, "child_sales_tier_raw": "", "price": 50},
                    {"asin": "C_ZERO", "traffic_count": None, "child_sales_tier_raw": "", "price": 50},
                ],
            },
            # 3) 全无档位有流量且父体月销小(41)：14*5→49、34*5→49，合计 98 > 41 → 按比例缩回 41（21+20）
            "P_SMALL": {
                "parent_asin": "P_SMALL", "parent_monthly_sales": 41, "expected_variant_count": 2,
                "children": [
                    {"asin": "SM1", "traffic_count": 14, "child_sales_tier_raw": "", "price": 50},
                    {"asin": "SM2", "traffic_count": 34, "child_sales_tier_raw": "", "price": 50},
                ],
            },
            # 4) 全组双空（如 Bundle 挂大父体 5699）：当月全置 0，全周期全 0 自动从主表剔除，父体审计留痕
            "P_ALL_EMPTY": {
                "parent_asin": "P_ALL_EMPTY", "parent_monthly_sales": 5699, "expected_variant_count": 2,
                "children": [
                    {"asin": "E_Z1", "traffic_count": None, "child_sales_tier_raw": "", "price": 90},
                    {"asin": "E_Z2", "traffic_count": 0, "child_sales_tier_raw": "", "price": 90},
                ],
            },
            # 5) M1 在 06 月起量出 500+ 档位，验证 05 月双空记 0 但保留该变体连续月份
            "P_RECOVER": {
                "parent_asin": "P_RECOVER", "parent_monthly_sales": 1000, "expected_variant_count": 1,
                "children": [{"asin": "M1", "traffic_count": None, "child_sales_tier_raw": "500+", "price": 40}],
            },
            # 6) 单变体无档位维持现行封顶 25
            "P_SINGLE": {
                "parent_asin": "P_SINGLE", "parent_monthly_sales": 500, "expected_variant_count": 1,
                "children": [{"asin": "SG1", "traffic_count": None, "child_sales_tier_raw": "", "price": 30}],
            },
        },
    }

    out = run_plan_e_estimation(
        {"families_by_month": families_by_month},
        ["2026-05", "2026-06"],
        tmp_path / "untiered_multi",
        reference_date="2026-07-01",
    )

    wb_m = openpyxl.load_workbook(out["files"]["monthly_workbook"], read_only=True, data_only=True)
    rows_05 = list(wb_m["2026-05"].iter_rows(values_only=True))
    h05 = list(rows_05[0])
    m05 = {r[h05.index("变体ASIN")]: r[h05.index("变体月销量")] for r in rows_05[1:]}
    rows_06 = list(wb_m["2026-06"].iter_rows(values_only=True))
    h06 = list(rows_06[0])
    m06 = {r[h06.index("变体ASIN")]: (r[h06.index("变体月销量")], r[h06.index("流量占比")]) for r in rows_06[1:]}
    wb_m.close()

    # M1 05月置0但保留在主表（因06月有750），M2 全周期0自动从主表剔除
    assert m05["M1"] == 0
    assert "M2" not in m05
    assert m06["M1"][0] == 750

    # P_HIST 命中同父体历史标尺 1.0（而非类目标尺 5.0）
    assert m06["H1"][0] == 3
    assert m06["H2"][0] == 13
    # P_CAT_CAP 命中同月类目标尺 5.0 + 封顶 49；C_ZERO 全周期 0 自动剔除
    assert m06["C_LOW"][0] == 10
    assert m06["C_CAP"][0] == 49
    assert "C_ZERO" not in m06
    # P_SMALL 两个都封顶 49 后合计 98 > 41，等比例缩回 41（21 + 20）
    assert m06["SM1"][0] + m06["SM2"][0] == 41
    assert {m06["SM1"][0], m06["SM2"][0]} == {20, 21}
    # P_ALL_EMPTY 全周期全 0，主表已剔除
    assert "E_Z1" not in m06 and "E_Z2" not in m06
    # P_SINGLE 单变体无档位维持封顶 25
    assert m06["SG1"][0] == 25

    # 核查审计明细与父体级「档位锚定与差额审计」同源留痕
    wb_a = openpyxl.load_workbook(out["files"]["audit_workbook"], read_only=True, data_only=True)
    det_rows = list(wb_a["审计明细"].iter_rows(values_only=True))
    dh = list(det_rows[0])
    det06 = {r[dh.index("child_asin")]: dict(zip(dh, r)) for r in det_rows[1:] if r[dh.index("month")] == "2026-06"}
    assert det06["H1"]["final_sales"] == 3 and "parent_hist_ruler" in det06["H1"]["confidence"]
    assert det06["C_CAP"]["final_sales"] == 49 and "cat_month_ruler" in det06["C_CAP"]["confidence"] and "untiered_cap49" in det06["C_CAP"]["confidence"]
    assert det06["C_ZERO"]["final_sales"] == 0 and "untiered_no_traffic_zero" in det06["C_ZERO"]["confidence"]
    assert det06["E_Z1"]["final_sales"] == 0 and det06["E_Z1"]["final_share"] == 0.0 and "untiered_no_traffic_zero" in det06["E_Z1"]["confidence"]
    assert det06["E_Z2"]["final_sales"] == 0 and "untiered_no_traffic_zero" in det06["E_Z2"]["confidence"]

    rec_rows = list(wb_a["档位锚定与差额审计"].iter_rows(values_only=True))
    rh = list(rec_rows[0])
    rec06 = {r[rh.index("父体ASIN")]: dict(zip(rh, r)) for r in rec_rows[1:] if r[rh.index("月份")] == "2026-06"}
    assert rec06["P_HIST"]["标尺来源"] == "parent_hist_ruler"
    assert rec06["P_HIST"]["未分配差额"] == 7348 - 16
    assert rec06["P_CAT_CAP"]["标尺来源"] == "cat_month_ruler"
    assert rec06["P_CAT_CAP"]["未分配差额"] == 7688 - 59
    assert rec06["P_SMALL"]["修正后合计"] == 41 and rec06["P_SMALL"]["未分配差额"] == 0
    assert rec06["P_ALL_EMPTY"]["标尺来源"] == "none"
    assert rec06["P_ALL_EMPTY"]["修正后合计"] == 0
    assert rec06["P_ALL_EMPTY"]["未分配差额"] == 5699
    assert "全组无档位且无流量" in rec06["P_ALL_EMPTY"]["说明"]
    wb_a.close()



