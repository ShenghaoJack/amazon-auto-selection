/* Live Step18 panel. The server owns every effective value and history entry. */
window.Step18Panel = (() => {
  let host, options, data = null, file = "", generation = 0;
  let proposal = null, active = false;
  let selectedChanges = null, pagedPreview = null;
  let gridData = null, gridPage = 0, gridSearch = "", gridOnlyChanged = false, activeSugAttr = "";
  let selectedSugVals = new Set(), sugValFilter = "", sugAsinExpanded = false;
  let attrList = [], quickOnly = false, mergeTarget = "", gridRequest = 0;
let chatPending = null, activeChatJobId = "", chatSending = false, chatPollTimer = null;
const __s18SugAdopted = new Set();
const __s18SugRejudge = new Set();
const __s18SugEdits = new Map();
const S18_DEFAULT_SUGGEST_PROMPT = "请先对当前步骤18标准化结果做一轮全面诊断并给出建议（mode 必须为 advise，不要改表、不要生成修改预览）：\n"
  + "1）逐属性检查全量唯一值：单位/写法格式不统一、同义或粒度混杂可归并、重复/异常取值、空值及「未明确」缺口，以及可能错判的取值；\n"
  + "2）对高基数复合多选列（带 atomic_tokens 的属性，如安全防护设计/控制方式/告警提醒/密封防潮设计），优先输出 atom_maps（原子词级归并，空串表示移除噪声项），由系统确定性展开覆盖全部组合值并去重排序，保证同批 100% 自洽；\n"
  + "3）严守质量红线：①禁止无依据把泛称升级为具体结构或产品形态（如防卡粮≠宽出粮口、多宠共用≠多宠独立喂食器）；②禁止把语义不同的词硬塞进近似闭集（如漏餐提醒≠缺粮告警）；③禁止跨物理概念硬换算（如保鲜时长混入单猫满桶可喂天数不可按24小时换算），这类异常值应放入 rejudge_requests 或标待人工确认；\n"
  + "4）检查步骤17三次标注存在分歧、有视觉补充或原文证据不足的商品，指出建议逐行核查的属性与范围（确认后将结合标题、五点描述和全部图片链接多模态重判）；\n"
  + "5）按「一个属性一条建议」把结构化建议写入 suggestions 数组（attribute=属性名、text=建议文本/边界、可带 atom_maps / value_maps / cell_edits / rejudge_requests）；顶层 atom_maps/value_maps/cell_edits/rejudge_requests/delete_rows 保持为空；最后提示我确认后回复「按上面执行」。回复使用严格 JSON。";
  const GRID_PAGE_SIZE = 100;
  const exportingFiles = new Set();
  let loadPromise = null, loadFile = "";
  let exportTimer = null;
  function completionMessage() {
    const ready=data?.ready && !data.stale && data.export?.filename && !data.export.stale;
    return ready?"导出完成，可以继续运行步骤18。":"导出已完成，但当前版本或输入已变化，请重新导出后再运行步骤18。";
  }
  function exportIndicator(running, message) {
    const label=q("#s18OutputStatus");
    label.setAttribute("role", "status");label.setAttribute("aria-live", "polite");
    label.setAttribute("aria-busy", String(running));
    if(message)label.textContent=message;
    if(running)q("#s18Export").textContent="正在导出，请稍候…";
    else updateExportButton();
    if(running)q("#s18Download").hidden=true;
  }
  async function pollExport(selectedFile, wasRunning=false, failedMessage="") {
    clearTimeout(exportTimer);
    try {
      const state=await options.api(`/api/std-workspace/export-status?file=${encodeURIComponent(selectedFile)}`);
      if(selectedFile!==options.getFile())return;
      if(state.status==="running" || state.status==="unknown") {
        exportingFiles.add(selectedFile);exportIndicator(true,state.message||"正在导出交付，请等待完成后再运行步骤18。");controls();
        exportTimer=setTimeout(()=>pollExport(selectedFile,true,failedMessage),2000);return true;
      }
      exportingFiles.delete(selectedFile);exportIndicator(false);controls();
      if(wasRunning){
        await load();
        // ★ 2026-11-12: 优先显示**真实错误**（导出接口抛出的原因），
        //   不要再被兜底文案「操作已中断，请重新导出。」覆盖掉 ——
        //   那样用户只看得到一句笼统提示，永远不知道是"流水线在跑"还是"任务占用"。
        const code=state.status;
        const detail=state.error || failedMessage ||
          (code==="idle" ? "导出没有真正开始（可能有任务占用、流水线正在运行，或被中断）" :
           code==="interrupted" ? "导出进程已中断" : "操作未完成");
        const message=code==="complete"?completionMessage()
          :`导出未完成：${detail}${/[。.!！]$/.test(detail)?"":"。"}请重新导出。`;
        exportIndicator(false,message);notice(message,code!=="complete");
        options.toast?.(message,code==="complete"?"ok":"err");
      }
      return false;
    } catch(e) {
      if(selectedFile!==options.getFile())return;
      if(wasRunning){exportIndicator(true,"暂时无法确认导出状态，请勿启动步骤18，正在重新检查…");exportTimer=setTimeout(()=>pollExport(selectedFile,true,failedMessage),3000);return true;}
      throw e;
    }
  }
  let expandedShell = null, expandedShellHome = null;
  let attrRowIndexVersion = "", attrRowIndexCache = new Map();
  let mergeControlsRaf = 0, lastChatSig = "", foldedChatHtml = new Map();
  const q = s => {
    const found = host.querySelector(s);
    if (found) return found;
    if (!expandedShell) return null;
    // 放大时 #s18ExcelWorkspace 被临时移到 body；querySelector 不包含元素自身，
    // 必须先 matches 再查后代，否则“还原对话”/Esc 找不到这个根节点而失效。
    if (expandedShell.matches && expandedShell.matches(s)) return expandedShell;
    return expandedShell.querySelector(s);
  };
  const qa = s => {
    const res = [...host.querySelectorAll(s)];
    if (expandedShell) {
      if (expandedShell.matches && expandedShell.matches(s)) res.push(expandedShell);
      res.push(...expandedShell.querySelectorAll(s));
    }
    return res;
  };
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const kinds = {import:"导入原始标注",merge:"同义归并",reannotate:"按要求重判",std_plan:"按标准值方案表标准化",redefine_product_type:"全属性归纳产品类型",audit:"二审「否」依据",delete_row:"删除商品行",delete_rows_value:"按属性值删除商品",delete_attribute:"删除属性列",rename_attribute:"重命名属性",undo:"仅撤销某次操作",rollback:"恢复历史版本",dsh_chat:"DeepSeek CLI对话标准化",manual_edit:"表格手改单元格"};
  function timingText(t) {
    if(!t || typeof t!=="object")return "";
    const fmt=ms=>`${(Number(ms)/1000).toFixed(2)}秒`;
    const parts=[];
    if(Number.isFinite(t.prepare))parts.push(`提交准备 ${fmt(t.prepare)}`);
    if(Number.isFinite(t.processing))parts.push(`后台处理 ${fmt(t.processing)}`);
    if(Number.isFinite(t.model_cumulative))parts.push(`模型调用累计 ${fmt(t.model_cumulative)}（${t.model_calls||0}次；并发时可超过后台耗时）`);
    if(Number.isFinite(t.apply))parts.push(`应用 ${fmt(t.apply)}`);
    if(Number.isFinite(t.refresh))parts.push(`后台刷新 ${fmt(t.refresh)}`);
    return parts.join(" · ");
  }
  function historyContent(v) {
    const selected=v.selected_attributes||[], affected=v.affected_attributes||[];
    const names=selected.length?selected:affected;
    const tags=Object.entries(v.selected_values||{}).filter(([,values])=>Array.isArray(values)&&values.length)
      .map(([name,values])=>`${name}：${values.map(x=>x===""?"（空）":x).join("、")}`).join("；");
    const text=String(v.requirement||"");
    const requirement=text.length>160?`<details><summary>查看完整处理要求</summary><p style="white-space:pre-wrap;overflow-wrap:anywhere">${esc(text)}</p></details>`:`<p style="white-space:pre-wrap;overflow-wrap:anywhere">处理要求：${esc(text||"未记录")}</p>`;
    const changes=Object.entries(v.value_changes||{}).flatMap(([name,items])=>items.map(x=>`${name}：${x.before||"（空）"} → ${x.after||"（空）"}${x.before===x.after?"（来源或依据更新）":""} ×${x.count}`));
    return `${names.length?`<p>${selected.length?"处理属性":"涉及属性"}：${esc(names.join("、"))}</p>`:""}${tags?`<p>选中取值：${esc(tags)}</p>`:""}${requirement}${v.omitted_cells?`<p>部分应用：${v.changed_cells}格已应用，${v.omitted_cells}格未应用</p>`:""}${changes.length?`<details><summary>实际涉及的取值（${changes.length}组）</summary><p style="white-space:pre-wrap;overflow-wrap:anywhere">${changes.map(esc).join("<br>")}</p></details>`:""}`;
  }
  function notice(text, error = false) {
    q("#s18Message").hidden = false;
    q("#s18Message").classList.toggle("s18-error", error);
    q("#s18Message").textContent = text;
  }
  function invalidate() {
    const preview = q("#s18Preview");
    preview.hidden = true;
    if (pagedPreview?.quick) {
      q("#s18Message").before(preview);
      q("#s18ExcelWorkspace").classList.remove("is-merging");
      q("#s18Cancel").textContent = "取消";
      q("#s18Apply").textContent = "确认应用";
      jumpToArea("s18QuickDesk");
    }
    proposal = null;
    selectedChanges = null;
    pagedPreview = null;
  }
  function body(extra = {}) { return {config_file:file, expected_version:data?.version, ...extra}; }
  async function post(action, extra = {}) {
    const selectedFile = file;
    const result = await options.api("/api/std-workspace/" + action, {method:"POST",body:body(extra)});
    if (selectedFile !== options.getFile()) throw new Error("所选任务已切换，本次响应已忽略");
    return result;
  }
  function controls() {
    const exporting=exportingFiles.has(file);
    qa("button,input,textarea,select").forEach(el => { el.disabled = active || exporting || el.dataset.unavailable === "true"; });
    // 已持久化采纳的建议是锁定只读的；controls() 的全局禁用/启用不能把它们的 locked 状态重新打开。
    qa("#s18ChatLog .is-locked input, #s18ChatLog .is-locked textarea, #s18ChatLog .is-locked button").forEach(el => { el.disabled = true; });
    q("#s18Reload").disabled = chatSending;
    q("#s18GridRefresh").disabled = active || exporting || chatSending;
    if (!active && !exporting) {
      if (q("#s18Export")) q("#s18Export").disabled = !data?.ready || data.stale || !!(data.export?.filename && !data.export.stale);
      const redefineBtn = q("#s18RedefineProductType");
      if (redefineBtn) redefineBtn.disabled = !data?.ready || data.stale || !data?.attributes?.length;
      const chatSendBtn = q("#s18ChatSend");
      if (chatSendBtn) chatSendBtn.disabled = !data?.ready || data.stale || chatSending || (gridData && !gridData.dsh_available);
      const chatSuggestBtn = q("#s18ChatSuggest");
      if (chatSuggestBtn) chatSuggestBtn.disabled = !data?.ready || data.stale || chatSending || (gridData && !gridData.dsh_available);
      const chatResetBtn = q("#s18ChatReset");
      if (chatResetBtn) chatResetBtn.disabled = !data?.ready || chatSending;
      qa("[data-chat-apply]").forEach(btn => { btn.disabled = !data?.ready || data.stale || !chatPending?.id || chatSending; });
      const copyAllBtn = q("#s18CopyAllSuggestions");
      if (copyAllBtn) copyAllBtn.disabled = !gridData?.columns?.length;
      if(pagedPreview && (!pagedPreview.valid || (pagedPreview.total>0 && !pagedPreview.selectedCount)) && q("#s18Apply"))q("#s18Apply").disabled=true;
    }
    updateMergeControls();
    if (pagedPreview?.quick) {
      q("#s18Export").disabled = true;
      q("#s18RedefineProductType").disabled = true;
      q("#s18ResumeClassification").disabled = true;
    }
    updateExportButton();
  }
  function updateExportButton() {
    if(exportingFiles.has(file)) { q("#s18Export").textContent="正在导出，请稍候…"; return; }
    const exported=data?.export;
    q("#s18Export").textContent=exported?.filename ? (exported.stale ? "重新导出交付" : "当前结果已导出") : "确认当前结果并导出交付";
  }
  function render() {
    if (q("#stdStatusHint")) q("#stdStatusHint").textContent = data?.ready ? `${data.row_count}件商品 · ${data.attributes.length}个属性 · 当前版本 ${data.version.slice(0,9)}${data.stale?" · 上游已变化":""}` : "等待步骤17输入";
    const exported = data?.export;
    if(!exportingFiles.has(file) && q("#s18OutputStatus")) q("#s18OutputStatus").textContent = exported?.filename ? (exported.stale?(exported.exists===false?"交付文件不存在，请重新导出。":"已有交付与当前版本不一致，请重新导出。"): `已导出当前版本，可继续运行步骤18：${exported.filename}`) : "尚未导出当前版本。";
    if (q("#s18Download")) {
      q("#s18Download").hidden = !exported?.filename || exported.stale;
      if(exported?.filename) q("#s18Download").href = `/api/download?file=${encodeURIComponent(file)}&step=18&name=${encodeURIComponent("18_标准化/"+exported.filename)}`;
      else q("#s18Download").removeAttribute("href");
    }
    if (q("#s18History")) {
      q("#s18History").innerHTML = (data?.history || []).map(v => `<div class="s18-history-item"><div class="s18-row s18-between"><strong>${esc(kinds[v.kind] || v.kind)} · ${esc(v.version.slice(0,9))} · ${v.changed_cells}格${v.changed_rows?` · ${v.changed_rows}行`:""}${v.changed_columns?` · ${v.changed_columns}列`:""}</strong><span class="s18-row">${v.can_undo?`<button class="btn-sm btn-ghost" data-restore="${esc(v.version)}" data-selective="yes">仅撤销本次</button>`:""}${v.parent?`<button class="btn-sm btn-ghost" data-restore="${esc(v.version)}" data-selective="no">恢复到此操作前</button>`:""}</span></div>${historyContent(v)}</div>`).join("") || '<p class="s18-help">尚无操作记录。</p>';
      qa("[data-restore]").forEach(el => el.onclick = () => restore(el.dataset.restore, el.dataset.selective === "yes"));
    }
    controls();
  }
  function taxonomyHtml(taxonomy, correctionReport) {
    let html = "";
    if (taxonomy && Array.isArray(taxonomy.types) && taxonomy.types.length) {
      const keys = (taxonomy.key_attributes || []).join("、") || "自动识别";
      const hasHier = Boolean(taxonomy.has_hierarchy) || taxonomy.types.some(t => t.parent_type && t.parent_type !== t.name);
      if (hasHier) {
        const rows = taxonomy.types.map((t, i) => `<tr>
          <td>P${esc(t.priority ?? (i + 1))}</td>
          <td><strong>${esc(t.parent_type || t.name)}</strong></td>
          <td>${esc(t.name)}</td>
          <td>${t.count != null ? t.count : "—"}</td>
          <td>${esc(t.criteria || "")}</td>
        </tr>`).join("");
        html += `<details open><summary>全属性归纳二级产品类型体系（${taxonomy.types.length} 个细分 · 关键属性：${esc(keys)}）</summary>`
          + (taxonomy.rationale ? `<p class="s18-help">${esc(taxonomy.rationale)}</p>` : "")
          + `<div class="s18-table-wrap"><table class="s18-table"><thead><tr><th>优先级</th><th>一级产品大类</th><th>二级产品细分类型</th><th>商品数</th><th>判定边界</th></tr></thead><tbody>${rows}</tbody></table></div></details>`;
      } else {
        const items = taxonomy.types.map(t =>
          `<li><b>${esc(t.name)}</b>${t.count != null ? `（${t.count} 个商品）` : ""} — ${esc(t.criteria || "")}</li>`
        ).join("");
        html += `<details open><summary>重新定义的产品类型体系（${taxonomy.types.length} 类 · 依据关键属性：${esc(keys)}）</summary>`
          + (taxonomy.rationale ? `<p class="s18-help">${esc(taxonomy.rationale)}</p>` : "")
          + `<ol>${items}</ol></details>`;
      }
    }
    if (correctionReport && typeof correctionReport === "object") {
      const trans = (correctionReport.top_transitions || []).map(tr =>
        `<tr><td>${esc(tr.before)}</td><td>${esc(tr.after_major)}${correctionReport.has_hierarchy ? ` / <strong>${esc(tr.after_subtype)}</strong>` : ""}</td><td>${tr.count}</td></tr>`
      ).join("");
      const samples = (correctionReport.sample_corrections || []).slice(0, 30).map(s =>
        `<tr><td>${esc(s.row_id)}${s.asin ? `<br><span class="s18-help">${esc(s.asin)}</span>` : ""}</td><td>${esc(s.title)}</td><td>${esc(s.before)} → <strong>${esc(s.after_major)}</strong>${correctionReport.has_hierarchy ? ` / ${esc(s.after_subtype)}` : ""}</td><td>${esc(s.basis)}</td></tr>`
      ).join("");
      html += `<div class="s18-corr-box"><details open><summary>与原「产品类型」的纠偏对比报告（共纠偏 ${correctionReport.changed_rows || 0} / ${correctionReport.total_rows || 0} 行）</summary>`
        + (trans ? `<p class="s18-help">分类流向汇总（前30组）：</p><div class="s18-table-wrap"><table class="s18-table"><thead><tr><th>原产品类型</th><th>新产品大类 / 细分类型</th><th>商品数</th></tr></thead><tbody>${trans}</tbody></table></div>` : "")
        + (samples ? `<details style="margin-top:8px"><summary>查看纠偏明细样本（前 ${Math.min(30, (correctionReport.sample_corrections || []).length)} 条）</summary><div class="s18-table-wrap"><table class="s18-table"><thead><tr><th>行号 / ASIN</th><th>商品标题</th><th>原分类 → 新分类</th><th>判定依据</th></tr></thead><tbody>${samples}</tbody></table></div></details>` : "")
        + `</details></div>`;
    }
    return html;
  }
  function showProposal(result) {
    pagedPreview = null;
    proposal = result;
    const patches=result.patches || [], cells=patches.filter(p=>p.type==="cell"), defs=patches.filter(p=>p.type==="definition"), rows=patches.filter(p=>p.type==="row"), columns=patches.filter(p=>p.type==="attribute");
    const selective=cells.length>0 && !["undo","rollback"].includes(result.kind);
    const unavailable=new Set(result.unavailable_rows || []);
    const missingAttributes=new Set(result.unavailable_attributes || []);
    const unavailableCell=p=>unavailable.has(p.row_id)||missingAttributes.has(p.attribute);
    selectedChanges=selective?new Set(cells.map((p,i)=>unavailableCell(p)?null:i).filter(i=>i!==null)):null;
    q("#s18Preview").hidden=false;
    const plan=result.plan || [];
    const planDetails=plan.map((op,i)=>`<li>${esc(op.type)}${op.method?` · ${esc(op.method)}`:""}${op.unit?` · 目标单位 ${esc(op.unit)}`:""}：${Object.entries(op.counts||{}).map(([name,c])=>`${esc(name)} ${c.matched}格命中，${c.changed}格修改，${c.unchanged}格未改`).join("；")}${op.requirement?`<br><span class="s18-help">要求：${esc(op.requirement)}</span>`:""}${op.mappings?`<br><span class="s18-help">${esc(Object.entries(op.mappings).flatMap(([name,items])=>Object.entries(items).map(([from,to])=>`${name}：${from || "空值"} → ${to}`)).join("；"))}</span>`:""}</li>`).join("");
    const scope=Object.entries(result.scope_counts||{}).map(([name,count])=>`${esc(name)} ${count}格`).join(" · ");
    q("#s18PreviewContent").innerHTML = `<p>${esc(result.requirement)}</p><p class="s18-help">${cells.length}格实际修改 · ${defs.length}项词表/映射调整${result.reviewed_rows!==undefined?` · 已选择${result.reviewed_rows}行`:""}</p>`
      + (scope?`<p class="s18-help">选中范围：${scope}</p>`:"")
      + taxonomyHtml(result.taxonomy, result.correction_report)
      + (planDetails?`<details open><summary>识别的处理计划（${plan.length}项）</summary><ol>${planDetails}</ol></details>`:"")
      + (unavailable.size?`<p class="s18-help">有 ${unavailable.size} 个商品行已删除，涉及的修改已自动取消选择，不会应用。其他冲突仍需重新预览。</p>`:"")
      + (missingAttributes.size?`<p class="s18-help">属性已删除：${esc([...missingAttributes].join("、"))}。相关修改已自动取消选择，其他属性仍可应用。</p>`:"")
      + (rows.length?`<p>商品行变更：${rows.map(p=>`${p.after?"恢复":"删除"}第 ${esc(p.row_id)} 行（全部属性）`).join("；")}</p>`:"")
      + (columns.length?`<p>属性列变更：${columns.map(p=>`${p.after?"恢复":"删除"} ${esc(p.attribute)}`).join("；")}</p>`:"")
      + (cells.length?`<div id="s18ChangeControls">${selective?'<p id="s18SelectedCount" class="s18-help" aria-live="polite"></p><div class="s18-row"><label>查找行号、属性或取值 <input id="s18ChangeSearch" type="search" placeholder="例如 593"></label><button type="button" class="btn-sm btn-ghost" id="s18SelectAll">全选筛选结果</button><button type="button" class="btn-sm btn-ghost" id="s18SelectNone">取消筛选结果</button></div>':'<p class="s18-help">回滚操作需要整体应用。</p>'}</div><div class="s18-table-wrap"><table class="s18-table"><thead><tr>${selective?'<th>应用</th>':""}<th>商品行 / 属性</th><th>修改前 → 后</th><th>来源与依据</th></tr></thead><tbody id="s18ChangeRows"></tbody></table></div><div class="s18-row"><button type="button" class="btn-sm btn-ghost" id="s18ChangePrev">上一页</button><span id="s18ChangePage" class="s18-help"></span><button type="button" class="btn-sm btn-ghost" id="s18ChangeNext">下一页</button></div>`:rows.length||columns.length?'':'<p class="s18-help">本次未发现需要改写的值；确认后仍会记录复核过程。</p>')
      + (defs.length?`<details><summary>词表 / 同义映射调整（${defs.length}项）</summary><pre style="white-space:pre-wrap;overflow-wrap:anywhere">${esc(JSON.stringify(defs,null,2))}</pre></details>`:"")
      + ((result.warnings || []).length?`<details><summary>待复核说明（${result.warnings.length}项，点条目看依据与原文）</summary>${result.warnings.slice(0,40).map(w=>{const detail=[w.proposed_value?`模型给出的值：${esc(w.proposed_value)}`:"",w.basis?`模型写的依据：${esc(w.basis)}`:"",w.claimed_source?`它自称的来源：${esc(w.claimed_source)}`:"",w.source_text?`该字段原文：${esc(w.source_text)}`:""].filter(Boolean).join("<br>");return `<details class="s18-warn"><summary class="s18-help">${esc(w.row_id)} · ${esc(w.attribute)}：${esc(w.reason)}</summary><div class="s18-help" style="padding:6px 0 8px 14px">${detail||"没有更多细节"}</div></details>`;}).join("")}</details>`:"");
    if(cells.length){
      let page=0; const pageSize=50;
      const filtered=()=>{const term=(q("#s18ChangeSearch")?.value||"").trim().toLowerCase();return cells.map((p,i)=>({p,i})).filter(({p})=>!term||[p.row_id,p.attribute,p.before.value,p.after.value,p.after.basis].some(v=>String(v??"").toLowerCase().includes(term)));};
      const draw=()=>{const rows=filtered(), pages=Math.max(1,Math.ceil(rows.length/pageSize));page=Math.min(page,pages-1);
        q("#s18ChangeRows").innerHTML=rows.slice(page*pageSize,(page+1)*pageSize).map(({p,i})=>`<tr>${selective?`<td><input type="checkbox" data-change-index="${i}" data-unavailable="${unavailableCell(p)}" aria-label="应用第 ${esc(p.row_id)} 行 ${esc(p.attribute)}" ${selectedChanges.has(i)?"checked":""} ${unavailableCell(p)?"disabled":""}></td>`:""}<td>${esc(p.row_id)} · ${esc(p.attribute)}${unavailableCell(p)?`<br><span class="s18-help">${missingAttributes.has(p.attribute)?"属性已删除":"商品行已删除"}，不应用</span>`:selective?`<br><button type="button" class="btn-sm btn-ghost" data-delete-row="${esc(p.row_id)}">删除整行</button>`:""}</td><td>${esc(p.before.value)} → ${esc(p.after.value)}${p.before.value===p.after.value?"（来源或依据更新）":""}</td><td>${esc(p.after.source)}<br>${esc(p.after.basis)}</td></tr>`).join("") || `<tr><td colspan="${selective?4:3}">没有匹配的修改</td></tr>`;
        q("#s18ChangePage").textContent=`第 ${page+1} / ${pages} 页 · 筛选出 ${rows.length} 格`;q("#s18ChangePrev").disabled=page===0;q("#s18ChangeNext").disabled=page>=pages-1;
        if(selective){q("#s18SelectedCount").textContent=`已选择 ${selectedChanges.size} / ${cells.length} 格；未显示的已选项也会应用。部分应用时词表按实际结果更新。`;qa("[data-change-index]").forEach(el=>el.onchange=()=>{const i=Number(el.dataset.changeIndex);el.checked?selectedChanges.add(i):selectedChanges.delete(i);draw();});qa("[data-delete-row]").forEach(el=>el.onclick=()=>deleteRow(el.dataset.deleteRow));}
      };
      q("#s18ChangePrev").onclick=()=>{page--;draw();};q("#s18ChangeNext").onclick=()=>{page++;draw();};
      if(selective){q("#s18ChangeSearch").oninput=()=>{page=0;draw();};q("#s18SelectAll").onclick=()=>{filtered().forEach(({p,i})=>{if(!unavailableCell(p))selectedChanges.add(i);});draw();};q("#s18SelectNone").onclick=()=>{filtered().forEach(({i})=>selectedChanges.delete(i));draw();};}
      draw();
    }
  }
  async function showPagedJob(jobId, quick = false) {
    const epoch=generation;
    const first=await post("preview-page",{job_id:jobId,page:0,term:"",selection_rules:[]});
    if(epoch!==generation)return;
    const result=first.result, noncells=result.non_cell_patches||[];
    // Structural rollback/delete previews retain the existing complete flow.
    if(noncells.some(p=>p.type==="row" || p.type==="attribute")) {
      const job=await options.api(`/api/std-workspace/job?file=${encodeURIComponent(file)}&id=${encodeURIComponent(jobId)}`);
      if(epoch!==generation)return;
      if(job.status!=="done")throw new Error("任务状态已变化，请重新加载");
      showProposal(job.result);return;
    }
    if (quick && (!first.total || result.base_version !== data.version)) {
      throw Error("没有可应用的修改或版本已变化，请刷新后重试。");
    }
    const state={jobId, quick, rules:[], page:0, term:"", seq:0, valid:true, total:first.total, selectedCount:first.selected_count, timer:null};
    pagedPreview=state;proposal=result;selectedChanges=null;
    if (quick) {
      q("#s18ChatStream").prepend(q("#s18Preview"));
      q("#s18ExcelWorkspace").classList.add("is-merging");
      q("#s18Cancel").textContent = "返回调整";
    }
    q("#s18Preview").hidden=false;
    const plan=(result.plan||[]).map(op=>`<li>${esc(op.type)}${op.method?` · ${esc(op.method)}`:""}${op.unit?` · 目标单位 ${esc(op.unit)}`:""}：${Object.entries(op.counts||{}).map(([name,c])=>`${esc(name)} ${c.matched}格命中，${c.changed}格修改，${c.unchanged}格未改`).join("；")}${op.requirement?`<br><span class="s18-help">要求：${esc(op.requirement)}</span>`:""}${op.mappings?`<br><span class="s18-help">${esc(Object.entries(op.mappings).flatMap(([name,items])=>Object.entries(items).map(([from,to])=>`${name}：${from||"空值"} → ${to}`)).join("；"))}</span>`:""}</li>`).join("");
    const scope=Object.entries(result.scope_counts||{}).map(([name,count])=>`${esc(name)} ${count}格`).join(" · ");
    const defs=noncells.filter(p=>p.type==="definition");
    const warnings=(result.warnings||[]).map(w=>{const detail=[w.proposed_value?`模型给出的值：${esc(w.proposed_value)}`:"",w.basis?`模型写的依据：${esc(w.basis)}`:"",w.claimed_source?`它自称的来源：${esc(w.claimed_source)}`:"",w.source_text?`该字段原文：${esc(w.source_text)}`:""].filter(Boolean).join("<br>");return `<details class="s18-warn"><summary class="s18-help">${esc(w.row_id)} · ${esc(w.attribute)}：${esc(w.reason)}</summary><div class="s18-help">${detail||"没有更多细节"}</div></details>`;}).join("");
    const overview = quick
      ? `<p><strong>${esc(result.requirement)}</strong></p><p class="s18-help">无需 AI 重判。确认后，修改的单元格将清空来源，依据改为统一记录。原标注保留在历史版本中。</p>`
      : `<p>${esc(result.requirement)}</p><p class="s18-help">${first.total}格实际修改 · ${defs.length}项词表/映射调整${result.reviewed_rows!==undefined?` · 已选择${result.reviewed_rows}行`:""}</p>`
      +(scope?`<p class="s18-help">选中范围：${scope}</p>`:"")
      +taxonomyHtml(result.taxonomy)
      +(plan?`<details open><summary>识别的处理计划（${(result.plan||[]).length}项）</summary><ol>${plan}</ol></details>`:"");
    q("#s18PreviewContent").innerHTML = overview
      +`<p id="s18Unavailable" class="s18-help"></p>`
      +(first.total?`<p id="s18SelectedCount" class="s18-help" aria-live="polite"></p><div class="s18-row"><label>查找行号、属性或取值 <input id="s18ChangeSearch" type="search" placeholder="例如 593"></label><button type="button" class="btn-sm btn-ghost" id="s18SelectAll">全选筛选结果</button><button type="button" class="btn-sm btn-ghost" id="s18SelectNone">取消筛选结果</button></div><div class="s18-table-wrap"><table class="s18-table"><thead><tr><th>应用</th><th>${quick ? "商品行 / ASIN" : "商品行 / 属性"}</th><th>修改前 → 后</th><th>${quick ? "原来源与依据" : "来源与依据"}</th></tr></thead><tbody id="s18ChangeRows"></tbody></table></div><div class="s18-row"><button type="button" class="btn-sm btn-ghost" id="s18ChangePrev">上一页</button><span id="s18ChangePage" class="s18-help"></span><button type="button" class="btn-sm btn-ghost" id="s18ChangeNext">下一页</button></div>`:'<p class="s18-help">本次未发现需要改写的值；确认后仍会记录复核过程。</p>')
      +(defs.length?`<details><summary>词表 / 同义映射调整（${defs.length}项）</summary><pre style="white-space:pre-wrap;overflow-wrap:anywhere">${esc(JSON.stringify(defs,null,2))}</pre></details>`:"")
      +(result.warning_count?`<details><summary>待复核说明（${result.warning_count}项，显示前40项）</summary>${warnings}</details>`:"");
    const asins = quick ? new Map(gridData.rows.map(r => [String(r.row_id), r.asin])) : null;
    function changeRow({index, patch:p, selected, available}) {
      const start = `<tr><td><input type="checkbox" data-page-index="${index}" data-unavailable="${!available}" aria-label="应用第 ${esc(p.row_id)} 行 ${esc(p.attribute)}" ${selected?"checked":""} ${available?"":"disabled"}></td>`;
      if (quick) {
        const evidence = [p.before.source, p.before.basis].filter(Boolean).join(" · ");
        return start + `<td>${esc(p.row_id)} · ${esc(asins.get(String(p.row_id)) || "—")}</td>
          <td>${esc(p.before.value || "(空)")} → <strong class="s18-can-merge">${esc(p.after.value)}</strong></td>
          <td>${esc(evidence || "—")}</td></tr>`;
      }
      return start + `<td>${esc(p.row_id)} · ${esc(p.attribute)}${available?`<br><button type="button" class="btn-sm btn-ghost" data-delete-row="${esc(p.row_id)}">删除整行</button>`:'<br><span class="s18-help">商品行或属性已删除，不应用</span>'}</td><td>${esc(p.before.value)} → ${esc(p.after.value)}${p.before.value===p.after.value?"（来源或依据更新）":""}</td><td>${esc(p.after.source)}<br>${esc(p.after.basis)}</td></tr>`;
    }
    function draw(response) {
      if(pagedPreview!==state)return;
      state.page=response.page;state.total=response.total;state.selectedCount=response.selected_count;state.valid=true;
      const unavailable=response.result.unavailable_rows||[], missing=response.result.unavailable_attributes||[];
      q("#s18Unavailable").textContent=[unavailable.length?`${unavailable.length}个商品行已删除，相关修改不应用。`:"",missing.length?`属性已删除：${missing.join("、")}。`:""].filter(Boolean).join(" ");
      if(response.total){
        if (quick) q("#s18Apply").textContent = `确认统一 ${response.selected_count} 行`;
        q("#s18SelectedCount").textContent = quick
          ? `已选 ${response.selected_count} / ${response.total} 行（含其他页）。取消勾选可保留原值。`
          : `已选择 ${response.selected_count} / ${response.total} 格；未显示的已选项也会应用。部分应用时词表按实际结果更新。`;
        q("#s18ChangeRows").innerHTML = response.items.map(changeRow).join("") || '<tr><td colspan="4">没有匹配的修改</td></tr>';
        q("#s18ChangePage").textContent=`第 ${response.page+1} / ${response.pages} 页 · 筛选出 ${response.matched} 格`;
        q("#s18ChangePrev").dataset.unavailable=String(response.page===0);q("#s18ChangeNext").dataset.unavailable=String(response.page>=response.pages-1);
        qa("[data-page-index]").forEach(el=>el.onchange=()=>{state.rules.push({kind:"cell",index:Number(el.dataset.pageIndex),selected:el.checked});refresh();});
        qa("[data-delete-row]").forEach(el=>el.onclick=()=>deleteRow(el.dataset.deleteRow));
      }
      controls();
    }
    async function refresh() {
      const seq=++state.seq;state.valid=false;controls();
      try {
        const response=await post("preview-page",{job_id:jobId,page:state.page,term:state.term,selection_rules:state.rules});
        if(pagedPreview===state && seq===state.seq)draw(response);
      } catch(e) { if(pagedPreview===state && seq===state.seq){state.valid=false;controls();notice(e.message,true);} }
    }
    if(first.total){
      q("#s18ChangePrev").onclick=()=>{state.page=Math.max(0,state.page-1);refresh();};
      q("#s18ChangeNext").onclick=()=>{state.page++;refresh();};
      q("#s18ChangeSearch").oninput=e=>{state.term=e.target.value;state.page=0;state.valid=false;state.seq++;controls();clearTimeout(state.timer);state.timer=setTimeout(refresh,200);};
      q("#s18SelectAll").onclick=()=>{state.rules.push({kind:"filter",term:state.term,selected:true});refresh();};
      q("#s18SelectNone").onclick=()=>{state.rules.push({kind:"filter",term:state.term,selected:false});refresh();};
    }
    draw(first);
  }
  function mergePartialResult(result) {
    const previous=data, newAttrs=new Map((result.attributes||[]).map(a=>[a.name,a]));
    const scope=new Set(result.issues?.scope||[]);
    const issues=Array.isArray(result.issues?.scope)?{
      ...result.issues,
      numeric:[...(previous.issues?.numeric||[]).filter(x=>!scope.has(x.属性)),...(result.issues.numeric||[])],
      cross:[...(previous.issues?.cross||[]).filter(x=>!scope.has(x.左属性)&&!scope.has(x.右属性)),...(result.issues.cross||[])]
    }:result.issues;
    data={...previous,...result,issues,history:result.history_partial?[...(result.history||[]),...(previous.history||[])]:result.history,
          attributes:previous.attributes.map(a=>newAttrs.get(a.name)||a)};
    render();
  }
  async function deleteRow(rowId) {
    rowId=String(rowId||"").trim();
    if(!/^\d+$/.test(rowId)){notice("请输入有效的商品行号。",true);return;}
    if(!data?.ready || data.stale || active){notice("请先加载当前步骤18数据。",true);return;}
    active=true;controls();
    try{
      const info=await post("row-info",{row_id:rowId});
      if(!confirm(`删除第 ${info.row_id} 行商品？\n${info.title||"（无标题）"}${info.asin?`\nASIN：${info.asin}`:""}\n该行的 ${info.attribute_count} 个属性和资料将从步骤18当前结果及导出移除，可在操作记录中撤销。步骤17不受影响。`))return;
      await post("delete-row",{row_id:rowId});
      invalidate();await load();
      notice(`已删除第 ${rowId} 行商品及全部属性；可在操作记录中撤销，请重新导出交付。`);
    }catch(e){notice(e.message,true);}finally{active=false;controls();}
  }
  async function restore(version, selective) {
    invalidate();active=true;controls();
    try {
      const result=await post("restore-preview",{version,selective});
      if(result.blocked) notice("后续操作修改过相同内容，整次撤销已暂停：\n"+result.conflicts.map(c=>`${c.row_id || "规则"} · ${c.attribute}`).join("\n"),true);
      else showProposal(result);
    } catch(e) {notice(e.message,true);} finally {active=false;controls();}
  }
  function classificationMatches(job, version) {
    return job?.job_type === "redefine_product_type" && job.base_version === version
      && ["pending","running","done"].includes(job.status);
  }

  let jobLookup = 0;
  async function findClassificationJob(epoch, selectedFile) {
    const lookup = ++jobLookup;
    const button = q("#s18ResumeClassification");
    button.hidden = true;
    if (!data?.ready || data.stale) return;
    const version = data.version;
    const current = () => lookup === jobLookup && epoch === generation
      && selectedFile === options.getFile() && version === data?.version;
    try {
      const query = encodeURIComponent(selectedFile);
      const result = await options.api("/api/std-workspace/jobs?file=" + query);
      if (!current()) return;
      // 只认最新的一条分类任务：它若取消/已应用，不再回退到更早的旧分类预览。
      const classJobs = (result.jobs || []).filter(item =>
        item.job_type === "redefine_product_type" && item.base_version === version);
      let job = classJobs[0];
      if (job && !classificationMatches(job, version)) job = null;
      if (!job) {
        let id;
        try { id = localStorage.getItem("s18-classification:" + selectedFile); } catch {}
        if (id && !result.jobs?.some(item => item.id === id))
          job = await options.api("/api/std-workspace/job?file=" + query + "&id=" + encodeURIComponent(id));
      }
      if (!current() || !classificationMatches(job, version)) return;
      button.dataset.jobId = job.id;
      button.textContent = job.status === "done" ? "恢复分类预览" : "查看归纳进度";
      button.hidden = false;
    } catch {
      // 任务列表暂时不可用时仍可打开工作表。
    }
  }

  async function openClassificationJob(id, epoch, selectedFile) {
    const version = data.version;
    const current = () => epoch === generation && selectedFile === options.getFile() && version === data?.version;
    while (current()) {
      const job = await options.api("/api/std-workspace/job?file=" + encodeURIComponent(selectedFile) + "&id=" + encodeURIComponent(id));
      if (!current()) return;
      if (!classificationMatches(job, version)) throw Error(job.message || "分类任务状态或工作区版本已变化，请重新加载。");
      if (job.status === "done") {
        const unchanged = job.result?.patches?.length === 0 && !job.result?.warnings?.length;
        if (unchanged) invalidate();
        else await showPagedJob(id);
        if (!current()) return;
        // 后端同时把分类表作为一条对话消息写入 dsh_chat；重新取 grid 让
        // 对话流立即出现产品类型/细分类型表，而不是只留在预览框里。
        await loadGrid(file, epoch);
        if (!current()) return;
        const reuse = job.result?.classification_reused ? "分类依据未变，已沿用上次结果。" : "";
        notice(reuse + (unchanged ? "分类和词表均无变化，无需重复应用。" : "请核对分类预览，确认后才会写入表格。"));
        const lastBubble = [...(q("#s18ChatLog")?.querySelectorAll(".s18-dsh-turn.assistant") || [])].pop();
        lastBubble?.scrollIntoView({block:"start", behavior:"smooth"});
        return;
      }
      notice("二级产品类型归纳中：" + (job.message || "请稍候…"));
      await new Promise(resolve => setTimeout(resolve, 1500));
    }
  }

  function load() {
    const selectedFile=options.getFile();
    if(loadPromise && loadFile===selectedFile)return loadPromise;
    loadFile=selectedFile;
    const pending=loadImpl();
    loadPromise=pending;
    pending.then(()=>{if(loadPromise===pending)loadPromise=null;},()=>{if(loadPromise===pending)loadPromise=null;});
    return pending;
  }
  async function loadImpl() {
    // A same-category refresh would orphan the in-flight chat poll and block merging.
    if (chatSending && options.getFile() === file) return;
    const epoch=++generation, selectedFile=options.getFile(), switching=file!==selectedFile;
    q("#s18ResumeClassification").hidden=true;active=true;file=selectedFile;invalidate();
    clearTimeout(exportTimer);
    if (switching) {
      data = gridData = chatPending = null;
      gridPage = 0;
      gridSearch = activeSugAttr = activeChatJobId = lastChatSig = attrRowIndexVersion = "";
      attrRowIndexCache = new Map();
      foldedChatHtml = new Map();
      gridOnlyChanged = chatSending = quickOnly = false;
      attrList = [];
      q("#s18AttrSearch").value = q("#s18GridSearch").value = "";
      q("#s18ChatLog").replaceChildren();
      q("#s18ChatInput").value = q("#s18ChatStatus").textContent = "";
      q("#s18GridOnlyChanged").checked = false;
      clearTimeout(chatPollTimer);
      resetS18SugState();
      renderAttrSuggestion("");
      renderExcelGrid();
    }
    controls();
    try {
      const exporting=await pollExport(selectedFile);
      if(epoch!==generation || selectedFile!==options.getFile())return;
      if(exporting){active=false;controls();return;}
      const result=await options.api(`/api/std-workspace?file=${encodeURIComponent(selectedFile)}&include_job=0`);
      if(epoch!==generation || file!==options.getFile())return;
      data=result;
      active=false;
      render();
      loadGrid(selectedFile, epoch);
      // 上游尚未生成步骤17输入属于等待状态，面板已显示“等待步骤17输入”。
      // 只隐藏这两种已知情况，其他数据异常仍应原样展示。
      if(!result.ready && /^缺少步骤18输入：(input|result)$/.test(result.error || "")) q("#s18Message").hidden=true;
      else if(!result.ready)notice(result.error||"请先完成步骤17。",true);
      else if(result.stale)notice("上游标注或规则已更新。请点击重新导入步骤17；现有历史保留。",true);
      else q("#s18Message").hidden=true;
      findClassificationJob(epoch, selectedFile);
    }catch(e){if(epoch===generation){active=false;data=null;notice(e.message,true);controls();}}
  }
  function mount(opts) {
    options=opts;host=document.getElementById("secStd");
    if(q("#s18Reload"))q("#s18Reload").onclick=load;
    if(q("#s18Cancel"))q("#s18Cancel").onclick=()=>{invalidate();controls();};
    if(q("#s18Apply"))q("#s18Apply").onclick=async()=>{
      if(!proposal || active)return;
      const quick = pagedPreview?.quick, epoch = generation;
      const cells=(proposal.patches||[]).filter(p=>p.type==="cell");
      const chosen=pagedPreview ? null : selectedChanges===null || selectedChanges.size===cells.length ? null : cells.filter((_,i)=>selectedChanges.has(i)).map(p=>({row_id:p.row_id,attribute:p.attribute}));
      if(chosen && !chosen.length){notice("请至少勾选一个要应用的修改。",true);return;}
      active=true;controls();notice("正在确认应用并更新列表，请稍候…");const pid=proposal.id, count=pagedPreview?pagedPreview.selectedCount:chosen?chosen.length:proposal.changed_cells;
      try{
        const result=await post("apply",{proposal_id:pid,partial:true,...(pagedPreview && pagedPreview.total?{selection_rules:pagedPreview.rules}:chosen?{selected_cells:chosen}:{})});
        if (epoch !== generation) return;
        invalidate();
        if(result.refresh_required){data.stale=true;notice("修改已保存，但局部刷新失败；请点击重新加载查看最新数据。",true);return;}
        if(result.rows_changed){await load();notice("商品行变更已应用，相关数据已刷新；交付文件需重新导出。");return;}
        if(!result.partial){data.stale=true;notice("修改已保存。服务版本较旧，请重启后重新加载查看最新数据。",true);return;}
        mergePartialResult(result);
        await loadGrid(file, generation);
        if (epoch !== generation) return;
        if (quick) {
          jumpToArea("s18QuickDesk");
          options.toast?.(`已统一 ${count} 行，可在操作记录中撤销`, "ok");
        }
        notice(`已应用：${count}格更新，相关属性已刷新；交付文件需重新导出。${timingText(result.timings_ms)?` ${timingText(result.timings_ms)}。`:""}`);
        findClassificationJob(generation, file);
      }catch(e){
        if (epoch === generation) {
          notice(e.message,true);
          if (quick) options.toast?.(e.message, "err");
        }
      }finally{if(epoch === generation){active=false;controls();}}
    };
    if(q("#s18Export"))q("#s18Export").onclick=async()=>{
      if(options.isRunning()){notice("流水线运行期间请勿导出。",true);return;}
      const selectedFile=file;
      exportingFiles.add(selectedFile);active=true;controls();
      exportIndicator(true,"正在导出当前版本，包含来源、依据和操作记录。完成前请勿运行步骤18。");
      notice("正在导出交付，请稍候；导出完成后才能继续运行步骤18。");
      options.toast?.("步骤18正在导出，请等待完成提示。","info");
      try{await post("export");exportingFiles.delete(selectedFile);await load();const message=completionMessage();exportIndicator(false,message);notice(message);options.toast?.(message,"ok");}
      catch(e){if(selectedFile===options.getFile()){notice(`导出未完成：${e.message}`,true);await pollExport(selectedFile,true,e.message);}}
      finally{if(selectedFile===options.getFile()){active=false;controls();}}
    };
    const redefineBtn=q("#s18RedefineProductType");
    if(redefineBtn)redefineBtn.onclick=async()=>{
      if(options.isRunning()){notice("当前有流水线运行，请结束后再操作步骤18。",true);return;}
      if(!confirm(`将为 ${data?.row_count||0} 件商品生成「产品类型」和「产品细分类型」。\n先按商品主体和核心用途分大类，再按工作原理、结构或使用方式细分。\n分类依据未变时沿用上次完整结果，确认后才写入表格。`))return;
      const epoch=generation;
      invalidate();active=true;controls();
      try {
        const result = await post("redefine-product-type", {key_attributes:[], guidance:"", hierarchy:true});
        if (epoch !== generation) return;
        if (!result.job_id) { await load(); return; }
        try { localStorage.setItem("s18-classification:" + file, result.job_id); } catch {}
        await openClassificationJob(result.job_id, epoch, file);
      } catch (e) {
        if (epoch === generation) notice(e.message, true);
      } finally {
        if (epoch === generation) { active=false; controls(); findClassificationJob(epoch, file); }
      }
    };
    q("#s18ResumeClassification").onclick = async event => {
      const id = event.currentTarget.dataset.jobId;
      if (!id || active || options.isRunning()) return;
      const epoch = generation;
      active=true; controls();
      try { await openClassificationJob(id, epoch, file); }
      catch(e) { if(epoch === generation) notice(e.message, true); }
      finally { if(epoch === generation) { active=false; controls(); findClassificationJob(epoch, file); } }
    };
    bindExcelAndChatControls();
  }

  function appendToChatInput(text) {
    const input = q("#s18ChatInput");
    if (!input || !text) return;
    const cur = input.value.trim();
    input.value = cur ? `${cur}\n${text}` : text;
    input.focus();
    input.scrollTop = input.scrollHeight;
  }

  function previewChangeMaps() {
    const cellMap = new Map();
    const deletedSet = new Set();
    if (chatPending) {
      for (const c of chatPending.cell_preview || []) {
        cellMap.set(`${c.row_id}\0${c.attribute}`, c);
      }
      for (const d of chatPending.deleted_rows || []) {
        deletedSet.add(String(d.row_id));
      }
    }
    return { cellMap, deletedSet };
  }

  function jumpToArea(id) {
    const stream = q("#s18ChatStream");
    const area = q("#" + id);
    if (!stream || !area || area.hidden) return;
    stream.scrollTop += area.getBoundingClientRect().top - stream.getBoundingClientRect().top - 10;
  }

  function quickRows(sug) {
    return (sug.unique_values || []).filter(item => Object.hasOwn(sug.quick_map || {}, item.value));
  }

  function prepareAttrList() {
    const suggestions = gridData?.suggestions || {};
    attrList = (gridData?.columns || []).map(name => {
      const sug = suggestions[name] || {};
      const count = quickRows(sug).reduce((sum, item) => sum + item.count, 0);
      return {name, count, needsFix: !!sug.needs_fix, unique: sug.unique_count || 0};
    }).sort((a,b) => b.count - a.count || Number(b.needsFix) - Number(a.needsFix));
    if (!attrList.some(item => item.count)) quickOnly = false;
  }

  function renderAttrQuickBar() {
    const desk = q("#s18QuickDesk"), bar = q("#s18AttrQuickBar");
    if (!desk || !bar) return;
    desk.hidden = !attrList.length;
    if (desk.hidden) return;
    const term = q("#s18AttrSearch").value.trim().toLocaleLowerCase();
    const n = attrList.filter(item => item.count).length;
    q("#s18AttrFilters").innerHTML = `<button type="button" data-quick-filter="all" aria-pressed="${!quickOnly}">全部 ${attrList.length}</button>
      <button type="button" data-quick-filter="ready" aria-pressed="${quickOnly}">可统一 ${n}</button>`;
    const visible = attrList.filter(item => (!quickOnly || item.count) && item.name.toLocaleLowerCase().includes(term));
    const oldScroll = bar.scrollTop;
    bar.innerHTML = visible.map(({name, count, needsFix, unique}) => {
      const label = count ? `可统一 ${count} 行` : needsFix ? "查看建议" : `${unique} 种值`;
      return `<button type="button" class="s18-attr-quick-btn" data-quick-attr="${esc(name)}" aria-pressed="${activeSugAttr === name}">
        <span>${esc(name)}</span><small class="${count ? "s18-can-merge" : ""}">${esc(label)}</small></button>`;
    }).join("") || '<p class="s18-help">没有匹配的属性</p>';
    bar.scrollTop = oldScroll;
  }

  function selectAttribute(name) {
    renderAttrSuggestion(name);
    qa("[data-grid-attr]").forEach(button => {
      const selected = button.dataset.gridAttr === activeSugAttr;
      button.classList.toggle("is-active", selected);
      button.setAttribute("aria-expanded", String(selected));
    });
    jumpToArea("s18QuickDesk");
  }

  function mergePlan() {
    const sug = gridData?.suggestions?.[activeSugAttr];
    const target = q("#s18ValTarget")?.value.trim() || "";
    const manual = selectedSugVals.size > 0;
    // A search narrows the visible values. Never silently apply the entire column.
    if (!manual && sugValFilter.trim()) return {count: 0, filtered: true};
    const pairs = [];
    let count = 0, missing = false, needsEvidence = false;
    for (const item of sug?.unique_values || []) {
      const raw = item.value;
      if (manual && !selectedSugVals.has(raw)) continue;
      const suggested = Object.hasOwn(sug.quick_map || {}, raw) ? sug.quick_map[raw] : "";
      const next = manual && target ? target : suggested;
      if (manual && !next) missing = true;
      if (manual && item.requires_evidence && next !== raw) needsEvidence = true;
      if (!next || next === raw) continue;
      pairs.push([raw, next]);
      count += item.count;
    }
    return {mapping: Object.fromEntries(pairs), count, missing, needsEvidence};
  }

  function mergeBlocked() {
    return !data?.ready || data.stale || !gridData?.version || gridData.version !== data.version ||
      active || exportingFiles.has(file) || chatSending || !!proposal || !!chatPending?.id;
  }

  function updateMergeControls() {
    const btn = q("#s18MergePreview");
    if (!btn || !activeSugAttr) return;
    const {count, missing, needsEvidence, filtered} = mergePlan();
    const selected = selectedSugVals.size;
    const target = q("#s18ValTarget");
    const blocked = mergeBlocked();
    const targetText = target.value.trim();
    const visible = qa(".s18-sug-chip.is-selected");
    for (const row of visible) {
      const raw = row.querySelector("input").dataset.sugValCb;
      const cell = row.querySelector("[data-merge-result]");
      const change = targetText ? targetText !== raw : cell.dataset.suggested === "true";
      const label = targetText ? (change ? targetText : "保留原值") : cell.dataset.mergeResult;
      if (cell.textContent !== label) cell.textContent = label;
      cell.classList.toggle("s18-can-merge", change);
      cell.classList.toggle("s18-help", !change);
    }
    let help = "";
    if (data?.stale || gridData.version !== data?.version) help = "数据版本已变化，请重新加载后再统一。";
    else if (chatPending?.id || proposal) help = "请先确认或取消现有预览。";
    else if (filtered) help = "勾选要统一的原值，或清空筛选查看本列全部建议。";
    else if (needsEvidence) help = "勾选了缺失值，只能归为缺失标记（如未明确）。要补充事实，请单独勾选后复核。";
    else if (missing) help = "在上方填写统一值，或只勾选有建议的原值。";
    else if (selected && !count) help = "勾选的值已一致。";
    else if (selected) help = `已选 ${selected} 种值 · 全表将修改 ${count} 行${targetText ? "，统一为「" + targetText + "」" : ""}`;
    else if (count) help = "可直接预览本列全部建议，也可勾选部分原值。";
    else help = "勾选同义写法，填入统一值后预览。";
    if (selected > visible.length) help += `（另有 ${selected - visible.length} 种勾选值已被筛选隐藏）`;
    q("#s18MergeHint").textContent = help;
    target.disabled = blocked || !selected;
    btn.disabled = blocked || missing || !count;
    btn.textContent = `${selected || !count ? "预览统一" : "预览本列建议"}${!missing && count ? " · " + count + " 行" : ""}`;
    q("#s18ValRejudge").disabled = blocked || !selected;
    q("#s18ValDeleteRows").disabled = blocked || !selected;
    q("#s18AttrDeleteCol").disabled = blocked;
    if (q("#s18AttrRenameCol")) q("#s18AttrRenameCol").disabled = blocked;
    q("#s18ValClearSel").disabled = !selected || active;
  }

  async function previewMerge() {
    if (mergeBlocked() || file !== options.getFile()) return;
    const {mapping, count, missing} = mergePlan();
    if (missing || !count) return;
    const name = activeSugAttr, epoch = generation, version = data.version, selectedFile = file;
    const current = () => epoch === generation && version === data?.version && selectedFile === options.getFile();
    const report = text => { q("#s18MergeHint").textContent = text; };
    if (options.isRunning()) { report("流水线正在运行，结束后可预览统一。"); return; }
    active = true;
    controls();
    report("正在核对所选原值和影响行数…");
    let error = "";
    try {
      const {job_id: id} = await post("preview", {
        selection: {attributes: [name], values: {[name]: Object.keys(mapping)}},
        mapping: {[name]: mapping}, requirement: `统一「${name}」的 ${Object.keys(mapping).length} 种写法`,
      });
      if (!id) throw Error("未取得预览任务，请重新加载。");
      let waitMs = 60;
      while (current()) {
        const job = await options.api(`/api/std-workspace/job?file=${encodeURIComponent(selectedFile)}&id=${encodeURIComponent(id)}`);
        if (!current()) return;
        if (job.base_version !== version) throw Error("预览版本已变化，请重新加载。");
        if (job.status === "done") {
          await showPagedJob(id, true);
          if (current()) jumpToArea("s18Preview");
          return;
        }
        if (!["pending", "running"].includes(job.status)) throw Error(job.message || "预览失败，请重试。");
        await new Promise(resolve => setTimeout(resolve, waitMs));
        waitMs = Math.min(350, Math.round(waitMs * 1.7));
      }
    } catch (e) {
      error = e.message;
    } finally {
      if (current()) {
        active = false;
        controls();
        if (error) report(error);
      }
    }
  }

  function scheduleMergeControls() {
    if (mergeControlsRaf) return;
    mergeControlsRaf = requestAnimationFrame(() => {
      mergeControlsRaf = 0;
      updateMergeControls();
    });
  }

  function matchingRowsForSelectedValues(attrName, valSet) {
    if (!attrName || !valSet || !valSet.size || !gridData?.rows) return [];
    const ver = String(gridData.version || "") + ":" + gridData.rows.length;
    if (ver !== attrRowIndexVersion) {
      attrRowIndexVersion = ver;
      attrRowIndexCache = new Map();
    }
    let byVal = attrRowIndexCache.get(attrName);
    if (!byVal) {
      byVal = new Map();
      for (const r of gridData.rows) {
        const v = String(r.values?.[attrName] ?? "").trim();
        let list = byVal.get(v);
        if (!list) { list = []; byVal.set(v, list); }
        list.push(r);
      }
      attrRowIndexCache.set(attrName, byVal);
    }
    const out = [];
    for (const v of valSet) {
      const list = byVal.get(v);
      if (list) for (let i = 0; i < list.length; i++) out.push(list[i]);
    }
    return out;
  }

  function renderAttrSuggestion(attrName) {
    const card = q("#s18AttrSugCard");
    if (!card) return;
    const sug = attrName && gridData?.suggestions?.[attrName];
    const switchingAttr = activeSugAttr !== attrName;
    if (!sug || switchingAttr) {
      selectedSugVals.clear();
      sugValFilter = "";
      sugAsinExpanded = false;
      mergeTarget = "";
      const moreActions = card.querySelector(".s18-more-actions");
      if (moreActions) moreActions.open = false;
    }
    activeSugAttr = sug ? attrName : "";
    card.hidden = !sug;
    q("#s18PickAttr").hidden = !!sug;
    renderAttrQuickBar();
    if (!sug) return;

    const uvals = sug.unique_values || [];
    const validVals = new Set(uvals.map(item => item.value));
    for (const raw of selectedSugVals) {
      if (!validVals.has(raw)) selectedSugVals.delete(raw);
    }
    if (!selectedSugVals.size) mergeTarget = "";
    const suggested = quickRows(sug);
    const targetOptions = [];
    const seenOpt = new Set();
    for (const v of [...suggested.map(item => sug.quick_map[item.value]), ...(sug.std_values || []), ...uvals.slice(0, 30).map(item => item.value)]) {
      const s = String(v || "").trim();
      if (s && !seenOpt.has(s)) {
        seenOpt.add(s);
        targetOptions.push(s);
        if (targetOptions.length >= 40) break;
      }
    }
    q("#s18AttrSugTitle").innerHTML = `${esc(attrName)}
      <span class="s18-help">${esc(uvals.length)} 种取值${sug.unit ? " · 目标单位 " + esc(sug.unit) : ""}${sug.changed_from_baseline ? " · 最初 " + esc(sug.baseline_unique_count) + " 种" : ""}</span>`;

    const ordered = [...suggested, ...uvals.filter(u => !Object.hasOwn(sug.quick_map || {}, u.value))];
    const buildChipsHtml = () => {
      const qStr = sugValFilter.trim().toLocaleLowerCase();
      const visibleVals = qStr ? ordered.filter(u => (u.value || "(空)").toLocaleLowerCase().includes(qStr)) : ordered;
      return {
        visibleVals,
        html: visibleVals.map(u => {
          const raw = u.value;
          const checked = selectedSugVals.has(raw);
          const suggestedValue = Object.hasOwn(sug.quick_map || {}, raw) ? sug.quick_map[raw] : "";
          const label = suggestedValue || (u.requires_evidence ? "缺少依据" : "保留原值");
          return `<label class="s18-sug-chip${checked ? " is-selected" : ""}">
            <input type="checkbox" data-sug-val-cb="${esc(raw)}" ${checked ? "checked" : ""}>
            <span class="s18-source-value">${esc(raw || "(空)")} <span class="s18-unique-count">×${esc(u.count)}</span></span>
            <span class="${suggestedValue ? "s18-can-merge" : "s18-help"}" data-merge-result="${esc(label)}" data-suggested="${!!suggestedValue}">${esc(label)}</span></label>`;
        }).join("") || '<p class="s18-help">没有匹配的取值</p>',
      };
    };

    const renderAsinPanelInto = (slotEl, rejudgeBtn, headerResEl) => {
      const matchedRows = matchingRowsForSelectedValues(attrName, selectedSugVals);
      if (headerResEl) headerResEl.textContent = selectedSugVals.size ? "所选标准值" : "建议标准值";
      if (rejudgeBtn) rejudgeBtn.textContent = `AI 复核所选商品${selectedSugVals.size ? `（${matchedRows.length} 行）` : ""}`;
      const targetEl = q("#s18ValTarget");
      if (targetEl) targetEl.placeholder = selectedSugVals.size ? "选择或输入标准值" : "先勾选要合并的原值";
      if (!slotEl) return;
      if (!selectedSugVals.size) {
        slotEl.innerHTML = '<span class="s18-help">仅在商品信息存疑时逐行复核。</span>';
        return;
      }
      const wasOpen = Boolean(slotEl.querySelector(".s18-asin-panel")?.open);
      slotEl.innerHTML = `<details class="s18-asin-panel"${wasOpen ? " open" : ""}><summary>查看关联商品 · ${matchedRows.length} 行</summary><div class="s18-asin-lazy"></div></details>`;
      const det = slotEl.querySelector(".s18-asin-panel");
      const populateAsins = () => {
        const lazyBox = det?.querySelector(".s18-asin-lazy");
        if (!lazyBox) return;
        const uniqueAsinsMap = new Map();
        for (const r of matchedRows) {
          const a = String(r.asin || "").trim();
          if (a && !uniqueAsinsMap.has(a)) {
            uniqueAsinsMap.set(a, { asin: a, url: r.url || "", val: String(r.values?.[attrName] ?? "").trim(), row_id: r.row_id });
          }
        }
        const uniqueAsins = [...uniqueAsinsMap.values()];
        const shownAsins = sugAsinExpanded ? uniqueAsins : uniqueAsins.slice(0, 30);
        lazyBox.innerHTML = `
          <div class="s18-row s18-between">
            <strong>已选 ${selectedSugVals.size} 个唯一值 · 命中 ${matchedRows.length} 行 · 唯一 ASIN 链接（${uniqueAsins.length} 个）</strong>
            ${uniqueAsins.length > 30 ? `<button type="button" class="btn-sm btn-ghost" id="s18ToggleMoreAsins">${sugAsinExpanded ? "收起" : `展开全部 ${uniqueAsins.length} 个`}</button>` : ""}
          </div>
          <div class="s18-asin-chips">${shownAsins.map(x => x.url
            ? `<a class="s18-asin-chip" href="${esc(x.url)}" target="_blank" rel="noopener noreferrer" title="${esc(x.asin)} · 当前值：${esc(x.val || "(空)")}">${esc(x.asin)} ↗</a>`
            : `<span class="s18-asin-chip">${esc(x.asin)}</span>`
          ).join("") || `<span class="s18-help" style="margin:0">暂无可展示的 ASIN 链接</span>`}</div>`;
        lazyBox.querySelector("#s18ToggleMoreAsins")?.addEventListener("click", () => {
          sugAsinExpanded = !sugAsinExpanded;
          populateAsins();
        });
      };
      if (wasOpen) populateAsins();
      det?.addEventListener("toggle", () => { if (det.open) populateAsins(); });
    };

    const baselineDiffHtml = sug.changed_from_baseline
      ? `<details class="s18-baseline-diff"><summary>对比改动前后唯一值（初始 ${esc(sug.baseline_unique_count)} 种 → 当前 ${esc(sug.unique_count)} 种）</summary>
          <div class="s18-diff-cols" style="margin-top:6px">
            <div class="s18-diff-col"><div class="s18-diff-col-title">改动前 / 初始版本（${esc(sug.baseline_unique_count)} 种）</div>${(sug.baseline_unique_values || []).map(u => `<div class="s18-diff-item"><span>${esc(u.value || "(空)")}</span><span>×${esc(u.count)}</span></div>`).join("")}</div>
            <div class="s18-diff-col"><div class="s18-diff-col-title">改动后 / 当前版本（${esc(sug.unique_count)} 种）</div>${uvals.map(u => `<div class="s18-diff-item"><span>${esc(u.value || "(空)")}</span><span>×${esc(u.count)}</span></div>`).join("")}</div>
          </div>
        </details>`
      : "";

    const bodyEl = q("#s18AttrSugBody");
    const oldScroll = switchingAttr ? 0 : bodyEl.querySelector(".s18-sug-chips")?.scrollTop || 0;
    const initChips = buildChipsHtml();
    let currentVisibleVals = initChips.visibleVals;
    bodyEl.innerHTML = `
      <div class="s18-val-toolbar">
        <input id="s18ValFilter" type="search" class="s18-val-filter" value="${esc(sugValFilter)}" aria-label="筛选原值" placeholder="筛选原值">
        <button type="button" class="btn-sm btn-ghost" id="s18ValSelectAll">全选可见</button>
        ${suggested.length ? `<button type="button" class="btn-sm btn-ghost" id="s18PickSuggested">只选建议项（${suggested.length}）</button>` : ""}
        <button type="button" class="btn-sm btn-ghost" id="s18ValClearSel">清空勾选</button>
      </div>
      <div class="s18-value-head"><span>全表原值 × 商品行数</span><span id="s18ValHeaderResult">${selectedSugVals.size ? "所选标准值" : "建议标准值"}</span></div>
      <div class="s18-sug-chips" tabindex="0" aria-label="全表唯一值与频次">${initChips.html}</div>
      <div class="s18-merge-bar">
        <label for="s18ValTarget">统一为</label>
        <input id="s18ValTarget" type="text" maxlength="200" autocomplete="off" list="s18TargetOptions" placeholder="${selectedSugVals.size ? "选择或输入标准值" : "先勾选要合并的原值"}" value="${esc(mergeTarget)}">
        <datalist id="s18TargetOptions">${targetOptions.map(val => `<option value="${esc(val)}"></option>`).join("")}</datalist>
        <button type="button" class="btn-ok" id="s18MergePreview">预览统一</button>
      </div>
      <div id="s18MergeHint" class="s18-help" role="status"></div>
      <div class="s18-row s18-between">
        <div id="s18AsinPanelSlot" style="min-width:0;flex:1"></div>
        <button type="button" class="btn-sm btn-ghost" id="s18ValRejudge" title="结合属性填写说明、步骤 17 各轮标注、商品原文和图片逐行复核，需调用模型">AI 复核所选商品</button>
      </div>
      ${baselineDiffHtml}
      <details class="s18-guidance" ${!suggested.length && sug.needs_fix ? "open" : ""}><summary>属性口径与建议</summary>
        ${sug.hint ? `<p>${esc(sug.hint)}</p>` : ""}
        <p>${esc(sug.diagnosis)} ${esc(sug.recommended_plan)}</p>
        ${sug.std_values?.length ? `<p>建议值　${esc(sug.std_values.join("、"))}</p>` : ""}
      </details>`;
    const valueBox = bodyEl.querySelector(".s18-sug-chips");
    const asinSlot = bodyEl.querySelector("#s18AsinPanelSlot");
    const rejudgeBtn = bodyEl.querySelector("#s18ValRejudge");
    const headerResEl = bodyEl.querySelector("#s18ValHeaderResult");
    const syncSelectionUi = () => {
      if (!selectedSugVals.size) {
        mergeTarget = "";
        const t = q("#s18ValTarget");
        if (t && t.value) t.value = "";
      }
      renderAsinPanelInto(asinSlot, rejudgeBtn, headerResEl);
      updateMergeControls();
    };
    valueBox.scrollTop = oldScroll;
    renderAsinPanelInto(asinSlot, rejudgeBtn, headerResEl);
    q("#s18ValTarget").oninput = e => { mergeTarget = e.target.value; scheduleMergeControls(); };
    q("#s18ValTarget").onkeydown = e => {
      if (e.key === "Enter" && !e.isComposing) {
        if (mergeControlsRaf) { cancelAnimationFrame(mergeControlsRaf); mergeControlsRaf = 0; updateMergeControls(); }
        if (!q("#s18MergePreview").disabled) previewMerge();
      }
    };
    q("#s18MergePreview").onclick = previewMerge;
    q("#s18PickSuggested")?.addEventListener("click", () => {
      selectedSugVals = new Set(suggested.map(item => item.value));
      mergeTarget = "";
      sugValFilter = "";
      const f = q("#s18ValFilter");
      if (f) f.value = "";
      const t = q("#s18ValTarget");
      if (t) t.value = "";
      const rebuilt = buildChipsHtml();
      currentVisibleVals = rebuilt.visibleVals;
      valueBox.innerHTML = rebuilt.html;
      valueBox.scrollTop = 0;
      syncSelectionUi();
    });
    updateMergeControls();
    let valFilterTimer = 0;
    bodyEl.querySelector("#s18ValFilter")?.addEventListener("input", e => {
      if (e.isComposing) return;
      sugValFilter = e.target.value;
      clearTimeout(valFilterTimer);
      valFilterTimer = setTimeout(() => {
        const rebuilt = buildChipsHtml();
        currentVisibleVals = rebuilt.visibleVals;
        valueBox.innerHTML = rebuilt.html;
        valueBox.scrollTop = 0;
        updateMergeControls();
      }, 60);
    });
    bodyEl.querySelector("#s18ValSelectAll")?.addEventListener("click", () => {
      currentVisibleVals.forEach(u => selectedSugVals.add(String(u.value ?? "").trim()));
      valueBox.querySelectorAll("input[data-sug-val-cb]").forEach(cb => {
        cb.checked = true;
        cb.closest(".s18-sug-chip")?.classList.add("is-selected");
      });
      syncSelectionUi();
    });
    bodyEl.querySelector("#s18ValClearSel")?.addEventListener("click", () => {
      selectedSugVals.clear();
      valueBox.querySelectorAll("input[data-sug-val-cb]:checked").forEach(cb => {
        cb.checked = false;
        cb.closest(".s18-sug-chip")?.classList.remove("is-selected");
      });
      syncSelectionUi();
    });
    valueBox.onchange = e => {
      const cb = e.target;
      if (!cb || !cb.hasAttribute("data-sug-val-cb")) return;
      const val = cb.getAttribute("data-sug-val-cb") ?? "";
      if (cb.checked) selectedSugVals.add(val);
      else selectedSugVals.delete(val);
      cb.closest(".s18-sug-chip")?.classList.toggle("is-selected", cb.checked);
      syncSelectionUi();
    };
    rejudgeBtn?.addEventListener("click", () => {
      if (!activeSugAttr || !selectedSugVals.size) return;
      const valsList = [...selectedSugVals];
      const rowsToCheck = matchingRowsForSelectedValues(activeSugAttr, selectedSugVals);
      const valsPreview = valsList.map(v => v || "(空)").join("、");
      const reqMsg = `复核「${activeSugAttr}」中取值为【${valsPreview}】的 ${rowsToCheck.length} 行商品，按属性填写说明核对步骤 17 各轮标注、原文和图片。`;
      sendDshChat(reqMsg, valsList);
    });
  }

  async function deleteSelectedRows() {
      if (!activeSugAttr || !selectedSugVals.size) return;
      const valsList = [...selectedSugVals];
      const rowsToDel = matchingRowsForSelectedValues(activeSugAttr, selectedSugVals);
      const valsPreview = valsList.map(v => v || "(空)").join("、");
      if (!confirm(`确定删除属性「${activeSugAttr}」中取值为【${valsPreview}】的整行商品吗？\n将共删除 ${rowsToDel.length} 行（删除后可在下方「操作记录与回滚」中恢复）。`)) return;
      try {
        await post("delete-value-rows", { attribute: activeSugAttr, values: valsList });
        selectedSugVals.clear();
        options.toast?.(`已删除「${activeSugAttr}」中 ${rowsToDel.length} 行商品`, "ok");
        await load();
      } catch (e) {
        notice(`删除商品行失败：${e.message}`, true);
      }
  }

  function renderExcelGrid() {
    const head = q("#s18ExcelHead"), bodyEl = q("#s18ExcelBody"), meta = q("#s18GridMeta"), pager = q("#s18GridPager");
    if (!head || !bodyEl) return;
    // 当全量明细大表被 CSS 隐藏且为真实大表（>20行）时跳过构建数千个隐藏 <td> DOM，避免拖慢整个工作区的输入与重排
    const sheetEl = q("#s18Sheet");
    if (sheetEl && window.getComputedStyle(sheetEl).display === "none" && (gridData?.rows?.length || 0) > 20) {
      if (bodyEl.childElementCount) bodyEl.replaceChildren();
      return;
    }
    if (!gridData || !gridData.columns?.length) {
      head.innerHTML = "";
      const errMsg = gridData?.error || data?.error || "";
      bodyEl.innerHTML = `<tr><td class="s18-loading">${data?.ready ? "正在加载 Excel 工作表…" : esc(errMsg || "尚无可用输入，请先完成步骤16确认与步骤17标注。")}</td></tr>`;
      if (meta) meta.textContent = "";
      if (pager) pager.innerHTML = "";
      return;
    }
    if (!chatPending && gridOnlyChanged) {
      gridOnlyChanged = false;
      q("#s18GridOnlyChanged").checked = false;
    }
    const cols = gridData.columns;
    const sugs = gridData.suggestions || {};
    const { cellMap, deletedSet } = previewChangeMaps();
    const changedRowIds = new Set();
    for (const c of chatPending?.cell_preview || []) changedRowIds.add(String(c.row_id));
    for (const r of deletedSet) changedRowIds.add(r);

    const term = gridSearch.trim().toLocaleLowerCase();
    const filtered = (gridData.rows || []).filter(row => {
      if (gridOnlyChanged && !changedRowIds.has(String(row.row_id))) return false;
      if (!term) return true;
      if ((row.asin || "").toLocaleLowerCase().includes(term) || (row.parent_asin || "").toLocaleLowerCase().includes(term)) return true;
      return cols.some(c => String(row.values?.[c] || "").toLocaleLowerCase().includes(term));
    });

    const totalPages = Math.max(1, Math.ceil(filtered.length / GRID_PAGE_SIZE));
    if (gridPage >= totalPages) gridPage = totalPages - 1;
    const slice = filtered.slice(gridPage * GRID_PAGE_SIZE, (gridPage + 1) * GRID_PAGE_SIZE);

    head.innerHTML = `<tr>
      <th class="s18-col-asin">ASIN</th>
      <th class="s18-col-parent">父ASIN</th>
      <th class="s18-col-link">ASIN链接</th>
      ${cols.map(name => {
        const sug = sugs[name] || {};
        const cls = activeSugAttr === name ? "s18-attr-th-btn is-active" : "s18-attr-th-btn";
        return `<th><button type="button" class="${cls}" aria-controls="s18AttrSugCard" aria-expanded="${activeSugAttr === name}" data-grid-attr="${esc(name)}" title="点击查看「${esc(name)}」的标准化建议（${sug.unique_count || 0}种唯一值）"><span class="s18-attr-dot ${sug.needs_fix ? "" : "is-clean"}"></span>${esc(name)} <small class="s18-unique-count">${esc(sug.unique_count ?? "—")} 种值</small></button></th>`;
      }).join("")}
    </tr>`;

    bodyEl.innerHTML = slice.map(row => {
      const del = deletedSet.has(String(row.row_id));
      const linkHtml = row.url
        ? `<a class="s18-asin-link" href="${esc(row.url)}" target="_blank" rel="noopener noreferrer" title="${esc(row.url)}">打开↗</a>`
        : "-";
      return `<tr class="${del ? "s18-row-deleted" : ""}" data-grid-row="${esc(row.row_id)}">
        <td class="s18-col-asin" title="${esc(row.asin)}">${esc(row.asin || "-")}</td>
        <td class="s18-col-parent" title="${esc(row.parent_asin)}">${esc(row.parent_asin || "-")}</td>
        <td class="s18-col-link">${linkHtml}</td>
        ${cols.map(name => {
          const val = row.values?.[name] ?? "";
          const ch = cellMap.get(`${row.row_id}\0${name}`);
          if (ch) {
            return `<td class="s18-cell-changed" data-cell-row="${esc(row.row_id)}" data-cell-attr="${esc(name)}" title="预览变更：${esc(ch.before || "(空)")} → ${esc(ch.after || "(空)")}"><span class="s18-cell-old">${esc(ch.before || "(空)")}</span>→<span class="s18-cell-new">${esc(ch.after || "(空)")}</span></td>`;
          }
          return `<td data-cell-row="${esc(row.row_id)}" data-cell-attr="${esc(name)}" title="${esc(val || "(空)")}（双击可手改）">${esc(val || "")}</td>`;
        }).join("")}
      </tr>`;
    }).join("") || `<tr><td colspan="${cols.length + 3}" class="s18-loading">没有匹配的商品行</td></tr>`;

    if (meta) {
      meta.textContent = `共 ${gridData.row_count} 行 · ${cols.length} 属性${filtered.length !== gridData.row_count ? ` · 筛选后 ${filtered.length} 行` : ""}`;
    }
    if (pager) {
      pager.innerHTML = totalPages > 1
        ? `<button type="button" class="btn-sm btn-ghost" id="s18GridPrev" ${gridPage <= 0 ? "disabled" : ""}>上一页</button><span class="s18-help" style="margin:0">第 ${gridPage + 1}/${totalPages} 页</span><button type="button" class="btn-sm btn-ghost" id="s18GridNext" ${gridPage >= totalPages - 1 ? "disabled" : ""}>下一页</button>`
        : "";
      q("#s18GridPrev")?.addEventListener("click", () => { if (gridPage > 0) { gridPage--; renderExcelGrid(); } });
      q("#s18GridNext")?.addEventListener("click", () => { if (gridPage < totalPages - 1) { gridPage++; renderExcelGrid(); } });
    }

    head.querySelectorAll("[data-grid-attr]").forEach(btn => {
      btn.onclick = () => {
        const name = btn.dataset.gridAttr;
        quickOnly = false;
        q("#s18AttrSearch").value = "";
        selectAttribute(name);
        q("#s18ValFilter")?.focus({preventScroll:true});
      };
    });

    bodyEl.ondblclick = e => {
      const td = e.target?.closest?.("td[data-cell-row]");
      if (td) startInlineCellEdit(td);
    };
  }

  function startInlineCellEdit(td) {
    const epoch = generation, version = gridData?.version, selectedFile = file;
    const current = () => epoch === generation && selectedFile === options.getFile() &&
      version && version === data?.version && version === gridData?.version && !data.stale;
    if (!data?.ready || !current() || active || chatSending || pagedPreview?.quick || td.querySelector("input")) return;
    const rowId = td.dataset.cellRow, attr = td.dataset.cellAttr;
    const row = (gridData?.rows || []).find(r => String(r.row_id) === String(rowId));
    if (!row) return;
    const oldVal = String(row.values?.[attr] ?? "");
    const input = document.createElement("input");
    input.type = "text";
    input.className = "s18-cell-editor";
    input.value = oldVal;
    td.innerHTML = "";
    td.appendChild(input);
    input.focus();
    input.select();

    let settled = false;
    const finish = async save => {
      if (settled) return;
      settled = true;
      const nextVal = input.value.trim();
      if (!current() || !save || nextVal === oldVal.trim()) {
        renderExcelGrid();
        return;
      }
      try {
        const res = await post("cell-edit", { row_id: rowId, attribute: attr, value: nextVal });
        if (!current()) return;
        if (res.changed) {
          options.toast?.(`已更新「${attr}」：${oldVal || "(空)"} → ${nextVal || "(空)"}`, "ok");
          await load();
        } else {
          renderExcelGrid();
        }
      } catch (e) {
        notice(`修改单元格失败：${e.message}`, true);
        renderExcelGrid();
      }
    };
    input.onkeydown = e => {
      if (e.key === "Enter") { e.preventDefault(); finish(true); }
      else if (e.key === "Escape") { e.preventDefault(); finish(false); }
    };
    input.onblur = () => finish(true);
  }

  function renderUniqueDiffMarkup(diffs) {
    if (!diffs?.length) return "";
    const renderCol = list => (list || []).map(u => `<div class="s18-diff-item"><span>${esc(u.value || "(空)")}</span><span>×${esc(u.count)}</span></div>`).join("") || `<div class="s18-help">无</div>`;
    return `<div class="s18-dsh-section">
      <div class="s18-dsh-section-title"><span>改动前后唯一值对比（涉及 ${diffs.length} 个属性）</span></div>
      <div class="s18-diff-grid">${diffs.map(d => {
        const mappingHtml = (d.value_changes || []).slice(0, 12).map(vc => `<span class="s18-sug-chip">${esc(vc.before || "(空)")} → ${esc(vc.after || "(空)")} ×${vc.count}</span>`).join("");
        return `<div class="s18-diff-attr">
          <div class="s18-row s18-between">
            <strong>${esc(d.attribute)}</strong>
            <span class="s18-help" style="margin:0">唯一值 ${d.before_distinct} → ${d.after_distinct} 种 · 变更 ${d.changed_cells} 格</span>
          </div>
          ${mappingHtml ? `<div class="s18-sug-chips">${mappingHtml}</div>` : ""}
          <div class="s18-diff-cols">
            <div class="s18-diff-col"><div class="s18-diff-col-title">改动前唯一值（${d.before_distinct}种）</div>${renderCol(d.before_unique)}</div>
            <div class="s18-diff-col"><div class="s18-diff-col-title">改动后唯一值（${d.after_distinct}种）</div>${renderCol(d.after_unique)}</div>
          </div>
        </div>`;
      }).join("")}</div>
    </div>`;
  }

  function renderInlineDiffExcelMarkup(cellPreview, deletedRows) {
    const changes = cellPreview || [];
    const dels = deletedRows || [];
    if (!changes.length && !dels.length) return "";
    const rowById = new Map((gridData?.rows || []).map(r => [String(r.row_id), r]));
    const attrs = [...new Set(changes.map(c => c.attribute))];
    const rowIds = [...new Set([...changes.map(c => String(c.row_id)), ...dels.map(d => String(d.row_id))])];
    const changeMap = new Map(changes.map(c => [`${c.row_id}\0${c.attribute}`, c]));
    const delSet = new Set(dels.map(d => String(d.row_id)));
    const shownIds = rowIds.slice(0, 60);

    const bodyHtml = shownIds.map(rid => {
      const r = rowById.get(rid);
      const asin = r?.asin || changes.find(c => String(c.row_id) === rid)?.asin || dels.find(d => String(d.row_id) === rid)?.asin || "-";
      const parentAsin = r?.parent_asin || "-";
      const url = r?.url || "";
      const linkHtml = url ? `<a class="s18-asin-link" href="${esc(url)}" target="_blank" rel="noopener noreferrer">打开↗</a>` : "-";
      const isDel = delSet.has(rid);
      return `<tr class="${isDel ? "s18-row-deleted" : ""}">
        <td class="s18-col-asin">${esc(asin)}</td>
        <td class="s18-col-parent">${esc(parentAsin)}</td>
        <td class="s18-col-link">${linkHtml}</td>
        ${attrs.map(a => {
          const ch = changeMap.get(`${rid}\0${a}`);
          if (ch) {
            const detail = ch.step17_rounds ? `<details class="s18-review-proof"><summary>查看复核依据</summary>
              <p>填写说明　${esc(gridData?.suggestions?.[a]?.hint || "未提供")}</p>
              <p>步骤 17　${esc(ch.step17_rounds)}</p><p>本次依据　${esc(ch.rejudge_basis || "未提供")}</p></details>` : "";
            return `<td class="s18-cell-changed"><span class="s18-cell-old">${esc(ch.before || "(空)")}</span>→<span class="s18-cell-new">${esc(ch.after || "(空)")}</span>${detail}</td>`;
          }
          return `<td>${esc(r?.values?.[a] ?? "")}</td>`;
        }).join("")}
      </tr>`;
    }).join("");

    return `<div class="s18-dsh-section">
      <div class="s18-dsh-section-title">
        <span>本次变更 Excel 预览（共 ${rowIds.length} 行 · ${changes.length} 格${dels.length ? ` · 删行 ${dels.length}` : ""}${rowIds.length > shownIds.length ? `，此处展示前 ${shownIds.length} 行` : ""}）</span>
      </div>
      <div class="s18-excel-wrap is-compact">
        <table class="s18-excel-table">
          <thead><tr>
            <th class="s18-col-asin">ASIN</th>
            <th class="s18-col-parent">父ASIN</th>
            <th class="s18-col-link">ASIN链接</th>
            ${attrs.map(a => `<th>${esc(a)}</th>`).join("")}
          </tr></thead>
          <tbody>${bodyHtml}</tbody>
        </table>
      </div>
    </div>`;
  }

  async function applyChatProposal() {
    if (!chatPending?.id) return;
    active = true;
    controls();
    const statusEl = q("#s18ChatStatus");
    if (statusEl) statusEl.textContent = "正在应用修改到步骤18工作区…";
    try {
      await post("apply", { proposal_id: chatPending.id });
      const cells = chatPending.changed_cells || 0;
      const attrsCount = (chatPending.unique_value_diff || []).length;
      chatPending = null;
      await load();
      if (statusEl) statusEl.textContent = `已应用：${attrsCount} 个属性、${cells} 格已更新（可撤销，导出前需重新导出交付）。`;
      options.toast?.(`已应用对话标准化修改（${attrsCount} 个属性，${cells} 格）`, "ok");
    } catch (e) {
      if (statusEl) statusEl.textContent = `应用失败：${e.message}`;
      notice(`应用失败：${e.message}`, true);
    } finally {
      active = false;
      controls();
    }
  }

  async function applyTaxonomyProposal(proposalId) {
    if (!proposalId || active || chatSending) return;
    active = true;
    controls();
    const statusEl = q("#s18ChatStatus");
    if (statusEl) statusEl.textContent = "正在把产品类型 / 产品细分类型写入表中…";
    try {
      await post("apply", {proposal_id: proposalId});
      await load();
      if (statusEl) statusEl.textContent = "已将产品类型 / 产品细分类型写入表中（可在操作记录中撤销）。";
      options.toast?.("已写入产品类型 / 产品细分类型表", "ok");
    } catch (e) {
      if (statusEl) statusEl.textContent = `写入失败：${e.message}`;
      notice(`写入失败：${e.message}`, true);
    } finally {
      active = false;
      controls();
    }
  }

  async function cancelTaxonomyPreview(msgIndex) {
    const m = gridData?.chat?.messages?.[msgIndex];
    if (!m || !m.taxonomy_job_id || active || chatSending) return;
    if (!confirm("确定取消本次产品类型 / 产品细分类型预览？不会修改表格。")) return;
    active = true;
    controls();
    const statusEl = q("#s18ChatStatus");
    if (statusEl) statusEl.textContent = "正在取消产品类型预览…";
    try {
      await post("cancel-job", {job_id: m.taxonomy_job_id});
      await load();
      if (statusEl) statusEl.textContent = "已取消产品类型预览，数据未修改。";
    } catch (e) {
      if (statusEl) statusEl.textContent = `取消失败：${e.message}`;
      notice(`取消失败：${e.message}`, true);
    } finally {
      active = false;
      controls();
    }
  }

  function resetS18SugState() {
    __s18SugAdopted.clear();
    __s18SugRejudge.clear();
    __s18SugEdits.clear();
  }

  function refreshS18SugCount() {
    qa("#s18ChatLog .s18-sug-count").forEach(el => {
      const nMap = __s18SugAdopted.size;
      const nRej = __s18SugRejudge.size;
      if (nMap || nRej) {
        const parts = [];
        if (nMap) parts.push(`${nMap} 项映射`);
        if (nRej) parts.push(`${nRej} 项逐行复核`);
        el.textContent = `已勾选 ${parts.join(" · ")}`;
      } else {
        el.textContent = "勾选映射或逐行复核后发送「采纳这些意见」";
      }
    });
  }

  function autoGrowS18SugTextareas(rootEl) {
    // 只测量当前可见的 textarea，避免对折叠/离屏节点做无效重排
    const scope = rootEl || host;
    const els = [...(scope ? scope.querySelectorAll(".s18-sug-text") : qa(".s18-sug-text"))].filter(el => el.offsetParent !== null);
    if (!els.length) return;
    els.forEach(el => { el.style.height = "auto"; });
    const heights = els.map(el => Math.min(360, Math.max(140, Number(el.scrollHeight || 0) + 2)));
    els.forEach((el, i) => { el.style.height = heights[i] + "px"; });
  }

  function renderS18Suggestions(suggestions, ti) {
    if (!Array.isArray(suggestions) || !suggestions.length) return "";
    const rows = suggestions.map((s, si) => {
      const key = `${ti}:${si}`;
      if (!__s18SugEdits.has(key)) {
        const rawMaps = (s.value_maps && typeof s.value_maps === "object") ? s.value_maps : {};
        __s18SugEdits.set(key, {
          text: String(s.text || ""),
          maps: Object.entries(rawMaps).map(([from, to]) => ({ from: String(from ?? ""), to: String(to ?? "") })),
          cell_edits: (Array.isArray(s.cell_edits) ? s.cell_edits : []).map(ce => ({
            asin: String(ce.asin || ""),
            row_id: String(ce.row_id || ""),
            attribute: String(ce.attribute || s.attribute || ""),
            value: String(ce.value ?? ""),
            reason: String(ce.reason || ""),
          })),
          rejudge_requests: Array.isArray(s.rejudge_requests) ? s.rejudge_requests.map(r => ({ ...r })) : [],
        });
      }
      const ed = __s18SugEdits.get(key);
      const persistedAdopted = s.adopted === true;
      const rejudgeOnlyAdopted = persistedAdopted && s.adoption_stage === "rejudge_only";
      const mapsLocked = persistedAdopted && !rejudgeOnlyAdopted;
      const adoptedLabel = rejudgeOnlyAdopted ? "已复核（可继续采纳映射）" : "已采纳";
      if (mapsLocked) __s18SugAdopted.delete(key);
      if (persistedAdopted) __s18SugRejudge.delete(key);
      const adopted = !mapsLocked && __s18SugAdopted.has(key);
      const rejudgeChecked = !persistedAdopted && __s18SugRejudge.has(key);
      const locked = mapsLocked ? "disabled" : "";
      const mapRows = ed.maps.length
        ? ed.maps.map((p, mi) => `<div class="s18-sug-map-row">
            <input data-s18-sug-map="${key}:${mi}:from" value="${esc(p.from)}" placeholder="旧值" aria-label="${esc(s.attribute)}旧值" ${locked}>
            <span>→</span>
            <input data-s18-sug-map="${key}:${mi}:to" value="${esc(p.to)}" placeholder="建议新值" aria-label="${esc(s.attribute)}建议新值" ${locked}>
            ${mapsLocked ? "" : `<button type="button" class="s18-sug-del" data-s18-sug-del-map="${key}:${mi}" title="删除该取值映射">×</button>`}
          </div>`).join("")
        : `<div class="s18-help" style="margin:0 0 3px">暂无取值映射，可在左侧建议文本中说明</div>`;
      const cellRows = ed.cell_edits.length
        ? `<div class="s18-sug-cell-label">逐行修正（ASIN / 行 → 建议值）</div>` + ed.cell_edits.map((ce, ci) => `<div class="s18-sug-cell-row">
            <input data-s18-sug-cell="${key}:${ci}:asin" value="${esc(ce.asin || ce.row_id)}" placeholder="ASIN / 行" aria-label="ASIN或行号" ${locked}>
            <span>→</span>
            <input data-s18-sug-cell="${key}:${ci}:value" value="${esc(ce.value)}" placeholder="建议值" aria-label="逐行建议值" ${locked}>
            ${mapsLocked ? "" : `<button type="button" class="s18-sug-del" data-s18-sug-del-cell="${key}:${ci}" title="删除该逐行修正">×</button>`}
          </div>`).join("")
        : "";
      const rejudgeDesc = ed.rejudge_requests.map(r => {
        const attrs = Array.isArray(r.attributes) ? r.attributes.join("、") : "";
        return [attrs, r.scope || "", r.requirement || ""].filter(Boolean).join(" · ");
      }).join("；").slice(0, 260);
      const rejudgeSummary = ed.rejudge_requests.length
        ? `<div class="s18-sug-rejudge-box">
            <label class="s18-sug-rejudge-check${persistedAdopted ? " is-locked" : ""}">
              <input type="checkbox" data-s18-sug-rejudge="${key}" ${rejudgeChecked ? "checked" : ""} ${persistedAdopted ? "disabled" : ""}>
              <span>${rejudgeOnlyAdopted ? "已完成逐行多模态复核" : "执行逐行多模态复核（仅异常/分歧行，跳过已映射值）"}</span>
            </label>
            <div class="s18-help" style="margin:2px 0 0;color:#fbbf24">${esc(rejudgeDesc)}</div>
          </div>`
        : "";
      const cov = s.coverage && typeof s.coverage === "object" ? s.coverage : null;
      const covHtml = cov && cov.total > 0
        ? (cov.uncovered_count === 0
          ? `<div class="s18-help" style="margin:2px 0 0;color:#6ee7b7">唯一值覆盖 ${cov.covered}/${cov.total}（已全覆盖）</div>`
          : `<div class="s18-help" style="margin:2px 0 0;color:#fbbf24" title="${esc((cov.uncovered_sample || []).join(" / "))}">唯一值覆盖 ${cov.covered}/${cov.total}（余 ${cov.uncovered_count} 项未映射）</div>`)
        : "";
      const staleHtml = rejudgeOnlyAdopted
        ? `<div class="s18-help" style="margin:2px 0 0;color:#fbbf24">复核后建议可能已过期，可点「先给建议」刷新</div>`
        : "";
      return `<tr class="${mapsLocked ? "is-adopted is-locked" : ((adopted || rejudgeChecked) ? "is-adopted" : "")}" data-s18-sug-row="${key}" data-s18-sug-persisted="${mapsLocked ? "1" : "0"}">
        <td>${mapsLocked
          ? `<label class="s18-sug-check is-locked" title="该建议已采纳并应用，不可再次勾选"><input type="checkbox" checked disabled>${adoptedLabel}</label>`
          : `<label class="s18-sug-check" title="勾选后应用本行取值映射与逐行修正（不自动触发多模态重判）"><input type="checkbox" data-s18-sug-adopt="${key}" ${adopted ? "checked" : ""}>${adopted ? "已勾映射" : "采纳映射"}</label>`}</td>
        <td><div class="s18-sug-attr">${esc(s.attribute)} <span class="s18-sug-status ${persistedAdopted ? "adopted" : "pending"}">${persistedAdopted ? adoptedLabel : "未采纳"}</span></div><div class="s18-help" style="margin:2px 0 0">${ed.maps.length} 项取值 · ${ed.cell_edits.length} 项逐行${ed.rejudge_requests.length ? " · 可复核" : ""}</div>${covHtml}${staleHtml}</td>
        <td><textarea class="s18-sug-text" data-s18-sug-text="${key}" rows="6" placeholder="该属性的诊断/规则/边界/人工确认点" ${mapsLocked ? "readonly" : ""}>${esc(ed.text)}</textarea></td>
        <td>
          ${mapRows}
          ${mapsLocked ? "" : `<button type="button" class="s18-sug-add" data-s18-sug-add-map="${key}">＋ 添加取值映射</button>`}
          ${cellRows}
          ${rejudgeSummary}
        </td>
      </tr>`;
    }).join("");
    return `<div class="s18-sug-wrap" data-s18-sug-wrap="${ti}">
      <div class="s18-sug-bar">
        <b>按属性建议（一个属性一条）</b>
        <span>可直接修改建议文本和取值；勾选后在对话中发送「采纳这些意见」生成修改预览</span>
        <span class="s18-sug-count">${__s18SugAdopted.size ? `已勾选 ${__s18SugAdopted.size} 条建议` : "勾选/编辑后发送「采纳这些意见」"}</span>
      </div>
      <table class="s18-sug-table">
        <thead><tr><th style="width:68px">采纳</th><th style="width:150px">属性</th><th>建议文本 / 边界</th><th style="width:42%">建议取值（旧值 → 新值）</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
  }

  function _s18SelectedKeys() {
    const keys = new Set([...__s18SugAdopted, ...__s18SugRejudge]);
    return [...keys].map(k => {
      const [ti, si] = k.split(":").map(Number);
      return { ti, si, k };
    }).sort((a, b) => a.ti - b.ti || a.si - b.si);
  }

  function collectS18AdoptedSuggestions() {
    const msgs = gridData?.chat?.messages || [];
    const out = [];
    _s18SelectedKeys().forEach(({ ti, si, k }) => {
      const m = msgs[ti];
      const s = m && Array.isArray(m.suggestions) ? m.suggestions[si] : null;
      const ed = __s18SugEdits.get(k);
      if (!s || !ed) return;
      const wantMaps = __s18SugAdopted.has(k);
      const wantRejudge = __s18SugRejudge.has(k);
      const maps = {};
      if (wantMaps) {
        ed.maps.forEach(p => {
          const from = String(p.from || "").trim();
          const to = String(p.to || "").trim();
          if (from === to) return;
          maps[from === "(空)" ? "" : from] = to;
        });
      }
      const cellEdits = wantMaps
        ? ed.cell_edits.filter(ce => String(ce.value || "").trim() !== "" && String(ce.asin || ce.row_id || "").trim()).map(ce => ({
          asin: String(ce.asin || "").trim().toUpperCase(),
          row_id: String(ce.row_id || "").trim(),
          attribute: String(ce.attribute || s.attribute || "").trim(),
          value: String(ce.value || "").trim(),
          reason: String(ce.reason || "").trim(),
        }))
        : [];
      out.push({
        attribute: s.attribute,
        text: String(ed.text || "").trim(),
        value_maps: maps,
        cell_edits: cellEdits,
        rejudge_requests: wantRejudge ? (ed.rejudge_requests || []) : [],
      });
    });
    return out;
  }

  function collectS18AdoptMarks() {
    const msgs = gridData?.chat?.messages || [];
    const out = [];
    _s18SelectedKeys().forEach(({ ti, si, k }) => {
      const m = msgs[ti];
      const s = m && Array.isArray(m.suggestions) ? m.suggestions[si] : null;
      const ed = __s18SugEdits.get(k);
      const mapsLocked = s && s.adopted === true && s.adoption_stage !== "rejudge_only";
      if (!s || !ed || mapsLocked) return;
      const wantMaps = __s18SugAdopted.has(k);
      const wantRejudge = __s18SugRejudge.has(k);
      const maps = {};
      if (wantMaps) {
        ed.maps.forEach(p => {
          const from = String(p.from || "").trim();
          const to = String(p.to || "").trim();
          if (from === to) return;
          maps[from === "(空)" ? "" : from] = to;
        });
      }
      const cellEdits = wantMaps
        ? ed.cell_edits.filter(ce => String(ce.value || "").trim() !== "" && String(ce.asin || ce.row_id || "").trim()).map(ce => ({
          asin: String(ce.asin || "").trim().toUpperCase(),
          row_id: String(ce.row_id || "").trim(),
          attribute: String(ce.attribute || s.attribute || "").trim(),
          value: String(ce.value || "").trim(),
          reason: String(ce.reason || "").trim(),
        }))
        : [];
      out.push({
        turn: ti,
        suggestion: si,
        text: String(ed.text || "").trim(),
        value_maps: maps,
        cell_edits: cellEdits,
        rejudge_requests: wantRejudge ? (ed.rejudge_requests || []) : [],
      });
    });
    return out;
  }

  function buildS18AdoptMessage(userText, adopted) {
    return [
      "用户明确要求：采纳以下已勾选并可能手工编辑过的属性标准化建议，生成修改预览（mode 必须为 apply）。",
      "请严格按以下采纳方案输出 value_maps / cell_edits / rejudge_requests，必须保留用户编辑后的建议文本和取值，不要遗漏或擅自改回。",
      "【已采纳建议】",
      ...adopted.map((item, i) => `${i + 1}. ${JSON.stringify(item)}`),
      `原始用户消息：${userText}`,
    ].join("\n");
  }

  function s18SplitMapValue(v) {
    return String(v || "").split(/[、，,\/／+＋]+/).map(x => x.trim()).filter(Boolean);
  }

  // 采纳前覆盖校验：value_maps 是模型挑出的“要改的旧值”，不是全量标准词表。
  // 把不在映射旧值里、也不在建议目标/目标分项里的当前唯一值列出来，提醒人工确认。
  // 若本轮是 rejudge（带 rejudge_requests），不会执行 value_maps，故跳过，避免误报。
  function s18CoverageGaps(adopted) {
    const gaps = [];
    const source = gridData?.suggestions || {};
    for (const item of adopted) {
      const maps = item.value_maps || {};
      if (!Object.keys(maps).length) continue;
      const attr = String(item.attribute || "");
      const g = source[attr];
      if (!g || !Array.isArray(g.unique_values) || !g.unique_values.length) continue;
      const froms = new Set(Object.keys(maps).map(x => String(x).trim()).filter(Boolean));
      const atoms = new Set(["未明确"]);
      for (const value of Object.values(maps)) {
        const target = String(value || "").trim();
        if (!target) continue;
        atoms.add(target);
        s18SplitMapValue(target).forEach(part => atoms.add(part));
      }
      const missing = [];
      let rows = 0;
      for (const u of g.unique_values) {
        const value = String(u.value ?? "").trim();
        if (!value || value === "未明确" || froms.has(value) || atoms.has(value)) continue;
        const parts = s18SplitMapValue(value);
        if (parts.length && parts.every(part => atoms.has(part))) continue; // 多选组合分项均为标准值
        missing.push({value, count: Number(u.count || 0)});
        rows += Number(u.count || 0);
      }
      if (missing.length) gaps.push({attribute: attr, missing, rows,
        total: g.unique_values.length, mapCount: froms.size});
    }
    return gaps;
  }

  function renderChatLog(opts = {}) {
    const log = q("#s18ChatLog"), stream = q("#s18ChatStream");
    if (!log) return;
    const keepScroll = !!(opts && opts.keepScroll);
    const prevScrollTop = keepScroll && stream ? stream.scrollTop : 0;
    const msgs = gridData?.chat?.messages || [];
    if (!msgs.length) {
      log.innerHTML = '<div class="s18-chat-empty">需要区分相近含义时，点「先给建议」查看 AI 的判断依据，再决定采纳哪些调整。</div>';
      return;
    }
    // 多轮对话后历史建议/唯一值 diff 会累积到数万 DOM 节点（实测 4.3 万）。
    // 默认只显示“上一轮对话”和“最近一轮建议表”（以及其紧邻的用户消息）；
    // 其他更早的对话整体放进 <details> 折叠。历史轮次不重建完整映射/预览表，
    // 否则每次发送或确认预览都要同步重建整页，Chrome 会报“页面无响应”。
    let lastAssistantIdx = -1;
    for (let i = msgs.length - 1; i >= 0; i--) {
      if (msgs[i] && msgs[i].role === "assistant" && !msgs[i].taxonomy) { lastAssistantIdx = i; break; }
    }
    let lastTaxonomyIdx = -1;
    for (let i = msgs.length - 1; i >= 0; i--) {
      if (msgs[i] && msgs[i].role === "assistant" && msgs[i].taxonomy && !msgs[i].dismissed) { lastTaxonomyIdx = i; break; }
    }
    let lastAdviceIdx = -1;
    for (let i = msgs.length - 1; i >= 0; i--) {
      const mm = msgs[i] || {};
      if (mm.role === "assistant" && String(mm.mode || "").toLowerCase() === "advise"
          && Array.isArray(mm.suggestions) && mm.suggestions.length) { lastAdviceIdx = i; break; }
    }
    const visible = new Set();
    const keepRound = (assistantIdx) => {
      if (assistantIdx < 0) return;
      visible.add(assistantIdx);
      if (assistantIdx > 0 && msgs[assistantIdx - 1] && msgs[assistantIdx - 1].role === "user") {
        visible.add(assistantIdx - 1);
      }
    };
    keepRound(lastAssistantIdx);
    keepRound(lastAdviceIdx);
    if (lastTaxonomyIdx >= 0) visible.add(lastTaxonomyIdx);
    msgs.forEach((m, idx) => {
      if (chatPending?.id && m.proposal_id && chatPending.id === m.proposal_id) keepRound(idx);
    });
    const rendered = msgs.map((m, idx) => {
      if (m.role === "user") {
        return `<div class="s18-dsh-turn user"><div class="s18-dsh-bubble">${esc(m.text || "")}</div></div>`;
      }
      const isPending = Boolean(chatPending?.id && m.proposal_id && chatPending.id === m.proposal_id);
      const detailed = visible.has(idx);
      const diffs = detailed ? (isPending ? (chatPending.unique_value_diff || []) : (m.unique_value_diff || [])) : [];
      const cells = detailed ? (isPending ? (chatPending.cell_preview || []) : (m.cell_preview || [])) : [];
      const dels = detailed ? (isPending ? (chatPending.deleted_rows || []) : (m.deleted_rows || [])) : [];
      const isAdvice = String(m.mode || "").toLowerCase() === "advise";
      const actionsHtml = isPending
        ? `<div class="s18-dsh-actions">
            <span class="s18-plan-badge fix">预览未应用（${chatPending.changed_cells || 0} 格${chatPending.changed_rows ? ` · 删行 ${chatPending.changed_rows}` : ""}）</span>
            <div class="s18-row">
              <button type="button" class="btn-sm btn-ghost" data-chat-discard="${idx}">取消预览</button>
              <button type="button" class="btn-sm btn-ok" data-chat-apply="${esc(chatPending.id)}">确认应用到表格</button>
            </div>
          </div>`
        : (isAdvice
            ? `<div class="s18-dsh-actions"><span class="s18-plan-badge advise">建议方案（未改表）</span></div>`
            : (m.changed_cells || m.changed_rows ? `<div class="s18-dsh-actions"><span class="s18-help" style="margin:0">涉及 ${(m.affected_attributes || []).length} 个属性 · ${m.changed_cells || 0} 格${m.changed_rows ? ` · 删行 ${m.changed_rows}` : ""}</span></div>` : ""));

      return `<div class="s18-dsh-turn assistant">
        <div class="s18-dsh-avatar">DS</div>
        <div class="s18-dsh-bubble is-full">
          <div class="s18-dsh-reply-text">${esc(m.text || "")}</div>
          ${detailed && Array.isArray(m.suggestions) && m.suggestions.length ? renderS18Suggestions(m.suggestions, idx) : ""}
          ${detailed && m.taxonomy && Array.isArray(m.taxonomy.types) ? `<div class="s18-dsh-section">${taxonomyHtml(m.taxonomy, m.correction_report)}
            ${m.unchanged ? `<p class="s18-help">当前表格已符合分类，无需重复写入。</p>` : m.applied
              ? `<div class="s18-dsh-actions"><span class="s18-plan-badge clean">已写入表中</span></div>`
              : `<div class="s18-dsh-actions">
                   <span class="s18-help" style="margin:0">产品类型预览尚未写入表格</span>
                   <div class="s18-row">
                     <button type="button" class="btn-sm btn-ghost" data-taxonomy-cancel="${idx}">取消预览</button>
                     <button type="button" class="btn-sm btn-ok" data-taxonomy-apply="${esc(m.proposal_id || "")}">写入表中</button>
                   </div>
                 </div>`}
          </div>` : ""}
          ${renderUniqueDiffMarkup(diffs)}
          ${renderInlineDiffExcelMarkup(cells, dels)}
          ${actionsHtml}
        </div>
      </div>`;
    });
    foldedChatHtml = new Map();
    const parts = [];
    for (let i = 0; i < msgs.length;) {
      if (visible.has(i)) {
        parts.push(rendered[i]);
        i += 1;
        continue;
      }
      const start = i;
      while (i < msgs.length && !visible.has(i)) i += 1;
      const n = i - start;
      const foldId = `fold_${start}_${i}`;
      foldedChatHtml.set(foldId, rendered.slice(start, i).join(""));
      parts.push(`<details class="s18-history-fold" data-fold-id="${foldId}"><summary>更早的历史对话 · ${n} 条（已折叠，点击展开）</summary><div class="s18-history-fold-body"></div></details>`);
    }
    log.innerHTML = parts.join("");
    log.querySelectorAll("details.s18-history-fold[data-fold-id]").forEach(det => {
      det.addEventListener("toggle", () => {
        if (!det.open) return;
        const body = det.querySelector(".s18-history-fold-body");
        const fid = det.getAttribute("data-fold-id");
        if (body && !body.childElementCount && foldedChatHtml.has(fid)) {
          body.innerHTML = foldedChatHtml.get(fid);
          autoGrowS18SugTextareas(body);
        }
      });
    });

    log.querySelectorAll("[data-chat-discard]").forEach(btn => {
      btn.onclick = async () => {
        const pending = chatPending;
        try { await post("dsh-chat-discard"); }
        catch (e) { notice("取消预览失败，请重试。" + e.message, true); return; }
        if (pending !== chatPending) return;
        chatPending = null;
        if (gridData?.chat) gridData.chat.pending_proposal = null;
        renderChatLog();
        renderExcelGrid();
        controls();
        const statusEl = q("#s18ChatStatus");
        if (statusEl) statusEl.textContent = "已取消本次预览，数据未修改。";
      };
    });
    log.querySelectorAll("[data-chat-apply]").forEach(btn => {
      btn.onclick = () => applyChatProposal();
    });
    log.querySelectorAll("[data-taxonomy-apply]").forEach(btn => {
      btn.onclick = () => applyTaxonomyProposal(btn.getAttribute("data-taxonomy-apply") || "");
    });
    log.querySelectorAll("[data-taxonomy-cancel]").forEach(btn => {
      btn.onclick = () => cancelTaxonomyPreview(Number(btn.getAttribute("data-taxonomy-cancel")));
    });
    autoGrowS18SugTextareas();
    if (stream && msgs.length && !opts.startAtSheet) stream.scrollTop = keepScroll ? prevScrollTop : stream.scrollHeight;
    refreshS18SugCount();
    controls();
  }

  function renderChatDiff() {
    renderChatLog();
  }

  async function loadGrid(selectedFile, epoch) {
    const requestId = ++gridRequest;
    try {
      const res = await options.api(`/api/std-workspace/grid?file=${encodeURIComponent(selectedFile)}`);
      if (requestId !== gridRequest || epoch !== generation || selectedFile !== options.getFile()) return;
      const changed = gridData?.version !== res.version;
      if (changed) {
        selectedSugVals.clear();
        sugValFilter = mergeTarget = "";
        sugAsinExpanded = false;
      }
      gridData = res;
      prepareAttrList();
      const badge = q("#s18DshBadge");
      if (badge) {
        badge.className = `s18-plan-badge ${res.dsh_available ? "clean" : "fix"}`;
        badge.textContent = res.dsh_available ? "DeepSeek CLI 就绪" : "对话不可用 · 仍可快速统一";
        badge.title = res.dsh_path || "";
      }
      if (!activeSugAttr || !res.suggestions?.[activeSugAttr]) activeSugAttr = attrList[0]?.name || "";
      if (!chatSending) {
        chatPending = res.chat?.pending_proposal || null;
      }
      renderAttrSuggestion(activeSugAttr);
      renderExcelGrid();
      const chatMsgs = res.chat?.messages || [];
      const lastM = chatMsgs[chatMsgs.length - 1];
      const chatSig = `${res.chat?.session_id || ""}|${chatMsgs.length}|${String(lastM?.content || lastM?.text || "").length}|${chatPending?.id || ""}|${lastM?.proposal_id || ""}`;
      if (chatSig !== lastChatSig || !q("#s18ChatLog")?.childElementCount) {
        lastChatSig = chatSig;
        renderChatLog({startAtSheet: !chatPending});
      }
      if (!chatPending && !pagedPreview?.quick) jumpToArea("s18QuickDesk");
      controls();
    } catch (e) {
      if (epoch === generation && requestId === gridRequest) {
        gridData = null;
        attrList = [];
        renderAttrSuggestion("");
        renderExcelGrid();
        controls();
        const bodyEl = q("#s18ExcelBody");
        if (bodyEl) bodyEl.innerHTML = `<tr><td class="s18-error">工作表加载失败：${esc(e.message)}</td></tr>`;
      }
    }
  }

  async function pollChatJob(jobId, epoch) {
    clearTimeout(chatPollTimer);
    if (epoch !== generation || !jobId || jobId !== activeChatJobId) return;
    try {
      const job = await options.api(`/api/std-workspace/job?file=${encodeURIComponent(file)}&id=${encodeURIComponent(jobId)}`);
      if (epoch !== generation || jobId !== activeChatJobId) return;
      const statusEl = q("#s18ChatStatus");
      if (job.status === "pending" || job.status === "running") {
        if (statusEl) statusEl.textContent = job.message || "DeepSeek CLI 处理中…";
        chatPollTimer = setTimeout(() => pollChatJob(jobId, epoch), 1500);
        return;
      }
      chatSending = false;
      activeChatJobId = "";
      if (job.status === "done" && job.result) {
        const res = job.result;
        if (gridData) {
          gridData.chat = { session_id: res.session_id || gridData.chat?.session_id || "", messages: res.messages || gridData.chat?.messages || [] };
        }
        if (String(res.mode || "").toLowerCase() === "apply" || res.proposal) {
          __s18SugAdopted.clear();
          __s18SugRejudge.clear();
        }
        chatPending = res.proposal ? {
          id: res.proposal.id,
          reply: res.reply,
          unique_value_diff: res.unique_value_diff || [],
          cell_preview: res.cell_preview || [],
          deleted_rows: res.deleted_rows || [],
          warnings: res.warnings || [],
          changed_cells: res.changed_cells || 0,
          changed_rows: res.changed_rows || 0,
        } : null;
        const resultMode = String(res.mode || "").toLowerCase();
        if (statusEl) statusEl.textContent = chatPending
          ? `预览已生成（${chatPending.changed_cells} 格），请核对改动前后唯一值后确认应用。`
          : (resultMode === "advise" ? "已给出建议（未修改表格）；如需执行请回复确认，例如「按上面执行」。" : "已回复（无单元格变更）。");
        renderChatLog();
        renderExcelGrid();
      } else {
        if (statusEl) statusEl.textContent = `失败：${job.message || job.status}`;
        notice(`处理失败：${job.message || job.status}`, true);
      }
      controls();
    } catch (e) {
      if (epoch === generation && jobId === activeChatJobId) {
        chatSending = false;
        activeChatJobId = "";
        const statusEl = q("#s18ChatStatus");
        if (statusEl) statusEl.textContent = `查询失败：${e.message}`;
        controls();
      }
    }
  }

  async function sendDshChat(forcedText, rejudgeValues) {
    const input = q("#s18ChatInput");
    const fromButton = typeof forcedText === "string" && forcedText.trim();
    const msg = (fromButton ? forcedText : (input?.value || "")).trim();
    if (!msg) { notice("请先在下方对话框输入标准化要求，或点击属性表头复制建议。", true); return; }
    if (options.isRunning()) { notice("当前有流水线运行，请结束后再操作步骤18。", true); return; }
    const adopted = collectS18AdoptedSuggestions();
    // 2026-12-25: 用户勾选建议后说「按建议表选中的意见进行处理」时，旧正则
    // (只认 采纳/按所选/按勾选/按采纳) 既不算 wantsAdopt 也不算 wantsModify，
    // 导致勾选被静默忽略、只发出 13 字原文，CLI 只能按上一轮上下文作答。
    // 「建议表/选中/处理」也是明确的采纳并执行语义；"先给建议"按钮是 fromButton，
    // 即使曾勾选过也必须只要建议、不能把旧勾选误当成本轮采纳。
    const wantsAdopt = /采纳|采用.*意见|按所选|按勾选|按采纳|建议表|选中|勾选/.test(msg);
    if (!rejudgeValues && wantsAdopt && !adopted.length) {
      notice("请先勾选要采纳的属性建议（可先编辑建议文本和取值）。", true);
      return;
    }
    const wantsModify = !fromButton && /采纳|采用|应用|执行|按上面|按所选|按勾选|确认|改表|修改|处理|建议表|选中/.test(msg);
    if (adopted.length && wantsModify) {
      const gaps = s18CoverageGaps(adopted);
      if (gaps.length) {
        const lines = gaps.slice(0, 10).map(g => {
          const vals = g.missing.slice(0, 10).map(m => `${m.value}×${m.count}`).join("；");
          return `• ${g.attribute}：${g.missing.length}个值（${g.rows}行）未覆盖\n  ${vals}${g.missing.length > 10 ? ` …等共${g.missing.length}个` : ""}`;
        });
        if (gaps.length > 10) lines.push(`…还有 ${gaps.length - 10} 个属性`);
        console.warn("[步骤18 采纳覆盖校验] 未覆盖唯一值", gaps);
        const check = `发送前检查：这些当前唯一值既不在 value_maps 的旧值里，也不在建议的标准值/目标里，可能漏映射：\n\n${lines.join("\n")}\n\n这些值有些可能本来就是正确的标准值。\n点「取消」返回补充映射；点「确定」仍然发送。\n完整清单已输出到浏览器控制台。`;
        if (!window.confirm(check)) return;
      }
    }
    const sendMsg = (adopted.length && wantsModify) ? buildS18AdoptMessage(msg, adopted) : msg;
    const adoptMarks = (adopted.length && wantsModify) ? collectS18AdoptMarks() : [];
    const epoch = generation;
    chatSending = true;
    controls();
    const statusEl = q("#s18ChatStatus");
    if (statusEl) statusEl.textContent = rejudgeValues ? "正在提交所选商品复核…" : "正在发送给 DeepSeek Harness CLI…";
    try {
      const r = await post("dsh-chat", { message: sendMsg, selected_attrs: activeSugAttr ? [activeSugAttr] : [], adopt_marks: adoptMarks, rejudge_values: rejudgeValues });
      if (epoch !== generation) return;
      chatPending = null;
      renderChatLog();
      renderExcelGrid();
      if (input && !fromButton) input.value = "";
      activeChatJobId = r.job_id;
      pollChatJob(r.job_id, generation);
    } catch (e) {
      if (epoch !== generation) return;
      chatSending = false;
      if (statusEl) statusEl.textContent = `提交失败：${e.message}`;
      notice(`提交失败：${e.message}`, true);
      controls();
    }
  }

  function bindExcelAndChatControls() {
    qa("[data-s18-jump]").forEach(button => {
      button.onclick = () => {
        jumpToArea(button.dataset.s18Jump);
        if (button.dataset.s18Jump === "s18ChatLog") q("#s18ChatInput").focus({preventScroll:true});
      };
    });
    q("#s18AttrSearch").oninput = renderAttrQuickBar;
    q("#s18AttrFilters").onclick = e => {
      const button = e.target.closest("[data-quick-filter]");
      if (!button) return;
      quickOnly = button.dataset.quickFilter === "ready";
      renderAttrQuickBar();
      q("#s18AttrQuickBar").scrollTop = 0;
    };
    q("#s18AttrQuickBar").onclick = e => {
      const button = e.target.closest("[data-quick-attr]");
      if (button) selectAttribute(button.dataset.quickAttr);
    };
    q("#s18ValDeleteRows")?.addEventListener("click", deleteSelectedRows);
    q("#s18GridRefresh")?.addEventListener("click", () => loadGrid(file, generation));
    q("#s18GridSearch")?.addEventListener("input", e => { gridSearch = e.target.value; gridPage = 0; renderExcelGrid(); });
    q("#s18GridOnlyChanged")?.addEventListener("change", e => { gridOnlyChanged = !!e.target.checked; gridPage = 0; renderExcelGrid(); });
    q("#s18AttrSugClose")?.addEventListener("click", () => selectAttribute(""));
    q("#s18AttrRenameCol")?.addEventListener("click", async () => {
      if (!activeSugAttr) return;
      const targetAttr = activeSugAttr;
      const rawNext = prompt(`修改属性名称（仅修改列名，不影响该列已标注的取值，可在下方「操作记录与回滚」中撤销）：`, targetAttr);
      if (rawNext === null) return;
      const nextName = String(rawNext || "").trim();
      if (!nextName || nextName === targetAttr) return;
      try {
        await post("rename-attribute", { attribute: targetAttr, new_name: nextName });
        options.toast?.(`已将属性「${targetAttr}」重命名为「${nextName}」`, "ok");
        await load();
        await loadGrid(file, generation);
        selectAttribute(nextName);
      } catch (e) {
        notice(`重命名属性失败：${e.message}`, true);
      }
    });
    q("#s18AttrDeleteCol")?.addEventListener("click", async () => {
      if (!activeSugAttr) return;
      const targetAttr = activeSugAttr;
      if (!confirm(`确定删除整列属性「${targetAttr}」吗？\n删除后该列将从当前工作表及交付表中移除（可在下方「操作记录与回滚」中恢复）。`)) return;
      try {
        await post("delete-attribute", { attribute: targetAttr });
        renderAttrSuggestion("");
        options.toast?.(`已删除属性列「${targetAttr}」`, "ok");
        await load();
        await loadGrid(file, generation);
      } catch (e) {
        notice(`删除属性列失败：${e.message}`, true);
      }
    });
    q("#s18AttrSugCopy")?.addEventListener("click", () => {
      const sug = activeSugAttr ? gridData?.suggestions?.[activeSugAttr] : null;
      if (sug?.copy_prompt) {
        appendToChatInput(sug.copy_prompt);
        options.toast?.(`已将「${activeSugAttr}」的标准化建议复制到对话框`, "ok");
      }
    });
    q("#s18CopyAllSuggestions")?.addEventListener("click", () => {
      const sugs = gridData?.suggestions || {};
      const lines = (gridData?.columns || [])
        .map(c => sugs[c])
        .filter(s => s && s.needs_fix && s.copy_prompt)
        .map(s => s.copy_prompt);
      if (!lines.length) {
        options.toast?.("当前没有待清洗的属性建议", "info");
        return;
      }
      appendToChatInput(`请一次性对以下 ${lines.length} 个属性执行标准化：\n` + lines.join("\n"));
      options.toast?.(`已将 ${lines.length} 个待清洗属性的建议复制到对话框`, "ok");
    });
    q("#s18ChatSend")?.addEventListener("click", sendDshChat);
    q("#s18ChatSuggest")?.addEventListener("click", () => sendDshChat(S18_DEFAULT_SUGGEST_PROMPT));
    q("#s18ChatInput")?.addEventListener("keydown", e => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && !q("#s18ChatSend")?.disabled) {
        e.preventDefault();
        sendDshChat();
      }
    });
    q("#s18ChatClearInput")?.addEventListener("click", () => { const el = q("#s18ChatInput"); if (el) { el.value = ""; el.focus(); } });
    const chatLogEl = q("#s18ChatLog");
    if (chatLogEl) {
      chatLogEl.addEventListener("input", e => {
        const el = e.target;
        if (!el || !el.matches) return;
        if (el.matches("[data-s18-sug-text]")) {
          const ed = __s18SugEdits.get(el.getAttribute("data-s18-sug-text"));
          if (ed) ed.text = el.value;
          el.style.height = "auto";
          el.style.height = Math.min(360, Math.max(140, Number(el.scrollHeight || 0) + 2)) + "px";
          return;
        }
        if (el.matches("[data-s18-sug-map]")) {
          const parts = String(el.getAttribute("data-s18-sug-map") || "").split(":");
          if (parts.length !== 4) return;
          const key = parts[0] + ":" + parts[1], mi = Number(parts[2]), field = parts[3];
          const ed = __s18SugEdits.get(key);
          if (ed && ed.maps[mi]) {
            if (field === "to" && !("s18PrevTo" in el.dataset)) el.dataset.s18PrevTo = ed.maps[mi].to;
            ed.maps[mi][field] = el.value;
          }
          return;
        }
        if (el.matches("[data-s18-sug-cell]")) {
          const parts = String(el.getAttribute("data-s18-sug-cell") || "").split(":");
          if (parts.length !== 4) return;
          const key = parts[0] + ":" + parts[1], ci = Number(parts[2]), field = parts[3];
          const ed = __s18SugEdits.get(key);
          if (ed && ed.cell_edits[ci]) {
            ed.cell_edits[ci][field] = el.value;
            if (field === "asin" && /^B0[A-Z0-9]{8}$/i.test(el.value.trim())) {
              ed.cell_edits[ci].asin = el.value.trim().toUpperCase();
            }
          }
        }
      });
      chatLogEl.addEventListener("change", e => {
        const mapEl = e.target && e.target.matches && e.target.matches("[data-s18-sug-map]") ? e.target : null;
        if (mapEl) {
          const parts = String(mapEl.getAttribute("data-s18-sug-map") || "").split(":");
          if (parts.length !== 4 || parts[3] !== "to") return;
          const ed = __s18SugEdits.get(parts[0] + ":" + parts[1]);
          const mi = Number(parts[2]);
          const prevTo = String(mapEl.dataset.s18PrevTo || "").trim();
          delete mapEl.dataset.s18PrevTo;
          const newTo = String(ed && ed.maps[mi] ? ed.maps[mi].to : "").trim();
          if (!ed || !prevTo || !newTo || prevTo === newTo) return;
          // 典型场景：原映射 重力自动出水→重力自动补水，你把目标改成重力自动出水。
          // 此时新目标本身就是某条映射的旧值；原来的目标「重力自动补水」会留在表里。
          // 若新的目标链已有别的去向，也不能只改 A→B 而漏掉 B→新目标。
          const isOldValue = ed.maps.some(p => String(p.from || "").trim() === newTo);
          if (!isOldValue) return;
          const already = ed.maps.some(p => String(p.from || "").trim() === prevTo
            && String(p.to || "").trim() === newTo);
          if (already) return;
          const addIt = confirm(
            `检测到你把目标值改为「${newTo}」，它本身还是一条映射的旧值。\n\n` +
            `原来的目标「${prevTo}」如果仍存在于表中，会因为没有映射而保留旧值。\n\n` +
            `是否自动补一条映射：\n「${prevTo}」→「${newTo}」？\n\n` +
            `点「取消」则不自动添加，可以手动调整映射。`
          );
          if (addIt) {
            ed.maps.push({from: prevTo, to: newTo});
            renderChatLog({keepScroll: true});
            options.toast?.(`已补映射：${prevTo} → ${newTo}`, "ok");
          }
          return;
        }
        const chk = e.target && e.target.matches && e.target.matches("[data-s18-sug-adopt]") ? e.target : null;
        if (chk) {
          const key = chk.getAttribute("data-s18-sug-adopt");
          if (chk.checked) __s18SugAdopted.add(key); else __s18SugAdopted.delete(key);
          const row = chk.closest("tr[data-s18-sug-row]");
          if (row) row.classList.toggle("is-adopted", __s18SugAdopted.has(key) || __s18SugRejudge.has(key));
          refreshS18SugCount();
          return;
        }
        const rchk = e.target && e.target.matches && e.target.matches("[data-s18-sug-rejudge]") ? e.target : null;
        if (!rchk) return;
        const rkey = rchk.getAttribute("data-s18-sug-rejudge");
        if (rchk.checked) __s18SugRejudge.add(rkey); else __s18SugRejudge.delete(rkey);
        const rrow = rchk.closest("tr[data-s18-sug-row]");
        if (rrow) rrow.classList.toggle("is-adopted", __s18SugAdopted.has(rkey) || __s18SugRejudge.has(rkey));
        refreshS18SugCount();
      });
      chatLogEl.addEventListener("click", e => {
        const el = e.target && e.target.closest ? e.target : null;
        if (!el) return;
        const addBtn = el.closest("[data-s18-sug-add-map]");
        if (addBtn) {
          const key = addBtn.getAttribute("data-s18-sug-add-map");
          const ed = __s18SugEdits.get(key);
          if (ed) {
            ed.maps.push({ from: "", to: "" });
            const newIndex = ed.maps.length - 1;
            renderChatLog({ keepScroll: true });
            const input = q(`[data-s18-sug-map="${key}:${newIndex}:from"]`);
            if (input) {
              input.scrollIntoView({ block: "nearest" });
              input.focus();
            }
          }
          return;
        }
        const delMap = el.closest("[data-s18-sug-del-map]");
        if (delMap) {
          const parts = String(delMap.getAttribute("data-s18-sug-del-map") || "").split(":");
          if (parts.length === 3) {
            const ed = __s18SugEdits.get(parts[0] + ":" + parts[1]);
            if (ed) { ed.maps.splice(Number(parts[2]), 1); renderChatLog({ keepScroll: true }); }
          }
          return;
        }
        const delCell = el.closest("[data-s18-sug-del-cell]");
        if (delCell) {
          const parts = String(delCell.getAttribute("data-s18-sug-del-cell") || "").split(":");
          if (parts.length === 3) {
            const ed = __s18SugEdits.get(parts[0] + ":" + parts[1]);
            if (ed) { ed.cell_edits.splice(Number(parts[2]), 1); renderChatLog({ keepScroll: true }); }
          }
        }
      });
    }
    const setChatExpanded = (on) => {
      const box = q("#s18ExcelWorkspace");
      const btn = q("#s18ChatExpand");
      if (!box) return;
      if (on && !box.classList.contains("s18-expanded")) {
        expandedShellHome = { parent: box.parentElement, next: box.nextSibling };
        document.body.appendChild(box);
        expandedShell = box;
      }
      box.classList.toggle("s18-expanded", !!on);
      if (!on && expandedShellHome) {
        const home = expandedShellHome;
        expandedShellHome = null;
        expandedShell = null;
        if (home.parent && box.parentElement === document.body) {
          const before = home.next && home.next.parentElement === home.parent ? home.next : null;
          home.parent.insertBefore(box, before);
        }
      }
      if (btn) {
        btn.textContent = on ? "还原面板" : "放大面板";
        btn.setAttribute("aria-pressed", on ? "true" : "false");
      }
    };
    q("#s18ChatExpand")?.addEventListener("click", () => {
      const box = q("#s18ExcelWorkspace");
      setChatExpanded(!(box && box.classList.contains("s18-expanded")));
    });
    document.addEventListener("keydown", e => {
      if (e.key !== "Escape") return;
      const box = q("#s18ExcelWorkspace");
      if (box && box.classList.contains("s18-expanded")) setChatExpanded(false);
    });
    q("#s18ChatReset")?.addEventListener("click", async () => {
      if (!confirm("确定清空当前 DeepSeek CLI 对话记录并开启新会话？（已应用的表格数据不受影响）")) return;
      try {
        await post("dsh-chat-reset");
        chatPending = null;
        resetS18SugState();
        if (gridData) gridData.chat = { session_id: "", messages: [] };
        renderChatLog();
        renderExcelGrid();
        controls();
        const statusEl = q("#s18ChatStatus");
        if (statusEl) statusEl.textContent = "已开启新会话";
      } catch (e) { notice(e.message, true); }
    });
  }
  return {mount,load,isExporting:selectedFile=>exportingFiles.has(selectedFile),_coverageGaps:s18CoverageGaps};
})();
