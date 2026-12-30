"""步骤 19 AI 创新总结：证据构建、格式与引用校验、断点续跑、接口权限及 Chromium 面板回归。"""
from hashlib import sha256
import json
from pathlib import Path
import time

import pytest

from core.config import Config
from core.errors import LLMError
from core.run_lock import _try_lock, _unlock
from tools.product_innovation.analysis import analyze, update_signals
from tools.product_innovation.growth import CONFIRMED, PENDING
from tools.product_innovation.sources import DIMENSIONS
from tools.product_innovation.summary_evidence import build_evidence
from tools.product_innovation.summary_model import (
    FORMAT_VERSION,
    _prose,
    check_notes,
    check_overview,
    global_context,
    note_batches,
    write_notes,
)
from tools.product_innovation.verify import PSEUDO_LEVEL
import webui.server as server
from webui.step19_summary import SummarySession, _model_error


def _rich_snapshot():
    """构造含 2 个细分、4 个维度、覆盖优先验证/补充对照/保持观察/核对原文/伪创新的完整快照。"""
    dims = {
        "过滤方式": "功能",
        "连网频段": "技术",
        "水箱结构": "结构",
        "内胆材质": "材料",
        "语音提示": "功能",
    }
    products, variants = {}, []
    # 细分 A：双品牌双家族成长充分 + 同价异父体老品对照 + 未成长对照
    old_specs = [
        ("B0OLD00001", "BrandO1", "FAMO1", 40, {"过滤方式": "活性炭", "连网频段": "2.4GHz Wi-Fi", "水箱结构": "单水箱", "内胆材质": "塑料", "语音提示": "否"}),
        ("B0OLD00002", "BrandO2", "FAMO2", 42, {"过滤方式": "活性炭", "连网频段": "2.4GHz Wi-Fi", "水箱结构": "单水箱", "内胆材质": "塑料", "语音提示": "否"}),
        ("B0OLD00003", "BrandO3", "FAMO3", 41, {"过滤方式": "海绵", "连网频段": "无联网", "水箱结构": "单水箱", "内胆材质": "塑料", "语音提示": "否"}),
    ]
    for idx, (asin, brand, fam, price, attrs) in enumerate(old_specs, 1):
        products[asin] = dict(
            asin=asin, age="老品", brand=brand, family=fam, price=price,
            attrs=attrs, source_row=idx, subtype="标准滤水机",
        )
    new_specs = [
        # 两款不同品牌、不同家族的成长充分新品同时命中 过滤方式=多层复合过滤 & 连网频段=5GHz Wi-Fi
        ("B0NEW00001", "BrandN1", "FAMN1", 41, CONFIRMED,
         {"过滤方式": "多层复合过滤", "连网频段": "5GHz Wi-Fi", "水箱结构": "可拆滤网", "内胆材质": "塑料", "语音提示": "是"}),
        ("B0NEW00002", "BrandN2", "FAMN2", 42, CONFIRMED,
         {"过滤方式": "多层复合过滤", "连网频段": "5GHz Wi-Fi", "水箱结构": "单水箱", "内胆材质": "塑料", "语音提示": "是"}),
        # 一款成长待核新品命中 内胆材质=不锈钢
        ("B0NEW00003", "BrandN3", "FAMN3", 40, PENDING,
         {"过滤方式": "活性炭", "连网频段": "2.4GHz Wi-Fi", "水箱结构": "单水箱", "内胆材质": "不锈钢", "语音提示": "否"}),
        # 两款未成长对照
        ("B0CTL00001", "BrandC1", "FAMC1", 41, "未成长对照",
         {"过滤方式": "活性炭", "连网频段": "2.4GHz Wi-Fi", "水箱结构": "单水箱", "内胆材质": "塑料", "语音提示": "否"}),
        ("B0CTL00002", "BrandC2", "FAMC2", 42, "未成长对照",
         {"过滤方式": "活性炭", "连网频段": "5GHz Wi-Fi", "水箱结构": "单水箱", "内胆材质": "塑料", "语音提示": "否"}),
    ]
    for idx, (asin, brand, fam, price, status, attrs) in enumerate(new_specs, 10):
        products[asin] = dict(
            asin=asin, age="新品", brand=brand, family=fam, price=price,
            attrs=attrs, source_row=idx, subtype="标准滤水机",
        )
        variants.append(dict(
            asin=asin, subtype="标准滤水机", status=status, family=fam,
            sales_before=50, sales_after=150 if status == CONFIRMED else 60,
            sales_ratio=2.0 if status == CONFIRMED else 0.2,
            months=5, start_month="2026-06", last_seen="2026-10",
            rating_after=4.6, reviews_after=80, bsr_ratio=-0.35, reasons="样本增长",
        ))
    # 细分 B：无新品
    products["B0OLD00099"] = dict(
        asin="B0OLD00099", age="老品", brand="BrandO9", family="FAMO9", price=60,
        attrs={"过滤方式": "活性炭", "连网频段": "无联网", "水箱结构": "单水箱", "内胆材质": "陶瓷", "语音提示": "否"},
        source_row=30, subtype="基础陶瓷款",
    )
    data = analyze(products, dims, variants, "2026-10")
    for d in data["deltas"]:
        if d["attr"] == "语音提示":
            d["level"] = PSEUDO_LEVEL
    update_signals(data, products)
    data["products"] = products
    data["variants"] = variants
    data["summary"].update(as_of="2026-10-31", market="US", untyped=0)
    data["monthly"] = [
        {"asin": "B0NEW00001", "month": "2026-06", "parent": "FAMN1", "bsr": 500, "confidence": "high"},
        {"asin": "B0NEW00001", "month": "2026-10", "parent": "FAMN1", "bsr": 320, "confidence": "low_equal_fallback"},
    ]
    data["families"] = [{"family": "FAMN1", "label": "稳定成长"}, {"family": "FAMN2", "label": "稳定成长"}]
    data["brand_analysis"] = {
        "evolution": [
            {"subtype": "标准滤水机", "dim": "功能", "attr": "过滤方式", "brand": "BrandN1",
             "change_type": "方案切换", "old_val": "活性炭", "new_val": "多层复合过滤"},
        ]
    }
    return data


class _FakeClient:
    """可控的本地假模型：返回严格合法 JSON，并可按调用次数注入失败或违规输出。"""

    def __init__(self, *, fail_on=None, bad_first=False):
        self.calls = []
        self.fail_on = dict(fail_on or {})
        self.bad_first = bad_first

    def chat_json(self, prompt, **kwargs):
        idx = len(self.calls)
        self.calls.append((prompt, kwargs))
        if idx in self.fail_on:
            raise self.fail_on[idx]
        payload = json.loads(prompt.split("\n证据数据\n", 1)[1].splitlines()[0])
        if isinstance(payload, list):
            if self.bad_first and idx == 0:
                return {"findings": [
                    {"id": item["id"], "question": "销量是否提升了99%？",
                     "test": "测试一下", "stop_if": "若表现相同则停止。"}
                    for item in payload
                ]}
            return {"findings": [
                {
                    "id": item["id"],
                    "question": f"在{item['subtype']}中，改变{item['attr']}后稳定性是否有差别？",
                    "test": "在同价带内对比有无该方案的同细分商品，记录稳定性与反馈。",
                    "stop_if": "若同价带老品对照表现不弱于该方案，则停止推进。",
                }
                for item in payload
            ]}
        dims_out = []
        headline_refs = []
        for dim in DIMENSIONS:
            items = payload["comparisons"][dim]["items"]
            ref_id = items[0].get("id") or items[0]["cell"]
            if len(headline_refs) < 2:
                headline_refs.append(ref_id)
            dims_out.append({
                "dim": dim,
                "refs": [ref_id],
            })
        return {
            "headline": {
                "refs": headline_refs,
            },
            "dimensions": dims_out,
        }


# --------------------------------------------------------------------------- summary_evidence

def test_build_evidence_actions_cells_and_family_fallback():
    snap = _rich_snapshot()
    # 验证 products 缺 family 时能回退到 variants 的 family
    snap["products"]["B0NEW00001"]["family"] = ""
    pack = build_evidence(snap)

    assert pack["summary"]["signal_count"] == len(pack["evidence"]) == 4
    assert pack["quality"] == {"first": "2026-06", "last": "2026-10", "rows": 2, "estimated_rows": 1, "bsr_known": 2}
    # 伪创新必须排除
    assert all(e["attr"] != "语音提示" for e in pack["evidence"].values())

    by_attr = {e["attr"]: e for e in pack["evidence"].values()}
    # 过滤方式=多层复合过滤：2 品牌 2 家族成长充分 + 同价异父体对照 + 成长组 100% > 老品 0% & 未成长对照 0% -> 优先验证
    assert by_attr["过滤方式"]["action"] == "优先验证"
    assert by_attr["过滤方式"]["confirmed_brands"] == 2
    assert by_attr["过滤方式"]["confirmed_families"] == 2
    assert by_attr["过滤方式"]["brand_comparisons"][0]["brand"] == "BrandN1"
    # 连网频段=5GHz Wi-Fi：成长充分 2/2 > 未成长对照 1/2，也满足优先验证
    assert by_attr["连网频段"]["action"] == "优先验证"
    assert by_attr["连网频段"]["controls"] == ["B0CTL00002"]
    # 水箱结构=可拆滤网：仅 1 品牌 1 家族成长充分 -> 降级保持观察
    assert by_attr["水箱结构"]["action"] == "保持观察"
    assert by_attr["水箱结构"]["confirmed_families"] == 1
    # 内胆材质=不锈钢：仅待核命中 -> 保持观察
    assert by_attr["内胆材质"]["action"] == "保持观察"
    assert by_attr["内胆材质"]["confirmed_families"] == 0

    # 细分 B 无新品 -> 4 个单元格全部标记“无新品”
    seg_b = next(s for s in pack["segments"] if s["subtype"] == "基础陶瓷款")
    assert [c["state"] for c in seg_b["cells"]] == ["无新品"] * 4
    assert [c["dim"] for c in seg_b["cells"]] == list(DIMENSIONS)

    # 若同价对照均来自同一父体，不得升级为优先验证，应要求“补充对照”
    snap_same_fam = _rich_snapshot()
    for p in snap_same_fam["products"].values():
        if p["age"] == "老品" and p["subtype"] == "标准滤水机":
            p["family"] = "FAMN1"
    for d in snap_same_fam["deltas"]:
        if d["attr"] == "过滤方式":
            for ex in d["examples"]:
                if ex["asin"] == "B0NEW00002":
                    ex["peers"] = []
    pack_same = build_evidence(snap_same_fam)
    filt = next(e for e in pack_same["evidence"].values() if e["attr"] == "过滤方式")
    assert filt["action"] == "补充对照"


def test_build_evidence_rejects_stale_or_inconsistent_snapshot():
    snap = _rich_snapshot()
    del snap["products"]
    with pytest.raises(ValueError, match="新版统计或商品明细"):
        build_evidence(snap)

    snap2 = _rich_snapshot()
    snap2["deltas"][0]["examples"] = snap2["deltas"][0]["examples"][:0]
    with pytest.raises(ValueError, match="证据数量不一致"):
        build_evidence(snap2)


def test_build_evidence_handles_zero_deltas():
    dims = {"材质": "材料"}
    products = {
        "B0OLD00001": dict(asin="B0OLD00001", age="老品", brand="B1", family="F1", price=30,
                           attrs={"材质": "陶瓷"}, source_row=1, subtype="陶瓷碗"),
        "B0NEW00001": dict(asin="B0NEW00001", age="新品", brand="B2", family="F2", price=30,
                           attrs={"材质": "陶瓷"}, source_row=2, subtype="陶瓷碗"),
    }
    variants = [dict(asin="B0NEW00001", subtype="陶瓷碗", status="未成长对照", family="F2")]
    snap = analyze(products, dims, variants, "2026-10")
    snap["products"] = products
    snap["variants"] = variants
    pack = build_evidence(snap)
    assert pack["evidence"] == {}
    assert list(note_batches(pack)) == []
    ctx, allowed = global_context(pack, {})
    assert all(allowed[d] == {f"C1.{i}"} for i, d in enumerate(DIMENSIONS, 1))
    assert ctx["summary"]["signal_count"] == 0


# --------------------------------------------------------------------------- summary_model

def test_prose_allows_named_specs_and_blocks_fabricated_numbers_or_claims():
    assert _prose("该细分中 5 GHz 频段与 5GHz Wi-Fi 方案在新品出现。", ["5GHz Wi-Fi"])
    with pytest.raises(ValueError, match="15"):
        _prose("该方案支持 15GHz 频段。", ["5GHz Wi-Fi"])
    with pytest.raises(ValueError, match="80"):
        _prose("新品覆盖率达到80%以上。", ["5GHz Wi-Fi"])
    with pytest.raises(ValueError, match="市场首创"):
        _prose("这是市场首创的创新结构。", ["可拆滤网"])
    with pytest.raises(ValueError, match="http"):
        _prose("参考 https://example.com 详情页。", ["可拆滤网"])


def test_check_notes_and_overview_enforce_refs_dims_and_action_caps():
    pack = build_evidence(_rich_snapshot())
    batch = list(note_batches(pack))[0]
    obs_item = next(item for item in batch if item["action"] == "保持观察")

    # 非“优先验证”项正文中不得越级出现“优先验证”
    bad_notes = {"findings": [
        {"id": item["id"],
         "question": "是否优先验证该方案？" if item["id"] == obs_item["id"] else "新方案有何差别？",
         "test": "同价带对照测试。", "stop_if": "若对照更优则停止。"}
        for item in batch
    ]}
    with pytest.raises(ValueError, match="超过当前证据允许的等级"):
        check_notes(bad_notes, batch)

    # 汇总只接受选中的引用，模型提供的事实句不能进入报告。
    client = _FakeClient()
    notes = write_notes(client, batch)
    _, allowed = global_context(pack, notes)
    bad_overview = {
        "headline": {"text": "建议立即优先验证当前方案。", "refs": [obs_item["id"]]},
        "dimensions": [{"dim": d, "refs": [next(iter(allowed[d]))]} for d in DIMENSIONS],
    }
    with pytest.raises(ValueError, match="结论与引用"):
        check_overview(bad_overview, pack, allowed)
    overview = check_overview({**bad_overview, "headline": {"refs": [obs_item["id"]]}}, pack, allowed)
    assert "4 条属性差异" in overview["headline"]["text"]
    assert "2 条达到优先验证条件" in overview["headline"]["text"]
    assert all("2 个细分中，1 个具备新老品属性记录" in d["text"] for d in overview["dimensions"])
    poisoned = [dict(id=eid, **note, reading="同价老品均无此方案") for eid, note in notes.items()]
    with pytest.raises(ValueError, match="只填写"):
        check_notes({"findings": poisoned}, batch)
    malformed = [dict(id=eid, **{**note, "question": "已经证明用户偏好。"}) for eid, note in notes.items()]
    with pytest.raises(ValueError, match="问句"):
        check_notes({"findings": malformed}, batch)

    # 跨维度乱引 ID 拦截
    wrong_dim = {
        "headline": {"refs": [obs_item["id"]]},
        "dimensions": [{"dim": d, "refs": [obs_item["id"]]} for d in DIMENSIONS],
    }
    with pytest.raises(ValueError, match="不属于当前维度"):
        check_overview(wrong_dim, pack, allowed)


def test_write_notes_retries_once_on_validation_error():
    pack = build_evidence(_rich_snapshot())
    batch = list(note_batches(pack))[0]
    client = _FakeClient(bad_first=True)
    notes = write_notes(client, batch)
    assert len(client.calls) == 2
    assert "上次输出未通过校验" in client.calls[1][0]
    assert set(notes) == {r["id"] for r in batch}


def test_note_batches_splits_over_eight_without_dropping():
    pack = build_evidence(_rich_snapshot())
    # 扩充到 11 条合成证据验证拆批上限=8
    cell = pack["segments"][0]["cells"][0]
    template_id = cell["ids"][0]
    template = pack["evidence"][template_id]
    for i in range(10):
        eid = f"E{i:016x}"
        pack["evidence"][eid] = {**template, "value": f"方案{i}"}
        cell["ids"].append(eid)
    batches = list(note_batches(pack))
    assert len(batches) >= 2
    assert all(len(b) <= 8 for b in batches)
    seen = [r["id"] for b in batches for r in b]
    assert len(seen) == len(set(seen)) == len(pack["evidence"])


# --------------------------------------------------------------------------- SummarySession & Server API

def _wait_ready(session: SummarySession, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        view = session.view(with_evidence=False)
        if view["progress"].get("state") != "running":
            return view
        time.sleep(0.05)
    raise AssertionError("SummarySession did not finish in time")


def test_summary_session_generate_reuse_regenerate_and_checkpoint_resume(tmp_path, monkeypatch):
    cat = "TestCat-US-202610"
    cat_root = tmp_path / "data" / cat
    src = cat_root / "19_新老品四维分析" / "innovation.json"
    src.parent.mkdir(parents=True)
    raw = json.dumps(_rich_snapshot(), ensure_ascii=False).encode("utf-8")
    src.write_bytes(raw)
    source_id = sha256(raw).hexdigest()
    cfg = Config({"CAT": cat, "LLM_MODEL": "deepseek-chat", "LLM_API_KEY": "sk-test",
                  "LLM_BASE_URL": "https://api.deepseek.com", "DRY_RUN": False})

    # 1. 首次生成（并在 overview 阶段故意注入一次 429 失败，验证断点续跑复用已校验批次）
    fail_client = _FakeClient(fail_on={1: LLMError("429 rate limit")})
    monkeypatch.setattr("webui.step19_summary._client", lambda c, r: fail_client)
    session = SummarySession(src, cat, cfg, cat_root, source_id)
    started = session.start(session.revision, "")
    assert started["progress"]["state"] == "running"
    failed_view = _wait_ready(session)
    assert failed_view["progress"]["state"] == "failed"
    assert "限流" in failed_view["progress"]["message"]
    assert (session.folder / "partial.json").is_file()
    assert len(fail_client.calls) == 2

    # 2. 续跑：batch 0 从 partial.json 恢复，仅请求 overview（1 次模型调用）
    resume_client = _FakeClient()
    monkeypatch.setattr("webui.step19_summary._client", lambda c, r: resume_client)
    session = SummarySession(src, cat, cfg, cat_root, source_id)
    session.start(session.revision, "")
    ready_view = _wait_ready(session)
    assert ready_view["progress"]["state"] == "ready"
    assert len(resume_client.calls) == 1
    first_report = ready_view["report"]
    assert first_report and first_report["format_version"] == FORMAT_VERSION
    assert len(first_report["notes"]) == 4

    # 3. 重复点击（previous="" 与现有 report["id"] 不同）直接复用已有结果，不再调用模型
    res_reuse = SummarySession(src, cat, cfg, cat_root, source_id).start(session.revision, "")
    assert res_reuse["report"]["id"] == first_report["id"]
    assert len(resume_client.calls) == 1

    # 4. 显式重新生成（previous == report["id"]）：产出新版本并保留历史文件
    regen_client = _FakeClient()
    monkeypatch.setattr("webui.step19_summary._client", lambda c, r: regen_client)
    session = SummarySession(src, cat, cfg, cat_root, source_id)
    session.start(session.revision, first_report["id"])
    regen_view = _wait_ready(session)
    assert regen_view["report"]["id"] != first_report["id"]
    assert len(regen_client.calls) == 2
    assert len(list(session.folder.glob("r-*.json"))) == 2
    assert len(session.folder.name) == 24

    # 5. source_id 变化时拒绝旧上下文
    with pytest.raises(ValueError, match="数据已更新"):
        SummarySession(src, cat, cfg, cat_root, "wrong-source-id")

    # 6. DRY_RUN 或缺 key 拒绝新生成
    dry_cfg = Config({**cfg.as_dict(), "DRY_RUN": True})
    dry_session = SummarySession(src, cat, dry_cfg, cat_root, source_id)
    with pytest.raises(ValueError, match="正式运行模式"):
        dry_session.start(dry_session.revision, regen_view["report"]["id"])


def test_summary_session_interrupted_lock_and_error_classification(tmp_path):
    assert "密钥" in _model_error(LLMError("HTTP 401 unauthorized"))
    assert "限流" in _model_error(LLMError("429 too many requests"))
    assert "未找到" in _model_error(LLMError("404 model_not_found"))
    assert "重试" in _model_error(LLMError("connection reset"))

    cat = "LockCat-US-202610"
    cat_root = tmp_path / "data" / cat
    src = cat_root / "19_新老品四维分析" / "innovation.json"
    src.parent.mkdir(parents=True)
    raw = json.dumps(_rich_snapshot(), ensure_ascii=False).encode("utf-8")
    src.write_bytes(raw)
    source_id = sha256(raw).hexdigest()
    cfg = Config({"CAT": cat, "LLM_MODEL": "deepseek-chat", "LLM_API_KEY": "sk-test", "DRY_RUN": False})
    session = SummarySession(src, cat, cfg, cat_root, source_id)
    session.folder.mkdir(parents=True, exist_ok=True)
    (session.folder / "progress.json").write_text(
        json.dumps({"state": "running", "done": 2, "total": 4, "message": "运行中"}), encoding="utf-8"
    )

    # 无进程持锁时，view() 自动识别为 interrupted
    view = session.view(with_evidence=False)
    assert view["progress"]["state"] == "interrupted"

    # 完成竞态：首次读到 running、检测锁释放后重读 progress=ready 时，必须同步重读最新 report
    orig_read = __import__("webui.step19_summary", fromlist=["_read"])._read
    read_calls = {"n": 0}
    finished_report = {"id": "rep-race-1", "format_version": FORMAT_VERSION, "notes": {}}

    def _racy_read(path, default=None):
        if path.name == "progress.json":
            read_calls["n"] += 1
            if read_calls["n"] == 1:
                return {"state": "running", "done": 4, "total": 4}
            (session.folder / "r-9999999999999999999-reprace1.json").write_text(
                json.dumps(finished_report, ensure_ascii=False), encoding="utf-8"
            )
            return {"state": "ready", "done": 4, "total": 4}
        return orig_read(path, default)

    import webui.step19_summary as s19mod
    saved_read = s19mod._read
    s19mod._read = _racy_read
    try:
        racy_view = session.view(with_evidence=False)
    finally:
        s19mod._read = saved_read
    assert racy_view["progress"]["state"] == "ready"
    assert racy_view["report"] and racy_view["report"]["id"] == "rep-race-1"

    # 有句柄持锁时，view() 保持 running，并发 start() 不起新线程
    with (session.folder / "worker.lock").open("a+b") as fh:
        assert _try_lock(fh) is True
        try:
            assert session.view(with_evidence=False)["progress"]["state"] == "running"
            concurrent = session.start(session.revision, "")
            assert concurrent["progress"]["state"] == "running"
        finally:
            _unlock(fh)


def test_server_api_step19_summary_permissions_and_file_validation(tmp_path, monkeypatch):
    cat = "ApiCat-US-202610"
    cat_root = tmp_path / "data" / cat
    s19_dir = cat_root / "19_新老品四维分析"
    s19_dir.mkdir(parents=True)
    raw = json.dumps(_rich_snapshot(), ensure_ascii=False).encode("utf-8")
    (s19_dir / "innovation.json").write_bytes(raw)
    cfg_file = cat_root / "config.yaml"
    cfg_file.write_text(
        f"CAT: {cat}\nDATA_ROOT: {tmp_path / 'data'}\nLLM_MODEL: deepseek-chat\nLLM_API_KEY: sk-test\nDRY_RUN: false\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(server, "_cat_data_root", lambda c: str(tmp_path / "data"))
    monkeypatch.setattr(server, "_resolve_step19_dir", lambda c, d: s19_dir if c == cat else None)
    monkeypatch.setattr(server, "cat_root_dir", lambda c, d: cat_root)
    monkeypatch.setattr("webui.step19_summary._client", lambda c, r: _FakeClient())

    # Admin GET /api/step19-innovation 返回 source_id
    admin = server.Handler.__new__(server.Handler)
    admin._user = {"name": "admin", "role": "admin"}
    innov = admin._api_step19_innovation({"cat": [cat], "data_root": [str(tmp_path / "data")]})
    assert innov["source_id"] == sha256(raw).hexdigest()

    # Viewer 仅可看、不可生成
    viewer = server.Handler.__new__(server.Handler)
    viewer._user = {"name": "viewer1", "role": "viewer", "categories": [cat]}
    monkeypatch.setattr(viewer, "_cat_allowed", lambda c: c == cat)
    monkeypatch.setattr(viewer, "_can_run_cat", lambda c: False)
    view = viewer._api_step19_summary({"cat": cat, "source_id": innov["source_id"]})
    assert view["ok"] is True and view["can_generate"] is False and len(view["pack"]["evidence"]) == 4
    with pytest.raises(server.Forbidden):
        viewer._api_step19_summary(
            {"cat": cat, "source_id": innov["source_id"], "revision": view["revision"], "previous": ""},
            generate=True,
        )

    # 非字符串 file 参数返回 ValueError（HTTP 400）而非 TypeError（HTTP 500）
    with pytest.raises(ValueError, match="配置文件"):
        admin._api_step19_summary({"cat": cat, "source_id": innov["source_id"], "file": 123})

    # Admin 可触发生成并产出报告
    started = admin._api_step19_summary(
        {"cat": cat, "source_id": innov["source_id"], "revision": view["revision"], "previous": ""},
        generate=True,
    )
    assert started["ok"] is True
    for _ in range(100):
        polled = admin._api_step19_summary({"cat": cat, "source_id": innov["source_id"], "poll": "1"})
        if polled["progress"].get("state") != "running":
            break
        time.sleep(0.05)
    assert polled["progress"]["state"] == "ready"
    assert polled["report"] and len(polled["report"]["notes"]) == 4


# --------------------------------------------------------------------------- Chromium UI 回归

def test_step19_summary_ui_navigation_generate_xss_and_return():
    playwright = pytest.importorskip("playwright.sync_api")
    root = Path(__file__).resolve().parents[1]
    html = (root / "webui" / "index.html").read_text("utf-8")
    summary_js = (root / "webui" / "step19-summary.js").read_text("utf-8")
    summary_css = (root / "webui" / "step19-summary.css").read_text("utf-8")
    start = html.index('<section class="card fade-up" id="secStep19">')
    section_html = html[start:html.index("</section>", start) + len("</section>")]
    s19_script = html[html.index("let s19Data ="):html.index("async function loadStdVocab(")]

    snap = _rich_snapshot()
    pack = build_evidence(snap)
    client = _FakeClient()
    notes = write_notes(client, list(note_batches(pack))[0])
    overview = check_overview(
        client.chat_json("\n证据数据\n" + json.dumps(global_context(pack, notes)[0], ensure_ascii=False)),
        pack,
        global_context(pack, notes)[1],
    )
    # 注入一段含 HTML 标签的文本验证转义（XSS 保护）
    xss_probe = '<img src=x onerror="window.__xss=1">'
    report = dict(
        id="rep-1", source_id="src-1", revision="rev-1", model="deepseek-chat",
        cat="DemoCat", format_version=FORMAT_VERSION, created="2026-12-28T10:00:00+08:00",
        notes={k: {**v, "question": v["question"] + xss_probe} for k, v in notes.items()},
        **overview,
    )
    panel_data = {**snap, "ok": True, "ready": True, "cat": "DemoCat", "source_id": "src-1"}

    with playwright.sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Local Chromium is required")
        browser = pw.chromium.launch(executable_path=pw.chromium.executable_path)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.set_default_timeout(4000)
        page.set_content(f"<style>{summary_css}</style>{section_html}")
        page.add_script_tag(content="""
            const $ = id => document.getElementById(id);
            let selFile = "";
            window.__calls = [];
            window.__state = { report: null, progress: {}, can_generate: true };
            async function api(url, opts = {}) {
              window.__calls.push({ url, method: opts.method || "GET", body: opts.body || null });
              if (url.startsWith("/api/step19-summary/generate")) {
                window.__state.report = window.__report;
                window.__state.progress = { state: "ready", done: 4, total: 4, message: "总结已生成" };
                return { ok: true, revision: "rev-1", progress: { state: "running", done: 0, total: 4, message: "正在准备批次" } };
              }
              if (url.startsWith("/api/step19-summary")) {
                const isPoll = url.includes("poll=1");
                return {
                  ok: true, cat: "DemoCat", revision: "rev-1", model: "deepseek-chat",
                  format_version: window.__report.format_version, can_generate: window.__state.can_generate,
                  report: window.__state.report, progress: window.__state.progress,
                  ...(isPoll ? {} : { pack: window.__pack }),
                };
              }
              throw new Error("unexpected api: " + url);
            }
        """ + "\n" + s19_script + "\n" + summary_js)
        page.evaluate(
            "([p, pack, rep]) => { window.__pack = pack; window.__report = rep; s19Data = p; "
            "document.getElementById('s19Content').hidden = false; selectStep19Subtype('标准滤水机'); }",
            [panel_data, pack, report],
        )

        # 1. 点击全局栏「AI 创新总结」进入总结页
        page.locator('#s19GlobalBar [data-s19-sub="__SUMMARY__"]').click()
        assert page.locator("#s19SummaryView").is_visible()
        assert page.locator("#s19SubBar").is_hidden()
        assert page.locator("#s19Kpis").is_hidden()
        assert "AI 创新总结" in page.locator("#s19SummaryView").inner_text()
        assert page.locator(".s19ai-matrix tbody tr").count() == 2

        # 2. 点击「生成总结」触发生成 + 轮询并渲染全部 5 个区块
        page.locator('[data-command="generate"]').click()
        page.locator(".s19ai-next").wait_for(state="visible")
        assert page.evaluate("Boolean(window.__xss)") is False
        assert xss_probe in page.locator("#s19SummaryView").inner_text()
        assert "优先验证" in page.locator(".s19ai-actions").inner_text()
        assert page.locator(".s19ai-dimensions article").count() == 4

        # 3. 点击无新品单元格 -> 展示「无新品」与老品基线，点击「看原明细」跳入 cov 页签并可返回总结
        page.locator('.s19ai-matrix [data-ref="C2.1"]').click()
        assert "无新品" in page.locator("#s19aiSelected").inner_text()
        page.locator('[data-command="detail"]').click()
        assert page.locator("#s19PaneCov").is_visible()
        assert page.locator("#s19SummaryBack").is_visible()
        page.locator("#s19SummaryBack").click()
        assert page.locator("#s19SummaryView").is_visible()

        # 4. 选中具体差异并点「看原明细」-> 跳入 arch 页签并高亮对应行
        page.locator('.s19ai-matrix [data-ref="C1.1"]').click()
        page.locator('[data-command="detail"]').click()
        assert page.locator("#s19PaneArch").is_visible()
        assert page.locator("#s19PaneArch tr.s19-summary-focus").count() == 1
        page.locator("#s19SummaryBack").click()
        assert page.locator("#s19SummaryView").is_visible()

        # 5. 只读账号不显示生成按钮
        page.evaluate("() => { window.__state.can_generate = false; window.Step19Summary.reset(); "
                      "window.Step19Summary.open(s19Data, ''); }")
        page.locator(".s19ai-muted").wait_for(state="visible")
        assert page.locator('[data-command="generate"]').count() == 0

        browser.close()
