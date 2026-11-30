# -*- coding: utf-8 -*-
"""Tests for sliding session renewal on active WebUI requests."""
from __future__ import annotations

import hashlib
from pathlib import Path

from webui import auth


def _get_expires(token: str) -> float:
    key = hashlib.sha256(token.encode()).hexdigest()
    with auth.connect() as db:
        row = db.execute("SELECT expires FROM sessions WHERE token_hash=?", (key,)).fetchone()
        return float(row["expires"])


def test_session_sliding_renewal_and_idle_expiry(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(auth, "DB_PATH", tmp_path / "auth.sqlite3")
    clock = [1_000_000.0]
    monkeypatch.setattr(auth.time, "time", lambda: clock[0])

    auth.create_user("tester1", "Pass1234!", "operator", actor="admin", categories=["*"])
    token = auth.login("tester1", "Pass1234!")
    assert token
    t0_exp = _get_expires(token)
    assert t0_exp == clock[0] + auth.SESSION_SECONDS

    # Within throttle window (2 min later) -> valid, no DB rewrite yet
    clock[0] += 120
    assert auth.session(token)["name"] == "tester1"
    assert _get_expires(token) == t0_exp

    # After 4 hours of activity -> expires slides forward by 4 hours
    clock[0] += 4 * 3600
    assert auth.session(token)["name"] == "tester1"
    t1_exp = _get_expires(token)
    assert t1_exp == clock[0] + auth.SESSION_SECONDS
    assert t1_exp > t0_exp

    # 6 hours later (10h since login, still <8h since last activity) -> still valid and slides again!
    clock[0] += 6 * 3600
    assert auth.session(token)["name"] == "tester1"
    assert _get_expires(token) == clock[0] + auth.SESSION_SECONDS

    # Idle for > 8 hours -> expires and returns None
    clock[0] += auth.SESSION_SECONDS + 1
    assert auth.session(token) is None
