from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from webui import server


def _make_cfg(tmp_path: Path, extra_yaml: str) -> Path:
    data_root = tmp_path / "data"
    cfg_dir = data_root / "DemoCat"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg = cfg_dir / "config.yaml"
    cfg.write_text(
        f'CAT: DemoCat\nDATA_ROOT: "{data_root.as_posix()}"\n{extra_yaml}\n',
        encoding="utf-8",
    )
    return cfg


def _make_handler(monkeypatch, cfg_path: Path):
    handler = server.Handler.__new__(server.Handler)
    monkeypatch.setattr(server, "safe_config_path", lambda _f: cfg_path)
    monkeypatch.setattr(handler, "_require_run", lambda _cat: None)
    monkeypatch.setattr(server, "push_cat", lambda *a, **kw: None)
    return handler


def test_save_ss_accounts_syncs_main_to_ss_account_and_password(tmp_path: Path, monkeypatch):
    cfg = _make_cfg(
        tmp_path,
        'SS_ACCOUNT: Boen06\nSS_PASSWORD: p6\nSS_ACCOUNTS:\n  - account: Boen07\n    password: p7\n    note: "主账号"\n    is_main: true',
    )
    handler = _make_handler(monkeypatch, cfg)

    res = handler._api_config_save(
        {
            "config_file": "data/DemoCat/config.yaml",
            "values": {},
            "lists": {
                "SS_ACCOUNTS": [
                    {"account": "Boen06", "password": "p6_new", "note": "主账号", "is_main": True},
                    {"account": "Boen07", "password": "p7", "note": "备用1", "is_main": False},
                ]
            },
        }
    )

    assert res["ok"] is True
    saved = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert saved["SS_ACCOUNT"] == "Boen06"
    assert saved["SS_PASSWORD"] == "p6_new"
    assert [a["account"] for a in saved["SS_ACCOUNTS"]] == ["Boen06", "Boen07"]
    assert saved["SS_ACCOUNTS"][0]["is_main"] is True
    assert saved["SS_ACCOUNTS"][1]["is_main"] is False


def test_save_ss_accounts_rejects_multiple_mains(tmp_path: Path, monkeypatch):
    cfg = _make_cfg(tmp_path, "SS_ACCOUNT: Boen06\nSS_PASSWORD: p6")
    handler = _make_handler(monkeypatch, cfg)

    with pytest.raises(ValueError, match="只能勾选一个主账号"):
        handler._api_config_save(
            {
                "config_file": "data/DemoCat/config.yaml",
                "values": {},
                "lists": {
                    "SS_ACCOUNTS": [
                        {"account": "Boen06", "password": "p6", "note": "主1", "is_main": True},
                        {"account": "Boen07", "password": "p7", "note": "主2", "is_main": True},
                    ]
                },
            }
        )


def test_save_ss_accounts_without_main_clears_stale_ss_account(tmp_path: Path, monkeypatch):
    cfg = _make_cfg(tmp_path, "SS_ACCOUNT: Boen06\nSS_PASSWORD: p6")
    handler = _make_handler(monkeypatch, cfg)

    res = handler._api_config_save(
        {
            "config_file": "data/DemoCat/config.yaml",
            "values": {},
            "lists": {
                "SS_ACCOUNTS": [
                    {"account": "Boen07", "password": "p7", "note": "备用1", "is_main": False},
                ]
            },
        }
    )

    assert res["ok"] is True
    saved = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert saved["SS_ACCOUNT"] == ""
    assert saved["SS_PASSWORD"] == ""
    assert saved["SS_ACCOUNTS"] == [
        {"account": "Boen07", "password": "p7", "note": "备用1", "is_main": False}
    ]


def test_step12_ensure_login_prefers_ss_accounts_main(tmp_path: Path):
    from steps.step12_competitor_submit import Step12CompetitorSubmit

    step = Step12CompetitorSubmit()
    step.log = lambda *a: None
    browser = Mock()
    browser.profile_dir = str(tmp_path / "profile")
    browser.goto = Mock()
    browser.check_sellersprite_login = Mock(return_value=False)
    browser.login_sellersprite = Mock(return_value=True)
    ctx = SimpleNamespace(
        config={
            "SS_ACCOUNT": "old_main",
            "SS_PASSWORD": "old_pw",
            "SS_ACCOUNTS": [
                {"account": "backup1", "password": "bpw", "is_main": False},
                {"account": "new_main", "password": "new_pw", "is_main": True},
            ],
        }
    )

    step._ensure_login_real(ctx, browser, Mock())
    browser.login_sellersprite.assert_called_once()
    _, acct, pwd = browser.login_sellersprite.call_args[0]
    assert (acct, pwd) == ("new_main", "new_pw")


def test_webui_index_hides_duplicate_ss_account_inputs():
    html = (Path(__file__).resolve().parents[1] / "webui" / "index.html").read_text(encoding="utf-8")
    assert '"SS_ACCOUNT","SS_PASSWORD"' in html
    assert '{id:"卖家精灵账号/浏览器", keys:["SS_PROFILE","SS_QUOTA_WINDOW_START","SS_QUOTA_WINDOW_END","SS_ACTIVE_ACCOUNT","SS_FORCE_RESUBMIT"]}' in html
    assert "function effectiveSsAccounts(" in html
    assert "document.querySelectorAll(\".ssrow .sa-main\")" in html
