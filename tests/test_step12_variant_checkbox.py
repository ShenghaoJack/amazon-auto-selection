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
