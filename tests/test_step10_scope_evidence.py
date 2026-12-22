from pathlib import Path
from types import SimpleNamespace

from steps import step10_variants as s10
from steps._filtering import build_judgment_prompt, judge_batch, review_filter_results


def test_product_evidence_stays_inside_current_listing():
    html = """<a href='/else'>Ads</a><div id='wayfinding-breadcrumbs_feature_div'>
    <a>Kitchen</a> › <a>Food Processors</a></div><h1 class='t' id='productTitle'>Chopper <b>Pack of 2</b></h1>
    <div id='feature-bullets'><ul><li><span>Electric motor</span></li></ul></div>
    <ul><li>Unrelated listing</li></ul>"""
    parser = s10._ListingParser("")
    parser.feed(html)
    assert parser.crumbs == ["Kitchen", "Food Processors"]
    assert s10._extract_text_fields(html)[:2] == ("Chopper Pack of 2", ["Electric motor"])


def test_empty_text_is_a_retryable_parse_failure(monkeypatch):
    monkeypatch.setattr(s10, "skill_parse_variations", lambda *a, **kw: {
        "status": "ok", "parent_asin": "B07984JN3L", "variant_asins": ["B07984JN3L"],
        "html_length": 1133201, "title": "Amazon", "map_counts": {}})
    rec = s10.Step10Variants()._build_ok_record(SimpleNamespace(config=SimpleNamespace(market="amazon.com")),
                                              "B07984JN3L", "<title>Amazon</title>", "", "", "", "direct_http")
    assert rec["ok"] is False and rec["status"] == "parse_failed"
    assert not s10._is_terminal(rec["status"])
    assert not s10._has_listing_text({"title": "", "bullets": []})


def test_pack_scope_applies_to_first_pass_and_review():
    rows = [
        {"request_asin": "B0GX55CZTZ", "title": "KitchenAid 3.5 Cup Food Chopper KFC3516PT, Pistachio (Pack of 2)",
         "category_path": "Kitchen > Food Processors", "keep": False},
        {"request_asin": "ACCESSORY1", "title": "Replacement bowl, pack of 2", "keep": False},
    ]
    class Model:
        def chat_json(self, prompt, **kwargs):
            assert "Kitchen > Food Processors" in prompt
            return {"judgments": [
                {"index": 0, "unit_scope": "target", "keep": False, "reason": "两件装"},
                {"index": 1, "unit_scope": "other", "keep": False, "reason": "单卖替换碗", "exclusion_quote": "Replacement bowl"}]}
    fp = {"category": "Food Processors", "step10_scope": True}
    kept, dropped = judge_batch(Model(), fp, rows)
    assert [r["request_asin"] for r in kept] == ["B0GX55CZTZ"]
    assert [r["request_asin"] for r in dropped] == ["ACCESSORY1"]
    result = review_filter_results(Model(), "amazon.com", rows, fp)
    assert [r["来源标识"] for r in result["disagree_rows"]] == ["B0GX55CZTZ"]
    assert "unit_scope" not in build_judgment_prompt({"category": "Food Processors"}, rows)

def test_quantity_alone_cannot_support_a_pack_exclusion():
    from steps._filtering import parse_judgments
    product = {"title": "Food Chopper (Pack of 2)"}
    output = [{"index": 0, "keep": False, "unit_scope": "other", "exclusion_quote": "Pack of 2"}]
    assert parse_judgments(output, 1, step10_records=[product])[0][0]


def test_cross_bullet_quotes_require_every_part_to_match():
    from steps._filtering import parse_judgments
    product = {
        "title": "(2 Pack) Van Ness Heavyweight Translucent Large Crock Dish, 52 Ounce Per Bowl",
        "bullets": ["Heavyweight Translucent Large Crock Dish, 52-ounce Capacity", "Ideally Size for Large Dogs"],
    }
    item = {"index": 0, "keep": False, "unit_scope": "other", "reason": "普通宠物碗",
            "exclusion_quote": "Heavyweight Translucent Large Crock Dish, 52-ounce Capacity | Ideally Size for Large Dogs"}
    assert parse_judgments([item], 1, step10_records=[product])[0][0] is False
    item["exclusion_quote"] += " | 猫饮水机"
    assert parse_judgments([item], 1, step10_records=[product])[0][0] is True
    item["exclusion_quote"] = "2 Pack | "
    assert parse_judgments([item], 1, step10_records=[product])[0][0] is True


def test_judge_batch_prefilters_hard_accessories_and_passes_rule_hint_to_llm():
    rows = [
        # 必须 0 Token 前置直拦的纯替换件/独立配件
        {"request_asin": "ACC_BOWL", "title": "PAPIFEED 2 Pack Cat Bowls, Stainless Steel Dry Food Bowl for Cats, Suitable for PAPIFEED Automatic Cat Feeder"},
        {"request_asin": "ACC_ICE", "title": "2 Pcs Replacement Ice Packs for Automatic Cat Feeder"},
        {"request_asin": "ACC_DIV", "title": "Cat Feeder Divider Compatible with PetLibro Dual Bowl Feeder"},
        {"request_asin": "ACC_ADP", "title": "Power Adaptor Compatible with PetSafe Healthy Pet Simply Feed"},
        {"request_asin": "ACC_REP", "title": "IMIPAW Automatic Cat Feeders Replacement Food Bowl (Silver)"},
        # 绝不能被前置硬规则误杀的主机（自带干燥剂袋 / 附赠替换件 / Suitable for 食物或宠物），应送大模型判定
        {"request_asin": "HOST_BAG", "title": "PETLIBRO Automatic Cat Feeders, Cat Food Dispenser with Desiccant Bag"},
        {"request_asin": "HOST_FOOD", "title": "Sure Petcare -SureFlap - SureFeed - Microchip Pet Feeder - Selective-Automatic Pet Feeder Makes Meal Times Stress-Free, Suitable for Both Wet and Dry Food"},
        {"request_asin": "HOST_PET", "title": "Automatic Cat Feeder and Water Dispenser Set, Top Fill Water&Food Gravity Feeder with Bowl, Suitable for Small&Medium Cat and Dog"},
        {"request_asin": "HOST_GIFT1", "title": "oneisall Automatic Cat Feeder & 2 Replacement Stainless Steel Bowls"},
        {"request_asin": "HOST_GIFT2", "title": "Automatic Cat Feeder and Water Plus Extra 6 Pcs Replacement Desiccant Bag"},
    ]
    fp = {
        "category": "Automatic Cat Feeders",
        "step10_scope": True,
        "accessories": ["desiccant bag"],
        "hard_exclude": [],
        "consumables": ["desiccant"],
    }
    prompts_seen: list[str] = []

    class Model:
        def chat_json(self, prompt, **kwargs):
            prompts_seen.append(prompt)
            for acc_marker in ("Suitable for PAPIFEED", "Replacement Ice Packs", "Feeder Divider", "Power Adaptor", "Replacement Food Bowl"):
                assert acc_marker not in prompt
            if "with Desiccant Bag" in prompt:
                assert "规则初筛提示: 命中配件词: desiccant bag" in prompt
            # 解析实际送审条数（批处理=5，逐条=1）
            cnt = prompt.count("\n   卖点:")
            return {"judgments": [
                {"index": i, "unit_scope": "target", "keep": True, "reason": "主体为自动喂食器主机"}
                for i in range(cnt)
            ]}

    logs: list[str] = []
    kept, dropped = judge_batch(Model(), fp, rows, batch_size=10, log=logs.append)
    assert [r["request_asin"] for r in kept] == ["HOST_BAG", "HOST_FOOD", "HOST_PET", "HOST_GIFT1", "HOST_GIFT2"]
    assert [r["request_asin"] for r in dropped] == ["ACC_BOWL", "ACC_ICE", "ACC_DIV", "ACC_ADP", "ACC_REP"]
    assert all("前置硬规则剔除" in r["reason"] for r in dropped)
    assert any("前置硬规则直拦通用配件/替换件 5/10 条" in l for l in logs)
    assert len(prompts_seen) == 1

    # 逐条模式 (batch_size=1) 同样只送 5 台主机进大模型
    prompts_seen.clear()
    kept1, dropped1 = judge_batch(Model(), fp, rows, batch_size=1)
    assert [r["request_asin"] for r in kept1] == ["HOST_BAG", "HOST_FOOD", "HOST_PET", "HOST_GIFT1", "HOST_GIFT2"]
    assert [r["request_asin"] for r in dropped1] == ["ACC_BOWL", "ACC_ICE", "ACC_DIV", "ACC_ADP", "ACC_REP"]
    assert len(prompts_seen) == 5


def test_cross_category_bundle_combo_rule_and_exclusion():
    rows = [
        {
            "request_asin": "COMBO_1",
            "title": "Cat Water Fountain and Automatic Cat Feeder Combo, Set of 2",
            "bullets": ["Includes 1 automatic feeder and 1 water fountain bundle"],
            "category_path": "Pet Supplies > Cats > Fountains",
        },
        {
            "request_asin": "HOST_WITH_FILTER",
            "title": "Stainless Steel Cat Water Fountain with 6 Replacement Filters",
            "bullets": ["Quiet pump fountain with extra filters included"],
            "category_path": "Pet Supplies > Cats > Fountains",
        },
    ]
    fp = {"category": "Cat Fountains", "step10_scope": True}
    prompt = build_judgment_prompt(fp, rows)
    assert "跨类目组合款（Bundle/Combo）必须剔除" in prompt
    assert "unit_scope=other" in prompt

    class Model:
        def chat_json(self, prompt_text, **kwargs):
            return {
                "judgments": [
                    {
                        "index": 0,
                        "unit_scope": "other",
                        "keep": False,
                        "reason": "跨类目组合款（饮水机+自动喂食器 Combo）",
                        "exclusion_quote": "Cat Water Fountain and Automatic Cat Feeder Combo",
                    },
                    {
                        "index": 1,
                        "unit_scope": "target",
                        "keep": True,
                        "reason": "目标类目主机附赠少量滤芯耗材",
                    },
                ]
            }

    kept, dropped = judge_batch(Model(), fp, rows)
    assert [r["request_asin"] for r in kept] == ["HOST_WITH_FILTER"]
    assert [r["request_asin"] for r in dropped] == ["COMBO_1"]
