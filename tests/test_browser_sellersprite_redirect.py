# -*- coding: utf-8 -*-
"""Tests for SellerSprite ERR_TOO_MANY_REDIRECTS self-healing in BrowserAutomation."""
from __future__ import annotations

import re
import pytest

from core.browser import BrowserAutomation
from core.config import Config


class _FakeContext:
    def __init__(self, *, support_domain_kwarg: bool = True, ignore_regex_clear: bool = False):
        self.support_domain_kwarg = support_domain_kwarg
        self.ignore_regex_clear = ignore_regex_clear
        self._cookies = [
            {"name": "ss_sid", "value": "stale", "domain": ".sellersprite.com", "path": "/"},
            {"name": "Sprite-X-Token", "value": "bad", "domain": "www.sellersprite.com", "path": "/"},
            {"name": "session-id", "value": "ok", "domain": ".amazon.com", "path": "/"},
            {"name": "other", "value": "keep", "domain": "fakesellersprite.com", "path": "/"},
        ]
        self.cleared_domains: list = []

    def cookies(self):
        return list(self._cookies)

    def clear_cookies(self, **kwargs):
        if "domain" in kwargs:
            if not self.support_domain_kwarg:
                raise TypeError("clear_cookies() got an unexpected keyword argument 'domain'")
            dom = kwargs["domain"]
            self.cleared_domains.append(dom)
            if isinstance(dom, re.Pattern):
                if not self.ignore_regex_clear:
                    self._cookies = [c for c in self._cookies if not dom.search(c["domain"])]
            else:
                # Match real Playwright semantics: plain str matches exact domain only!
                self._cookies = [c for c in self._cookies if c["domain"].lower() != str(dom).lower()]
        else:
            self._cookies = []

    def add_cookies(self, items):
        self._cookies.extend(items)


class _FakeLocator:
    def __init__(self, visible: bool = False):
        self._visible = visible
        self.first = self

    def is_visible(self):
        return self._visible


class _FakePage:
    def __init__(self, ctx: _FakeContext, *, logged_in_after_retry: bool = False):
        self.context = ctx
        self._logged_in = logged_in_after_retry

    def locator(self, selector: str):
        if selector == "input[name=departmentKeyword]":
            return _FakeLocator(self._logged_in)
        return _FakeLocator(False)


def _make_browser(tmp_path) -> BrowserAutomation:
    cfg = Config({"CAT": "TestCat"})
    return BrowserAutomation(cfg, profile_dir=str(tmp_path / "ss_prof"), dry_run=False)


def test_check_sellersprite_login_clears_ss_cookies_on_redirect_loop(tmp_path, monkeypatch):
    br = _make_browser(tmp_path)
    ctx = _FakeContext(support_domain_kwarg=True)
    page = _FakePage(ctx)

    def fake_goto(_page, url, **_kw):
        raise RuntimeError(f"Page.goto: net::ERR_TOO_MANY_REDIRECTS at {url}")

    monkeypatch.setattr(br, "goto", fake_goto)

    assert br.check_sellersprite_login(page) is False
    assert len(ctx.cleared_domains) == 1 and isinstance(ctx.cleared_domains[0], re.Pattern)
    # Amazon and unrelated lookalike cookies must remain untouched; .sellersprite.com & www.sellersprite.com cleared
    assert [c["domain"] for c in ctx.cookies()] == [".amazon.com", "fakesellersprite.com"]


def test_clear_sellersprite_cookies_fallback_preserves_amazon(tmp_path, monkeypatch):
    br = _make_browser(tmp_path)
    ctx = _FakeContext(support_domain_kwarg=False)
    page = _FakePage(ctx)

    def fake_goto(_page, url, **_kw):
        raise RuntimeError(f"Page.goto: net::ERR_TOO_MANY_REDIRECTS at {url}")

    monkeypatch.setattr(br, "goto", fake_goto)

    assert br.check_sellersprite_login(page) is False
    assert [c["domain"] for c in ctx.cookies()] == [".amazon.com", "fakesellersprite.com"]


def test_clear_sellersprite_cookies_falls_back_if_domain_clear_leaves_residual(tmp_path):
    br = _make_browser(tmp_path)
    ctx = _FakeContext(support_domain_kwarg=True, ignore_regex_clear=True)
    page = _FakePage(ctx)

    br._clear_sellersprite_cookies(page)
    assert [c["domain"] for c in ctx.cookies()] == [".amazon.com", "fakesellersprite.com"]


def test_login_sellersprite_retries_after_redirect_loop(tmp_path, monkeypatch):
    br = _make_browser(tmp_path)
    ctx = _FakeContext(support_domain_kwarg=True)
    page = _FakePage(ctx, logged_in_after_retry=True)
    calls = []

    def fake_goto(_page, url, **_kw):
        calls.append(url)
        if len(calls) == 1:
            raise RuntimeError(f"Page.goto: net::ERR_TOO_MANY_REDIRECTS at {url}")

    monkeypatch.setattr(br, "goto", fake_goto)

    assert br.login_sellersprite(page, "a@b.com", "pw") is True
    assert len(calls) == 2
    assert len(ctx.cleared_domains) == 1 and isinstance(ctx.cleared_domains[0], re.Pattern)
    assert [c["domain"] for c in ctx.cookies()] == [".amazon.com", "fakesellersprite.com"]


def test_check_sellersprite_login_re_raises_other_errors(tmp_path, monkeypatch):
    br = _make_browser(tmp_path)
    ctx = _FakeContext()
    page = _FakePage(ctx)

    def fake_goto(_page, url, **_kw):
        raise RuntimeError("Page.goto: net::ERR_CONNECTION_TIMED_OUT")

    monkeypatch.setattr(br, "goto", fake_goto)

    with pytest.raises(RuntimeError, match="ERR_CONNECTION_TIMED_OUT"):
        br.check_sellersprite_login(page)


def test_server_identity_treats_guest_page_401_and_login_redirect_as_logged_out():
    import base64
    import json
    import time
    from unittest.mock import MagicMock
    from steps import _ss_accounts as accounts

    def _encode(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    token = "header." + _encode({"em": "alice@example.com", "exp": int(time.time()) + 600}) + ".signature"
    page = MagicMock()
    page.context.cookies.return_value = [{"name": "Sprite-X-Token", "value": token}]

    # 1) HTTP 200 guest page (no logout marker, shows 立即登录) -> False (not None)
    resp = MagicMock(status=200, url="https://www.sellersprite.com/v2/export-log")
    resp.text.return_value = "<html>未登录 请立即登录</html>"
    page.context.request.get.return_value = resp
    assert accounts._server_identity_verified(page, "alice@example.com") is False

    # 2) HTTP 401 -> False
    resp401 = MagicMock(status=401, url="https://www.sellersprite.com/v2/export-log")
    page.context.request.get.return_value = resp401
    assert accounts._server_identity_verified(page, "alice@example.com") is False

    # 3) Redirect to any /login path -> False
    resp_login = MagicMock(status=200, url="https://www.sellersprite.com/v2/user/login")
    page.context.request.get.return_value = resp_login
    assert accounts._server_identity_verified(page, "alice@example.com") is False


def test_force_relogin_clears_stale_cookies_even_when_precheck_would_be_none(monkeypatch):
    from unittest.mock import MagicMock
    from steps import _ss_accounts as accounts

    browser = MagicMock(profile_dir="profile", cdp_url="http://127.0.0.1:9222")
    page = MagicMock()
    page.url = "https://www.sellersprite.com/v2/welcome"
    page.locator.return_value.first.is_visible.return_value = False
    browser._first_visible.return_value = object()
    browser._fill_sellersprite_form.return_value = True

    monkeypatch.setattr(BrowserAutomation, "reset_login_verified", lambda _: None)
    monkeypatch.setattr(BrowserAutomation, "mark_login_verified", lambda _: None)
    monkeypatch.setattr(accounts, "_remember_session", lambda *a: None)
    calls = []

    def fake_verify(*_a, **_kw):
        calls.append("checked")
        return True

    monkeypatch.setattr(accounts, "_server_identity_verified", fake_verify)
    out = accounts.login_as_account(
        browser, page, {"account": "alice@example.com", "password": "secret"}, force_relogin=True
    )
    assert out is page
    assert len(calls) == 1  # skipped precheck, only verified after form login
    page.context.clear_cookies.assert_called_once()
    browser._fill_sellersprite_form.assert_called_once_with(page, "alice@example.com", "secret")


def test_server_identity_verified_navigates_from_about_blank_for_subaccount(tmp_path, monkeypatch):
    import base64
    import json
    import time
    from unittest.mock import MagicMock
    from steps import _ss_accounts as accounts

    def _encode(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    token = "header." + _encode({"em": "parent@example.com", "exp": int(time.time()) + 600}) + ".signature"
    info = _encode({"account": "Boen07", "nickname": "Boen07"})
    browser = MagicMock(profile_dir=str(tmp_path), cdp_url="http://127.0.0.1:9227")
    page = MagicMock()
    page.url = "about:blank"
    page.context.cookies.return_value = [
        {"name": "Sprite-X-Token", "value": token},
        {"name": "rank-login-user-info", "value": info},
    ]
    accounts._remember_session(browser, page, "Boen07")

    resp = MagicMock(status=200, url="https://www.sellersprite.com/v2/export-log")
    resp.text.return_value = "<html>退出登录 parent@example.com Boen07</html>"
    page.context.request.get.return_value = resp

    def fake_goto(url, **_kw):
        page.url = url

    page.goto.side_effect = fake_goto
    page.inner_text.side_effect = lambda *_a, **_kw: "Boen07 退出登录" if page.url != "about:blank" else ""
    monkeypatch.setattr(BrowserAutomation, "mark_login_verified", lambda _: None)

    out = accounts.login_as_account(browser, page, {"account": "Boen07", "password": "secret"})
    assert out is page
    page.goto.assert_called_once_with(
        "https://www.sellersprite.com/v2/export-log", wait_until="domcontentloaded", timeout=15000
    )
    page.context.clear_cookies.assert_not_called()


def test_login_as_account_recovers_from_wait_for_selector_timeout_on_fresh_tab(monkeypatch):
    from unittest.mock import MagicMock
    from steps import _ss_accounts as accounts

    browser = MagicMock(profile_dir="profile", cdp_url="http://127.0.0.1:9227")
    page = MagicMock()
    page.url = "https://www.sellersprite.com/w/user/login"
    page.locator.return_value.first.is_visible.return_value = False
    page.wait_for_selector.side_effect = TimeoutError("Timeout 15000ms exceeded")

    replacement = MagicMock()
    replacement.url = "https://www.sellersprite.com/w/user/login"
    replacement.locator.return_value.first.is_visible.return_value = False
    browser.new_page.return_value = replacement
    browser._first_visible.side_effect = lambda p, _sels: object() if p is replacement else None
    browser._fill_sellersprite_form.return_value = True

    monkeypatch.setattr(BrowserAutomation, "reset_login_verified", lambda _: None)
    monkeypatch.setattr(BrowserAutomation, "mark_login_verified", lambda _: None)
    monkeypatch.setattr(accounts, "_remember_session", lambda *a: None)
    checked = iter([False, True])
    monkeypatch.setattr(accounts, "_server_identity_verified", lambda *a, **kw: next(checked))

    out = accounts.login_as_account(browser, page, {"account": "Boen07", "password": "secret"})
    assert out is replacement
    page.close.assert_called_once()
    browser._fill_sellersprite_form.assert_called_once_with(replacement, "Boen07", "secret")


def test_manual_login_wait_recovers_from_sellersprite_redirect_loop(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from unittest.mock import MagicMock
    from steps.step00_bestsellers import Step00Bestsellers

    br = _make_browser(tmp_path)
    fake_ctx = _FakeContext(support_domain_kwarg=True)
    page = _FakePage(fake_ctx)
    page.close = MagicMock()
    calls = []

    def fake_goto(_page, url, **_kw):
        calls.append(url)
        if len(calls) == 1:
            raise RuntimeError(f"Page.goto: net::ERR_TOO_MANY_REDIRECTS at {url}")

    monkeypatch.setattr(br, "goto", fake_goto)
    monkeypatch.setattr(br, "new_page", lambda: page)
    monkeypatch.setattr(br, "check_sellersprite_login", lambda _p, navigate=False: True)

    @contextmanager
    def fake_browser(_site, headed=True):
        yield br

    step_ctx = MagicMock()
    step_ctx.browser.side_effect = fake_browser
    step_ctx.config = Config({"CAT": "TestCat"})

    step = Step00Bestsellers()
    monkeypatch.setattr("steps.step00_bestsellers.time.sleep", lambda _s: None)
    assert step._manual_login_wait(step_ctx, "sellersprite", timeout=10) is True
    assert len(calls) == 2
    assert [c["domain"] for c in fake_ctx.cookies()] == [".amazon.com", "fakesellersprite.com"]


def test_check_login_challenge_detects_slider_captcha():
    from unittest.mock import MagicMock
    from core.errors import WaitingForHuman
    from steps import _ss_accounts as accounts

    page = MagicMock()
    page.locator.return_value.first.is_visible.return_value = True
    with pytest.raises(WaitingForHuman, match="人工验证"):
        accounts._check_login_challenge(page)
    selector_arg = page.locator.call_args[0][0]
    assert "#nc_1_n1z:visible" in selector_arg
    assert ".geetest_panel:visible" in selector_arg


def test_phone_account_verified_on_fresh_login_and_bound_reuse_without_plaintext_phone(tmp_path, monkeypatch):
    import base64
    import json
    import time
    from unittest.mock import MagicMock
    from steps import _ss_accounts as accounts

    def _encode(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    token = "header." + _encode({"em": "bound@example.com", "exp": int(time.time()) + 600}) + ".signature"
    info_masked = _encode({"account": "157****7519", "phone": "157****7519", "nickname": "卖家A"})
    browser = MagicMock(profile_dir=str(tmp_path), cdp_url="http://127.0.0.1:9225")
    page = MagicMock()
    page.url = "https://www.sellersprite.com/v2/welcome"
    page.context.cookies.return_value = [
        {"name": "Sprite-X-Token", "value": token},
        {"name": "rank-login-user-info", "value": info_masked},
    ]

    # /v2/export-log does NOT print raw 11-digit phone 15737937519 (masked or email only)
    resp = MagicMock(status=200, url="https://www.sellersprite.com/v2/export-log")
    resp.text.return_value = "<html>退出登录 bound@example.com 157****7519</html>"
    page.context.request.get.return_value = resp
    page.inner_text.return_value = "欢迎 卖家A 退出登录"

    # 1) Unbound session must NOT trust phone without fresh login
    assert accounts._server_identity_verified(page, "15737937519", allow_bound_alias=False) is False

    # 2) Fresh login after clearing cookies + submitting form succeeds and binds session
    assert accounts._server_identity_verified(page, "15737937519", allow_bound_alias=True, fresh_login=True) is True
    accounts._remember_session(browser, page, "15737937519")

    # 3) Subsequent login_as_account reuses bound session directly without clearing cookies
    monkeypatch.setattr(BrowserAutomation, "mark_login_verified", lambda _: None)
    out = accounts.login_as_account(browser, page, {"account": "15737937519", "password": "secret"})
    assert out is page
    page.context.clear_cookies.assert_not_called()

    # 4) Different phone in user-info cookie is rejected
    info_other = _encode({"phone": "138****9999"})
    page.context.cookies.return_value = [
        {"name": "Sprite-X-Token", "value": token},
        {"name": "rank-login-user-info", "value": info_other},
    ]
    assert accounts._server_identity_verified(page, "15737937519", allow_bound_alias=True, fresh_login=True) is False


