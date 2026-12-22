from pathlib import Path

from playwright.sync_api import sync_playwright

from core.browser import find_chrome_path


def test_download_menu_dismissal_keeps_links_and_keyboard_accessible():
    markup = (Path(__file__).resolve().parents[1] / "webui/index.html").read_text(encoding="utf-8")
    code = markup[markup.index("function hubDownloadHtml("):markup.index("function hubIntegratedHtml(")]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_chrome_path(), headless=True)
        page = browser.new_page()
        try:
            page.set_content('<button id="outside">其他位置</button><div id="menus"></div>')
            page.add_script_tag(content=code)
            page.evaluate('''() => {
                document.querySelector('#menus').innerHTML =
                  hubDownloadHtml({cat:'One', integrated:{html:{}, missing:[]}}) +
                  hubDownloadHtml({cat:'Two', integrated:{html:{}, missing:[{step:19,name:'VOC'}]}});
                document.addEventListener('click', e => { if (e.target.closest('a')) e.preventDefault(); });
            }''')
            first, second = page.locator("details.hub-dl").nth(0), page.locator("details.hub-dl").nth(1)
            first.locator("summary").click()
            assert first.get_attribute("open") is not None
            page.locator("#outside").click()
            assert first.get_attribute("open") is None
            first.locator("summary").click()
            second.locator("summary").click()
            assert first.get_attribute("open") is None and second.get_attribute("open") is not None
            second.locator(".miss").click()
            assert second.get_attribute("open") is not None
            second.locator("a").first.focus()
            page.keyboard.press("Escape")
            assert second.get_attribute("open") is None
            assert second.locator("summary").evaluate("el => el === document.activeElement")
            first.locator("summary").click()
            first.locator("a").first.click()
            assert first.get_attribute("open") is None
        finally:
            browser.close()
