from types import SimpleNamespace
from unittest.mock import MagicMock
import os
import pytest

from core import amazon_login_share as share
from core.browser import BrowserAutomation


@pytest.mark.skipif(os.name != 'nt', reason='Windows DPAPI')
def test_encrypted_per_market_share_excludes_other_sites_and_preserves_existing(tmp_path):
    context=MagicMock()
    context.cookies.return_value=[{'name':'at-main','value':'fake-token','domain':'.amazon.com','path':'/'},
                                 {'name':'at-other','value':'other-token','domain':'.amazon.co.uk','path':'/'},
                                 {'name':'x','value':'ss-token','domain':'.sellersprite.com','path':'/'}]
    assert share.save(context,tmp_path,'amazon.com')
    data=(tmp_path/'amazon-login-share/amazon.com.bin').read_bytes()
    assert b'fake-token' not in data and b'ss-token' not in data
    context.cookies.return_value[0]['value']='later-token'
    assert not share.save(context,tmp_path,'amazon.com',replace=False)
    restored=MagicMock(); assert share.restore(restored,tmp_path,'amazon.com')
    assert restored.add_cookies.call_args.args[0] == [{'name':'at-main','value':'fake-token','domain':'.amazon.com','path':'/'}]
    assert not share.restore(restored,tmp_path,'amazon.co.uk')


def test_login_check_rejects_guest_and_unrelated_cookies():
    browser=BrowserAutomation(SimpleNamespace(market='amazon.com'),profile_dir='unused')
    page=MagicMock(); link=page.wait_for_selector.return_value
    link.get_attribute.return_value='/ap/signin'
    page.context.cookies.return_value=[{'name':'at-main','value':'token','domain':'.amazon.com','expires':-1}]
    assert not browser.check_amazon_login(page,navigate=False)
    link.get_attribute.return_value='/gp/css/homepage.html'
    page.context.cookies.return_value=[{'name':'at-main','value':'token','domain':'.amazon.co.uk','expires':-1}]
    assert not browser.check_amazon_login(page,navigate=False)
    page.context.cookies.return_value=[{'name':'at-main','value':'token','domain':'.amazon.com','expires':-1}]
    assert browser.check_amazon_login(page,navigate=False)
    # 亚马逊新版页头：#nav-link-accountList 是 <div> 容器，真实 href 在内层 <a>
    link.get_attribute.return_value=None
    inner=MagicMock()
    inner.get_attribute.return_value='https://www.amazon.com/ap/signin?openid.mode=checkid_setup'
    link.query_selector.return_value=inner
    assert not browser.check_amazon_login(page,navigate=False)
    inner.get_attribute.return_value='https://www.amazon.com/gp/css/homepage.html?ref_=nav_youraccount_btn'
    assert browser.check_amazon_login(page,navigate=False)


def test_step0_restores_only_after_current_session_fails(monkeypatch, tmp_path):
    from contextlib import nullcontext
    from steps.step00_bestsellers import Step00Bestsellers
    browser=MagicMock(); page=browser.new_page.return_value
    browser.check_amazon_login.side_effect=[False, True]
    context=SimpleNamespace(browser=lambda *_: nullcontext(browser),
                            paths=SimpleNamespace(profile_root=tmp_path),
                            config=SimpleNamespace(market='amazon.com'))
    restore=MagicMock(return_value=True); saved=MagicMock()
    monkeypatch.setattr(share,'restore',restore); monkeypatch.setattr(share,'save',saved)
    step=Step00Bestsellers(); step.log=lambda *args:None
    assert step._check_amazon(context) is True
    restore.assert_called_once_with(page.context,tmp_path,'amazon.com')
    saved.assert_not_called()


def test_step0_does_not_accept_expired_shared_session(monkeypatch, tmp_path):
    from contextlib import nullcontext
    from steps.step00_bestsellers import Step00Bestsellers
    browser=MagicMock(); browser.check_amazon_login.return_value=False
    context=SimpleNamespace(browser=lambda *_: nullcontext(browser),
                            paths=SimpleNamespace(profile_root=tmp_path),
                            config=SimpleNamespace(market='amazon.com'))
    monkeypatch.setattr(share,'restore',lambda *args:True)
    step=Step00Bestsellers(); step.log=lambda *args:None
    assert step._check_amazon(context) is False


def test_non_admin_waits_for_admin_instead_of_opening_login(monkeypatch):
    from core.errors import WaitingForHuman
    from steps.step00_bestsellers import Step00Bestsellers
    monkeypatch.setenv('PIPELINE_WORKBENCH_USER', 'operator')
    monkeypatch.setenv('PIPELINE_WORKBENCH_ROLE', 'operator')
    step=Step00Bestsellers(); step.log=lambda *args:None
    monkeypatch.setattr(step, '_check_amazon', lambda ctx:False)
    monkeypatch.setattr(step, '_manual_login_wait', lambda *args:pytest.fail('非管理员不应打开登录窗口'))
    with pytest.raises(WaitingForHuman, match='管理员重新登录'):
        step.ensure_amazon_login(SimpleNamespace(dry_run=False))


def test_only_admin_workbench_jobs_may_publish_shared_login(monkeypatch):
    from steps.step00_bestsellers import Step00Bestsellers
    monkeypatch.setenv('PIPELINE_WORKBENCH_USER', 'operator')
    monkeypatch.delenv('PIPELINE_WORKBENCH_ROLE', raising=False)
    assert not Step00Bestsellers._may_manage_amazon_login()
    monkeypatch.setenv('PIPELINE_WORKBENCH_ROLE', 'operator')
    assert not Step00Bestsellers._may_manage_amazon_login()
    monkeypatch.setenv('PIPELINE_WORKBENCH_ROLE', 'admin')
    assert Step00Bestsellers._may_manage_amazon_login()


def test_step10_precheck_captcha_with_valid_auth_cookie_passes_through_without_false_logout(monkeypatch, tmp_path):
    from contextlib import nullcontext
    from steps.step00_bestsellers import Step00Bestsellers
    browser = MagicMock()
    page = browser.new_page.return_value
    browser.check_amazon_login.return_value = False
    browser.is_amazon_captcha_page.return_value = True
    browser.has_valid_amazon_auth_cookie.return_value = True
    context = SimpleNamespace(
        browser=lambda *_: nullcontext(browser),
        paths=SimpleNamespace(profile_root=tmp_path),
        config=SimpleNamespace(market='amazon.com'),
    )
    step = Step00Bestsellers()
    step.log = lambda *args: None
    # 默认严格模式（如步骤0）：命中验证码不放行
    assert step._check_amazon(context) is False
    # 步骤1/10 预检模式：仅当命中验证码且 Profile 持有有效未过期认证 Cookie 时放行给兜底链
    step._allow_captcha_passthrough = True
    assert step._check_amazon(context) is True
    # 若认证 Cookie 无效/过期，即使命中验证码也必须继续拦截（fail-closed）
    browser.has_valid_amazon_auth_cookie.return_value = False
    assert step._check_amazon(context) is False
