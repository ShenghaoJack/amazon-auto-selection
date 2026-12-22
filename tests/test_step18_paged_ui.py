"""Browser smoke test of the real panel with isolated in-memory API responses."""
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright
from core.browser import find_chrome_path


def test_paged_preview_filters_across_pages_and_applies_selection():
    root = Path(__file__).resolve().parents[1]
    markup = (root / "webui/index.html").read_text(encoding="utf-8")
    start = markup.index('  <section class="card fade-up" id="secStd">')
    end = markup.index('  <!-- ============ ⑧ 配置中心', start)
    script = (root / "webui/step18-panel.js").read_text(encoding="utf-8")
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
            page.set_default_timeout(5000)
            page.set_content(markup[start:end])
            page.add_script_tag(content=script)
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
