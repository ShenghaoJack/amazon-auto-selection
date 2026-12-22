from core.step15_pdf import render_html, render_pdf


def sample():
    return {
        "指标": [{"板块": "市场需求", "指标": "趋势方向（站内）", "实际值": 5.4, "单位": "%", "判定": "达标", "原表标准": "> -20%", "证据与限制": "有效核心词 1/2"},
                 {"板块": "竞争格局", "指标": "老品占比", "实际值": 38.3, "单位": "%", "判定": "达标", "原表标准": "<70%"}],
        "建议": [{"项目": "AI建议", "内容": "有条件进入 <建议>"}, {"项目": "主要依据", "内容": "市场需求：增长"}, {"项目": "主要风险", "内容": "评价壁垒"}, {"项目": "待验证", "内容": "核查竞品"}],
        "趋势明细": {"趋势方向（站内）": {"months": ["2026-07", "2026-08", "2026-09"], "words": [{"name": "词A", "values": ["+1.0%", "+2.0%", "+3.0%"]}], "total": ["+1.0%", "+2.0%", "+3.0%"], "mean": "+2.0%"}},
    }


def test_pdf_html_uses_saved_advice_and_trend_details():
    html = render_html("测试类目", sample())
    for value in ("有条件进入 &lt;建议&gt;", "市场需求：增长", "评价壁垒", "核查竞品", "词A", "2026-09同比", "上架超3年链接销额占比"):
        assert value in html
    assert "趋势方向（Google）" in html and "当前报告缺少可展示的完整趋势明细" in html
    assert "附录｜指标业务解释" in html and "并非全部老品的占比" in html


def test_pdf_is_generated_from_review_snapshot():
    result = render_pdf("测试类目", sample())
    assert result.startswith(b"%PDF-") and len(result) > 5000


def test_old_report_does_not_claim_old_ai_is_current():
    data = sample()
    data["report_outdated"] = True
    html = render_html("测试类目", data)
    assert "AI 建议基于旧规则" in html and "有条件进入 &lt;建议&gt;" not in html
