/* Paginated read-only views of the current category's VOC evidence. */
window.Step20Discovery = (() => {
  let version = 0;
  let category = "";
  let subtype = "";
  let view = "cards";
  let page = 1;
  let search = "";
  let dim = "";
  let card = "";
  let delta = "";
  let context = "";
  const labels = {cards:"机会卡", deltas:"四维差异", reviews:"评论证据"};
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]));
  const pill = (text, action, value = "", disabled = false) => `<button type="button" class="s19-tab" data-action="${action}" data-value="${esc(value)}" ${disabled ? "disabled" : ""}>${esc(text)}</button>`;
  const field = (k,v) => v ? `<p><b>${esc(k)}</b>　${esc(v)}</p>` : "";
  const asin = (a,domain) => domain && /^[A-Z0-9]{10}$/.test(a)
    ? `<a target="_blank" rel="noopener noreferrer" href="https://www.${esc(domain)}/dp/${esc(a)}">${esc(a)}</a>` : esc(a);
  const box = (content) => `<article style="border:1px solid var(--line,#637383);border-radius:10px;padding:14px;margin:10px 0;overflow-wrap:anywhere">${content}</article>`;
  function reset() {
    version++;
    category = subtype = card = delta = context = search = dim = "";
    view = "cards"; page = 1;
  }
  function cardHtml(c, domain) {
    const members = c.members.map(a => asin(a,domain)).join(" · ");
    return box(`<small>${esc(c.source)}　${esc(c.priority || "")}</small><h3>${esc(c.title)}</h3>` +
      field("现有解法",c.solution) + field("收益与代价",c.tradeoff) + field("剩余缺口",c.gap) +
      field("候选方向",c.concept) + field("验证计划",c.plan) +
      (c.scope || []).map(s => field("",s)).join("") +
      field("步骤 18 关联属性",(c.attrs || []).join(" · ")) +
      (members ? `<details><summary>涉及商品（${c.members.length}）</summary>${members}</details>` : "") +
      pill("查看评论证据","evidence",c.id) + pill(`关联差异（${c.deltas.length}）`,"related",c.id));
  }
  function deltaHtml(d,domain) {
    const examples = (d.examples || []).map(x => `<p>${asin(x.asin,domain)} → ${(x.peers || []).map(p =>
      asin(p.asin,domain) + " " + esc(p.value) + (p.same_band ? "（同价带）" : "")).join(" · ") || "缺少可比老品"}</p>`).join("");
    return box(`<small>${esc(d.dim)} · ${esc(d.subtype)} · ${esc(d.level)}</small><h3>${esc(d.title)}</h3>` +
      field("老品基线",`命中 ${d.old_count ?? "—"} / 已知 ${d.old_known ?? "—"} / 全部 ${d.old_n ?? "—"}`) +
      field("验证任务",d.task) +
      `<details><summary>目标商品与对照</summary>${d.members.map(a => asin(a,domain)).join(" · ")}${examples}</details>` +
      pill(`关联机会（${d.related.length}）`,"opportunities",d.id));
  }
  function evidenceHtml(e,domain) {
    return box(`<small>${esc(e.role)} · ${esc(e.country)} · ${esc(e.date)}</small><h3>${esc(e.experience || e.rid)}</h3>` +
      `<p>${asin(e.asin,domain)}　${esc(e.brand)}　${esc(e.type)}　${esc(e.subtype)}</p>` +
      field("标准化属性",Object.entries(e.attributes || {}).map(([k,v]) => k + "＝" + v).join(" · ")) +
      `<details><summary>评论原文 · ${esc(e.rid)}</summary><blockquote>${esc(e.text)}</blockquote><small>pangolinfo_reviews.jsonl · 第 ${esc(e.line)} 行</small></details>` +
      pill(e.card_title,"card",e.card));
  }
  async function render(body,file,selectedSubtype) {
    if (category !== file || subtype !== selectedSubtype) {
      reset(); category = file; subtype = selectedSubtype;
    }
    const req = ++version;
    const params = new URLSearchParams({file,view,page,search,dim,card,delta,subtype:subtype === "__ALL__" ? "" : subtype});
    body.innerHTML = '<p role="status">正在读取机会与证据…</p>';
    try {
      const res = await fetch("/api/step20-voc/discovery?" + params);
      const data = await res.json();
      if (!res.ok || !data.ok) throw Error(data.error || "读取失败");
      if (req !== version) return;
      page = data.page;
      const selector = view === "deltas" ? `<select aria-label="创新维度" data-dim>${["","功能","结构","材料","技术"].map(d => `<option value="${d}" ${dim===d?"selected":""}>${d || "全部维度"}</option>`).join("")}</select>` : "";
      const renderItem = {cards:cardHtml,deltas:deltaHtml,reviews:evidenceHtml}[view];
      body.innerHTML = `<nav aria-label="创新与机会视图">${Object.entries(labels).map(([v,l]) => pill(l,"view",v,v===view && !context)).join(" ")}</nav>
        <form data-find style="display:flex;gap:8px;flex-wrap:wrap;margin:12px 0">${selector}
        <input type="search" aria-label="搜索机会与证据" placeholder="搜索需求、ASIN、品牌或证据" value="${esc(search)}"><button>搜索</button></form>
        ${context ? '<p>当前关联范围：'+esc(context)+' '+pill("清除关联","clear")+'</p>' : ""}
        <p class="tiny">${data.warnings.map(esc).join(" ")} ${view==="deltas" ? "差异与机会按共同变体和关联属性匹配，效果待核。" : ""}</p>
        <div aria-live="polite">${data.total} 条 · 第 ${data.page} / ${data.pages} 页　
        ${pill("上一页","prev","",page<=1)} ${pill("下一页","next","",page>=data.pages)}</div>
        ${data.items.map(x => renderItem(x,data.domain)).join("") || '<p>当前范围没有可核查记录。</p>'}`;
      body.querySelector("[data-find]").onsubmit = event => {
        event.preventDefault(); search = event.currentTarget.querySelector("input").value.trim(); page=1; render(body,file,subtype);
      };
      const sel = body.querySelector("[data-dim]");
      if (sel) sel.onchange = () => { dim=sel.value; page=1; render(body,file,subtype); };
      body.querySelectorAll("[data-action]").forEach(b => b.onclick = () => {
        const {action,value} = b.dataset;
        if (action === "prev") page--;
        else if (action === "next") page++;
        else {
          page=1; card=delta=context=search=dim="";
          if (action === "view") view=value;
          if (action === "evidence" || action === "related" || action === "card") {
            view={evidence:"reviews",related:"deltas",card:"cards"}[action]; card=value;
            context=b.closest("article").querySelector("h3").textContent;
          }
          if (action === "opportunities") {view="cards";delta=value;context=b.closest("article").querySelector("h3").textContent;}
        }
        render(body,file,subtype);
      });
    } catch (err) {
      if (req === version) body.textContent="机会工作台读取失败：" + err.message;
    }
  }
  return {render,reset,cancel:() => {version++;}};
})();
