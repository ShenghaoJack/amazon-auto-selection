import json
import os
from types import SimpleNamespace

from steps.step03_filter_details import Step03FilterDetails, load_step03_exclusions
from steps.step09_search_collect import Step09SearchCollect
from steps.step10_variants import Step10Variants


def test_step03_uses_common_filter_and_writes_expected_kept_asins(tmp_path):
    records = [
        {"request_asin": "PACK000001", "ok": True, "title": "Food Chopper Pack of 2", "bullets": ["Electric food chopper"]},
        {"request_asin": "BOWL000001", "ok": True, "title": "Pet Bowl Pack of 2", "bullets": ["Dog food bowl"]},
    ]
    (tmp_path / "Cat-dual-details.jsonl").write_text("\n".join(json.dumps(r) for r in records), encoding="utf8")
    (tmp_path / "filter-Cat-prompt.json").write_text(json.dumps({"category": "Cat", "产品": "Food chopper"}), encoding="utf8")
    prompts = []
    class Model:
        def chat_json(self, prompt, **kwargs):
            prompts.append(prompt)
            return {"judgments": [
                {"index": 0, "keep": False, "unit_scope": "target", "reason": "pack of 2"},
                {"index": 1, "keep": False, "unit_scope": "other", "reason": "dog bowl", "exclusion_quote": "Dog food bowl"},
            ]}
    class Config(dict):
        cat = "Cat"
    ctx = SimpleNamespace(config=Config(BATCH_FILTER=10), resolve_artifact=lambda name: str(tmp_path / name),
                          llm=lambda: Model())
    step = Step03FilterDetails()
    step.log = lambda *args: None
    step.validate_upstream(ctx)
    step.run(ctx)
    assert "unit_scope" in prompts[0]
    assert "页面类目路径: 未提供" in prompts[0]
    assert (tmp_path / "Cat-filtered-dual.txt").read_text(encoding="utf8").splitlines() == ["PACK000001"]
    assert json.loads((tmp_path / "Cat-dual-details-filtered.jsonl").read_text(encoding="utf8"))["request_asin"] == "PACK000001"
    audit = json.loads((tmp_path / "Cat-excluded-dual.jsonl").read_text(encoding="utf8"))
    assert audit["request_asin"] == "BOWL000001" and audit["reason"]
    assert step.extra_archive_files == ["Cat-excluded-dual.jsonl"]
    assert load_step03_exclusions(ctx) == {"BOWL000001"}


def _context(root):
    class Config(dict):
        cat = "Cat"

    return SimpleNamespace(config=Config(), dry_run=True, llm=lambda: None,
                           resolve_artifact=lambda name: str(root / name),
                           log=SimpleNamespace(info=lambda *args: None))


def _write_rows(path, *rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_search_excludes_repeated_hits_but_keeps_failed_and_unseen_asins(tmp_path):
    ctx = _context(tmp_path)
    details = tmp_path / "Cat-dual-details.jsonl"
    missing = {"request_asin": "MISS000001", "ok": False}
    _write_rows(details, missing, *[
        {"request_asin": a, "ok": True, "title": "Replacement filters for fountain"}
        for a in ("DROP000001", "DROP000002")
    ])
    (tmp_path / "filter-Cat-prompt.json").write_text('{"category":"Cat"}')
    (tmp_path / "Cat-bestseller-newrelease-all.txt").write_text(
        "DROP000001\nDROP000002\nMISS000001\nONLY000001\n")
    step = Step03FilterDetails()
    step.validate_upstream(ctx)
    step.run(ctx)
    raw = {"first": ["DROP000001", "NEW0000001"], "second": ["drop000001", "NEW0000001"]}
    merged = Step09SearchCollect()._merge_all(ctx, raw)
    assert merged == ["NEW0000001", "MISS000001", "ONLY000001"]
    assert raw["first"][0] == "DROP000001" and raw["second"][0] == "drop000001"

    # 重跑没有可判定的详情也应清空上一轮的排除记录。
    _write_rows(details, missing)
    step.run(ctx)
    assert not load_step03_exclusions(ctx)
    assert (tmp_path / "Cat-excluded-dual.jsonl").read_text() == ""


def test_legacy_exclusions_require_consistent_kept_files_and_successful_details(tmp_path):
    ctx = _context(tmp_path)
    keep = {"request_asin": "KEEP000001", "ok": True}
    details = tmp_path / "Cat-dual-details.jsonl"
    _write_rows(details, keep, {"request_asin": "DROP000001", "ok": True},
                {"request_asin": "MISS000001", "ok": False})
    assert not load_step03_exclusions(ctx)
    _write_rows(tmp_path / "Cat-dual-details-filtered.jsonl", keep)
    listing = tmp_path / "Cat-filtered-dual.txt"
    listing.write_text("KEEP000001\n")
    assert load_step03_exclusions(ctx) == {"DROP000001"}
    listing.write_text("OTHER00001\n")
    assert not load_step03_exclusions(ctx)
    listing.write_text("KEEP000001\n")
    newer = listing.stat().st_mtime + 10
    os.utime(details, (newer, newer))
    assert not load_step03_exclusions(ctx)


def test_step10_exclusions_cover_fallback_cache_and_variant_discovery(tmp_path, monkeypatch):
    ctx = _context(tmp_path)
    _write_rows(tmp_path / "Cat-excluded-dual.jsonl", {"request_asin": "DROP000001"},
                {"request_asin": "DROP000002"})
    (tmp_path / "Cat-bestseller-newrelease-all.txt").write_text("KEEP000001\nDROP000001\n")
    main = {"request_asin": "KEEP000001", "ok": True, "title": "Fountain",
            "variant_asins": ["KEEP000001", "DROP000001", "DROP000002", "KIDS000001"]}
    _write_rows(tmp_path / "Cat-results.jsonl", main,
                {"request_asin": "DROP000001", "ok": True},
                {"request_asin": "DROP000002", "ok": False})
    _write_rows(tmp_path / "Cat-variant-texts.jsonl", {"request_asin": "DROP000001", "ok": True})
    step = Step10Variants()
    step.validate_upstream(ctx)
    calls = []
    fetch = step._fetch_all

    def capture(c, asins, path):
        calls.append(asins)
        if path.endswith("-variant-texts.jsonl"):
            return []
        return fetch(c, asins, path)

    monkeypatch.setattr(step, "_fetch_all", capture)
    monkeypatch.setattr(step, "_final_keywords", lambda c, cat: [])

    class EndOfCheck(Exception):
        pass

    def check_candidates(c, candidates, prompt):
        assert candidates == [main]
        raise EndOfCheck

    monkeypatch.setattr(step, "_filter_records", check_candidates)
    import pytest
    with pytest.raises(EndOfCheck):
        step.run(ctx)
    assert calls == [["KEEP000001"], ["KIDS000001"]]
