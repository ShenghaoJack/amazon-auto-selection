"""在隔离 Chromium 页面中对照步骤19的计算结果、总览和细分面板。"""
from pathlib import Path

import pytest

from tools.product_innovation.analysis import analyze, update_signals
from tools.product_innovation.verify import PSEUDO_LEVEL


@pytest.fixture(scope="module")
def panel():
    playwright = pytest.importorskip("playwright.sync_api")
    html = (Path(__file__).resolve().parents[1] / "webui" / "index.html").read_text("utf-8")
    start = html.index('<section class="card fade-up" id="secStep19">')
    script = html[html.index("let s19Data ="):html.index("async function loadStdVocab(")]
    with playwright.sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Local Chromium is required")
        browser = pw.chromium.launch(executable_path=pw.chromium.executable_path)
        page = browser.new_page()
        page.set_default_timeout(3000)
        page.set_content(html[start:html.index("</section>", start) + len("</section>")])
        page.add_script_tag(content="const $ = id => document.getElementById(id);\n" + script)
        page.evaluate("document.getElementById('s19Content').hidden = false")
        yield page
        browser.close()


def _sample():
    dims = {"搅拌方式": "结构", "称重": "功能", "联网方式": "技术", "定时": "功能", "语音": "技术"}
    products, variants = {}, []
    statuses = ["成长证据充分", "成长待核", "未成长对照", "早期观察", "末月未观察到"]
    for i, age in enumerate(["老品"] * 3 + ["新品"] * 5 + ["未知"]):
        asin = f"B{i:09d}"
        attrs = {"搅拌方式": "行星" if i in (0, 1) else "直驱", "称重": "否",
                 "联网方式": "无联网", "定时": "未明确", "语音": "否"}
        if i == 0:
            attrs["搅拌方式"] = "行星、叶片、桨式、螺旋、折叠、<双轴>"
        if i == 3:
            attrs.update(搅拌方式="磁力", 称重="是", 语音="是")
        products[asin] = dict(asin=asin, age=age, brand=asin, family=asin, price=30,
                              attrs=attrs, source_row=i+1, subtype="搅拌机")
        if age == "新品":
            variants.append(dict(asin=asin, subtype="搅拌机", status=statuses[i-3]))
    data = analyze(products, dims, variants, "2026-11")
    next(d for d in data["deltas"] if d["attr"] == "语音")["level"] = PSEUDO_LEVEL
    update_signals(data, products)
    return data


def test_step19_panel_displays_evidence_counts_and_actual_top_brand(panel):
    panel.evaluate("data => { s19Data = data; selectStep19Subtype('__ALL__'); }", _sample())
    assert "1 款 · 2 条差异" in panel.locator("#s19Kpis").inner_text()
    assert "年龄未知1" in panel.locator("#s19OverviewAll").inner_text()
    panel.locator("[data-jump-sub]").click()
    kpis = panel.locator("#s19Kpis")
    assert kpis.locator(".v").first.inner_text() == "9"
    for expected in ("年龄未知1", "早期观察 1", "末月未见 1", "未成长对照 1", "1 款 · 2 条差异"):
        assert expected in kpis.inner_text()
    arch = panel.locator("#s19PaneArch")
    assert "无联网" not in arch.locator(".s19-dim-grid").inner_text()
    assert arch.locator(".s19-dim-card h4").filter(has_text="1 款 · 1 条差异").count() == 2
    lines = arch.locator("table").first.locator("tbody tr")
    assert lines.count() == 2
    assert "已知 3/3" in lines.first.inner_text()
    assert "20.0%（1/5）" in lines.first.inner_text()
    panel.locator("#s19DeltaLvlSel").select_option(PSEUDO_LEVEL)
    assert lines.count() == 1 and "语音" in lines.first.inner_text()
    assert "1 款 · 2 条差异" in kpis.inner_text()
    panel.locator("#s19DeltaLvlSel").select_option("")
    assert lines.count() == 2
    row = arch.locator("table").last.locator("tbody tr").filter(has_text="搅拌方式")
    assert row.locator("td").last.inner_text() == "2"  # 属性覆盖 3 个品牌，行星方案只有 2 个。
    panel.locator('[data-s19-tab="cov"]').click()
    rows = panel.locator("#s19PaneCov tbody tr")
    old = rows.filter(has_text="称重").locator("td").nth(3).inner_text()
    assert old.startswith("0.0%") and "已知 3/3" in old
    assert rows.filter(has_text="定时").locator("td").nth(3).inner_text().startswith("—")
    brands = rows.filter(has_text="搅拌方式").locator("td").nth(8).inner_text()
    assert "主配置 2 / 2" in brands and "全部方案 3 / 3" in brands
    values = rows.filter(has_text="搅拌方式").locator("td").nth(9)
    values.get_by_text("其余 2 项").click()
    assert "<双轴>(1)" in values.inner_text() and "直驱(1)" in values.inner_text()


def test_step19_panel_warns_when_stats_replayed_or_missing(panel):
    panel.evaluate("() => { s19Data = {summary:{metrics_replayed:true}}; selectStep19Subtype('__ALL__'); }")
    assert "原 Excel 未更新" in panel.locator("#s19Warnings").inner_text()
    panel.evaluate("() => { s19Data = {summary:{variants:7}}; renderStep19(); }")
    assert "旧版结果" in panel.locator("#s19Warnings").inner_text()
    assert "— 款 · — 条差异" in panel.locator("#s19Kpis").inner_text()
