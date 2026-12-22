"""Real HTTP login and isolated dispatch checks; no SellerSprite account is used."""
import http.client
import json
import threading
from http.server import ThreadingHTTPServer

from webui import auth, server


def test_workbench_users_and_category_ownership_are_bound_to_each_run(tmp_path, monkeypatch):
    import core.ss_lock as ss_lock
    monkeypatch.setattr(auth, 'DB_PATH', tmp_path/'auth.sqlite3')
    monkeypatch.setattr(server, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setattr(server, 'RUN_DIR', tmp_path/'runs')
    monkeypatch.setattr(server, 'RING', server.RingLog())
    monkeypatch.setattr(server, '_lock_live_started', lambda *a: (False, None, False))
    monkeypatch.setattr(ss_lock, 'pick_port', lambda user, **kwargs: {'alice': 9231, 'bob': 9232}[user])
    auth.create_user('admin', 'password-admin', 'admin', actor='test', first=True)
    auth.create_user('alice', 'password-alice', 'operator', actor='admin', categories=[])
    auth.create_user('bob', 'password-bob', 'operator', actor='admin', categories=[])
    cats = ['Test-A-US-202611', 'Test-B-US-202611', 'Test-C-US-202611']
    for cat, owner in zip(cats, ['alice','bob','alice']):
        auth.set_owner(cat, owner)
        folder=tmp_path/'data'/cat;folder.mkdir(parents=True)
        (folder/'config.yaml').write_text(f'CAT: "{cat}"\nDATA_ROOT: "{(tmp_path/"data").as_posix()}"\nDRY_RUN: false\n',encoding='utf8')
    class Runner:
        def __init__(self): self.items=[]
        def active_for(self, cat): return any(r['cat']==cat and r['active'] for r in self.items)
        def snapshots(self): return list(self.items)
        def start(self, cmd,label,base,conf,cat,root,mode,from_step,overrides,extra_env=None,user=''):
            item={'active':True,'cat':cat,'user':user,'effective_conf':str(conf),'data_root':root,
                  'env':dict(extra_env or {}),'cmd':cmd,'pid':1000+len(self.items)}
            self.items.append(item);return dict(item)
    runner=Runner();monkeypatch.setattr(server,'RUNNER',runner)
    httpd=ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
    thread=threading.Thread(target=httpd.serve_forever,daemon=True);thread.start()
    port=httpd.server_port
    def call(path,method='GET',cookie='',csrf='',data=None):
        c=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
        headers={'Host':f'127.0.0.1:{port}'}
        if cookie:headers['Cookie']=cookie
        if method=='POST':headers.update({'Content-Type':'application/json','Origin':f'http://127.0.0.1:{port}','X-CSRF-Token':csrf})
        c.request(method,path,body=json.dumps(data or {}) if method=='POST' else None,headers=headers)
        response=c.getresponse();raw=response.read();out=(response.status,dict(response.getheaders()),json.loads(raw) if raw else {});c.close();return out
    def login(name,password):
        status,headers,_=call('/api/auth/login','POST',data={'username':name,'password':password});assert status==200
        cookie=headers['Set-Cookie'].split(';',1)[0];status,_,data=call('/api/auth/me',cookie=cookie);assert status==200
        return cookie,data['csrf']
    try:
        alice,alice_csrf=login('alice','password-alice');bob,bob_csrf=login('bob','password-bob')
        def run(cat,cookie,csrf):
            return call('/api/run','POST',cookie,csrf,{'config_file':f'data/{cat}/config.yaml','mode':'step','step':11})
        result = run(cats[0],alice,alice_csrf)
        assert result[0]==200, result[2]
        assert run(cats[1],bob,bob_csrf)[0]==200
        assert run(cats[2],alice,alice_csrf)[0]==200
        assert run(cats[1],alice,alice_csrf)[0] == 403
        assert [r['user'] for r in runner.items]==['alice','bob','alice']
        assert [r['env']['PIPELINE_CATEGORY_OWNER'] for r in runner.items]==['alice','bob','alice']
        assert [r['env']['PIPELINE_WORKBENCH_USER'] for r in runner.items]==['alice','bob','alice']
        import yaml
        ports=[yaml.safe_load(open(r['effective_conf'],encoding='utf8'))['SS_CDP_URL'] for r in runner.items]
        assert ports==['http://127.0.0.1:9231','http://127.0.0.1:9232','http://127.0.0.1:9231']
    finally:
        httpd.shutdown();httpd.server_close();thread.join()
