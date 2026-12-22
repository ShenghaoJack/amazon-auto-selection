from pathlib import Path
from unittest.mock import Mock, MagicMock

import pytest

from core.config import Config
from core import profile_isolate, ss_lock


def test_same_workbench_user_shares_one_profile_across_categories(tmp_path, monkeypatch):
    monkeypatch.setattr(profile_isolate, 'USER_SS_PROFILE_ROOT', tmp_path / 'users')
    monkeypatch.setenv('PIPELINE_WORKBENCH_USER', 'Alice')
    a = Config({'CAT': 'Cat A', 'SS_PROFILE': str(tmp_path / 'old-a')})
    b = Config({'CAT': 'Cat B', 'SS_PROFILE': str(tmp_path / 'old-b')})
    first = profile_isolate.resolve_ss_profile_dir(a, tmp_path)
    assert first == profile_isolate.resolve_ss_profile_dir(b, tmp_path)
    assert first == profile_isolate.resolve_ss_backup_profile_dir(a, tmp_path, 1)
    assert not first.exists()  # No old account's cookies are silently imported.
    from core.ss_profile_sync import seed_for
    assert seed_for(first) is None  # Do not sync this user's cookies to shared seeds.
    monkeypatch.setenv('PIPELINE_WORKBENCH_USER', 'Bob')
    assert profile_isolate.resolve_ss_profile_dir(a, tmp_path) != first


def test_profile_lookup_reuses_own_active_cdp_and_rejects_other_user_reservation(monkeypatch, tmp_path):
    monkeypatch.setattr(ss_lock, '_ports_file', lambda: tmp_path / 'ports.json')
    monkeypatch.setattr(ss_lock, 'find_profile_cdp_port', lambda profile: 9222)
    monkeypatch.setattr(ss_lock, '_ports_load', lambda: {'users': {'Alice': 9222}})
    assert ss_lock.pick_port('Alice', profile_dir='some-profile') == 9222
    with pytest.raises(RuntimeError, match='其他用户'):
        ss_lock.pick_port('Alice', exclude_ports={9222}, profile_dir='some-profile')


def test_pick_port_reuses_same_user_port_across_startup_toctou_race(monkeypatch, tmp_path):
    """同用户双任务同时启动时，若首个任务刚在两次检查间起好 Chrome，第二个任务必须复用同端口。"""
    ports_file = tmp_path / 'ports.json'
    ports_file.write_text('{"users": {"S029": 9222}}', encoding='utf-8')
    monkeypatch.setattr(ss_lock, '_ports_file', lambda: ports_file)
    # 首次扫描时 Chrome 尚未出现(None)，到 port_in_use(9222) 时刚起好(True)，复检时先短暂未就绪再返回 9222
    calls = iter([None, RuntimeError('用户 Chrome 的调试端口尚未就绪，无法安全复用'), 9222])

    def fake_find(_profile):
        nxt = next(calls)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    monkeypatch.setattr(ss_lock, 'find_profile_cdp_port', fake_find)
    monkeypatch.setattr(ss_lock, 'port_in_use', lambda p: p == 9222)
    monkeypatch.setattr(ss_lock.time, 'sleep', lambda _s: None)
    assert ss_lock.pick_port('S029', profile_dir='ss-user-s029') == 9222


def test_backup_does_not_open_a_second_profile_for_workbench_user(monkeypatch):
    from steps.step12_competitor_submit import Step12CompetitorSubmit
    from contextlib import nullcontext
    import core.ss_lock
    monkeypatch.setenv('PIPELINE_WORKBENCH_USER', 'Alice')
    ctx = Mock()
    ctx.config.get.return_value = 1
    ctx.dry_run = True
    lease = MagicMock(degraded=False)
    lease.__enter__ = Mock(return_value=lease)
    lease.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(core.ss_lock, 'acquire', lambda **kwargs: lease)
    ctx.browser.return_value = nullcontext(Mock())
    Step12CompetitorSubmit()._run_account_batches(
        ctx, {'kind': 'backup', 'account': 'backup', 'note': '备用'}, [], 'US', [], 'fingerprint', 'out', False)
    assert ctx.browser.call_args.kwargs['profile_dir'] is None
    assert ctx.browser.call_args.kwargs['use_cdp'] is None
