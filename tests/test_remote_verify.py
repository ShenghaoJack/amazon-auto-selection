"""Unit tests for cross-process remote human verification bridge, WeCom alert, and WebUI wiring."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


def _wait_until(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    assert predicate()


@pytest.mark.skipif(__import__('os').name != 'nt', reason='Windows file sharing semantics')
def test_atomic_state_write_tolerates_brief_windows_read_lock(tmp_path, monkeypatch):
    from core import remote_verify as rv
    original = rv.os.replace
    attempts = []

    def replace(src, dst):
        attempts.append(dst)
        if len(attempts) < 3:
            raise PermissionError("state.json is being read")
        return original(src, dst)

    monkeypatch.setattr(rv.os, 'replace', replace)
    rv._atomic_write_json(tmp_path / 'state.json', {'status':'verified'})
    assert rv._read_json_safe(tmp_path / 'state.json') == {'status':'verified'}
    assert len(attempts) == 3


def test_remote_verify_wecom_click_type_and_resolve(tmp_path, monkeypatch):
    from core import notify, remote_verify as rv
    from core.config import Config

    monkeypatch.setenv("PIPELINE_REMOTE_VERIFY_DIR", str(tmp_path / "rv"))
    monkeypatch.setenv("WEBUI_PUBLIC_ORIGIN", "https://select.example.com")

    wecom_msgs: list[tuple[str, str]] = []
    monkeypatch.setattr(notify, "push_wecom", lambda url, msg: wecom_msgs.append((url, msg)) or True)

    events: list[tuple] = []
    resolved_flag = {"ok": False}

    class _FakeMouse:
        def click(self, x, y):
            events.append(("click", x, y))

    class _FakeKeyboard:
        def type(self, text, delay=0):
            events.append(("type", text))

        def press(self, key):
            events.append(("key", key))
            if key == "Enter":
                resolved_flag["ok"] = True

    class _FakePage:
        url = "https://www.amazon.com/errors/validateCaptcha"
        viewport_size = {"width": 1280, "height": 800}
        mouse = _FakeMouse()
        keyboard = _FakeKeyboard()

        def title(self):
            return "Robot Check"

        def screenshot(self, **kw):
            return b"\xff\xd8\xff\xe0FAKEJPEG"

    cfg = Config({"CAT": "Humidifiers-US-202611", "WECOM_WEBHOOK": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo", "LOGIN_TIMEOUT": 10})
    ctx = SimpleNamespace(config=cfg)
    browser = SimpleNamespace(touch_watchdog=lambda: None)
    page = _FakePage()

    result_holder: dict[str, bool] = {}

    def _runner():
        result_holder["ok"] = rv.wait_for_human_verification(
            ctx,
            browser,
            page,
            step_label="步骤00 榜单[bs] 第1页",
            url=page.url,
            is_resolved=lambda p: resolved_flag["ok"],
            timeout=8,
            poll_interval=0.05,
        )

    t = threading.Thread(target=_runner, daemon=True)
    t.start()

    # Wait for session to appear
    deadline = time.monotonic() + 3.0
    sessions = []
    while time.monotonic() < deadline:
        sessions = rv.list_active_sessions()
        if sessions:
            break
        time.sleep(0.05)

    assert len(sessions) == 1
    sid = sessions[0]["id"]
    _wait_until(lambda: rv.get_frame_bytes(sid) and rv.get_session(sid)["wecom_sent"])
    sessions = rv.list_active_sessions()
    assert sessions[0]["cat"] == "Humidifiers-US-202611"
    assert sessions[0]["wecom_sent"] is True
    assert rv.get_frame_bytes(sid) == b"\xff\xd8\xff\xe0FAKEJPEG"

    # Permission filtering: unrelated category cannot see this session
    assert rv.list_active_sessions(allowed_cats={"OtherCat"}) == []
    assert len(rv.list_active_sessions(allowed_cats={"Humidifiers-US-202611"})) == 1

    # WeCom notification includes public origin & category
    assert len(wecom_msgs) == 1
    assert "https://select.example.com" in wecom_msgs[0][1]
    assert "需要人工完成亚马逊人机验证" in wecom_msgs[0][1]

    # Simulate user clicking canvas, typing captcha text, and pressing Enter
    rv.enqueue_action(sid, {"type": "click", "x": 320.5, "y": 410.0})
    rv.enqueue_action(sid, {"type": "type", "text": "AB12CD"})
    rv.enqueue_action(sid, {"type": "key", "key": "Enter"})

    t.join(timeout=5.0)
    assert not t.is_alive()
    assert result_holder["ok"] is True
    assert ("click", 320.5, 410.0) in events
    assert ("type", "AB12CD") in events
    assert ("key", "Enter") in events
    assert rv.get_session(sid)["status"] == "verified"
    _wait_until(lambda: any("亚马逊人机验证已通过" in m for _, m in wecom_msgs))


def test_remote_verify_abort_stops_wait_immediately(tmp_path, monkeypatch):
    from core import notify, remote_verify as rv
    from core.config import Config

    monkeypatch.setenv("PIPELINE_REMOTE_VERIFY_DIR", str(tmp_path / "rv_abort"))
    monkeypatch.setattr(notify, "push_wecom", lambda url, msg: False)

    class _FakePage:
        url = "https://www.amazon.com/errors/validateCaptcha"
        viewport_size = {"width": 1280, "height": 800}

        def title(self):
            return "Robot Check"

        def screenshot(self, **kw):
            return b"\xff\xd8\xff\xe0FAKE"

    ctx = SimpleNamespace(config=Config({"CAT": "AbortCat-US-202611"}))
    browser = SimpleNamespace(touch_watchdog=lambda: None)
    holder: dict[str, bool] = {}

    t = threading.Thread(
        target=lambda: holder.__setitem__(
            "ok",
            rv.wait_for_human_verification(
                ctx, browser, _FakePage(),
                step_label="步骤09 搜索", url="https://www.amazon.com/s?k=test",
                is_resolved=lambda p: False, timeout=10, poll_interval=0.05,
            ),
        ),
        daemon=True,
    )
    t.start()

    sid = ""
    for _ in range(60):
        s = rv.list_active_sessions()
        if s:
            sid = s[0]["id"]
            break
        time.sleep(0.05)
    assert sid
    rv.enqueue_action(sid, {"type": "abort"})
    t.join(timeout=5.0)
    assert not t.is_alive()
    assert holder["ok"] is False
    assert rv.get_session(sid)["status"] == "aborted"


def test_remote_verify_wecom_periodic_and_final_20s_reminders(tmp_path, monkeypatch):
    from core import notify, remote_verify as rv
    from core.config import Config

    monkeypatch.setenv("PIPELINE_REMOTE_VERIFY_DIR", str(tmp_path / "rv_rem"))
    msgs: list[str] = []
    monkeypatch.setattr(notify, "push_wecom", lambda url, msg: msgs.append(msg) or True)

    class _FakePage:
        url = "https://www.amazon.com/errors/validateCaptcha"
        viewport_size = {"width": 1280, "height": 800}

        def title(self):
            return "Robot Check"

        def screenshot(self, **kw):
            return b"\xff\xd8\xff\xe0FAKE"

    ctx = SimpleNamespace(config=Config({"CAT": "RemCat-US-202611", "WECOM_WEBHOOK": "https://example.invalid/hook"}))
    browser = SimpleNamespace(touch_watchdog=lambda: None)

    ok = rv.wait_for_human_verification(
        ctx,
        browser,
        _FakePage(),
        step_label="步骤00 榜单[bs] 第1页",
        url="https://www.amazon.com/errors/validateCaptcha",
        is_resolved=lambda p: False,
        timeout=1,
        poll_interval=0.05,
        remind_interval=0.35,
        final_remind_sec=0.25,
    )
    assert ok is False
    _wait_until(lambda: any("仅剩 20 秒超时" in m for m in msgs))
    assert any("需要人工完成亚马逊人机验证" in m for m in msgs)
    assert any("再次提醒" in m for m in msgs)
    assert sum(1 for m in msgs if "仅剩 20 秒超时" in m) == 1


def test_remote_verify_drag_path_executes_mouse_down_move_up(tmp_path, monkeypatch):
    from core import notify, remote_verify as rv
    from core.config import Config

    monkeypatch.setenv("PIPELINE_REMOTE_VERIFY_DIR", str(tmp_path / "rv_drag"))
    monkeypatch.setattr(notify, "push_wecom", lambda url, msg: False)

    mouse_ops: list[tuple] = []
    done_flag = {"ok": False}

    class _FakeMouse:
        def move(self, x, y, steps=1):
            mouse_ops.append(("move", x, y))

        def down(self):
            mouse_ops.append(("down",))

        def up(self):
            mouse_ops.append(("up",))
            done_flag["ok"] = True

    class _FakePage:
        url = "https://www.amazon.com/errors/validateCaptcha"
        viewport_size = {"width": 1280, "height": 800}
        mouse = _FakeMouse()

        def title(self):
            return "Slider Check"

        def screenshot(self, **kw):
            return b"\xff\xd8\xff\xe0FAKE"

    ctx = SimpleNamespace(config=Config({"CAT": "DragCat-US-202611"}))
    browser = SimpleNamespace(touch_watchdog=lambda: None)
    holder: dict[str, bool] = {}

    t = threading.Thread(
        target=lambda: holder.__setitem__(
            "ok",
            rv.wait_for_human_verification(
                ctx, browser, _FakePage(),
                step_label="步骤00 滑块验证", url="https://www.amazon.com/errors/validateCaptcha",
                is_resolved=lambda p: done_flag["ok"], timeout=8, poll_interval=0.05,
            ),
        ),
        daemon=True,
    )
    t.start()

    sid = ""
    for _ in range(60):
        s = rv.list_active_sessions()
        if s:
            sid = s[0]["id"]
            break
        time.sleep(0.05)
    assert sid
    rv.enqueue_action(sid, {
        "type": "drag",
        "points": [{"x": 100, "y": 300}, {"x": 220, "y": 302}, {"x": 350, "y": 300}],
    })
    t.join(timeout=5.0)
    assert not t.is_alive()
    assert holder["ok"] is True
    assert mouse_ops[0] == ("move", 100.0, 300.0)
    assert mouse_ops[1] == ("down",)
    assert ("move", 220.0, 302.0) in mouse_ops
    assert ("move", 350.0, 300.0) in mouse_ops
    assert mouse_ops[-1] == ("up",)


def test_webui_wires_remote_verify_endpoints_and_modal():
    server_src = Path("webui/server.py").read_text(encoding="utf-8")
    html_src = Path("webui/index.html").read_text(encoding="utf-8")
    assert "/api/remote-verify/sessions" in server_src
    assert "/api/remote-verify/frame" in server_src
    assert "/api/remote-verify/action" in server_src
    assert 'snap["remote_verify"]' in server_src
    assert "rvOverlay" in html_src
    assert "syncRemoteVerify" in html_src
    assert "/api/remote-verify/action" in html_src


@pytest.mark.parametrize("blocked_kind", ["initial", "resolved"])
def test_slow_notification_never_holds_session_or_verified_state(tmp_path, monkeypatch, blocked_kind):
    from core import remote_verify as rv
    from core.config import Config

    monkeypatch.setenv("PIPELINE_REMOTE_VERIFY_DIR", str(tmp_path / "rv_slow_notify"))
    blocked, release = threading.Event(), threading.Event()
    done = threading.Event()
    delivered = []

    def slow_notify(*args, kind="initial", **kwargs):
        delivered.append(kind)
        if kind == blocked_kind:
            blocked.set()
            release.wait(5)
        return True

    monkeypatch.setattr(rv, "_notify_wecom_human_verify", slow_notify)
    page = SimpleNamespace(
        url="https://www.amazon.com/challenge", viewport_size={"width": 1280, "height": 800},
        title=lambda: "Check", screenshot=lambda **kw: b"jpeg",
        mouse=SimpleNamespace(click=lambda x, y: done.set()),
    )
    holder = {}
    thread = threading.Thread(target=lambda: holder.update(ok=rv.wait_for_human_verification(
        SimpleNamespace(config=Config({"CAT": "Test", "WECOM_WEBHOOK": "mock"})),
        SimpleNamespace(), page, step_label="步骤00", url=page.url,
        is_resolved=lambda p: done.is_set(), timeout=5, poll_interval=.05,
    )), daemon=True)
    thread.start()
    try:
        _wait_until(lambda: rv.list_active_sessions())
        sid = rv.list_active_sessions()[0]["id"]
        if blocked_kind == "initial":
            assert blocked.wait(1)
        queued = rv.enqueue_action(sid, {"type": "click", "x": 10, "y": 20})
        thread.join(1)
        assert not thread.is_alive(), "验证线程不应等待通知网络请求"
        assert blocked.wait(1)
        assert not release.is_set()
        assert holder["ok"] is True
        state = rv.get_session(sid)
        assert state["status"] == "verified"
        assert state["last_action_id"] == queued["action_id"]
    finally:
        release.set()
        thread.join(2)
        _wait_until(lambda: delivered == ["initial", "resolved"])


def test_action_order_is_preserved_within_same_millisecond(tmp_path, monkeypatch):
    from core import remote_verify as rv
    monkeypatch.setenv("PIPELINE_REMOTE_VERIFY_DIR", str(tmp_path / "rv_order"))
    sid = "rv-order-test"
    sdir = rv.remote_verify_root() / sid
    rv._atomic_write_json(sdir / "state.json", {"status": "waiting"})
    monkeypatch.setattr(rv.time, "time", lambda: 1000.123)
    times = iter([1000123000001, 1000123000002, 1000123000003])
    monkeypatch.setattr(rv.time, "time_ns", lambda: next(times))
    for payload in [{"type": "click", "x": 1, "y": 2}, {"type": "type", "text": "ABC"}, {"type": "key", "key": "Enter"}]:
        rv.enqueue_action(sid, payload)
    assert [act["type"] for act in rv._consume_actions(sdir)] == ["click", "type", "key"]


def test_action_error_is_reported_even_when_frame_capture_fails(tmp_path, monkeypatch):
    from core import remote_verify as rv
    from core.config import Config
    monkeypatch.setenv("PIPELINE_REMOTE_VERIFY_DIR", str(tmp_path / "rv_error"))
    screenshots = []

    def screenshot(**kwargs):
        screenshots.append(kwargs)
        raise TimeoutError("capture timeout")

    def click(x, y):
        raise RuntimeError("browser disconnected")

    page = SimpleNamespace(url="https://www.amazon.com/challenge", viewport_size={"width": 1280, "height": 800},
                           title=lambda: "Check", screenshot=screenshot, mouse=SimpleNamespace(click=click))
    thread = threading.Thread(target=lambda: rv.wait_for_human_verification(
        SimpleNamespace(config=Config({"CAT": "Test"})), SimpleNamespace(), page,
        step_label="步骤00", url=page.url, is_resolved=lambda p: False, timeout=5, poll_interval=.05,
    ), daemon=True)
    thread.start()
    try:
        _wait_until(lambda: rv.list_active_sessions())
        sid = rv.list_active_sessions()[0]["id"]
        action = rv.enqueue_action(sid, {"type": "click", "x": 10, "y": 20})
        _wait_until(lambda: rv.get_session(sid)["last_action_id"] == action["action_id"])
        assert "browser disconnected" in rv.list_active_sessions()[0]["last_action_error"]
        assert all(shot["timeout"] == 1000 and shot["scale"] == "css" for shot in screenshots)
        rv.enqueue_action(sid, {"type": "abort"})
    finally:
        thread.join(6)
    assert not thread.is_alive()


def test_abort_action_immediately_marks_state_aborted_and_cat_abort_cleans_waiting(tmp_path, monkeypatch):
    """abort 动作应立即更新 state.json，abort_sessions_for_cat 仅清理目标类目的 waiting 会话。"""
    from core import remote_verify as rv

    monkeypatch.setenv("PIPELINE_REMOTE_VERIFY_DIR", str(tmp_path / "rv_cat_abort"))
    now = time.time()
    for sid, cat in (("rv-cat-a1", "CatA"), ("rv-cat-a2", "CatA"), ("rv-cat-b1", "CatB")):
        sdir = rv.remote_verify_root() / sid
        rv._atomic_write_json(sdir / "state.json", {
            "id": sid, "cat": cat, "status": "waiting",
            "created_at": now, "updated_at": now, "expires_at": now + 300,
        })

    # 单个 abort 动作立即把状态标为 aborted（无需等待子进程轮询）
    rv.enqueue_action("rv-cat-a1", {"type": "abort"})
    assert rv.get_session("rv-cat-a1")["status"] == "aborted"
    assert [s["id"] for s in rv.list_active_sessions()] == ["rv-cat-a2", "rv-cat-b1"]

    # 按类目批量中止仅影响 CatA 剩余会话，不影响 CatB
    count = rv.abort_sessions_for_cat("CatA")
    assert count == 1
    assert rv.get_session("rv-cat-a2")["status"] == "aborted"
    assert rv.get_session("rv-cat-b1")["status"] == "waiting"
    assert [s["id"] for s in rv.list_active_sessions()] == ["rv-cat-b1"]


def test_stop_one_aborts_remote_verify_and_does_not_block_http_on_slow_exit(tmp_path, monkeypatch):
    """_stop_one 应立即中止该类目残留远程验证会话，并在子进程慢退出时短等待后即刻返回 JSON（防反代 504）。"""
    from core import remote_verify as rv
    from webui import server

    monkeypatch.setenv("PIPELINE_REMOTE_VERIFY_DIR", str(tmp_path / "rv_stop"))
    now = time.time()
    sdir = rv.remote_verify_root() / "rv-slow-001"
    rv._atomic_write_json(sdir / "state.json", {
        "id": "rv-slow-001", "cat": "SlowCat", "status": "waiting",
        "created_at": now, "updated_at": now, "expires_at": now + 300,
    })

    released = threading.Event()

    class _SlowProc:
        pid = 99999

        def poll(self):
            return 0 if released.is_set() else None

        def terminate(self):
            pass

        def kill(self):
            pass

        def wait(self, timeout=None):
            if not released.wait(timeout=min(float(timeout or 0.05), 0.05)):
                raise TimeoutError("still exiting")
            return 0

    monkeypatch.setattr(server.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    mgr = server.RunManager()
    key = mgr.key_of("SlowCat")
    mgr._runs[key] = {
        "proc": _SlowProc(),
        "ring": server.RingLog(),
        "info": {"cat": "SlowCat", "data_root": str(tmp_path), "active": True, "pid": 99999},
    }

    t0 = time.monotonic()
    res = mgr._stop_one(key)
    elapsed = time.monotonic() - t0
    released.set()

    assert res["ok"] is True
    assert res["pid"] == 99999
    assert "后台正在确认进程退出" in res.get("note", "")
    assert elapsed < 2.0, f"_stop_one 不应阻塞 HTTP 过久，实际耗时 {elapsed:.2f}s"
    assert rv.get_session("rv-slow-001")["status"] == "aborted"
