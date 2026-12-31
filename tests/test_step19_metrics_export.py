"""步骤 19 交付：区分属性差异与款数、正向覆盖与已知率、属性品牌与方案品牌。"""
import openpyxl

from scripts.build_integrated_report_html import _innovation_section
from tools.product_innovation.report import export


def _data():
    counts = dict(subtype="台式", old=4, new=5, unknown=1, total=10, brands=4,
                  confirmed=1, pending=1, controls=1, early=1, missing_last=1,
                  signal_asins=1, signal_families=1, signal_count=2)
    return {
        "summary": {**counts, "variants": 11, "old": 5, "untyped": 1},
        "counts": [counts],
        "matrix": [dict(subtype="台式", dim=dim, old=4, new=5, confirmed=1, pending=0,
                        signal_count=1, signal_asins=1, signal_families=1)
                   for dim in ("功能", "结构")],
        "deltas": [dict(subtype="台式", dim="功能", old_n=4, old_known=0, old_rate=0,
                        group_n=2, group_known=1, group_rate=.5, control_n=1, control_known=1, control_rate=0)],
        "baseline": [
            dict(subtype="台式", dim="功能", attr="预约", decision="不适用",
                 old=dict(n=4, known=4, hits=0, rate=0, top=""),
                 new=dict(n=5, known=0, hits=0, rate=0, top="")),
            dict(subtype="台式", dim="结构", attr="开合方案", decision="必备方案", multi_solution=True, brands=4,
                 old=dict(n=4, known=4, hits=4, rate=1, top="滑盖", top_brands=2, top_families=3),
                 new=dict(n=5, known=3, hits=2, rate=.4)),
        ],
        "brand_analysis": {"ladders": [dict(brand="Sample", subtype="台式", old=2, new=2, unknown=1, total=5)]},
    }


def test_report_uses_known_rates_and_actual_top_brands(tmp_path):
    out = tmp_path / "metrics.xlsx"
    export(_data(), out)
    wb = openpyxl.load_workbook(out, data_only=True)
    try:
        sheet = wb["属性覆盖率"]
        header, negative, scheme = list(sheet.values)[1:]
        assert header[4:8] == ("全量老品覆盖", "老品覆盖", "新品覆盖", "研发分层")
        assert negative[4:7] == (0, 0, "—")
        assert negative[8:10] == (1, 0)
        assert scheme[5:7] == (1, .4)
        assert scheme[8:] == (1, .6, "滑盖", 2, 3)
        delta = wb["四维差异"]
        assert [cell.value for cell in delta[2][6:9]] == ["—", .5, 0]
        assert "已知 1/2 款" in delta["H2"].comment.text
        assert "年龄未知1" in wb["品牌产品阶梯"]["D2"].value
        assert "年龄未知1" in wb["四维架构与机会"]["B2"].value
        assert "1款 · 1家族 · 1条" in wb["四维架构与机会"]["H2"].value
        overview = wb["细分概览"]
        _, subtype, overall = list(overview.values)
        assert subtype[-6:] == (10, 1, 1, 1, 1, 2)
        assert overall[-6:] == (11, 1, 1, 1, 1, 2)
        assert overview.auto_filter.ref.endswith("2")
    finally:
        wb.close()


def test_integrated_report_keeps_distinct_counts_and_legacy_matrix():
    data = _data()
    samples, matrix = _innovation_section(data)["tables"]
    assert samples["rows"][1]["values"] == ["全类目合计", 11, 5, 5, 1, 1, 1, 1, 1, 1, 1, 1, 2]
    assert [row["values"][-3:] for row in matrix["rows"]] == [[1, 1, 1], [1, 1, 1]]
    legacy, = _innovation_section({"matrix": [{"subtype": "旧细分", "dim": "功能"}]})["tables"]
    assert len(legacy["headers"]) == 9


def test_full_legacy_snapshot_recomputed_only_in_memory(tmp_path):
    data = {
        "summary": {"as_of": "2026-10-31", "variants": 4},
        "products": [dict(asin=f"A{i}", brand="Demo", family=f"F{i}", subtype="挂式", age="老品",
                          attrs={"联网方式": "无联网"}, last_month="2026-10") for i in range(4)],
        "baseline": [dict(subtype="挂式", dim="技术", attr="联网方式")],
        "matrix": [dict(subtype="挂式", dim="技术", required="联网方式=无联网")],
    }
    out = tmp_path / "legacy.xlsx"
    export(data, out)
    wb = openpyxl.load_workbook(out, data_only=True)
    try:
        assert wb["属性覆盖率"]["F3"].value == 0
        assert wb["属性覆盖率"]["I3"].value == 1
        assert all(row[3] == "—" for row in list(wb["四维架构与机会"].values)[1:])
    finally:
        wb.close()
    _, matrix = _innovation_section(data)["tables"]
    assert all(not row["values"][4] for row in matrix["rows"])
    assert data["matrix"][0]["required"] == "联网方式=无联网"
