from __future__ import annotations

from tools.kwgen_hybrid.engine import HybridPipeline, entity_decision_valid


def _base_item(**overrides):
    item = {
        "id": 1,
        "keep": False,
        "specific": False,
        "standalone": False,
        "category_identity": True,
        "role": "generic",
        "dimension": "功能",
        "concept": "",
        "reason": "泛化修饰词，不代表独立功能特征",
    }
    item.update(overrides)
    return item


def test_entity_decision_valid_allows_empty_or_null_concept_and_dim_when_rejected():
    assert entity_decision_valid(_base_item(keep=False, concept="")) is True
    assert entity_decision_valid(_base_item(keep=False, concept=None)) is True
    assert entity_decision_valid(_base_item(keep=False, dimension="", concept="")) is True
    assert entity_decision_valid(_base_item(keep=False, dimension=None, concept=None)) is True


def test_entity_decision_valid_keeps_strict_rules_when_kept_or_missing_reason():
    # keep=True still requires non-empty concept and valid dimension
    assert entity_decision_valid(
        _base_item(
            keep=True,
            specific=True,
            standalone=True,
            category_identity=False,
            role="function",
            dimension="功能",
            concept="",
        )
    ) is False
    assert entity_decision_valid(
        _base_item(
            keep=True,
            specific=True,
            standalone=True,
            category_identity=False,
            role="function",
            dimension="",
            concept="red light",
        )
    ) is False
    # keep=False still requires valid role and non-empty reason
    assert entity_decision_valid(_base_item(keep=False, reason="")) is False
    assert entity_decision_valid(_base_item(keep=False, role="invalid_role")) is False


def test_review_entities_accepts_keep_false_empty_concept_without_error():
    class _StubLLM:
        def ask(self, stage, prompt):
            assert stage == "entity_review"
            return {
                "entity_reviews": [
                    {
                        "id": 1,
                        "keep": True,
                        "specific": True,
                        "standalone": True,
                        "category_identity": False,
                        "role": "function",
                        "dimension": "功能",
                        "concept": "red_light_therapy",
                        "reason": "明确光疗功能",
                    },
                    {
                        "id": 2,
                        "keep": False,
                        "specific": False,
                        "standalone": False,
                        "category_identity": True,
                        "role": "generic",
                        "dimension": "",
                        "concept": "",
                        "reason": "仅泛化修饰，无独立需求特征",
                    },
                    {
                        "id": 3,
                        "keep": False,
                        "specific": False,
                        "standalone": False,
                        "category_identity": True,
                        "role": "product_noun",
                        "dimension": None,
                        "concept": None,
                        "reason": "重复类目产品词",
                    },
                ]
            }

    pipe = HybridPipeline(_StubLLM(), miner=object())
    pipe.audit = {"errors": []}
    candidates = {
        "场景": [],
        "人群": [],
        "功能": [
            {"entity": "red light therapy", "records": 10, "occ": 12, "language": "en"},
            {"entity": "daily use", "records": 8, "occ": 8, "language": "en"},
        ],
        "属性": [
            {"entity": "face device", "records": 6, "occ": 6, "language": "en"},
        ],
        "痛点": [],
    }
    docs = [
        {"title": "Red light therapy face device for daily use", "bullets": []},
    ]

    result = pipe._review_entities(
        "Wrinkle & Anti Aging Devices",
        "US",
        "face beauty device",
        ["face device"],
        candidates,
        {},
        docs,
        per_dim=5,
    )

    assert pipe.audit["errors"] == []
    assert [r["entity"] for r in result["功能"]] == ["red light therapy"]
    assert all(len(result[d]) == 0 for d in ("场景", "人群", "属性", "痛点"))
    rejected = [r for r in pipe.audit["entity_reviews"] if not r["kept"]]
    assert len(rejected) == 2
    assert all(r["status"] == "rejected" for r in rejected)
    assert rejected[0]["dimension"] == "其他" and rejected[0]["concept"] == ""
    assert rejected[1]["dimension"] == "其他" and rejected[1]["concept"] == ""
