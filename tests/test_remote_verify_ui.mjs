import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const html = fs.readFileSync(new URL('../webui/index.html', import.meta.url), 'utf8');
const section = html.slice(html.indexOf('let __rvSessions'), html.indexOf('// 2026-09-09: 记忆当前视图'));
const flush = () => new Promise(resolve => setImmediate(resolve));
const session = (seq = 1, id = 'rv-test') => ({id, cat:'Test', status:'waiting', remaining_sec:60,
  frame_seq:seq, viewport:{width:1280,height:800}});

function harness() {
  const requests=[], frames=[], toasts=[], timers=new Map(), els={}, listeners={};
  let serial=0;
  for (const id of ['rvBanner','rvBannerText','rvOverlay','rvTitle','rvMeta','rvMsg','rvActionStatus',
    'rvStage','rvImg','rvBannerOpen','rvClose','rvReload','rvConfirm','rvAbort']) {
    els[id]={style:{display:id==='rvOverlay'?'none':''},textContent:'',src:'',
      focus(){}, removeAttribute(key){delete this[key];},addEventListener(){},
      getBoundingClientRect:()=>({left:0,top:0,width:640,height:400})};
  }
  const ctx=vm.createContext({AbortController, console,
    document:{hidden:false,addEventListener:(name,fn)=>{listeners[name]=fn;}}, $:id=>els[id],
    setTimeout:(fn,ms)=>{timers.set(++serial,{fn,ms});return serial;}, clearTimeout:id=>timers.delete(id),
    api:(url,opts)=>new Promise((resolve,reject)=>requests.push({url,opts,resolve,reject})),
    fetch:(url,opts)=>new Promise((resolve,reject)=>frames.push({url,opts,resolve,reject})),
    Image:class {decode(){return Promise.resolve();}},
    URL:{createObjectURL:()=>`blob:${++serial}`,revokeObjectURL(){}},
    toast:(text,kind)=>toasts.push({text,kind}),confirm:()=>true});
  vm.runInContext(section,ctx);
  const run=code=>vm.runInContext(code,ctx);
  function activate(id='rv-test') {
    ctx.sample=session(1,id);
    run('__rvSessions=[sample]; __rvActiveId=sample.id;');
    els.rvOverlay.style.display='flex';
  }
  return {ctx,run,activate,requests,frames,toasts,timers,els,listeners};
}

test('remote status polling never overlaps and ignores heavy status snapshots', async()=>{
  const h=harness();
  h.run('pollRemoteVerifySessions(); pollRemoteVerifySessions();');
  assert.equal(h.requests.length,1);
  h.requests[0].resolve({sessions:[]});
  await flush();
  assert.equal(h.run('__rvPollBusy'),false);
  assert.equal([...h.timers.values()].filter(t=>t.ms===3000).length,1);
  assert.doesNotMatch(html,/syncRemoteVerify\(d\.remote_verify\)/);
});

test('slow frame completes without being replaced by newer requests',async()=>{
  const h=harness();h.activate();
  h.run('updateRemoteVerifyView(sample); sample={...sample,frame_seq:2}; updateRemoteVerifyView(sample);');
  assert.equal(h.frames.length,1);
  assert.equal(h.run('__rvLastSeq'),-1);
  h.frames[0].resolve({ok:true,blob:async()=>({})});
  await flush();
  assert.equal(h.run('__rvLastSeq'),1);
  assert.match(h.els.rvImg.src,/^blob:/);
  h.run('updateRemoteVerifyView(sample)');
  assert.equal(h.frames.length,2);
});

test('late frame from a closed or switched session cannot repaint',async()=>{
  const h=harness();h.activate();h.run('updateRemoteVerifyView(sample); closeRemoteVerifyModal(true);');
  h.activate('rv-other');
  h.frames[0].resolve({ok:true,blob:async()=>({})});
  await flush();
  assert.equal(h.run('__rvLastSeq'),-1);
  assert.equal(h.els.rvImg.src,'');
});

test('typing and Enter are sent in order and queue acknowledgement never rewinds the frame',async()=>{
  const h=harness();h.activate();
  h.run('sendRemoteVerifyAction({type:"type",text:"ABC"}); sendRemoteVerifyAction({type:"key",key:"Enter"});');
  assert.match(h.els.rvActionStatus.textContent,/正在发送/);
  await flush();
  let actions=h.requests.filter(r=>r.url.endsWith('/action'));
  assert.equal(actions.length,1);
  assert.equal(actions[0].opts.body.type,'type');
  h.run('__rvLastSeq=9');
  actions[0].resolve({queued:{action_id:'first'},session:{...session(1)}});
  await flush();
  actions=h.requests.filter(r=>r.url.endsWith('/action'));
  assert.equal(actions.length,2);
  assert.equal(actions[1].opts.body.type,'key');
  assert.equal(h.run('__rvLastSeq'),9);
  actions[1].resolve({queued:{action_id:'second'}});
  await flush();
  h.ctx.sample={...session(9),last_action_id:'second'};
  h.run('updateRemoteVerifyView(sample)');
  assert.match(h.els.rvActionStatus.textContent,/操作已执行/);
});

test('missing, aborted and timed-out sessions are never reported as passed',()=>{
  for (const status of ['aborted','timeout','missing','verified']) {
    const h=harness();h.activate();
    h.ctx.finished=status==='missing'?null:{...session(),status,message:'等待结束'};
    h.run('syncRemoteVerify([],finished,"rv-test")');
    assert.equal(h.els.rvOverlay.style.display,'none');
    assert.equal(h.toasts.at(-1).kind,status==='verified'?'ok':'err');
    if (status!=='verified') assert.doesNotMatch(h.toasts.at(-1).text,/已通过|已继续/);
  }
});
