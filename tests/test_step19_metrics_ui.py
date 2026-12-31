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
    assert "命中品牌：" in lines.first.inner_text()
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


def test_step19_panel_shows_no_data_when_all_12m_sales_are_zero(panel):
    """12个月销量/销额全为0时，四维卡片、覆盖率和差异表直接显示无数据。"""
    dims = {"安全防护设计": "功能"}
    products = {
        "O1": dict(asin="O1", age="老品", brand="B1", family="F1", subtype="智能款",
                   price=100.0, listed="2024-01-01", source_row=1, last_month="2026-10",
                   attrs={"安全防护设计": "防宠物偷食锁"}),
        "O2": dict(asin="O2", age="老品", brand="B2", family="F2", subtype="智能款",
                   price=100.0, listed="2024-01-01", source_row=2, last_month="2026-10",
                   attrs={"安全防护设计": "普通防护"}),
        "N1": dict(asin="N1", age="新品", brand="NB", family="NF", subtype="智能款",
                   price=120.0, listed="2026-06-01", source_row=3, last_month="2026-10",
                   attrs={"安全防护设计": "智能感应锁"}),
    }
    variants = [dict(asin="N1", subtype="智能款", status="成长证据充分")]
    zero = {"O1": 0.0, "O2": 0.0, "N1": 0.0}
    data = analyze(products, dims, variants, "2026-10", sales_by_asin=zero, rev_by_asin=zero)
    panel.evaluate("data => { s19Data = data; s19ActiveTab = 'arch'; s19SelectedSub = '智能款'; renderStep19(); }", data)
    arch = panel.locator("#s19PaneArch")
    assert "无数据" in arch.locator(".s19-dim-grid").inner_text()
    assert "无数据" in arch.locator("table").first.inner_text()
    panel.locator('[data-s19-tab="cov"]').click()
    cov = panel.locator("#s19PaneCov")
    assert "无数据" in cov.inner_text()
    panel.locator('[data-s19-tab="arch"]').click()


def test_step19_new_variant_table_renders_sales_trend_sparkline(panel):
    """新品表现表的销量趋势列应渲染当前ASIN月度销量折线图与末月销量。"""
    data = {
        "summary": {"variants": 1, "subtypes": 1, "as_of": "2026-10-31"},
        "counts": [{"subtype": "智能款", "total": 1, "old": 0, "new": 1, "unknown": 0, "brands": 0,
                    "confirmed": 1, "pending": 0, "controls": 0, "early": 0, "missing_last": 0}],
        "variants": [{
            "asin": "B0TEST0001", "brand": "BrandA", "subtype": "智能款", "price": 50,
            "listed": "2026-01-01", "family": "F1", "family_label": "稳定成长",
            "status": "成长证据充分", "np_verdict": "成长", "scale_tier": "主力(>=800)",
            "months": 3, "start_month": "2026-08", "last_seen": "2026-10",
            "last_sales": 1500, "first": 733, "last": 1500, "sales_after": 1500,
            "sales_ratio": 1.0, "bsr_ratio": None,
            "sales_series": [
                {"month": "2026-08", "sales": 733.0},
                {"month": "2026-09", "sales": 1000.0},
                {"month": "2026-10", "sales": 1500.0},
            ],
        }],
        "baseline": [], "matrix": [], "deltas": [], "overview": [],
    }
    panel.evaluate("data => { s19Data = data; s19SelectedSub = '智能款'; s19ActiveTab = 'newperf'; renderStep19(); }", data)
    pane = panel.locator("#s19PaneNewperf")
    assert "销量趋势" in pane.inner_text()
    assert pane.locator("svg.s19-spark polyline").count() == 1
    assert pane.locator("svg.s19-spark circle").count() == 1
    assert "1500" in pane.locator(".s19-spark-last").inner_text()
    title = pane.locator("svg.s19-spark title").text_content()
    assert "2026-08" in title and "1500" in title


def test_step19_coverage_decision_filter_is_simplified(panel):
    """属性覆盖率页的研发判断筛选应精简为7类，不再出现4种必备子类/描述或缺少正例/缺老品基线。"""
    data = _sample()
    panel.evaluate("data => { s19Data = data; s19SelectedSub = '搅拌机'; s19ActiveTab = 'cov'; renderStep19(); }", data)
    opts = [t.strip() for t in panel.locator("#s19CovDecSel option").all_inner_texts()]
    assert opts == ["全部研发判断", "必备方案", "基础候选", "主流规格带", "可选", "差异", "不适用", "无数据"]
    text = panel.locator("#s19PaneCov").inner_text()
    for legacy in ("必备·锁定方案", "必备·多方案可选", "小样本必备", "描述或缺少正例", "缺老品基线"):
        assert legacy not in text


def test_step19_difference_badge_uses_highlight_style(panel):
    """研发判断“差异”标签应使用醒目的高亮样式，而不是默认灰色。"""
    badge_html = panel.evaluate("() => s19Badge('差异')")
    assert "s19-b-diff" in badge_html and "s19-b-dim" not in badge_html
    index_html = (Path(__file__).resolve().parents[1] / "webui" / "index.html").read_text(encoding="utf-8")
    rule = next(line for line in index_html.splitlines() if line.startswith(".s19-b-diff{"))
    panel.add_style_tag(content=rule)
    panel.evaluate("() => document.body.insertAdjacentHTML('beforeend', `<div id='diffBadgeProbe'>${s19Badge('差异')}</div>`)")
    style = panel.evaluate("""() => {
        const el = document.querySelector('#diffBadgeProbe .s19-badge');
        const cs = getComputedStyle(el);
        return {cls: el.className, bg: cs.backgroundImage || cs.backgroundColor,
                color: cs.color, weight: cs.fontWeight, shadow: cs.boxShadow};
    }""")
    assert "s19-b-diff" in style["cls"]
    assert "gradient" in style["bg"] or "linear-gradient" in style["bg"]
    assert int(style["weight"]) >= 700
    assert style["shadow"] and style["shadow"] != "none"
