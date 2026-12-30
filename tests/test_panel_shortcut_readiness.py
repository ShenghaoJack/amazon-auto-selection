"""面板快捷入口与人工确认停点使用一致的步骤完成条件。"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest


def test_panel_shortcut_waits_for_its_prerequisite():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is required for frontend JavaScript validation')
    html = (Path(__file__).resolve().parent.parent / 'webui' / 'index.html').read_text(encoding='utf-8')
    func = re.search(r'function panelShortcutReady\([^)]*\)\s*\{[\s\S]*?\n\}', html)
    assert func
    js = func.group() + r'''
const check=(ok,msg)=>{if(!ok) throw new Error(msg)};
const steps=[{number:8,status:'PENDING'},{number:15,status:'PENDING'},{number:16,status:'PENDING'},{number:17,status:'PENDING'}];
for(const n of [8,15,16,18]) check(!panelShortcutReady(n,steps), 'must start hidden '+n);
steps[0].status='DONE'; check(panelShortcutReady(8,steps), 'keyword gate visible after step 8');
check(!panelShortcutReady(16,steps), 'step 16 remains hidden');
steps[1].status='DONE'; check(panelShortcutReady(15,steps), 'report visible after step 15');
steps[2].status='DONE'; check(panelShortcutReady(16,steps), 'attribute gate visible after step 16');
steps[3].status='DONE'; check(panelShortcutReady(18,steps), 'standardization visible after step 17');
steps[2].status='PENDING'; check(!panelShortcutReady(16,steps), 'reset hides attribute shortcut');
check(!panelShortcutReady(19, steps, {}), 'missing analysis hidden');
check(panelShortcutReady(19, steps, {has_step19_data:true}), 'existing analysis visible');
check(panelShortcutReady(19, [{number:19,status:'DONE'}], {}), 'completed analysis visible');
check(!panelShortcutReady(9,steps) && !panelShortcutReady(8,null), 'unknown and missing statuses');
'''
    subprocess.run([node, '-e', js], check=True, capture_output=True, text=True, encoding='utf-8')
    assert 'panelShortcutReady(s.number, data.steps, data)' in html
    assert 'panelShortcutReady(n, lastStatus && lastStatus.steps, lastStatus)' in html


def test_workflow_canvas_substep_outputs_and_layout():
    """Run only the status panel, with an offline browser and synthetic artifact lists."""
    playwright = pytest.importorskip("playwright.sync_api")
    from core.browser import find_chrome_path
    html = (Path(__file__).resolve().parents[1] / "webui/index.html").read_text(encoding="utf-8")
    css = html[html.index("<style>"):html.index("</style>") + len("</style>")]
    panel = html[html.index('<section class="card fade-up" id="secState">'):html.index("<!-- ============ ③ 实时日志")]
    canvas = html[html.index("const workflowCanvas ="):html.index("// 步骤区渲染指纹")]
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=find_chrome_path(), headless=True)
        try:
            page = browser.new_page(offline=True, reduced_motion="reduce")
            page.set_content(css + panel)
            page.add_script_tag(content="""const $ = id => document.getElementById(id);
                const pad = String, selFile = "example.yaml";
                const api = async url => {
                  const q = new URL(url, "https://test.invalid").searchParams;
                  const step = q.get("step") || "";
                  if (step.startsWith("14.")) {
                    const file = step === "14.2" ? "duplicates.csv" : "品牌扩搜-12个月变体销量拆分-20261210-090830.xlsx";
                    return {source:"live", files:[{name:"14_品牌扩搜月度拆分/" + file}]};
                  }
                  const bySub = {
                    "19.2": ["innovation.json"],
                    "19.7": ["innovation.json","新老品四维分析.xlsx","voc_candidates.json"],
                    "20.2": ["去重审计.csv"],
                    "20.7": ["分析明细.jsonl"],
                  };
                  if (bySub[step]) {
                    return {source:"archive", snapshot:"demo", parent_step:Number(step.split(".")[0]),
                      files:bySub[step].map(name => ({name:"archive/"+name}))};
                  }
                  const names = step === "19"
                    ? ["innovation.json","新老品四维分析.xlsx","voc_candidates.json"] : ["分析明细.jsonl","去重审计.csv"];
                  return {source:"archive", snapshot:"demo", files:names.map(name => ({name:"archive/"+name}))};
                };
                """ + canvas + """
                window.__nodes = {};
                window.__steps = Array.from({length:22}, (_,number) => {
                  const el = window.__nodes[number] = document.createElement("div");
                  el.className="stp"; el.dataset.step=number;
                  return {number, status:"PENDING"};
                });
                workflowCanvas.update({steps:window.__steps,cat:"Example"},window.__nodes);
            """)
            # 未运行步骤 19/20 前：19/20 子步骤区块与顶部快捷按钮均真正隐藏，14 分支常驻可见
            assert page.locator('[data-group="14"]').is_visible()
            assert page.locator('[data-group="19"]').is_hidden()
            assert page.locator('[data-group="20"]').is_hidden()
            assert page.locator("#wfInnovation").is_hidden() and page.locator("#wfInnovation").is_disabled()
            assert page.locator("#wfVoc").is_hidden() and page.locator("#wfVoc").is_disabled()
            # 主步骤 19/20 开始运行后：子步骤区块与顶部快捷按钮自动显示
            page.evaluate("""() => {
                window.__steps[19].status = "RUNNING";
                window.__steps[20].status = "DONE";
                workflowCanvas.update({steps:window.__steps, cat:"Example"}, window.__nodes);
            }""")
            assert page.locator('[data-group="19"]').is_visible()
            assert page.locator('[data-group="20"]').is_visible()
            assert page.locator("#wfInnovation").is_visible() and not page.locator("#wfInnovation").is_disabled()
            assert page.locator("#wfVoc").is_visible() and not page.locator("#wfVoc").is_disabled()
            page.keyboard.press("Tab")
            stages = page.locator("#wfBoard .wf-stage")
            for index in range(stages.count()):
                page.select_option("#wfStage", str(index))
                assert stages.nth(index).evaluate("""stage =>
                    document.activeElement === stage && getComputedStyle(stage).outlineStyle === "none" &&
                    getComputedStyle(stage).boxShadow === "none"
                """)
            substep = page.locator('[data-branch="14.1"]')
            substep.focus()
            assert substep.evaluate("node => getComputedStyle(node).outlineStyle") == "solid"
            for width in (1440, 1024, 390):
                page.set_viewport_size({"width":width, "height":900})
                page.wait_for_function("""() => {
                    const cards = [...document.querySelectorAll('#stepGrid .stp,#stepGrid [data-branch]')];
                    const sizes = cards.map(el=>el.getBoundingClientRect());
                    return cards.length===43 && sizes[0].width>100 && sizes.every(r =>
                      Math.abs(r.width-sizes[0].width)<1 && Math.abs(r.height-sizes[0].height)<1 &&
                      r.right<=innerWidth && r.left>=0);
                }""", timeout=3000)
            for key, expected in [
                ("14.2", ["duplicates.csv"]),
                ("14.6", ["品牌扩搜-12个月变体销量拆分-20261210-090830.xlsx"]),
                ("19.2", ["innovation.json"]),
                ("19.7", ["innovation.json","新老品四维分析.xlsx","voc_candidates.json"]),
                ("20.2", ["去重审计.csv"]),
                ("20.7", ["分析明细.jsonl"]),
            ]:
                page.locator(f'[data-branch="{key}"]').click()
                links = page.locator(".wf-detail:not([hidden]) a[download]")
                links.first.wait_for(timeout=3000)
                assert links.all_text_contents() == expected
                target = key if key.startswith("14.") else key.split(".")[0]
                assert f"step={target}&" in links.first.get_attribute("href")
        finally:
            browser.close()


def test_branch_controls_and_serial_canvas():
    """Exercise the real page with synthetic status and no network or pipeline execution."""
    playwright = pytest.importorskip("playwright.sync_api")
    from core.browser import find_chrome_path
    html = (Path(__file__).resolve().parents[1] / "webui/index.html").read_text(encoding="utf-8")
    html = html.replace('document.addEventListener("DOMContentLoaded", () => { initReveal(); boot();',
                        'document.addEventListener("offline", () => { initReveal(); boot();')
    start = html.index("  (function timerTick() {")
    timer = html[start:html.index("  })();", start) + len("  })();")]
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=find_chrome_path(), headless=True)
        try:
            page = browser.new_page(viewport={"width":1440, "height":900}, reduced_motion="reduce")
            page.set_default_timeout(4000)
            page.route("**/*", lambda route: route.fulfill(body=html, content_type="text/html; charset=utf-8")
                       if route.request.url == "http://canvas.test/" else route.abort())
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto("http://canvas.test/")
            page.add_script_tag(content="(() => {const setInterval = fn => window.tick = fn;" + timer + "})();")
            page.evaluate("""() => {
              selFile = "demo.yaml";
              cfgValues = {CAT:"Demo", DRY_RUN:false, LIST_URLS:"https://example.invalid/"};
              Date.now = () => new Date(2026,11,16,20,0,3).getTime();
              window.sent = []; window.prompts = [];
              window.confirm = m => { prompts.push(m); return window.accept !== false; };
              pollNow = () => {};
              api = async (url, opts) => {
                if (opts?.method === "POST") sent.push([url, opts.body.step]);
                return {ok:true,run:{label:"demo"},files:[],exit_code:0};
              };
              initStepTargets();
              $("stepSel").onchange = syncStepLabels;
              $("btnStep").onclick = () => startRun("step");
              $("btnResetStep").onclick = resetStep;
              window.feed = (n, status, phase) => {
                const branch = {};
                for (let i=1;i<=6;i++) branch["14."+i] = {
                  status:i<n?"DONE":i===n?status:"PENDING",
                  started_at:i<=n?"2026-12-16T19:59:59":"", duration_sec:i<n?1.5:null};
                const steps = STEPS.map(({n:number}) => ({number,
                  status:number<16?"DONE":number===16?phase:"PENDING",
                  start:number===16 && phase==="RUNNING"?"2026-12-16 20:00:00":""}));
                lastStatus = {cat:"Demo",run:{cat:"Demo",active:true,pid:12,started_at:"2026-12-16 19:55:01"},
                  steps, counts:{DONE:16,PENDING:6}, progress:72.7, stream:[],ts:"2026-12-16 20:00:03",
                  brand_branch:branch};
                renderSteps(lastStatus);
                tick();
              };
              feed(2, "RUNNING", "RUNNING");
            }""")
            card = page.locator('.stp[data-step="16"]')
            assert card.locator(".badge").text_content() == "等待扩搜"
            assert not card.locator(".dur").text_content()
            options = page.locator("#stepSel option").evaluate_all("nodes => nodes.map(x=>x.value)")
            assert options[14:23] == ["14", "15", "14.1", "14.2", "14.3", "14.4", "14.5", "14.6", "16"]
            for i in range(1, 7):
                page.evaluate("i => feed(i,'RUNNING','PENDING')", i)
                assert page.locator('#wfBoard [data-st="RUNNING"]').count() == 1
                assert page.locator('#wfLocate').text_content().strip().endswith(f"14.{i}")
                assert not card.locator(".dur").text_content()
            page.evaluate("feed(4,'FAILED','PENDING')")
            assert page.locator('[data-branch="14.4"]').get_attribute("data-st") == "FAILED"
            assert not card.locator(".dur").text_content()
            page.evaluate("feed(7,'DONE','RUNNING')")
            assert card.locator(".badge").text_content() == "运行中"
            assert card.locator(".dur").text_content() == "3s"
            assert page.locator('.wf-sub[data-st="RUNNING"]').count() == 0
            page.evaluate("""() => {lastStatus.brand_branch={}; lastStatus.cat="Other"; renderSteps(lastStatus)}""")
            assert page.locator('.wf-sub[data-st="DONE"]').count() == 0
            page.evaluate("""async () => {
                accept=false;
                selectBranch("14.2"); await startRun("step"); await resetStep();
                accept=true;
            }""")
            assert page.evaluate("sent") == []
            for i in range(1, 7):
                sid = f"14.{i}"
                page.evaluate("""async id => {
                    selectBranch(id); await startRun("step"); await resetStep();
                }""", sid)
                assert page.evaluate("sent.slice(-2)") == [
                    ["/api/brand-subtask/run", sid], ["/api/brand-subtask/reset", sid]]
            page.evaluate("""() => {
                document.querySelector('[data-branch="14.3"]').click();
                document.querySelector('#wfDetail button').click();
            }""")
            page.wait_for_function("sent.length===13")
            assert page.evaluate("sent.at(-1)") == ["/api/brand-subtask/run", "14.3"]
            page.evaluate("""async () => {
                $("stepSel").value="14"; await startRun("step"); await resetStep();
            }""")
            assert page.evaluate("sent.slice(-2)") == [["/api/run", 14], ["/api/reset-step", 14]]
            assert not errors, errors
        finally:
            browser.close()
