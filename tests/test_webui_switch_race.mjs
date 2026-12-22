import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const html = fs.readFileSync(new URL('../webui/index.html', import.meta.url), 'utf8');
const section = html.slice(html.indexOf('let polling = false;'), html.indexOf('/* ============ 配置表单', html.indexOf('let polling = false;')));
const fullLog = html.slice(html.indexOf('async function refreshFullLog()'), html.indexOf('/* ============ 布局:', html.indexOf('async function refreshFullLog()')));
const flush = () => new Promise(resolve => setImmediate(resolve));
function harness() {
  const pending = [], painted = [], closed = [];
  const els = { console: { innerHTML: 'old category', scrollHeight: 0, scrollTop: 0, clientHeight: 100 },
    statusSwitchMessage: {}, stepGrid: {style:{}}, follow: {checked:false}, lvFilter: {value:'ALL'} };
  const ctx = vm.createContext({ AbortController, setTimeout, clearTimeout, console,
    document: {querySelector: () => ({style:{}})}, $: id => els[id],
    api: (url, opts) => new Promise((resolve, reject) => pending.push({url,opts,resolve,reject})),
    closeWorkbenchPanel: force => closed.push(force), syncManualGate: () => {},
    clearLogPanel: () => { els.console.innerHTML=''; },
    renderConsole: d => painted.push(d.cat),
    renderRunBanner:()=>{}, renderSteps:()=>{}, watchAbnormal:()=>{}, watchKeywordRefresh:()=>{},
    watchAttrRefresh:()=>{}, watchStdRefresh:()=>{}, renderAlerts:()=>{}, renderHealth:()=>{}, setConn:()=>{},
    esc: x=>x, __viewIsRun:()=>true });
  vm.runInContext('let selFile="A", lastLogId=9, lastLogKey="A", logMode="stream", lastFullLogAt=0, fullLogOn=true, __stepsSig="", lastStatus=null, running=false;',ctx);
  vm.runInContext(section+'\n'+fullLog,ctx);
  return {ctx,pending,painted,closed,els};
}

test('switch starts a new request immediately and rejects a late old response', async () => {
  const h=harness();
  vm.runInContext('pollNow()', h.ctx);
  vm.runInContext('selFile="B"; markStatusSwitch()', h.ctx);
  assert.equal(h.els.console.innerHTML,'');
  assert.deepEqual(h.closed,[true]);
  assert.equal(h.pending.length,2);
  assert.equal(h.pending[0].opts.signal.aborted,true);
  assert.match(h.pending[1].url,/file=B&after=-1/);
  h.pending[1].resolve({cat:'B',stream_key:'B',stream:[]});
  await flush();
  h.pending[0].resolve({cat:'A',stream_key:'A',stream:[]});
  await flush();
  assert.deepEqual(h.painted,['B']);
});

test('a late full-log response cannot overwrite a new category', async () => {
  const h=harness();
  vm.runInContext('refreshFullLog()',h.ctx);
  vm.runInContext('selFile="B"; markStatusSwitch()',h.ctx);
  h.pending[0].resolve({file_log:[{level:'INFO',text:'A secret log',ts:''}]});
  await flush();
  assert.equal(h.els.console.innerHTML,'');
});
