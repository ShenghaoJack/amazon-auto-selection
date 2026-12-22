import json
from pathlib import Path
import shutil
import sqlite3
import subprocess

import pytest

from tools import build_prototype_snapshot as snapshot_builder
from tools.build_gemini_prototype import ADAPTER_START, DATA_OPEN, FALLBACK_END, FALLBACK_START, STYLE_START, render
from tools.build_prototype_snapshot import category_identity, category_owners, preview, render_page


@pytest.fixture
def snapshot_html():
    shell = (Path(__file__).resolve().parents[1] / "tools" / "prototype_snapshot_shell.html").read_text(encoding="utf-8")
    steps = [{"number": i, "name": f"步骤 {i}", "status": "DONE", "files": []} for i in range(22)]
    category = {"id": "示例 & 类目 <A>", "market": "amazon.com", "site": "美国", "steps": steps,
                "active": False, "gates": [], "snapshot": "归档 001"}
    data = {"generated": "2026-12-02 23:00:00", "categories": [category], "errors": []}
    return render_page("<style>.cat-card{display:flex}</style>", shell, data)


def test_jsonl_preview_retains_fields_and_invalid_rows(tmp_path):
    path = tmp_path / "rows.jsonl"
    path.write_text('{"asin":"B123","中文":"内容","nested":{"a":1}}\ninvalid\n', encoding="utf-8")
    result = preview(path)
    assert result["kind"] == "jsonl"
    assert result["records"][0] == {"asin": "B123", "中文": "内容", "nested": {"a": 1}}
    assert result["records"][1] == {"无法解析的原始行": "invalid"}


def test_jsonl_preview_is_bounded_and_large_files_are_not_embedded(tmp_path):
    path = tmp_path / "rows.jsonl"
    path.write_text("".join(json.dumps({"n": i}) + "\n" for i in range(10)), encoding="utf-8")
    assert len(preview(path)["records"]) == 5
    oversized = tmp_path / "large.json"
    oversized.write_text("x" * 262145, encoding="utf-8")
    assert preview(oversized) is None


def test_snapshot_has_styled_document_and_visible_static_data(snapshot_html):
    head, body = snapshot_html.split("</head>", 1)
    assert head.startswith("<!doctype html>") and ".cat-card{display:flex}" in head
    assert body.startswith("\n<body>")
    static_html = body.split('<section class="view active" id="viewHub" hidden>', 1)[0]
    assert 'id="snapshotFallback"' in static_html
    assert "示例 &amp; 类目 &lt;A&gt;" in static_html
    assert "<td>22/22</td>" in static_html and "<td>已完成</td>" in static_html
    assert "<!--__" not in static_html


def test_snapshot_initializes_even_when_theme_storage_is_blocked(snapshot_html):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to test prototype startup")
    script = snapshot_html.split("<script>", 1)[1].split("</script>", 1)[0]
    runner = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const script = fs.readFileSync(0, 'utf8');
function start(withStyles) {
    const root = new Map();
    const ids = new Map();
    const element = id => {
        if (!ids.has(id)) ids.set(id, {
            hidden: id !== 'snapshotFallback', value: '', classList: { toggle() {}, remove() {} },
            querySelectorAll: () => []
        });
        return ids.get(id);
    };
    const document = {
        getElementById: element,
        documentElement: { setAttribute: (k, v) => root.set(k, v), getAttribute: k => root.get(k) }
    };
    const window = { get localStorage() { throw Error('Storage blocked'); } };
    vm.runInNewContext(script, {
        document, window,
        getComputedStyle: () => ({ getPropertyValue: () => withStyles ? '1' : '' })
    });
    return {element, root};
}
const styled = start(true);
assert.match(styled.element('hubContainer').innerHTML, /class="cat-card"/);
assert.equal(styled.element('snapshotFallback').hidden, true);
assert.equal(styled.element('viewHub').hidden, false);
styled.element('btnTheme').onclick();
assert.equal(styled.root.get('data-theme'), 'dark');
styled.element('navRun').onclick();
assert.match(styled.element('lanes').innerHTML, /STEP 19/);
assert.equal(styled.element('viewRun').hidden, false);
const unstyled = start(false);
assert.equal(unstyled.element('snapshotFallback').hidden, false);
assert.equal(unstyled.element('viewHub').hidden, true);
"""
    subprocess.run([node, "-e", runner], input=script.encode("utf-8"), check=True, timeout=10)


@pytest.mark.parametrize(("cat", "expected"), [
    ("Air Purifiers for Home Pets-US-202608", ("Air Purifiers for Home Pets", "2026-08", "US", "long")),
    ("Floor-Care-GB-20261127-recent30", ("Floor-Care", "2026-11", "GB", "recent")),
    ("Test-No-Month", ("Test-No-Month", "", "", "long")),
])
def test_category_identity_matches_workbench_task_convention(cat, expected):
    meta = category_identity(cat)
    assert (meta["name"], meta["month"], meta["site_code"], meta["task_type"]) == expected


def test_snapshot_reads_creator_and_timestamp_from_ownership_store(tmp_path):
    missing = tmp_path / "missing.sqlite3"
    assert category_owners(missing) == {} and not missing.exists()
    path = tmp_path / "auth.sqlite3"
    db = sqlite3.connect(path)
    try:
        db.execute("CREATE TABLE category_owner (cat TEXT, owner TEXT, created_at REAL)")
        db.execute("INSERT INTO category_owner VALUES (?, ?, ?)", ("Cat-US-202608", "tester", 86400))
        db.commit()
    finally:
        db.close()
    assert category_owners(path) == {"Cat-US-202608": {"creator": "tester", "created_at": "1970-01-02 08:00:00"}}


def test_refresh_replaces_existing_prototype_metadata_without_duplicating_filter():
    old = f'''<style>{STYLE_START}
</style>{FALLBACK_START}old{FALLBACK_END}
      <div class="filter-pills" style="margin-left:auto" id="hubMode">
    <div class="cmd-telemetry" id="telemetryBar"></div>
    <section class="gate-banner" id="gateActionBar"></section>
    <nav class="snapshot-run-tools" aria-label="运行台工具">
      <button type="button" data-panel="keywords">关键词清单</button>
    </nav>
{DATA_OPEN}{{}}</script><script>{ADAPTER_START}
oldAdapter();
function applyTheme(theme) {{}}
</script>'''
    cat = "Cat-US-20261127-RECENT30"
    category = {"id": cat, **category_identity(cat), "creator": "operator-a", "created_at": "2026-11-27 10:00:00",
                "steps": [{"status": "DONE"}], "market": "amazon.com", "active": False, "gates": []}
    data = {"generated": "2026-12-02 23:00:00", "categories": [category]}
    adapter = f"{ADAPTER_START}\nnewAdapter();"
    page = render(old, adapter, data)
    assert render(page, adapter, data) == page
    assert page.count('id="hubTaskFilter"') == 1 and "oldAdapter" not in page
    assert "<td>Cat · 2026-11</td>" in page and "<td>临时任务</td><td>operator-a</td>" in page
    assert 'id="telemetryBar"' not in page and 'id="gateActionBar"' in page
    assert "snapshot-run-tools" not in page


def test_reference_adds_only_temporary_tasks_and_maps_final_check(tmp_path, monkeypatch):
    deployed = tmp_path / "deployed"
    reference = tmp_path / "reference"
    (deployed / "data").mkdir(parents=True)
    monkeypatch.setattr(snapshot_builder, "ROOT", deployed)
    monkeypatch.setattr(snapshot_builder, "DB_PATH", deployed / "missing.sqlite3")
    monkeypatch.setattr(snapshot_builder, "_lock_live_started", lambda *_: (False, None, False))
    temp_cat = "Cat-US-20261127-RECENT30"
    for cat in (temp_cat, "Cat-US-202611"):
        current = reference / "data" / cat
        monitor = current / "20_备份与监控"
        monitor.mkdir(parents=True)
        (current / "config.yaml").write_text(
            f"CAT: {cat}\nDATA_ROOT: data\nBRAND_MONTHLY_SPLIT_ENABLED: false\nBRAND_MONTHLY_SPLIT_LIVE: true\n",
            encoding="utf-8",
        )
        (monitor / "step-status.txt").write_text("19|DONE|2026-11-27 10:00:00|2026-11-27 10:00:20||0|0|0\n", encoding="utf-8")
    snapshot = snapshot_builder.build(temporary_root=reference)
    assert not snapshot["errors"]
    assert [category["id"] for category in snapshot["categories"]] == [temp_cat]
    category = snapshot["categories"][0]
    assert not {"BRAND_MONTHLY_SPLIT_ENABLED", "BRAND_MONTHLY_SPLIT_LIVE"} & category["config"].keys()
    assert category["source"] == "reference" and category["task_type"] == "recent"
    assert category["steps"][19]["status"] == "NOT_APPLICABLE"
    assert category["steps"][20]["status"] == "NOT_APPLICABLE"
    assert category["steps"][21]["status"] == "DONE" and category["steps"][21]["duration"] == 20
    assert category["run_time"] == "2026-11-27 10:00:20"
    assert "<td>1/20</td>" in snapshot_builder.static_category_rows([category], task_details=True)


def test_cost_distinguishes_missing_measured_zero_and_partial():
    assert snapshot_builder.category_cost({}) is None
    assert snapshot_builder.category_cost({"calls": 1, "cost_cny": 0})["amount"] == 0
    assert snapshot_builder.category_cost({"calls": 1, "cost_cny": 0, "unpriced_calls": 1})["amount"] is None
    partial = snapshot_builder.category_cost({"calls": 2, "cost_cny": 1.234567, "no_usage_calls": 1})
    assert partial == {"amount": 1.234567, "unpriced_calls": 0, "no_usage_calls": 1}


def test_review_overview_distinguishes_legacy_progress_and_stale_confirmations(tmp_path, monkeypatch):
    from core import keyword_confirmation
    from core.manual_gates import pending_gates

    root = tmp_path / "Example-US-202610"
    statuses = {8: "DONE", 9: "DONE", 15: "DONE"}
    assert snapshot_builder.gate_overview(root, statuses, pending_gates(root, statuses)) == {
        "keywords": "passed", "market_report": "pending", "attributes": "not_ready",
        "standardization": "not_ready",
    }

    confirmed = {"core": ["confirmed"], "longtail": [], "mode": "manual"}
    keyword_confirmation.write(root, {"status": "confirmed", "confirmed_words": confirmed,
                                      "confirmed_revision": keyword_confirmation.revision(confirmed)})
    monkeypatch.setattr(keyword_confirmation, "current", lambda *_: confirmed)
    assert snapshot_builder.gate_overview(root, statuses, pending_gates(root, statuses))["keywords"] == "confirmed"

    monkeypatch.setattr(keyword_confirmation, "current", lambda *_: {**confirmed, "core": ["changed"]})
    blocked = pending_gates(root, statuses)
    assert blocked[0]["kind"] == "keywords"
    assert snapshot_builder.gate_overview(root, statuses, blocked)["keywords"] == "pending"


def test_integrated_workspace_only_links_files_that_exist(tmp_path):
    root = tmp_path / "Example-US-202610"
    root.mkdir()
    keyword = root / f"{root.name}-keyword-report.xlsx"
    keyword.touch()
    result = snapshot_builder.integrated_workspace(root)
    assert result["sources"] == {"keyword": keyword.as_uri()}
    assert result["missing"] == [18, 20]
    assert not result["inputs_ok"]


def test_legacy_report_is_a_labeled_workbook_preview_and_not_current_rule_data(tmp_path):
    from core.step15_review import report_path
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "综合分析"
    sheet.append(["板块", "项目", "数值", "判定"])
    sheet.append(["核心KPI", "变体总数", 55, None])
    workbook.save(report_path(tmp_path))
    workbook.close()
    result = snapshot_builder.legacy_market_report(tmp_path)
    assert result == {"report_outdated": True, "legacy": {
        "综合分析": [["板块", "项目", "数值", "判定"], ["核心KPI", "变体总数", "55", ""]]
    }}


def test_standardization_snapshot_does_not_create_a_workspace(tmp_path):
    result = snapshot_builder.standard_workspace(tmp_path, tmp_path / "spec.json")
    assert result == {}
    assert list(tmp_path.iterdir()) == []


def test_voc_archive_workbook_precedes_intermediate_files(tmp_path):
    cache = tmp_path / "1_采集原始数据"
    cache.mkdir()
    for index in range(50):
        (cache / f"{index:02}.json").touch()
    report = tmp_path / "Sample-VOC报告.xlsx"
    report.touch()
    assert next(snapshot_builder.snapshot_step_files(tmp_path, 20)) == report


def test_prototype_opens_independent_dialogs_and_keeps_drafts_with_their_function():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to test prototype dialog behavior")
    tools = Path(__file__).resolve().parents[1] / "tools"
    runner = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const dialogs = new Set(), ids = new Map(), clickListeners = [];
function makeElement() {
  return {hidden: true, textContent: "", addEventListener() {}};
}
function makeDialog() {
  const title = {}, context = {}, feedback = {}, field = {name: "draft", value: ""};
  const body = {field, querySelector: () => feedback, querySelectorAll: () => [field]};
  const dialog = {
    title, body, dataset: {},
    querySelector: selector => ({"h2": title, ".wp-content": body, "[data-workspace-context]": context})[selector],
    setAttribute(name, value) { this[name] = value; },
    addEventListener(name, handler) { this.onclose = handler; },
    showModal() { assert.equal(dialogs.size, 1); this.open = true; },
    close() { this.open = false; this.onclose(); },
    remove() { dialogs.delete(this); }
  };
  return dialog;
}
const sample = {id: "Example-US-202610", name: "Example", gates: [], steps: Array.from({length: 22}, (_, number) =>
  ({number, name: `Step ${number}`, status: "DONE", files: []}))};
const document = {
  getElementById(id) {
    if (!ids.has(id)) ids.set(id, makeElement());
    return ids.get(id);
  },
  addEventListener(event, handler) { if (event === "click") clickListeners.push(handler); },
  body: {append: dialog => dialogs.add(dialog)}
};
document.getElementById("pipelineSnapshotData").textContent = JSON.stringify({categories: [sample]});
document.getElementById("snapshotWorkspaceTemplate").content = {firstElementChild: {cloneNode: makeDialog}};
const context = vm.createContext({document});
for (const file of process.argv.slice(1)) vm.runInContext(fs.readFileSync(file, "utf8"), context);
vm.runInContext("initializeWorkspaces()", context);
function click(dataset, close = false) {
  const button = {dataset, hasAttribute: () => close};
  clickListeners.forEach(handler => handler({target: {closest: () => button}}));
}
const current = () => [...dialogs][0];
click({panel: "monitor"});
const monitor = current();
assert.equal(monitor.title.textContent, "监控与告警");
assert.equal(monitor["aria-labelledby"], monitor.title.id);
assert.match(monitor.body.innerHTML, /查看体检产物/);
assert.doesNotMatch(monitor.body.innerHTML, /工作台页面|选品标准|运行控制/);
click({panel: "archive"});
assert.equal(monitor.open, false);
assert.equal(current().title.textContent, "归档与产物");
click({}, true);
assert.equal(dialogs.size, 0);

click({panel: "run"});
const run = current();
run.body.field.value = "test input";
run.close(); // Native dismissal, including Escape.
assert.equal(dialogs.size, 0);
click({panel: "standards"});
assert.equal(current().title.textContent, "选品标准");
assert.equal(current().body.field.value, "");
click({}, true);
click({panel: "run"});
assert.notEqual(current(), run);
assert.equal(current().body.field.value, "test input");
"""
    subprocess.run([node, "-e", runner, str(tools / "gemini_prototype_snapshot.js"),
                    str(tools / "gemini_prototype_workspaces.js")], check=True, timeout=10)


def test_flow_trace_preserves_branches_and_stage_counts_use_snapshot_statuses():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to test workflow tracing")
    tools = Path(__file__).resolve().parents[1] / "tools"
    runner = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const statuses = {2:"SKIP", 3:"NOT_APPLICABLE", 4:"RUNNING", 5:"FAILED", 6:"INTERRUPTED", 7:"PENDING", 8:"FAILED"};
const categories = [{id:"Example-US-202610", gates:[{kind:"keywords"}, {kind:"market_report"}], steps: Array.from({length:22}, (_, number) => ({
  number, name:`Step ${number}`, status: statuses[number] || "DONE", files:[]
}))}];
const lanes = {querySelectorAll: () => [], querySelector: () => null};
const document = {getElementById: id => id === "lanes" ? lanes : {textContent: JSON.stringify({categories})}};
const context = vm.createContext({document, requestAnimationFrame() {}});
for (const file of process.argv.slice(1)) vm.runInContext(fs.readFileSync(file, "utf8"), context);
const result = vm.runInContext(`hydrateCategory(activeCat); renderLanes();
  const branch = workflowLineage(11), voc = workflowLineage(20.2);
  ({branchUp:[...branch.up], branchDown:[...branch.down], vocUp:[...voc.up], vocDown:[...voc.down]})`, context);
assert.ok(result.branchUp.includes(10));
assert.ok(result.branchDown.includes(14));
assert.ok(!result.branchUp.includes(12) && !result.branchDown.includes(13));
assert.ok(result.vocUp.includes(20.1) && result.vocDown.includes(20.4));
assert.ok(result.vocUp.includes(19) && result.vocDown.includes(21));
const firstStage = lanes.innerHTML.split('id="flowStage1"')[0];
assert.match(firstStage, />3\/3 步<\/span>/);
assert.match(firstStage, /--done:1/);
for (const [step, status, label] of [[0,"done","已完成"], [4,"running","运行中"], [5,"failed","失败"],
    [6,"interrupted","已中断"], [7,"pending","未开始"], [8,"failed","失败"], [15,"review","待人工处理"]]) {
  const attributes = lanes.innerHTML.match(new RegExp(`data-id="${step}"[^>]+`))[0];
  assert.ok(attributes.includes(`data-flow-status="${status}"`));
  assert.ok(attributes.includes(label));
}
"""
    subprocess.run([node, "-e", runner, str(tools / "gemini_prototype_snapshot.js"),
                    str(tools / "gemini_prototype_flow.js")], check=True, timeout=10)


def test_voc_cards_are_reserved_without_changing_backend_step_count():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to test the prototype's VOC cards")
    adapter = Path(__file__).resolve().parents[1] / "tools" / "gemini_prototype_snapshot.js"
    runner = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const categories = [{id: 'Cat-US-202611', gates: [], steps: Array.from({length: 22}, (_, number) => ({
  number, name: `Step ${number}`, status: number === 20 ? 'INTERRUPTED' : 'DONE', files: []
}))}];
const document = {getElementById: () => ({textContent: JSON.stringify({categories})})};
const context = vm.createContext({document});
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
const result = vm.runInContext(`
  const TREE_EDGES = [[18,19],[19,20.1],[20.1,20.2],[20.2,20.3],[20.3,20.4],[20.4,21]];
  const REF_EDGES = [];
  hydrateCategory(activeCat);
  selectedStep = 20.4;
  ({cards: VOC_RESERVED_IDS.map(renderNodeCard), detail: stepDetailBody(STEPS[20.2]),
    progress: progressText(activeCat), backendStatus: STEPS[20].rawStatus,
    next: neighboringStep(1), previous: neighboringStep(-1)})
`, context);
for (const [i, code] of ['20A','20B','20C','20D'].entries()) {
  assert(result.cards[i].includes(`STEP ${code}`));
  assert(result.cards[i].includes('预留'));
  assert(!result.cards[i].includes('已中断'));
}
assert.match(result.detail, /分类|聚类/);
assert.match(result.detail, /步骤 20 整体：已中断/);
assert.equal(result.progress, '21/22');
assert.equal(result.backendStatus, 'INTERRUPTED');
assert.equal(result.next, 21);
assert.equal(result.previous, 20.3);
"""
    subprocess.run([node, "-e", runner, str(adapter)], check=True, timeout=10)
