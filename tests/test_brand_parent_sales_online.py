"""14.6 在线父体月销量补查。所有请求均使用接口替身。"""
import json
from unittest.mock import Mock

import openpyxl
import pytest

from tools.brand_monthly_split.s14_6_estimate import run_plan_e_estimation


def _family(asin, sales=None, **fields):
    return {"parent_monthly_sales": sales, "children": [{"asin": asin, **fields}]}


def _run(folder, periods, provider=None, **kwargs):
    for families in periods.values():
        for parent, family in families.items():
            family["parent_asin"] = parent
    result = run_plan_e_estimation(
        {"families_by_month": periods}, list(periods), folder, site="德国站", provider=provider, **kwargs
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
def test_live_parent_sales_reuses_cached_and_incremental_fetches_missing(tmp_path, wrapped):
    periods = {
        month: {"P": _family("X"), "Q": _family("Y")}
        for month in ("2026-03", "2026-04")
    }
    path = tmp_path / "keepa_parent_sales.json"
    # X 已有本地成功缓存，Y 上次失败留有 _error → 仅增量补查 Y，不重复查 X
    path.write_text(json.dumps({"X": {"2026-03": 999, "2026-04": 888}, "Y": {"_error": "ReadTimeout"}}))
    logs = []
    provider = Mock()
    raw = {"series": {"parentSales": [
        {"date": "2026-03", "value": 24}, {"date": "2026-04", "value": "9"},
    ]}}
    provider.return_value = {"code": 200, "data": raw} if wrapped else raw

    got = _run(tmp_path, periods, provider, log=logs.append)
    assert got == {
        ("2026-03", "X"): 999, ("2026-04", "X"): 888,
        ("2026-03", "Y"): 24, ("2026-04", "Y"): 9,
    }
    provider.assert_called_once_with("asin_sales_trend", {
        "marketplace": "DE", "asin": "Y", "metrics": ["parentSales"],
        "monthRange": {"startDate": "2026-03", "endDate": "2026-04"},
    })
    assert json.loads(path.read_text()) == {
        "X": {"2026-03": 999, "2026-04": 888},
        "Y": {"2026-03": 24, "2026-04": 9},
    }
    assert any("本地缓存命中 1 个，需在线补查 1 个" in m for m in logs)
    assert any("父体销量在线补查进度: 1/1" in m for m in logs)

    # 再次运行时 X/Y 均命中缓存，0 次在线请求
    provider.reset_mock()
    assert _run(tmp_path, periods, provider) == got
    provider.assert_not_called()

    # 显式关闭缓存复用（reuse_parent_sales_cache=False）可强制全量重查
    provider.return_value = {"code": 200, "data": {"series": {"parentSales": [{"date": "2026-03", "value": 32}, {"date": "2026-04", "value": 11}]}}} if wrapped else {"series": {"parentSales": [{"date": "2026-03", "value": 32}, {"date": "2026-04", "value": 11}]}}
    got2 = _run(tmp_path, periods, provider, reuse_parent_sales_cache=False)
    assert got2 == {
        ("2026-03", "X"): 32, ("2026-04", "X"): 11,
        ("2026-03", "Y"): 32, ("2026-04", "Y"): 11,
    }
    assert provider.call_count == 2


def test_export_values_including_zero_do_not_trigger_parent_sales_lookup(tmp_path):
    periods = {"2026-03": {"P": _family("X", 0), "Q": _family("Y", monthly_sales=23)}}
    provider = Mock()
    assert _run(tmp_path, periods, provider) == {("2026-03", "X"): 0, ("2026-03", "Y"): 23}
    provider.assert_not_called()


def test_empty_month_is_zero_but_request_failure_remains_missing(tmp_path):
    # X 失败不落盘 _error，仍保持缺失 None；Y 空数据记为 0 并落盘缓存
    periods = {"2026-03": {"P": _family("X"), "Q": _family("Y")}}
    provider = Mock(side_effect=[RuntimeError("offline"), {"series": {"parentSales": []}}])
    assert _run(tmp_path, periods, provider) == {("2026-03", "X"): None, ("2026-03", "Y"): 0}
    saved = json.loads((tmp_path / "keepa_parent_sales.json").read_text())
    assert "X" not in saved and saved["Y"] == {}


def test_offline_parent_sales_still_uses_supplied_index(tmp_path):
    periods = {"2026-03": {"P": _family("X")}}
    assert _run(tmp_path, periods) == {("2026-03", "X"): None}
    (tmp_path / "keepa_parent_sales.json").write_text(json.dumps({"X": {"2026-03": 77}}))
    assert _run(tmp_path, periods) == {("2026-03", "X"): 77}


def test_multi_variant_all_dual_empty_skips_mcp_and_preserves_row_contract(tmp_path):
    """多变体全员双空家族跳过在线 MCP 补查且销量恒为 0；单变体或任一子体有信号仍正常查。"""
    periods = {
        "2026-03": {
            # 多变体全员双空：A1 全周期 0 应被主表剔除；A2 在 2026-04 有正销量，2026-03 应保留 0 销量行
            "P_EMPTY": {
                "parent_asin": "P_EMPTY",
                "parent_monthly_sales": None,
                "children": [
                    {"asin": "A1", "price": 20.0},
                    {"asin": "A2", "price": 20.0},
                ],
            },
            # 多变体但 B1 有流量词：仍需在线补查
            "P_TRAF": {
                "parent_asin": "P_TRAF",
                "parent_monthly_sales": None,
                "children": [
                    {"asin": "B1", "traffic_count": 10, "price": 20.0},
                    {"asin": "B2", "price": 20.0},
                ],
            },
            # 单变体双空：按封顶 25 规则仍需在线补查
            "P_SINGLE": {
                "parent_asin": "P_SINGLE",
                "parent_monthly_sales": None,
                "children": [{"asin": "C1", "price": 20.0}],
            },
        },
        "2026-04": {
            # A2 在次月有明确父体销量与档位，因此全周期总销量 > 0
            "P_EMPTY": {
                "parent_asin": "P_EMPTY",
                "parent_monthly_sales": 200,
                "children": [
                    {"asin": "A1", "price": 20.0},
                    {"asin": "A2", "child_sales_tier_raw": "100+", "price": 20.0},
                ],
            },
        },
    }
    queried: list[str] = []
    logs: list[str] = []

    def fake_provider(tool, args):
        queried.append(args["asin"])
        return {"series": {"parentSales": [{"date": "2026-03", "value": 80}]}}

    res = run_plan_e_estimation(
        {"families_by_month": periods},
        ["2026-03", "2026-04"],
        tmp_path,
        site="美国站",
        provider=fake_provider,
        log=logs.append,
    )
    assert set(queried) == {"B1", "B2", "C1"}
    assert "A1" not in queried and "A2" not in queried
    assert any("跳过纯多变体全员双空 2 个" in m for m in logs)

    wb = openpyxl.load_workbook(res["files"]["monthly_workbook"], read_only=True, data_only=True)
    try:
        rows_03 = list(wb["2026-03"].values)
        h = rows_03[0]
        by_asin_03 = {dict(zip(h, r))["变体ASIN"]: dict(zip(h, r))["变体月销量"] for r in rows_03[1:]}
    finally:
        wb.close()
    assert "A1" not in by_asin_03  # 全周期 0 自动剔除
    assert by_asin_03["A2"] == 0   # 次月有正销量，本月 0 销量行完整保留
    assert by_asin_03["C1"] == 25  # 单变体无档位封顶 25


def test_concurrent_parent_sales_fetch_and_429_downgrade(tmp_path, monkeypatch):
    """受控并发可多请求并行在途，遇 429 时自动降并发并保护其他 ASIN 正常完成。"""
    import threading
    import time as _time

    asins = [f"B00000000{i}" for i in range(6)]
    periods = {"2026-03": {f"P{i}": _family(a) for i, a in enumerate(asins)}}
    guard = threading.Lock()
    active = 0
    max_active = 0
    logs: list[str] = []

    monkeypatch.setattr("tools.brand_monthly_split.s14_6_estimate._RATE_LIMIT_BASE_SECONDS", 0.05)

    def concurrent_provider(tool, args):
        nonlocal active, max_active
        with guard:
            active += 1
            max_active = max(max_active, active)
        _time.sleep(0.08)
        with guard:
            active -= 1
        if args["asin"] == asins[0]:
            raise RuntimeError("HTTP 429 Too Many Requests")
        return {"series": {"parentSales": [{"date": "2026-03", "value": 42}]}}

    got = _run(tmp_path, periods, concurrent_provider, parent_sales_concurrency=3, log=logs.append)
    assert max_active >= 2, f"期望受控并发生效, 实际 max_active={max_active}"
    assert got[("2026-03", asins[0])] is None
    for a in asins[1:]:
        assert got[("2026-03", a)] == 42
    assert any("并发=3" in m for m in logs)
    assert any("429 限流退避: 并发降为 2" in m for m in logs)
    saved = json.loads((tmp_path / "keepa_parent_sales.json").read_text())
    assert asins[0] not in saved
    assert len(saved) == 5


def test_concurrent_mcp_client_clones_and_closes_worker_sessions(tmp_path, monkeypatch):
    """传入真实 MCPClient.call_raw 且并发 > 1 时，自动为工作线程克隆 allow_concurrent=True 且带平滑限速间隔的会话并收尾关闭。"""
    from core.config import Config
    from core.mcp import MCPClient
    from tools.brand_monthly_split.s14_6_estimate import DEFAULT_PARENT_SALES_MIN_INTERVAL

    base = MCPClient(Config({
        "DRY_RUN": False, "SITE": "美国",
        "SS_MCP_URL": "https://mcp.sellersprite.com/v2/mcp", "SS_MCP_KEY": "k",
    }))
    created: list[MCPClient] = []
    closed: list[MCPClient] = []
    orig_clone = MCPClient.clone

    def tracked_clone(self, *, allow_concurrent=None, http_timeout=None, min_interval=None):
        c = orig_clone(self, allow_concurrent=allow_concurrent, http_timeout=http_timeout, min_interval=min_interval)
        created.append(c)

        def fake_call_raw(tool, args, retries=5):
            return {"series": {"parentSales": [{"date": "2026-03", "value": 15}]}}

        def fake_close():
            closed.append(c)

        c.call_raw = fake_call_raw  # type: ignore[method-assign]
        c.close = fake_close        # type: ignore[method-assign]
        return c

    monkeypatch.setattr(MCPClient, "clone", tracked_clone)
    logs: list[str] = []
    periods = {"2026-03": {f"P{i}": _family(f"X{i}") for i in range(4)}}
    got = _run(tmp_path, periods, base.call_raw, parent_sales_concurrency=3, log=logs.append)
    assert all(got[("2026-03", f"X{i}")] == 15 for i in range(4))
    assert len(created) >= 1
    assert all(c._allow_concurrent is True for c in created)
    assert all(c._min_interval == DEFAULT_PARENT_SALES_MIN_INTERVAL for c in created)
    assert any("平滑限速=1.58s(约38次/分)" in m for m in logs)
    assert len(closed) == len(created)
