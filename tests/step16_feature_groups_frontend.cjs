const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const html = fs.readFileSync(path.join(__dirname, '..', 'webui', 'index.html'), 'utf8');
const extract = name => {
  const start = html.search(new RegExp(`(?:async )?function ${name}\\(`));
  assert.ok(start >= 0, `missing ${name}`);
  const end = html.slice(start).search(/^}\r?$/m);
  return html.slice(start, start + end + 1);
};
const funcs = ['attrRow', 'attrDimension', 'collectAttrRows', 'deleteAttrRow', 'runStep17FromAttr'].map(extract).join('\n');
let rendered = null;
const rows = ['结构与规格', '技术方案'].map((dim, i) => ({
  dataset: {bands:'[1]', isNew:'0'},
  querySelector(s) { return {value: {'.attr-name':['是否甲','是否乙'][i], '.attr-hint':['新甲','旧乙'][i], '.attr-dim:not([data-child-index])':dim}[s]}; },
  remove() { rows.splice(rows.indexOf(this), 1); }
}));
const ctx = vm.createContext({
  esc: s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;', '"':'&quot;', "'":'&#39;'}[c])),
  $: id => id === 'attrRows' ? {querySelectorAll: () => rows} : null,
  renderAttrRows: rows => { rendered = rows; }, markAttrDirty() {}
});
ctx.attrData = {dimensions:['核心功能', '结构与规格', '材料材质', '技术方案']};
vm.runInContext(html.match(/^const ATTR_DIM_ORDER = .*;$/m)[0] + '\n' + funcs, ctx);
const markup = ctx.attrRow('是否甲', '旧甲', 1, '', false, [], false, '结构与规格');
assert.doesNotMatch(html, /attr-ungroup|attr-group-hint/);
const combined = ctx.attrRow('可视结构', '功能组：水位窗与滤网', 1, '', false, [], false, '结构与规格', true, [{name:'是否带水位窗', hint:'水位证据', dim:'结构与规格'}, {name:'是否带滤网窗',hint:'滤网证据',dim:'结构与规格'}]);
assert.doesNotMatch(combined.match(/<textarea[^>]*>.*?<\/textarea>/)[0], /功能组[：:]/);
assert.match(combined, /可视结构/);
assert.match(combined, /水位窗与滤网/);
assert.match(combined, /data-combined="1"/);
assert.match(combined, /<details/);
assert.match(combined, /查看和编辑 2 个原子项/);
assert.match(combined, /是否带水位窗/);
assert.match(combined, /滤网证据/);
assert.doesNotMatch(markup, /readonly|data-group/);
assert.match(markup, /class="attr-ignore/);
for (const dim of ctx.attrData.dimensions) assert.ok(markup.includes(`<option value="${dim}">`));
const result = ctx.collectAttrRows();
assert.equal(result.length, 2);
assert.equal(result[0].hint, '新甲');
assert.equal(ctx.attrDimension(result[0]), '结构与规格');
ctx.deleteAttrRow({closest: () => rows[0]});
assert.equal(rendered.length, 1);
assert.equal(rendered[0].hint, '旧乙');
assert.equal(rendered[0].dim, '技术方案');
assert.equal(rendered[0].bands[0], 1);

(async () => {
  let request = null;
  ctx.selFile = 'sample/config.yaml';
  ctx.__attrDirty = false;
  ctx.attrData = {exists:true,status:'pending_confirm'};
  ctx.toast = () => {};
  ctx.api = async (path, options) => { request = {path, ...options}; return {run:{label:'17'}}; };
  ctx.clearLogPanel = () => {};
  ctx.pollNow = () => {};
  ctx.syncAttrButtons = () => {};
  await ctx.runStep17FromAttr();
  assert.equal(request, null, '待确认属性集不得启动');
  ctx.attrData.status = 'confirmed';
  ctx.__attrDirty = true;
  await ctx.runStep17FromAttr();
  assert.equal(request, null, '未保存更改不得启动');
  ctx.__attrDirty = false;
  await ctx.runStep17FromAttr();
  assert.equal(request.path, '/api/run');
  assert.equal(request.body.step, 17);
  assert.equal(request.body.mode, 'step');
  assert.equal(request.body.config_file, 'sample/config.yaml');
  assert.equal(request.body.overrides, undefined);
})().catch(err => { console.error(err); process.exitCode = 1; });
