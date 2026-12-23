"""Regression tests for the Element UI option used by competitor exports."""
from types import SimpleNamespace

import pytest

from core.errors import StepFailedError
from steps.step12_competitor_submit import Step12CompetitorSubmit


@pytest.fixture(scope="module")
def browser():
    from pathlib import Path

    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        executable = pw.chromium.executable_path
        if not Path(executable).is_file():
            pytest.skip("Local Chromium is required for the checkbox tests")
        instance = pw.chromium.launch(executable_path=executable)
        yield instance
        instance.close()


@pytest.fixture
def page(browser):
    tab = browser.new_page()
    yield tab
    tab.close()


@pytest.mark.parametrize("initial,keep", [(True, False), (False, False), (False, True), (True, True)])
def test_wait_for_visible_variant_option_and_confirm(page, initial, keep):
    page.set_content("""
        <label class="el-checkbox" hidden>展示所有变体</label>
        <main style="margin: 120px"><label id="option" hidden>展示所有变体</label></main>
    """)
    page.evaluate("""initial => {
        window.clicks = 0;
        const option = document.querySelector('#option');
        option.className = initial ? 'el-checkbox is-checked' : 'el-checkbox';
        option.onclick = () => {
            window.clicks++;
            setTimeout(() => option.classList.toggle('is-checked'), 100);
        };
        setTimeout(() => option.hidden = false, 200);
    }""", initial)
    step = Step12CompetitorSubmit()
    ctx = SimpleNamespace(config={"SS_KEEP_SHOW_ALL_VARIANTS": "true"} if keep else {})
    step.log = lambda *_: None
    step._uncheck_show_all_variants(ctx, page)
    assert page.locator("#option").evaluate("el => el.classList.contains('is-checked')") == keep
    assert page.evaluate("window.clicks") == int(initial != keep)


@pytest.mark.parametrize("markup", ["", '<label class="el-checkbox is-checked">展示所有变体</label>'])
def test_missing_or_unresponsive_option_stops_submission(page, markup):
    page.set_content(markup)
    step = Step12CompetitorSubmit()
    step.log = lambda *_: None
    with pytest.raises(StepFailedError, match="本次未点击导出"):
        step._uncheck_show_all_variants(SimpleNamespace(config={}), page)


def test_wait_query_results_switches_card_view_to_list_view(page):
    """回归：查竞品结果页停在「大图」卡片视图（无可见 table）时，自动点击「列表」切回列表视图。"""
    page.set_content("""
        <nav><span id="nav-list">列表</span></nav>
        <main>
          <div class="toolbar">
            <span>搜索结果数：695</span>
            <div class="view-toggle">
              <button id="btn-list" type="button">列表</button>
              <button id="btn-card" type="button" class="active">大图</button>
            </div>
            <button id="btn-export" type="button">导出</button>
          </div>
          <div id="card-grid">卡片网格</div>
          <table id="res-table" style="display:none"><tbody><tr class="el-table__row"><td>B0TEST0001</td></tr></tbody></table>
        </main>
    """)
    page.evaluate("""() => {
        window.navClicks = 0;
        window.listClicks = 0;
        document.querySelector('#nav-list').onclick = () => { window.navClicks++; };
        document.querySelector('#btn-list').onclick = () => {
            window.listClicks++;
            document.querySelector('#card-grid').style.display = 'none';
            document.querySelector('#res-table').style.display = 'table';
        };
    }""")
    step = Step12CompetitorSubmit()
    logs = []
    step.log = lambda _ctx, msg: logs.append(msg)
    ctx = SimpleNamespace(config={})

    sig = step._wait_query_results(ctx, None, page, first_asin="B001", attempt=1, timeout_sec=10)
    assert sig == "table"
    assert page.evaluate("window.listClicks") == 1
    assert page.evaluate("window.navClicks") == 0
    assert page.locator("#res-table").is_visible()
    assert any("切换为「列表」视图" in m for m in logs)
