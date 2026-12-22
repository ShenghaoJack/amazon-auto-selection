import pandas as pd
from types import SimpleNamespace

from tools.step15_indicator_assessment import assess, advice, rule_decision


def sample():
    raw = pd.DataFrame([
        {"变体ASIN": "B000000001", "变体月销额": 70000, "变体月销量": 10, "BuyBox卖家": "A", "上架天数": 1200},
        {"变体ASIN": "B000000002", "变体月销额": 50000, "变体月销量": 10, "BuyBox卖家": "B", "上架天数": 100},
    ])
    variants = pd.DataFrame({"_price": [40., 50.]})
    return variants, raw


def test_indicator_conflicts_missing_and_known_values_are_distinct():
    variants, raw = sample()
    rows = assess(variants, raw, "USD")
    assert len(rows) == 20
    by = {r["指标"]: r for r in rows}
    assert by["核心词搜索量"]["判定"] == "待确认"
    assert by["趋势方向"]["判定"] == "待确认"
    assert by["旺季月份"]["判定"] == "数据不足"
    assert by["平均客单价"]["实际值"] == 45 and by["平均客单价"]["判定"] == "数据不足"
    assert by["类目GMV估算"]["实际值"] == 120000 and by["类目GMV估算"]["判定"] == "达标"
    assert by["CR5/CR10集中度"]["实际值"] == 100 and by["CR5/CR10集中度"]["判定"] == "数据不足"
    assert "待确认" in rule_decision(rows)


def test_non_usd_incomplete_revenue_or_duplicate_asin_never_fabricate_pass():
    variants, raw = sample()
    raw.loc[1, "变体月销额"] = None
    result = {r["指标"]: r for r in assess(variants, raw, "CAD")}
    assert result["平均客单价"]["判定"] == "数据不足"
    assert result["类目GMV估算"]["判定"] == "数据不足"
    assert result["CR5/CR10集中度"]["判定"] == "数据不足"
    raw.loc[1, "变体ASIN"] = raw.loc[0, "变体ASIN"]
    assert {r["指标"]: r for r in assess(variants, raw, "USD")}["平均客单价"]["判定"] == "数据不足"


def test_sample_gmv_below_threshold_is_not_market_rejection():
    variants, raw = sample()
    raw["变体月销额"] = [10, 20]
    gmv = {r["指标"]: r for r in assess(variants, raw, "USD")}["类目GMV估算"]
    assert gmv["实际值"] == 30 and gmv["判定"] == "数据不足"


def test_ai_advice_and_failure_preserve_rule_decision():
    class Log:
        def warning(self, *args): pass
    variants, raw = sample()
    rows = assess(variants, raw, "USD")
    ctx = SimpleNamespace(dry_run=False, log=Log(), llm=lambda: SimpleNamespace(chat_json=lambda *a, **k: {"建议": "先评估风险", "主要风险": ["样本不足"], "待验证": ["样本覆盖"]}))
    result = advice(ctx, rows)
    assert result[0]["内容"] == rule_decision(rows) and result[1]["内容"] == "先评估风险"
    assert {"项目": "主要风险", "内容": "样本不足"} in result
    def fail(*args, **kwargs): raise TimeoutError()
    ctx.llm = lambda: SimpleNamespace(chat_json=fail)
    result = advice(ctx, rows)
    assert result[0]["内容"] == rule_decision(rows) and "不可用" in result[1]["内容"]


def test_advice_prompt_contains_every_metric_definition_and_category_context():
    import json
    from tools.step15_indicator_assessment import BUSINESS_MEANINGS, build_advice_prompt
    from tools.step15_market_assessment import SPECS
    names = [spec[1] for spec in SPECS]
    assert set(names) == set(BUSINESS_MEANINGS)
    ctx = SimpleNamespace(config={"CAT": "Fixture-US-202609", "SITE": "美国", "TRAFFIC_MONTH": "最近30天", "COMPETITOR_MONTH": "最近30天", "TREND_MONTH": "202610"})
    rows = [{"指标": name, "原表备注及口径": formula, "判定": "数据不足"} for _, name, formula, *_ in SPECS]
    prompt = build_advice_prompt(ctx, rows)
    payload = json.loads(prompt.split("\n", 1)[1])
    assert payload["研究前提"]["站点"] == "美国"
    assert payload["研究前提"]["站点币种"] == "USD"
    assert payload["研究前提"]["流量数据周期"] == "最近30天"
    assert all(row["业务含义与解读边界"] == BUSINESS_MEANINGS[row["指标"]] for row in payload["指标"])
    assert "配置趋势月份不一定是实际数据月份" in prompt


def test_ai_timeout_and_invalid_response_retry_before_fallback():
    class Log:
        def warning(self, *args): pass
    calls = []
    def call(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError()
        return {"建议": "基于样本继续验证。", "主要风险": []}
    ctx = SimpleNamespace(dry_run=False, log=Log(), llm=lambda: SimpleNamespace(chat_json=call))
    result = advice(ctx, [{"指标": "评分", "判定": "达标"}])
    assert len(calls) == 2 and result[1]["内容"] == "基于样本继续验证。"
    calls.clear()
    def invalid(*args, **kwargs):
        calls.append(1)
        return {}
    ctx.llm = lambda: SimpleNamespace(chat_json=invalid)
    result = advice(ctx, [{"指标": "评分", "判定": "达标"}])
    assert len(calls) == 2 and "暂不可用" in result[1]["内容"] and "1 项达标" in result[0]["内容"]


def test_ai_advice_ignores_legacy_effects_and_keeps_independent_recommendation():
    seen = []
    class Log:
        def warning(self, *args): pass
    def call(prompt, **kwargs):
        seen.append(prompt)
        return {"建议": "需求具有潜力，仍需验证成本。", "主要依据": ["某项不达标"], "主要风险": []}
    rows = [{"指标": "月需求", "判定": "不达标", "影响": "否决", "实际值": 100}]
    ctx = SimpleNamespace(dry_run=False, log=Log(), llm=lambda: SimpleNamespace(chat_json=call))
    result = advice(ctx, rows)
    assert result[0]["项目"] == "指标概况" and "1 项不达标" in result[0]["内容"]
    assert result[1]["内容"] == "需求具有潜力，仍需验证成本。"
    assert '"影响"' not in seen[0]


def test_ai_retries_when_response_contains_obsolete_labels():
    replies = iter([{"建议": "该类目否决。", "主要风险": []}, {"建议": "建议补充样本后评估。", "主要风险": []}])
    class Log:
        def warning(self, *args): pass
    ctx = SimpleNamespace(dry_run=False, log=Log(), llm=lambda: SimpleNamespace(chat_json=lambda *a, **k: next(replies)))
    result = advice(ctx, [{"指标": "a", "判定": "不达标"}])
    assert result[1]["内容"] == "建议补充样本后评估。"


def test_conflicting_thresholds_show_observed_values_without_decisions():
    variants, raw = sample()
    kw = pd.DataFrame([{"关键词": "alpha", "站内月搜索量": 5000, "CPC": 1.5}])
    result = {r["指标"]: r for r in assess(variants, raw, "USD", kw)}
    assert result["核心词搜索量"]["实际值"] == "alpha: 5000"
    assert result["核心词搜索量"]["判定"] == "待确认"
    assert result["CPC竞价"]["实际值"] == "alpha: 1.5"
    assert result["市场饱和度"]["实际值"] == 100 and result["市场饱和度"]["判定"] == "待确认"


def test_step15_does_not_report_success_if_output_path_was_redirected(monkeypatch, tmp_path):
    import pytest
    from core.errors import StepDataError
    from steps.step15_category_report import Step15CategoryReport
    from steps import step15_category_report as module
    st = Step15CategoryReport()
    st._cat = "Fixture-US-202610"
    ctx = SimpleNamespace(config={"SITE": "美国"}, dry_run=True, paths=SimpleNamespace(cat_root=tmp_path), resolve_artifact=lambda p: str(tmp_path / p))
    st.log = lambda *a, **k: None
    variants, raw = sample()
    for name, ret in (("_read_split", raw), ("_clean_variants", (variants, {})),
                      ("_read_keywords", pd.DataFrame()), ("_compute_kpi", []), ("_compute_gates", []),
                      ("_brand_ranking", []), ("_keyword_rows", ([], [])), ("_build_summary", pd.DataFrame()),
                      ("_variant_detail", pd.DataFrame()), ("_build_notes", pd.DataFrame())):
        monkeypatch.setattr(st, name, lambda *args, _value=ret: _value)
    monkeypatch.setattr(module, "df_to_excel", lambda *a, **k: str(tmp_path / "renamed.xlsx"))
    monkeypatch.setattr(st, "_apply_highlights", lambda path: pytest.fail("不得修改旧报告"))
    with pytest.raises(StepDataError, match="目标文件被占用"):
        st.run(ctx)
