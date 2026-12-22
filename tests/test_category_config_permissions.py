"""创建后关键设置的权限；只使用隔离配置与账号库。"""
import pytest
import yaml

from core.category_config import CATEGORY_CREATION_KEYS
from webui import auth, server


CAT = "Home Air Purifiers-US-20261210-RECENT30"
CHANGES = {
    "CAT": "Air Purifiers & Home Air Purifiers-US-20261210-RECENT30",
    "LIST_URLS": "https://www.amazon.com/gp/bestsellers/home-garden/3741261;https://www.amazon.com/gp/bestsellers/home-garden/3741262",
    "SITE": "德国",
    "MARKET": "amazon.de",
    "TRAFFIC_MONTH": "2026-10",
    "COMPETITOR_MONTH": "2026-10",
    "TREND_MONTH": "202610",
}


@pytest.fixture
def task(tmp_path, monkeypatch):
    import core.config_backup as backup

    monkeypatch.setattr(server, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(server, "RUN_DIR", tmp_path / ".webui" / "runs")
    monkeypatch.setattr(server, "push_cat", lambda *args, **kwargs: None)
    monkeypatch.setattr(auth, "DB_PATH", tmp_path / "auth.sqlite3")
    monkeypatch.setattr(backup, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(backup, "BACKUP_DIR", tmp_path / "backups")
    path = tmp_path / "data" / CAT / "config.yaml"
    path.parent.mkdir(parents=True)
    values = {
        "CAT": CAT,
        "LIST_URLS": "https://www.amazon.com/gp/bestsellers/home-garden/3741261",
        "SITE": "美国", "MARKET": "amazon.com",
        "TRAFFIC_MONTH": "2026-11", "COMPETITOR_MONTH": "2026-11",
        "TREND_MONTH": "202611", "REQUEST_RETRY": 3,
        "DATA_ROOT": (tmp_path / "data").as_posix(),
        "SS_CDP_URL": "http://127.0.0.1:9222",
    }
    path.write_text(yaml.safe_dump(values, allow_unicode=True), encoding="utf-8")
    auth.set_owner(CAT, "S036", 123.0)
    return path, values


def handler(role="operator"):
    h = server.Handler.__new__(server.Handler)
    h._user = {"name": "admin" if role == "admin" else "S036", "role": role, "categories": []}
    return h


def body(values):
    return {"config_file": f"data/{CAT}/config.yaml", "values": values, "allow_move": True}


@pytest.mark.parametrize("key", CATEGORY_CREATION_KEYS)
def test_owner_cannot_change_critical_setting_even_with_allow_move(task, key):
    path, _ = task
    before = path.read_bytes()
    with pytest.raises(server.Forbidden, match=key):
        handler()._api_config_save(body({key: CHANGES[key], "REQUEST_RETRY": 4}))
    assert path.read_bytes() == before
    owner = auth.owner_of(CAT)
    assert (owner["owner"], owner["created_at"]) == ("S036", 123.0)
    assert not (path.parent / "config-backups").exists()
    assert not (path.parent.parent / CHANGES["CAT"]).exists()


@pytest.mark.parametrize("key", CATEGORY_CREATION_KEYS)
def test_admin_can_change_critical_setting(task, key):
    path, _ = task
    result = handler("admin")._api_config_save(body({key: CHANGES[key]}))
    assert result["ok"]
    if key == "CAT":
        path = path.parent.parent / CHANGES[key] / "config.yaml"
    assert yaml.safe_load(path.read_text(encoding="utf-8"))[key] == CHANGES[key]


def test_owner_can_save_other_parameters_with_unchanged_critical_settings(task):
    path, values = task
    # 兼容旧页面提交整张表单；数值字符串按现有保存逻辑归一化。
    result = handler()._api_config_save(body({**values, "REQUEST_RETRY": "4"}))
    saved = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert result["changed"] == ["REQUEST_RETRY"]
    assert saved["REQUEST_RETRY"] == 4
    assert all(saved[key] == values[key] for key in CATEGORY_CREATION_KEYS)


def test_config_response_uses_same_readonly_fields_for_ui(task):
    path, _ = task
    file = f"data/{CAT}/config.yaml"
    before = path.read_bytes()
    assert set(handler()._api_config_get(file)["readonly_keys"]) == set(CATEGORY_CREATION_KEYS)
    assert handler("admin")._api_config_get(file)["readonly_keys"] == ()
    assert path.read_bytes() == before


@pytest.mark.parametrize("key", CATEGORY_CREATION_KEYS)
def test_runtime_override_cannot_bypass_owner_field_permissions(task, key):
    path, _ = task
    with pytest.raises(server.Forbidden, match=key):
        handler()._build_run_config(path, {key: CHANGES[key]})
    assert not server.RUN_DIR.exists()


def test_noncritical_runtime_override_remains_available(task):
    path, _ = task
    before = path.read_bytes()
    snapshot = handler()._build_run_config(path, {"DRY_RUN": True})
    assert yaml.safe_load(snapshot.read_text(encoding="utf-8"))["DRY_RUN"] is True
    assert path.read_bytes() == before


def test_admin_runtime_override_still_available(task):
    path, _ = task
    before = path.read_bytes()
    snapshot = handler("admin")._build_run_config(path, CHANGES)
    values = yaml.safe_load(snapshot.read_text(encoding="utf-8"))
    assert all(values[key] == value for key, value in CHANGES.items())
    assert path.read_bytes() == before


@pytest.mark.parametrize("key", ["TRAFFIC_MONTH", "COMPETITOR_MONTH"])
def test_month_fallback_requires_admin(task, key):
    path, _ = task
    before = path.read_bytes()
    request = {"config_file": f"data/{CAT}/config.yaml", "key": key, "month": "2026-11"}
    with pytest.raises(server.Forbidden, match=key):
        handler()._api_month_fallback_confirm(request)
    assert path.read_bytes() == before
    assert handler("admin")._api_month_fallback_confirm(request)["ok"]
    assert yaml.safe_load(path.read_text(encoding="utf-8"))[key] == "最近30天"


def test_unchanged_critical_values_are_accepted(task):
    _, values = task
    result = handler()._api_config_save(body({key: values[key] for key in CATEGORY_CREATION_KEYS}))
    assert result["unchanged"]


def test_admin_rename_preserves_identity_owner_time_shares_and_whitelist(task):
    path, _ = task
    auth.create_user("S036", "password-owner", "operator", actor="test", categories=[CAT, "Other"])
    token = auth.login("S036", "password-owner")
    auth.share(CAT, "S028", "run", "S036")
    original_owner = auth.owner_of(CAT)
    original_shares = auth.shares(CAT)
    new_cat = CHANGES["CAT"]
    result = handler("admin")._api_config_save(body({"CAT": new_cat}))
    assert result["ok"] and result["moved_to"]
    assert auth.owner_of(new_cat) == original_owner
    assert auth.owner_of(CAT) is None
    assert auth.shares(new_cat) == original_shares
    assert auth.shares(CAT) == []
    assert auth.session(token)["categories"] == [new_cat, "Other"]
    assert handler()._cat_allowed(new_cat)
    assert handler()._can_run_cat(new_cat)
    shared_user = handler()
    shared_user._user["name"] = "S028"
    assert shared_user._can_run_cat(new_cat)
    renamed = auth.list_audit(cat=new_cat)[0]
    assert renamed["action"] == "任务改名" and renamed["actor"] == "admin"
    assert CAT in renamed["detail"] and original_owner["task_id"] in renamed["detail"]
    assert not path.exists()


def test_metadata_failure_rolls_back_database_and_config(task, monkeypatch):
    path, _ = task
    auth.create_user("S036", "password-owner", "operator", actor="test", categories=[CAT])
    auth.share(CAT, "S028", "view", "S036")
    original_owner, original_shares = auth.owner_of(CAT), auth.shares(CAT)
    before = path.read_bytes()

    def fail_audit(*args, **kwargs):
        raise RuntimeError("模拟数据库写入失败")

    monkeypatch.setattr(auth, "_audit", fail_audit)
    with pytest.raises(server.UserFacingError, match="已回滚"):
        handler("admin")._api_config_save(body({"CAT": CHANGES["CAT"]}))
    assert path.read_bytes() == before
    assert not (path.parent.parent / CHANGES["CAT"] / "config.yaml").exists()
    assert auth.owner_of(CAT) == original_owner
    assert auth.shares(CAT) == original_shares
    assert auth.owner_of(CHANGES["CAT"]) is None
    assert auth.list_users()[0]["categories"] == [CAT]
    assert (path.parent / "config-backups").is_dir()


def test_existing_destination_identity_is_not_overwritten(task):
    path, _ = task
    before = path.read_bytes()
    auth.set_owner(CHANGES["CAT"], "OtherUser", 456.0)
    target_owner = auth.owner_of(CHANGES["CAT"])
    with pytest.raises(server.UserFacingError, match="目标任务已有归属"):
        handler("admin")._api_config_save(body({"CAT": CHANGES["CAT"]}))
    assert path.read_bytes() == before
    assert auth.owner_of(CHANGES["CAT"]) == target_owner
    assert auth.owner_of(CAT)["owner"] == "S036"


def test_running_task_must_stop_before_admin_moves_its_config(task, monkeypatch):
    path, _ = task
    before = path.read_bytes()
    monkeypatch.setattr(server.RUNNER, "active_for", lambda cat: cat == CAT)
    with pytest.raises(server.UserFacingError, match="先停止运行"):
        handler("admin")._api_config_save(body({"CAT": CHANGES["CAT"]}))
    assert path.read_bytes() == before
    # 同一运行期间依然可以保存其他设置。
    assert handler("admin")._api_config_save(body({"REQUEST_RETRY": 5}))["ok"]


def test_history_and_sharing_reads_do_not_claim_unknown_task(task, monkeypatch):
    from types import SimpleNamespace

    path, values = task
    with auth.connect() as db:
        db.execute("DELETE FROM category_owner WHERE cat=?", (CAT,))
    monkeypatch.setattr(server.Handler, "_scan_configs", lambda self: [{
        "name": f"data/{CAT}/config.yaml", "cat": CAT, "data_root": values["DATA_ROOT"],
    }])
    monkeypatch.setattr(server, "RUNNER", SimpleNamespace(active_cats=lambda: [], snapshot=lambda cat: {}))
    monkeypatch.setattr(server, "_lock_live_started", lambda *args: (False, None, False))
    h = handler("admin")
    for _ in range(2):
        item = h._api_history()["items"][0]
        shared = h._api_category_shared({"cat": [CAT]})
        assert item["owner"] == shared["owner"] == ""
        assert item["created_at"] == shared["created_at"] == ""
    assert auth.owner_of(CAT) is None
    assert path.is_file()


def test_legacy_owners_get_stable_ids_without_changing_creation_data(tmp_path, monkeypatch):
    import sqlite3

    db_path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE category_owner (cat TEXT PRIMARY KEY, owner TEXT NOT NULL, created_at REAL NOT NULL)")
        db.executemany("INSERT INTO category_owner VALUES (?,?,?)", [("Old-A", "S036", 123), ("Old-B", "admin", 456)])
    monkeypatch.setattr(auth, "DB_PATH", db_path)
    first = {cat: auth.owner_of(cat) for cat in ("Old-A", "Old-B")}
    again = {cat: auth.owner_of(cat) for cat in first}
    assert first == again
    assert first["Old-A"]["task_id"] != first["Old-B"]["task_id"]
    assert all(len(row["task_id"]) == 32 for row in first.values())
    assert (first["Old-A"]["owner"], first["Old-A"]["created_at"]) == ("S036", 123)


def test_new_tasks_receive_distinct_ids(task):
    auth.set_owner("Another", "S036")
    assert auth.owner_of(CAT)["task_id"] != auth.owner_of("Another")["task_id"]


def test_concurrent_first_reads_migrate_legacy_identity_once(tmp_path, monkeypatch):
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor

    db_path = tmp_path / "legacy-parallel.sqlite3"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE category_owner (cat TEXT PRIMARY KEY, owner TEXT NOT NULL, created_at REAL NOT NULL)")
        db.execute("INSERT INTO category_owner VALUES ('Old', 'S036', 123)")
    monkeypatch.setattr(auth, "DB_PATH", db_path)
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(auth.owner_of, ["Old"] * 8))
    assert all(row == rows[0] for row in rows)
    assert rows[0]["task_id"] and rows[0]["owner"] == "S036"


def test_authenticated_http_requests_cannot_bypass_critical_field_permissions(task):
    import http.client
    import json
    import threading
    from http.server import ThreadingHTTPServer

    path, _ = task
    before = path.read_bytes()
    auth.create_user("S036", "password-owner", "operator", actor="test", categories=[])
    token = auth.login("S036", "password-owner")
    csrf = auth.session(token)["csrf"]
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        for endpoint, request in [
            ("/api/config/save", body({"CAT": CHANGES["CAT"]})),
            ("/api/run", {"config_file": f"data/{CAT}/config.yaml", "mode": "resume", "overrides": {"LIST_URLS": CHANGES["LIST_URLS"]}}),
            ("/api/month-fallback-confirm", {"config_file": f"data/{CAT}/config.yaml", "key": "TRAFFIC_MONTH"}),
        ]:
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=10)
            conn.request("POST", endpoint, body=json.dumps(request), headers={
                "Cookie": f"wui_session={token}", "X-CSRF-Token": csrf,
                "Origin": f"http://127.0.0.1:{httpd.server_port}", "Content-Type": "application/json",
            })
            response = conn.getresponse()
            payload = json.loads(response.read())
            conn.close()
            assert response.status == 403, (endpoint, payload)
            assert "仅 admin" in payload["error"]
        assert path.read_bytes() == before
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def test_unknown_original_owner_cannot_produce_successful_rename(task):
    path, _ = task
    before = path.read_bytes()
    with auth.connect() as db:
        db.execute("DELETE FROM category_owner WHERE cat=?", (CAT,))
    with pytest.raises(server.UserFacingError, match="原任务缺少创建人"):
        handler("admin")._api_config_save(body({"CAT": CHANGES["CAT"]}))
    assert path.read_bytes() == before
    assert auth.owner_of(CHANGES["CAT"]) is None



@pytest.mark.parametrize("owner", [None, "", "   "])
def test_owner_registration_cannot_store_empty_actor(task, owner):
    with pytest.raises(ValueError, match="明确的创建人"):
        auth.set_owner("EmptyOwnerTask", owner)
    assert auth.owner_of("EmptyOwnerTask") is None

