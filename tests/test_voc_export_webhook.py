# -*- coding: utf-8 -*-
"""步骤 20 VOC 细分产品类型 Top10 痛点/好评固定 JSON 导出与外部接口推送单元测试。"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from tools.voc import export_webhook as wh


def _make_sample_aligned() -> dict:
    """构造含 2 个细分产品类型、其中一个有 12 个小类的 VOC 对齐数据。"""
    subcats_a = []
    for i in range(1, 13):
        subcats_a.append({
            "大类": f"大类{(i % 3) + 1}",
            "规范小类": f"痛点项{i:02d}",
            "好评提及数": (13 - i) * 2 if i <= 11 else 0,  # 项12 好评为0，测试过滤0提及
            "痛点提及数": i * 3 if i >= 2 else 0,          # 项01 痛点为0，测试过滤0提及
            "好评评论数": max(0, 12 - i),
            "痛点评论数": i,
            "痛点占比(%)": round((i * 3) / max(1, i * 3 + (13 - i) * 2) * 100, 1),
            "涉及父ASIN数": 2 + (i % 4),
            "涉及子ASIN数": 3 + (i % 5),
            "代表好评摘要": f"好评摘要{i:02d}",
            "代表痛点摘要": f"痛点摘要{i:02d}",
        })
    praise_a = sum(r["好评提及数"] for r in subcats_a)
    pain_a = sum(r["痛点提及数"] for r in subcats_a)

    subcats_b = [
        {
            "大类": "耐用性与可靠性",
            "规范小类": "水泵寿命",
            "好评提及数": 1,
            "痛点提及数": 15,
            "好评评论数": 1,
            "痛点评论数": 12,
            "痛点占比(%)": 93.8,
            "涉及父ASIN数": 4,
            "涉及子ASIN数": 6,
            "代表好评摘要": "用了一年没坏",
            "代表痛点摘要": "两周水泵停转",
        },
        {
            "大类": "使用体验与便利性",
            "规范小类": "静音表现",
            "好评提及数": 20,
            "痛点提及数": 0,
            "好评评论数": 18,
            "痛点评论数": 0,
            "痛点占比(%)": 0.0,
            "涉及父ASIN数": 5,
            "涉及子ASIN数": 8,
            "代表好评摘要": "几乎听不到声音",
            "代表痛点摘要": "",
        },
    ]

    return {
        "summary": {
            "voc_stage": "need_only",
            "generated_at": "2026-12-30 10:00:00",
            "reviews": 120,
            "aspects": praise_a + pain_a + 36,
            "praise_mentions": praise_a + 21,
            "pain_mentions": pain_a + 15,
        },
        "subtypes": [
            {"细分产品类型": "无线感应款", "产品类型": "宠物饮水机"},
            {"细分产品类型": "基础插电款", "产品类型": "宠物饮水机"},
        ],
        "by_subtype": {
            "无线感应款": {
                "product_type": "宠物饮水机",
                "reviews": 80,
                "parents": 6,
                "variants": 12,
                "praise_mentions": praise_a,
                "pain_mentions": pain_a,
                "aspects": praise_a + pain_a,
                "subcategories": subcats_a,
            },
            "基础插电款": {
                "product_type": "宠物饮水机",
                "reviews": 40,
                "parents": 5,
                "variants": 8,
                "praise_mentions": 21,
                "pain_mentions": 15,
                "aspects": 36,
                "subcategories": subcats_b,
            },
        },
        "subcategories": subcats_b,
    }


def _write_cat_voc(tmp_path: Path, cat: str = "CatFountain-US", aligned: dict | None = None) -> Path:
    cat_root = tmp_path / cat
    fast_dir = cat_root / "19_VOC报告" / "极速对齐分析"
    fast_dir.mkdir(parents=True)
    data = aligned if aligned is not None else _make_sample_aligned()
    (fast_dir / "极速痛点好评对齐结果.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )
    (cat_root / "19_VOC报告" / "VOC流水线摘要.json").write_text(
        json.dumps({
            "cat": cat,
            "voc_stage": "need_only",
            "generated_at": "2026-12-30 10:05:00",
            "unique_reviews": 120,
            "parents": 11,
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    return cat_root


def test_build_payload_fixed_schema_top10_ordering_and_zero_filtering(tmp_path: Path):
    cat_root = _write_cat_voc(tmp_path, "CatFountain-US")
    payload = wh.build_voc_subtype_top_payload(cat_root, "CatFountain-US", settings_dir=tmp_path / "settings")

    assert payload["schema_version"] == "voc.subtype_top_points.v1"
    assert payload["category"] == "CatFountain-US"
    assert payload["voc_stage"] == "need_only"
    assert payload["source_generated_at"] == "2026-12-30 10:05:00"
    assert payload["top_n"] == 10
    assert payload["summary"]["subtype_count"] == 2
    assert payload["summary"]["total_reviews"] == 120

    subtypes = payload["subtypes"]
    assert [s["subtype"] for s in subtypes] == ["无线感应款", "基础插电款"]

    # 细分 A：12 个小类里各有 11 个 >0，Top10 严格截断且按提及数降序
    st_a = subtypes[0]
    assert st_a["product_type"] == "宠物饮水机"
    assert len(st_a["top_pain_points"]) == 10
    assert len(st_a["top_praise_points"]) == 10
    assert [p["point"] for p in st_a["top_pain_points"]] == [f"痛点项{i:02d}" for i in range(12, 2, -1)]
    assert [p["rank"] for p in st_a["top_pain_points"]] == list(range(1, 11))
    assert [p["point"] for p in st_a["top_praise_points"]] == [f"痛点项{i:02d}" for i in range(1, 11)]
    assert all(p["mentions"] > 0 for p in st_a["top_pain_points"])
    assert all(p["mentions"] > 0 for p in st_a["top_praise_points"])

    top1_pain = st_a["top_pain_points"][0]
    assert set(top1_pain.keys()) == {
        "rank", "dimension", "point", "mentions", "reviews",
        "share_of_pain_pct", "pain_ratio_pct", "opposite_mentions",
        "parents", "variants", "summary",
    }
    assert top1_pain["mentions"] == 36
    assert top1_pain["opposite_mentions"] == 0
    assert top1_pain["pain_ratio_pct"] == 100.0
    assert top1_pain["summary"] == "痛点摘要12"

    top1_praise = st_a["top_praise_points"][0]
    assert set(top1_praise.keys()) == {
        "rank", "dimension", "point", "mentions", "reviews",
        "share_of_praise_pct", "praise_ratio_pct", "opposite_mentions",
        "parents", "variants", "summary",
    }
    assert top1_praise["mentions"] == 24
    assert top1_praise["opposite_mentions"] == 0
    assert top1_praise["praise_ratio_pct"] == 100.0

    # 细分 B：0 提及项不得进入对应列表
    st_b = subtypes[1]
    assert [p["point"] for p in st_b["top_pain_points"]] == ["水泵寿命"]
    assert [p["point"] for p in st_b["top_praise_points"]] == ["静音表现", "水泵寿命"]


def test_build_payload_falls_back_to_all_products_when_by_subtype_empty():
    aligned = {
        "summary": {"reviews": 10, "praise_mentions": 8, "pain_mentions": 5},
        "subcategories": [
            {"大类": "核心功能", "规范小类": "出水慢", "好评提及数": 0, "痛点提及数": 5, "痛点评论数": 4, "代表痛点摘要": "水流小"},
            {"大类": "使用体验", "规范小类": "很静音", "好评提及数": 8, "痛点提及数": 0, "好评评论数": 7, "代表好评摘要": "很安静"},
        ],
    }
    payload = wh.build_voc_subtype_top_payload_from_data("LegacyCat", aligned, top_n=10)
    assert payload["summary"]["subtype_count"] == 1
    assert payload["subtypes"][0]["subtype"] == "全部商品"
    assert [p["point"] for p in payload["subtypes"][0]["top_pain_points"]] == ["出水慢"]
    assert [p["point"] for p in payload["subtypes"][0]["top_praise_points"]] == ["很静音"]


def test_global_settings_validation_secret_masking_and_clear(tmp_path: Path):
    sdir = tmp_path / "settings"

    # 启用但无 URL 应报错
    with pytest.raises(ValueError, match="目标系统接口 URL"):
        wh.save_settings({"enabled": True, "target_url": ""}, settings_dir=sdir)

    # 非法协议应报错
    with pytest.raises(ValueError, match="http://"):
        wh.save_settings({"enabled": False, "target_url": "ftp://example.com/hook"}, settings_dir=sdir)

    # 正常保存并校验脱敏
    pub = wh.save_settings({
        "enabled": True,
        "auto_push_on_step20": True,
        "target_url": "https://receiver.example.com/voc/ingest",
        "auth_type": "bearer",
        "auth_token": "super-secret-token-999",
        "pull_api_key": "pull-key-abcdef",
        "top_n": 10,
        "timeout_sec": 20,
        "extra_headers": {"X-Tenant": "team-a"},
    }, actor="admin", settings_dir=sdir)

    assert "auth_token" not in pub
    assert "pull_api_key" not in pub
    assert pub["has_auth_token"] is True
    assert pub["auth_token_masked"] == "sup***999"
    assert pub["has_pull_api_key"] is True
    assert pub["pull_api_key_masked"] == "pul***def"
    assert pub["schema_version"] == wh.SCHEMA_VERSION
    assert wh.verify_pull_api_key("pull-key-abcdef", settings_dir=sdir) is True
    assert wh.verify_pull_api_key("wrong-key", settings_dir=sdir) is False

    # 再次保存留空密钥：原密钥必须保留
    pub2 = wh.save_settings({"timeout_sec": 25, "auth_token": "", "pull_api_key": ""}, actor="admin", settings_dir=sdir)
    assert pub2["timeout_sec"] == 25
    assert pub2["has_auth_token"] is True
    assert wh.verify_pull_api_key("pull-key-abcdef", settings_dir=sdir) is True

    # 显式 clear 才清空密钥
    pub3 = wh.save_settings({"clear_auth_token": True, "clear_pull_api_key": True}, actor="admin", settings_dir=sdir)
    assert pub3["has_auth_token"] is False
    assert pub3["has_pull_api_key"] is False
    assert wh.verify_pull_api_key("pull-key-abcdef", settings_dir=sdir) is False


def test_push_voc_payload_real_http_post_and_history_redaction(tmp_path: Path):
    """启动本地真实 HTTP 接收端，验证 POST 请求头、JSON 体、成功/失败记录与密钥不落盘。"""
    received: list[dict] = []
    mode = {"status": 200, "resp": '{"accepted":true}'}

    class _Receiver(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            received.append({
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": json.loads(raw.decode("utf-8")),
            })
            self.send_response(mode["status"])
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(mode["resp"].encode("utf-8"))

        def log_message(self, format, *args):  # noqa: A002
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Receiver)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        sdir = tmp_path / "settings"
        cat_root = _write_cat_voc(tmp_path, "CatFountain-US")
        wh.save_settings({
            "enabled": True,
            "target_url": f"http://127.0.0.1:{port}/api/voc-ingest",
            "auth_type": "bearer",
            "auth_token": "tok_live_secret_12345",
            "extra_headers": {"X-Source": "amazon-workflow"},
            "top_n": 10,
            "timeout_sec": 10,
        }, actor="admin", settings_dir=sdir)

        res = wh.push_voc_payload(cat_root, "CatFountain-US", settings_dir=sdir, trigger="manual", actor="admin")
        assert res["ok"] is True
        assert res["record"]["status_code"] == 200
        assert res["record"]["subtype_count"] == 2
        assert len(received) == 1
        req = received[0]
        assert req["path"] == "/api/voc-ingest"
        assert req["headers"]["authorization"] == "Bearer tok_live_secret_12345"
        assert req["headers"]["x-voc-schema-version"] == "voc.subtype_top_points.v1"
        assert req["headers"]["x-voc-category"] == "CatFountain-US"
        assert req["headers"]["x-source"] == "amazon-workflow"
        assert req["body"]["schema_version"] == "voc.subtype_top_points.v1"
        assert len(req["body"]["subtypes"][0]["top_pain_points"]) == 10

        # 切到自定义 Header + 模拟 500 错误
        wh.save_settings({
            "auth_type": "header",
            "auth_header_name": "X-Custom-Key",
            "auth_token": "hdr_secret_67890",
        }, actor="admin", settings_dir=sdir)
        mode["status"] = 500
        mode["resp"] = "upstream busy"

        res_err = wh.push_voc_payload(cat_root, "CatFountain-US", settings_dir=sdir, trigger="manual", actor="admin")
        assert res_err["ok"] is False
        assert res_err["record"]["status_code"] == 500
        assert "HTTP 500" in res_err["error"]
        assert received[1]["headers"]["x-custom-key"] == "hdr_secret_67890"

        # 校验推送历史已落盘且不含任何明文密钥
        hist_path = cat_root / wh.PUSH_HISTORY_REL
        hist_raw = hist_path.read_text(encoding="utf-8")
        assert "tok_live_secret_12345" not in hist_raw
        assert "hdr_secret_67890" not in hist_raw
        hist = wh.read_push_history(cat_root, limit=10)
        assert len(hist) == 2
        assert hist[0]["ok"] is False and hist[1]["ok"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_maybe_auto_push_voc_respects_flags_and_never_blocks_step20(tmp_path: Path):
    sdir = tmp_path / "settings"
    cat_root = _write_cat_voc(tmp_path, "CatFountain-US")
    calls: list[dict] = []

    def _stub_post(url, headers, body_bytes, timeout):
        calls.append({"url": url, "headers": headers, "body": json.loads(body_bytes.decode("utf-8"))})
        return 200, "ok"

    # 未启用不推送
    assert wh.maybe_auto_push_voc(cat_root, "CatFountain-US", settings_dir=sdir, http_post=_stub_post) is None
    assert len(calls) == 0

    # 启用但未开自动推送不推送
    wh.save_settings({"enabled": True, "auto_push_on_step20": False, "target_url": "https://a.test/hook"}, settings_dir=sdir)
    assert wh.maybe_auto_push_voc(cat_root, "CatFountain-US", settings_dir=sdir, http_post=_stub_post) is None
    assert len(calls) == 0

    # 两者均开启：自动推送成功
    logs: list[str] = []
    wh.save_settings({"enabled": True, "auto_push_on_step20": True, "target_url": "https://a.test/hook"}, settings_dir=sdir)
    res = wh.maybe_auto_push_voc(cat_root, "CatFountain-US", log=logs.append, settings_dir=sdir, http_post=_stub_post)
    assert res is not None and res["ok"] is True
    assert len(calls) == 1
    assert any("自动推送成功" in m for m in logs)

    # 目标异常时不抛错，仅记录告警
    def _boom(*args):
        raise RuntimeError("connection reset")

    logs.clear()
    res_fail = wh.maybe_auto_push_voc(cat_root, "CatFountain-US", log=logs.append, settings_dir=sdir, http_post=_boom)
    assert res_fail is not None and res_fail["ok"] is False
    assert any("不阻断步骤20完成" in m for m in logs)


def test_webui_endpoints_and_pull_api_key_auth(tmp_path: Path, monkeypatch):
    """测试 WebUI 导出、配置读写权限、手动推送与外部 pull_api_key 鉴权隔离。"""
    from webui import auth, server as srv

    sdir = tmp_path / "settings"
    monkeypatch.setattr(wh, "SETTINGS_DIR", sdir)
    cat = "CatFountain-US"
    _write_cat_voc(tmp_path, cat)

    # 1. 非管理员禁止修改全局接口设置
    non_admin = SimpleNamespace(_user={"username": "op1", "role": "operator"})
    with pytest.raises(srv.Forbidden):
        srv.Handler._api_step20_voc_webhook_save(non_admin, {"enabled": False})

    # 2. 管理员保存配置
    admin = SimpleNamespace(
        _user={"username": "admin", "role": "admin"},
        _require_cat=lambda c: None,
        _require_run=lambda c: None,
        _can_run_cat=lambda c: True,
        _status_cfg=lambda f: {"CAT": cat, "DATA_ROOT": str(tmp_path)},
        _resolve_step20_target=lambda cp, fp, dr="": srv.Handler._resolve_step20_target(
            SimpleNamespace(_status_cfg=lambda f: {"CAT": cat, "DATA_ROOT": str(tmp_path)}), cp, fp, dr
        ),
    )
    saved = srv.Handler._api_step20_voc_webhook_save(admin, {
        "enabled": True,
        "target_url": "https://ext.example.com/voc",
        "auth_type": "bearer",
        "auth_token": "push-tok-123",
        "pull_api_key": "pull-secret-xyz",
        "top_n": 10,
    })
    assert saved["ok"] is True
    assert saved["settings"]["has_pull_api_key"] is True
    assert "pull_api_key" not in saved["settings"]

    # 3. GET /api/step20-voc/webhook 返回脱敏设置与 pull_path
    got = srv.Handler._api_step20_voc_webhook_get(admin, {"file": ["demo.yaml"]})
    assert got["ok"] is True
    assert got["can_edit"] is True
    assert got["can_push"] is True
    assert got["pull_path"] == f"/api/step20-voc/export?cat={cat}"

    # 4. GET /api/step20-voc/export 输出固定 JSON 及下载头
    sent: list[tuple] = []
    admin._send = lambda code, body, ctype, headers=None: sent.append((code, body, ctype, headers or {}))
    admin._json = lambda obj, code=200: sent.append((code, obj, "json", {}))
    srv.Handler._api_step20_voc_export(admin, {"file": ["demo.yaml"], "download": ["1"]})
    assert len(sent) == 1
    code, body_bytes, ctype, hdrs = sent[0]
    assert code == 200
    assert "application/json" in ctype
    assert "attachment;" in hdrs.get("Content-Disposition", "")
    exported = json.loads(body_bytes.decode("utf-8"))
    assert exported["schema_version"] == "voc.subtype_top_points.v1"
    assert exported["summary"]["subtype_count"] == 2

    # 5. _authorize：pull_api_key 仅放行 GET /api/step20-voc/export，不放行其他接口
    monkeypatch.setattr(auth, "session", lambda tok: None)

    def _call_auth(path: str, headers: dict[str, str], *, post: bool = False):
        responses: list[tuple] = []
        h = SimpleNamespace(
            headers=headers,
            _security_origin=lambda: "http://127.0.0.1:8765",
            _session_token=lambda: "",
            _json=lambda obj, code=200: responses.append((code, obj)),
            _redirect=lambda to: responses.append((302, to)),
            _user=None,
        )
        u = srv.Handler._authorize(h, path, post=post)
        return u, responses

    u_ok, resp_ok = _call_auth("/api/step20-voc/export", {"Authorization": "Bearer pull-secret-xyz"})
    assert u_ok is not None and u_ok["api_pull"] is True and resp_ok == []

    u_ok2, resp_ok2 = _call_auth("/api/step20-voc/export", {"X-API-Key": "pull-secret-xyz"})
    assert u_ok2 is not None and u_ok2["api_pull"] is True and resp_ok2 == []

    u_bad, resp_bad = _call_auth("/api/step20-voc/export", {"X-API-Key": "wrong"})
    assert u_bad is None and resp_bad[0][0] == 401

    # 其他接口即使用对 pull_api_key 也必须拒绝（401）
    u_other, resp_other = _call_auth("/api/step20-voc/webhook", {"Authorization": "Bearer pull-secret-xyz"})
    assert u_other is None and resp_other[0][0] == 401

    # 6. POST /api/step20-voc/webhook/push 通过 handler 触发手动推送并返回记录
    pushed_bodies: list[dict] = []

    def _fake_post(url, headers, body_bytes, timeout):
        pushed_bodies.append({"url": url, "headers": headers, "body": json.loads(body_bytes.decode("utf-8"))})
        return 201, '{"id":"job-1"}'

    monkeypatch.setattr(wh, "_default_http_post", _fake_post)
    push_res = srv.Handler._api_step20_voc_webhook_push(admin, {"config_file": "demo.yaml", "top_n": 10})
    assert push_res["ok"] is True
    assert push_res["record"]["status_code"] == 201
    assert len(push_res["recent_pushes"]) == 1
    assert pushed_bodies[0]["body"]["schema_version"] == "voc.subtype_top_points.v1"

    # 7. 未生成 VOC 结果时 export 返回 404
    sent.clear()
    admin_missing = SimpleNamespace(
        _user={"username": "admin", "role": "admin"},
        _require_cat=lambda c: None,
        _resolve_step20_target=lambda cp, fp, dr="": ("MissingCat", tmp_path / "MissingCat"),
        _send=admin._send,
        _json=admin._json,
    )
    srv.Handler._api_step20_voc_export(admin_missing, {"cat": ["MissingCat"]})
    assert sent[0][0] == 404
    assert sent[0][1]["ready"] is False
