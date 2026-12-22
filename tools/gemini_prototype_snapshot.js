// Data adapter for the original Pipeline Console prototype.
const SNAPSHOT = JSON.parse(document.getElementById("pipelineSnapshotData").textContent);
const byId = id => document.getElementById(id);
const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
})[ch]);
const phaseSteps = [[0,1,2,3], [4,5,6,7,8], [9,10,11,12,13,14,15], [16,17,18,19,20,21]];
const phaseLabels = ["榜单与初筛", "关键词与趋势", "深度抓取与选品", "标准化、新老品分析、VOC 与体检"];
const categoryStates = {
  running: ["运行中", "b-run", "var(--s1)"],
  gate: ["待人工处理", "b-gate", "var(--s3)"],
  done: ["已完成", "b-done", "var(--s4)"],
  failed: ["中断 / 失败", "b-bad", "var(--bad)"],
  pending: ["待续跑", "b-pend", "var(--pend)"]
};
const stepStates = {
  DONE: ["已完成", "b-done"], SKIP: ["已跳过", "b-pend"], RUNNING: ["运行中", "b-run"],
  PENDING: ["未开始", "b-pend"], FAILED: ["失败", "b-bad"], INTERRUPTED: ["已中断", "b-bad"],
  UNKNOWN: ["状态待核实", "b-gate"], NOT_APPLICABLE: ["不适用", "b-pend"],
  RESERVED: ["预留", "b-pend"]
};
const VOC_RESERVED = [
  {id: 20.1, code: "20A", title: "评论数据采集", hint: "采集范围与样本", description: "预留评论来源、采集覆盖和样本质检的查看入口。"},
  {id: 20.2, code: "20B", title: "痛点与卖点聚类", hint: "分类与证据", description: "预留按使用场景查看评论痛点、卖点聚类及代表性证据的入口。"},
  {id: 20.3, code: "20C", title: "竞品口碑对比", hint: "竞品口碑矩阵", description: "预留按品牌或 ASIN 比较竞品评价、配置与现有解法的入口。"},
  {id: 20.4, code: "20D", title: "VOC 洞察报告", hint: "洞察与方案", description: "预留汇总消费者需求、机会和改进方案的报告入口。"}
];
const VOC_RESERVED_IDS = VOC_RESERVED.map(module => module.id);
const REVIEW_GATES = {
  keywords: {step: 8, label: "关键词", panel: "keywords"},
  market_report: {step: 15, label: "选品评估", panel: "reports"},
  attributes: {step: 16, label: "属性集", panel: "attributes"},
  standardization: {step: 18, label: "标准化交付", panel: "standardize"}
};
const REVIEW_STATES = {
  confirmed: ["已确认", "ok"], passed: ["已续跑", "ok"], pending: ["待处理", "wait"],
  rejected: ["已否决", "rejected"], not_ready: ["未到达", ""], unverified: ["待核验", ""]
};
const taskTypes = {all: "全部任务", long: "长期任务", recent: "临时任务"};
const complete = step => step.status === "DONE" || step.status === "SKIP";
const applicable = step => step.status !== "NOT_APPLICABLE";
const formatNumber = value => value == null ? "—" : value.toLocaleString("zh-CN");
const sourceName = category => category.source === "reference" ? "D 盘副本" : "部署仓";
const progressText = category => `${category.steps.filter(complete).length}/${category.steps.filter(applicable).length}`;

function formatDuration(seconds) {
  if (seconds == null) return "—";
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  return `${Math.floor(seconds / 3600)}h ${Math.floor(seconds % 3600 / 60)}m`;
}

function categoryGroup(category) {
  if (category.active) return "running";
  if (category.gates.some(gate => gate.kind !== "error")) return "gate";
  if (category.steps.some(step => ["FAILED", "INTERRUPTED", "UNKNOWN"].includes(step.status))) return "failed";
  return category.steps.filter(applicable).every(complete) ? "done" : "pending";
}

const CATEGORIES = SNAPSHOT.categories.map(category => ({...category, group: categoryGroup(category)}));
const ORDER = CATEGORIES[0]?.steps.flatMap(step => step.number === 20 ? VOC_RESERVED_IDS : [step.number]) || [];
let activeCat = CATEGORIES[0], hubFilter = "all", hubMode = "card", taskFilter = "all";
let selectedStep = 15, activeTab = "preview", activeFileIdx = 0, STEPS = {};

function drawLiveChart() {
  const stat = byId("snapshotProgress");
  if (!stat) return;
  stat.innerHTML = phaseSteps.map((phase, index) => {
    const steps = CATEGORIES.flatMap(category => phase.map(n => category.steps[n])).filter(applicable);
    const done = steps.filter(complete).length, total = steps.length;
    const percent = total ? Math.round(done * 100 / total) : 0;
    return `<div class="gauge-row"><span>${phaseLabels[index]}</span>
      <div class="gauge-track"><div class="gauge-fill" style="width:${percent}%;background:var(--s${index + 1})"></div></div>
      <span>${done}/${total} 步</span></div>`;
  }).join("");
}

function setHubFilter(value) {
  hubFilter = value;
  document.querySelectorAll("#hubFilter [data-f], #kpiGrid [data-kpi]").forEach(el => {
    const selected = (el.dataset.f || el.dataset.kpi) === value;
    el.classList.toggle("on", selected);
    if (el.tagName === "BUTTON") el.setAttribute("aria-pressed", String(selected));
  });
  byId("donutLegend").querySelectorAll("button").forEach(el => el.setAttribute("aria-pressed", String(el.dataset.f === value)));
  renderHub({animate: true});
}

function renderTaskFilters() {
  byId("hubTaskFilter").querySelectorAll("[data-task-type]").forEach(button => {
    const type = button.dataset.taskType;
    const count = type === "all" ? CATEGORIES.length : CATEGORIES.filter(category => category.task_type === type).length;
    button.textContent = `${taskTypes[type]} (${count})`;
    button.classList.toggle("on", taskFilter === type);
    button.setAttribute("aria-pressed", String(taskFilter === type));
    button.onclick = () => {
      taskFilter = type;
      renderTaskFilters();
      renderHub({animate: true});
    };
  });
}

function renderDonut() {
  const radius = 46, circumference = 2 * Math.PI * radius;
  let offset = 0;
  const rows = Object.entries(categoryStates).map(([key, [label, , color]]) => ({
    key, label, color, count: CATEGORIES.filter(category => category.group === key).length
  }));
  const arcs = [];
  for (const {key, color, count} of rows) {
    if (!count) continue;
    const length = count / CATEGORIES.length * circumference;
    arcs.push(`<circle class="donut-seg" cx="60" cy="60" r="${radius}" stroke="${color}"
      stroke-dasharray="${Math.max(0, length - 2)} ${circumference}" stroke-dashoffset="${-offset}" data-f="${key}"/>`);
    offset += length;
  }
  byId("donutSvg").innerHTML = `<circle cx="60" cy="60" r="${radius}" fill="none" stroke="var(--pill-bg)" stroke-width="14"/>${arcs.join("")}`;
  byId("donutLegend").innerHTML = rows.map(({key, label, count, color}) => {
    const percent = CATEGORIES.length ? Math.round(count * 100 / CATEGORIES.length) : 0;
    return `<button type="button" class="leg-item" data-f="${key}" aria-pressed="false"><span class="leg-dot" style="background:${color}"></span>
      <span>${label}</span><span class="leg-bar"><i style="width:${percent}%;background:${color}"></i></span>
      <span class="leg-val">${count}</span></button>`;
  }).join("");
  document.querySelectorAll("#donutSvg [data-f], #donutLegend [data-f]").forEach(el => {
    el.onclick = () => setHubFilter(hubFilter === el.dataset.f ? "all" : el.dataset.f);
  });
  document.querySelectorAll("#kpiGrid [data-kpi]").forEach(el => {
    el.querySelector(".cnt").textContent = rows.find(row => row.key === el.dataset.kpi).count;
  });
}

function costLabel(cost) {
  if (cost?.amount == null) return "—";
  return `${cost.amount.toFixed(4)} 元${cost.unpriced_calls || cost.no_usage_calls ? " · 部分" : ""}`;
}

function costHint(cost) {
  if (!cost) return "暂无 LLM 用量账本";
  if (cost.amount == null) return "现有用量无法估算费用";
  const missing = [];
  if (cost.unpriced_calls) missing.push(`${cost.unpriced_calls} 次未定价`);
  if (cost.no_usage_calls) missing.push(`${cost.no_usage_calls} 次未返回用量`);
  return ["累计 LLM 预估费用，含历史运行与重跑", ...missing].join(" · ");
}

function timeCell(value) {
  return value ? `<time datetime="${esc(value.replace(" ", "T"))}+08:00">${esc(value)}</time>` : "—";
}

function taskTree(categories) {
  const groups = Map.groupBy(categories, category => category.name || category.id);
  return [...groups].map(([name, tasks]) => `<details><summary>${esc(name)} <span class="badge b-pend">${tasks.length} 项</span></summary>
    ${[...Map.groupBy(tasks, category => category.market || category.site || "站点未记录")].map(([market, items]) => `<details>
      <summary>${esc(market)}</summary>${items.map(category => `<div class="snapshot-tree-row"><strong>${esc(category.month || "年月未记录")}
        · ${esc(taskTypes[category.task_type])}</strong><span>${esc(categoryStates[category.group][0])} · ${progressText(category)}</span>
        <span>创建人 ${esc(category.creator || "未记录")}</span><button type="button" class="btn btn-sm" data-cat="${esc(category.id)}">运行台</button></div>`).join("")}</details>`).join("")}</details>`).join("");
}

function renderHub({animate = false} = {}) {
  const query = byId("hubSearch").value.trim().toLowerCase();
  const list = CATEGORIES.filter(category => (hubFilter === "all" || category.group === hubFilter) &&
    (taskFilter === "all" || category.task_type === taskFilter) &&
    [category.id, category.name, category.site, category.market, category.month, category.creator]
      .join(" ").toLowerCase().includes(query));
  const box = byId("hubContainer");
  byId("hubResults").textContent = `显示 ${list.length} / ${CATEGORIES.length} 项`;
  byId("hubClear").hidden = !query && hubFilter === "all" && taskFilter === "all";
  if (!list.length) {
    box.innerHTML = '<div class="snapshot-empty"><strong>没有符合条件的类目</strong><p>调整搜索词或清除筛选查看其他任务。</p></div>';
    return;
  }
  const rows = list.map(category => {
    const [label, badge] = categoryStates[category.group];
    const site = esc(category.market || category.site || "—");
    const id = esc(category.id);
    const name = esc(category.name || category.id);
    const month = category.month ? `<time class="snapshot-task-month" datetime="${esc(category.month)}">${esc(category.month)}</time>` : "";
    const identity = `<span class="snapshot-task-title"><span class="snapshot-task-name" title="${name}">${name}</span>${month}</span>`;
    const temporary = category.task_type === "recent";
    const taskType = `<span class="badge snapshot-task-type ${temporary ? "is-recent" : ""}"
      title="${temporary ? "最近 30 天" : "固定月份"}">${taskTypes[category.task_type]}</span>`;
    const creator = esc(category.creator || "未记录");
    const created = timeCell(category.created_at), lastRun = timeCell(category.run_time);
    const estimatedCost = `<span class="snapshot-cost" title="${esc(costHint(category.cost))}">${costLabel(category.cost)}</span>`;
    const done = progressText(category);
    const duration = formatDuration(category.duration);
    const keywords = formatNumber(category.keywords), variants = formatNumber(category.variants);
    const status = `<span class="badge ${badge}">${label}</span>`;
    const run = `<button type="button" class="btn btn-sm btn-primary" data-cat="${id}">运行台 →</button>`;
    const reports = `<button type="button" class="btn btn-sm" data-context="${id}" data-panel="reports">报告</button>`;
    if (hubMode === "table") {
      return `<tr><td title="${id}">${identity}</td><td>${site}</td><td>${taskType}</td><td>${creator}</td>
        <td>${created}</td><td>${lastRun}</td><td>${estimatedCost}</td><td>${sourceName(category)}</td><td>${status}</td><td>${done}</td><td>${keywords}</td><td>${variants}</td><td>${duration}</td><td><div class="wp-actions">${reports}${run}</div></td></tr>`;
    }
    const progress = phaseSteps.map((phase, i) => {
      const steps = phase.map(n => category.steps[n]).filter(applicable);
      const percent = steps.length ? steps.filter(complete).length * 100 / steps.length : 0;
      return `<span><i style="width:${percent}%;background:var(--s${i + 1})"></i></span>`;
    }).join("");
    const source = category.source === "reference" ? `<span>${sourceName(category)}</span>` : "";
    return `<article class="cat-card snapshot-card" data-card="${id}">
      <div class="snapshot-card-top"><span class="site-tag">${site}</span>${taskType}${status}</div>
      <h2 class="snapshot-card-heading">${identity}</h2>
      <div class="seg-bar" title="四阶段完成进度">${progress}</div>
      <div class="cc-metrics"><div><span>步骤</span>${done}</div><div><span>已用关键词</span>${keywords}</div>
      <div><span>变体</span>${variants}</div><div><span>累计耗时</span>${duration}</div></div>
      <dl class="snapshot-card-meta"><div><dt>创建时间</dt><dd>${created}</dd></div>
        <div><dt>最近运行</dt><dd>${lastRun}</dd></div><div><dt>LLM 预估费用</dt><dd>${estimatedCost}</dd></div></dl>
      <div class="cc-foot snapshot-task-footer"><div class="snapshot-task-meta"><span>创建人 <b>${creator}</b></span>${source}</div>
        <div class="snapshot-task-actions">${reports}${run}</div></div></article>`;
  }).join("");
  const motion = animate ? "snapshot-results-in" : "";
  box.innerHTML = hubMode === "tree" ? `<div class="snapshot-tree ${motion}">${taskTree(list)}</div>` : hubMode === "table"
    ? `<div class="snapshot-table-wrap ${motion}"><table class="hub-tbl"><thead><tr><th>类目 · 年月</th><th>站点</th><th>任务类型</th>
       <th>创建人</th><th>创建时间</th><th>最近运行</th><th>LLM 预估费用</th><th>来源</th><th>状态</th><th>完成步骤</th><th>已用关键词</th><th>变体</th><th>累计耗时</th><th>操作</th></tr></thead><tbody>${rows}</tbody></table></div>`
    : `<div class="cat-grid ${motion}">${rows}</div>`;
  box.querySelectorAll("[data-card]").forEach(card => { card.onclick = event => {
    if (!event.target.closest("button, a")) openCat(card.dataset.card);
  }; });
  box.querySelectorAll("[data-cat]").forEach(button => {
    button.onclick = event => {
      event.stopPropagation();
      openCat(button.dataset.cat);
    };
  });
}

function hydrateCategory(category) {
  const links = [...TREE_EDGES, ...REF_EDGES];
  const parents = n => links.filter(([, to]) => to === n).map(([from]) => from);
  const children = n => links.filter(([from]) => from === n).map(([, to]) => to);
  const gates = new Map(category.gates.map(gate => [REVIEW_GATES[gate.kind]?.step, gate]));
  STEPS = Object.fromEntries(category.steps.map(step => {
    const n = step.number;
    return [n, {...step, n, title: step.name, name: esc(step.name), rawStatus: step.status,
      status: step.status.toLowerCase(), dur: formatDuration(step.duration), gate: gates.get(n), deployOnly: n === 19 || n === 20,
      up: n === 20 ? [19] : parents(n), down: n === 20 ? [21] : children(n)}];
  }));
  if (!STEPS[20]) return;
  const reservedStatus = STEPS[20].rawStatus === "NOT_APPLICABLE" ? "NOT_APPLICABLE" : "RESERVED";
  for (const module of VOC_RESERVED) {
    STEPS[module.id] = {...module, n: module.id, name: esc(module.title), rawStatus: reservedStatus,
      status: reservedStatus.toLowerCase(), dur: "—", files: [], deployOnly: true, vocReserved: true,
      up: parents(module.id), down: children(module.id)};
  }
}

function openCat(id) {
  const category = CATEGORIES.find(item => item.id === id);
  if (!category) return;
  const changed = category !== activeCat;
  closeDetail();
  activeCat = category;
  hydrateCategory(category);
  renderLanes();
  switchView("run");
  if (changed) byId("canvasWrap").scrollTop = 0;
}

function renderGateConsole(category) {
  const blocker = category.gates.find(gate => REVIEW_GATES[gate.kind]);
  const reviews = Object.entries(REVIEW_GATES).map(([kind, gate]) => ({
    ...gate, state: blocker?.kind === kind ? "pending" : category.reviews?.[kind] || "unverified"
  }));
  const passed = reviews.filter(gate => ["confirmed", "passed"].includes(gate.state)).length;
  let message = "当前没有待处理闸门";
  if (blocker) message = blocker.message;
  else if (reviews.some(gate => gate.state === "rejected")) message = "步骤 15 已否决";
  else if (passed === reviews.length) message = "4 道人工闸门均已处理";
  else if (reviews.some(gate => gate.state === "unverified")) message = "部分闸门状态待核验";
  else if (reviews.some(gate => gate.state === "pending")) message = "查看各闸门的审阅记录";

  const target = REVIEW_GATES[blocker?.kind] || REVIEW_GATES.market_report;
  const action = blocker ? `立即审阅 STEP ${String(target.step).padStart(2, "0")} →` : "查看选品评估 →";
  const pills = reviews.map(gate => {
    const [status, style] = REVIEW_STATES[gate.state] || REVIEW_STATES.unverified;
    return `<button type="button" class="gb-pill ${style}" data-gjump="${gate.step}">
      <span>${String(gate.step).padStart(2, "0")} ${gate.label}</span><span class="gb-state">${status}</span></button>`;
  }).join("");
  const banner = byId("gateActionBar");
  banner.innerHTML = `<div class="gb-summary">
      <strong>人工闸门控制台</strong><span>${esc(message)}</span></div>
    <div class="gb-pills" role="group" aria-label="人工闸门步骤">${pills}</div>
    <button type="button" class="btn btn-primary btn-sm gb-action" data-panel="${target.panel}" aria-haspopup="dialog">${action}</button>`;
  banner.querySelectorAll("[data-gjump]").forEach(button => {
    button.onclick = () => selectStep(Number(button.dataset.gjump));
  });
}

function syncRunHeader() {
  if (!activeCat) return;
  byId("runCatSel").innerHTML = CATEGORIES.map(category =>
    `<option value="${esc(category.id)}" ${category === activeCat ? "selected" : ""}>${esc(category.id)}</option>`).join("");
  const mode = activeCat.dry ? "离线运行" : "真实运行";
  const market = activeCat.market || activeCat.site || "站点未知";
  byId("envSummary").textContent = `${market} · ${mode}`;
  byId("envPop").innerHTML = `<b>类目配置摘要</b><br>站点：${esc(activeCat.site || "—")}<br>趋势月：${esc(activeCat.trend || "—")}<br>数据来源：${sourceName(activeCat)}<br>归档：${esc(activeCat.snapshot || "暂无")}`;
  renderGateConsole(activeCat);
}

function getGateBadge(step, review = Boolean(step.gate)) {
  const [text, css] = review ? ["待人工处理", "b-gate"] : (stepStates[step.rawStatus] || stepStates.UNKNOWN);
  return {bCls: css, bTxt: text};
}

function stepCode(step) { return step.code || String(step.n).padStart(2, "0"); }

function neighboringStep(direction) {
  if (selectedStep === 20) return direction < 0 ? 19 : VOC_RESERVED_IDS[0];
  return ORDER[(ORDER.indexOf(selectedStep) + direction + ORDER.length) % ORDER.length];
}

function renderVocOverallStatus() {
  const step = STEPS[20];
  if (!step) return "";
  const {bCls, bTxt} = getGateBadge(step);
  return `<span class="badge ${bCls}">步骤 20 整体：${bTxt}</span>`;
}

function renderNodeCard(id) {
  const step = STEPS[id];
  const review = Boolean(step.gate) && !["RUNNING", "FAILED", "INTERRUPTED"].includes(step.rawStatus);
  const {bCls, bTxt} = getGateBadge(step, review);
  const count = step.files.length === 40 ? "至少 40" : step.files.length;
  const summary = step.vocReserved ? step.hint : `${count} 个归档文件`;
  const vocTag = step.vocReserved ? ' <span class="voc-tag">VOC</span>' : "";
  return `<button type="button" class="node ${step.status === "running" ? "running" : ""} ${review ? "gate-wait" : ""} ${id === selectedStep ? "selected" : ""}"
    data-id="${id}" data-flow-status="${review ? "review" : esc(step.status)}" tabindex="${id === ORDER[0] ? 0 : -1}"
    aria-label="步骤 ${stepCode(step)}，${step.name}，${bTxt}">
    <span class="n-top"><span class="n-id">STEP ${stepCode(step)}</span><span class="badge ${bCls}">${bTxt}</span></span>
    <span class="n-name" title="${step.name}">${step.name}${vocTag}</span>
    <span class="n-pill"><span>${summary}</span><span class="dur">${step.dur}</span></span></button>`;
}

function formatPreview(value) {
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

function renderSnapshotPreview(file) {
  const preview = file.preview;
  if (!preview) return `<p class="snapshot-empty">原文件 ${formatNumber(file.size)} 字节。可在现有工作台下载。</p>`;
  if (preview.kind === "jsonl") {
    if (!preview.records.length) return '<p class="snapshot-empty">该文件没有记录</p>';
    return `<p class="snapshot-caption">JSONL 可读预览 · 最多 5 条记录</p>` + preview.records.map((record, index) => {
      const fields = record && typeof record === "object" && !Array.isArray(record) ? Object.entries(record) : [["内容", record]];
      return `<article class="snapshot-record"><strong>第 ${index + 1} 条</strong>
        <dl>${fields.map(([name, value]) => `<dt>${esc(name)}</dt><dd>${esc(formatPreview(value))}</dd>`).join("")}</dl>
        <details><summary>查看 JSON</summary><pre class="json-box">${esc(formatPreview(record))}</pre></details></article>`;
    }).join("");
  }
  if (preview.kind === "table") {
    return '<p class="snapshot-caption">CSV 预览 · 最多前 9 行</p>' +
      `<div class="snapshot-table-wrap"><table class="pv"><tbody>${preview.rows.map(row =>
        `<tr>${row.map(cell => `<td>${esc(cell)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }
  return `<pre class="json-box">${esc(preview.text)}</pre>`;
}

function stepDetailBody(step) {
  if (step.vocReserved) {
    if (step.rawStatus === "NOT_APPLICABLE") return `<p class="snapshot-empty">${esc(STEPS[20].reason)}</p>`;
    const detail = activeTab === "logs" ? "此预留模块暂无独立运行记录。" : step.description;
    return `<div class="wp-section"><h3>${esc(step.title)}</h3><p>${esc(detail)}</p>
      <div class="wp-actions">${renderVocOverallStatus()}<button class="btn btn-sm" type="button" data-panel="voc">查看步骤 20 现有产物</button></div></div>`;
  }
  if (step.rawStatus === "NOT_APPLICABLE") return `<p class="snapshot-empty">${esc(step.reason)}</p>`;
  if (activeTab === "logs") return `<p class="snapshot-caption">步骤状态记录</p><pre class="json-box">${esc(step.reason || "该步骤没有附加状态记录。")}</pre>`;
  if (activeTab === "meta") {
    return `<p>${esc(step.description)}</p><dl class="snapshot-record snapshot-meta">
      <dt>开始</dt><dd>${esc(step.start || "—")}</dd><dt>结束</dt><dd>${esc(step.end || "—")}</dd>
      <dt>归档</dt><dd>${esc(activeCat.snapshot || "暂无")}</dd></dl>`;
  }
  const file = step.files[activeFileIdx];
  const panel = {8: "keywords", 15: "reports", 16: "attributes", 18: "standardize", 20: "voc", 21: "monitor"}[step.n];
  const shortcut = panel ? `<p class="snapshot-caption"><button class="btn btn-sm" type="button" data-panel="${panel}">打开${workspaceNames[panel]}</button></p>` : "";
  const gate = shortcut + (step.gate ? `<p class="snapshot-caption">${esc(step.gate.message)}</p>` : "");
  if (!file) return gate + '<p class="snapshot-empty">当前快照暂无该步骤产物</p>';
  const buttons = step.files.map((item, index) => `<button type="button" class="file-pill ${index === activeFileIdx ? "on" : ""}"
    data-fidx="${index}" title="${esc(item.name)}">${esc(item.name.split("/").at(-1))}</button>`).join("");
  return `${gate}<div class="snapshot-step-artifacts">
    <section><h3>步骤产物 <span>${step.files.length}</span></h3><div class="file-bar">${buttons}</div></section>
    <section><h3>${esc(file.name.split("/").at(-1))}</h3><p class="snapshot-caption">${formatNumber(file.size)} 字节</p>
      ${renderSnapshotPreview(file)}</section></div>`;
}

function initializeSnapshot() {
  if (!getComputedStyle(document.documentElement).getPropertyValue("--pipeline-snapshot-styles").trim()) return;
  byId("snapshotTimestamp").textContent = SNAPSHOT.generated;
  byId("allCategories").textContent = `全部 (${CATEGORIES.length})`;
  byId("donutCategoryCount").textContent = CATEGORIES.length;
  drawLiveChart();
  renderDonut();
  renderTaskFilters();
  initializeWorkspaces();
  byId("hubClear").onclick = () => {
    byId("hubSearch").value = "";
    taskFilter = "all";
    renderTaskFilters();
    setHubFilter("all");
    if (typeof byId("hubSearch").focus === "function") byId("hubSearch").focus();
  };
  byId("hubMode").querySelectorAll("[data-m]").forEach(button => {
    button.onclick = () => {
      hubMode = button.dataset.m;
      byId("hubMode").querySelectorAll("[data-m]").forEach(item => {
        item.classList.toggle("on", item === button);
        item.setAttribute("aria-pressed", String(item === button));
      });
      renderHub({animate: true});
    };
  });
  renderHub();
  if (activeCat) {
    hydrateCategory(activeCat);
    renderLanes();
    syncRunHeader();
  } else {
    byId("navRun").disabled = true;
  }
  byId("snapshotFallback").hidden = true;
  byId("viewHub").hidden = false;
}
