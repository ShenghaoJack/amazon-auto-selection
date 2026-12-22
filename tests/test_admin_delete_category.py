"""测试：仅管理员可在类目中心彻底删除类目任务，普通用户禁止删除，且删除写入系统日志。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from unittest.mock import Mock

import pytest


def _load_server(tmp_path, monkeypatch):
    from webui import auth

    db_path = tmp_path / "auth.db"
    monkeypatch.setattr(auth, "DB_PATH", db_path)
    spec = importlib.util.spec_from_file_location("webui_server_adm_del", Path("webui/server.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "PROJECT_ROOT", tmp_path)
    return mod, auth


def _make_handler(mod, *, role: str, name: str):
    h = mod.Handler.__new__(mod.Handler)
    h._user = {"name": name, "role": role}
    h.headers = {"X-Forwarded-For": "127.0.0.1"}
    h.client_address = ("127.0.0.1", 50000)
    return h


def _seed_cat(root: Path, cat: str, *, with_archive: bool = True, catalog_name: str = "Demo Cat"):
    cat_dir = root / "data" / cat
    (cat_dir / "16_产品属性标注").mkdir(parents=True, exist_ok=True)
    (cat_dir / "config.yaml").write_text(f"CAT: {cat}\n", encoding="utf-8")
    (cat_dir / "16_产品属性标注" / "spec.json").write_text("{}", encoding="utf-8")
    if with_archive:
        arch = root / "data" / "archive" / f"{cat}-20261218-120000"
        arch.mkdir(parents=True, exist_ok=True)
        (arch / "step00.txt").write_text("snap", encoding="utf-8")
    shared = root / "data" / "_catalog" / catalog_name
    shared.mkdir(parents=True, exist_ok=True)
    (shared / "confirmed.rules.json").write_text("{}", encoding="utf-8")
    return cat_dir, shared


def test_non_admin_cannot_delete_even_if_owner(tmp_path, monkeypatch):
    mod, auth = _load_server(tmp_path, monkeypatch)
    auth.create_user("admin", "Admin1234!", "admin", actor="init", first=True)
    auth.create_user("alice", "Alice1234!", "operator", actor="admin", categories=["Demo Cat-US-202610"])
    cat = "Demo Cat-US-202610"
    cat_dir, _ = _seed_cat(tmp_path, cat)
    auth.set_owner(cat, "alice")

    # 普通用户（即使是创建人）和只读账号均被拒绝
    for role, uname in (("operator", "alice"), ("viewer", "bob")):
        h = _make_handler(mod, role=role, name=uname)
        with pytest.raises(mod.Forbidden, match="仅管理员"):
            h._api_admin_category_delete({"cat": cat})
    assert cat_dir.is_dir()
    assert auth.owner_of(cat)["owner"] == "alice"


def test_running_category_and_invalid_names_are_blocked(tmp_path, monkeypatch):
    mod, auth = _load_server(tmp_path, monkeypatch)
    auth.create_user("admin", "Admin1234!", "admin", actor="init", first=True)
    cat = "Demo Cat-US-202610"
    cat_dir, _ = _seed_cat(tmp_path, cat)
    h = _make_handler(mod, role="admin", name="admin")

    for bad in ("", "..", "../etc", "archive", "_catalog", "a/b"):
        with pytest.raises(ValueError, match="非法类目名"):
            h._api_admin_category_delete({"cat": bad})

    monkeypatch.setattr(mod.RUNNER, "active_cats", lambda: [cat])
    with pytest.raises(mod.UserFacingError, match="正在运行中"):
        h._api_admin_category_delete({"cat": cat})
    assert cat_dir.is_dir()


def test_admin_delete_clears_all_data_preserves_shared_catalog_then_cleans_and_logs(tmp_path, monkeypatch):
    mod, auth = _load_server(tmp_path, monkeypatch)
    auth.create_user("admin", "Admin1234!", "admin", actor="init", first=True)
    auth.create_user("alice", "Alice1234!", "operator", actor="admin",
                     categories=["Demo Cat-US-202609", "Demo Cat-US-202610"])
    auth.create_user("bob", "Bob12345!", "operator", actor="admin")

    cat1 = "Demo Cat-US-202609"
    cat2 = "Demo Cat-US-202610"
    dir1, shared = _seed_cat(tmp_path, cat1, catalog_name="Demo Cat")
    dir2, _ = _seed_cat(tmp_path, cat2, catalog_name="Demo Cat")
    auth.set_owner(cat1, "alice")
    auth.set_owner(cat2, "alice")
    auth.share(cat1, "bob", "run", "alice")

    h = _make_handler(mod, role="admin", name="admin")
    # 1) 删除 cat1：cat1 目录、归档、归属、共享、白名单全清；因 cat2 仍在，共享 _catalog 保留
    res1 = h._api_admin_category_delete({"cat": cat1})
    assert res1["ok"] is True
    assert res1["deleted_dir"] is True
    assert res1["deleted_archives"] == [f"{cat1}-20261218-120000"]
    assert res1["deleted_catalog"] == ""
    assert not dir1.exists()
    assert not (tmp_path / "data" / "archive" / f"{cat1}-20261218-120000").exists()
    assert dir2.is_dir()
    assert (tmp_path / "data" / "archive" / f"{cat2}-20261218-120000").is_dir()
    assert shared.is_dir()
    assert auth.owner_of(cat1) is None
    assert auth.shares(cat1) == []
    alice = next(u for u in auth.list_users() if u["name"] == "alice")
    assert cat1 not in alice["categories"] and cat2 in alice["categories"]

    # 校验系统审计日志（/oplog）与系统文件日志（logs/webui_system.log）均有记录
    audits = auth.list_audit(limit=20, cat=cat1)
    assert any(a["action"] == "管理员删除类目任务" and a["actor"] == "admin" for a in audits)
    sys_log = tmp_path / "logs" / "webui_system.log"
    assert sys_log.is_file()
    entries = [json.loads(ln) for ln in sys_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert any(e["event"] == "admin_delete_category" and e["cat"] == cat1 and e["actor"] == "admin" for e in entries)

    # 2) 删除最后一个同基类目 cat2：共享 _catalog/Demo Cat 也随之清除
    res2 = h._api_admin_category_delete({"cat": cat2})
    assert res2["ok"] is True
    assert res2["deleted_catalog"] == "Demo Cat"
    assert not dir2.exists()
    assert not shared.exists()
