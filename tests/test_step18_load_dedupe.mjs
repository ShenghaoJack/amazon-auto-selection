import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source=fs.readFileSync(new URL('../webui/step18-panel.js',import.meta.url),'utf8');
const start=source.indexOf('  function load() {');
const end=source.indexOf('  async function loadImpl()',start);
assert.ok(start>=0 && end>start);
const code=source.slice(start,end);

test('concurrent loads share work only for the same category',async()=>{
  const requests=[];
  const context=vm.createContext({options:{getFile:()=>context.selected},selected:'A',
    loadImpl:()=>new Promise(resolve=>requests.push(resolve))});
  vm.runInContext('let loadPromise=null, loadFile="";\n'+code,context);
  const a=vm.runInContext('load()',context);
  assert.equal(vm.runInContext('load()',context),a);
  assert.equal(requests.length,1);
  context.selected='B';
  const b=vm.runInContext('load()',context);
  assert.notEqual(a,b);
  assert.equal(requests.length,2);
  requests[0](); await a;
  assert.equal(vm.runInContext('load()',context),b);
  requests[1](); await b;
});
