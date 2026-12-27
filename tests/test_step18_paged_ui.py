"""Browser smoke test of the real panel with isolated in-memory API responses."""
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from core.browser import find_chrome_path


def _load_panel(page):
    root = Path(__file__).resolve().parents[1]
    markup = (root / "webui/index.html").read_text(encoding="utf-8")
    start = markup.index('  <section class="card fade-up" id="secStd">')
    end = markup.index('  <!-- ============ ⑧ 配置中心', start)
    page.set_default_timeout(5000)
    page.set_content(markup[start:end])
    page.add_script_tag(path=str(root / "webui/step18-panel.js"))


def test_paged_preview_filters_across_pages_and_applies_selection():
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(executable_path=find_chrome_path(), headless=True)
        except Exception as exc:
            pytest.skip("Chrome is unavailable: %s" % type(exc).__name__)
        try:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("dialog", lambda dialog: dialog.accept())
            _load_panel(page)
            page.evaluate(r'''() => {
              const cells=Array.from({length:120},(_,i)=>({type:"cell",row_id:String(i+1),attribute:"材质",before:{value:"旧"},after:{value:"新",source:"标题",basis:`证据${i+1}`}}));
              const result={id:"P"+"a".repeat(32),requirement:"修改",kind:"归类",changed_cells:120,plan:[],warnings:[],non_cell_patches:[],unavailable_rows:[],unavailable_attributes:[]};
              const summary={ok:true,ready:true,stale:false,cat:"demo",version:"V"+"b".repeat(32),row_count:120,attributes:[{name:"材质",values:[{value:"旧",count:120}]}],issues:{numeric:[],cross:[]},history:[],export:{}};
              window.lastApply=null;
              window.category="demo";
              const job={id:"J"+"c".repeat(32),job_type:"redefine_product_type",base_version:summary.version,status:"pending"};
              window.fixtureJob=job;
              window.started=0;
              window.gridReads=0;
              const unique=Array.from({length:31},(_,i)=>({value:i===0 ? "" : "样本"+i,count:1}));

              window.Step18Panel.mount({getFile:()=>window.category,isRunning:()=>false,api:async(path,opt={})=>{
                if(path.includes("export-status"))return {status:"idle"};
                if(path.endsWith("/redefine-product-type")){window.started++;job.status="done";return {job_id:job.id};}
                if(path.includes("std-workspace/jobs?"))return {jobs:window.started && window.category==="demo" ? [job] : []};
                if(path.includes("std-workspace/job?"))return {...job};
                if(path.includes("std-workspace/grid?")){
                  window.gridReads++;
                  return {columns:["材质"],row_count:31,rows:unique.map((u,i)=>({row_id:String(i+1),values:{"材质":u.value}})),
                    suggestions:{"材质":{unique_count:31,unique_values:unique}},dsh_available:true};
                }
                if(path.includes("preview-page")){
                  const {page,term,selection_rules}=opt.body;const selected=cells.map(()=>true);
                  const match=(p,t)=>!t||[p.row_id,p.attribute,p.before.value,p.after.value,p.after.basis].some(x=>String(x).toLowerCase().includes(t.trim().toLowerCase()));
                  for(const r of selection_rules){if(r.kind==="cell")selected[r.index]=r.selected;else cells.forEach((p,i)=>{if(match(p,r.term))selected[i]=r.selected;});}
                  const matches=cells.map((p,i)=>({p,i})).filter(x=>match(x.p,term));const pages=Math.max(1,Math.ceil(matches.length/50));const n=Math.min(page,pages-1);
                  return {result,items:matches.slice(n*50,n*50+50).map(x=>({index:x.i,patch:x.p,selected:selected[x.i],available:true})),page:n,pages,matched:matches.length,total:cells.length,selected_count:selected.filter(Boolean).length};
                }
                if(path.endsWith("/apply")){window.lastApply=opt.body;job.status="applied";return {...summary,partial:true,history_partial:true};}
                if(path.includes("/api/std-workspace?"))return summary;
                throw Error("unexpected "+path);
              }});
              window.Step18Panel.load();
            }''')
            header = page.locator('[data-grid-attr="材质"]')
            assert "31 种值" in header.inner_text()
            header.click()
            values = page.locator("#s18AttrSugBody .s18-sug-chip")
            assert values.count() == 31
            assert "(空) ×1" in values.first.inner_text()
            assert "样本30 ×1" in values.last.inner_text()
            page.locator("#s18GridSearch").fill("样本30")
            assert page.locator("#s18ExcelBody tr").count() == 1
            assert values.count() == 31
            page.locator("#s18RedefineProductType").click()
            page.locator("#s18ChangeRows").wait_for()
            resume = page.locator("#s18ResumeClassification")
            page.evaluate("async () => {window.category='other'; await Step18Panel.load()}")
            assert resume.is_hidden()
            page.evaluate("async () => {window.category='demo'; fixtureJob.base_version='old'; await Step18Panel.load()}")
            page.wait_for_function("() => !document.querySelector('#s18RedefineProductType').disabled")
            assert resume.is_hidden()
            page.evaluate("async () => {fixtureJob.base_version='V'+'b'.repeat(32); fixtureJob.status='running'; await Step18Panel.load()}")
            page.get_by_text("查看归纳进度", exact=True).wait_for()
            page.evaluate("fixtureJob.status='done'")
            page.locator("#s18Reload").click()
            page.get_by_text("恢复分类预览", exact=True).wait_for()
            resume.click()
            assert page.evaluate("window.started") == 1
            page.get_by_text('已选择 120 / 120 格', exact=False).wait_for()
            assert page.locator('#s18ChangeRows tr').count() == 50
            page.locator('#s18ChangeNext').click()
            page.get_by_text('第 2 / 3 页', exact=False).wait_for()
            page.locator('#s18ChangeSearch').fill('119')
            page.get_by_text('筛选出 1 格', exact=False).wait_for()
            page.locator('#s18SelectNone').click()
            page.get_by_text('已选择 119 / 120 格', exact=False).wait_for()
            page.locator('#s18ChangeSearch').fill('')
            page.get_by_text('筛选出 120 格', exact=False).wait_for()
            reads = page.evaluate("window.gridReads")
            page.locator('#s18Apply').click()
            page.wait_for_function("n => window.gridReads > n", arg=reads)
            assert resume.is_hidden()
            assert not errors, errors
            page.get_by_text('已应用：119格更新', exact=False).wait_for()
            body = page.evaluate('window.lastApply')
            assert body['selection_rules'] == [{'kind': 'filter', 'term': '119', 'selected': False}]
        finally:
            browser.close()


def test_quick_merge_previews_selected_values_without_model(tmp_path, monkeypatch):
    """Use the real panel, preview jobs, and workspace, with only the transport in memory."""
    from tests.test_step18_excel_dsh_chat import _make_workspace
    from webui import server, step18_api, step18_dsh_chat

    workspace = _make_workspace(tmp_path)
    initial = workspace.open()
    handler = server.Handler.__new__(server.Handler)
    monkeypatch.setattr(handler, "_std_workspace", lambda _: workspace)
    monkeypatch.setattr(server, "_lock_live_started", lambda *_: (False, None, False))
    monkeypatch.setattr(server, "safe_config_path", lambda _: tmp_path / "demo.yaml")
    monkeypatch.setattr(server, "load_yaml_file", lambda _: {})
    previews, unexpected = [], []

    def no_dsh(*args):
        raise ValueError("DSH unavailable")

    def no_model(*args):
        unexpected.append("model")
        raise AssertionError("A direct merge must not use a model")

    monkeypatch.setattr(step18_dsh_chat, "find_dsh_executable", no_dsh)
    monkeypatch.setattr(step18_api, "_metered_client", no_model)

    def api(url, options=None):
        parts = urlsplit(url)
        action = parts.path.rsplit("/", 1)[-1]
        query = parse_qs(parts.query)
        if action == "export-status":
            return {"status": "idle"}
        if action == "std-workspace":
            return handler._api_std_workspace(query)
        if action == "grid":
            return handler._api_std_workspace_grid(query)
        if action == "jobs":
            return {"jobs": []}
        if action == "job":
            return handler._api_std_workspace_job(query)
        if action in ("preview", "preview-page", "apply"):
            body = options["body"]
            if action == "preview":
                previews.append(body)
            return handler._api_std_workspace_action(action, body)
        unexpected.append(url)
        raise AssertionError(url)

    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(executable_path=find_chrome_path(), headless=True)
        except Exception as exc:
            pytest.skip("Chrome is unavailable: %s" % type(exc).__name__)
        try:
            page = browser.new_page()
            page.on("pageerror", lambda exc: unexpected.append(str(exc)))
            _load_panel(page)
            page.expose_function("panelApi", api)
            page.evaluate("""() => {
              Step18Panel.mount({getFile: () => "demo.yaml", isRunning: () => false, api: window.panelApi});
              return Step18Panel.load();
            }""")
            preview = page.locator("#s18MergePreview")
            changes = page.locator("#s18ChangeRows tr")
            expect(page.locator("#s18AttrSugTitle")).to_contain_text("水箱容量")
            page.locator("#s18ValFilter").fill("2500")
            expect(preview).to_be_disabled()
            page.locator("#s18ValFilter").fill("")
            preview.click()
            expect(changes).to_have_count(3)
            expect(changes.first).to_contain_text("标题")
            changes.first.locator("input").uncheck()
            expect(page.locator("#s18Apply")).to_have_text("确认统一 2 行")
            assert previews[0]["mapping"] == {"水箱容量": {"2.5 L": "2.5L", "2500ml": "2.5L", "3 L": "3L"}}
            assert previews[0]["expected_version"] == initial["version"]
            page.locator("#s18Cancel").click()
            expect(page.locator("#s18Preview")).to_be_hidden()
            assert workspace.open()["version"] == initial["version"]

            # A pending manual choice belongs only to its own attribute.
            page.locator('[data-sug-val-cb="3 L"]').click()
            target = page.locator("#s18ValTarget")
            target.fill("3L")
            page.locator('[data-quick-attr="材质"]').click()
            expect(target).to_have_value("")
            expect(preview).to_be_disabled()
            page.locator('[data-sug-val-cb="304不锈钢"]').click()
            page.locator('[data-sug-val-cb="不锈钢"]').click()
            expect(page.locator("#s18ValRejudge")).to_be_enabled()
            target.fill("不锈钢材质")
            selected_values = page.locator(".s18-sug-chip.is-selected [data-merge-result]")
            expect(selected_values).to_have_text(["不锈钢材质", "不锈钢材质"])
            target.fill("")
            expect(selected_values).to_have_text(["保留原值", "保留原值"])
            expect(preview).to_be_disabled()
            target.fill("不锈钢材质")
            page.locator("#s18ValFilter").fill("304")
            expect(page.locator("#s18MergeHint")).to_contain_text("1 种勾选值已被筛选隐藏")
            page.locator("#s18ValFilter").fill("")
            preview.click()
            expect(changes).to_have_count(2)
            assert previews[1]["selection"]["attributes"] == ["材质"]
            assert set(previews[1]["selection"]["values"]["材质"]) == {"304不锈钢", "不锈钢"}
            assert previews[1]["mapping"] == {"材质": {"304不锈钢": "不锈钢材质", "不锈钢": "不锈钢材质"}}
            assert workspace.open()["version"] == initial["version"]
            page.locator("#s18Apply").click()
            expect(page.locator("#s18ExcelBody")).to_contain_text("不锈钢材质")
            rows = workspace.open()["rows"]
            assert [r["attributes"]["材质"]["value"] for r in rows] == ["不锈钢材质", "不锈钢材质", "ABS塑料"]
            assert [r["attributes"]["水箱容量"] for r in rows] == [r["attributes"]["水箱容量"] for r in initial["rows"]]
            assert len(previews) == 2
            assert not unexpected, unexpected
        finally:
            browser.close()


def test_panel_rejudge_scope_and_refresh_guards():
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(executable_path=find_chrome_path(), headless=True)
        except Exception as exc:
            pytest.skip("Chrome is unavailable: %s" % type(exc).__name__)
        try:
            page = browser.new_page()
            page.on("dialog", lambda dialog: dialog.accept())
            _load_panel(page)
            page.evaluate("""() => {
              window.version = "V1";
              window.unexpected = [];
              const unique = ["1 L","2 L"].map(value => ({value, count:1}));
              const grid = {version, columns:["容量"], row_count:2, dsh_available:false,
                rows:unique.map((u,i) => ({row_id:String(i+1),values:{"容量":u.value}})),
                suggestions:{"容量":{hint:"容量以升计",unique_values:unique,quick_map:{"1 L":"1L"}}},
                chat:{pending_proposal:{id:"P1"},messages:[{role:"assistant",proposal_id:"P1"}]}};
              Step18Panel.mount({getFile:()=>"demo.yaml",isRunning:()=>false,api:async(path,opt={})=>{
                if (path.includes("export-status")) return {status:"idle"};
                if (path.includes("/jobs?")) return {jobs:[]};
                if (path.includes("/std-workspace?")) return {ready:true,version,attributes:[{name:"容量"}]};
                if (path.includes("/grid?")) return version==="V1" ? grid : new Promise(()=>{});
                if (path.endsWith("/dsh-chat-discard")) throw Error("模拟断线");
                if (path.endsWith("/dsh-chat-reset")) return {ok:true};
                if (path.endsWith("/dsh-chat")) {window.sent=opt.body; return {job_id:"J1"};}
                if (path.includes("/job?")) return {status:"done",result:{mode:"apply",messages:[
                  {role:"assistant",text:"复核完毕",cell_preview:[{row_id:"2",attribute:"容量",before:"2 L",
                    after:"3L",step17_rounds:"第1次=2 L / 第2次=3 L / 第3次=3 L",rejudge_basis:"标牌为 3L"}]}]}};
                unexpected.push(path);
                throw Error(path);
              }});
              return Step18Panel.load();
            }""")
            merge = page.locator("#s18MergePreview")
            discard = page.locator("[data-chat-discard]")
            discard.click()
            expect(page.locator("#s18Message")).to_contain_text("取消预览失败")
            expect(discard).to_be_visible()
            expect(merge).to_be_disabled()
            page.locator("#s18ChatReset").click()
            expect(merge).to_be_enabled()

            page.locator('[data-sug-val-cb="2 L"]').check()
            expect(page.locator("#s18ChatSend")).to_be_disabled()
            page.locator("#s18ValRejudge").click()
            expect(page.locator("#s18ValRejudge")).to_be_enabled()
            sent = page.evaluate("window.sent")
            assert sent["selected_attrs"] == ["容量"]
            assert sent["rejudge_values"] == ["2 L"]
            evidence = page.locator(".s18-review-proof")
            evidence.locator("summary").click()
            for text in ("容量以升计", "第1次=2 L / 第2次=3 L / 第3次=3 L", "标牌为 3L"):
                expect(evidence).to_contain_text(text)

            # The summary has advanced but the visible table still shows the old data.
            cell = page.locator('[data-cell-row="1"]')
            cell.dblclick()
            editor = page.locator(".s18-cell-editor")
            editor.fill("10L")
            page.evaluate("() => {window.version='V2'; return Step18Panel.load()}")
            expect(page.locator("#stdStatusHint")).to_contain_text("V2")
            editor.press("Enter")
            cell.dblclick()
            expect(editor).to_have_count(0)
            assert page.evaluate("unexpected") == []
        finally:
            browser.close()
