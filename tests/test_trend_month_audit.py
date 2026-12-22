from types import SimpleNamespace

from steps.step05_keyword_data import Step05KeywordData
from steps.step08_keyword_report import Step08KeywordReport


def test_fallback_month_is_recorded_logged_and_displayed(monkeypatch):
    class MCP:
        def keyword_trend(self, keyword, month):
            return {"month": "202609", "requested_month": month, "search_volume": 123, "status": "ok"}

        def aba_weekly_bid(self, *args):
            return {}

        def google_trend(self, *args):
            return {}

    ctx = SimpleNamespace(mcp=lambda: MCP())
    step = Step05KeywordData()
    logs = []
    monkeypatch.setattr(step, "log", lambda ctx, message: logs.append(message))
    monkeypatch.setattr(step, "_google_evidence", lambda *args: None)
    rec = step._mine_one(ctx, "coffee machine", "202610")
    assert (rec["station_trend_requested_month"], rec["station_trend_month"]) == ("202610", "202609")
    assert any("202610" in line and "202609" in line for line in logs)
    report = Step08KeywordReport()
    for df in (report._build_core_sheet(["coffee machine"], {"coffee machine": rec}, {}, {}, 1.5),
               report._build_table_sheet(["coffee machine"], {"coffee machine": rec}, {})):
        assert df.loc[0, "站内数据月份"] == "202609"
        assert df.loc[0, "站内月搜索量"] == 123


def test_old_keyword_record_does_not_claim_a_data_month():
    report = Step08KeywordReport()
    df = report._build_table_sheet(["old"], {"old": {"monthly_search_volume": 7}}, {})
    assert df.loc[0, "站内数据月份"] == "旧记录未标注"
