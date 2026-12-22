from types import SimpleNamespace

import pytest

from core.errors import StepFailedError
from steps import step12_competitor_submit as mod


def _step(monkeypatch, results):
    step = mod.Step12CompetitorSubmit()
    step.log = lambda *args: None
    monkeypatch.setattr(mod.time, 'sleep', lambda _: None)
    monkeypatch.setattr(step, '_platform_task_name_real', lambda *args: None)
    for name in ('_select_site', '_select_month', '_fill_asins', '_click_by_text',
                 '_uncheck_show_all_variants', '_check_quota', '_handle_export_dialog'):
        monkeypatch.setattr(step, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(step, '_export_task_snapshot', lambda *args: set())
    clicks = []
    monkeypatch.setattr(step, '_click_export', lambda *args: clicks.append(1))
    monkeypatch.setattr(step, '_wait_export_task_created', lambda *args, **kwargs: next(results))
    browser = SimpleNamespace(goto=lambda *args, **kwargs: None,
                              wait_selector=lambda *args, **kwargs: None)
    return step, clicks, browser


def test_pre_submit_failure_is_retried(monkeypatch):
    step, clicks, browser = _step(monkeypatch, iter(['task-2']))
    attempts = []
    def select_site(*args):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError('temporary failure before export')
    monkeypatch.setattr(step, '_select_site', select_site)
    ctx = SimpleNamespace(config={'COMPETITOR_MONTH': '2026-09'})
    assert step._submit_group_real(ctx, browser, object(), '美国', ['B000000001'], True) == 'task-2'
    assert len(attempts) == 2 and len(clicks) == 1


def test_unconfirmed_export_is_not_resubmitted(monkeypatch):
    step, clicks, browser = _step(monkeypatch, iter([None]))
    ctx = SimpleNamespace(config={'COMPETITOR_MONTH': '2026-09'})
    with pytest.raises(StepFailedError, match='可能已提交.*避免重复扣费'):
        step._submit_group_real(ctx, browser, object(), '美国', ['B000000001'], True)
    assert len(clicks) == 1


class _FakeEl:
    def __init__(self, visible=True, text="", attrs=None):
        self._visible = visible
        self._text = text
        self._attrs = attrs or {}

    def is_visible(self):
        return self._visible

    def inner_text(self, timeout=None):
        return self._text

    def get_attribute(self, name):
        return self._attrs.get(name)


class _FakeLocator:
    def __init__(self, items):
        self._items = list(items)

    def count(self):
        return len(self._items)

    def nth(self, i):
        return self._items[i]

    @property
    def first(self):
        return self._items[0] if self._items else _FakeEl(visible=False)

    def all(self):
        return list(self._items)


class _FakePage:
    def __init__(self, mapping=None, url="https://www.sellersprite.com/v3/competitor-lookup"):
        self._mapping = mapping or {}
        self.url = url
        self.shots = []

    def locator(self, sel):
        return _FakeLocator(self._mapping.get(sel, []))

    def screenshot(self, path, **kwargs):
        self.shots.append(path)


def test_query_wait_timeout_prefers_query_wait_timeout():
    step = mod.Step12CompetitorSubmit()
    assert step._query_wait_timeout(SimpleNamespace(config={'QUERY_WAIT_TIMEOUT': '300', 'DOWNLOAD_TIMEOUT': '120'})) == 300
    assert step._query_wait_timeout(SimpleNamespace(config={'QUERY_WAIT_TIMEOUT': '', 'DOWNLOAD_TIMEOUT': '180'})) == 180
    assert step._query_wait_timeout(SimpleNamespace(config={})) == step._DEFAULT_QUERY_TIMEOUT


def test_wait_query_results_fails_fast_on_page_error(tmp_path, monkeypatch):
    step = mod.Step12CompetitorSubmit()
    step.log = lambda *args: None
    monkeypatch.setattr(mod.time, 'sleep', lambda _: None)
    page = _FakePage({
        ".el-message--error, [class*=error-msg], [class*=error-message]": [
            _FakeEl(visible=True, text="单次最多支持查询200个ASIN")
        ],
    })
    ctx = SimpleNamespace(
        config={},
        paths=SimpleNamespace(step_dir=lambda n: str(tmp_path / f"step{n}")),
    )
    with pytest.raises(mod.BrowserError, match="单次最多支持查询200个ASIN"):
        step._wait_query_results(ctx, None, page, first_asin="B00004UE8O", attempt=1, timeout_sec=60)
    assert len(page.shots) == 1


def test_wait_query_results_detects_blocking_dialog(tmp_path, monkeypatch):
    step = mod.Step12CompetitorSubmit()
    step.log = lambda *args: None
    monkeypatch.setattr(mod.time, 'sleep', lambda _: None)
    page = _FakePage({
        ".el-dialog, .el-message-box": [
            _FakeEl(visible=True, text="操作过于频繁，请完成滑块验证")
        ],
    })
    ctx = SimpleNamespace(
        config={},
        paths=SimpleNamespace(step_dir=lambda n: str(tmp_path / f"step{n}")),
    )
    with pytest.raises(mod.BrowserError, match="滑块验证"):
        step._wait_query_results(ctx, None, page, first_asin="B00004UE8O", attempt=1, timeout_sec=60)
    assert len(page.shots) == 1


def test_wait_query_results_accepts_non_table_ready_export_button(monkeypatch):
    step = mod.Step12CompetitorSubmit()
    step.log = lambda *args: None
    monkeypatch.setattr(mod.time, 'sleep', lambda _: None)
    page = _FakePage({
        "//*[self::button or self::a or self::span][contains(., '导出')]": [
            _FakeEl(visible=True, text="我的导出"),
            _FakeEl(visible=True, text="导出数据", attrs={"class": "el-button is-disabled"}),
            _FakeEl(visible=True, text="导出Excel", attrs={"class": "el-button"}),
        ],
    })
    ctx = SimpleNamespace(config={})
    assert step._wait_query_results(ctx, None, page, first_asin="B00004UE8O", attempt=1, timeout_sec=30) == "export_btn"


def test_wait_query_results_timeout_includes_diagnostics_and_screenshot(tmp_path, monkeypatch):
    step = mod.Step12CompetitorSubmit()
    step.log = lambda *args: None
    monkeypatch.setattr(mod.time, 'sleep', lambda _: None)
    now = [100.0]
    def fake_monotonic():
        val = now[0]
        now[0] += 15.0
        return val
    monkeypatch.setattr(mod.time, 'monotonic', fake_monotonic)
    page = _FakePage({
        ".el-loading-mask, [class*=loading-mask]": [_FakeEl(visible=True)],
    })
    ctx = SimpleNamespace(
        config={},
        paths=SimpleNamespace(step_dir=lambda n: str(tmp_path / f"step{n}")),
    )
    with pytest.raises(mod.BrowserError, match=r"超时\(10s\).*loading=可见.*table=0/0.*截图="):
        step._wait_query_results(ctx, None, page, first_asin="B00004UE8O", attempt=2, timeout_sec=10)
    assert len(page.shots) == 1
