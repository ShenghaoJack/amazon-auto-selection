from pathlib import Path

import pytest
import yaml

import webui.server as server
from steps._ss_accounts import account_plan


@pytest.fixture
def creation_root(tmp_path, monkeypatch):
    from webui import auth
    monkeypatch.setattr(auth, "DB_PATH", tmp_path / "auth.sqlite3")
    monkeypatch.setattr(server, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(server, "push_cat", lambda *args, **kwargs: None)
    (tmp_path / "config.yaml").write_text(
        'CAT: old-US-202601\nSITE: 美国\nMARKET: amazon.com\n'
        'SS_ACCOUNT: old@example.test\nSS_PASSWORD: oldpass\n'
        'SS_ACTIVE_ACCOUNT: backup1\nSS_ACCOUNTS:\n'
        '  - {account: old@example.test, password: oldpass, is_main: true}\n'
        '  - {account: backup@example.test, password: backpass, is_main: false}\n',
        encoding="utf-8",
    )
    return tmp_path


def request(**overrides):
    data = {
        "cat": "Coffee Grinder-US-202401",
        "market_code": "de",
        "year": "2026",
        "month": "8",
        "ss_account": "new@example.test",
        "ss_password": 'pass\\word#both"\'',
        "list_url": "https://www.amazon.de/gp/bestsellers/kitchen/1234",
    }
    data.update(overrides)
    return data


def test_new_category_uses_selected_market_month_and_main_account(creation_root):
    result = creator()._api_category_create(request())
    assert result["cat"] == "Coffee Grinder-DE-202608"
    cfg = yaml.safe_load((creation_root / result["file"]).read_text(encoding="utf-8"))
    assert (cfg["SITE"], cfg["MARKET"]) == ("德国", "amazon.de")
    assert (cfg["TRAFFIC_MONTH"], cfg["COMPETITOR_MONTH"], cfg["TREND_MONTH"]) == (
        "2026-08", "2026-08", "202608"
    )
    plan = account_plan(cfg)
    assert [(item["kind"], item["account"]) for item in plan] == [
        ("main", "new@example.test"), ("backup", "backup@example.test")
    ]
    assert plan[0]["password"] == request()["ss_password"] == cfg["SS_PASSWORD"]


def test_fixed_month_and_recent30_create_independent_categories(creation_root, monkeypatch):
    from core.catname import display_cat
    from core.category_config import cat_region_token
    from tools.attr_stability.catalog import catalog_dir_of
    from datetime import datetime

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 17)

    monkeypatch.setattr(server, "datetime", FrozenDateTime)
    fixed = creator()._api_category_create(request())
    recent = creator()._api_category_create(request(period_mode="recent30", year="", month=""))
    assert recent["cat"] == "Coffee Grinder-DE-20261117-RECENT30"
    assert fixed["file"] != recent["file"]
    a = yaml.safe_load((creation_root / fixed["file"]).read_text(encoding="utf-8"))
    b = yaml.safe_load((creation_root / recent["file"]).read_text(encoding="utf-8"))
    from steps.step16_attribute_annotation import step16_mode_for_period
    assert step16_mode_for_period(a) == "rolling"
    assert step16_mode_for_period(b) == "cold"
    assert (a["TRAFFIC_MONTH"], a["COMPETITOR_MONTH"]) == ("2026-08", "2026-08")
    assert (b["TRAFFIC_MONTH"], b["COMPETITOR_MONTH"], b["TREND_MONTH"]) == ("最近30天", "最近30天", "202610")
    assert display_cat(recent["cat"]) == "Coffee Grinder"
    assert cat_region_token(recent["cat"]) == "de"
    from tools.attr_stability.catalog import parse_cat
    assert parse_cat(recent["cat"]) == {"类目": "Coffee Grinder [最近30天]", "市场": "DE", "年月": "202611"}
    assert parse_cat("Coffee Grinder-DE-202611-RECENT30") == parse_cat(recent["cat"])
    assert catalog_dir_of(creation_root / "data", fixed["cat"]) != catalog_dir_of(creation_root / "data", recent["cat"])


def test_recent30_previous_month_crosses_year(creation_root, monkeypatch):
    from datetime import datetime

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2027, 1, 2)

    monkeypatch.setattr(server, "datetime", FrozenDateTime)
    result = creator()._api_category_create(request(period_mode="recent30"))
    cfg = yaml.safe_load((creation_root / result["file"]).read_text(encoding="utf-8"))
    assert result["cat"] == "Coffee Grinder-DE-20270102-RECENT30"
    assert cfg["TREND_MONTH"] == "202612"


def test_recent30_accepts_previously_formatted_daily_name(creation_root, monkeypatch):
    from datetime import datetime

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 18)

    monkeypatch.setattr(server, "datetime", FrozenDateTime)
    result = creator()._api_category_create(request(
        cat="Coffee Grinder-DE-20261117-RECENT30", period_mode="recent30"))
    assert result["cat"] == "Coffee Grinder-DE-20261118-RECENT30"


@pytest.mark.parametrize("changes", [
    {"ss_account": ""}, {"ss_password": ""}, {"market_code": "nl"},
    {"year": "2026", "month": "13"}, {"ss_password": "bad\nvalue"},
    {"list_url": "not a url"},
    {"list_url": "https://www.amazon.com/gp/bestsellers/kitchen/1234"},
    {"list_url": "https://www.amazon.de/gp/new-releases/kitchen/1234"},
    {"list_url": "https://amazon.de.evil.test/gp/bestsellers/kitchen/1234"},
    {"list_url": "https://www.amazon.de/gp/bestsellers/kitchen/1234?ref=test"},
    {"period_mode": "invalid"},
])
def test_invalid_request_does_not_create_files(creation_root, changes):
    with pytest.raises(ValueError):
        creator()._api_category_create(request(**changes))
    assert not (creation_root / "data").exists()


@pytest.mark.parametrize("url", [
    "", "https://www.amazon.de/-/en/gp/bestsellers/kitchen/1234",
    "https://amazon.de/gp/bestsellers/kitchen/1234/ref=abc",
])
def test_supported_bestseller_urls_are_accepted(creation_root, url):
    result = creator()._api_category_create(request(list_url=url))
    cfg = yaml.safe_load((creation_root / result["file"]).read_text(encoding="utf-8"))
    assert cfg["LIST_URLS"] == url


def test_existing_category_is_not_overwritten(creation_root):
    result = creator()._api_category_create(request())
    path = creation_root / result["file"]
    before = path.read_bytes()
    with pytest.raises(ValueError, match="已存在"):
        creator()._api_category_create(request())
    assert path.read_bytes() == before


def test_operator_creation_records_actual_owner_before_returning(creation_root):
    from webui import auth
    h = server.Handler.__new__(server.Handler)
    h._user = {"name": "S036", "role": "operator"}
    result = h._api_category_create(request())
    row = auth.owner_of(result["cat"])
    assert row["owner"] == "S036" and row["created_at"] > 0 and row["task_id"]


def test_failed_ownership_write_does_not_leave_orphan_config(creation_root, monkeypatch):
    from webui import auth
    h = server.Handler.__new__(server.Handler)
    h._user = {"name": "S036", "role": "operator"}
    def fail(*args, **kwargs):
        raise RuntimeError("ownership write failed")
    monkeypatch.setattr(auth, "set_owner", fail)
    with pytest.raises(RuntimeError, match="ownership write failed"):
        h._api_category_create(request())
    assert not (creation_root / "data" / "Coffee Grinder-DE-202608" / "config.yaml").exists()


def creator():
    h = server.Handler.__new__(server.Handler)
    h._user = {"name": "S036", "role": "operator"}
    return h



@pytest.mark.parametrize("user", [None, {}, {"name": ""}, {"name": "   "}])
def test_creation_without_known_actor_is_rejected_before_writing(creation_root, user):
    h = creator()
    h._user = user
    with pytest.raises(server.Forbidden, match="当前登录用户"):
        h._api_category_create(request())
    assert not (creation_root / "data").exists()



def test_stale_owner_record_cannot_silently_become_a_new_task(creation_root):
    from webui import auth
    auth.set_owner("Coffee Grinder-DE-202608", "OriginalOwner", 123)
    before = auth.owner_of("Coffee Grinder-DE-202608")
    with pytest.raises(ValueError, match="已有归属记录"):
        creator()._api_category_create(request())
    assert not (creation_root / "data" / "Coffee Grinder-DE-202608" / "config.yaml").exists()
    assert auth.owner_of("Coffee Grinder-DE-202608") == before

