import json
from types import SimpleNamespace
from unittest.mock import Mock

from core import ss_auto_close as close
from core import ss_lock


RESOURCE = 'cdp:127.0.0.1:9222'
URL = 'http://127.0.0.1:9222'


def test_manual_window_is_never_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(ss_lock, 'lock_dir', lambda: tmp_path)
    shutdown = Mock()
    monkeypatch.setattr(close, '_close_verified', shutdown)
    close.request_close(URL)
    shutdown.assert_not_called()
    assert not (close._directory(RESOURCE) / 'pending.json').exists()


def test_close_is_deferred_while_other_lease_is_active(tmp_path, monkeypatch):
    monkeypatch.setattr(ss_lock, 'lock_dir', lambda: tmp_path)
    shutdown = Mock(return_value=True)
    monkeypatch.setattr(close, '_close_verified', shutdown)
    launch = close._directory(RESOURCE) / 'launch.json'
    close._write(launch, {'pid': 123, 'port': 9222, 'profile': 'p', 'created': 1})
    waiting = close.register(RESOURCE)
    close.request_close(URL)
    shutdown.assert_not_called()
    assert (launch.parent / 'pending.json').exists()
    close.unregister(waiting)
    shutdown.assert_called_once()
    assert not launch.exists()
    assert not (launch.parent / 'pending.json').exists()


def test_workflow_marker_keeps_browser_alive_between_steps(tmp_path, monkeypatch):
    monkeypatch.setattr(ss_lock, 'lock_dir', lambda: tmp_path)
    shutdown = Mock(return_value=True)
    monkeypatch.setattr(close, '_close_verified', shutdown)
    launch = close._directory(RESOURCE) / 'launch.json'
    close._write(launch, {'pid': 123, 'port': 9222, 'profile': 'p', 'created': 1})
    workflow_a = close.register(RESOURCE)
    workflow_b = close.register(RESOURCE)
    step_b = close.register(RESOURCE)
    close.request_close(URL)
    close.unregister(workflow_a)
    close.unregister(step_b)  # B's step 12 ends, before step 13 starts.
    shutdown.assert_not_called()
    assert (launch.parent / 'pending.json').exists()
    close.request_close(URL)
    close.unregister(workflow_b)
    shutdown.assert_called_once()


def test_unverified_process_is_not_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(ss_lock, 'lock_dir', lambda: tmp_path)
    shutdown = Mock(return_value=False)
    monkeypatch.setattr(close, '_close_verified', shutdown)
    launch = close._directory(RESOURCE) / 'launch.json'
    close._write(launch, {'pid': 123, 'port': 9222, 'profile': 'p', 'created': 1})
    close.request_close(URL)
    shutdown.assert_called_once()
    assert launch.exists()
    assert not (launch.parent / 'pending.json').exists()


def test_system_start_records_provenance_but_manual_start_does_not(tmp_path, monkeypatch):
    from core import browser
    monkeypatch.setattr(browser, 'effective_ss_profile', lambda cfg: str(tmp_path))
    monkeypatch.setattr(browser, 'ensure_download_permissions', lambda p: None)
    monkeypatch.setattr(browser, 'find_chrome_path', lambda: 'chrome')
    monkeypatch.setattr(browser.subprocess, 'Popen', lambda cmd: SimpleNamespace(pid=123))
    record = Mock()
    monkeypatch.setattr(close, 'record_auto_launch', record)
    assert browser.launch_ss_chrome({}, 9222)
    record.assert_not_called()
    assert browser.launch_ss_chrome({}, 9222, managed=True)
    record.assert_called_once_with({}, 9222, str(tmp_path), 123)


def test_verify_pid_profile_and_listener_before_closing(monkeypatch, tmp_path):
    import os
    import psutil
    import playwright.sync_api
    profile = os.path.normcase(os.path.abspath(str(tmp_path)))
    proc = Mock()
    proc.create_time.return_value = 1234.0
    proc.name.return_value = 'chrome.exe'
    proc.cmdline.return_value = ['chrome.exe', '--remote-debugging-port=9222', f'--user-data-dir={profile}']
    proc.net_connections.return_value = [SimpleNamespace(status=psutil.CONN_LISTEN, laddr=SimpleNamespace(port=9222))]
    monkeypatch.setattr(psutil, 'Process', lambda pid: proc)
    session = Mock()
    client = Mock()
    client.chromium.connect_over_cdp.return_value.new_browser_cdp_session.return_value = session
    context = Mock()
    context.__enter__ = Mock(return_value=client)
    context.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(playwright.sync_api, 'sync_playwright', lambda: context)
    record = {'pid': 123, 'created': 1234.0, 'port': 9222, 'profile': profile}
    assert close._close_verified(RESOURCE, record)
    session.send.assert_called_once_with('Browser.close')
    session.reset_mock()
    proc.cmdline.return_value[-1] = '--user-data-dir=C:/someone-else'
    assert not close._close_verified(RESOURCE, record)
    session.send.assert_not_called()
