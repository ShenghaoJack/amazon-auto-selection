"""步骤11: 新版反查页"未能找到…流量来源"空态应判为 empty(跳过该组), 而不是等到超时整步失败。"""
from __future__ import annotations

from types import SimpleNamespace

import steps.step11_traffic_source as s11


class _Loc:
    def __init__(self, visible: bool):
        self._visible = visible

    @property
    def first(self):
        return self

    def is_visible(self):
        return self._visible

    def wait_for(self, state="visible", timeout=0):
        if not self._visible:
            raise TimeoutError("not visible")


class _Page:
    """只有 visible_selectors 中的选择器可见; 混合 CSS/text= 的逗号列表直接报错(模拟 Playwright)。"""

    def __init__(self, visible_selectors):
        self.visible = set(visible_selectors)
        self.queried = []

    def locator(self, selector):
        self.queried.append(selector)
        if "," in selector and "text=" in selector:
            raise ValueError("mixed selector list is not supported")
        return _Loc(selector in self.visible)


class _Browser:
    def wait_selector(self, page, selector, timeout=0):
        raise TimeoutError("no error toast")


def _step():
    st = s11.Step11TrafficSource()
    st.log = lambda ctx, msg: None
    return st


def test_new_no_data_page_returns_empty(monkeypatch):
    monkeypatch.setattr(s11.time, "sleep", lambda s: None)
    page = _Page({"text=未能找到近30天或对应月份"})
    assert _step()._wait_results(SimpleNamespace(), _Browser(), page, timeout=30) == "empty"


def test_legacy_table_empty_text_still_returns_empty(monkeypatch):
    monkeypatch.setattr(s11.time, "sleep", lambda s: None)
    page = _Page({".el-table__empty-text"})
    assert _step()._wait_results(SimpleNamespace(), _Browser(), page, timeout=30) == "empty"


def test_rows_visible_returns_ok(monkeypatch):
    monkeypatch.setattr(s11.time, "sleep", lambda s: None)
    page = _Page({".el-table__row"})
    assert _step()._wait_results(SimpleNamespace(), _Browser(), page, timeout=30) == "ok"


def test_empty_state_checked_before_broad_export_selector(monkeypatch):
    """空结果页上即使有宽泛的 export 类元素可见, 也应判 empty 而不是去导出。"""
    monkeypatch.setattr(s11.time, "sleep", lambda s: None)
    export_sel = ("button:has-text('导出'):not([disabled]), "
                  "[class*=export-btn]:not([disabled]), [class*=export]:not([disabled])")
    page = _Page({"text=未能找到近30天或对应月份", export_sel})
    assert _step()._wait_results(SimpleNamespace(), _Browser(), page, timeout=30) == "empty"


def test_empty_helper_ignores_locator_errors():
    class _Broken:
        def locator(self, selector):
            raise RuntimeError("page closed")

    assert s11._empty_result_visible(_Broken()) is False



def test_empty_group_logs_all_asins_and_resumes_without_export(tmp_path, monkeypatch):
    from steps._export_guard import GroupCheckpoint, identity
    monkeypatch.setattr(s11.time, "sleep", lambda _: None)
    monkeypatch.setattr(s11, "dismiss_sellersprite_promotions", lambda *args: None)
    step = _step()
    logs = []
    step.log = lambda ctx, msg: logs.append(msg)
    for method in ("_shot", "_select_site", "_select_month", "_fill_asins", "_click_query"):
        monkeypatch.setattr(step, method, lambda *args, **kwargs: None)
    monkeypatch.setattr(step, "_wait_results", lambda *args: "empty")
    monkeypatch.setattr(step, "_export_with_retry", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("empty group exported")))
    browser = SimpleNamespace(goto=lambda *args: None)
    asins = ["B0HTC7T392", "B0HTD6QDNK"]
    checkpoint = GroupCheckpoint(tmp_path, identity(asins, "美国", "最近30天"))
    checkpoint.save(status="first_empty")
    page = object()
    assert step._run_group(SimpleNamespace(), browser, page, 1, asins, "美国", "最近30天", 10, str(tmp_path)) is page
    assert all(asin in " ".join(logs) for asin in asins)
    assert "查询无流量来源数据" in " ".join(logs)
    assert checkpoint.read()["status"] == "no_data"
    assert step._already_downloaded(asins, {p.name for p in tmp_path.iterdir()}, str(tmp_path), site="美国", month="最近30天")
    assert not step._already_downloaded(asins, {p.name for p in tmp_path.iterdir()}, str(tmp_path), site="美国", month="2026-09")


def test_platform_error_does_not_become_no_data(tmp_path, monkeypatch):
    import pytest
    monkeypatch.setattr(s11.time, "sleep", lambda _: None)
    monkeypatch.setattr(s11, "dismiss_sellersprite_promotions", lambda *args: None)
    step = _step()
    for method in ("_shot", "_select_site", "_select_month", "_fill_asins", "_click_query"):
        monkeypatch.setattr(step, method, lambda *args, **kwargs: None)
    monkeypatch.setattr(step, "_wait_results", lambda *args: "error")
    with pytest.raises(s11.BrowserError):
        step._run_group(SimpleNamespace(), SimpleNamespace(goto=lambda *args: None), object(), 1, ["B0HTC7T392"], "美国", "2026-09", 10, str(tmp_path))
    assert not list(tmp_path.glob("*.no-content"))
