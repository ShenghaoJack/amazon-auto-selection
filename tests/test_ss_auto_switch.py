from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from core import BrowserError, StepDataError
from steps import _ss_accounts as accounts
from steps.step13_competitor_download import Step13CompetitorDownload
from steps.step13_competitor_download import _is_competitor_source, _is_completed_status


def test_guest_welcome_is_not_a_login_signal():
    assert not accounts._authenticated_sellersprite_body('Welcome!\nQuick Research')
    assert not accounts._authenticated_sellersprite_body('高级会员\nWelcome!')
    assert accounts._authenticated_sellersprite_body('Welcome，Example Company!\nQuick Research')
    assert accounts._authenticated_sellersprite_body('快捷访问\n某某 下午好，欢迎回来')


def test_switch_clears_only_sellersprite_cookies_and_submits_requested_account(monkeypatch):
    browser = MagicMock(profile_dir='profile')
    page = MagicMock()
    browser._first_visible.return_value = object()
    browser._fill_sellersprite_form.return_value = True
    page.inner_text.return_value = '退出登录'
    page.locator.return_value.first.is_visible.return_value = False
    monkeypatch.setattr('core.browser.BrowserAutomation.reset_login_verified', lambda _: None)
    monkeypatch.setattr('core.browser.BrowserAutomation.mark_login_verified', lambda _: None)
    checked = iter([False, True])
    monkeypatch.setattr(accounts, '_server_identity_verified', lambda *a: next(checked))
    accounts.login_as_account(browser, page, {'account': 'backup', 'password': 'secret'})
    domain = page.context.clear_cookies.call_args.kwargs['domain']
    assert domain.search('.sellersprite.com') and not domain.search('.example.com')
    browser._fill_sellersprite_form.assert_called_once_with(page, 'backup', 'secret')


def test_switch_refuses_to_use_a_session_when_old_login_form_not_visible(monkeypatch):
    browser = MagicMock(profile_dir='profile')
    browser._first_visible.return_value = None
    page = MagicMock()
    monkeypatch.setattr('core.browser.BrowserAutomation.reset_login_verified', lambda _: None)
    monkeypatch.setattr(accounts, '_server_identity_verified', lambda *a: False)
    with pytest.raises(BrowserError, match='旧会话'):
        accounts.login_as_account(browser, page, {'account': 'backup', 'password': 'secret'})
    browser._fill_sellersprite_form.assert_not_called()


def test_login_form_disappears_after_successful_asynchronous_login(monkeypatch):
    browser=MagicMock(profile_dir='profile'); page=MagicMock()
    browser._first_visible.return_value=object(); browser._fill_sellersprite_form.return_value=False
    checked=iter([False, True])
    monkeypatch.setattr(accounts,'_server_identity_verified',lambda *a:next(checked))
    monkeypatch.setattr(accounts,'_remember_session',lambda *a:None)
    monkeypatch.setattr('core.browser.BrowserAutomation.reset_login_verified',lambda _:None)
    monkeypatch.setattr('core.browser.BrowserAutomation.mark_login_verified',lambda _:None)
    assert accounts.login_as_account(browser,page,{'account':'child','password':'secret'}) is page


def test_login_retries_stalled_navigation_on_new_task_tab(monkeypatch):
    browser=MagicMock(profile_dir='profile'); page=MagicMock(); replacement=MagicMock()
    browser.new_page.return_value=replacement
    browser.goto.side_effect=[TimeoutError('navigation timeout'), None]
    browser._first_visible.return_value=object(); browser._fill_sellersprite_form.return_value=True
    checked=iter([False, True])
    monkeypatch.setattr(accounts,'_server_identity_verified',lambda *a:next(checked))
    monkeypatch.setattr(accounts,'_remember_session',lambda *a:None)
    monkeypatch.setattr('core.browser.BrowserAutomation.reset_login_verified',lambda _:None)
    monkeypatch.setattr('core.browser.BrowserAutomation.mark_login_verified',lambda _:None)
    assert accounts.login_as_account(browser,page,{'account':'child','password':'secret'}) is replacement
    page.close.assert_called_once(); assert browser.goto.call_count == 2


def test_stalled_login_redirect_replaces_only_own_page_and_verifies_session(monkeypatch):
    browser = MagicMock(profile_dir='profile')
    page = MagicMock(); page.url = 'https://www.sellersprite.com/v2/welcome'
    page.inner_text.side_effect = RuntimeError('page still loading')
    page.locator.return_value.count.return_value = 0
    probe = MagicMock(); probe.inner_text.return_value = 'Welcome，Example Company!'
    browser.new_page.return_value = probe
    browser._first_visible.return_value = object(); browser._fill_sellersprite_form.return_value = True
    monkeypatch.setattr('core.browser.BrowserAutomation.reset_login_verified', lambda _: None)
    monkeypatch.setattr('core.browser.BrowserAutomation.mark_login_verified', lambda _: None)
    checked = iter([False, False, True])
    monkeypatch.setattr(accounts, '_server_identity_verified', lambda *a: next(checked))
    ticks = iter([0, 0, 1, 9])
    monkeypatch.setattr(accounts.time, 'monotonic', lambda: next(ticks))
    result = accounts.login_as_account(browser, page, {'account':'user','password':'secret'})
    assert result is probe
    page.close.assert_called_once()
    probe.close.assert_not_called()


def test_server_identity_requires_same_account_and_authenticated_response():
    import base64, json, time
    encode=lambda obj:base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip('=')
    token='header.'+encode({'em':'alice@example.com','exp':int(time.time())+600})+'.signature'
    page=MagicMock();page.context.cookies.return_value=[{'name':'Sprite-X-Token','value':token}]
    response=MagicMock(status=200,url='https://www.sellersprite.com/v2/export-log')
    response.text.return_value='alice@example.com 退出登录'
    page.context.request.get.return_value=response
    assert accounts._server_identity_verified(page,'alice@example.com')
    assert not accounts._server_identity_verified(page,'bob@example.com')
    response.url='https://www.sellersprite.com/w/user/login'
    assert not accounts._server_identity_verified(page,'alice@example.com')


def test_server_identity_for_alias_requires_matching_localpart_and_cookie():
    import base64, json, time
    encode=lambda obj:base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip('=')
    token='header.'+encode({'em':'alice@example.com','exp':int(time.time())+600})+'.signature'
    info=encode({'nickname':'alice','account':'masked'})
    page=MagicMock();page.context.cookies.return_value=[{'name':'Sprite-X-Token','value':token},{'name':'rank-login-user-info','value':info}]
    response=MagicMock(status=200,url='https://www.sellersprite.com/v2/export-log');response.text.return_value='alice@example.com alice Log out'
    page.inner_text.return_value='Welcome alice'
    page.context.request.get.return_value=response
    assert not accounts._server_identity_verified(page,'alice')
    assert accounts._server_identity_verified(page,'alice',True)
    assert not accounts._server_identity_verified(page,'ali',True)


def test_child_alias_requires_cookie_server_and_visible_identity_agreement():
    import base64, json, time
    encode=lambda obj:base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip('=')
    token='header.'+encode({'em':'parent@example.com','exp':int(time.time())+600})+'.signature'
    info=encode({'nickname':'child05'})
    page=MagicMock(); page.context.cookies.return_value=[{'name':'Sprite-X-Token','value':token},{'name':'rank-login-user-info','value':info}]
    response=MagicMock(status=200,url='https://www.sellersprite.com/v2/export-log')
    response.text.return_value='parent@example.com child05 Log out'
    page.context.request.get.return_value=response; page.inner_text.return_value='Child Account child05'
    assert accounts._server_identity_verified(page,'child05',True) is True
    assert accounts._server_identity_verified(page,'child05',False) is False
    page.inner_text.return_value='Child Account child050'
    assert accounts._server_identity_verified(page,'child05',True) is False
    page.inner_text.return_value='Child Account child05'
    response.text.return_value='parent@example.com child050 Log out'
    assert accounts._server_identity_verified(page,'child05',True) is False


def test_alias_binding_is_tied_to_account_and_cookie_without_storing_secret(tmp_path):
    browser=MagicMock(profile_dir=str(tmp_path));page=MagicMock()
    page.context.cookies.return_value=[{'name':'Sprite-X-Token','value':'opaque-test-session-token'}]
    accounts._remember_session(browser,page,'alice')
    assert accounts._bound_session(browser,page,'alice')
    assert not accounts._bound_session(browser,page,'bob')
    assert 'opaque-test-session-token' not in (tmp_path/'.pipeline-ss-session.json').read_text(encoding='utf8')
    page.context.cookies.return_value=[{'name':'Sprite-X-Token','value':'another-token'}]
    assert not accounts._bound_session(browser,page,'alice')


def test_reuse_verified_session_without_clearing_cookies(monkeypatch):
    browser=MagicMock(profile_dir='profile');page=MagicMock()
    monkeypatch.setattr(accounts,'_server_identity_verified',lambda *a:True)
    monkeypatch.setattr('core.browser.BrowserAutomation.mark_login_verified',lambda _:None)
    assert accounts.login_as_account(browser,page,{'account':'alice@example.com'}) is page
    page.context.clear_cookies.assert_not_called()
    browser._fill_sellersprite_form.assert_not_called()


def test_verified_identity_log_reports_account_and_actual_port_only(monkeypatch, caplog):
    import logging
    browser=MagicMock(profile_dir='profile', cdp_url='http://127.0.0.1:9227')
    page=MagicMock()
    monkeypatch.setattr(accounts,'_server_identity_verified',lambda *a:True)
    monkeypatch.setattr('core.browser.BrowserAutomation.mark_login_verified',lambda _:None)
    monkeypatch.setattr(logging.getLogger('pipeline'), 'propagate', True)
    with caplog.at_level(logging.INFO, logger='pipeline'):
        accounts.login_as_account(browser,page,{'account':'example-user','password':'hidden-secret'})
    assert '身份核验通过: 账号=example-user；CDP端口=9227' in caplog.text
    assert 'hidden-secret' not in caplog.text


def test_verified_identity_log_labels_non_cdp_browser(monkeypatch, caplog):
    import logging
    monkeypatch.setattr(logging.getLogger('pipeline'), 'propagate', True)
    with caplog.at_level(logging.INFO, logger='pipeline'):
        accounts._log_verified_account(SimpleNamespace(cdp_url=None), 'backup')
    assert '账号=backup；独立浏览器（无CDP端口）' in caplog.text


def test_identity_network_error_preserves_existing_login(monkeypatch):
    browser=MagicMock(profile_dir='profile');page=MagicMock()
    monkeypatch.setattr(accounts,'_server_identity_verified',lambda *a:None)
    with pytest.raises(BrowserError,match='保留现有登录态'):
        accounts.login_as_account(browser,page,{'account':'alice@example.com','password':'secret'})
    page.context.clear_cookies.assert_not_called()


def test_step13_routes_each_group_to_its_submitter(tmp_path, monkeypatch):
    import steps.step13_competitor_download as mod
    step = Step13CompetitorDownload()
    step.log = lambda *a: None
    first, second = accounts.account_id('main'), accounts.account_id('backup')
    groups = [dict(group=1, account_id=first, task_name='one', asins=['B000000001']),
              dict(group=2, account_id=second, task_name='two', asins=['B000000002'])]
    plan = [dict(account='main', password='pw', note='主'),
            dict(account='backup', password='pw', note='备')]
    monkeypatch.setattr(mod, 'account_plan', lambda _: plan)
    chosen, downloaded = [], []
    monkeypatch.setattr(mod, 'login_as_account', lambda b,p,a: chosen.append(a['account']))
    def download(ctx,b,p,d,gs,*args):
        from openpyxl import Workbook
        downloaded.append([g['group'] for g in gs])
        for g in gs:
            wb=Workbook();wb.active.append(['ASIN']);wb.active.append(g['asins']);wb.save(Path(d) / (g['task_name'] + '.xlsx'));wb.close()
    from pathlib import Path
    monkeypatch.setattr(step, '_download_real', download)
    monkeypatch.setattr(step, '_save_submission', lambda *a: None)
    ctx = SimpleNamespace(config={}, browser=lambda *a, **k: nullcontext(MagicMock()))
    step._download_by_account(ctx, str(tmp_path), groups, set())
    assert chosen == ['main', 'backup']
    assert downloaded == [[1], [2]]


def test_step13_refuses_missing_submitting_account(tmp_path, monkeypatch):
    import steps.step13_competitor_download as mod
    monkeypatch.setattr(mod, 'account_plan', lambda _: [])
    with pytest.raises(StepDataError, match='不在当前配置'):
        Step13CompetitorDownload()._download_by_account(
            SimpleNamespace(config={}), str(tmp_path), [{'account_id': accounts.account_id('missing')}], set())


def test_step13_recognizes_chinese_and_english_export_status():
    assert _is_competitor_source('查竞品')
    assert _is_competitor_source('Competitor Research')
    assert not _is_competitor_source('Keyword Research')
    assert _is_completed_status('已完成') and _is_completed_status('Completed')
    assert not _is_completed_status('Data is exporting')


def test_step11_ensure_tool_session_forces_relogin_on_visible_guest_marker(monkeypatch):
    from steps import step11_traffic_source as mod
    from core.browser import BrowserAutomation

    monkeypatch.setattr(mod.time, 'sleep', lambda _n: None)
    monkeypatch.setattr(mod, '_visible_guest_marker', lambda page: getattr(page, 'guest', True))
    monkeypatch.setattr(BrowserAutomation, 'reset_login_verified', lambda _p: None)
    seen = []

    def fake_login(browser, page, acct, *, force_relogin=False):
        seen.append(force_relogin)
        new_page = SimpleNamespace(guest=False)
        return new_page

    monkeypatch.setattr(mod, 'login_as_account', fake_login)
    step = mod.Step11TrafficSource()
    step.log = lambda *a: None
    browser = SimpleNamespace(profile_dir='p1', goto=lambda *a: None)
    out = step._ensure_tool_session(None, browser, SimpleNamespace(guest=True), {'note': '主账号', 'account': 'a', 'password': 'b'})
    assert seen == [True]
    assert out.guest is False


def test_server_identity_verified_navigates_from_about_blank_for_subaccount(tmp_path, monkeypatch):
    import base64
    import json
    import time

    def _encode(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip('=')

    token = 'header.' + _encode({'em': 'parent@example.com', 'exp': int(time.time()) + 600}) + '.signature'
    info = _encode({'account': 'Boen07', 'nickname': 'Boen07'})
    browser = MagicMock(profile_dir=str(tmp_path), cdp_url='http://127.0.0.1:9227')
    page = MagicMock()
    page.url = 'about:blank'
    page.context.cookies.return_value = [
        {'name': 'Sprite-X-Token', 'value': token},
        {'name': 'rank-login-user-info', 'value': info},
    ]
    accounts._remember_session(browser, page, 'Boen07')

    resp = MagicMock(status=200, url='https://www.sellersprite.com/v2/export-log')
    resp.text.return_value = '<html>退出登录 parent@example.com Boen07</html>'
    page.context.request.get.return_value = resp

    def fake_goto(url, **_kw):
        page.url = url

    page.goto.side_effect = fake_goto
    page.inner_text.side_effect = lambda *_a, **_kw: 'Boen07 退出登录' if page.url != 'about:blank' else ''
    monkeypatch.setattr('core.browser.BrowserAutomation.mark_login_verified', lambda _: None)

    out = accounts.login_as_account(browser, page, {'account': 'Boen07', 'password': 'secret'})
    assert out is page
    page.goto.assert_called_once_with(
        'https://www.sellersprite.com/v2/export-log', wait_until='domcontentloaded', timeout=15000
    )
    page.context.clear_cookies.assert_not_called()


def test_login_as_account_recovers_from_wait_for_selector_timeout_on_fresh_tab(monkeypatch):
    browser = MagicMock(profile_dir='profile', cdp_url='http://127.0.0.1:9227')
    page = MagicMock()
    page.url = 'https://www.sellersprite.com/w/user/login'
    page.locator.return_value.first.is_visible.return_value = False
    page.wait_for_selector.side_effect = TimeoutError('Timeout 15000ms exceeded')

    replacement = MagicMock()
    replacement.url = 'https://www.sellersprite.com/w/user/login'
    replacement.locator.return_value.first.is_visible.return_value = False
    browser.new_page.return_value = replacement
    browser._first_visible.side_effect = lambda p, _sels: object() if p is replacement else None
    browser._fill_sellersprite_form.return_value = True

    monkeypatch.setattr('core.browser.BrowserAutomation.reset_login_verified', lambda _: None)
    monkeypatch.setattr('core.browser.BrowserAutomation.mark_login_verified', lambda _: None)
    monkeypatch.setattr(accounts, '_remember_session', lambda *a: None)
    checked = iter([False, True])
    monkeypatch.setattr(accounts, '_server_identity_verified', lambda *a: next(checked))

    out = accounts.login_as_account(browser, page, {'account': 'Boen07', 'password': 'secret'})
    assert out is replacement
    page.close.assert_called_once()
    browser._fill_sellersprite_form.assert_called_once_with(replacement, 'Boen07', 'secret')
