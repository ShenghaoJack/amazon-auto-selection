from pathlib import Path
import copy
import pytest
import pandas as pd
from core import step15_settings as settings, step15_review as review
from tools.step15_indicator_assessment import assess, rule_decision
from tests.test_step15_review import workbook
from tests.test_step15_indicators import sample


@pytest.fixture(autouse=True)
def isolate_standards(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STANDARDS_DIR", tmp_path / "workbench-settings")


def test_shared_standards_apply_to_all_categories(tmp_path):
    a, b = tmp_path / "data" / "A", tmp_path / "other" / "B"
    a.mkdir(parents=True); b.mkdir(parents=True)
    original = settings.load(a)
    rules = copy.deepcopy(original); rules["平均评分数"]["limit"] = 4.5
    settings.save(a, rules, settings.digest(original))
    assert settings.load(a)["平均评分数"]["limit"] == 4.5
    assert settings.load(b)["平均评分数"]["limit"] == 4.5
    assert not list(tmp_path.rglob("config.yaml"))


def test_thresholds_change_actual_judgments_and_disabled_excluded():
    variants, raw = sample(); raw["评分"] = [4.4, 4.4]
    rules = settings.defaults(); rules["平均评分数"]["limit"] = 4.5
    by = {r["指标"]: r for r in assess(variants, raw, "USD", settings=rules)}
    assert by["平均评分数"]["判定"] == "不达标" and "4.5" in by["平均评分数"]["原表标准"]
    rules["平均评分数"]["enabled"] = False
    by = {r["指标"]: r for r in assess(variants, raw, "USD", settings=rules)}
    assert by["平均评分数"]["判定"] == "未启用" and not by["平均评分数"]["影响"]


def test_invalid_and_stale_settings_block_confirmation(tmp_path):
    root = tmp_path / "data" / "Demo"; workbook(root)
    review.mark_pending(root); old_report = review.view(root)["revision"]
    data = settings.load(root); data["平均评分数"]["limit"] = 4.9
    with pytest.raises(ValueError):
        bad = copy.deepcopy(data); bad["平均评分数"]["limit"] = 7
        settings.save(root, bad, settings.digest(settings.load(root)))
    settings.save(root, data, settings.digest(settings.load(root)))
    assert review.settings_stale(root) and review.pending(root)
    with pytest.raises(ValueError, match="重新运行"):
        review.confirm(root, old_report)
    with pytest.raises(ValueError, match="修改"):
        settings.save(root, data, "old-revision")
    review.mark_pending(root)
    review.confirm(root, review.view(root)["revision"])
    assert not review.pending(root)


def test_global_change_invalidates_all_category_reports(tmp_path):
    a, b = tmp_path / "data" / "A", tmp_path / "data" / "B"
    workbook(a); workbook(b)
    review.mark_pending(a); review.mark_pending(b)
    for root in (a, b): review.confirm(root, review.view(root)["revision"])
    g = settings.load_global(a); changed = copy.deepcopy(g); changed["老品占比"]["limit"] = 65
    settings.save(a, changed, settings.digest(g))
    assert review.settings_stale(a) and review.settings_stale(b)


def test_thresholds_use_unrounded_values_and_exact_boundaries():
    variants, raw = sample()
    raw["评分"] = [4.199, 4.199]
    raw["变体月销额"] = [50000, 49999.999]
    raw["变体月销量"] = [70004, 29996]
    by = {r["指标"]: r for r in assess(variants, raw, "USD", settings=settings.defaults())}
    assert by["平均评分数"]["实际值"] == 4.2 and by["平均评分数"]["判定"] == "不达标"
    assert by["老品占比"]["实际值"] == 70.0 and by["老品占比"]["判定"] == "不达标"
    assert by["类目GMV估算"]["实际值"] == 100000 and by["类目GMV估算"]["判定"] == "数据不足"
    raw["评分"] = [4.2, 4.2]
    assert {r["指标"]: r for r in assess(variants, raw, "USD", settings=settings.defaults())}["平均评分数"]["判定"] == "达标"
