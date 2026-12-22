from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from openpyxl import Workbook

from core.errors import EmptyExportPause
from steps._export_guard import GroupCheckpoint, check_rolling_retry, checksum, identity, workbook_state
from steps.step11_traffic_source import Step11TrafficSource
from steps.step13_competitor_download import Step13CompetitorDownload
from steps._ss_accounts import account_id


def workbook(path, asin=None, *, footer=False):
    wb = Workbook()
    wb.active.append(['ASIN', '标题'])
    if asin:
        wb.active.append([asin, 'product'])
    if footer:
        wb.active.append(['导出时会自动对变体去重。可能导致导出的产品总数与页面显示数量不一致'])
    wb.create_sheet('Notes').append(['说明文字不是业务数据'])
    wb.save(path)
    wb.close()


def test_workbook_empty_ignores_notes_and_footer(tmp_path):
    path = tmp_path / 'a.xlsx'
    workbook(path, footer=True)
    assert workbook_state(path) == 'empty'
    workbook(path, 'B000000001', footer=True)
    assert workbook_state(path) == 'nonempty'
    blank = Workbook(); blank.save(path); blank.close()
    assert workbook_state(path) == 'empty'
    path.write_bytes(b'not an xlsx')
    assert workbook_state(path) == 'invalid'


def test_checkpoint_requires_same_full_group_period_and_checksum(tmp_path):
    path = tmp_path / 'group.xlsx'
    workbook(path, 'B000000001')
    first = ['B000000001', 'B000000002']
    cp = GroupCheckpoint(tmp_path, identity(first, '美国', '2026-10'))
    cp.save(status='completed', file=path.name, sha256=checksum(path))
    step = Step11TrafficSource()
    assert step._already_downloaded(first, {path.name}, str(tmp_path), site='美国', month='2026-10')
    assert not step._already_downloaded([first[0], 'B000000003'], {path.name}, str(tmp_path), site='美国', month='2026-10')
    assert not step._already_downloaded(first, {path.name}, str(tmp_path), site='英国', month='2026-10')
    workbook(path, 'B000000003')
    assert not step._already_downloaded(first, {path.name}, str(tmp_path), site='美国', month='2026-10')


def test_step11_recovers_completed_download_after_interruption(tmp_path):
    group=['B000000001','B000000002']
    cp=GroupCheckpoint(tmp_path,identity(group,'美国','2026-10'))
    stage=tmp_path/'_exports'/cp.key[:20];stage.mkdir(parents=True)
    workbook(stage/'download.xlsx','B000000001')
    cp.save(status='initial_export_started')
    step=Step11TrafficSource()
    assert step._already_downloaded(group,set(),str(tmp_path),site='美国',month='2026-10')
    record=cp.read()
    assert record['status']=='completed' and (tmp_path/record['file']).is_file()


def test_step11_does_not_repeat_ambiguous_interrupted_export(tmp_path):
    group=['B000000001'];cp=GroupCheckpoint(tmp_path,identity(group,'美国','2026-10'))
    cp.save(status='initial_export_started')
    with pytest.raises(EmptyExportPause,match='无法唯一确认'):
        Step11TrafficSource()._already_downloaded(group,set(),str(tmp_path),site='美国',month='2026-10')


def test_step11_recovers_retry_download_without_repeating(tmp_path):
    group=['B000000001'];cp=GroupCheckpoint(tmp_path,identity(group,'美国','2026-10'))
    stage=tmp_path/'_exports'/cp.key[:20];stage.mkdir(parents=True)
    path=stage/'download.xlsx';workbook(path)
    stat=path.stat();cp.save(status='empty_retry_started', retry_before={str(path):(stat.st_size,stat.st_mtime_ns)})
    workbook(path,'B000000001')
    assert Step11TrafficSource()._already_downloaded(group,set(),str(tmp_path),site='美国',month='2026-10')
    assert cp.read()['status']=='completed'


def test_unfinished_rolling_retry_cannot_silently_cross_days(tmp_path):
    old={'asins':['B000000001'],'site':'美国','period':'最近30天','day':'2026-11-17'}
    new={**old,'day':'2026-11-18'}
    cp=GroupCheckpoint(tmp_path,old);cp.save(status='first_empty')
    with pytest.raises(EmptyExportPause,match='跨日'):
        check_rolling_retry(tmp_path,new)
    cp.save(status='completed')
    check_rolling_retry(tmp_path,new)


def prepare_step11(monkeypatch, tmp_path, results):
    from steps import step11_traffic_source as mod
    monkeypatch.setattr(mod.time, 'sleep', lambda _: None)
    monkeypatch.setattr(mod, 'dismiss_sellersprite_promotions', lambda *a: False)
    step = Step11TrafficSource()
    step.log = lambda *a: None
    step._shot = lambda *a: None
    for name in ('_select_site', '_select_month', '_fill_asins', '_click_query'):
        monkeypatch.setattr(step, name, lambda *a: None)
    monkeypatch.setattr(step, '_wait_results', lambda *a: 'ok')
    calls = []
    def export(*args, **kwargs):
        calls.append(kwargs.get('max_attempts'))
        return str(results[len(calls) - 1])
    monkeypatch.setattr(step, '_export_with_retry', export)
    return step, SimpleNamespace(goto=lambda *a: None, set_download_dir=lambda *a: None), calls


def test_step11_empty_retries_once_and_resumes_without_reexport(tmp_path, monkeypatch):
    empty, valid = tmp_path/'empty.xlsx', tmp_path/'valid.xlsx'
    workbook(empty, footer=True); workbook(valid, 'B000000001')
    step, browser, calls = prepare_step11(monkeypatch, tmp_path, [empty, valid])
    group = ['B000000001', 'B000000002']
    step._run_group(None, browser, object(), 1, group, '美国', '2026-10', 2, str(tmp_path))
    assert calls == [3, 1]
    assert step._already_downloaded(group, set(), str(tmp_path), site='美国', month='2026-10')
    assert not step._already_downloaded(['B000000001', 'B000000003'], set(), str(tmp_path), site='美国', month='2026-10')


def test_step11_two_empty_files_pause_and_cannot_auto_repeat(tmp_path, monkeypatch):
    one, two = tmp_path/'one.xlsx', tmp_path/'two.xlsx'
    workbook(one); workbook(two)
    step, browser, calls = prepare_step11(monkeypatch, tmp_path, [one, two])
    group = ['B000000001']
    with pytest.raises(EmptyExportPause, match='连续两次为空'):
        step._run_group(None, browser, object(), 1, group, '美国', '2026-10', 2, str(tmp_path))
    with pytest.raises(EmptyExportPause):
        step._run_group(None, browser, object(), 1, group, '美国', '2026-10', 2, str(tmp_path))
    assert calls == [3, 1]


@pytest.mark.parametrize('second_empty', [False, True])
def test_step13_empty_retry_is_same_group_and_only_once(tmp_path, monkeypatch, second_empty):
    import steps.step13_competitor_download as mod
    aid = account_id('main')
    group = dict(group=0, task_name='first', account_id=aid, asins=['B000000001'])
    payload = {'groups': [group], 'submission_context': {'site': '美国', 'period': '2026-10'}}
    step = Step13CompetitorDownload(); step.log = lambda *a: None; step._submission_payload = payload
    plan = [dict(account='main', password='pw', note='主', kind='main')]
    monkeypatch.setattr(mod, 'account_plan', lambda _: plan)
    monkeypatch.setattr(mod, 'login_as_account', lambda *a: None)
    monkeypatch.setattr(step, '_save_submission', lambda *a: None)
    calls = []
    def download(ctx,b,p,d,groups,*a):
        calls.append((groups[0]['task_name'], list(groups[0]['asins'])))
        g = groups[0]
        workbook(Path(d)/(g['task_name']+'.xlsx'), None if g['task_name']=='first' or second_empty else g['asins'][0])
    monkeypatch.setattr(step, '_download_real', download)
    def resubmit(ctx,g,accounts):
        assert g['asins'] == ['B000000001']
        g['task_name'] = 'second'; g['empty_retry'] = {'state':'submitted','attempt':1}
    monkeypatch.setattr(step, '_resubmit_empty_group', resubmit)
    ctx = SimpleNamespace(config={'SITE':'美国','COMPETITOR_MONTH':'2026-10'}, browser=lambda *a, **k: nullcontext(MagicMock()))
    if second_empty:
        with pytest.raises(EmptyExportPause, match='连续两次为空'):
            step._download_by_account(ctx, str(tmp_path), [group], {'B000000001'})
        with pytest.raises(EmptyExportPause):
            step._download_by_account(ctx, str(tmp_path), [group], {'B000000001'})
    else:
        step._download_by_account(ctx, str(tmp_path), [group], {'B000000001'})
        assert (tmp_path/'组0.xlsx').is_file()
        step._download_by_account(ctx, str(tmp_path), [group], {'B000000001'})
    assert calls == [('first',['B000000001']), ('second',['B000000001'])]


def test_step13_resume_rejects_changed_group_or_period(tmp_path, monkeypatch):
    from steps import step13_competitor_download as mod
    from core.errors import WaitingForHuman
    aid=account_id('main');acct=dict(account='main',password='pw',note='主',kind='main')
    group=dict(group=0,task_name='task',account_id=aid,asins=['B000000001'])
    output=tmp_path/'组0.xlsx';workbook(output,'B000000001')
    ctx=SimpleNamespace(config={'SITE':'美国','COMPETITOR_MONTH':'2026-10'})
    group['download']={'sha256':checksum(output),'identity':mod._download_identity(ctx,group)}
    step=Step13CompetitorDownload();step.log=lambda *a:None
    monkeypatch.setattr(mod,'account_plan',lambda cfg:[acct])
    step._download_by_account(ctx,str(tmp_path),[group],{'B000000001'})
    group['asins'].append('B000000002')
    with pytest.raises(WaitingForHuman,match='下载记录'):
        step._download_by_account(ctx,str(tmp_path),[group],{'B000000001','B000000002'})


def test_wecom_context_and_business_error(monkeypatch):
    from core import notify
    import httpx
    monkeypatch.setenv('PIPELINE_CATEGORY_OWNER', 'creator')
    monkeypatch.setenv('PIPELINE_WORKBENCH_USER', 'operator')
    msg = notify.with_context('错误', SimpleNamespace(cat='Demo-US'))
    assert all(x in msg for x in ('Demo-US', 'creator', 'operator'))
    monkeypatch.setattr(httpx, 'post', lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: {'errcode': 45009}))
    assert not notify.push_wecom('https://example.invalid', msg)
    monkeypatch.setattr(httpx, 'post', lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: {'errcode': 0}))
    assert notify.push_wecom('https://example.invalid', msg)


def test_resubmit_empty_group_uses_identical_input_and_switches_only_on_quota(monkeypatch):
    from steps import step13_competitor_download as mod
    from steps.step12_competitor_submit import Step12CompetitorSubmit
    from steps._ss_accounts import QuotaExhausted
    import core.ss_lock
    primary, backup = account_id('main'), account_id('reserve')
    group = {'group': 4, 'task_name': 'old', 'time':'2026-11-18 15:00:00',
             'account_id':primary, 'asins':['B000000001','B000000002']}
    plan = [dict(account='main', password='pw', note='主', kind='main'),
            dict(account='reserve', password='pw', note='备', kind='backup', index=1)]
    step = Step13CompetitorDownload(); step.log=lambda *a:None
    step._submission_payload={'groups':[group], 'submission_context':{'site':'美国','period':'2026-10'}}
    saved=[]; monkeypatch.setattr(step, '_save_submission', lambda ctx: saved.append(group['empty_retry']['state']))
    monkeypatch.setattr(mod, 'account_plan', lambda cfg: plan)
    monkeypatch.setattr(mod, 'login_as_account', lambda *a: None)
    waited=[]; monkeypatch.setattr(mod, 'wait_until_window', lambda *a: waited.append(True))
    lease=MagicMock(degraded=False);monkeypatch.setattr(core.ss_lock, 'acquire', lambda **kw: lease)
    seen=[]
    def submit(self,ctx,b,page,site,asins,first,is_first):
        seen.append((site,asins,first))
        if len(seen)==1: raise QuotaExhausted('0')
        return 'new-task'
    monkeypatch.setattr(Step12CompetitorSubmit, '_submit_group', submit)
    class Config(dict): cat='category'
    ctx=SimpleNamespace(config=Config(SITE='美国',COMPETITOR_MONTH='2026-10'),browser=lambda *a, **kw:nullcontext(MagicMock()))
    step._resubmit_empty_group(ctx,group,{primary:plan[0],backup:plan[1]})
    assert seen == [('美国',['B000000001','B000000002'],'B000000001')]*2
    assert waited == [True] and group['account_id'] == backup and group['task_name'] == 'new-task'
    assert group['empty_retry']['original']['task_name']=='old'
    assert saved == ['submitting','first_empty','submitting','submitted']


def test_resubmit_unknown_outcome_persists_pause_without_second_submit(monkeypatch):
    from steps import step13_competitor_download as mod
    from steps.step12_competitor_submit import Step12CompetitorSubmit
    import core.ss_lock
    aid=account_id('main');acct=dict(account='main',password='pw',note='主',kind='main')
    group={'group':0,'task_name':'old','time':'2026-11-18','account_id':aid,'asins':['B000000001']}
    step=Step13CompetitorDownload();step.log=lambda *a:None
    step._submission_payload={'groups':[group],'submission_context':{'site':'美国','period':'2026-10'}}
    monkeypatch.setattr(step,'_save_submission',lambda ctx:None)
    monkeypatch.setattr(mod,'account_plan',lambda cfg:[acct]);monkeypatch.setattr(mod,'login_as_account',lambda *a:None)
    monkeypatch.setattr(core.ss_lock,'acquire',lambda **kw:MagicMock(degraded=False))
    monkeypatch.setattr(Step12CompetitorSubmit,'_submit_group',lambda *a:(_ for _ in ()).throw(RuntimeError('ambiguous')))
    class Config(dict): cat='category'
    ctx=SimpleNamespace(config=Config(SITE='美国',COMPETITOR_MONTH='2026-10'),browser=lambda *a,**kw:nullcontext(MagicMock()))
    with pytest.raises(EmptyExportPause,match='状态不确定'):
        step._resubmit_empty_group(ctx,group,{aid:acct})
    assert group['empty_retry']['state']=='submitting'


def test_step12_records_submission_intent_before_ambiguous_failure(tmp_path, monkeypatch):
    from steps.step12_competitor_submit import Step12CompetitorSubmit
    from core.errors import StepFailedError
    import core.ss_lock
    lease=MagicMock(degraded=False);monkeypatch.setattr(core.ss_lock,'acquire',lambda **kw:lease)
    class Config(dict): cat='category'
    browser=MagicMock()
    ctx=SimpleNamespace(config=Config(SS_BROWSER_LOCK_WAIT=1),dry_run=False,
                        browser=lambda *a,**kw:nullcontext(browser))
    step=Step12CompetitorSubmit();step.log=lambda *a:None
    monkeypatch.setattr(step,'_ensure_login_for',lambda *a:None)
    saved=[];monkeypatch.setattr(step,'_save_submitted',lambda p,fp,groups:saved.append([dict(g) for g in groups]))
    monkeypatch.setattr(step,'_submit_group',lambda *a:(_ for _ in ()).throw(RuntimeError('unknown')))
    groups=[];acct={'kind':'main','note':'主','account':'main','password':'pw'}
    with pytest.raises(StepFailedError,match='未能确认'):
        step._run_account_batches(ctx,acct,[(0,['B000000001'])],'美国',groups,'fingerprint','unused',False)
    assert saved[0][0]['status']=='submitting'
    assert groups[0]['asins']==['B000000001'] and groups[0]['task_name']==''


def test_pause_sends_context_and_stays_pending_even_if_wecom_fails(tmp_path, monkeypatch):
    from core.config import Config
    from core.orchestrator import PipelineRunner
    from core import notify
    monkeypatch.setenv('PIPELINE_CATEGORY_OWNER','creator')
    monkeypatch.setenv('PIPELINE_WORKBENCH_USER','runner')
    messages=[]
    monkeypatch.setattr(notify,'push_wecom',lambda webhook,msg:messages.append(msg) or False)
    runner=PipelineRunner(Config({'CAT':'TestCategory','DATA_ROOT':str(tmp_path),'WECOM_WEBHOOK':'fake'}))
    monkeypatch.setattr(runner.ctx,'begin_step',lambda *a:None)
    monkeypatch.setattr(runner,'_log_step_usage',lambda *a:None)
    class Step:
        number=11;title='查流量';
        def skip_when(self,ctx): return False
        def validate_upstream(self,ctx): pass
        def run(self,ctx): raise EmptyExportPause('两次为空')
    assert runner._run_one(Step())==3
    assert runner.state.status_of(11)=='PENDING'
    assert len(messages)==1 and all(x in messages[0] for x in ('TestCategory','creator','runner','两次为空'))
