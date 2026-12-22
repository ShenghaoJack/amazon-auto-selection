// Workflow canvas: navigation, node feedback, and dependency tracing.
const TREE_EDGES = [
  [0,1],[1,2],[2,3],[3,4],
  [4,5],[5,6],[6,7],[7,8],[8,9],
  [9,10],[10,11],[10,12],[12,13],[11,14],[13,14],[14,15],
  [15,16],[16,17],[17,18],
  [18,19],[19,20.1],[20.1,20.2],[20.2,20.3],[20.3,20.4],[20.4,21]
];
const REF_EDGES = [[1,3],[0,9],[2,9],[4,9],[6,15],[7,15],[8,15],[10,14],[14,16],[14,19],[18,21]];
const flowStages = [
  {title: "榜单与商品初筛", caption: "双榜采集 → 详情解析 → 相关性过滤", color: "--s1", ids: [0,1,2,3],
    next: "主营商品进入挖词"},
  {title: "关键词与趋势评估", caption: "挖词、站内趋势和筛选结果汇入关键词报告", color: "--s2", ids: [4,5,6,7,8],
    next: "关键词确认后进入深度抓取"},
  {title: "深度抓取与选品判定", caption: "变体、流量来源和竞品数据汇入流量拆分与选品报告", color: "--s3",
    ids: [9,10,11,12,13,14,15], next: "审阅通过后进入属性标准化"},
  {title: "属性标准化与新老品分析", caption: "四维属性提取 → 标注与补全 → 标准化及细分类型重判 → 新老品四维分析", color: "--s4", ids: [16,17,18,19],
    next: "可选扩展：进入 VOC 评论深度洞察（部署仓）"},
  {title: "VOC 评论洞察模块", caption: "四个模块为后续功能预留", color: "--accent", ids: VOC_RESERVED_IDS,
    next: "交付 / VOC 完成后执行最终收尾"},
  {title: "归档、成本监控与最终体检", caption: "全产物完整性校验 · LLM Token 成本汇总 · 快照备份", color: "--dim", ids: [21]}
];
const flowMotion = () => !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
const flowStep = id => byId("lanes").querySelector(`.node[data-id="${id}"]`);
let flowObserver, flowHover = null, flowFocus = null, flowPin = null, flowLast = null, flowPointer = null;
let stopFlowLocate;

function flowToolbar() {
  const pending = activeCat.gates.find(gate => REVIEW_GATES[gate.kind]);
  const options = flowStages.map((stage, i) => `<option value="${i}">${String(i + 1).padStart(2, "0")} · ${stage.title}</option>`).join("");
  return `<div class="flow-toolbar">
    <label class="snapshot-sr" for="flowStageJump">跳转到阶段</label>
    <select id="flowStageJump" title="跳转到阶段"><option value="">跳转阶段</option>${options}</select>
    ${pending ? `<button type="button" class="btn btn-sm" data-flow-locate="${REVIEW_GATES[pending.kind].step}">定位待审阅</button>` : ""}
    <button type="button" class="btn btn-sm" id="flowPin" aria-pressed="false" title="选择步骤后可固定链路，也可按 P">固定链路</button>
    <span class="snapshot-sr" id="flowAnnouncement" role="status"></span></div>`;
}

function flowStageCards(stage, index) {
  if (index === 1) {
    return `<div class="tree-row">${[4,5].map(renderNodeCard).join("")}
      <div class="tree-branch">${[6,7].map(renderNodeCard).join("")}</div>${renderNodeCard(8)}</div>`;
  }
  if (index === 2) {
    return `<div class="tree-vertical">
      <div class="tree-subrow">${[9,10].map(renderNodeCard).join("")}</div>
      <div class="step-group"><div class="sg-head"><span>卖家精灵导出组</span><span class="sg-hint">3 步独立重跑与落盘 · 汇合至步骤 14</span></div>
        <div class="sg-branches"><div class="sg-lane">${renderNodeCard(11)}</div>
        <div class="sg-lane">${[12,13].map(renderNodeCard).join("")}</div></div></div>
      <div class="tree-subrow">${[14,15].map(renderNodeCard).join("")}</div></div>`;
  }
  return `<div class="${index === 5 ? "tree-subrow" : "tree-row"}">${stage.ids.map(renderNodeCard).join("")}</div>`;
}

function renderLanes() {
  const lanes = byId("lanes");
  flowObserver?.disconnect();
  stopFlowLocate?.();
  flowHover = flowFocus = flowPin = flowLast = null;
  flowPointer = null;
  const snapshotSteps = new Map(activeCat.steps.map(step => [step.number, step]));
  lanes.innerHTML = flowStages.map((stage, i) => {
    const steps = stage.ids.map(id => snapshotSteps.get(id)).filter(step => step && applicable(step));
    const done = steps.filter(complete).length;
    const progress = i === 4 ? renderVocOverallStatus() : `<span class="flow-stage-count">
      <i aria-hidden="true" style="--done:${steps.length ? done / steps.length : 0}"></i>${done}/${steps.length} 步</span>`;
    return `<section class="lane${i === 4 ? " flow-voc-lane" : ""}" id="flowStage${i}" style="--phase-color:var(${stage.color})">
      <div class="lane-head"><span class="lane-dot"></span><span class="lane-title">${String(i + 1).padStart(2, "0")} · ${stage.title}</span>
        ${i === 4 ? '<span class="voc-tag">部署仓</span>' : ""}<span class="lane-sub" title="${stage.caption}">${stage.caption}</span>
        ${progress}${i === 0 ? flowToolbar() : ""}</div>${flowStageCards(stage, i)}</section>${stage.next ?
      `<div class="stage-connector"><button type="button" data-flow-stage="${i + 1}" title="跳转到下一阶段">↓ ${stage.next}</button></div>` : ""}`;
  }).join("");
  bindWorkflow(lanes);
  if (typeof IntersectionObserver !== "undefined" && flowMotion()) {
    const observer = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        entry.target.classList.add("flow-reveal");
        observer.unobserve(entry.target);
      }
    }, {root: byId("canvasWrap"), threshold: 0.07});
    flowObserver = observer;
    lanes.querySelectorAll(".lane").forEach(lane => observer.observe(lane));
  }
  requestAnimationFrame(drawEdges);
}

function showWorkflow() {
  requestAnimationFrame(drawEdges);
}

function flowScrollTo(element) {
  const canvas = byId("canvasWrap");
  const item = element.getBoundingClientRect(), viewport = canvas.getBoundingClientRect();
  let left = canvas.scrollLeft;
  if (item.width > canvas.clientWidth || item.left < viewport.left) left += item.left - viewport.left - 14;
  else if (item.right > viewport.left + canvas.clientWidth) left += item.right - viewport.left - canvas.clientWidth + 14;
  canvas.scrollTo({left, top: canvas.scrollTop + item.top - viewport.top - 14,
    behavior: flowMotion() ? "smooth" : "instant"});
}

function jumpWorkflowStage(index) {
  const stage = byId(`flowStage${index}`);
  flowStep(flowStages[index].ids[0])?.focus({preventScroll: true});
  flowScrollTo(stage);
}

function locateReviewStep(id) {
  const node = flowStep(id);
  if (!node) return;
  stopFlowLocate?.();
  let observer, frame, timer;
  const clear = () => {
    observer?.disconnect();
    if (frame != null) cancelAnimationFrame(frame);
    clearTimeout(timer);
    node.classList.remove("flow-located");
    stopFlowLocate = undefined;
  };
  stopFlowLocate = clear;
  const showCue = () => {
    if (stopFlowLocate !== clear) return;
    observer?.disconnect();
    clearTimeout(timer);
    frame = requestAnimationFrame(() => {
      node.classList.add("flow-located");
      timer = setTimeout(clear, 1950);
    });
  };
  node.focus({preventScroll: true});
  if (flowMotion() && typeof IntersectionObserver !== "undefined") {
    observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.intersectionRatio >= 0.6)) showCue();
    }, {root: byId("canvasWrap"), threshold: 0.6});
    observer.observe(node);
    timer = setTimeout(clear, 2500);
  } else {
    showCue();
  }
  flowScrollTo(node);
  byId("flowAnnouncement").textContent = `已定位步骤 ${stepCode(STEPS[id])}，等待人工审阅`;
}

function pinWorkflow(id) {
  if (id == null) return;
  flowPin = flowPin === id ? null : id;
  syncFlowTrace();
  byId("flowAnnouncement").textContent = flowPin == null ? "已取消固定链路" : `已固定步骤 ${stepCode(STEPS[id])} 的链路`;
}

function bindWorkflow(lanes) {
  lanes.onpointermove = event => {
    if (event.pointerType === "touch") return;
    const {clientX, clientY} = event;
    if (flowPointer?.x === clientX && flowPointer.y === clientY) return;
    flowPointer = {x: clientX, y: clientY};
    const node = event.target.closest(".node");
    if (!node) return;
    const id = Number(node.dataset.id);
    if (id === flowLast) return;
    flowLast = id;
    syncFlowTrace();
  };
  lanes.querySelectorAll(".node").forEach(node => {
    const id = Number(node.dataset.id);
    node.onpointerenter = event => {
      if (event.pointerType === "touch") return;
      flowHover = id;
      syncFlowTrace();
    };
    node.onpointerleave = () => { flowHover = null; syncFlowTrace(); };
    node.onfocus = () => {
      lanes.querySelectorAll(".node[tabindex='0']").forEach(card => { card.tabIndex = -1; });
      node.tabIndex = 0;
      flowLast = flowFocus = id;
      syncFlowTrace();
    };
    node.onblur = () => { flowFocus = null; syncFlowTrace(); };
    node.onclick = () => selectStep(id);
    node.onkeydown = event => {
      if (detailOpen || document.querySelector("dialog[open]") || event.altKey || event.ctrlKey || event.metaKey) return;
      const key = event.key;
      if (key.toLowerCase() === "p") {
        event.preventDefault();
        return pinWorkflow(id);
      }
      if (key === "Escape" && flowPin != null) {
        event.preventDefault();
        return pinWorkflow(flowPin);
      }
      const index = ORDER.indexOf(id);
      const next = {ArrowLeft: index - 1, ArrowUp: index - 1, ArrowRight: index + 1, ArrowDown: index + 1,
        Home: 0, End: ORDER.length - 1}[key];
      if (next === undefined) return;
      event.preventDefault();
      flowStep(ORDER[Math.max(0, Math.min(ORDER.length - 1, next))])?.focus();
    };
  });
  const jump = lanes.querySelector("#flowStageJump"), pin = lanes.querySelector("#flowPin");
  if (jump) jump.onchange = () => {
    if (!jump.value) return;
    jumpWorkflowStage(Number(jump.value));
    jump.value = "";
  };
  lanes.querySelectorAll("[data-flow-stage]").forEach(button => {
    button.onclick = () => jumpWorkflowStage(Number(button.dataset.flowStage));
  });
  if (pin) {
    pin.disabled = true;
    pin.onclick = () => pinWorkflow(flowPin ?? flowLast);
  }
  const locate = lanes.querySelector("[data-flow-locate]");
  if (locate) locate.onclick = () => locateReviewStep(Number(locate.dataset.flowLocate));
}

function workflowLineage(id) {
  const walk = direction => {
    const seen = new Set([id]), pending = [id];
    while (pending.length) {
      const next = pending.pop();
      for (const related of STEPS[next]?.[direction] || []) {
        if (seen.has(related)) continue;
        seen.add(related);
        pending.push(related);
      }
    }
    return seen;
  };
  return {up: walk("up"), down: walk("down")};
}

function syncFlowTrace() {
  const id = flowPin ?? flowHover ?? flowFocus;
  const lineage = id == null ? null : workflowLineage(id);
  const lanes = byId("lanes");
  lanes.querySelectorAll(".node").forEach(node => {
    const n = Number(node.dataset.id), origin = n === id;
    const up = !!lineage?.up.has(n), down = !!lineage?.down.has(n);
    node.classList.toggle("flow-origin", origin);
    node.classList.toggle("flow-up", up && !origin);
    node.classList.toggle("flow-down", down && !origin);
    node.classList.toggle("flow-muted", !!lineage && !up && !down);
  });
  byId("edgeLayer").querySelectorAll("[data-from]").forEach(el => {
    const from = Number(el.dataset.from), to = Number(el.dataset.to);
    const ref = el.classList.contains("edge-ref");
    const relevant = !ref || id === from || id === to;
    const up = relevant && !!lineage?.up.has(from) && lineage.up.has(to);
    const down = relevant && !!lineage?.down.has(from) && lineage.down.has(to);
    el.classList.toggle("flow-up", up);
    el.classList.toggle("flow-down", down);
    el.classList.toggle("flow-muted", !!lineage && !up && !down);
    if (el.classList.contains("edge") || ref) {
      const marker = up ? "arr-up" : down ? "arr-down" : STEPS[to]?.status === "running" ? "arr-run" : "arr";
      el.setAttribute("marker-end", `url(#${marker})`);
    }
  });
  const pin = lanes.querySelector("#flowPin");
  if (pin) {
    pin.disabled = flowLast == null;
    pin.setAttribute("aria-pressed", String(flowPin != null));
    pin.textContent = flowPin != null ? `取消固定 ${stepCode(STEPS[flowPin])}` : flowLast != null ?
      `固定链路 ${stepCode(STEPS[flowLast])}` : "固定链路";
  }
}

function orthoPath(x1, y1, x2, y2, horizontal, turnAt) {
  const point = (x, y) => horizontal ? `${x},${y}` : `${y},${x}`;
  if (!horizontal) [x1, y1, x2, y2] = [y1, x1, y2, x2];
  if (Math.abs(y2 - y1) < 3) return `M${point(x1, y1)} L${point(x2, y2)}`;
  const mx = turnAt ?? (x1 + x2) / 2;
  const dirX = Math.sign(x2 - x1), dirY = Math.sign(y2 - y1);
  const radius = Math.min(10, Math.abs(y2 - y1) / 2, Math.abs(mx - x1), Math.abs(x2 - mx));
  return `M${point(x1, y1)} L${point(mx - dirX * radius, y1)}
    Q${point(mx, y1)} ${point(mx, y1 + dirY * radius)} L${point(mx, y2 - dirY * radius)}
    Q${point(mx, y2)} ${point(mx + dirX * radius, y2)} L${point(x2, y2)}`;
}

function flowLabelMask(canvas, rect) {
  const clearance = 3;
  const labels = canvas.querySelectorAll(".lane-head > *, .stage-connector > button, .sg-head > *");
  const cutouts = Array.from(labels, label => {
    const box = label.getBoundingClientRect();
    if (!box.width || !box.height) return "";
    return `<rect x="${box.left - rect.left - clearance}" y="${box.top - rect.top - clearance}"
      width="${box.width + 2 * clearance}" height="${box.height + 2 * clearance}" fill="black"/>`;
  }).join("");
  return `<mask id="flowLabelClearance" maskUnits="userSpaceOnUse" maskContentUnits="userSpaceOnUse" x="0" y="0"
      width="${canvas.scrollWidth}" height="${canvas.scrollHeight}" style="mask-type:luminance">
    <rect width="${canvas.scrollWidth}" height="${canvas.scrollHeight}" fill="white"/>${cutouts}</mask>`;
}

function drawEdges() {
  const svg = byId("edgeLayer"), canvas = byId("stageCanvas");
  if (!canvas.scrollWidth || byId("canvasWrap").classList.contains("receded")) return;
  const rect = canvas.getBoundingClientRect();
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("viewBox", `0 0 ${canvas.scrollWidth} ${canvas.scrollHeight}`);
  const markers = [["arr","--edge"], ["arr-run","--edge-flow"], ["arr-up","--flow-up"], ["arr-down","--flow-down"]];
  const defs = `<defs>${markers.map(([id, color]) => `<marker id="${id}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5.5" markerHeight="5.5" orient="auto">
    <path d="M1 1.5 L8.5 5 L1 8.5Z" fill="var(${color})"/></marker>`).join("")}${flowLabelMask(canvas, rect)}</defs>`;
  const laneTops = new Map([...canvas.querySelectorAll(".lane")].map(lane => [lane, lane.getBoundingClientRect().top]));
  const positions = new Map([...canvas.querySelectorAll(".node")].map(node =>
    [Number(node.dataset.id), {box: node.getBoundingClientRect(), lane: node.closest(".lane")}]));
  const draw = ([from, to], ref = false) => {
    const start = positions.get(from), end = positions.get(to);
    if (!start || !end) return "";
    const a = start.box, b = end.box;
    const crossesStages = start.lane !== end.lane;
    const horizontal = !ref && !crossesStages && b.left >= a.right - 8;
    const sx = (horizontal ? a.right : a.left + a.width / 2) - rect.left;
    const sy = (horizontal ? a.top + a.height / 2 : a.bottom) - rect.top;
    const ex = (horizontal ? b.left - 2 : b.left + b.width / 2) - rect.left;
    const ey = (horizontal ? b.top + b.height / 2 : b.top - 2) - rect.top;
    const mid = (sy + ey) / 2;
    const gutter = laneTops.get(end.lane) - rect.top - 4;
    const turn = crossesStages && sy < gutter && gutter < ey ? gutter : undefined;
    const d = ref ? `M${sx},${sy} C${sx},${mid} ${ex},${mid} ${ex},${ey}` : orthoPath(sx, sy, ex, ey, horizontal, turn);
    const attrs = `data-from="${from}" data-to="${to}" d="${d}"`;
    const running = STEPS[to]?.status === "running";
    return `<path class="${ref ? "edge-ref" : "edge"}" ${attrs} marker-end="url(#${running ? "arr-run" : "arr"})"/>${ref ? "" :
      `<path class="${running ? "edge-flow" : "edge-hi-flow"}" ${attrs}/><circle class="port-dot" data-from="${from}" data-to="${to}" cx="${sx}" cy="${sy}" r="2.3"/>`}`;
  };
  svg.innerHTML = `${defs}<g mask="url(#flowLabelClearance)">${TREE_EDGES.map(link => draw(link)).join("")}
    ${REF_EDGES.map(link => draw(link, true)).join("")}</g>`;
  syncFlowTrace();
}
