from openpyxl import Workbook

from core.step15_display import format_indicator_text, format_text, format_workbook
from core.step15_trend_detail import trend_detail


def test_display_precision_formats_text_without_rounding_decisions():
    assert format_text("同比+5.35%，占比60%，评分4.313分，季节波动系数1.981倍") == "同比+5.4%，占比60.0%，评分4.3分，季节波动系数2.0倍"
    assert format_text("评分数11273条，价格$2.48，关键词100L") == "评分数11273条，价格$2.48，关键词100L"
    assert format_text("合计：1.98（峰2025-07 / 谷2024-12）", season_detail=True) == "合计：2.0（峰2025-07 / 谷2024-12）"
    assert format_text("两年峰谷比分别为1.98与1.90，以较大值1.98判定（≤2.5）。") == "两年峰谷比分别为2.0与1.9，以较大值2.0判定（≤2.5）。"
    assert format_text("月需求量估算796.54件，样本GMV约2167万美元/月。") == "月需求量估算797件，样本GMV约USD 21.7M/月。"
    row = {"指标":"评分", "单位":"分", "实际值":4.199, "判定":"不达标", "原表标准":"≥ 4.2 分", "证据与限制":"有效率99.96%"}
    formatted = format_indicator_text(row)
    assert formatted["实际值"] == 4.199 and formatted["判定"] == "不达标"
    assert formatted["证据与限制"] == "有效率100.0%"
    assert row["证据与限制"] == "有效率99.96%"


def test_gmv_compact_billions_and_precise_threshold():
    assert format_text("样本GMV约1500000000美元/月") == "样本GMV约USD 1.5B/月"
    row = {"指标": "类目GMV估算", "原表标准": "≥ 123456 美元/月", "实际值": 1_500_000_000}
    shown = format_indicator_text(row)
    assert shown["原表标准"] == "≥ USD 0.123456M/月"
    assert shown["实际值"] == 1_500_000_000


def test_workbook_number_formats_keep_underlying_numeric_values():
    wb = Workbook(); ws = wb.active; ws.title = "选品指标判定"
    ws.append(["指标", "实际值", "单位", "判定", "原表标准", "证据与限制"])
    ws.append(["本土卖家占比", 36.49, "%", "不达标", "< 20%", "覆盖99.96%"])
    ws.append(["评分", 4.313, "分", "达标", "≥ 4.2 分", ""])
    ws.append(["季节波动系数", 1.981, "倍", "达标", "≤ 2.5", "合计1.98（峰2025-07）"])
    ws.append(["趋势方向（站内）", "+5.35%", None, "达标", "> -20%", "同比+5.35%"])
    ws.append(["月需求量估算", 796.54, "件/变体/月", "达标", "≥500", ""])
    ws.append(["类目GMV估算", 21670600.46, "USD/月", "达标", "≥100000", ""])
    ai = wb.create_sheet("AI市场建议"); ai.append(["项目", "内容"]); ai.append(["AI建议", "评分4.313分，占比36.49%"])
    format_workbook(wb)
    assert ws["B2"].value == 36.49 and ws["B2"].number_format == '0.0"%"'
    assert ws["B3"].value == 4.313 and ws["B3"].number_format == "0.0"
    assert ws["B4"].value == 1.981 and ws["B4"].number_format == "0.0"
    assert ws["B5"].value == 5.35 and ws["B5"].number_format == '+0.0"%";-0.0"%";0.0"%"'
    assert ws["C5"].value == "%" and ws["E5"].value == "> -20.0%"
    assert ws["B6"].value == 796.54 and ws["B6"].number_format == "0"
    assert ws["B7"].value == 21670600.46 and ws["B7"].number_format == '"USD "0.0,,"M/月"'
    assert ws["E7"].value == "≥ USD 0.1M/月"
    assert ai["B2"].value == "评分4.3分，占比36.5%"
    wb.close()


def test_trend_detail_recovers_only_complete_consistent_months():
    row = {"实际值":"+5.35%", "证据与限制":"有效核心词 2/4；词A：2026-07 -2.34%、2026-08 +0%、2026-09 +3.46%；词B：2026-07 +1%、2026-08 +2%、2026-09 +3%；合计：2026-07 -1.11%、2026-08 +1%、2026-09 +3.5%"}
    detail = trend_detail(row)
    assert detail["months"] == ["2026-07", "2026-08", "2026-09"]
    assert detail["words"][0] == {"name":"词A", "values":["-2.3%", "+0.0%", "+3.5%"]}
    assert detail["total"] == ["-1.1%", "+1.0%", "+3.5%"] and detail["mean"] == "+5.4%"
    invalid = dict(row, 证据与限制=row["证据与限制"].replace("词B：2026-07", "词B：2026-06"))
    assert trend_detail(invalid) is None
