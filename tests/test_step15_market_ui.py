from pathlib import Path

from playwright.sync_api import sync_playwright

from core.browser import find_chrome_path


def test_market_report_renders_sections_evidence_and_escapes_content():
    markup = (Path(__file__).resolve().parents[1] / "webui/index.html").read_text(encoding="utf-8")
    code = markup[markup.index('let marketReportRevision ='):markup.index('async function confirmMarketReport()')]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_chrome_path(), headless=True)
        page = browser.new_page(viewport={"width": 1100, "height": 800})
        try:
            page.set_content('<div id="marketReportBody"></div><a id="marketReportPdf" hidden></a><button id="marketReportConfirm"></button>')
            page.add_script_tag(content='''
                let selFile = "data/demo/config.yaml", __openWorkbenchPanel = "secMarketReport";
                const $ = id => document.getElementById(id);
                const esc = v => String(v).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
                function api() { return Promise.resolve({revision:"rev", pending:true, 指标:[
                  {板块:"市场需求",指标:"核心词数量",实际值:3,原表标准:">2",判定:"达标",证据与限制:"sample"},
                  {板块:"竞争格局",指标:"本土卖家占比",实际值:20,原表标准:"<20%",判定:"不达标",业务定义:"<unsafe>",原表备注及口径:"按卖家所属地"}
                ],建议:[{项目:"规则初判",内容:"待确认"},{项目:"AI建议",内容:"综合评估"}]}); }
            ''' + code)
            page.evaluate("loadMarketReport()")
            page.wait_for_selector("#marketReportBody table")
            assert page.locator("#marketReportPdf").get_attribute("href") == "/api/step15-review/pdf?file=data%2Fdemo%2Fconfig.yaml&revision=rev"
            assert page.locator("#marketReportBody h3").all_text_contents() == ["市场需求", "竞争格局"]
            assert page.locator("#marketReportBody table").count() == 2
            assert "不达标" in page.locator("#marketReportBody").inner_text()
            assert "指标定义" in page.locator("#marketReportBody").inner_text()
            assert "降级" not in page.locator("#marketReportBody").inner_text()
            page.locator("#marketReportBody .mr-evidence summary").last.click()
            assert "<unsafe>" in page.locator("#marketReportBody").inner_text()
            assert page.locator("#marketReportBody unsafe").count() == 0
            page.locator('[data-mr-filter="不达标"]').click()
            assert page.locator(".mr-row:visible").count() == 1
            assert page.locator(".mr-section:visible h3").inner_text() == "竞争格局"
            assert page.locator(".mr-section:visible .mr-section-head span").inner_text() == "1 项"
            assert page.locator('[data-mr-filter="不达标"]').get_attribute("aria-pressed") == "true"
            page.locator('[data-mr-filter="全部"]').click()
            assert page.locator(".mr-row:visible").count() == 2
            assert page.locator("#marketReportConfirm").is_enabled()
        finally:
            browser.close()


def test_report_handles_legacy_sections_stale_and_failed_loading():
    markup = (Path(__file__).resolve().parents[1] / "webui/index.html").read_text(encoding="utf-8")
    code = markup[markup.index('let marketReportRevision ='):markup.index('async function confirmMarketReport()')]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_chrome_path(), headless=True)
        page = browser.new_page(viewport={"width": 430, "height": 800})
        try:
            page.set_content('<div id="secMarketReport"><div id="marketReportBody"></div><button id="marketReportConfirm"></button></div>')
            page.add_script_tag(content='''
                let selFile = "demo", __openWorkbenchPanel = "secMarketReport", fail = false;
                const $ = id => document.getElementById(id);
                const esc = v => String(v).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
                function api() { if (fail) return Promise.reject(new Error("<bad>")); return Promise.resolve({
                  revision:"rev", pending:true, settings_stale:true,
                  指标:[{指标:"历史指标",实际值:0,原表标准:"≥0",判定:"达标",证据与限制:"历史数据"}],建议:[]}); }
            ''' + code)
            page.evaluate("loadMarketReport()")
            page.wait_for_selector(".mr-alert")
            assert page.locator(".mr-section h3").inner_text() == "其他指标"
            assert "旧版指标报告" in page.locator("#marketReportBody").inner_text()
            assert page.locator(".mr-value").inner_text() == "0"
            assert page.locator("#marketReportConfirm").is_disabled()
            page.evaluate("fail = true; loadMarketReport()")
            page.wait_for_selector('[role="alert"]')
            assert "<bad>" in page.locator('[role="alert"]').inner_text()
            assert page.locator("#marketReportBody bad").count() == 0
        finally:
            browser.close()


def test_new_report_shows_ai_advice_without_impact_labels():
    markup = (Path(__file__).resolve().parents[1] / "webui/index.html").read_text(encoding="utf-8")
    code = markup[markup.index('let marketReportRevision ='):markup.index('async function confirmMarketReport()')]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_chrome_path(), headless=True)
        page = browser.new_page()
        try:
            page.set_content('<div id="marketReportBody"></div><button id="marketReportConfirm"></button>')
            page.add_script_tag(content='''
                let selFile="demo", __openWorkbenchPanel="secMarketReport";
                const $ = id => document.getElementById(id);
                const esc = v => String(v).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
                function api() { return Promise.resolve({revision:"rev", pending:true,
                  指标:[{板块:"市场需求",指标:"月需求",实际值:20,原表标准:"≥30",判定:"不达标",证据与限制:"样本"}],
                  建议:[{项目:"指标概况",内容:"1 项不达标"},{项目:"AI建议",内容:"建议结合其他指标综合评估。"},
                    {项目:"主要依据",内容:"需求增长"},{项目:"主要风险",内容:"竞争<风险>"},{项目:"待验证",内容:"测试广告成本"}]}); }
            ''' + code)
            page.evaluate("loadMarketReport()")
            page.wait_for_selector(".mr-overview")
            assert "建议结合其他指标综合评估" in page.locator(".mr-ai").inner_text()
            assert page.locator(".mr-ai-section h4").all_text_contents() == ["能否进入", "主要依据：市场需求与竞争格局", "主要风险", "下一步怎么办（待验证）"]
            assert "需求增长" in page.locator(".mr-ai").inner_text()
            assert "竞争<风险>" in page.locator(".mr-ai").inner_text()
            assert "测试广告成本" in page.locator(".mr-ai").inner_text()
            assert page.locator(".mr-ai 风险").count() == 0
            assert "1 项不达标" in page.locator(".mr-decision").inner_text()
            assert page.locator(".mr-impact").count() == 0
        finally:
            browser.close()


def test_old_season_rule_is_flagged_even_if_server_is_not_restarted():
    markup = (Path(__file__).resolve().parents[1] / "webui/index.html").read_text(encoding="utf-8")
    code = markup[markup.index('let marketReportRevision ='):markup.index('async function confirmMarketReport()')]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_chrome_path(), headless=True)
        page = browser.new_page()
        try:
            page.set_content('<div id="marketReportBody"></div><button id="marketReportConfirm"></button>')
            page.add_script_tag(content='''
                let selFile="demo", __openWorkbenchPanel="secMarketReport";
                const $ = id => document.getElementById(id);
                const esc = v => String(v).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
                function api() { return Promise.resolve({revision:"rev",pending:true,指标:[
                  {板块:"市场需求",指标:"季节波动系数",实际值:14,原表标准:"各词每年峰谷比 ≤ 2.5",判定:"不达标"}
                ],建议:[{项目:"AI建议",内容:"旧分析"}]}); }
            ''' + code)
            page.evaluate("loadMarketReport()")
            page.wait_for_selector(".mr-alert")
            assert "旧版指标报告" in page.locator(".mr-alert").inner_text()
            assert page.locator("#marketReportConfirm").is_disabled()
            assert "重新运行步骤15" in page.locator(".mr-ai").inner_text()
        finally:
            browser.close()


def test_trend_dropdown_and_display_precision_and_stale_button():
    markup = (Path(__file__).resolve().parents[1] / "webui/index.html").read_text(encoding="utf-8")
    code = markup[markup.index('let marketReportRevision ='):markup.index('async function confirmMarketReport()')]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_chrome_path(), headless=True)
        page = browser.new_page(viewport={"width": 1100, "height": 800})
        try:
            page.set_content('<div id="secMarketReport"><div id="marketReportBody"></div><button id="marketReportConfirm"></button></div>')
            page.add_style_tag(content=markup.split('<style>', 1)[1].split('</style>', 1)[0])
            page.add_script_tag(content='''
                let selFile="demo", __openWorkbenchPanel="secMarketReport";
                const $ = id => document.getElementById(id);
                const esc = v => String(v).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
                const d = {months:["2026-07","2026-08","2026-09"], words:[{name:"词A",values:["+1.0%","+2.0%","+3.0%"]}],total:["+1.0%","+2.0%","+3.0%"],mean:"+2.0%"};
                function api(){ return Promise.resolve({revision:"rev",pending:true,settings_stale:true,
                  指标:[{板块:"市场需求",指标:"趋势方向（站内）",实际值:"+2.0%",判定:"达标",原表标准:"> -20.0%",证据与限制:"证据"},
                        {板块:"市场需求",指标:"趋势方向（Google）",实际值:"-21.0%",判定:"不达标",原表标准:"> -20.0%",证据与限制:"证据"},
                        {板块:"竞争格局",指标:"评分",实际值:4.313,单位:"分",判定:"达标",原表标准:"≥4.2",证据与限制:"证据"},
                        {板块:"竞争格局",指标:"本土占比",实际值:36.49,单位:"%",判定:"不达标",原表标准:"<20%",证据与限制:"证据"},
                        {板块:"市场需求",指标:"季节波动系数",实际值:1.981,单位:"倍",判定:"达标",原表标准:"≤2.5",证据与限制:"证据"},
                        {板块:"市场需求",指标:"月需求量估算",实际值:796.54,单位:"件/变体/月",判定:"达标",原表标准:"≥500",证据与限制:"证据"},
                        {板块:"市场需求",指标:"类目GMV估算",实际值:21670600.46,单位:"USD/月",判定:"达标",原表标准:"≥100000",证据与限制:"证据"}],
                  趋势明细:{"趋势方向（站内）":d,"趋势方向（Google）":d},建议:[]}); }
            ''' + code)
            page.evaluate("loadMarketReport()")
            page.wait_for_selector(".mr-trend-toggle")
            assert page.locator(".mr-alert").count() == 0
            assert page.locator("#marketReportConfirm").is_disabled()
            assert page.locator("#marketReportConfirm").inner_text() == "请重新运行步骤15"
            assert [x.strip() for x in page.locator(".mr-value").all_inner_texts()] == ["+2.0%", "-21.0%", "2.0 倍", "797 件/变体/月", "USD 21.7M/月", "4.3 分", "36.5%"]
            assert "≥ USD 0.1M/月" in page.locator(".mr-standard").all_inner_texts()
            toggle = page.locator(".mr-trend-toggle").first
            toggle.click()
            assert toggle.evaluate("el => getComputedStyle(el).display") == "block"
            assert toggle.get_attribute("aria-expanded") == "true"
            detail = page.locator(".mr-trend-row:visible")
            assert detail.locator('[role="columnheader"]').all_inner_texts() == ["核心词", "2026-07同比", "2026-08同比", "2026-09同比"]
            assert "词A" in detail.inner_text() and "各词加总" in detail.inner_text() and "汇总（3 个月均值）" in detail.inner_text()
            page.locator('[data-mr-filter="不达标"]').click()
            assert page.locator(".mr-trend-row:visible").count() == 0
            page.locator('[data-mr-filter="全部"]').click()
            assert page.locator(".mr-trend-row:visible").count() == 1
            toggle.click()
            assert page.locator(".mr-trend-row:visible").count() == 0
        finally:
            browser.close()


def test_settings_renders_and_saves_both_new_seller_thresholds():
    markup = (Path(__file__).resolve().parents[1] / "webui/index.html").read_text(encoding="utf-8")
    code = markup[markup.index('let step15SettingsState ='):markup.index('let marketReportRevision =')]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_chrome_path(), headless=True)
        page = browser.new_page()
        try:
            page.set_content('<div id="step15SettingsBody"></div><p id="step15SettingsNote"></p><button id="step15SettingsSave"></button>')
            page.add_script_tag(content='''
                let selFile = "data/demo/config.yaml", __openWorkbenchPanel = "secStep15Settings", saved = null;
                const $ = id => document.getElementById(id);
                const esc = v => String(v).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
                function toast() {} function pollNow() {}
                function api(url, opts) {
                  if (opts) { saved = opts.body; return Promise.resolve({}); }
                  return Promise.resolve({revision:"rev",rules:[{name:"竞争格局·新卖家占比",priority:"竞争格局",note:"样本",
                    formula:"新品卖家数或销额占比",automatic:true,second_limit:true,automatic_note:"自动",enabled:true,
                    standard:"卖家数>10或销额>20%",original_standard:"卖家数>10或销额>20%",limit:10,limit2:20}]});
                }
            ''' + code)
            page.evaluate("loadStep15Settings()")
            page.wait_for_selector('[data-limit2="0"]')
            page.locator('[data-limit="0"]').fill("12")
            page.locator('[data-limit2="0"]').fill("25")
            page.evaluate("saveStep15Settings()")
            page.wait_for_function("saved !== null")
            assert page.evaluate('saved.rules["竞争格局·新卖家占比"].limit') == 12
            assert page.evaluate('saved.rules["竞争格局·新卖家占比"].limit2') == 25
        finally:
            browser.close()
