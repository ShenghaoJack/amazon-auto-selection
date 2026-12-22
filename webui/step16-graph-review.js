/* Step 16 属性层级与关联审核面板（面向业务人员的白话交互版） */
(function () {
  "use strict";

  const DIMS = ["结构与规格", "核心功能", "技术方案", "材料材质"];
  const SHAPE_CN = {
    single_enum: "单选",
    multi_enum: "多选",
    numeric: "数值",
    bool: "是否",
    raw_size: "尺寸",
    free_text: "文本",
  };

  let state = {
    open: false,
    file: null,
    cat: "",
    revision: 0,
    status: "pending_confirm",
    hasGraph: false,
    attrs: [],
    graph: {},
    strongGates: [],
    gateStats: {},
    eligibleParents: [],
    selectedName: null,
    search: "",
    collapsed: {},
    busy: false,
  };

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function notify(msg, type) {
    if (typeof window.toast === "function") window.toast(msg, type || "ok");
    else console.log("[Step16GraphReview]", type || "info", msg);
  }

  async function reqJson(url, opts) {
    if (typeof window.api === "function") return await window.api(url, opts);
    const res = await fetch(url, {
      method: (opts && opts.method) || "GET",
      headers: { "Content-Type": "application/json" },
      body: opts && opts.body ? JSON.stringify(opts.body) : undefined,
    });
    const d = await res.json();
    if (!res.ok || d.ok === false) throw new Error(d.error || "请求失败");
    return d;
  }

  function mountEl() {
    return document.getElementById("step16GraphReviewMount");
  }

  function toggleBtnEl() {
    return document.getElementById("btnStep16GraphToggle");
  }

  function updateToggleButton() {
    const btn = toggleBtnEl();
    if (!btn) return;
    if (!state.hasGraph) {
      btn.style.display = "none";
      return;
    }
    btn.style.display = "";
    const pending = ((state.graph && state.graph.review_todos) || []).filter((t) => t.status !== "resolved").length;
    const gCnt = (state.strongGates || []).length;
    const badge = pending > 0 ? ` (${pending}项待处理)` : (gCnt > 0 ? ` (${gCnt}条)` : "");
    btn.textContent = (state.open ? "收起强依赖图谱" : "🌳 强依赖图谱") + badge;
  }

  async function refresh(file, autoOpenIfPending) {
    state.file = file || (typeof window.selFile !== "undefined" ? window.selFile : null);
    if (!state.file) return;
    try {
      const d = await reqJson("/api/step16/graph?file=" + encodeURIComponent(state.file));
      state.hasGraph = !!d.has_graph;
      state.cat = d.cat || "";
      state.revision = d.revision || 0;
      state.status = d.status || "pending_confirm";
      state.attrs = Array.isArray(d.attributes) ? d.attributes : [];
      state.graph = d.graph || {};
      state.strongGates = Array.isArray(d.strong_gates) ? d.strong_gates : ((state.graph && state.graph.gates) || []);
      state.gateStats = d.gate_stats || {};
      state.eligibleParents = Array.isArray(d.eligible_parents) ? d.eligible_parents : [];
      if (!state.selectedName && state.attrs.length) {
        state.selectedName = state.attrs[0].name;
      } else if (state.selectedName && !state.attrs.some((a) => a.name === state.selectedName)) {
        state.selectedName = state.attrs.length ? state.attrs[0].name : null;
      }
      if (autoOpenIfPending && state.hasGraph && state.status !== "confirmed") {
        state.open = true;
      }
      updateToggleButton();
      render();
    } catch (e) {
      state.hasGraph = false;
      updateToggleButton();
    }
  }

  async function applyActions(actions, confirmSpec, okMsg) {
    if (state.busy) return;
    state.busy = true;
    render();
    try {
      const d = await reqJson("/api/step16/graph/apply", {
        method: "POST",
        body: {
          file: state.file,
          expected_revision: state.revision,
          actions: actions || [],
          confirm: !!confirmSpec,
        },
      });
      state.revision = d.revision || state.revision;
      state.status = d.status || state.status;
      state.attrs = Array.isArray(d.attributes) ? d.attributes : state.attrs;
      state.graph = d.graph || state.graph;
      state.strongGates = Array.isArray(d.strong_gates) ? d.strong_gates : ((state.graph && state.graph.gates) || []);
      state.gateStats = d.gate_stats || {};
      if (Array.isArray(d.eligible_parents)) state.eligibleParents = d.eligible_parents;
      notify(okMsg || "已保存修改", "ok");
      if (typeof window.loadAttrSpec === "function") {
        try { await window.loadAttrSpec(); } catch (_) {}
      }
    } catch (e) {
      notify("操作失败: " + e.message, "err");
    } finally {
      state.busy = false;
      updateToggleButton();
      render();
    }
  }

  function renderTreeLeft() {
    const attrs = state.attrs || [];
    const gates = state.strongGates || [];
    const kw = (state.search || "").trim().toLowerCase();

    const childrenByParent = {};
    const gatedChildSet = new Set();
    gates.forEach((g) => {
      if (!g.parent || !g.child) return;
      (childrenByParent[g.parent] = childrenByParent[g.parent] || []).push(g);
      gatedChildSet.add(g.child);
    });
    const byName = {};
    attrs.forEach((a) => { byName[a.name] = a; });

    function matchesSearch(a) {
      if (!kw) return true;
      if ((a.name || "").toLowerCase().includes(kw)) return true;
      if ((a.dim || "").toLowerCase().includes(kw)) return true;
      if ((a.hint || "").toLowerCase().includes(kw)) return true;
      const kids = childrenByParent[a.name] || [];
      return kids.some((kg) => byName[kg.child] && matchesSearch(byName[kg.child]));
    }

    function countSubtree(name, depth) {
      if (depth >= 2) return 0;
      const kids = childrenByParent[name] || [];
      let n = 0;
      kids.forEach((kg) => {
        if (byName[kg.child]) {
          n += 1 + countSubtree(kg.child, depth + 1);
        }
      });
      return n;
    }

    function renderNode(a, depth, gateInfo, rootDim) {
      if (!matchesSearch(a)) return "";
      const sel = a.name === state.selectedName;
      const cov = a.full_cov != null ? Math.round(Number(a.full_cov) * 100) + "%" : "";
      const shape = SHAPE_CN[a.shape] || a.shape || "";
      const unit = a.unit ? `·${a.unit}` : "";
      const kids = depth < 2 ? (childrenByParent[a.name] || []).filter((kg) => byName[kg.child]) : [];
      const hasKids = kids.length > 0;
      const isCollapsed = !!state.collapsed[a.name] && !kw;

      const dimCrossTag = depth > 0 && a.dim && a.dim !== rootDim
        ? `<span style="font-size:10px;padding:1px 5px;border-radius:4px;background:rgba(16,185,129,.15);color:#10b981" title="该子属性归属于「${esc(a.dim)}」维度">${esc(a.dim)}</span>`
        : "";
      const tierBadge = a.tier && a.tier !== "core"
        ? `<span style="font-size:10px;padding:1px 5px;border-radius:4px;background:rgba(245,158,11,.18);color:#d97706" title="仅部分商品具备的差异化卖点属性">差异化</span>`
        : "";
      const aliasCnt = (a.aliases || []).length;
      const aliasBadge = aliasCnt
        ? `<span style="font-size:10px;padding:1px 5px;border-radius:4px;background:rgba(122,162,255,.15);color:#7aa2ff" title="已自动合并 ${aliasCnt} 个同义写法：${esc((a.aliases || []).join("、"))}">+${aliasCnt}同义</span>`
        : "";

      const whenList = (gateInfo && gateInfo.when_in) ? gateInfo.when_in.slice(0, 3).join(" / ") : "";
      const gateTag = gateInfo
        ? `<div style="margin-top:2px;font-size:11px;color:var(--dim)">↳ 仅当「${esc(gateInfo.parent)}」为 <b>${esc(whenList || "特定值")}</b> 时才标注</div>`
        : "";

      const toggleIcon = hasKids
        ? `<span class="s16g-fold" data-fold="${esc(a.name)}" title="${isCollapsed ? "展开子属性" : "收起子属性"}"
                 style="display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;border-radius:4px;font-size:11px;color:var(--dim);background:rgba(128,128,128,.12);flex-shrink:0">
             ${isCollapsed ? "▸" : "▾"}
           </span>`
        : `<span style="display:inline-block;width:18px;flex-shrink:0;text-align:center;color:var(--dim);font-size:11px">${depth > 0 ? "·" : "•"}</span>`;

      const pad = depth * 18;
      let html = `
        <div class="s16g-node" data-name="${esc(a.name)}"
             style="padding:7px 9px;margin:3px 0 3px ${pad}px;border-radius:8px;cursor:pointer;display:flex;align-items:flex-start;justify-content:space-between;gap:8px;
                    border:1px solid ${sel ? "#5b8def" : "rgba(128,128,128,.14)"};
                    background:${sel ? "rgba(91,141,239,.16)" : (depth > 0 ? "rgba(128,128,128,.05)" : "rgba(255,255,255,.02)")}">
          <div style="display:flex;align-items:flex-start;gap:6px;min-width:0;flex:1">
            ${toggleIcon}
            <div style="min-width:0;flex:1">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                <b style="font-size:13px">${esc(a.name)}</b>
                <span style="font-size:11px;color:var(--dim)">${esc(shape)}${esc(unit)}</span>
                ${hasKids ? `<span style="font-size:10px;color:var(--dim)">(${kids.length}子项)</span>` : ""}
                ${dimCrossTag}${tierBadge}${aliasBadge}
              </div>
              ${gateTag}
            </div>
          </div>
          ${cov ? `<span style="font-size:11px;color:var(--dim);white-space:nowrap;margin-top:2px" title="该属性在样本商品文案中被提及的比例">提及 ${cov}</span>` : ""}
        </div>`;
      if (hasKids && !isCollapsed) {
        kids.forEach((kg) => {
          const ka = byName[kg.child];
          if (ka) html += renderNode(ka, depth + 1, kg, rootDim);
        });
      }
      return html;
    }

    const byDimRoots = {};
    const totalByDim = {};
    DIMS.forEach((d) => { byDimRoots[d] = []; totalByDim[d] = 0; });
    attrs.forEach((a) => {
      const d = DIMS.includes(a.dim) ? a.dim : "结构与规格";
      totalByDim[d] += 1;
      if (gatedChildSet.has(a.name)) return;
      byDimRoots[d].push(a);
    });

    const blocks = DIMS.map((dim) => {
      const roots = (byDimRoots[dim] || []).sort((x, y) => (Number(y.full_cov || 0) - Number(x.full_cov || 0)));
      const total = totalByDim[dim] || 0;
      const subCount = roots.reduce((acc, r) => acc + countSubtree(r.name, 0), 0);
      const rendered = roots.map((a) => renderNode(a, 0, null, dim)).join("");
      if (!rendered && kw) return "";
      const note = roots.length
        ? `${roots.length} 个主项${subCount > 0 ? `（展开含 ${subCount} 个强依赖子项）` : ""}`
        : (total > 0 ? `已全部作为强依赖子项挂在父属性下` : "暂无属性");
      return `
        <div style="margin-bottom:12px">
          <div style="display:flex;align-items:baseline;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:5px 8px;border-bottom:1px solid var(--line);margin-bottom:5px;background:rgba(91,141,239,.07);border-radius:6px">
            <span style="font-size:12px;font-weight:700;color:#7aa2ff">${esc(dim)}（共 ${total} 项）</span>
            <span style="font-size:11px;color:var(--dim)">${esc(note)}</span>
          </div>
          ${rendered || `<div style="font-size:11px;color:var(--dim);padding:4px 8px">（本维度属性均已作为子项挂在对应父属性下，展开上方父属性或搜索即可查看）</div>`}
        </div>`;
    }).join("");

    const emptyGatesTip = gates.length === 0 && !kw
      ? `<div style="font-size:11px;color:var(--dim);padding:6px 8px;margin-bottom:8px;border-radius:6px;background:rgba(128,128,128,.08)">
           当前暂无物理/技术强依赖边（所有属性均按 4 维独立展示；如需添加，点击任意属性在右侧设置「前置强依赖父属性」）。
         </div>`
      : "";

    return (blocks ? emptyGatesTip + blocks : "") || `<div style="font-size:12px;color:var(--dim);padding:12px;text-align:center">未匹配到包含「${esc(state.search)}」的属性</div>`;
  }

  function renderTodosRight() {
    const todos = (state.graph && state.graph.review_todos) || [];
    if (!todos.length) {
      return `<div style="padding:10px 12px;border-radius:8px;background:rgba(16,185,129,.1);border:1px solid rgba(16,185,129,.25);font-size:12px;line-height:1.5">
        ✅ <b>自动检查通过</b>：未发现明显的重复属性或父子关联异常。你可以浏览左侧结构，直接点击任意属性在下方微调，或直接点右上角「确认属性集」。
      </div>`;
    }
    return todos.map((t, idx) => {
      if (t.status === "resolved") {
        return `<div style="padding:7px 10px;margin-bottom:6px;border-radius:8px;border:1px solid var(--line);opacity:.65;font-size:12px">
          ${idx + 1}. ✓ ${esc(t.title)}（已处理：${esc(t.resolution || "已确认")}）
        </div>`;
      }
      let btns = "";
      if (t.kind === "gate_inversion") {
        btns = `
          <button class="btn-sm btn-ok s16g-todo-btn" data-id="${esc(t.id)}" data-act="unlink">改为独立属性（推荐）</button>
          <button class="btn-sm btn-ghost s16g-todo-btn" data-id="${esc(t.id)}" data-act="keep">保持父子关联</button>`;
      } else if (t.kind === "similar_pair") {
        btns = `
          <button class="btn-sm btn-ok s16g-todo-btn" data-id="${esc(t.id)}" data-act="merge">合并为「${esc(t.payload.a)}」（推荐）</button>
          <button class="btn-sm btn-ghost s16g-todo-btn" data-id="${esc(t.id)}" data-act="keep">保留两个属性</button>`;
      } else if (t.kind === "rejected_gate") {
        btns = `
          <button class="btn-sm btn-ok s16g-todo-btn" data-id="${esc(t.id)}" data-act="keep">保持独立（推荐）</button>
          <button class="btn-sm btn-ghost s16g-todo-btn" data-id="${esc(t.id)}" data-act="relink">设为子属性</button>`;
      }
      return `
        <div style="padding:9px 10px;margin-bottom:8px;border-radius:8px;border:1px solid rgba(245,158,11,.35);background:rgba(245,158,11,.07)">
          <div style="font-size:13px;font-weight:600;margin-bottom:4px">⚠ ${idx + 1}. ${esc(t.title)}</div>
          <div style="font-size:12px;color:var(--dim);margin-bottom:8px;line-height:1.45">${esc(t.desc)}</div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">${btns}</div>
        </div>`;
    }).join("");
  }

  function renderEditorRight() {
    const a = (state.attrs || []).find((x) => x.name === state.selectedName);
    if (!a) {
      return `<div style="padding:14px;border-radius:8px;border:1px dashed var(--line);margin-top:10px;font-size:12px;color:var(--dim);text-align:center">
        👈 点击左侧任意属性，可在此修改名称、所属维度、物理强依赖或删除
      </div>`;
    }
    const curGate = (state.strongGates || []).find((g) => g.child === a.name);
    const curParent = curGate ? curGate.parent : "";
    const eligibleSet = new Set(state.eligibleParents || []);
    const candidateParents = (state.attrs || []).filter((x) =>
      x.name !== a.name && (eligibleSet.size ? (eligibleSet.has(x.name) || x.name === curParent) : x.name !== "产品类型")
    );
    const parentOpts = [`<option value="">无前置强依赖（所有商品都会独立标注）</option>`].concat(
      candidateParents.map((x) => `<option value="${esc(x.name)}" ${x.name === curParent ? "selected" : ""}>依赖「${esc(x.name)}」</option>`)
    ).join("");
    const curWhenStr = curGate && Array.isArray(curGate.when_in) ? curGate.when_in.join(" / ") : "";
    const dimOpts = DIMS.map((d) => `<option value="${esc(d)}" ${d === a.dim ? "selected" : ""}>${esc(d)}</option>`).join("");
    const aliases = (a.aliases || []).join("、") || "无";
    const tvs = (a.typical_values || []).join(" / ") || "无";
    return `
      <div style="padding:12px;border-radius:8px;border:1px solid var(--line);margin-top:10px;background:rgba(255,255,255,.02)">
        <div style="font-size:13px;font-weight:700;margin-bottom:10px;display:flex;align-items:center;justify-content:space-between">
          <span>✏️ 修改属性：${esc(a.name)}</span>
          <span style="font-size:11px;font-weight:400;color:var(--dim)">${esc(SHAPE_CN[a.shape] || a.shape || "")}${a.unit ? ` · 单位 ${esc(a.unit)}` : ""}</span>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:10px">
          <label style="font-size:12px">属性名称
            <input id="s16gEdName" value="${esc(a.name)}" style="width:100%;margin-top:4px">
          </label>
          <label style="font-size:12px">所属维度
            <select id="s16gEdDim" style="width:100%;margin-top:4px">${dimOpts}</select>
          </label>
        </div>
        <label style="font-size:12px;display:block;margin-bottom:6px">前置强依赖父属性（仅列出物理/技术强依赖候选，已排除产品类型）
          <select id="s16gEdParent" style="width:100%;margin-top:4px">${parentOpts}</select>
        </label>
        <label style="font-size:12px;display:block;margin-bottom:4px">适用触发值（用 / 分隔，留空按父属性默认触发）
          <input id="s16gEdWhenIn" value="${esc(curWhenStr)}" placeholder="例如：USB充电 / 电池供电（或 是）" style="width:100%;margin-top:4px">
        </label>
        <div style="font-size:11px;color:var(--dim);margin-bottom:10px;line-height:1.4">
          说明：选「无前置强依赖」表示每个商品都独立标注；选定父属性与触发值后，步骤 17 遇到明确不满足条件（如手动款）时将自动填「不适用」并跳过视觉补图。
        </div>
        <label style="font-size:12px;display:block;margin-bottom:10px">标注说明（给步骤 17 AI 的判断依据）
          <textarea id="s16gEdHint" rows="3" style="width:100%;margin-top:4px">${esc(a.hint || "")}</textarea>
        </label>
        <div style="font-size:11px;color:var(--dim);margin-bottom:10px;line-height:1.5;padding:7px 9px;border-radius:6px;background:rgba(128,128,128,.08)">
          <div><b>常见取值：</b>${esc(tvs)}</div>
          <div><b>已合并同义词：</b>${esc(aliases)}</div>
        </div>
        <div style="display:flex;gap:8px;justify-content:space-between">
          <button id="s16gBtnSaveEdit" class="btn-sm btn-ok" ${state.busy ? "disabled" : ""}>保存此项修改</button>
          <button id="s16gBtnDelAttr" class="btn-sm btn-err" ${state.busy ? "disabled" : ""}>删除此属性</button>
        </div>
      </div>`;
  }

  function render() {
    const el = mountEl();
    if (!el) return;
    if (!state.open || !state.hasGraph) {
      el.style.display = "none";
      el.innerHTML = "";
      return;
    }
    el.style.display = "block";
    const prevLeftEl = document.getElementById("s16gTreeScroll");
    const prevRightEl = document.getElementById("s16gRightScroll");
    const prevLeftScroll = prevLeftEl ? prevLeftEl.scrollTop : 0;
    const prevRightScroll = prevRightEl ? prevRightEl.scrollTop : 0;
    const strongGates = state.strongGates || [];
    const gs = state.gateStats || {};
    const hiddenCount = (gs.filtered_product_type || 0) + (gs.filtered_non_physical || 0) + (gs.filtered_dirty_when || 0);
    const aliasGroups = (state.attrs || []).filter((a) => (a.aliases || []).length > 0);
    const statusText = state.status === "confirmed" ? "已确认" : "待确认";

    el.innerHTML = `
      <div style="border:1px solid #5b8def;border-radius:12px;padding:12px;background:rgba(91,141,239,.04)">
        <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:8px;padding-bottom:8px;border-bottom:1px solid var(--line)">
          <div style="font-size:13px">
            <b>🌳 物理/技术强依赖图谱审核</b>
            <span style="color:var(--dim);margin-left:8px;font-size:12px">
              共 ${state.attrs.length} 个属性 · 物理/技术强依赖 ${strongGates.length} 条（将注入步骤 17）${hiddenCount > 0 ? ` · 已隐藏 ${hiddenCount} 条产品类型/非强依赖边` : ""} · 状态：${statusText}
            </span>
          </div>
          <div style="display:flex;gap:8px">
            <button id="s16gBtnConfirm" class="btn-sm btn-ok" title="与右上角「确认属性集」效果相同，并记住本次 4 维分类" ${state.busy ? "disabled" : ""}>✓ 确认属性集</button>
            <button id="s16gBtnClose" class="btn-sm btn-ghost">收起</button>
          </div>
        </div>
        <div style="font-size:12px;color:var(--dim);line-height:1.5;padding:7px 10px;border-radius:8px;background:rgba(91,141,239,.08);margin-bottom:10px">
          💡 <b>视图说明：</b>这里<b>只显示会实际注入步骤 17 的物理/技术强依赖关系</b>（例如 <code>供电方式 → 电池容量</code>），帮助步骤 17 在否定态下直接填「不适用」并跳过视觉补图；
          <code>产品类型</code> 等宽泛边已默认隐藏，保持独立标注，留到步骤 18 标准化全部关键属性后再由大模型统一归纳重定义。
        </div>
        <div style="display:grid;grid-template-columns:1.15fr 1fr;gap:12px;align-items:start">
          <div style="border:1px solid var(--line);border-radius:8px;padding:8px;display:flex;flex-direction:column;gap:8px">
            <div style="display:flex;gap:6px;align-items:center">
              <input id="s16gSearch" value="${esc(state.search)}" placeholder="🔍 搜索属性名或维度..." style="flex:1;font-size:12px;padding:5px 8px">
              <button id="s16gExpandAll" class="btn-sm btn-ghost" type="button" title="展开全部子属性">全部展开</button>
              <button id="s16gCollapseAll" class="btn-sm btn-ghost" type="button" title="只看主属性">只看主项</button>
            </div>
            <div id="s16gTreeScroll" style="max-height:470px;overflow:auto;padding-right:2px">
              ${renderTreeLeft()}
            </div>
          </div>
          <div id="s16gRightScroll" style="max-height:520px;overflow:auto">
            <div style="font-size:12px;font-weight:700;margin-bottom:6px">系统巡检提示</div>
            ${renderTodosRight()}
            ${renderEditorRight()}
            <details style="margin-top:10px;border:1px solid var(--line);border-radius:8px;padding:7px 10px;font-size:12px">
              <summary style="cursor:pointer;color:var(--dim)">查看已自动合并的同义词（${aliasGroups.length} 组）</summary>
              <div style="margin-top:6px;line-height:1.6">
                ${aliasGroups.map((a) => `<div>• <b>${esc(a.name)}</b> ← 已合并：${esc((a.aliases || []).join("、"))}</div>`).join("") || "<div style=\"color:var(--dim)\">暂无同义合并</div>"}
              </div>
            </details>
          </div>
        </div>
      </div>`;

    const nextLeftEl = document.getElementById("s16gTreeScroll");
    if (nextLeftEl && prevLeftScroll > 0) nextLeftEl.scrollTop = prevLeftScroll;
    const nextRightEl = document.getElementById("s16gRightScroll");
    if (nextRightEl && prevRightScroll > 0) nextRightEl.scrollTop = prevRightScroll;

    const searchEl = document.getElementById("s16gSearch");
    if (searchEl) {
      searchEl.addEventListener("input", (e) => {
        state.search = e.target.value || "";
        const pos = e.target.selectionStart || state.search.length;
        render();
        const nextEl = document.getElementById("s16gSearch");
        if (nextEl) {
          nextEl.focus();
          try { nextEl.setSelectionRange(pos, pos); } catch (_) {}
        }
      });
    }

    const btnExp = document.getElementById("s16gExpandAll");
    if (btnExp) {
      btnExp.addEventListener("click", () => {
        state.collapsed = {};
        render();
      });
    }

    const btnCol = document.getElementById("s16gCollapseAll");
    if (btnCol) {
      btnCol.addEventListener("click", () => {
        const next = {};
        (state.attrs || []).forEach((a) => { next[a.name] = true; });
        state.collapsed = next;
        render();
      });
    }

    el.querySelectorAll(".s16g-fold").forEach((icon) => {
      icon.addEventListener("click", (e) => {
        e.stopPropagation();
        const nm = icon.dataset.fold;
        if (!nm) return;
        state.collapsed[nm] = !state.collapsed[nm];
        render();
      });
    });

    el.querySelectorAll(".s16g-node").forEach((node) => {
      node.addEventListener("click", () => {
        state.selectedName = node.dataset.name;
        render();
      });
    });

    el.querySelectorAll(".s16g-todo-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tid = btn.dataset.id;
        const act = btn.dataset.act;
        const todo = ((state.graph && state.graph.review_todos) || []).find((x) => x.id === tid);
        if (!todo) return;
        const p = todo.payload || {};
        if (act === "unlink") {
          applyActions([{ op: "unlink_gate", child: p.child, todo_id: tid, resolution: "已改为独立属性" }], false, `已将「${p.child}」改为独立属性`);
        } else if (act === "merge") {
          applyActions([{ op: "merge_attrs", keep: p.a, drop: p.b, todo_id: tid, resolution: `合并进${p.a}` }], false, `已将「${p.b}」合并进「${p.a}」`);
        } else if (act === "relink") {
          applyActions([{ op: "relink_gate", parent: p.parent, child: p.child, when_in: p.when_in, todo_id: tid, resolution: "已设为子属性" }], false, `已将「${p.child}」设为「${p.parent}」的子属性`);
        } else {
          applyActions([{ op: "resolve_todo", todo_id: tid, resolution: "已确认保持" }], false, "已确认该项");
        }
      });
    });

    const btnSave = document.getElementById("s16gBtnSaveEdit");
    if (btnSave) {
      btnSave.addEventListener("click", () => {
        const cur = (state.attrs || []).find((x) => x.name === state.selectedName);
        if (!cur) return;
        const newName = (document.getElementById("s16gEdName").value || "").trim();
        const newDim = document.getElementById("s16gEdDim").value;
        const newParent = document.getElementById("s16gEdParent").value;
        const whenRaw = ((document.getElementById("s16gEdWhenIn") || {}).value || "").trim();
        const newWhen = whenRaw
          ? whenRaw.split(/[\/,，、;；|]+/).map((s) => s.trim()).filter(Boolean)
          : [];
        const newHint = (document.getElementById("s16gEdHint").value || "").trim();
        const actions = [{ op: "update_attr", name: cur.name, new_name: newName, dim: newDim, hint: newHint }];
        const targetChild = newName || cur.name;
        const curGate = (state.strongGates || []).find((g) => g.child === cur.name);
        const oldParent = curGate ? curGate.parent : "";
        const oldWhen = curGate && Array.isArray(curGate.when_in) ? curGate.when_in.join(" / ") : "";
        if (newParent !== oldParent || (newParent && newWhen.join(" / ") !== oldWhen)) {
          if (newParent) actions.push({ op: "relink_gate", parent: newParent, child: targetChild, when_in: newWhen });
          else actions.push({ op: "unlink_gate", child: targetChild });
        }
        state.selectedName = targetChild;
        applyActions(actions, false, `已更新「${targetChild}」`);
      });
    }

    const btnDel = document.getElementById("s16gBtnDelAttr");
    if (btnDel) {
      btnDel.addEventListener("click", () => {
        if (!state.selectedName || !confirm(`确定删除属性「${state.selectedName}」？`)) return;
        const nm = state.selectedName;
        state.selectedName = null;
        applyActions([{ op: "delete_attr", name: nm }], false, `已删除「${nm}」`);
      });
    }

    const btnConf = document.getElementById("s16gBtnConfirm");
    if (btnConf) {
      btnConf.addEventListener("click", () => {
        if (!confirm("确认当前属性集？确认后即可进入步骤 17。")) return;
        applyActions([], true, "属性集已确认，可进入步骤 17");
      });
    }

    const btnClose = document.getElementById("s16gBtnClose");
    if (btnClose) {
      btnClose.addEventListener("click", () => {
        state.open = false;
        updateToggleButton();
        render();
      });
    }
  }

  function toggle() {
    state.open = !state.open;
    updateToggleButton();
    render();
  }

  window.Step16GraphReview = { refresh, toggle };
})();
