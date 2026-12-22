
const workspaceNames = {
  create: "新建类目", share: "共享设置", reports: "报告与下载", run: "运行控制",
  keywords: "关键词清单", standards: "选品标准", attributes: "属性集", standardize: "标准化", voc: "VOC 分析",
  archive: "归档与产物", logs: "运行日志", monitor: "监控与告警", config: "配置中心",
  amazon: "亚马逊登录", verify: "远程验证", accounts: "账号与权限", audit: "操作日志",
  readonly: "只读视图", login: "登录页", integrated: "整合市场报告", runAlert: "运行失败与中断",
  monthFallback: "目标月份缺失"
};
const globalWorkspaces = new Set(["amazon", "verify", "accounts", "audit", "readonly", "login"]);
const workspaceDrafts = new Map();
let activeWorkspace = null;

const panelButton = (page, text = workspaceNames[page]) => `<button type="button" class="btn" data-panel="${page}" aria-haspopup="dialog">${esc(text)}</button>`;
const actionButton = (text, options = {}) => `<button type="button" class="btn ${options.primary ? "btn-primary" : ""}" data-review-action="${esc(text)}">${esc(text)}</button>`;
const workspaceSection = (title, content) => `<section class="wp-section"><h3>${esc(title)}</h3>${content}</section>`;
const workspaceActions = (...items) => `<div class="wp-actions">${items.join("")}</div>`;
const formGrid = (...fields) => `<div class="wp-grid">${fields.join("")}</div>`;
const emptyWorkspace = text => `<p class="wp-empty">${esc(text)}</p>`;
const helpText = text => `<p class="wp-help">${esc(text)}</p>`;
const workspaceColumns = (...items) => `<div class="wp-columns">${items.join("")}</div>`;
const workspacePane = (label, content) => `<section class="wp-pane"><h3>${esc(label)}</h3>${content}</section>`;
const workspaceDetails = (label, content) => `<details class="wp-disclosure"><summary>${esc(label)}</summary>${content}</details>`;
const workspaceNotice = (text, tone = "info") => `<p class="wp-notice wp-notice-${tone}">${esc(text)}</p>`;
const workspaceMetrics = (...items) => `<dl class="wp-metrics">${items.map(([label, value]) =>
  `<div><dt>${esc(label)}</dt><dd>${esc(value ?? "—")}</dd></div>`).join("")}</dl>`;
const workspaceCheck = (label, checked = false, name = label) => `<label class="wp-check"><input type="checkbox" name="${esc(name)}" ${checked ? "checked" : ""}> ${esc(label)}</label>`;
const propertyLabel = state => ({
  confirmed: "已确认", passed: "已续跑", pending: "待确认", pending_confirm: "待确认", rejected: "已否决",
  not_ready: "未到达", unverified: "待核验"
})[state] || "暂无记录";

function field(label, {name = label, value = "", type = "text", placeholder = "", wide = false} = {}) {
  const common = `name="${esc(name)}" placeholder="${esc(placeholder)}"`;
  const input = type === "textarea"
    ? `<textarea ${common}>${esc(value)}</textarea>`
    : `<input type="${type}" ${common} value="${type === "password" ? "" : esc(value)}" ${type === "password" ? 'autocomplete="new-password"' : ""}>`;
  return `<label class="wp-field ${wide ? "wp-span" : ""}"><span>${esc(label)}</span>${input}</label>`;
}

function selectField(label, options, value = "", name = label) {
  return `<label class="wp-field"><span>${esc(label)}</span><select name="${esc(name)}">${options.map(entry => {
    const [key, text] = Array.isArray(entry) ? entry : [entry, entry];
    return `<option value="${esc(key)}" ${key === value ? "selected" : ""}>${esc(text)}</option>`;
  }).join("")}</select></label>`;
}

function workspaceTable(columns, rows, fallback = "暂无记录", {group = "", tags = [], emptyTable = false} = {}) {
  if (!rows.length && !emptyTable) return emptyWorkspace(fallback);
  const contents = rows.length ? rows.map((row, index) =>
    `<tr${group ? ` data-filter-item="${esc(tags[index] ?? "")}"` : ""}>${row.map(cell => `<td>${cell}</td>`).join("")}</tr>`).join("") :
    `<tr><td colspan="${columns.length}" class="wp-empty-cell">${esc(fallback)}</td></tr>`;
  return `<div class="snapshot-table-wrap wp-table-wrap"><table class="wp-table"><thead><tr>${columns.map(column =>
    `<th scope="col">${esc(column)}</th>`).join("")}</tr></thead><tbody ${group ? `data-filter-items="${group}"` : ""}>${contents}</tbody></table></div>`;
}

const selectFilter = (label, target, options) => `<label class="wp-field wp-filter"><span>${esc(label)}</span>
  <select data-filter-for="${target}">${options.map(([key, value]) => `<option value="${esc(key)}">${esc(value)}</option>`).join("")}</select></label>`;
const searchFilter = (label, target) => `<label class="wp-field wp-filter"><span>${esc(label)}</span>
  <input type="search" data-filter-for="${target}"></label>`;

function workspaceFileRows(category, numbers) {
  const steps = numbers.map(n => category.steps[n]).filter(Boolean);
  return steps.flatMap(step => step.files.map((file, index) => [
    `STEP ${String(step.number).padStart(2, "0")}`, esc(file.name), `${formatNumber(file.size)} 字节`,
    `<button type="button" class="btn btn-sm" data-workspace-step="${step.number}" data-file-index="${index}">查看</button>`
  ]));
}

const categoryOptions = () => CATEGORIES.map(category => [category.id, `${category.name} · ${category.month || "—"} · ${category.market || category.site || "—"}`]);
const MARKET_OPTIONS = [["US","美国 · US"], ["UK","英国 · UK"], ["DE","德国 · DE"], ["FR","法国 · FR"], ["IT","意大利 · IT"],
  ["ES","西班牙 · ES"], ["CA","加拿大 · CA"], ["JP","日本 · JP"], ["MX","墨西哥 · MX"], ["BR","巴西 · BR"],
  ["AU","澳大利亚 · AU"], ["IN","印度 · IN"], ["AE","阿联酋 · AE"]];

function createWorkspace(category) {
  return workspaceSection("类目与数据周期", formGrid(
    field("类目名称", {placeholder: "例如 Cutting Boards"}), selectField("市场", MARKET_OPTIONS, "US"),
    field("研究年月", {type: "month", value: SNAPSHOT.generated.slice(0, 7), name: "researchMonth"}),
    selectField("数据周期", [["fixed_month", "固定月份 · 长期任务"], ["recent30", "最近 30 天 · 临时任务"]], "fixed_month", "period")
  ) + helpText("创建时按市场与研究年月生成类目名称。临时任务使用最近 30 天的数据。")) +
  workspaceSection("配置来源与卖家精灵账号", formGrid(
    selectField("复制自（模板 / 现有类目）", [["", "默认模板"], ...categoryOptions()], category.id),
    field("卖家精灵账号"), field("卖家精灵密码", {type: "password"}))) +
  workspaceSection("榜单 URL", formGrid(field("Best Sellers 链接（可留空）",
    {type: "textarea", wide: true, placeholder: "多个链接可用分号隔开"})) +
    helpText("链接应属于所选市场。新品榜由工作流生成。")) +
  workspaceActions(actionButton("创建并选中", {primary: true}));
}

function runWorkspace(category) {
  const steps = category.steps.filter(applicable).map(step => [String(step.number), `${String(step.number).padStart(2, "0")} · ${step.name}`]);
  return workspaceMetrics(["当前状态", categoryStates[category.group][0]], ["完成步骤", progressText(category)],
    ["最近运行", category.run_time || "—"]) +
    workspaceSection("运行载体", formGrid(selectField("配置文件", categoryOptions(), category.id, "targetCategory"),
      selectField("运行模式", ["继承配置", "离线 dry-run", "真实运行"], "继承配置", "runMode"),
      selectField("目标步骤（仅单步执行或重置时使用）", steps, "", "targetStep")) +
      workspaceActions(actionButton("全流程运行 / 断点续跑", {primary: true}), actionButton("仅运行选定步骤"), actionButton("中断当前运行"))) +
    workspaceSection("配置与归档", workspaceActions(actionButton("重置步骤及下游"), actionButton("手动快照归档"),
      actionButton("重读配置"), panelButton("standards"))) +
    workspaceDetails("最近运行记录", workspaceTable(["时间", "状态", "累积耗时"], category.run_time
      ? [[timeCell(category.run_time), esc(categoryStates[category.group][0]), esc(formatDuration(category.duration))]] : [])) +
    workspaceDetails("正式工作台连接", helpText("正式运行、实时日志和接入服务需要在原工作台执行。本页面使用本地快照预览。"));
}

function reportWorkspace(category) {
  const report = category.report || {}, indicators = report.indicators || [], notes = report.advice || [];
  const overview = notes.find(row => row[0] === "指标概况")?.[1];
  const factors = report["四维度拆解"]?.["维度明细"] || [];
  const sections = [...new Set(indicators.map(row => row[0]))];
  const verdicts = [...new Set(indicators.map(row => row[2]))];
  const warning = report.report_outdated || report.settings_stale
    ? workspaceNotice(report.report_outdated ? "当前为旧版指标报告，审阅前需重新运行步骤 15。" : "选品标准已改动，审阅前需重新运行步骤 15。", "warn") : "";
  const trend = Object.entries(report["趋势明细"] || {}).map(([label, series]) => {
    const rows = [...(series.words || []), {name:"合计趋势", values: series.total || []}];
    return workspaceDetails(label, helpText(`均值 · ${series.mean ?? "—"}`) +
      workspaceTable(["关键词", ...(series.months || [])], rows.map(row => [row.name, ...row.values].map(esc))));
  }).join("");
  const google = report["季节Google趋势"];
  const season = google?.months?.length ? workspaceDetails("季节性 Google 趋势", helpText(`${google.start_month} 至 ${google.end_month} · 最近 12 个月明细`) +
    workspaceTable(["关键词", ...google.months.slice(-12)], (google.series || []).map(row =>
      [row.name, ...(row.values || []).slice(-12)].map(esc)))) : "";
  const legacy = Object.entries(report.legacy || {}).map(([name, [headers, ...rows]]) =>
    workspaceDetails(`旧版报告 · ${name}`, workspaceTable(headers, rows.map(row => row.map(esc))))).join("");
  const reviewActions = warning ? panelButton("run", "打开运行控制 · 重跑步骤 15") :
    (indicators.length ? actionButton("否决（不推荐进入）") + actionButton(report.decision === "rejected"
      ? "改选：继续深挖该类目" : "继续深挖该类目", {primary: true}) : "");
  return warning + workspaceMetrics(["审核状态", propertyLabel(report.decision)], ["指标数", indicators.length],
    ["审核记录", [report.decided_by, report.decided_at].filter(Boolean).join(" · ") || "—"]) +
    workspaceColumns(workspacePane("指标概况", overview ? helpText(overview) : emptyWorkspace("快照暂无指标概况。")),
      workspacePane("AI 市场建议", notes.some(row => row[0] !== "指标概况") ?
        notes.filter(row => row[0] !== "指标概况").map(([label, text]) => `<h4>${esc(label === "AI建议" ? "能否进入" : label)}</h4><p class="wp-prose">${esc(text)}</p>`).join("")
        : emptyWorkspace("快照暂无建议。"))) +
    (factors.length ? workspaceDetails("四维度判定拆解", workspaceTable(["维度", "评级", "核心证据"], factors.map(item =>
      [item["维度"], item["评级"], item["核心证据"]].map(esc)))) : "") +
    (indicators.length ? workspaceActions(selectFilter("按判定筛选指标", "indicators", [["", "全部"], ...verdicts.map(s => [s, s])])) :
      emptyWorkspace("当前快照尚无可审阅的步骤 15 指标。")) +
    sections.map(section => {
      const rows = indicators.filter(row => row[0] === section);
      return workspaceSection(section, workspaceTable(["指标", "判定", "实际值", "原表标准", "定义与证据"], rows.map(
        ([, name, verdict, value, standard, unit, definition, evidence]) => [esc(name), esc(verdict),
          esc(`${value}${unit && unit !== "—" ? ` ${unit}` : ""}`), esc(standard), workspaceDetails("查看依据",
            helpText(definition || "暂无定义") + helpText(evidence || "暂无证据"))]),
      undefined, {group: "indicators", tags: rows.map(row => row[2])}));
    }).join("") + legacy + trend + season +
    workspaceDetails("步骤 15 归档产物", workspaceTable(["步骤", "产物", "大小", "操作"], workspaceFileRows(category, [15]))) +
    workspaceActions(actionButton("下载 PDF"), reviewActions, panelButton("standards"), panelButton("integrated"));
}

function keywordsWorkspace(category) {
  const review = category.keyword_review || {}, fallback = category.keyword_lists || {};
  const core = review.core?.effective || fallback.used || [];
  const tail = review.longtail?.manual?.length ? review.longtail.manual : review.longtail?.crawl || [];
  const inject = review.inject_only || {};
  const candidateRows = (review.candidates || []).map(word => [esc(word.word), esc(word.verdict || "未判定"),
    esc(word.volume ?? "—"), esc(word.cpc ?? "—"), keywordChoice(word.word, "coreWords")]);
  const pools = Object.entries(review.longtail?.dimensions || {});
  const area = (label, words, name) => field(label, {name, type: "textarea", value: words.join("\n")});
  return workspaceMetrics(["当前模式", review.mode_label || "—"], ["已用核心大词", core.length], ["关键词闸门", propertyLabel(category.reviews?.keywords)]) +
    workspaceSection("搜索计划与开品门槛", formGrid(
      selectField("关键词模式", [["auto","自动"], ["manual","人工清单"], ["stop","人工停止"]], review.mode || "auto"),
      field("开品门槛 GATE_MIN_QUALIFIED", {type: "number", value: review.gate ?? category.config?.GATE_MIN_QUALIFIED ?? ""})) +
      (review.plan ? helpText(review.plan) : "") + workspaceActions(actionButton("保存门槛"),
        ...(review.stopped ? [actionButton("解除关键词抓取暂停")] : []))) +
    workspaceColumns(
      workspacePane("核心大词", area("人工清单（用于步骤 09 抓取及步骤 10 判定）", core, "coreWords") +
        workspaceDetails("候选词池", workspaceTable(["词", "判定", "月搜索量", "CPC", "操作"], candidateRows, "暂无候选词。"))),
      workspacePane("长尾词", area("人工清单（用于步骤 09 抓取和报告）", tail, "tailWords") +
        workspaceDetails("长尾词池", pools.length ? pools.map(([group, words]) => `<h4>${esc(group)}</h4>${workspaceActions(
          ...words.map(word => keywordChoice(word, "tailWords", word)))}`).join("") : emptyWorkspace("暂无长尾候选词。")))) +
    workspaceSection("仅注入词与不注入词", formGrid(area("仅注入（只用于步骤 10 判定）", inject.words || fallback.injected || [], "injectWords"),
      area("不注入（仍参与抓取）", inject.excluded || [], "excludedWords")) +
      workspaceActions(actionButton("保存仅注入词"), actionButton("清空仅注入"))) +
    workspaceDetails("关键词报告与候选证据", workspaceTable(["步骤", "产物", "大小", "操作"], workspaceFileRows(category, [8, 4]).slice(0, 14))) +
    workspaceActions(actionButton("重新加载"), actionButton("保存并应用"), actionButton("确认关键词并继续", {primary: true}));
}

const keywordChoice = (word, target, label = "加入") => `<button type="button" class="btn btn-sm"
  data-keyword-word="${esc(word)}" data-keyword-target="${target}">${esc(label)}</button>`;

function attributesWorkspace(category) {
  const attributes = category.attribute_spec || [];
  const details = category.attribute_details || {}, bands = details.bands || {}, coverage = details.coverage || {};
  const bandNames = details.order?.length ? details.order : Object.keys(coverage);
  const matrix = bandNames.length ? workspaceTable(["属性", ...bandNames], attributes.map(([name]) => [esc(name),
    ...bandNames.map(band => {
      const rate = coverage[band]?.[name]?.["覆盖率"];
      return rate == null ? "—" : esc(new Intl.NumberFormat("zh-CN", {style:"percent", maximumFractionDigits: 1}).format(rate));
    })])) : emptyWorkspace("快照中暂无价格段提及率数据。");
  const exclusions = (title, names) => workspacePane(title, workspaceTable(["属性", "范围", "操作"], names.map(name =>
    [esc(name), esc(title), workspaceActions(actionButton(`恢复「${name}」`), actionButton(`强制加回「${name}」`))])));
  return workspaceMetrics(["属性数", attributes.length], ["规格状态", propertyLabel(details.status || category.reviews?.attributes)],
    ["确认时间", details.confirmed_at || "—"]) +
    workspaceSection("步骤 16 执行模式", formGrid(selectField("提取方式",
      [["rolling","长期任务 · 沿用已有属性集滚动锚定"], ["cold","临时任务 / 新类目冷启动"],
       ["reuse","复用已确认属性集，直接进入步骤 17"]], category.task_type === "recent" ? "cold" : "rolling")) +
      workspaceActions(actionButton("执行下一步"))) +
    workspaceSection("属性集", workspaceTable(["#", "属性名", "价格段", "属性说明", "操作"], attributes.map(([name, hint], index) => [
      String(index + 1), field("属性名", {name: `attr-name-${index}`, value: name}), esc((bands[name] || []).join(" / ") || "—"),
      field("属性说明", {name: `attr-hint-${index}`, value: hint}), actionButton(`移除「${name}」`)
    ]), "暂无已提取的属性。") +
    formGrid(field("新增属性名"), field("属性说明（可选）")) + workspaceActions(actionButton("添加属性"))) +
    workspaceDetails("属性 × 价格段文案提及率矩阵", helpText("供人工参考，比例表示商品文案提及该属性的频率。") + matrix) +
    workspaceSection("已排除属性（不要清单）", workspaceColumns(exclusions("本市场", details.local_exclusions || []),
      exclusions("全类目", details.catalog_exclusions || [])) + formGrid(field("排除属性名"),
      selectField("排除范围", [["mkt","本市场"], ["catalog","全类目"]], "mkt")) + workspaceActions(actionButton("加入不要清单"))) +
    workspaceActions(actionButton("重新加载"), actionButton("保存属性集"), actionButton("确认属性集", {primary: true}));
}

function standardizeWorkspace(category) {
  const data = category.standard_review || {};
  const attrs = data.attributes || (category.attribute_spec || []).map(([name, hint]) => ({name, hint, values: []}));
  const items = attrs.map((attr, i) => `<details class="wp-disclosure" data-filter-item="">
    <summary>${esc(attr.name)} · ${attr.values.length} 个快照取值</summary>
    ${workspaceCheck("选择整列", false, `std-attr-${i}`)}
    ${attr.values.map(({value, count}, j) => workspaceCheck(`${value} · ${count} 条`, false, `std-value-${i}-${j}`)).join("")}</details>`);
  const history = (data.history || []).map(entry => [esc(entry.version), timeCell(entry.created_at), esc(entry.kind),
    esc(entry.requirement), actionButton(`回滚至 ${entry.version}`)]);
  const exportState = data.export?.exists ? (data.export.stale ? "交付版本已失效" : "当前版本已交付") : "暂无交付";
  return workspaceMetrics(["当前版本", data.version || "未初始化"], ["标注行数", data.row_count], ["交付状态", exportState]) +
    (data.stale ? workspaceNotice("步骤 16 或 17 的上游已更新，需要重新导入步骤 17。", "warn") : "") +
    workspaceColumns(
      workspacePane("1. 选要处理的内容", searchFilter("查找属性或取值", "std-values") +
        `<div class="wp-picker" data-filter-items="std-values">${items.join("") || emptyWorkspace("尚无标准化输入，请先完成步骤 17。")}</div>`),
      workspacePane("2. 说说你想怎么改", field("你的要求", {type: "textarea", placeholder: "例如：归并同义取值，证据不足时保留原值"}) +
        selectField("重判时读取资料", [["auto","自动：文字优先，图片补充"], ["text","只看商品文字"], ["vision","只看商品图片"]], "auto") +
        workspaceActions(actionButton("归并选中值"), actionButton("所选整列逐行审核"), actionButton("预览处理", {primary: true})))) +
    workspaceSection("处理任务", workspaceTable(["任务", "状态", "进度", "操作"], [], "快照未包含后台处理队列。") +
      workspaceActions(actionButton("重新导入步骤17"), actionButton("二审「否」的依据"))) +
    workspaceSection("3. 核对本次处理", `<div data-standard-preview>${emptyWorkspace("选择内容并填写要求后，可先核对本次处理范围。")}</div>` +
      workspaceActions(actionButton("清除预览"), actionButton("确认应用"))) +
    workspaceDetails("操作记录与回滚", workspaceTable(["版本", "时间", "操作类型", "要求", "操作"], history, "暂无版本记录。")) +
    workspaceDetails("归档与交付文件", workspaceTable(["步骤", "产物", "大小", "操作"], workspaceFileRows(category, [19, 18, 17]).slice(0, 20))) +
    workspaceActions(actionButton("重新加载"), actionButton("确认当前结果并导出交付", {primary: true}));
}

const configGroups = {
  "类目与月份": ["CAT", "LIST_URLS", "SITE", "MARKET", "TRAFFIC_MONTH", "COMPETITOR_MONTH", "TREND_MONTH"],
  "LLM 文本接口": ["LLM_BASE_URL", "LLM_MODEL", "LLM_NO_THINK", "LLM_API_KEY"],
  "LLM 视觉接口": ["VISION_BASE_URL", "VISION_MODEL", "VISION_API_KEY"],
  "业务参数与门槛": ["FILTER_REQUIREMENT", "SCREEN_REQUIREMENT", "BATCH_FILTER", "FILTER_JUDGE_TRIES", "FILTER_JUDGE_FALLBACK", "FILTER_JUDGE_WORKERS", "LLM_TIMEOUT", "GATE_MIN_QUALIFIED", "GATE_NEW_SELLERS", "LONGTAIL_PER_DIM", "MONTHLY_SALES_MIN"],
  "卖家精灵 MCP": ["SS_MCP_URL", "SS_MCP_KEY"],
  "卖家精灵账号与浏览器": ["SS_PROFILE", "SS_ACTIVE_ACCOUNT", "SS_QUOTA_WINDOW_START", "SS_QUOTA_WINDOW_END", "SS_FORCE_RESUBMIT"],
  "兜底（浏览器补抓）": ["FALLBACK"],
  "抓取与复核": ["REQUEST_MIN_INTERVAL", "REQUEST_MAX_INTERVAL", "FETCH_WORKERS", "FETCH_LONG_EVERY", "FETCH_LONG_MIN", "FETCH_LONG_MAX", "REVIEW_LIMIT", "REVIEW_AUTO", "REVIEW_MIN_RATE", "REVIEW_POLICY", "EXPORT_STATUS_WAIT", "EXPORT_STATUS_INTERVAL", "QUERY_WAIT_TIMEOUT", "CORE_SEARCH_PAGES", "LONGTAIL_SEARCH_PAGES"],
  "推送与运行": ["WECOM_WEBHOOK", "DATA_ROOT", "DRY_RUN", "VOC_ENABLED"]
};
const restrictedConfig = new Set(["LLM_API_KEY", "VISION_API_KEY", "SS_MCP_KEY", "SS_ACCOUNTS", "WECOM_WEBHOOK"]);

function configWorkspace(category) {
  return workspaceActions(searchFilter("查找配置项", "config-groups"), actionButton("查看脱敏 YAML"), actionButton("重读配置")) +
    `<div data-filter-items="config-groups">${Object.entries(configGroups).map(([name, keys], index) =>
      `<details class="wp-disclosure" data-filter-item="" ${index === 0 ? "open" : ""}><summary>${name}</summary>
      ${formGrid(...keys.map(key => {
        const value = category.config?.[key];
        if (typeof value === "boolean") return selectField(key, [["true","开启"], ["false","关闭"]], String(value));
        return field(key, {value: value ?? "", type: restrictedConfig.has(key) ? "password"
          : key === "LIST_URLS" ? "textarea" : typeof value === "number" ? "number" : "text",
        placeholder: restrictedConfig.has(key) ? "真实值仅在工作台管理" : "快照未提供"});
      }))}</details>`).join("")}</div>` + workspaceActions(actionButton("保存配置并备份", {primary: true}));
}

const logSeverity = step => step.status === "FAILED" ? "CRIT" : ["INTERRUPTED", "UNKNOWN"].includes(step.status) ? "WARN" : "INFO";
const abnormalSteps = category => category.steps.filter(step => logSeverity(step) !== "INFO");
const monthFallbackStep = category => abnormalSteps(category).find(step => step.reason?.includes("[MONTH_FALLBACK_CONFIRM]"));
const stepLink = (step, text = "查看步骤") => `<button type="button" class="btn btn-sm" data-workspace-step="${step.number}">${text}</button>`;

function logWorkspace(category) {
  const rows = category.steps.filter(step => step.start || step.end || step.reason)
    .map(step => `<div data-filter-item="${logSeverity(step)}"><time>${esc(step.end || step.start || "—")}</time>
      <span class="wp-log-${logSeverity(step).toLowerCase()}">${logSeverity(step)}</span>
      <span>STEP ${String(step.number).padStart(2, "0")} · ${esc(step.name)} · ${esc(stepStates[step.status]?.[0] || step.status)}
      ${step.reason ? ` · ${esc(step.reason)}` : ""}</span></div>`).join("");
  return workspaceActions(selectFilter("日志级别", "execution-log", [["","全部级别"],["INFO","INFO"],["WARN","WARN"],["CRIT","CRIT / ERROR"]]),
    workspaceCheck("自动滚动", false), '<label class="wp-check"><input type="checkbox" disabled> 完整日志</label>',
    actionButton("清屏"), actionButton("恢复快照记录")) +
    helpText("当前显示步骤状态文件中的执行记录。实时流和完整日志在正式工作台查看。") +
    `<div class="wp-console" data-filter-items="execution-log">${rows || emptyWorkspace("暂无执行记录。")}</div>`;
}

function monitorWorkspace(category) {
  const checks = category.health?.checks || [];
  const flagged = abnormalSteps(category);
  return workspaceMetrics(["体检时间", category.health?.checked_at || "—"], ["检查项", checks.length], ["异常步骤", flagged.length]) +
    workspaceSection("步骤 21 体检", checks.length ? `<div class="wp-checks">${checks.map(row =>
      `<article><strong>${esc(row.name)}</strong><span class="wp-level">${esc(row.level)}</span><p>${esc(row.message)}</p></article>`).join("")}</div>`
      : emptyWorkspace("暂无体检结果，完成最后一步后生成。")) +
    workspaceSection("运行告警", workspaceTable(["时间", "步骤", "级别", "原因", "操作"], flagged.map(step =>
      [timeCell(step.end || step.start), esc(step.name), esc(logSeverity(step)), esc(step.reason || "—"), stepLink(step)]),
      "快照没有失败或中断步骤。") + workspaceActions(...(flagged.length ? [panelButton("runAlert")] : []),
      ...(monthFallbackStep(category) ? [panelButton("monthFallback")] : []), panelButton("logs"), panelButton("archive", "查看体检产物"), panelButton("verify")));
}

function runAlertWorkspace(category) {
  const failed = abnormalSteps(category);
  return workspaceNotice(failed.some(step => step.status === "FAILED") ? "流水线运行失败，检查失败步骤和原因后再续跑。" :
    failed.length ? "流水线已中断，可从步骤记录核对最后状态。" : "当前快照暂无运行中断记录。", failed.length ? "warn" : "info") +
    workspaceTable(["步骤", "状态", "原因", "操作"], failed.map(step =>
      [esc(step.name), esc(stepStates[step.status]?.[0]), esc(step.reason), stepLink(step, "查看步骤状态卡")])) +
    workspaceActions(panelButton("logs"), panelButton("monitor"));
}

function monthFallbackWorkspace(category) {
  const step = monthFallbackStep(category);
  if (!step) return emptyWorkspace("当前快照没有需要确认的目标月份缺失记录。");
  const key = step.reason.match(/TRAFFIC_MONTH|COMPETITOR_MONTH/)?.[0] || "";
  const month = step.reason.match(/目标月 (\S+)/)?.[1] || category.config?.[key];
  return workspaceNotice(`卖家精灵下拉中没有步骤 ${step.number} 配置的目标月份。`, "warn") +
    workspaceMetrics(["配置键", key || "—"], ["原目标月", month], ["替代数据周期", "最近30天"]) +
    helpText("正式工作台中，同意会更新类目配置，随后需要重跑本步骤。") +
    workspaceActions(panelButton("logs", "查看可用月份记录"), actionButton("保留原月份"),
      actionButton("改为最近30天", {primary: true}));
}

function vocWorkspace(category) {
  const step = category.steps[20];
  const available = step.status !== "NOT_APPLICABLE";
  const overall = stepStates[step.status]?.[0] || stepStates.UNKNOWN[0];
  const entries = VOC_RESERVED.map(module => `<button type="button" class="btn" data-workspace-step="${module.id}">${module.code} ${esc(module.title)}</button>`);
  const reserved = available ? workspaceActions(...entries) : emptyWorkspace("此来源流程不包含 VOC。");
  return workspaceSection("VOC 模块预留入口", reserved) +
    workspaceSection(`实际步骤 20 · ${overall}`, workspaceTable(["步骤", "报告与审计", "大小", "操作"], workspaceFileRows(category, [20]),
      available ? "当前归档暂无 VOC 产物。" : "没有 VOC 产物。"));
}

function standardsWorkspace() {
  const rules = SNAPSHOT.standards || [];
  const sections = [...new Set(rules.map(rule => rule.priority))];
  const heading = workspaceNotice("所有类目共用一套标准。正式工作台由管理员修改，标准变化后须重跑步骤 15。");
  return heading + workspaceActions(searchFilter("搜索指标或公式", "market-rules")) +
    (rules.length ? `<div data-filter-items="market-rules">${sections.map(section => workspaceSection(section, rules
      .filter(rule => rule.priority === section).map(rule => {
        const name = rule.name;
        return `<article class="wp-rule" data-filter-item="">
          ${workspaceCheck(name, rule.enabled, `rule-enabled-${name}`)}
          ${helpText(`计算公式 · ${rule.formula}`)}
          ${rule.automatic ? formGrid(field("自动判定阈值", {type: "number", name: `rule-limit-${name}`, value: rule.limit}),
            ...(rule.second_limit ? [field("新品销额占比阈值（%）", {type: "number", name: `rule-limit2-${name}`, value: rule.limit2})] : [])) :
            helpText(`标准 · ${rule.standard}`)}
          ${helpText(`原表 · ${rule.original_standard}`)}${helpText(rule.automatic_note)}</article>`;
      }).join(""))).join("")}</div>` : emptyWorkspace("没有可读取的指标设置快照。")) +
    workspaceActions(panelButton("reports"), actionButton("保存指标标准", {primary: true}));
}

function shareWorkspace(category) {
  const shares = category.shares || [];
  return workspaceMetrics(["创建人", category.creator || "未记录"], ["创建时间", category.created_at || "—"]) +
    workspaceSection("已共享账号", workspaceTable(["账号", "权限", "操作"], shares.map(user => [
      esc(user.name), user.level === "run" ? "可以跑" : "只能看", actionButton(`撤销「${user.name}」的共享`)
    ]), "当前没有已共享账号。")) +
    workspaceSection("新增共享或调整权限", formGrid(field("共享给（账号名）"),
      selectField("共享权限", [["view","只能看"], ["run","可以跑"]], "view")) +
      workspaceActions(actionButton("共享 / 改级别", {primary: true})) + helpText("撤销共享只影响下次访问，正在运行的任务会继续。"));
}

const localReportUrl = value => typeof value === "string" && value.startsWith("file:///") ? value : "";
function localArtifactButton(value, label, download = false) {
  const uri = localReportUrl(value);
  return uri ? `<a class="btn btn-sm" href="${esc(uri)}" ${download ? "download" : 'target="_blank" rel="noopener"'}>${esc(label)}</a>` : "—";
}

function integratedWorkspace(category) {
  const data = category.integrated || {}, sources = data.sources || {};
  const html = localReportUrl(sources.integrated);
  const inputs = [[8, "关键词报告", "keyword"], [18, "标准化交付", "product"], [20, "VOC 报告", "voc"]];
  return workspaceMetrics(["HTML 成品", html ? "已生成" : "未生成"], ["更新时间", data.updated || "—"],
    ["源文件", `${inputs.filter(([, , key]) => localReportUrl(sources[key])).length} / 3`]) +
    workspaceSection("整合报告预览", html ? workspaceActions(localArtifactButton(html, "在新标签打开"),
      localArtifactButton(html, "下载 HTML", true)) + `<iframe class="wp-report-frame" sandbox title="整合市场报告" src="${esc(html)}"></iframe>` :
      emptyWorkspace("当前类目没有可预览的整合 HTML 报告。三份源文件齐备后可在正式工作台生成。")) +
    workspaceSection("报告源文件", workspaceTable(["步骤", "输入", "状态", "下载"], inputs.map(([step, label, key]) => [
      `STEP ${String(step).padStart(2, "0")}`, label, sources[key] ? "已找到" : "缺失",
      localArtifactButton(sources[key], "下载源文件", true)
    ])) + workspaceActions(actionButton("生成 / 刷新整合报告")));
}

function amazonWorkspace() {
  const waiting = `<div class="wp-actions wp-login-wait">
    ${field("登录等待（秒）", {type: "number", value: 180})}
    ${workspaceActions(actionButton("取消等待"), actionButton("刷新状态"))}
  </div>`;
  return workspaceSection("账号与出口槽位", waiting +
    workspaceTable(["槽位", "出口类型", "站点", "代理地址（脱敏）", "登录态 / 有效性", "状态", "操作"], [],
      "离线快照中没有会话槽位。", {emptyTable: true})) +
    workspaceColumns(
      workspacePane("添加本地槽位", formGrid(field("本地槽位名称"), selectField("本地槽位站点", MARKET_OPTIONS, "US")) +
        workspaceActions(actionButton("添加本地槽位"))),
      workspacePane("添加代理槽位", formGrid(field("代理槽位名称"), selectField("代理槽位站点", MARKET_OPTIONS, "US"),
        field("代理地址（必填）", {type: "password", wide: true})) + workspaceActions(actionButton("添加代理槽位")))) +
    workspaceDetails("兼容旧版的默认站点共享态", formGrid(selectField("目标站点", MARKET_OPTIONS, "US"),
      field("可选：导入 Cookie", {type: "password", placeholder: "预览无需输入真实值"})) +
      workspaceActions(actionButton("打开浏览器登录", {primary: true}), actionButton("检测有效性")) +
      workspaceTable(["站点", "域名", "加密共享态", "最近发布时间", "快捷操作"], [],
        "没有可展示的登录态快照。", {emptyTable: true})) +
    workspaceActions(panelButton("verify"));
}

function verifyWorkspace() {
  return `<div class="wp-remote-stage">${emptyWorkspace("暂无远程验证会话。有待确认会话时，这里显示类目、浏览器画面与处理状态。")}</div>` +
    workspaceActions(actionButton("刷新页面"), actionButton("立即复检"), actionButton("中止等待"));
}

function accountsWorkspace() {
  return workspaceSection("修改我的密码", formGrid(field("当前密码", {type: "password"}), field("新密码", {type: "password"})) +
    workspaceActions(actionButton("更新密码"))) +
    workspaceSection("工作台成员与权限（管理员）",
      formGrid(field("管理员密码", {type: "password"}), field("账号"), field("初始密码", {type: "password"}),
        selectField("角色", ["只读", "操作员", "管理员"], "只读"),
        `<label class="wp-field wp-span"><span>可见类目（多选）</span><select name="visible-categories" multiple size="4">
          ${categoryOptions().map(([id, label]) => `<option value="${esc(id)}">${esc(label)}</option>`).join("")}</select></label>`) +
      workspaceActions(actionButton("创建账号", {primary: true})) +
      workspaceTable(["账号", "角色", "状态", "重置密码", "可见类目", "创建时间", "操作"], [],
        "成员明细需要管理员会话。", {emptyTable: true})) +
    workspaceActions(panelButton("login"));
}

function auditWorkspace() {
  return workspaceSection("检索条件", formGrid(field("账号"), field("类目"), field("最近天数", {type: "number", value: 7}),
    field("关键词", {placeholder: "动作 / 接口 / 细节"}), selectField("条数", ["100","200","500","1000"], "200")) +
    workspaceActions(actionButton("查询操作日志", {primary: true}), actionButton("重置查询"))) +
    workspaceSection("操作记录明细", workspaceTable(["时间", "账号", "动作", "类目", "细节", "接口"], [],
      "操作日志由正式工作台按管理员权限提供。", {emptyTable: true}));
}

function readonlyWorkspace(category) {
  const stepRows = category.steps.filter(applicable).map(step => [
    esc(step.name), esc(stepStates[step.status]?.[0] || step.status), timeCell(step.start), timeCell(step.end)
  ]);
  return workspaceMetrics(["类目", category.name], ["运行状态", categoryStates[category.group][0]], ["完成步骤", progressText(category)]) +
    workspaceSection("步骤状态", workspaceTable(["步骤", "状态", "开始", "结束"], stepRows)) +
    workspaceDetails("近期记录", logWorkspace(category));
}

const workspaceRenderers = {
  create: createWorkspace, run: runWorkspace, reports: reportWorkspace, keywords: keywordsWorkspace,
  attributes: attributesWorkspace, standardize: standardizeWorkspace, config: configWorkspace, logs: logWorkspace,
  monitor: monitorWorkspace, voc: vocWorkspace, standards: standardsWorkspace, share: shareWorkspace,
  amazon: amazonWorkspace, verify: verifyWorkspace, accounts: accountsWorkspace, audit: auditWorkspace,
  readonly: readonlyWorkspace, integrated: integratedWorkspace, runAlert: runAlertWorkspace, monthFallback: monthFallbackWorkspace,
  archive: category => workspaceSection("当前归档快照", helpText(category.snapshot || "该类目暂无可用归档") +
    workspaceActions(searchFilter("搜索归档文件", "archive-files"), actionButton("手动快照归档")) +
    workspaceTable(["步骤", "文件", "大小", "操作"], workspaceFileRows(category, category.steps.map(step => step.number)),
      "快照没有可读取的归档文件。", {group: "archive-files"})),
  login: () => workspaceSection("登录工作台", formGrid(field("账号"), field("密码", {type: "password", placeholder: "仅供界面预览"})) +
    workspaceActions(actionButton("登录", {primary: true}), panelButton("readonly", "查看只读页设计")))
};

function openWorkspace(page, category = activeCat) {
  if (!Object.hasOwn(workspaceRenderers, page) || !category) return;
  const dialog = byId("snapshotWorkspaceTemplate").content.firstElementChild.cloneNode(true);
  const title = dialog.querySelector("h2");
  title.id = `workspace-title-${page}`;
  title.textContent = workspaceNames[page];
  dialog.dataset.workspace = page;
  dialog.setAttribute("aria-labelledby", title.id);
  dialog.querySelector("[data-workspace-context]").textContent = globalWorkspaces.has(page)
    ? "工作台 · 界面预览" : `${category.name} · ${category.month || "—"} · 界面预览`;
  const body = dialog.querySelector(".wp-content");
  body.innerHTML = `<div class="wp-feedback" data-workspace-feedback role="status" hidden></div>${workspaceRenderers[page](category)}`;
  if (activeWorkspace) closeWorkspace(activeWorkspace);
  const saved = workspaceDrafts.get(`${category.id}/${page}`);
  if (saved) body.querySelectorAll("[name]:not([type=password])").forEach(field => {
    if (!saved.has(field.name)) return;
    const value = saved.get(field.name);
    if (field.type === "checkbox") field.checked = value;
    else if (field.multiple) [...field.options].forEach(option => { option.selected = value.includes(option.value); });
    else field.value = value;
  });
  if (page === "create") updateCreatePeriod(body);
  const workspace = {page, category, dialog, body};
  dialog.addEventListener("close", () => {
    if (activeWorkspace === workspace) closeWorkspace(workspace);
  }, {once: true});
  document.body.append(dialog);
  dialog.showModal();
  activeWorkspace = workspace;
  return workspace;
}

function saveWorkspaceDraft({page, category, body}) {
  const fields = [...body.querySelectorAll("[name]:not([type=password])")];
  workspaceDrafts.set(`${category.id}/${page}`, new Map(fields.map(field => [field.name,
    field.type === "checkbox" ? field.checked : field.multiple ? [...field.selectedOptions].map(option => option.value) : field.value
  ])));
}

function closeWorkspace(workspace) {
  saveWorkspaceDraft(workspace);
  activeWorkspace = null;
  if (workspace.dialog.open) workspace.dialog.close();
  workspace.dialog.remove();
}

function previewWorkspaceAction(action, workspace) {
  const {page, category, body} = workspace;
  const control = name => body.querySelector(`[name="${name}"]`);
  if (action === "清屏") {
    body.querySelector(".wp-console").hidden = true;
    return workspaceFeedback(body, "已清除当前显示。重新打开页面可查看快照记录。");
  }
  if (action === "恢复快照记录") {
    const console = body.querySelector(".wp-console");
    console.hidden = false;
    if (control("自动滚动")?.checked) console.scrollTop = console.scrollHeight;
    return workspaceFeedback(body, "已恢复快照记录。");
  }
  if (page === "standardize" && ["预览处理", "归并选中值", "所选整列逐行审核", "清除预览"].includes(action)) {
    return renderStandardPreview(workspace, action);
  }
  if (action === "重置查询") {
    body.querySelectorAll("input").forEach(input => { input.value = input.defaultValue; });
    control("条数").value = "200";
    return workspaceFeedback(body, "查询条件已清空。");
  }
  if (action === "清空仅注入") {
    control("injectWords").value = "";
    return workspaceFeedback(body, "已清空草稿中的仅注入词。");
  }
  if (action === "查看脱敏 YAML") {
    const lines = Object.entries(category.config || {}).map(([key, value]) => `${key}: ${JSON.stringify(value)}`).join("\n");
    const feedback = body.querySelector("[data-workspace-feedback]");
    feedback.innerHTML = `<pre class="json-box">${esc(lines || "暂无快照配置")}</pre>`;
    feedback.hidden = false;
    return;
  }
  const confirm = byId("snapshotConfirm");
  byId("snapshotConfirmTitle").textContent = action;
  let summary = "这是界面评审预览。确认后保留本页临时输入，并展示完成反馈。";
  if (action === "创建并选中") {
    const name = control("类目名称");
    if (!name.value.trim()) {
      workspaceFeedback(body, "请先填写类目名称。");
      name.focus();
      return;
    }
    const market = control("市场").value;
    const recent = control("period").value === "recent30";
    const month = control("researchMonth").value;
    if (!recent && !month) return workspaceFeedback(body, "请先选择研究年月。");
    summary = `确认预览「${name.value.trim()} · ${market} · ${recent ? "最近 30 天" : month}」的创建。`;
  } else if (page === "run") {
    const target = CATEGORIES.find(item => item.id === control("targetCategory")?.value) || category;
    const mode = control("runMode")?.value;
    const step = ["仅运行选定步骤", "重置步骤及下游"].includes(action) ? ` · 步骤 ${control("targetStep").value}` : "";
    const effect = {"中断当前运行": "正式操作只中断这个类目的进程，下次续跑会从中断步骤开始。",
      "重置步骤及下游": "正式操作会重置所选步骤及下游产物。",
      "手动快照归档": "正式操作会为本类目创建带时间戳的完整快照。"}[action] || "";
    summary = `${target.name} · ${target.month || "—"}${step}${mode ? ` · ${mode}` : ""}。${effect} 此处仅预览。`;
  } else if (action === "确认属性集") {
    summary = `确认后，步骤 17 会复用所选属性集；正式保存新改动后需要重新确认。此处仅预览。`;
  } else if (action === "保存指标标准") {
    summary = "正式保存后对所有类目生效，旧报告须重新运行步骤 15。此处仅预览。";
  } else if (action === "否决（不推荐进入）") {
    summary = "正式否决会阻止步骤 16 及后续深挖。此处仅预览。";
  } else if (action === "中止等待") {
    summary = "正式中止会退出当前人机验证等待并保留断点。此处仅预览。";
  }
  byId("snapshotConfirmText").textContent = summary;
  confirm.returnValue = "cancel";
  confirm.onclose = () => {
    if (confirm.returnValue !== "confirm" || activeWorkspace !== workspace) return;
    saveWorkspaceDraft(workspace);
    workspaceFeedback(body, `已完成「${action}」的交互预览。实际操作在正式工作台执行。`);
  };
  confirm.showModal();
}

function workspaceFeedback(body, message) {
  const feedback = body.querySelector("[data-workspace-feedback]");
  feedback.textContent = message;
  feedback.hidden = false;
  body.scrollTop = 0;
}

function updateCreatePeriod(body) {
  const period = body.querySelector('[name="period"]');
  const month = body.querySelector('[name="researchMonth"]');
  if (period && month) month.closest(".wp-field").hidden = period.value === "recent30";
}

function applyWorkspaceFilter(input, body) {
  const value = input.value.trim().toLowerCase();
  for (const group of body.querySelectorAll(`[data-filter-items="${input.dataset.filterFor}"]`)) {
    for (const item of group.querySelectorAll("[data-filter-item]")) {
      item.hidden = !!value && (input.tagName === "SELECT" ? item.dataset.filterItem.toLowerCase() !== value :
        !item.textContent.toLowerCase().includes(value));
      if (value && !item.hidden && item.tagName === "DETAILS") item.open = true;
    }
  }
}

function renderStandardPreview({body, category}, action) {
  const output = body.querySelector("[data-standard-preview]");
  if (action === "清除预览") {
    output.innerHTML = emptyWorkspace("已清除本次范围预览。");
    return;
  }
  const attrs = category.standard_review?.attributes || (category.attribute_spec || []).map(([name]) => ({name, values: []}));
  const selection = attrs.flatMap((attr, index) => {
    const column = body.querySelector(`[name="std-attr-${index}"]`)?.checked;
    const values = attr.values.filter((_, offset) => body.querySelector(`[name="std-value-${index}-${offset}"]`)?.checked);
    return column || values.length ? [[esc(attr.name), column ? "整列" : esc(values.map(entry => entry.value).join("、")),
      esc(column ? category.standard_review?.row_count ?? "—" : values.reduce((total, entry) => total + entry.count, 0))]] : [];
  });
  if (!selection.length) return workspaceFeedback(body, "请先选择属性或取值。");
  output.innerHTML = workspaceTable(["属性", "所选范围", "快照条数"], selection) +
    helpText("当前预览核对所选范围。重判结果需要正式工作台执行后才能生成。");
  output.scrollIntoView({block: "nearest"});
}

function initializeRunToolbar() {
  const trigger = byId("btnMore"), menu = byId("moreMenu");
  function setMenuOpen(open) {
    menu.hidden = !open;
    menu.classList.toggle("open", open);
    trigger.setAttribute("aria-expanded", String(open));
  }
  trigger.addEventListener("click", () => setMenuOpen(menu.hidden));
  document.addEventListener("click", event => {
    if (menu.hidden || trigger.contains(event.target)) return;
    const selected = menu.contains(event.target);
    setMenuOpen(false);
    if (selected) trigger.focus();
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !menu.hidden) {
      event.preventDefault();
      setMenuOpen(false);
      trigger.focus();
    }
  });
}

function initializeWorkspaces() {
  initializeRunToolbar();
  document.addEventListener("input", event => {
    if (!activeWorkspace?.body.contains(event.target)) return;
    if (event.target.dataset.filterFor) applyWorkspaceFilter(event.target, activeWorkspace.body);
    if (event.target.name === "period") updateCreatePeriod(activeWorkspace.body);
    if (event.target.name === "自动滚动" && event.target.checked) {
      const console = activeWorkspace.body.querySelector(".wp-console");
      console.scrollTop = console.scrollHeight;
    }
  });
  document.addEventListener("click", event => {
    const button = event.target.closest("[data-panel],[data-review-action],[data-workspace-step],[data-workbench-close],[data-keyword-word]");
    if (!button) return;
    const workspace = activeWorkspace;
    if (button.hasAttribute("data-workbench-close") && workspace) return closeWorkspace(workspace);
    if (button.dataset.reviewAction && workspace) return previewWorkspaceAction(button.dataset.reviewAction, workspace);
    if (button.dataset.keywordWord && workspace) {
      const area = workspace.body.querySelector(`[name="${button.dataset.keywordTarget}"]`);
      if (area) {
        const words = area.value.split(/\r?\n/).map(word => word.trim()).filter(Boolean);
        area.value = [...new Set([...words, button.dataset.keywordWord])].join("\n");
      }
      return;
    }
    if (button.dataset.workspaceStep && workspace) {
      closeWorkspace(workspace);
      openCat(workspace.category.id);
      selectStep(Number(button.dataset.workspaceStep));
      activeFileIdx = Number(button.dataset.fileIndex || 0);
      return applyDetailShell(false);
    }
    const selected = CATEGORIES.find(category => category.id === button.dataset.context);
    const opened = openWorkspace(button.dataset.panel, selected || workspace?.category || activeCat);
    if (opened && button.dataset.previewAction) previewWorkspaceAction(button.dataset.previewAction, opened);
  });
}
