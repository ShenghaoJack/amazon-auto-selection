import json
from types import SimpleNamespace
from steps.step03_filter_details import Step03FilterDetails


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
