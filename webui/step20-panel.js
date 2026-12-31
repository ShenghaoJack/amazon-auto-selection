/* 步骤20 VOC 痛点·好评·Need 工作台面板（仅 Pangolinfo MCP + 按细分产品类型展示） */
(function () {
  "use strict";

  let s20Data = null;
  let s20LoadedFile = "";
  let s20SelectedSubtype = "__ALL__";
  let s20Tab = "needs";
  let s20CatFilter = "";
  let s20PrioFilter = "";
  let s20OnlyAligned = false;
  let s20OnlyHighPain = false;
  let s20Search = "";
  let s20ReqId = 0;

  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));

  const $ = id => document.getElementById(id);

  function currentFile(explicit) {
    if (typeof explicit === "string" && explicit.trim()) return explicit.trim();
    if (typeof window.selFile === "string" && window.selFile.trim()) return window.selFile.trim();
    try {
      if (typeof selFile === "string" && selFile.trim()) return selFile.trim();
    } catch (_) {}
    const sel = $("cfgSel");
    if (sel && typeof sel.value === "string" && sel.value.trim()) return sel.value.trim();
    try {
      const cached = localStorage.getItem("wui_cfg_file");
      if (cached && cached.trim()) return cached.trim();
    } catch (_) {}
    return "";
  }

  function activeSlice(d) {
    if (!d) return { categories: [], subcategories: [], needs: [], isSubtype: false };
    const bySub = d.by_subtype || {};
    if (s20SelectedSubtype !== "__ALL__" && bySub[s20SelectedSubtype]) {
      const s = bySub[s20SelectedSubtype];
      return {
        isSubtype: true,
        subtypeName: s20SelectedSubtype,
        productType: s.product_type || "",
        reviews: s.reviews ?? 0,
        parents: s.parents ?? 0,
        variants: s.variants ?? 0,
        praise_mentions: s.praise_mentions ?? 0,
        pain_mentions: s.pain_mentions ?? 0,
        aspects: s.aspects ?? 0,
        categories: s.categories || [],
        subcategories: s.subcategories || [],
        needs: s.needs || [],
      };
    }
    const cats = d.categories || [];
    const fast = d.fast_summary || {};
    return {
      isSubtype: false,
      subtypeName: "全部细分类型",
      productType: "",
      reviews: (d.summary || {}).unique_reviews ?? fast.reviews ?? 0,
      parents: (d.summary || {}).parents ?? "—",
      variants: null,
      praise_mentions: fast.praise_mentions ?? cats.reduce((a, c) => a + (Number(c["好评提及数"]) || 0), 0),
      pain_mentions: fast.pain_mentions ?? cats.reduce((a, c) => a + (Number(c["痛点提及数"]) || 0), 0),
      aspects: fast.aspects ?? cats.reduce((a, c) => a + (Number(c["合计提及数"]) || 0), 0),
      categories: cats,
      subcategories: d.subcategories || [],
      needs: d.needs || [],
    };
  }

  function prioBadge(prio) {
    const p = String(prio || "");
    let bg = "rgba(148,163,184,.16)", fg = "#cbd5e1", bd = "rgba(148,163,184,.35)";
    if (p.startsWith("P0")) { bg = "rgba(244,63,94,.18)"; fg = "#fda4af"; bd = "rgba(244,63,94,.45)"; }
    else if (p.startsWith("P1")) { bg = "rgba(245,158,11,.18)"; fg = "#fcd34d"; bd = "rgba(245,158,11,.45)"; }
    else if (p.includes("卖点")) { bg = "rgba(16,185,129,.18)"; fg = "#6ee7b7"; bd = "rgba(16,185,129,.45)"; }
    return `<span style="display:inline-block;padding:2px 8px;border-radius:999px;font-size:11.5px;font-weight:600;background:${bg};color:${fg};border:1px solid ${bd};white-space:nowrap">${esc(p || "未分级")}</span>`;
  }

  function painBar(ratio) {
    const pct = Math.max(0, Math.min(100, Number(ratio) || 0));
    const color = pct >= 60 ? "#fb7185" : pct >= 35 ? "#fbbf24" : "#34d399";
    return `<div style="display:flex;align-items:center;gap:6px;min-width:96px">
      <div style="flex:1;height:6px;background:rgba(148,163,184,.2);border-radius:999px;overflow:hidden">
        <div style="width:${pct}%;height:100%;background:${color};border-radius:999px"></div>
      </div>
      <span style="font-family:var(--mono);font-size:12px;color:${color};min-width:42px;text-align:right">${pct.toFixed(1)}%</span>
    </div>`;
  }

  function renderSubBar(d) {
    const bar = $("s20SubBar");
    if (!bar) return;
    const subtypes = d.subtypes || [];
    if (!subtypes.length) {
      bar.hidden = true;
      bar.innerHTML = "";
      return;
    }
    bar.hidden = false;
    const totalAspects = subtypes.reduce((acc, s) => acc + (Number(s["合计提及数"]) || 0), 0);
    const pills = [
      `<button type="button" class="s19-sub-btn${s20SelectedSubtype === "__ALL__" ? " active" : ""}" data-s20-sub="__ALL__">全部细分类型 <span class="tiny" style="opacity:.75">(${totalAspects})</span></button>`,
      ...subtypes.map(s => {
        const name = s["细分产品类型"];
        const active = s20SelectedSubtype === name;
        return `<button type="button" class="s19-sub-btn${active ? " active" : ""}" data-s20-sub="${esc(name)}" title="${esc((s["产品类型"] ? s["产品类型"] + " · " : "") + "好评 " + (s["好评提及数"] ?? 0) + " / 痛点 " + (s["痛点提及数"] ?? 0))}">${esc(name)} <span class="tiny" style="opacity:.78">(${s["合计提及数"] ?? 0})</span></button>`;
      }),
    ];
    bar.innerHTML = pills.join("");
    bar.querySelectorAll("[data-s20-sub]").forEach(btn => {
      btn.addEventListener("click", () => {
        s20SelectedSubtype = btn.dataset.s20Sub || "__ALL__";
        if (s20SelectedSubtype !== "__ALL__" && s20Tab === "subtypes") s20Tab = "needs";
        renderAll();
      });
    });
  }

  function renderKpis(d, sl) {
    const el = $("s20Kpis");
    if (!el) return;
    const sum = d.summary || {};
    const alignedCount = sl.subcategories.filter(s => s["正负双侧对齐"] === "是").length;
    const p0p1Count = sl.needs.filter(n => /^P[01]/.test(String(n["优先级"] || ""))).length;
    const srcLabel = (sum.source_used || "pangolinfo") === "pangolinfo" ? "仅 Pangolinfo MCP" : String(sum.source_used);

    const cards = [
      {
        k: sl.isSubtype ? "当前细分产品类型" : "数据源",
        v: sl.isSubtype ? sl.subtypeName : srcLabel,
        sub: sl.isSubtype
          ? `${sl.productType ? sl.productType + " · " : ""}父体 ${sl.parents} / 变体 ${sl.variants}`
          : `父体 ${sum.parents ?? "—"} 个 · ${sum.pages ?? "—"} 页 · ${sum.points ?? "—"} 积分`,
      },
      {
        k: sl.isSubtype ? "本细分涉及评论" : "准入唯一评论",
        v: String(sl.reviews),
        sub: sl.isSubtype ? `数据源: ${srcLabel}` : `原始 ${sum.raw_rows ?? "—"} 条 · 排除 ${sum.excluded_reviews ?? 0} 条`,
      },
      {
        k: "好评 / 痛点提及",
        v: `${sl.praise_mentions} / ${sl.pain_mentions}`,
        sub: `总方面 ${sl.aspects} 条 · 痛点比 ${(sl.pain_mentions / Math.max(1, sl.praise_mentions + sl.pain_mentions) * 100).toFixed(1)}%`,
      },
      {
        k: "规范小类",
        v: String(sl.subcategories.length),
        sub: `正负双侧对齐 ${alignedCount} 个 · 大类 ${sl.categories.length} 维`,
      },
      {
        k: "高频 Need",
        v: String(sl.needs.length),
        sub: `P0/P1 重点 ${p0p1Count} 项 · 阶段: ${d.voc_stage === "need_only" ? "痛点/好评/Need" : "完整链"}`,
      },
    ];
    el.innerHTML = cards.map(c => `
      <div style="background:rgba(15,23,42,.55);border:1px solid rgba(148,163,184,.18);border-radius:10px;padding:10px 14px;min-width:160px;flex:1">
        <div style="font-size:11.5px;color:var(--dim)">${esc(c.k)}</div>
        <div style="font-size:17px;font-weight:700;color:var(--txt);margin:2px 0;font-family:var(--mono);word-break:break-word">${esc(c.v)}</div>
        <div style="font-size:11.5px;color:var(--txt-2)">${esc(c.sub)}</div>
      </div>
    `).join("");
  }

  function renderFilters(sl) {
    const bar = $("s20FilterBar");
    if (!bar) return;
    if (s20Tab === "discovery") { bar.innerHTML = ""; return; }
    if (s20Tab === "subtypes") {
      bar.innerHTML = `<input id="s20SearchInp" type="search" placeholder="搜索细分产品类型 / 产品类型 / Top 痛点或好评小类…" value="${esc(s20Search)}" style="flex:1;min-width:240px">`;
      $("s20SearchInp")?.addEventListener("input", e => { s20Search = e.target.value.trim().toLowerCase(); renderPane(); });
      return;
    }
    const cats = sl.categories.map(c => c["大类"]).filter(Boolean);
    const catOpts = `<option value="">全部大类 (${cats.length})</option>` +
      cats.map(c => `<option value="${esc(c)}"${s20CatFilter === c ? " selected" : ""}>${esc(c)}</option>`).join("");

    let extra = "";
    if (s20Tab === "needs") {
      const prios = ["", "P0", "P1", "P2-卖点强化", "P2-基础跟进"];
      const prioLabels = { "": "全部优先级", "P0": "P0 核心痛点", "P1": "P1 重点改进", "P2-卖点强化": "P2 卖点强化", "P2-基础跟进": "P2 基础跟进" };
      extra = `<select id="s20PrioSel" style="width:140px">${prios.map(p => `<option value="${esc(p)}"${s20PrioFilter === p ? " selected" : ""}>${esc(prioLabels[p])}</option>`).join("")}</select>`;
    } else if (s20Tab === "subcategories") {
      extra = `
        <label class="tiny" style="display:inline-flex;align-items:center;gap:5px;color:var(--txt-2);cursor:pointer">
          <input type="checkbox" id="s20ChkAligned"${s20OnlyAligned ? " checked" : ""}> 仅正负双侧对齐
        </label>
        <label class="tiny" style="display:inline-flex;align-items:center;gap:5px;color:var(--txt-2);cursor:pointer">
          <input type="checkbox" id="s20ChkHighPain"${s20OnlyHighPain ? " checked" : ""}> 仅高痛点 (≥50%)
        </label>
      `;
    }

    bar.innerHTML = `
      <select id="s20CatSel" style="width:180px">${catOpts}</select>
      ${extra}
      <input id="s20SearchInp" type="search" placeholder="搜索小类 / Need / 痛点或好评摘要…" value="${esc(s20Search)}" style="flex:1;min-width:200px">
    `;
    $("s20CatSel")?.addEventListener("change", e => { s20CatFilter = e.target.value; renderPane(); });
    $("s20PrioSel")?.addEventListener("change", e => { s20PrioFilter = e.target.value; renderPane(); });
    $("s20ChkAligned")?.addEventListener("change", e => { s20OnlyAligned = !!e.target.checked; renderPane(); });
    $("s20ChkHighPain")?.addEventListener("change", e => { s20OnlyHighPain = !!e.target.checked; renderPane(); });
    $("s20SearchInp")?.addEventListener("input", e => { s20Search = e.target.value.trim().toLowerCase(); renderPane(); });
  }

  function renderNeeds(sl) {
    const rows = sl.needs.filter(n => {
      if (s20CatFilter && n["大类"] !== s20CatFilter) return false;
      if (s20PrioFilter) {
        const p = String(n["优先级"] || "");
        if (s20PrioFilter === "P0" && !p.startsWith("P0")) return false;
        if (s20PrioFilter === "P1" && !p.startsWith("P1")) return false;
        if (s20PrioFilter.startsWith("P2") && p !== s20PrioFilter) return false;
      }
      if (s20Search) {
        const hay = [n["Need编号"], n["大类"], n["规范小类"], n["Need本质需求"], n["代表痛点摘要"], n["代表好评摘要"]].join(" ").toLowerCase();
        if (!hay.includes(s20Search)) return false;
      }
      return true;
    });
    if (!rows.length) {
      return `<div class="empty">当前「${esc(sl.subtypeName)}」及筛选条件下暂无 Need 记录。</div>`;
    }
    return `
      <div style="overflow:auto;max-height:60vh;border:1px solid rgba(148,163,184,.16);border-radius:10px">
        <table style="width:100%;border-collapse:collapse;font-size:12.5px">
          <thead>
            <tr style="background:rgba(15,23,42,.85);position:sticky;top:0;z-index:2;text-align:left;color:var(--txt-2)">
              <th style="padding:9px 10px;white-space:nowrap">编号</th>
              <th style="padding:9px 10px;white-space:nowrap">优先级</th>
              <th style="padding:9px 10px;white-space:nowrap">大类 / 规范小类</th>
              <th style="padding:9px 10px;min-width:220px">Need 本质需求</th>
              <th style="padding:9px 10px;white-space:nowrap">痛点 / 好评</th>
              <th style="padding:9px 10px;white-space:nowrap">痛点占比</th>
              <th style="padding:9px 10px;min-width:200px">代表痛点摘要</th>
              <th style="padding:9px 10px;min-width:180px">代表好评摘要</th>
            </tr>
          </thead>
          <tbody>
            ${rows.map(n => `
              <tr style="border-top:1px solid rgba(148,163,184,.12)">
                <td style="padding:9px 10px;font-family:var(--mono);color:#93c5fd;white-space:nowrap">${esc(n["Need编号"])}</td>
                <td style="padding:9px 10px">${prioBadge(n["优先级"])}</td>
                <td style="padding:9px 10px">
                  <div style="font-weight:600;color:var(--txt)">${esc(n["规范小类"])}</div>
                  <div style="font-size:11.5px;color:var(--dim)">${esc(n["大类"])}</div>
                </td>
                <td style="padding:9px 10px;color:#e2e8f0;line-height:1.45">${esc(n["Need本质需求"] || "—")}</td>
                <td style="padding:9px 10px;font-family:var(--mono);white-space:nowrap">
                  <span style="color:#fda4af">-${n["痛点提及数"] ?? 0}</span> / <span style="color:#6ee7b7">+${n["好评提及数"] ?? 0}</span>
                </td>
                <td style="padding:9px 10px">${painBar(n["痛点占比(%)"])}</td>
                <td style="padding:9px 10px;color:#fecdd3;font-size:12px;line-height:1.4">${esc(n["代表痛点摘要"] || "—")}</td>
                <td style="padding:9px 10px;color:#a7f3d0;font-size:12px;line-height:1.4">${esc(n["代表好评摘要"] || "—")}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    `;
  }

  function renderSubcategories(sl) {
    const rows = sl.subcategories.filter(r => {
      if (s20CatFilter && r["大类"] !== s20CatFilter) return false;
      if (s20OnlyAligned && r["正负双侧对齐"] !== "是") return false;
      if (s20OnlyHighPain && (Number(r["痛点占比(%)"]) || 0) < 50) return false;
      if (s20Search) {
        const hay = [r["大类"], r["规范小类"], r["代表痛点摘要"], r["代表好评摘要"]].join(" ").toLowerCase();
        if (!hay.includes(s20Search)) return false;
      }
      return true;
    });
    if (!rows.length) {
      return `<div class="empty">当前「${esc(sl.subtypeName)}」及筛选条件下暂无规范小类记录。</div>`;
    }
    return `
      <div style="overflow:auto;max-height:60vh;border:1px solid rgba(148,163,184,.16);border-radius:10px">
        <table style="width:100%;border-collapse:collapse;font-size:12.5px">
          <thead>
            <tr style="background:rgba(15,23,42,.85);position:sticky;top:0;z-index:2;text-align:left;color:var(--txt-2)">
              <th style="padding:9px 10px;white-space:nowrap">大类</th>
              <th style="padding:9px 10px;white-space:nowrap">规范小类</th>
              <th style="padding:9px 10px;white-space:nowrap">好评</th>
              <th style="padding:9px 10px;white-space:nowrap">痛点</th>
              <th style="padding:9px 10px;white-space:nowrap">合计</th>
              <th style="padding:9px 10px;white-space:nowrap">痛点占比</th>
              <th style="padding:9px 10px;white-space:nowrap">双侧对齐</th>
              <th style="padding:9px 10px;white-space:nowrap">父/子ASIN</th>
              <th style="padding:9px 10px;min-width:200px">代表好评摘要</th>
              <th style="padding:9px 10px;min-width:200px">代表痛点摘要</th>
            </tr>
          </thead>
          <tbody>
            ${rows.map(r => `
              <tr style="border-top:1px solid rgba(148,163,184,.12)">
                <td style="padding:8px 10px;color:var(--txt-2);white-space:nowrap">${esc(r["大类"])}</td>
                <td style="padding:8px 10px;font-weight:600;color:var(--txt);white-space:nowrap">${esc(r["规范小类"])}</td>
                <td style="padding:8px 10px;font-family:var(--mono);color:#6ee7b7">${r["好评提及数"] ?? 0}</td>
                <td style="padding:8px 10px;font-family:var(--mono);color:#fda4af">${r["痛点提及数"] ?? 0}</td>
                <td style="padding:8px 10px;font-family:var(--mono);font-weight:600">${r["合计提及数"] ?? 0}</td>
                <td style="padding:8px 10px">${painBar(r["痛点占比(%)"])}</td>
                <td style="padding:8px 10px;text-align:center">${r["正负双侧对齐"] === "是" ? '<span style="color:#6ee7b7">是</span>' : '<span style="color:var(--dim)">否</span>'}</td>
                <td style="padding:8px 10px;font-family:var(--mono);color:var(--txt-2);white-space:nowrap">${r["涉及父ASIN数"] ?? 0} / ${r["涉及子ASIN数"] ?? 0}</td>
                <td style="padding:8px 10px;color:#a7f3d0;font-size:12px;line-height:1.4">${esc(r["代表好评摘要"] || "—")}</td>
                <td style="padding:8px 10px;color:#fecdd3;font-size:12px;line-height:1.4">${esc(r["代表痛点摘要"] || "—")}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    `;
  }

  function renderCategories(sl) {
    const rows = sl.categories.filter(c => {
      if (s20CatFilter && c["大类"] !== s20CatFilter) return false;
      if (s20Search && !String(c["大类"] || "").toLowerCase().includes(s20Search)) return false;
      return true;
    });
    if (!rows.length) {
      return `<div class="empty">当前「${esc(sl.subtypeName)}」暂无 10 维大类汇总数据。</div>`;
    }
    return `
      <div style="overflow:auto;max-height:60vh;border:1px solid rgba(148,163,184,.16);border-radius:10px">
        <table style="width:100%;border-collapse:collapse;font-size:12.5px">
          <thead>
            <tr style="background:rgba(15,23,42,.85);position:sticky;top:0;z-index:2;text-align:left;color:var(--txt-2)">
              <th style="padding:9px 10px">大类（点击查看小类）</th>
              <th style="padding:9px 10px">规范小类数</th>
              <th style="padding:9px 10px">好评提及数</th>
              <th style="padding:9px 10px">痛点提及数</th>
              <th style="padding:9px 10px">合计提及数</th>
              <th style="padding:9px 10px">痛点占比</th>
              <th style="padding:9px 10px">占总提及(%)</th>
              <th style="padding:9px 10px">涉及评论 / 父ASIN / 子ASIN</th>
            </tr>
          </thead>
          <tbody>
            ${rows.map(c => `
              <tr style="border-top:1px solid rgba(148,163,184,.12);cursor:pointer" data-s20-jump-cat="${esc(c["大类"])}">
                <td style="padding:9px 10px;font-weight:600;color:#93c5fd">${esc(c["大类"])}</td>
                <td style="padding:9px 10px;font-family:var(--mono)">${c["规范小类数"] ?? 0}</td>
                <td style="padding:9px 10px;font-family:var(--mono);color:#6ee7b7">${c["好评提及数"] ?? 0}</td>
                <td style="padding:9px 10px;font-family:var(--mono);color:#fda4af">${c["痛点提及数"] ?? 0}</td>
                <td style="padding:9px 10px;font-family:var(--mono);font-weight:600">${c["合计提及数"] ?? 0}</td>
                <td style="padding:9px 10px">${painBar(c["痛点占比(%)"])}</td>
                <td style="padding:9px 10px;font-family:var(--mono);color:var(--txt-2)">${c["占总提及(%)"] ?? 0}%</td>
                <td style="padding:9px 10px;font-family:var(--mono);color:var(--txt-2)">${c["涉及评论数"] ?? 0} / ${c["涉及父ASIN数"] ?? 0} / ${c["涉及子ASIN数"] ?? 0}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    `;
  }

  function renderSubtypesCompare(d) {
    const rows = (d.subtypes || []).filter(s => {
      if (!s20Search) return true;
      const hay = [s["细分产品类型"], s["产品类型"], s["Top痛点小类"], s["Top好评小类"]].join(" ").toLowerCase();
      return hay.includes(s20Search);
    });
    if (!rows.length) {
      return `<div class="empty">暂无按细分产品类型的汇总数据（需步骤 18 标准化交付表中包含「细分产品类型」列）。</div>`;
    }
    return `
      <div style="overflow:auto;max-height:60vh;border:1px solid rgba(148,163,184,.16);border-radius:10px">
        <table style="width:100%;border-collapse:collapse;font-size:12.5px">
          <thead>
            <tr style="background:rgba(15,23,42,.85);position:sticky;top:0;z-index:2;text-align:left;color:var(--txt-2)">
              <th style="padding:9px 10px">细分产品类型（点击切换）</th>
              <th style="padding:9px 10px">产品类型</th>
              <th style="padding:9px 10px">好评</th>
              <th style="padding:9px 10px">痛点</th>
              <th style="padding:9px 10px">合计</th>
              <th style="padding:9px 10px">痛点占比</th>
              <th style="padding:9px 10px">Need数 / 小类数</th>
              <th style="padding:9px 10px">评论 / 父 / 子ASIN</th>
              <th style="padding:9px 10px;min-width:190px">Top 痛点小类</th>
              <th style="padding:9px 10px;min-width:190px">Top 好评小类</th>
            </tr>
          </thead>
          <tbody>
            ${rows.map(s => `
              <tr style="border-top:1px solid rgba(148,163,184,.12);cursor:pointer" data-s20-jump-sub="${esc(s["细分产品类型"])}">
                <td style="padding:9px 10px;font-weight:600;color:#93c5fd">${esc(s["细分产品类型"])}</td>
                <td style="padding:9px 10px;color:var(--txt-2)">${esc(s["产品类型"] || "—")}</td>
                <td style="padding:9px 10px;font-family:var(--mono);color:#6ee7b7">${s["好评提及数"] ?? 0}</td>
                <td style="padding:9px 10px;font-family:var(--mono);color:#fda4af">${s["痛点提及数"] ?? 0}</td>
                <td style="padding:9px 10px;font-family:var(--mono);font-weight:600">${s["合计提及数"] ?? 0}</td>
                <td style="padding:9px 10px">${painBar(s["痛点占比(%)"])}</td>
                <td style="padding:9px 10px;font-family:var(--mono);color:var(--txt-2)">${s["高频Need数"] ?? 0} / ${s["规范小类数"] ?? 0}</td>
                <td style="padding:9px 10px;font-family:var(--mono);color:var(--txt-2)">${s["涉及评论数"] ?? 0} / ${s["涉及父ASIN数"] ?? 0} / ${s["涉及变体ASIN数"] ?? 0}</td>
                <td style="padding:9px 10px;color:#fecdd3;font-size:12px">${esc(s["Top痛点小类"] || "—")}</td>
                <td style="padding:9px 10px;color:#a7f3d0;font-size:12px">${esc(s["Top好评小类"] || "—")}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    `;
  }

  function renderPane() {
    const body = $("s20PaneBody");
    if (!body || !s20Data) return;
    const sl = activeSlice(s20Data);
    document.querySelectorAll("#secStep20 [data-s20-tab]").forEach(btn => {
      btn.classList.toggle("active", btn.dataset.s20Tab === s20Tab);
    });
    if (s20Tab === "discovery") {
      window.Step20Discovery.render(body, s20LoadedFile, s20SelectedSubtype);
      return;
    }
    window.Step20Discovery.cancel();
    if (s20Tab === "needs") body.innerHTML = renderNeeds(sl);
    else if (s20Tab === "subcategories") body.innerHTML = renderSubcategories(sl);
    else if (s20Tab === "categories") {
      body.innerHTML = renderCategories(sl);
      body.querySelectorAll("[data-s20-jump-cat]").forEach(tr => {
        tr.addEventListener("click", () => {
          s20CatFilter = tr.dataset.s20JumpCat || "";
          s20Tab = "subcategories";
          renderFilters(sl);
          renderPane();
        });
      });
    } else {
      body.innerHTML = renderSubtypesCompare(s20Data);
      body.querySelectorAll("[data-s20-jump-sub]").forEach(tr => {
        tr.addEventListener("click", () => {
          s20SelectedSubtype = tr.dataset.s20JumpSub || "__ALL__";
          s20Tab = "needs";
          renderAll();
        });
      });
    }
  }

  function renderAll() {
    if (!s20Data) return;
    const sl = activeSlice(s20Data);
    renderSubBar(s20Data);
    renderKpis(s20Data, sl);
    renderFilters(sl);
    renderPane();
  }

  async function load(force, explicitFile) {
    const empty = $("s20Empty");
    const content = $("s20Content");
    const meta = $("s20Meta");
    const dlBtn = $("s20DownloadXlsx");
    if (!empty || !content) return;
    const req = ++s20ReqId;
    const file = currentFile(explicitFile);
    if (!file) {
      empty.hidden = false;
      content.hidden = true;
      empty.textContent = "请先选择一个类目配置。";
      return;
    }
    if (s20LoadedFile && s20LoadedFile !== file) {
      reset();
    }
    s20LoadedFile = file;
    if (force || !s20Data) {
      empty.hidden = false;
      content.hidden = true;
      empty.textContent = "正在加载步骤 20 VOC 痛点、好评与 Need 数据…";
    }
    try {
      const res = await fetch(`/api/step20-voc?file=${encodeURIComponent(file)}`);
      const data = await res.json();
      if (req !== s20ReqId) return;
      if (!data.ok || !data.ready) {
        s20Data = null;
        empty.hidden = false;
        content.hidden = true;
        empty.textContent = data.message || "该类目尚未生成步骤 20 VOC 痛点/好评/Need 结果，请在主流程栏运行步骤 20 以通过 Pangolinfo MCP 获取。";
        if (meta) meta.textContent = "";
        if (dlBtn) { dlBtn.disabled = true; dlBtn.onclick = null; }
        if (!$("s20WebhookPanel")?.hidden) loadWebhook(true);
        return;
      }
      s20Data = data;
      const bySub = data.by_subtype || {};
      if (s20SelectedSubtype !== "__ALL__" && !bySub[s20SelectedSubtype]) {
        s20SelectedSubtype = "__ALL__";
      }
      empty.hidden = true;
      content.hidden = false;
      const sum = data.summary || {};
      if (meta) {
        meta.textContent = `${data.cat || ""} · ${sum.generated_at ? "更新于 " + sum.generated_at : ""}`;
      }
      if (dlBtn) {
        if (data.xlsx_download) {
          dlBtn.disabled = false;
          dlBtn.onclick = () => { window.location.href = data.xlsx_download; };
        } else {
          dlBtn.disabled = true;
          dlBtn.onclick = null;
        }
      }
      renderAll();
      if (!$("s20WebhookPanel")?.hidden) loadWebhook(true);
    } catch (e) {
      if (req !== s20ReqId) return;
      empty.hidden = false;
      content.hidden = true;
      empty.textContent = "加载步骤 20 数据失败：" + (e.message || e);
    }
  }

  let s20WhState = null;

  function showWhMsg(text, isErr) {
    const el = $("s20WhMsg");
    if (!el) return;
    if (!text) {
      el.hidden = true;
      el.textContent = "";
      return;
    }
    el.hidden = false;
    el.style.color = isErr ? "#fda4af" : "#6ee7b7";
    el.textContent = text;
  }

  function syncWhAuthFields() {
    const t = $("s20WhAuthType")?.value || "none";
    const wrap = $("s20WhHeaderWrap");
    if (wrap) wrap.hidden = t !== "header";
  }

  function renderWhHistory(records) {
    const el = $("s20WhHistory");
    if (!el) return;
    if (!records || !records.length) {
      el.innerHTML = '<span class="s18-help">本类目暂无外部接口推送记录。</span>';
      return;
    }
    const rows = records.slice(0, 5).map(r => {
      const badge = r.ok
        ? `<span style="color:#6ee7b7">成功 HTTP ${esc(r.status_code)}</span>`
        : `<span style="color:#fda4af">失败 ${esc(r.error || ("HTTP " + r.status_code))}</span>`;
      const trig = r.trigger === "step20_auto" ? "自动" : "手动";
      return `<div style="display:flex;flex-wrap:wrap;gap:10px;padding:4px 0;border-top:1px solid rgba(148,163,184,.12)">
        <span style="font-family:var(--mono);color:#94a3b8">${esc(r.pushed_at || "")}</span>
        <span>${trig}</span>
        ${badge}
        <span style="color:#94a3b8">${esc(r.subtype_count ?? 0)} 细分 · Top${esc(r.top_n ?? 10)} · ${esc(r.elapsed_ms ?? 0)}ms</span>
        ${r.response_preview ? `<span style="color:#94a3b8;max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(r.response_preview)}">返回: ${esc(r.response_preview)}</span>` : ""}
      </div>`;
    }).join("");
    el.innerHTML = `<div style="margin-bottom:4px;color:#94a3b8">最近推送记录：</div>${rows}`;
  }

  async function loadWebhook(silent) {
    const file = currentFile();
    const qs = file ? `?file=${encodeURIComponent(file)}` : "";
    try {
      const res = await fetch(`/api/step20-voc/webhook${qs}`);
      const data = await res.json();
      if (!data.ok) throw new Error(data.error || "加载接口设置失败");
      s20WhState = data;
      const st = data.settings || {};
      if ($("s20WhUrl")) $("s20WhUrl").value = st.target_url || "";
      if ($("s20WhAuthType")) $("s20WhAuthType").value = st.auth_type || "none";
      if ($("s20WhHeaderName")) $("s20WhHeaderName").value = st.auth_header_name || "X-API-Key";
      if ($("s20WhToken")) {
        $("s20WhToken").value = "";
        $("s20WhToken").placeholder = st.has_auth_token ? `已设置 (${st.auth_token_masked || "***"})，留空保持不变` : "未设置";
      }
      if ($("s20WhPullKey")) {
        $("s20WhPullKey").value = "";
        $("s20WhPullKey").placeholder = st.has_pull_api_key ? `已设置 (${st.pull_api_key_masked || "***"})，留空保持不变` : "留空仅允许已登录用户拉取";
      }
      if ($("s20WhTopN")) $("s20WhTopN").value = String(st.top_n || 10);
      if ($("s20WhTimeout")) $("s20WhTimeout").value = String(st.timeout_sec || 15);
      if ($("s20WhEnabled")) $("s20WhEnabled").checked = !!st.enabled;
      if ($("s20WhAutoPush")) $("s20WhAutoPush").checked = !!st.auto_push_on_step20;
      if ($("s20WhClearToken")) $("s20WhClearToken").checked = false;
      if ($("s20WhClearPullKey")) $("s20WhClearPullKey").checked = false;
      syncWhAuthFields();

      const editable = !!data.can_edit;
      ["s20WhUrl", "s20WhAuthType", "s20WhHeaderName", "s20WhToken", "s20WhPullKey", "s20WhTopN", "s20WhTimeout",
        "s20WhEnabled", "s20WhAutoPush", "s20WhClearToken", "s20WhClearPullKey", "s20WhSave"].forEach(id => {
        const node = $(id);
        if (node) node.disabled = !editable;
      });
      if ($("s20WhPush")) $("s20WhPush").disabled = !data.can_push || !s20Data;
      if ($("s20WhPreview")) $("s20WhPreview").disabled = !s20Data;
      if ($("s20WhDownload")) $("s20WhDownload").disabled = !s20Data;
      if ($("s20WhStatus")) {
        const mode = st.enabled ? (st.auto_push_on_step20 ? "已启用 · 跑完自动推送" : "已启用 · 手动推送") : "未启用";
        $("s20WhStatus").textContent = `${mode}${editable ? "" : "（仅管理员可修改全局设置）"}`;
      }
      if ($("s20WhPullInfo")) {
        const fullUrl = `${window.location.origin}${data.pull_path || "/api/step20-voc/export"}`;
        $("s20WhPullInfo").innerHTML = `只读拉取：<code>${esc(fullUrl)}</code>`;
      }
      renderWhHistory(data.recent_pushes || []);
      if (!silent) showWhMsg("", false);
    } catch (e) {
      if (!silent) showWhMsg("加载外部接口设置失败：" + (e.message || e), true);
    }
  }

  async function saveWebhook() {
    const body = {
      enabled: !!$("s20WhEnabled")?.checked,
      auto_push_on_step20: !!$("s20WhAutoPush")?.checked,
      target_url: ($("s20WhUrl")?.value || "").trim(),
      auth_type: $("s20WhAuthType")?.value || "none",
      auth_header_name: ($("s20WhHeaderName")?.value || "X-API-Key").trim(),
      auth_token: ($("s20WhToken")?.value || "").trim(),
      pull_api_key: ($("s20WhPullKey")?.value || "").trim(),
      clear_auth_token: !!$("s20WhClearToken")?.checked,
      clear_pull_api_key: !!$("s20WhClearPullKey")?.checked,
      top_n: Number($("s20WhTopN")?.value || 10),
      timeout_sec: Number($("s20WhTimeout")?.value || 15),
    };
    showWhMsg("正在保存接口设置…", false);
    try {
      const res = await window.api("/api/step20-voc/webhook/save", { method: "POST", body });
      if (!res || !res.ok) throw new Error((res && res.error) || "保存失败");
      await loadWebhook(true);
      showWhMsg("外部接口设置已保存。", false);
    } catch (e) {
      showWhMsg("保存失败：" + (e.message || e), true);
    }
  }

  async function pushWebhookNow() {
    const file = currentFile();
    if (!file) { showWhMsg("请先选择类目配置。", true); return; }
    const btn = $("s20WhPush");
    if (btn) btn.disabled = true;
    showWhMsg("正在向外部系统推送当前类目各细分 Top10 痛点与好评 JSON…", false);
    try {
      const topN = Number($("s20WhTopN")?.value || 10);
      const res = await window.api("/api/step20-voc/webhook/push", {
        method: "POST",
        body: { config_file: file, top_n: topN },
      });
      renderWhHistory((res && res.recent_pushes) || []);
      if (res && res.ok) {
        const rec = res.record || {};
        showWhMsg(`推送成功：HTTP ${rec.status_code}，共 ${rec.subtype_count ?? 0} 个细分（Top${rec.top_n ?? topN}，${rec.elapsed_ms ?? 0}ms）。`, false);
      } else {
        showWhMsg("推送失败：" + ((res && res.error) || "目标接口返回非 2xx"), true);
      }
    } catch (e) {
      showWhMsg("推送失败：" + (e.message || e), true);
    } finally {
      if (btn) btn.disabled = !s20WhState?.can_push || !s20Data;
    }
  }

  async function previewExportJson() {
    const file = currentFile();
    const box = $("s20WhJsonBox");
    if (!file || !box) return;
    const topN = Number($("s20WhTopN")?.value || 10);
    box.hidden = false;
    box.textContent = "正在生成固定 JSON 预览…";
    try {
      const res = await fetch(`/api/step20-voc/export?file=${encodeURIComponent(file)}&top_n=${encodeURIComponent(topN)}`);
      const text = await res.text();
      if (!res.ok) throw new Error(text || `HTTP ${res.status}`);
      box.textContent = text;
    } catch (e) {
      box.textContent = "预览失败：" + (e.message || e);
    }
  }

  function downloadExportJson() {
    const file = currentFile();
    if (!file) return;
    const topN = Number($("s20WhTopN")?.value || 10);
    window.location.href = `/api/step20-voc/export?file=${encodeURIComponent(file)}&top_n=${encodeURIComponent(topN)}&download=1`;
  }

  function reset() {
    window.Step20Discovery.reset();
    s20Data = null;
    s20SelectedSubtype = "__ALL__";
    s20CatFilter = "";
    s20PrioFilter = "";
    s20OnlyAligned = false;
    s20OnlyHighPain = false;
    s20Search = "";
    if ($("s20WhJsonBox")) { $("s20WhJsonBox").hidden = true; $("s20WhJsonBox").textContent = ""; }
    showWhMsg("", false);
  }

  function bindOnce() {
    $("s20Reload")?.addEventListener("click", () => load(true));
    $("s20WebhookBtn")?.addEventListener("click", () => {
      const panel = $("s20WebhookPanel");
      if (!panel) return;
      panel.hidden = !panel.hidden;
      if (!panel.hidden) loadWebhook(false);
    });
    $("s20WhClose")?.addEventListener("click", () => {
      const panel = $("s20WebhookPanel");
      if (panel) panel.hidden = true;
    });
    $("s20WhAuthType")?.addEventListener("change", syncWhAuthFields);
    $("s20WhSave")?.addEventListener("click", saveWebhook);
    $("s20WhPush")?.addEventListener("click", pushWebhookNow);
    $("s20WhPreview")?.addEventListener("click", previewExportJson);
    $("s20WhDownload")?.addEventListener("click", downloadExportJson);
    document.querySelectorAll("#secStep20 [data-s20-tab]").forEach(btn => {
      btn.addEventListener("click", () => {
        s20Tab = btn.dataset.s20Tab || "needs";
        if (s20Data) {
          renderFilters(activeSlice(s20Data));
          renderPane();
        }
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindOnce);
  } else {
    bindOnce();
  }

  window.Step20Panel = { load, reset, loadWebhook };
})();
