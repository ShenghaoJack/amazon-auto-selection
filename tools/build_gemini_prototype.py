"""Stage an updated copy of the Gemini prototype while preserving its layout."""
from __future__ import annotations

import argparse
import json
from html import escape
from pathlib import Path
import re

if __package__:
    from .build_prototype_snapshot import ROOT, SOURCE, build, static_category_rows
else:
    from build_prototype_snapshot import ROOT, SOURCE, build, static_category_rows

OUTPUT = ROOT / "tmp" / "pipeline-ui-prototype.updated.html"
TEMPORARY_ROOT = Path(r"D:\auto-workflow-python")
DATA_OPEN = '<script type="application/json" id="pipelineSnapshotData">'
FALLBACK_START = '<!-- pipeline-snapshot-fallback -->'
FALLBACK_END = '<!-- /pipeline-snapshot-fallback -->'
STYLE_START = '  :root{--pipeline-snapshot-styles:1}'
ADAPTER_START = '// Data adapter for the original Pipeline Console prototype.'
TASK_FILTER = '''      <div class="filter-pills" id="hubTaskFilter" role="group" aria-label="任务类型">
        <button type="button" class="on" data-task-type="all" aria-pressed="true">全部任务</button>
        <button type="button" data-task-type="long" aria-pressed="false">长期任务</button>
        <button type="button" data-task-type="recent" aria-pressed="false">临时任务</button>
      </div>
'''
HUB_TOOLBAR = '''    <div class="snapshot-toolbar" id="snapshotToolbar">
      <div class="snapshot-toolbar-main">
        <label class="snapshot-search"><span class="snapshot-sr">搜索任务</span><input class="hub-search" type="search" id="hubSearch" placeholder="搜索类目、站点、年月或创建人"></label>
''' + TASK_FILTER + '''        <div class="filter-pills" id="hubMode" role="group" aria-label="视图">
          <button type="button" class="on" data-m="card" aria-pressed="true">卡片</button><button type="button" data-m="table" aria-pressed="false">表格</button>
          <button type="button" data-m="tree" aria-pressed="false">树形</button>
        </div>
        <button type="button" class="btn btn-primary" data-panel="create">＋ 新建类目</button>
      </div>
      <div class="snapshot-toolbar-filters">
        <div class="filter-pills" id="hubFilter" role="group" aria-label="运行状态">
          <button type="button" class="on" data-f="all" id="allCategories" aria-pressed="true">全部</button>
          <button type="button" data-f="running" aria-pressed="false">运行中</button><button type="button" data-f="gate" aria-pressed="false">待处理</button>
          <button type="button" data-f="done" aria-pressed="false">已完成</button><button type="button" data-f="failed" aria-pressed="false">中断 / 失败</button>
          <button type="button" data-f="pending" aria-pressed="false">待续跑</button>
        </div>
        <span id="hubResults" aria-live="polite"></span><button type="button" class="btn btn-sm" id="hubClear" hidden>清除筛选</button>
      </div>
    </div>
'''
WORKSPACE_TEMPLATE = '''<template id="snapshotWorkspaceTemplate">
  <dialog class="snapshot-workbench">
    <div class="wp-frame">
      <header class="wp-header">
        <div><p data-workspace-context></p><h2></h2></div>
        <button class="btn" type="button" data-workbench-close autofocus>关闭</button>
      </header>
      <div class="wp-content"></div>
    </div>
  </dialog>
</template>
'''
WORKBENCH = WORKSPACE_TEMPLATE + '''<dialog id="snapshotConfirm" class="snapshot-confirm" aria-labelledby="snapshotConfirmTitle"><form method="dialog">
  <h3 id="snapshotConfirmTitle"></h3><p id="snapshotConfirmText"></p>
  <div class="wp-actions"><button type="submit" class="btn" value="cancel">返回</button><button type="submit" class="btn btn-primary" value="confirm">确认预览</button></div>
</form></dialog>
'''
RUN_MORE_MENU = '''          <div class="more-menu" id="moreMenu" hidden>
            <button type="button" data-panel="run" aria-haspopup="dialog">运行模式</button>
            <button type="button" data-panel="archive" data-preview-action="手动快照归档" aria-haspopup="dialog">手动快照归档</button>
            <button type="button" data-panel="config" data-preview-action="重读配置" aria-haspopup="dialog">重读配置</button>
            <button type="button" data-panel="config" aria-haspopup="dialog">配置中心</button>
            <button type="button" data-panel="logs" aria-haspopup="dialog">运行日志</button>
            <button type="button" data-panel="monitor" aria-haspopup="dialog">监控与告警</button>
            <button type="button" data-panel="archive" aria-haspopup="dialog">归档与产物</button>
            <button type="button" data-panel="share" aria-haspopup="dialog">共享设置</button>
          </div>'''

EXTRA_STYLE = """
  :root{--pipeline-snapshot-styles:1}
  [hidden]{display:none!important}
  button:disabled{opacity:.55;cursor:default}
  .snapshot-caption{color:var(--muted);font-size:12px;margin:10px 0}
  .snapshot-empty{padding:30px;text-align:center;color:var(--muted)}
  .snapshot-table-wrap{overflow:auto}
  .snapshot-fallback td,.snapshot-fallback th{padding:9px 12px;overflow-wrap:anywhere}
  .snapshot-task-footer{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center}
  .snapshot-task-identity{min-width:0}
  .snapshot-task-title{display:flex;align-items:baseline;gap:6px;min-width:0;font-weight:600;color:var(--txt)}
  .snapshot-task-name{min-width:0;overflow-wrap:anywhere}
  .snapshot-task-month{flex:none;white-space:nowrap;font-size:11px;color:var(--muted);font-variant-numeric:tabular-nums}
  .snapshot-task-month::before{content:"·";padding-right:6px}
  .snapshot-task-meta,.snapshot-task-actions{display:flex;flex-wrap:wrap;align-items:center;gap:6px 8px}
  .snapshot-task-meta{margin-top:5px;overflow-wrap:anywhere}
  .snapshot-task-actions .btn{white-space:nowrap}
  .snapshot-task-type{background:var(--pend-bg);border-color:var(--pend-bd);color:var(--txt)}
  .snapshot-task-type.is-recent{background:var(--accent-soft);border-color:var(--accent-border);color:var(--accent)}
  .snapshot-progress{padding:5px 0 10px}
  .snapshot-progress .gauge-row{grid-template-columns:minmax(96px, 1fr) minmax(60px, 2fr) 68px}
  .snapshot-record{padding:12px 0;border-bottom:1px solid var(--line)}
  .snapshot-record dl,.snapshot-meta{display:grid;grid-template-columns:minmax(90px,180px) minmax(0,1fr);gap:6px 14px;margin:8px 0}
  .snapshot-record dt{color:var(--muted);overflow-wrap:anywhere}
  .snapshot-record dd{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}
  .file-pill{overflow-wrap:anywhere;text-align:left}
  .cat-grid{grid-template-columns:repeat(3,minmax(0,1fr))}
  @media(max-width:1300px){.snapshot-task-footer{grid-template-columns:1fr}}
  @media(max-width:1120px){.cat-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
  @media(max-width:720px){
    .cat-grid,.dash-row{grid-template-columns:1fr}
    .kpi-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
    .topbar{height:auto;min-height:58px;flex-wrap:wrap;padding:10px 16px}
    .hub-wrap{padding:16px}
  }
""" + Path(__file__).with_name('gemini_prototype_polish.css').read_text(encoding='utf-8')


def replace_once(source: str, old: str, new: str) -> str:
    if source.count(old) != 1:
        raise ValueError(f"原型标记不唯一或已变更：{old[:100]}")
    return source.replace(old, new, 1)


def replace_section(source: str, start: str, end: str, content: str) -> str:
    first = source.index(start)
    last = source.index(end, first + len(start))
    return source[:first] + content + source[last:]


def fallback(data: dict) -> str:
    return f'''{FALLBACK_START}
<section class="view active" id="snapshotFallback"><div class="hub-wrap">
  <h1>类目中心</h1>
  <p class="snapshot-caption">快照生成于 {escape(data["generated"])}，共 {len(data["categories"])} 个类目。使用浏览器打开本文件可查看流程图和步骤产物。</p>
  <div class="snapshot-table-wrap"><table class="hub-tbl snapshot-fallback" style="width:100%;text-align:left">
    <thead><tr><th>类目 · 年月</th><th>站点</th><th>任务类型</th><th>创建人</th><th>创建时间</th><th>最近运行</th><th>LLM 预估费用</th><th>来源</th><th>状态</th><th>完成步骤</th></tr></thead>
    <tbody>{static_category_rows(data["categories"], task_details=True)}</tbody>
  </table></div>
</div></section>
'''


def render(source: str, adapter: str, data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    if DATA_OPEN in source:
        source = replace_section(source, DATA_OPEN, '</script>', DATA_OPEN + payload)
        source = replace_section(source, FALLBACK_START, FALLBACK_END, fallback(data))
        source = replace_section(source, STYLE_START, '</style>', EXTRA_STYLE.lstrip('\n'))
        source = replace_section(source, ADAPTER_START, 'function applyTheme(', adapter.rstrip() + '\n\n')
        legacy_dialog = '<dialog id="snapshotWorkbench"'
        if legacy_dialog in source:
            source = replace_section(source, legacy_dialog, '<dialog id="snapshotConfirm"', WORKSPACE_TEMPLATE)
        source = source.replace('    <div class="cmd-telemetry" id="telemetryBar"></div>\n', '', 1)
        source = re.sub(r'^    <nav class="snapshot-run-tools"[^>]*>.*?^    </nav>\n', '',
                        source, count=1, flags=re.MULTILINE | re.DOTALL)
        return apply_prototype_theme(apply_workflow_interactions(improve_run_toolbar(restore_voc_layout(apply_layout(source)))))

    source = replace_once(source, '</style>', EXTRA_STYLE + '</style>')
    source = replace_once(source, '实时看板原型 · 双仓零改动', '真实数据快照 · <time id="snapshotTimestamp"></time>')
    source = replace_once(source, '<section class="view active" id="viewHub">',
                          fallback(data) + FALLBACK_END + '\n<section class="view active" id="viewHub" hidden>')
    source = replace_once(source, '<section class="view" id="viewRun">', '<section class="view" id="viewRun" hidden>')
    tiles = [('running', '运行中类目', 'var(--s1)'), ('gate', '待人工处理', 'var(--s3)'),
             ('done', '全流程已完成', 'var(--s4)'), ('failed', '中断 / 失败', 'var(--bad)')]
    kpis = '\n'.join(f'''      <div class="kpi" data-kpi="{key}">
        <div class="k-lbl">{label}</div><div class="kpi-mid"><div class="k-num" style="color:{color}"><span class="cnt">—</span></div></div>
      </div>''' for key, label, color in tiles)
    source = replace_section(source, '    <div class="kpi-grid" id="kpiGrid">', '      <div class="dash-card">\n        <div class="dc-head">\n          <div>\n            <div class="dc-title">五档',
                             f'''    <div class="kpi-grid" id="kpiGrid">\n{kpis}\n    </div>
    <div class="dash-row">
      <div class="dash-card">
        <div class="dc-head"><div><div class="dc-title">流程阶段完成度</div><div class="dc-sub">按当前快照的已完成和已跳过步骤统计</div></div></div>
        <div class="snapshot-progress" id="snapshotProgress"></div>
      </div>
''')
    substitutions = {
        '<div class="dc-title">五档选品结论分布</div>': '<div class="dc-title">类目状态分布</div>',
        '<span class="badge b-done">规则引擎 v2.4</span>': '',
        '<div class="donut-num"><b>6</b><span>活跃类目</span></div>': '<div class="donut-num"><b id="donutCategoryCount">—</b><span>类目</span></div>',
        'placeholder="搜索类目名、站点(US/UK/DE)、操作人..."': 'placeholder="搜索类目名或站点"',
        '<button class="on" data-f="all">全部 (6)</button>': '<button class="on" data-f="all" id="allCategories">全部</button>',
        '<button data-f="good">机会池</button>': '<button data-f="done">已完成</button>',
        '<button data-f="reject">已拦截</button>': '<button data-f="failed">中断 / 失败</button>\n        <button data-f="pending">待续跑</button>',
        '<button class="btn btn-primary" onclick="alert(\'原型演示：打开新建类目弹窗\')">＋ 新建类目</button>': '<button class="btn btn-primary" disabled title="请在现有工作台操作">＋ 新建类目</button>',
        '<span id="envSummary">US · 最近30天 · 真实运行</span>': '<span id="envSummary"></span>',
        '<button class="btn btn-danger" id="btnMainToggle">■ 中断当前运行</button>': '<button class="btn" disabled title="请在现有工作台操作">运行控制</button>',
        '<button class="btn btn-sm" onclick="alert(\'原型演示：亚马逊登录管理\')">亚马逊登录</button>': '<button class="btn btn-sm" disabled title="请在现有工作台操作">亚马逊登录</button>',
        '<button class="btn btn-sm" onclick="alert(\'原型演示：操作日志\')">操作日志</button>': '<button class="btn btn-sm" disabled title="请在现有工作台操作">操作日志</button>',
        '<button class="btn btn-sm">admin</button>': '<span class="badge b-pend">只读</span>',
        '<button class="btn" onclick="alert(\'原型演示：选品指标标准\')">选品标准</button>': '<button class="btn" disabled title="请在现有工作台操作">选品标准</button>',
        '<script src="real-data.js"></script>': DATA_OPEN + payload + '</script>',
        '<span>↓ 86 个主营商品进入挖词</span>': '<span>↓ 主营商品进入挖词</span>',
        '<span>↓ 9 个达标核心词进入深度抓取</span>': '<span>↓ 关键词确认后进入深度抓取</span>',
        '五维挖词后并行分叉站内 / Google 趋势，汇合至人工确认闸门': '挖词、站内趋势和筛选结果汇入关键词报告',
        '变体展开后分叉进入卖家精灵双路导出，汇合分流并输出五档判定': '变体、流量来源和竞品数据汇入流量拆分与选品报告',
        '卖家精灵导出组（并行双路）': '卖家精灵导出组',
        '<span class="voc-tag">部署仓专属 · 多步可控</span>': '<span class="voc-tag">部署仓</span>',
        '拆分为 4 个独立子步，支持单步重跑、单独查看聚类与口碑矩阵': '查看步骤 19 的报告、摘要与审计产物',
        '${[19.1,19.2,19.3,19.4].map(renderNodeCard).join("")}': '${renderNodeCard(19)}',
        'ids:[19.1,19.2,19.3,19.4]': 'ids:[19]',
        '  [19.1,19.2],[19.2,19.3],[19.3,19.4]': '  [18,19],[19,20]',
        '  [16,17],[17,18],': '  [15,16],[16,17],[17,18],',
        '  [0,1],[1,2],[2,3],': '  [0,1],[1,2],[2,3],[3,4],',
        '  [4,5],[5,6],[5,7],[6,8],[7,8],': '  [4,5],[5,6],[6,7],[7,8],[8,9],',
        '[2,9],[4,9],[8,9],[6,15]': '[2,9],[4,9],[6,15]',
    }
    for old, new in substitutions.items():
        source = replace_once(source, old, new)

    source = replace_section(source, '    <div class="cmd-telemetry"', '    <div class="gate-banner"', '')
    source = replace_section(source, '          <div class="more-menu"', '\n        </div>\n      </div>', '''          <div class="more-menu" id="moreMenu">
            <button type="button" disabled>快照预览 · 请在工作台管理任务</button>
          </div>''')
    source = replace_section(source, 'const CATEGORIES = [', 'function applyTheme(', adapter + '\n\n')
    source = replace_section(source, '/* 数字滚动计数动画 */', 'function switchView(', '')
    source = replace_section(source, 'function openCat(catId)', '/* 主干树形连线', '')
    source = replace_section(source, 'function buildStepViz(', 'function renderDetailContent(', '')
    source = replace_section(source, '  let bodyHtml = "";', '  const switchBtn', '  const bodyHtml = stepDetailBody(s);\n\n')
    source = replace_section(source, '        <button class="btn btn-sm btn-primary" data-act="rerun"', '        <button class="btn btn-sm" data-nav="-1"', '')
    source = replace_section(source, '  container.querySelector("[data-act=\'rerun\']")', '  const closeBtn', '')
    source = replace_section(source, '  const inp = container.querySelector("#pvSearch");', '\n}\n\nfunction renderDrawer', '')
    source = replace_section(source, 'document.querySelectorAll("#hubFilter button")', 'document.querySelectorAll("#hubMode button")', '''document.querySelectorAll("#hubFilter button").forEach(button => button.onclick = () => setHubFilter(button.dataset.f));
document.querySelectorAll("#kpiGrid .kpi").forEach(tile => tile.onclick = () => setHubFilter(hubFilter === tile.dataset.kpi ? "all" : tile.dataset.kpi));
''')
    source = replace_section(source, 'document.getElementById("parJump").onclick', 'document.querySelectorAll("#detailModeSwitch button").forEach(b => b.onclick', '')
    source = replace_section(source, '/* 实时动态心跳：', '</script>\n</body>', 'initializeSnapshot();\n')
    source = replace_once(source, '  else { animateCounters(); drawLiveChart(); }', '  else { closeDetail(); }')
    source = replace_once(source, 'function switchView(v) {\n', '''function switchView(v) {
  if (v === "run" && !activeCat) return;
  byId("viewHub").hidden = v !== "hub";
  byId("viewRun").hidden = v !== "run";
''')
    source = replace_once(source, 'document.getElementById("btnMainToggle").onclick = () => { activeCat.running = !activeCat.running; syncRunHeader(); };\n', '')
    source = replace_once(source, '    ${renderGateFooter(s)}\n', '')
    source = replace_once(source, '${s.isGate?"🛡️ 人工闸门工作台":"可视化与产物预览"}', '归档产物')
    source = replace_once(source, 'data-tab="logs">本步日志', 'data-tab="logs">状态记录')
    source = replace_once(source, '  selectedStep = id; activeFileIdx = 0; detailOpen = true;',
                          '  selectedStep = id; activeTab = "preview"; activeFileIdx = 0; detailOpen = true;')
    return apply_prototype_theme(apply_workflow_interactions(improve_run_toolbar(restore_voc_layout(apply_layout(source)))))


def apply_prototype_theme(source: str) -> str:
    if 'id="btnTheme"' not in source:
        return source
    source = source.replace('<html lang="zh-CN" data-theme="light">', '<html lang="zh-CN" data-theme="dark">', 1)
    source = source.replace('Pipeline Console V5 · 动态数据看板 × 双色主题原型', 'Pipeline Console · 工作流原型', 1)
    source = source.replace('title="切换浅色 / 暖石墨深色模式">🌙 切换深色</button>',
                            'title="切换浅色或深色主题">切换浅色</button>', 1)
    source = source.replace('title="切换赛博朋克与浅色主题"', 'title="切换浅色或深色主题"', 1)
    return replace_section(source, 'function applyTheme(', 'function switchView(', '''function applyTheme(theme, remember = true) {
  document.documentElement.setAttribute("data-theme", theme);
  themeToggle.textContent = theme === "dark" ? "切换浅色" : "切换深色";
  if (remember) {
    try { localStorage.setItem(themeKey, theme); } catch (_) {}
  }
  drawLiveChart();
}
const themeKey = "pipeline_console_visual_theme";
const themeToggle = document.getElementById("btnTheme");
themeToggle.onclick = () => {
  const current = document.documentElement.getAttribute("data-theme");
  applyTheme(current === "dark" ? "light" : "dark");
};
let initialTheme = "dark";
try {
  if (localStorage.getItem(themeKey) === "light") initialTheme = "light";
} catch (_) {}
applyTheme(initialTheme, false);

''')


def apply_workflow_interactions(source: str) -> str:
    legacy_graph = '/* 主干树形连线（常态低透明度正交圆角展示，零交叉） */'
    if legacy_graph not in source:
        return source
    source = replace_section(source, legacy_graph, 'let detailMode =', '')
    return replace_once(source, '''    const lanes = document.getElementById("lanes");
    lanes.classList.remove("enter"); void lanes.offsetWidth; lanes.classList.add("enter");
    requestAnimationFrame(drawEdges);
    setTimeout(drawEdges, 520);''', '    showWorkflow();')


def improve_run_toolbar(source: str) -> str:
    run_button = '<button class="btn" data-panel="run">运行控制</button>'
    if run_button in source:
        source = replace_once(source, run_button, '''<button type="button" class="btn btn-primary" id="prototypeRunFlow" data-panel="run" aria-haspopup="dialog"><span aria-hidden="true">▶</span> 全流程运行 / 断点续跑</button>''')
    gate_banner = '<div class="gate-banner" id="gateActionBar"></div>'
    if gate_banner in source:
        source = replace_once(source, gate_banner,
                              '<section class="gate-banner" id="gateActionBar" aria-label="人工闸门控制台"></section>')
    old_button = '<button class="btn" id="btnMore">⋯ 更多</button>'
    if old_button not in source:
        return source
    source = replace_once(source, old_button,
                          '<button type="button" class="btn" id="btnMore" aria-expanded="false" aria-controls="moreMenu">⋯ 更多</button>')
    source = replace_section(source, '          <div class="more-menu"', '\n        </div>\n      </div>', RUN_MORE_MENU)
    source = replace_once(source, '<button class="btn" data-panel="standards">选品标准</button>',
                          '<button type="button" class="btn" data-panel="standards" aria-haspopup="dialog">选品标准</button>')
    source = replace_once(source, 'document.getElementById("btnMore").onclick = e => { e.stopPropagation(); document.getElementById("moreMenu").classList.toggle("open"); };\n', '')
    source = replace_once(source, 'document.addEventListener("click", () => document.getElementById("moreMenu").classList.remove("open"));\n', '')
    return replace_once(source, '  if (document.querySelector("dialog[open]")) return;',
                        '  if (document.querySelector("dialog[open]") || !byId("moreMenu").hidden) return;')


def restore_voc_layout(source: str) -> str:
    """Restore the four reserved display nodes in both original and generated prototypes."""
    if '${renderNodeCard(19)}' not in source:
        return source
    changes = {
        '${renderNodeCard(19)}': '${VOC_RESERVED_IDS.map(renderNodeCard).join("")}',
        'ids:[19]': 'ids:VOC_RESERVED_IDS',
        '  [18,19],[19,20]': '  [18,19],[19,20.1],[20.1,20.2],[20.2,20.3],[20.3,20.4],[20.4,21]',
        '<span class="lane-sub">查看步骤 19 的报告、摘要与审计产物</span>':
            '<span class="lane-sub">四个模块为后续功能预留</span>\n        ${renderVocOverallStatus()}',
        '    const i = ORDER.indexOf(selectedStep);\n    selectStep(ORDER[(i + Number(b.dataset.nav) + ORDER.length) % ORDER.length]);':
            '    selectStep(neighboringStep(Number(b.dataset.nav)));',
        'if (e.key === "ArrowRight") { const i = ORDER.indexOf(selectedStep); selectStep(ORDER[(i+1)%ORDER.length]); }':
            'if (e.key === "ArrowRight") selectStep(neighboringStep(1));',
        'if (e.key === "ArrowLeft") { const i = ORDER.indexOf(selectedStep); selectStep(ORDER[(i-1+ORDER.length)%ORDER.length]); }':
            'if (e.key === "ArrowLeft") selectStep(neighboringStep(-1));',
    }
    for old, new in changes.items():
        source = replace_once(source, old, new)
    return source


def apply_layout(source: str) -> str:
    if 'id="snapshotToolbar"' in source:
        return source
    if '    <div class="hub-toolbar">' in source:
        source = replace_section(source, '    <div class="hub-toolbar">', '    <div id="hubContainer">', HUB_TOOLBAR)
    else:
        # Older minimal templates can still receive the task selector.
        if 'id="hubTaskFilter"' in source:
            return source
        anchor = '      <div class="filter-pills" style="margin-left:auto" id="hubMode">'
        return replace_once(source, anchor, TASK_FILTER + anchor)
    panel_buttons = {
        '亚马逊登录': 'amazon', '操作日志': 'audit', '运行控制': 'run', '选品标准': 'standards',
    }
    for label, panel in panel_buttons.items():
        source = replace_once(source, f'disabled title="请在现有工作台操作">{label}</button>',
                              f'data-panel="{panel}">{label}</button>')
    source = replace_once(source, '<span class="badge b-pend">只读</span>',
                          '<button type="button" class="btn btn-sm" data-panel="accounts">账号与权限</button>')
    source = replace_once(source, '<button type="button" disabled>快照预览 · 请在工作台管理任务</button>', '''
            <button type="button" data-panel="config">配置中心</button><button type="button" data-panel="logs">运行日志</button>
            <button type="button" data-panel="monitor">监控与告警</button><button type="button" data-panel="archive">归档与产物</button>
            <button type="button" data-panel="share">共享设置</button>'''.strip())
    source = replace_once(source, DATA_OPEN, WORKBENCH + DATA_OPEN)
    keydown = 'document.addEventListener("keydown", e => {\n'
    source = replace_once(source, keydown, keydown + '  if (document.querySelector("dialog[open]")) return;\n')
    return source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE)
    parser.add_argument('--output', type=Path, default=OUTPUT)
    parser.add_argument('--temporary-root', type=Path, default=TEMPORARY_ROOT, help='仅补充临时任务的工作流副本目录')
    args = parser.parse_args()
    if args.source.resolve() == args.output.resolve():
        parser.error('请把更新版写入独立路径，验证后再替换原文件')
    source = args.source.read_text(encoding='utf-8-sig')
    adapter = '\n'.join(Path(__file__).with_name(name).read_text(encoding='utf-8') for name in (
        'gemini_prototype_snapshot.js', 'gemini_prototype_flow.js', 'gemini_prototype_workspaces.js'))
    data = build(temporary_root=args.temporary_root)
    content = render(source, adapter, data)
    args.output.write_text(content, encoding='utf-8')
    print(f'{len(data["categories"])} categories, {len(data["errors"])} read errors: {args.output}')


if __name__ == '__main__':
    main()
