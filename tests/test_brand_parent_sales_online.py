"""14.6 在线父体月销量补查。所有请求均使用接口替身。"""
import json
from unittest.mock import Mock

import openpyxl
import pytest

from tools.brand_monthly_split.s14_6_estimate import run_plan_e_estimation


def _family(asin, sales=None, **fields):
    return {"parent_monthly_sales": sales, "children": [{"asin": asin, **fields}]}


def _run(folder, periods, provider=None):
    for families in periods.values():
        for parent, family in families.items():
            family["parent_asin"] = parent
    result = run_plan_e_estimation(
        {"families_by_month": periods}, list(periods), folder, site="德国站", provider=provider,
    )
    wb = openpyxl.load_workbook(result["files"]["audit_workbook"], read_only=True, data_only=True)
    try:
        rows = wb["审计明细"].values
        headers = next(rows)
        return {(r["month"], r["child_asin"]): r["parent_sales"]
                for r in (dict(zip(headers, row)) for row in rows)}
    finally:
        wb.close()


@pytest.mark.parametrize("wrapped", [False, True])
def test_live_parent_sales_ignores_old_index_and_refreshes_each_run(tmp_path, wrapped):
    periods = {month: {"P": _family("X")} for month in ("2026-03", "2026-04")}
    path = tmp_path / "keepa_parent_sales.json"
    path.write_text(json.dumps({"X": {"2026-03": 999}, "OLD": {"2026-03": 123}}))
    provider = Mock()
    for units in (24, 32):
        raw = {"series": {"parentSales": [
            {"date": "2026-03", "value": units}, {"date": "2026-04", "value": "9"},
        ]}}
        provider.return_value = {"code": 200, "data": raw} if wrapped else raw
        assert _run(tmp_path, periods, provider) == {("2026-03", "X"): units, ("2026-04", "X"): 9}
        provider.assert_called_once_with("asin_sales_trend", {
            "marketplace": "DE", "asin": "X", "metrics": ["parentSales"],
            "monthRange": {"startDate": "2026-03", "endDate": "2026-04"},
        })
        assert json.loads(path.read_text()) == {"X": {"2026-03": units, "2026-04": 9}}
        provider.reset_mock()


def test_export_values_including_zero_do_not_trigger_parent_sales_lookup(tmp_path):
    periods = {"2026-03": {"P": _family("X", 0), "Q": _family("Y", monthly_sales=23)}}
    provider = Mock()
    assert _run(tmp_path, periods, provider) == {("2026-03", "X"): 0, ("2026-03", "Y"): 23}
    provider.assert_not_called()


def test_empty_month_is_zero_but_request_failure_remains_missing(tmp_path):
    (tmp_path / "keepa_parent_sales.json").write_text(json.dumps({"X": {"2026-03": 999}}))
    periods = {"2026-03": {"P": _family("X"), "Q": _family("Y")}}
    provider = Mock(side_effect=[RuntimeError("offline"), {"series": {"parentSales": []}}])
    assert _run(tmp_path, periods, provider) == {("2026-03", "X"): None, ("2026-03", "Y"): 0}


def test_offline_parent_sales_still_uses_supplied_index(tmp_path):
    periods = {"2026-03": {"P": _family("X")}}
    assert _run(tmp_path, periods) == {("2026-03", "X"): None}
    (tmp_path / "keepa_parent_sales.json").write_text(json.dumps({"X": {"2026-03": 77}}))
    assert _run(tmp_path, periods) == {("2026-03", "X"): 77}
