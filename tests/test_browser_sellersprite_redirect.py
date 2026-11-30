# -*- coding: utf-8 -*-
"""Tests for SellerSprite ERR_TOO_MANY_REDIRECTS self-healing in BrowserAutomation."""
from __future__ import annotations

import pytest

from core.browser import BrowserAutomation
from core.config import Config


class _FakeContext:
    def __init__(self, *, support_domain_kwarg: bool = True):
        self.support_domain_kwarg = support_domain_kwarg
        self._cookies = [
            {"name": "ss_sid", "value": "stale", "domain": ".sellersprite.com", "path": "/"},
            {"name": "session-id", "value": "ok", "domain": ".amazon.com", "path": "/"},
        ]
        self.cleared_domains: list[str] = []

    def cookies(self):
        return list(self._cookies)

    def clear_cookies(self, **kwargs):
        if "domain" in kwargs:
            if not self.support_domain_kwarg:
                raise TypeError("clear_cookies() got an unexpected keyword argument 'domain'")
            dom = kwargs["domain"].lower()
            self.cleared_domains.append(dom)
            self._cookies = [c for c in self._cookies if dom not in c["domain"].lower()]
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
    assert ctx.cleared_domains == ["sellersprite.com"]
    # Amazon cookie must remain untouched
    assert [c["domain"] for c in ctx.cookies()] == [".amazon.com"]


def test_clear_sellersprite_cookies_fallback_preserves_amazon(tmp_path, monkeypatch):
    br = _make_browser(tmp_path)
    ctx = _FakeContext(support_domain_kwarg=False)
    page = _FakePage(ctx)

    def fake_goto(_page, url, **_kw):
        raise RuntimeError(f"Page.goto: net::ERR_TOO_MANY_REDIRECTS at {url}")

    monkeypatch.setattr(br, "goto", fake_goto)

    assert br.check_sellersprite_login(page) is False
    assert [c["domain"] for c in ctx.cookies()] == [".amazon.com"]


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
    assert ctx.cleared_domains == ["sellersprite.com"]


def test_check_sellersprite_login_re_raises_other_errors(tmp_path, monkeypatch):
    br = _make_browser(tmp_path)
    ctx = _FakeContext()
    page = _FakePage(ctx)

    def fake_goto(_page, url, **_kw):
        raise RuntimeError("Page.goto: net::ERR_CONNECTION_TIMED_OUT")

    monkeypatch.setattr(br, "goto", fake_goto)

    with pytest.raises(RuntimeError, match="ERR_CONNECTION_TIMED_OUT"):
        br.check_sellersprite_login(page)
