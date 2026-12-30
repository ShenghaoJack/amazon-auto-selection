/* 步骤 19 全局总结。模型文本均按普通文本显示，导航和统计使用同批证据。 */
window.Step19Summary = (() => {
  const esc = value => s19Esc(value);
  const num = value => value == null ? "—" : String(value);
  const actions = ["优先验证", "保持观察", "补充对照", "核对原文"];
  let scope = null, data = null, selected = null, message = "", epoch = 0, timer = null;
  let visible = false, busy = false;
  const box = () => document.getElementById("s19SummaryView");

  function pause() {
    visible = false;
    clearTimeout(timer);
    timer = null;
    epoch++;
    busy = false;
  }
  function reset() {
    pause();
    scope = data = selected = null;
    message = "";
  }
  function context() {
    const params = {cat:scope.cat, source_id:scope.source};
    if (scope.file) params.file = scope.file;
    return params;
  }
  function open(panel, file) {
    if (scope?.cat !== panel.cat || scope?.source !== panel.source_id || scope?.file !== file) {
      reset();
      scope = {cat:panel.cat, source:panel.source_id, file};
    }
    if (visible) return;
    visible = true;
    paint();
    fetchView(Boolean(data?.pack));
  }
  function schedule() {
    clearTimeout(timer);
    if (visible && data?.progress?.state === "running")
      timer = setTimeout(() => fetchView(true), 2200);
  }
  async function fetchView(poll) {
    const request = ++epoch;
    try {
      const params = new URLSearchParams(context());
      if (poll) params.set("poll", "1");
      const result = await api("/api/step19-summary?" + params);
      if (!visible || epoch !== request) return;
      if (poll && data?.revision && result.revision !== data.revision) {
        data = null;
        selected = null;
        return fetchView(false);
      }
      const redraw = !poll || !data || result.report?.id !== data.report?.id;
      data = {...data, ...result};
      message = "";
      if (selected && data.pack) {
        const current = findCell(selected.cell);
        if (!current) selected = null;
        else if (selected.eid && !data.pack.evidence[selected.eid]) selected = {cell:current.cell.id, eid:current.cell.ids[0]};
      }
      if (!selected && data.pack?.segments.length) {
        const first = data.pack.segments.flatMap(s => s.cells).find(c => c.ids.length) || data.pack.segments[0].cells[0];
        selected = {cell:first.id, eid:first.ids[0]};
      }
      if (redraw) paint(); else updateStatus();
      schedule();
    } catch (error) {
      if (visible && epoch === request) { message = error.message; paint(); }
    }
  }
  async function generate() {
    if (busy || !data?.pack) return;
    busy = true;
    clearTimeout(timer);
    const request = ++epoch;
    message = "";
    updateStatus();
    try {
      const response = await api("/api/step19-summary/generate", {method:"POST",
        body:{...context(), revision:data.revision, previous:data.report?.id || ""}});
      if (!visible || epoch !== request) return;
      data = {...data, ...response};
      busy = false;
      paint();
      await fetchView(true);
    } catch (error) {
      if (visible && epoch === request) { busy = false; message = error.message; updateStatus(); }
    }
  }

  function head() {
    const s = data.pack.summary, q = data.pack.quality;
    return '<div class="s19ai-heading"><div><h3>AI 创新总结</h3><p>' + esc(scope.cat)
      + ' · ' + esc(q.first && q.last ? q.first + ' 至 ' + q.last : s.as_of || '日期未记录')
      + (data.model ? ' · ' + esc(data.model) : '') + '</p></div><div id="s19aiButtons"></div></div>'
      + '<div id="s19aiStatus" role="status" aria-live="polite"></div>'
      + '<div class="s19ai-counts">' + [
        [s.total,"样本商品"], [s.signal_asins,"关联新品"], [s.signal_families,"关联家族"], [s.signal_count,"属性差异"]
      ].map(([n,label]) => '<div><strong>' + esc(num(n)) + '</strong>' + label + '</div>').join("") + '</div>';
  }
  function updateStatus() {
    const status = document.getElementById("s19aiStatus");
    if (!status || !data) return;
    const p = data.progress || {}, running = p.state === "running", report = data.report;
    const stamp = report ? '上次生成 ' + String(report.created).replace("T"," ").slice(0,19) + ' · 格式 ' + report.format_version : '';
    const label = running ? '生成中' : ["failed","interrupted"].includes(p.state) ? '继续生成' : report ? '重新生成' : '生成总结';
    const buttons = document.getElementById("s19aiButtons");
    buttons.innerHTML = data.can_generate
      ? '<button type="button" data-command="generate" class="btn-sm s19ai-primary"' +
        (busy || running || !data.pack.segments.length ? ' disabled' : '') + '>' + (busy ? '正在提交' : label) + '</button>'
      : '<span class="s19ai-muted">当前账号可查看总结</span>';
    if (message) {
      status.innerHTML = esc(message) + ' <button data-command="reload" type="button" class="btn-sm btn-ghost">刷新步骤 19</button>';
    } else if (running) {
      status.textContent = (p.message || "正在生成") + ' · 已处理 ' + num(p.done ?? 0) + ' / ' + num(p.total ?? data.pack.summary.signal_count) + ' 条差异';
    } else if (p.state === "failed" || p.state === "interrupted") {
      status.textContent = [p.message, stamp].filter(Boolean).join(" · ");
    } else {
      status.textContent = stamp || "生成后可查看跨细分结论、反证和验证建议。";
    }
  }
  function findCell(id) {
    for (const segment of data.pack.segments) {
      const cell = segment.cells.find(c => c.id === id || c.ids.includes(id));
      if (cell) return {segment, cell};
    }
    return null;
  }
  function ref(id) {
    const item = data.pack.evidence[id];
    const found = findCell(id);
    if (!found) return "";
    const label = found.segment.subtype + ' · ' + (item ? item.attr + '=' + item.value : found.cell.dim);
    return '<button class="s19ai-ref" type="button" data-ref="' + esc(id) + '">' + esc(label) + '</button>';
  }
  function citation(id) {
    const found = findCell(id);
    if (!found) return "";
    const e = data.pack.evidence[id], question = data.report?.notes?.[id]?.question;
    if (!e) return '<li>' + ref(id) + '<p>' + esc(found.cell.state) + '</p></li>';
    const observed = ([hits, known, total]) => !total ? "无样本" : !known ? "属性未知"
      : hits + "/" + total + " 款命中" + (known < total ? "（" + (total - known) + " 款属性未知）" : "");
    return '<li>' + ref(id) + '<div>' + esc("老品 " + observed(e.groups.old) + " · 新品 " + observed(e.groups.new))
      + '</div>' + (question ? '<p>待验证 · ' + esc(question) + '</p>' : '')
      + (e.fact ? '<details><summary>查看样本依据</summary><p>' + esc(e.fact) + '</p><p>' + esc(e.limit) + '</p></details>' : '')
      + '</li>';
  }
  function findings() {
    const report = data.report;
    if (!report) return "";
    const es = Object.entries(data.pack.evidence);
    return '<section class="s19ai-block"><h4>结论与行动</h4><p class="s19ai-lead">' + esc(report.headline.text) + '</p><ul class="s19ai-citations">'
      + report.headline.refs.map(citation).join("") + '</ul><div class="s19ai-actions">' + actions.map(action => {
        const matches = es.filter(([,e]) => e.action === action).sort((a,b) => b[1].confirmed_families - a[1].confirmed_families);
        const id = matches[0]?.[0];
        return '<div><strong>' + esc(action) + '</strong> <span>' + matches.length + ' 条</span>' +
          (id ? '<div>' + ref(id) + '</div>' : '') + '</div>';
      }).join("") + '</div></section><section class="s19ai-block"><h4>四维变化</h4><div class="s19ai-dimensions">'
      + report.dimensions.map(d => {
        const m = data.pack.dimensions.find(row => row.dim === d.dim);
        return '<article><strong>' + esc(d.dim) + '</strong><small>' + esc(num(m?.signal_asins)) + ' 款 · '
          + esc(num(m?.signal_count)) + ' 条差异</small><p>' + esc(d.text) + '</p><ul class="s19ai-citations">'
          + d.refs.map(citation).join("") + '</ul></article>';
      }).join("") + '</div></section>';
  }
  function matrix() {
    return '<section class="s19ai-block"><h4>细分 × 四维</h4><div class="s19ai-scroll"><table class="s19ai-matrix"><thead><tr><th>产品细分</th>'
      + S19_DIMS.map(d => '<th>' + esc(d) + '</th>').join("") + '</tr></thead><tbody>'
      + data.pack.segments.map(s => '<tr><th scope="row">' + esc(s.subtype) + '<small>' + esc(s19AgeCounts(s).text) + '</small></th>'
        + s.cells.map(c => {
          const lead = data.pack.evidence[c.ids[0]];
          const detail = lead ? lead.attr + '=' + lead.value : c.state;
          return '<td><button type="button" data-ref="' + esc(c.id) + '" aria-pressed="' + (c.id === selected?.cell)
            + '"><span>' + esc(detail) + '</span><small>' + (lead ? esc(lead.action) + ' · ' + c.ids.length + ' 条' : '查看基线')
            + '</small></button></td>';
        }).join("") + '</tr>').join("") + '</tbody></table></div></section>';
  }
  function rates(groups) {
    const names = {old:"全部老品",new:"全部新品",confirmed:"成长充分",pending:"成长待核",controls:"未成长对照"};
    return '<div class="s19ai-scroll"><table class="s19ai-rates"><thead><tr><th>样本组</th>'
      + Object.values(names).map(n => '<th>' + n + '</th>').join("") + '</tr></thead><tbody>'
      + [['方案命中 / 全组',([hits,known,n]) => !n || !known ? '—' : hits + ' / ' + n + '（' + s19Pct(hits/n) + '）'],
         ['属性已知 / 全组',([,known,n]) => n ? known + ' / ' + n : '—']].map(([label,format]) =>
        '<tr><th scope="row">' + label + '</th>' + Object.keys(names).map(k => '<td>' + esc(format(groups[k])) + '</td>').join("") + '</tr>').join("")
      + '</tbody></table></div>';
  }
  function sampleRows(e) {
    return e.examples.map((x,i) => '<details class="s19ai-example"' + (i === 0 ? ' open' : '') + '><summary>'
      + esc(x.asin) + ' · ' + esc(x.status) + ' · ' + esc(x.brand || "品牌未知") + '</summary><div>'
      + s19AsinLink(x.asin) + ' · 价格 ' + esc(num(x.price)) + ' · 父体 ' + esc(x.family || "未知")
      + ' · 滚动月销量 ' + esc(num(x.sales_before)) + ' → ' + esc(num(x.sales_after)) + ' · BSR 变化 ' + esc(s19Pct(x.bsr_ratio))
      + (x.estimated_months ? ' · ' + x.estimated_months + ' 个月含低置信均分' : '') + (x.migrated ? ' · 有父体迁移' : '')
      + (x.reasons ? '<p>' + esc(x.reasons) + '</p>' : '')
      + (x.peers.length ? '<ul>' + x.peers.map(p => '<li>' + s19AsinLink(p.asin) + ' · ' + (p.same_band ? '同价带' : '其他价带')
        + ' · 价格 ' + esc(num(p.price)) + ' · ' + esc(p.value ?? "未明确") + '</li>').join("") + '</ul>' : '<p>本批缺少对照老品</p>')
      + '</div></details>').join("");
  }
  function evidenceView() {
    const found = selected && findCell(selected.cell);
    if (!found) return "";
    const {cell,segment} = found;
    const e = data.pack.evidence[selected.eid], note = data.report?.notes?.[selected.eid];
    const baseline = e ? cell.baseline.filter(b => b.attr === e.attr) : cell.baseline;
    const baseHtml = baseline.length ? '<details class="s19ai-base"' + (e ? ' open' : '') + '><summary>老品基线</summary><ul>' +
      baseline.map(b => '<li>' + esc(b.attr) + ' · ' + esc(b.top || "无正向主方案") + (b.top ? '（' + esc(num(b.top_hits))
        + '/' + esc(num(b.total)) + '，' + esc(num(b.brands)) + ' 个品牌）' : '') + ' · 已知 ' + esc(num(b.known)) + '/' + esc(num(b.total)) + '</li>').join("") + '</ul></details>' : '';
    let detail = '<section id="s19aiEvidence" class="s19ai-block" tabindex="-1"><div class="s19ai-heading"><div><h4>代表商品与对照</h4>'
      + '<p>' + esc(segment.subtype) + ' · ' + esc(cell.dim) + ' · ' + esc(num(cell.signal_asins)) + ' 款关联新品，'
      + esc(num(cell.signal_families)) + ' 个家族</p></div><button class="btn-sm btn-ghost" data-command="detail" type="button">看原明细</button></div>';
    if (!e) return detail + '<p>' + esc(cell.state) + '</p>' + baseHtml + '</section>';
    detail += '<label class="s19ai-choice">属性差异 <select id="s19aiChoice">' + cell.ids.map(id => {
      const item = data.pack.evidence[id];
      return '<option value="' + esc(id) + '"' + (id === selected.eid ? ' selected' : '') + '>'
        + esc(item.attr + '=' + item.value + ' · ' + item.action) + '</option>';
    }).join("") + '</select></label>' + (e.fact ? '<p class="s19ai-lead">' + esc(e.fact) + '</p>' : '')
      + baseHtml + rates(e.groups)
      + '<p>成长充分的命中商品来自 ' + esc(num(e.confirmed_brands)) + ' 个品牌、' + esc(num(e.confirmed_families))
      + ' 个家族。' + (e.controls.length ? '未成长对照中也出现该方案 ' + e.controls.map(s19AsinLink).join("、") + '。' : '') + '</p>'
      + (e.ai_verify ? '<p>定向核验 · ' + esc(e.ai_verify) + ' ' + esc(e.ai_evidence || '') + '</p>' : '')
      + sampleRows(e)
      + (e.brand_comparisons.length ? '<details><summary>同品牌在本细分的变化</summary><ul>' + e.brand_comparisons.map(b =>
        '<li>' + esc(b.brand + ' · ' + b.change_type + ' · ' + b.old_val + ' → ' + b.new_val) + '</li>').join("") + '</ul></details>' : '')
      + '</section>';
    if (note) detail += '<section class="s19ai-block s19ai-next"><h4>下一步验证</h4><dl>' +
      [['处理建议',e.action],['待验证问题',note.question],['证据限制',e.limit],['验证办法',note.test],['推翻条件',note.stop_if]]
      .filter(([,v]) => v).map(([k,v]) =>
        '<dt>' + k + '</dt><dd>' + esc(v) + '</dd>').join("") + '</dl></section>';
    return detail;
  }
  function paint() {
    if (!visible) return;
    const el = box();
    if (!data?.pack) {
      el.innerHTML = '<div role="status" class="s19ai-block">' + esc(message || "正在读取本批证据…")
        + (message ? ' <button type="button" data-command="reload" class="btn-sm btn-ghost">刷新步骤 19</button>' : '') + '</div>';
    } else {
      el.innerHTML = head() + findings() + matrix() + '<div id="s19aiSelected">' + evidenceView() + '</div>';
      updateStatus();
    }
    el.onclick = click;
    el.onchange = event => { if (event.target.id === "s19aiChoice") choose(event.target.value, false); };
  }
  function choose(id, scroll) {
    const found = findCell(id);
    if (!found) return;
    selected = {cell:found.cell.id, eid:data.pack.evidence[id] ? id : found.cell.ids[0]};
    box().querySelectorAll(".s19ai-matrix [data-ref]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.ref === selected.cell)));
    document.getElementById("s19aiSelected").innerHTML = evidenceView();
    if (scroll) document.getElementById("s19aiEvidence")?.focus();
    else document.getElementById("s19aiChoice")?.focus({preventScroll:true});
  }
  function click(event) {
    const b = event.target.closest("button");
    if (!b) return;
    if (b.dataset.ref) return choose(b.dataset.ref, true);
    if (b.dataset.command === "generate") return generate();
    if (b.dataset.command === "reload") return loadStep19(true);
    if (b.dataset.command === "refresh") return fetchView(false);
    if (b.dataset.command === "detail") {
      const {segment,cell} = findCell(selected.cell);
      s19OpenSummaryEvidence(segment.subtype, cell.dim, data.pack.evidence[selected.eid]);
    }
  }
  return {open, pause, reset};
})();
