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
