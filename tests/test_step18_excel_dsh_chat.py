"""Tests for Step 18 Excel-like grid + DeepSeek Harness CLI (`dsh`) conversational standardization."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pandas as pd
import pytest

from tools.attr_stability.spec_io import commit_attr_spec, make_annotation_contract
from tools.attr_stability.step18_workspace import Workspace
from webui.step18_api import get_grid_payload, job_status, start_dsh_chat
from webui.step18_dsh_chat import (
    DEFAULT_DSH_CLI_TIMEOUT,
    _build_dsh_prompt,
    _resolve_dsh_timeout,
    apply_cell_edit,
    asin_url,
    build_grid_payload,
    compile_dsh_proposal,
    extract_json_object,
    infer_market,
    invoke_dsh,
    load_dsh_chat_state,
    parse_dsh_ndjson,
    reset_dsh_chat,
    run_dsh_chat_turn,
)


def _make_workspace(tmp_path: Path) -> Workspace:
    cat = "Cat Fountains-US-20261216-RECENT30"
    root = tmp_path / cat
    step17 = root / "17_属性标注"
    step17.mkdir(parents=True)

    draft_spec = {
        "cat": cat,
        "status": "confirmed",
        "attributes": [
            {"name": "材质", "dim": "物理属性", "shape": "single_enum", "hint": "形态：单选；不锈钢/塑料/陶瓷"},
            {"name": "水箱容量", "dim": "结构与规格", "shape": "number", "hint": "形态：数值；单位：L"},
            {"name": "是否带过滤", "dim": "核心功能", "shape": "bool", "hint": "形态：是否；是/否/未明确"},
        ],
    }
    committed = commit_attr_spec(str(root), draft_spec)
    rules_path = root / "cat_fountains.rules.json"
    rules = {
        "attributes": [
            {"name": "材质", "rule": "enum", "params": {"values": ["不锈钢", "塑料", "陶瓷"], "aliases": {}}},
            {"name": "水箱容量", "rule": "numeric", "params": {"unit": "L"}},
            {"name": "是否带过滤", "rule": "bool", "params": {"values": ["是", "否", "未明确"]}},
        ]
    }
    rules_path.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")

    input_rows = [
        {"xl_row": 1, "变体ASIN": "B0001AAA01", "父ASIN": "B0001PAR01", "标题": "Stainless Cat Fountain 2.5L", "月销量": 500},
        {"xl_row": 2, "变体ASIN": "B0001AAA02", "父ASIN": "B0001PAR01", "标题": "304 Stainless Fountain 2500ml", "月销量": 300},
        {"xl_row": 3, "变体ASIN": "B0001AAA03", "父ASIN": "B0001PAR02", "标题": "ABS Plastic Fountain 3 L", "月销量": 200},
    ]
    (step17 / "input.json").write_text(json.dumps({"rows": input_rows}, ensure_ascii=False), encoding="utf-8")

    contract = make_annotation_contract(
        committed["spec"], input_rows, source_path=root / "14_流量拆分/unused.xlsx", input_mode="snapshot"
    )
    contract["completed"] = True
    deliverable = [
        {
            "xl_row": 1,
            "attributes": {
                "材质": "304不锈钢", "材质_来源": "标题", "材质_依据": "Stainless",
                "水箱容量": "2.5 L", "水箱容量_来源": "标题", "水箱容量_依据": "2.5L",
                "是否带过滤": "是", "是否带过滤_来源": "标题", "是否带过滤_依据": "filter",
            },
        },
        {
            "xl_row": 2,
            "attributes": {
                "材质": "不锈钢", "材质_来源": "标题", "材质_依据": "304 Stainless",
                "水箱容量": "2500ml", "水箱容量_来源": "标题", "水箱容量_依据": "2500ml",
                "是否带过滤": "是", "是否带过滤_来源": "标题", "是否带过滤_依据": "filter",
            },
        },
        {
            "xl_row": 3,
            "attributes": {
                "材质": "ABS塑料", "材质_来源": "标题", "材质_依据": "ABS Plastic",
                "水箱容量": "3 L", "水箱容量_来源": "标题", "水箱容量_依据": "3 L",
                "是否带过滤": "", "是否带过滤_来源": "", "是否带过滤_依据": "",
            },
        },
    ]
    (step17 / "稳定性结果.json").write_text(
        json.dumps({"annotation_contract": contract, "deliverable": deliverable}, ensure_ascii=False), encoding="utf-8"
    )
    return Workspace(root, spec_path=Path(committed["path"]), rules_path=rules_path)


def test_parse_dsh_ndjson_and_extract_json():
    ndjson = "\n".join([
        '{"type":"session","sessionId":"session-abc-123","cwd":"D:\\\\auto-workflow-python"}',
        "[llm-deepseek-api-key] model listing loaded 2 model(s)",
        '{"type":"status","phase":"step_end","turn":1,"step":1,"usage":{"inputTokens":100,"outputTokens":40,"totalTokens":140}}',
        '{"type":"final","sessionId":"session-abc-123","reason":{"kind":"completed"},"text":"```json\\n{\\"reply\\": \\"ok\\", \\"value_maps\\": {\\"材质\\": {\\"304不锈钢\\": \\"不锈钢\\"}}}\\n```"}',
    ])
    parsed = parse_dsh_ndjson(ndjson)
    assert parsed["session_id"] == "session-abc-123"
    assert parsed["usage"]["totalTokens"] == 140
    obj = extract_json_object(parsed["text"])
    assert obj == {"reply": "ok", "value_maps": {"材质": {"304不锈钢": "不锈钢"}}}


def test_infer_market_and_asin_url():
    assert infer_market("Cat Fountains-UK-20261216") == "UK"
    assert asin_url("B0001AAA01", "UK") == "https://www.amazon.co.uk/dp/B0001AAA01"
    assert asin_url("B0001AAA01", "US") == "https://www.amazon.com/dp/B0001AAA01"


def test_grid_payload_strict_columns_and_suggestions(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    payload = build_grid_payload(ws)

    assert payload["ok"] is True
    assert payload["columns"] == ["材质", "水箱容量", "是否带过滤"]
    assert payload["row_count"] == 3

    # Each row exposes ONLY row_id, asin, parent_asin, url, values (no title/sales/basis)
    first = payload["rows"][0]
    assert set(first.keys()) == {"row_id", "asin", "parent_asin", "url", "values"}
    assert first["asin"] == "B0001AAA01"
    assert first["parent_asin"] == "B0001PAR01"
    assert first["url"] == "https://www.amazon.com/dp/B0001AAA01"
    assert first["values"]["材质"] == "304不锈钢"

    # Suggestions exist for every attribute with copy_prompt and unique_values
    for col in payload["columns"]:
        sug = payload["suggestions"][col]
        assert sug["attribute"] == col
        assert sug["copy_prompt"]
        assert sug["unique_values"]
    assert payload["suggestions"]["是否带过滤"]["needs_fix"] is True  # blank cell detected


def test_grid_quick_map_previews_without_model_and_clears_after_apply(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    grid = get_grid_payload(ws)
    capacity = grid["suggestions"]["水箱容量"]
    assert (capacity["rule"], capacity["unit"]) == ("numeric", "L")
    assert capacity["quick_map"] == {"2.5 L": "2.5L", "2500ml": "2.5L", "3 L": "3L"}
    assert capacity["deterministic_map_count"] == 3
    assert capacity["needs_fix"] and not capacity["changed_from_baseline"]
    assert grid["suggestions"]["材质"]["quick_map"] == {}
    assert grid["suggestions"]["是否带过滤"]["quick_map"] == {}

    preview = ws.propose({
        "expected_version": grid["version"],
        "requirement": "统一水箱容量",
        "selection": {"attributes": ["水箱容量"]},
        "mapping": {"水箱容量": capacity["quick_map"]},
    })
    assert preview["changed_cells"] == 3
    assert ws.open()["version"] == grid["version"]
    ws.apply(preview["id"], grid["version"])
    updated = get_grid_payload(ws)["suggestions"]["水箱容量"]
    assert updated["changed_from_baseline"] and not updated["quick_map"]
    assert updated["unique_values"] == [
        {"value": "2.5L", "count": 2, "requires_evidence": False},
        {"value": "3L", "count": 1, "requires_evidence": False},
    ]


def test_grid_missing_values_need_evidence_but_not_explicit_na(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    path = ws.root / "17_属性标注" / "稳定性结果.json"
    result = json.loads(path.read_text(encoding="utf-8"))
    for row, v in zip(result["deliverable"], ["不适用", "未明确", ""]):
        row["attributes"]["是否带过滤"] = v
    path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    stale = {"stale": True, "items": [{"attribute": "是否带过滤", "diagnosis": "旧数据"}]}
    suggestion = build_grid_payload(ws, std_plan=stale)["suggestions"]["是否带过滤"]
    assert suggestion["source"] == "heuristic"
    assert not suggestion["quick_map"]
    assert {u["value"]: u["requires_evidence"] for u in suggestion["unique_values"]} == {
        "不适用": False, "未明确": True, "": True,
    }


def test_quick_mapping_skips_uncertain_measurements_and_preserves_ranges():
    from webui.step18_dsh_chat import _deterministic_format_map

    raw = [
        "1000~2500ml", "1 L", "约2.5 L", "1.5", "2kg", "2oz", "3英寸（2000ml）",
        "3英寸~2000ml", "空", "≤2L", "1,200 L", "1-2", "该批适用 4L", "10² L",
        "1、2L", "2、3、4L", "1-2 3L", "2 - 3 000 L",
    ]
    assert _deterministic_format_map(
        {"name": "容量", "rule": "numeric", "unit": "L"}, [{"value": v} for v in raw]
    ) == {"1000~2500ml": "1-2.5L", "1 L": "1L", "约2.5 L": "2.5L", "≤2L": "2L"}
    assert _deterministic_format_map(
        {"name": "单次制冰时长", "rule": "numeric", "unit": "分钟"},
        [{"value": v} for v in (
            "约40分钟", "约5分钟", "约10至15分钟", "less than 15 minutes",
            "少于15分钟", "最长15分钟", "90分钟（3个2.5英寸冰球）", "8-11分钟",
        )],
    ) == {
        "约40分钟": "40分钟",
        "约5分钟": "5分钟",
        "约10至15分钟": "10-15分钟",
        "less than 15 minutes": "15分钟",
        "少于15分钟": "15分钟",
        "最长15分钟": "15分钟",
        "90分钟（3个2.5英寸冰球）": "90分钟",
    }
    from tools.attr_stability.synonym_layer import canonical_name, mine_rules
    assert mine_rules({"A": {"别名": ["B"]}}) == {}
    assert canonical_name("单次制冰时长", {"synonyms": {}, "rules": {"制": "方式"}}) == "单次制冰时长"
    assert canonical_name("日产冰量", {"synonyms": {}, "rules": {"产": "方式"}}) == "日产冰量"
    from steps.step16_attribute_annotation import _merge_synonym_duplicates
    kept = _merge_synonym_duplicates([{"name": "是否饮水功能", "hint": "是否支持饮水机出水功能", "runs": 3}], layer=None)
    assert kept[0]["name"] == "是否饮水功能"
    assert _deterministic_format_map(
        {"name": "容量", "rule": "numeric", "unit": "L", "params": {"zero_issue": True}},
        [{"value": v} for v in ("0 L", "0~1 L", "2 L")],
    ) == {"2 L": "2L"}
    assert _deterministic_format_map(
        {"name": "长度", "rule": "numeric", "unit": "cm"},
        [{"value": v} for v in ("1-1/2 in", "1-5⁄8 in", "1½ in", "12 mm")],
    ) == {"12 mm": "1.2cm"}
    assert _deterministic_format_map(
        {"name": "商品尺寸"}, [{"value": v} for v in ("10x2x3", "0x3x2cm", "1.0x1x1cm", "2×3×5CM")]
    ) == {"2×3×5CM": "2 x 3 x 5 cm"}


def test_quick_mapping_only_exact_declared_aliases_and_complete_multi_values():
    from webui.step18_dsh_chat import _declared_value_map, _heuristic_suggestion

    params = {
        "values": ["低电量", "缺粮", "漏餐", "未明确", "不适用"],
        "aliases": {"低电量提醒": "低电量", "少粮": "缺粮", "电量低": "没电", "没电": "低电量", "未明确": "漏餐"},
        "value_aliases": {"少粮": "漏餐", "漏餐提醒": "漏餐", "告警": "待人工"},
        "join_sep": "、", "canonical_order": ["漏餐", "缺粮", "低电量"],
    }
    values = [{"value": v, "count": 1} for v in (
        "漏餐提醒", "低电量提醒", "低电量提醒；漏餐", "缺粮，漏餐、缺粮", "低电量、未声明",
        "不适用", "未明确", "少粮", "没电", "电量低", "告警", "漏餐/缺粮", "缺粮、未明确",
    )]
    aliases = {"低电量提醒": "低电量", "漏餐提醒": "漏餐"}
    assert _declared_value_map({"rule": "enum", "params": params}, values) == aliases
    assert _declared_value_map({"rule": "multi", "params": params}, values) == {
        **aliases, "低电量提醒；漏餐": "漏餐、低电量", "缺粮，漏餐、缺粮": "漏餐、缺粮",
    }
    enum = {**params, "recheck": {"低电量": "缺粮", "漏餐提醒": "低电量"}}
    assert not _declared_value_map({"rule": "enum", "params": enum}, values)
    multi = {**params, "special": {"漏餐、低电量": "不适用", "缺粮，漏餐、缺粮": "未明确"}}
    assert _declared_value_map({"rule": "multi", "params": multi}, values) == aliases
    compound = {"values": ["红", "蓝", "蓝/红"], "aliases": {"紫": "蓝/红"}}
    assert not _declared_value_map({"rule": "multi", "params": compound}, [{"value": "紫"}])
    long_tail = [{"value": f"功能{i}", "count": 1} for i in range(20)]
    assert not _heuristic_suggestion({"name": "功能"}, long_tail)["needs_fix"]


def test_multi_attribute_dsh_chat_proposal_unique_diff_and_apply(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    base_state = ws.open()
    base_version = base_state["version"]

    def fake_runner(prompt, *, session_id=None, cwd=None, config_values=None):
        assert "材质" in prompt and "水箱容量" in prompt and "是否带过滤" in prompt
        return {
            "session_id": "session-multi-001",
            "usage": {"totalTokens": 320},
            "text": json.dumps(
                {
                    "reply": "已同时统一材质、水箱容量和是否带过滤三个属性。",
                    "value_maps": {
                        "材质": {"304不锈钢": "不锈钢", "ABS塑料": "塑料"},
                        "水箱容量": {"2.5 L": "2.5L", "2500ml": "2.5L", "3 L": "3L"},
                        "是否带过滤": {"": "未明确"},
                    },
                },
                ensure_ascii=False,
            ),
        }

    result = run_dsh_chat_turn(
        ws,
        "一次性标准化所有属性：材质归并，水箱容量统一L，空值改为未明确",
        expected_version=base_version,
        runner=fake_runner,
    )

    assert result["session_id"] == "session-multi-001"
    assert result["proposal"] is not None
    assert result["changed_cells"] == 6  # 2 材质 + 3 水箱容量 + 1 是否带过滤

    # Verify before/after unique value diffs for all 3 attributes
    diff_by_attr = {d["attribute"]: d for d in result["unique_value_diff"]}
    assert set(diff_by_attr.keys()) == {"材质", "水箱容量", "是否带过滤"}
    assert diff_by_attr["材质"]["before_distinct"] == 3
    assert diff_by_attr["材质"]["after_distinct"] == 2
    assert {u["value"]: u["count"] for u in diff_by_attr["材质"]["after_unique"]} == {"不锈钢": 2, "塑料": 1}
    assert {u["value"]: u["count"] for u in diff_by_attr["水箱容量"]["after_unique"]} == {"2.5L": 2, "3L": 1}
    assert {u["value"]: u["count"] for u in diff_by_attr["是否带过滤"]["after_unique"]} == {"是": 2, "未明确": 1}

    # Workspace is NOT mutated before apply
    assert ws.open()["version"] == base_version

    # Apply proposal through standard Workspace.apply()
    applied = ws.apply(result["proposal"]["id"], base_version)
    assert applied["version"] != base_version

    after_grid = get_grid_payload(ws)
    assert after_grid["rows"][0]["values"]["材质"] == "不锈钢"
    assert after_grid["rows"][1]["values"]["水箱容量"] == "2.5L"
    assert after_grid["rows"][2]["values"]["是否带过滤"] == "未明确"
    assert after_grid["chat"]["session_id"] == "session-multi-001"
    assert len(after_grid["chat"]["messages"]) == 2

    # Reset chat clears session & messages without touching table data
    reset_dsh_chat(ws)
    grid_after_reset = get_grid_payload(ws)
    assert grid_after_reset["chat"]["session_id"] == ""
    assert grid_after_reset["chat"]["messages"] == []
    assert grid_after_reset["rows"][0]["values"]["材质"] == "不锈钢"


def test_inline_cell_edit_and_background_chat_job(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    state = ws.open()
    rid = state["rows"][0]["id"]

    # Inline single-cell edit creates new undoable version
    edited = apply_cell_edit(ws, rid, "材质", "陶瓷", state["version"])
    assert edited["changed"] is True
    assert edited["version"] != state["version"]
    assert edited["unique_value_diff"][0]["attribute"] == "材质"

    # Background job wrapper works end-to-end
    def fake_runner(prompt, *, session_id=None, cwd=None, config_values=None):
        return {
            "session_id": "session-bg-1",
            "usage": {"totalTokens": 120},
            "text": json.dumps({"reply": "已修改", "value_maps": {"材质": {"ABS塑料": "塑料"}}}, ensure_ascii=False),
        }

    job_resp = start_dsh_chat(
        ws,
        {"expected_version": edited["version"], "message": "把ABS塑料改成塑料"},
        {},
        runner=fake_runner,
    )
    assert job_resp["ok"] is True
    jid = job_resp["job_id"]
    for _ in range(50):
        st = job_status(ws, jid)
        if st["status"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.05)
    assert st["status"] == "done"
    assert st["result"]["changed_cells"] == 1
    assert st["result"]["unique_value_diff"][0]["attribute"] == "材质"


def test_dsh_prompt_and_evidence_snapshot_include_rounds_text_and_images(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    step17 = ws.root / "17_属性标注"

    # Enrich input.json with bullets, specs, main image and gallery images (A+ should be excluded)
    inp = json.loads((step17 / "input.json").read_text(encoding="utf-8"))
    inp["rows"][0].update({
        "五点描述": "304 Stainless Steel Bowl, 2.5L capacity, ultra quiet pump",
        "详细参数": "Material: 304 Stainless Steel | Capacity: 2.5L",
        "主图": "https://m.media-amazon.com/images/I/main1.jpg",
        "图片链接": "https://m.media-amazon.com/images/I/main1.jpg, https://m.media-amazon.com/images/I/sub2.jpg",
        "A+图片链接": "https://m.media-amazon.com/images/S/aplus1.jpg;https://m.media-amazon.com/images/S/aplus2.jpg",
    })
    (step17 / "input.json").write_text(json.dumps(inp, ensure_ascii=False), encoding="utf-8")

    # Enrich 稳定性结果.json with round 1 & round 2 cells (with disagreement on row 1 材质)
    res = json.loads((step17 / "稳定性结果.json").read_text(encoding="utf-8"))
    res["used_runs"] = ["a1", "a2"]
    res["cells"] = {
        "1|attr.材质": {
            "mode": "",
            "agree": False,
            "values": [
                {"value": "304不锈钢", "by": ["a1"]},
                {"value": "不锈钢", "by": ["a2"]},
            ],
        },
    }
    # Recompute input hash in annotation_contract so workspace.open() stays valid
    from tools.attr_stability.spec_io import make_annotation_contract
    spec = json.loads(ws.spec_path.read_text(encoding="utf-8"))
    contract = make_annotation_contract(
        spec, inp["rows"], source_path=ws.root / "14_流量拆分/unused.xlsx", input_mode="snapshot"
    )
    contract["completed"] = True
    res["annotation_contract"] = contract
    (step17 / "稳定性结果.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")

    # Add round 3 conflict adjudication file
    a3_dir = step17 / "runs" / "a3_conflicts" / "batch_hash"
    a3_dir.mkdir(parents=True)
    (a3_dir / "000000.json").write_text(
        json.dumps(
            {
                "answers": {
                    "1": {
                        "材质": {
                            "value": "不锈钢",
                            "source": "五点描述",
                            "basis": "第3次仲裁确认：304 Stainless Steel Bowl",
                        }
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # Add vision supplement file
    (step17 / "视觉补充.json").write_text(
        json.dumps(
            {
                "cat": ws.cat,
                "filled": {"1|材质": "不锈钢"},
                "sources": {"1|材质": "图片视觉：主图可见金属拉丝不锈钢机身"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    state = ws.open()
    captured = {}

    def fake_runner(prompt, *, session_id=None, cwd=None, config_values=None):
        captured["prompt"] = prompt
        return {
            "session_id": "session-ev-1",
            "usage": {"totalTokens": 200},
            "text": json.dumps(
                {
                    "reply": "已结合第1/2/3次标注及图文证据将 B0001AAA01 材质统一为不锈钢。",
                    "cell_edits": [
                        {"asin": "B0001AAA01", "attribute": "材质", "value": "不锈钢", "reason": "第2/3次标注与图片一致"}
                    ],
                },
                ensure_ascii=False,
            ),
        }

    out = run_dsh_chat_turn(
        ws,
        "核查 B0001AAA01 的材质，结合步骤17三次标注和图文证据统一",
        expected_version=state["version"],
        runner=fake_runner,
    )
    assert out["changed_cells"] == 1

    # Verify prompt contains all attributes metadata (shape/suggestion), inline r1/r2/r3, text, image, vision & evidence_file
    prompt_txt = captured["prompt"]
    assert "dsh_context_evidence.json" in prompt_txt
    assert '"hint": "形态：单选；不锈钢/塑料/陶瓷"' in prompt_txt
    assert "single_enum" in prompt_txt
    assert "304 Stainless Steel Bowl" in prompt_txt
    assert "https://m.media-amazon.com/images/I/main1.jpg" in prompt_txt
    assert "图片视觉：主图可见金属拉丝不锈钢机身" in prompt_txt
    assert '"r1": "304不锈钢"' in prompt_txt
    assert '"r2": "不锈钢"' in prompt_txt
    assert '"r3": "不锈钢"' in prompt_txt

    # Verify on-disk read-only evidence snapshot has full structured fields
    ev_path = ws.store / "dsh_context_evidence.json"
    assert ev_path.is_file()
    ev = json.loads(ev_path.read_text(encoding="utf-8"))
    row1 = ev["rows"][0]
    assert row1["text"]["五点描述"].startswith("304 Stainless Steel Bowl")
    assert row1["images"]["main_image"] == "https://m.media-amazon.com/images/I/main1.jpg"
    assert row1["images"]["image_urls"] == [
        "https://m.media-amazon.com/images/I/main1.jpg",
        "https://m.media-amazon.com/images/I/sub2.jpg",
    ]
    assert "aplus_image_urls" not in row1["images"]
    mat = row1["attributes"]["材质"]
    assert mat["round1"] == "304不锈钢"
    assert mat["round2"] == "不锈钢"
    assert mat["round3"] == "不锈钢"
    assert mat["agree"] is False
    assert mat["vision_value"] == "不锈钢"
    assert "金属拉丝" in mat["vision_basis"]


def test_dsh_chat_multimodal_rejudge_uses_title_bullets_and_all_split_image_urls(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    step17 = ws.root / "17_属性标注"

    inp = json.loads((step17 / "input.json").read_text(encoding="utf-8"))
    inp["rows"][0].update({
        "五点描述": "Food grade 304 stainless steel bowl with 2.5L tank",
        "详细参数": "Material: 304 Stainless Steel",
        "图片链接": "https://m.media-amazon.com/images/I/img1.jpg, https://m.media-amazon.com/images/I/img2.jpg, https://m.media-amazon.com/images/I/img3.jpg",
    })
    (step17 / "input.json").write_text(json.dumps(inp, ensure_ascii=False), encoding="utf-8")

    res = json.loads((step17 / "稳定性结果.json").read_text(encoding="utf-8"))
    res["used_runs"] = ["a1", "a2"]
    res["cells"] = {
        "1|attr.材质": {
            "mode": "",
            "agree": False,
            "values": [
                {"value": "304不锈钢", "by": ["a1"]},
                {"value": "不锈钢", "by": ["a2"]},
            ],
        },
    }
    from tools.attr_stability.spec_io import make_annotation_contract
    spec = json.loads(ws.spec_path.read_text(encoding="utf-8"))
    contract = make_annotation_contract(
        spec, inp["rows"], source_path=ws.root / "14_流量拆分/unused.xlsx", input_mode="snapshot"
    )
    contract["completed"] = True
    res["annotation_contract"] = contract
    (step17 / "稳定性结果.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")

    state = ws.open()
    vision_calls = []

    class FakeVisionClient:
        def vision(self, prompt, image_urls, **kwargs):
            vision_calls.append({"prompt": prompt, "urls": list(image_urls), "kwargs": kwargs})
            return {
                "attributes": {
                    "材质": {
                        "value": "不锈钢",
                        "source": "标题+五点+图片",
                        "basis": "五点描述写明304 stainless steel，主图及附图2可见不锈钢机身",
                    }
                }
            }

    def fake_dsh(prompt, *, session_id=None, cwd=None, config_values=None):
        return {
            "session_id": "session-mm-1",
            "usage": {"totalTokens": 180},
            "text": json.dumps(
                {
                    "reply": "已对材质存在第1/2次分歧的商品触发标题+五点+图片链接多模态重判。",
                    "rejudge_requests": [
                        {
                            "attributes": ["材质"],
                            "scope": "disagreements",
                            "requirement": "结合标题、五点描述和全部图片链接重新判定材质并解决分歧",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
        }

    out = run_dsh_chat_turn(
        ws,
        "逐行核查材质有分歧的商品，结合标题、五点描述和图片重新判定",
        expected_version=state["version"],
        runner=fake_dsh,
        vision_client=FakeVisionClient(),
    )

    assert len(vision_calls) == 1
    call = vision_calls[0]
    assert call["urls"] == [
        "https://m.media-amazon.com/images/I/img1.jpg",
        "https://m.media-amazon.com/images/I/img2.jpg",
        "https://m.media-amazon.com/images/I/img3.jpg",
    ]
    assert call["kwargs"].get("max_images") is None
    assert "Stainless Cat Fountain 2.5L" in call["prompt"]
    assert "Food grade 304 stainless steel bowl" in call["prompt"]
    assert "第1次=304不锈钢 / 第2次=不锈钢" in call["prompt"]
    assert "形态：单选；不锈钢/塑料/陶瓷" in call["prompt"]
    assert "第3次=未记录" in call["prompt"]

    assert out["changed_cells"] == 1
    assert out["cell_preview"][0]["before"] == "304不锈钢"
    assert out["cell_preview"][0]["after"] == "不锈钢"
    assert out["unique_value_diff"][0]["attribute"] == "材质"
    assert out["unique_value_diff"][0]["before_distinct"] == 3
    assert out["unique_value_diff"][0]["after_distinct"] == 2

    applied = ws.apply(out["proposal"]["id"], state["version"])
    row1_cell = applied["rows"][0]["attributes"]["材质"]
    assert row1_cell["value"] == "不锈钢"
    assert row1_cell["source"] == "标题+五点+图片"
    assert "主图及附图2" in row1_cell["basis"]


def test_value_button_scopes_model_and_uses_original_votes_after_manual_edit(tmp_path, monkeypatch):
    from webui import step18_api

    ws = _make_workspace(tmp_path)
    path = ws.root / "17_属性标注" / "稳定性结果.json"
    raw = json.loads(path.read_text(encoding="utf8"))
    raw["used_runs"] = ["a1", "a2"]
    raw["cells"] = {
        "1|attr.材质": {"agree": False, "values": [
            {"by": ["a2", "a3_conflict"], "value": "钢"}, {"by": ["a1"], "value": "金属"}],
            "third_judgment": {"value": "钢", "basis": "Stainless"}},
        "2|attr.材质": {"agree": True, "values": [{"by": ["a1", "a2"], "value": "不锈钢"}]},
        "3|attr.材质": {"values": [{"by": ["a1"], "value": "未选商品的标注"}]},
        "1|attr.水箱容量": {"values": [{"by": ["a1"], "value": "未选属性的标注"}]},
    }
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf8")
    version = apply_cell_edit(ws, "1", "材质", "钢材", ws.open()["version"])["version"]
    prompts = []

    class FakeModel:
        def chat_json(self, prompt, **kwargs):
            prompts.append(prompt)
            return {"attributes": {"材质": {"value": "不锈钢", "source": "标题", "basis": "Stainless"},
                                   "水箱容量": "9L"}}

    monkeypatch.setattr(step18_api, "new_client", lambda config: FakeModel())
    req = {"message": "复核所选材质", "expected_version": version, "selected_attrs": ["材质"],
           "rejudge_values": ["钢材", "不锈钢"]}
    for bad in ([], ["钢材", "不存在的原值"]):
        with pytest.raises(ValueError):
            start_dsh_chat(ws, {**req, "rejudge_values": bad}, {})
    job = start_dsh_chat(ws, req, {}, runner=lambda *a, **k: pytest.fail("不应由 CLI 决定重判范围"))
    for _ in range(100):
        status = job_status(ws, job["job_id"])
        if status["status"] not in ("pending", "running"):
            break
        time.sleep(0.05)
    assert status["status"] == "done", status["message"]
    assert len(prompts) == 2
    first = next(p for p in prompts if "B0001AAA01" in p)
    second = next(p for p in prompts if "B0001AAA02" in p)
    assert "当前值：钢材" in first and "第1次=金属 / 第2次=钢 / 第3次=钢" in first
    assert "第1次=不锈钢 / 第2次=不锈钢 / 第3次=未记录" in second
    assert all("形态：单选；不锈钢/塑料/陶瓷" in p and "未选" not in p for p in prompts)
    assert {p["attribute"] for p in status["result"]["patches"] if p["type"] == "cell"} == {"材质"}
    change = status["result"]["cell_preview"][0]
    assert change["step17_rounds"] == "第1次=金属 / 第2次=钢 / 第3次=钢"
    assert change["rejudge_basis"] == "Stainless"
    assert ws.open()["version"] == version


def test_dsh_chat_rejudge_runs_as_separate_phase_from_value_maps(tmp_path: Path):
    """方案A：同轮同时勾选映射与重判时，既保留用户编辑的 value_maps，又执行非冲突行重判；
    仅勾选多属性重判（无 value_maps）时，批量先重判多个属性。"""
    ws = _make_workspace(tmp_path)
    state = ws.open()
    base = state["version"]
    vision_calls: list[str] = []

    class Vision:
        def vision(self, prompt, image_urls, **kwargs):
            vision_calls.append(prompt)
            return {"attributes": {"材质": {"value": "陶瓷", "source": "标题+五点+图片",
                                             "basis": "图片显示陶瓷"}}}

        def chat_json(self, prompt, **kwargs):
            return self.vision(prompt, [])

    def fake_dsh(prompt, *, session_id=None, cwd=None, config_values=None):
        return {
            "session_id": "session-mm-plan-a",
            "usage": {},
            "text": json.dumps({
                "mode": "apply",
                "reply": "同时收到映射与重判",
                "value_maps": {"水箱容量": {"2500ml": "2.5L"}},
                "rejudge_requests": [
                    {
                        "attributes": ["材质"], "scope": "explicit", "row_ids": ["1"],
                        "requirement": "结合图片重新判定材质",
                    },
                    {
                        "attributes": ["水箱容量"], "scope": "all",
                        "requirement": "核查水箱容量（已被 value_maps 映射的 2500ml 应自动跳过）",
                    },
                ],
            }, ensure_ascii=False),
        }

    out = run_dsh_chat_turn(
        ws, "执行已采纳建议", expected_version=base,
        runner=fake_dsh, vision_client=Vision(),
    )
    assert out["mode"] == "apply"
    # 既保留水箱容量的 value_maps，又包含第 1 行材质重判结果
    assert out["changed_cells"] == 2
    by_attr = {(c["row_id"], c["attribute"]): c["after"] for c in out["cell_preview"]}
    assert by_attr[("1", "材质")] == "陶瓷"
    assert by_attr[("2", "水箱容量")] == "2.5L"
    assert any(d["attribute"] == "水箱容量" for d in out["unique_value_diff"])
    applied = ws.apply(out["proposal"]["id"], base)
    assert applied["rows"][0]["attributes"]["材质"]["value"] == "陶瓷"
    assert applied["rows"][1]["attributes"]["水箱容量"]["value"] == "2.5L"


def test_dsh_chat_multi_attribute_rejudge_only_batch(tmp_path: Path):
    """方案A：不勾映射、跨多个属性勾选逐行多模态复核时，一次批量先重判多个属性。"""
    ws = _make_workspace(tmp_path)
    base = ws.open()["version"]

    class Vision:
        def vision(self, prompt, image_urls, **kwargs):
            return {"attributes": {
                "材质": {"value": "陶瓷", "source": "标题+五点+图片", "basis": "图见陶瓷"},
                "水箱容量": {"value": "3L", "source": "标题+五点+图片", "basis": "图见3L"},
            }}

        def chat_json(self, prompt, **kwargs):
            return self.vision(prompt, [])

    def fake_dsh(prompt, *, session_id=None, cwd=None, config_values=None):
        return {
            "session_id": "session-mm-multi",
            "usage": {},
            "text": json.dumps({
                "mode": "apply",
                "reply": "多属性先重判",
                "value_maps": {},
                "rejudge_requests": [
                    {"attributes": ["材质"], "scope": "explicit", "row_ids": ["1"], "requirement": "核查材质"},
                    {"attributes": ["水箱容量"], "scope": "explicit", "row_ids": ["1"], "requirement": "核查容量"},
                ],
            }, ensure_ascii=False),
        }

    out = run_dsh_chat_turn(
        ws, "执行多属性复核", expected_version=base,
        runner=fake_dsh, vision_client=Vision(),
    )
    assert out["mode"] == "apply"
    by_attr = {(c["row_id"], c["attribute"]): c["after"] for c in out["cell_preview"]}
    assert by_attr[("1", "材质")] == "陶瓷"
    assert by_attr[("1", "水箱容量")] == "3L"


def test_multimodal_rejudge_chunks_attributes_by_ten():
    """单行勾选超过 10 个属性时，按每组 10 个属性自动分片调用，防止输出撞 max_tokens 截断。"""
    from webui.step18_dsh_chat import _execute_multimodal_rejudge

    attr_names = [f"属性{i:02d}" for i in range(1, 26)]
    current = {
        "attributes": [{"name": a, "hint": f"{a}说明"} for a in attr_names],
    }
    evidence_bundle = {
        "rows": [{
            "row_id": "1",
            "asin": "B0TEST0001",
            "title": "Demo Product",
            "bullets": "Feature A",
            "images": {"image_urls": ["https://example.com/1.jpg"]},
            "attributes": {a: {"value": "旧值", "agree": False} for a in attr_names},
        }],
    }
    call_sizes: list[int] = []
    seen_max_tokens: list[int] = []

    class ChunkVision:
        def vision(self, prompt, image_urls, **kwargs):
            seen_max_tokens.append(kwargs.get("max_tokens", 0))
            matched = [a for a in attr_names if f"「{a}」" in prompt or f"- {a}" in prompt or f'"{a}"' in prompt]
            call_sizes.append(len(matched))
            return {
                "attributes": {
                    a: {"value": f"新值_{a}", "source": "标题+五点+图片", "basis": f"{a}核查通过"}
                    for a in matched
                }
            }

        def chat_json(self, prompt, **kwargs):
            return self.vision(prompt, [], **kwargs)

    edits, warnings = _execute_multimodal_rejudge(
        current,
        [{"attributes": attr_names, "scope": "explicit", "row_ids": ["1"], "requirement": "全量核查"}],
        evidence_bundle=evidence_bundle,
        config_values={},
        vision_client=ChunkVision(),
    )
    assert warnings == []
    # 25 个属性按 10 + 10 + 5 自动分成 3 次调用，每次 max_tokens=4000，25 项全部无截断返回
    assert call_sizes == [10, 10, 5]
    assert seen_max_tokens == [4000, 4000, 4000]
    assert len(edits) == 25
    assert {e["attribute"] for e in edits} == set(attr_names)


def test_dsh_chat_rejudge_cannot_override_explicit_value_map(tmp_path: Path):
    """防线：即使有人绕过分流把重判与 value_maps 拼在一起，重判也不得覆盖映射目标。"""
    ws = _make_workspace(tmp_path)
    state = ws.open()
    parsed = {
        "mode": "apply",
        "reply": "冲突测试",
        "value_maps": {"材质": {"304不锈钢": "不锈钢"}},
        "cell_edits": [{
            "row_id": "1", "attribute": "材质", "value": "陶瓷",
            "source": "标题+五点+图片", "reason": "重判", "_origin": "multimodal_rejudge",
        }],
    }
    out = compile_dsh_proposal(ws, state, "冲突测试", parsed)
    assert out["proposal"] is not None
    after = next(r for r in ws.apply(out["proposal"]["id"], state["version"])["rows"]
                 if r["id"] == "1")
    assert after["attributes"]["材质"]["value"] == "不锈钢"
    assert any("保留映射目标" in w.get("reason", "") for w in out["warnings"])


def test_pending_proposal_survives_refresh_and_clears_on_apply_or_discard(tmp_path: Path):
    from webui.step18_dsh_chat import discard_dsh_pending

    ws = _make_workspace(tmp_path)
    state = ws.open()

    def fake_dsh(prompt, *, session_id=None, cwd=None, config_values=None):
        return {
            "session_id": "session-persist-1",
            "usage": {"totalTokens": 100},
            "text": json.dumps(
                {"reply": "已统一材质", "value_maps": {"材质": {"304不锈钢": "不锈钢"}}},
                ensure_ascii=False,
            ),
        }

    out = run_dsh_chat_turn(ws, "把304不锈钢改成不锈钢", expected_version=state["version"], runner=fake_dsh)
    pid = out["proposal"]["id"]

    # Simulate page refresh: build_grid_payload restores pending_proposal
    refreshed = build_grid_payload(ws)
    assert refreshed["chat"]["pending_proposal"] is not None
    assert refreshed["chat"]["pending_proposal"]["id"] == pid
    assert refreshed["chat"]["pending_proposal"]["changed_cells"] == 1
    assert refreshed["chat"]["messages"][-1]["applied"] is False

    # Discard clears pending_proposal without losing messages
    discard_dsh_pending(ws)
    after_discard = build_grid_payload(ws)
    assert after_discard["chat"]["pending_proposal"] is None
    assert len(after_discard["chat"]["messages"]) == 2

    # Second turn + apply clears pending_proposal and marks applied=True
    out2 = run_dsh_chat_turn(ws, "再改一次", expected_version=state["version"], runner=fake_dsh)
    pid2 = out2["proposal"]["id"]
    ws.apply(pid2, state["version"])
    after_apply = build_grid_payload(ws)
    assert after_apply["chat"]["pending_proposal"] is None
    assert after_apply["chat"]["messages"][-1]["applied"] is True


def test_concurrent_dsh_chat_blocked_and_reset_prevents_resurrection(tmp_path: Path):
    import threading

    ws = _make_workspace(tmp_path)
    state = ws.open()
    entered = threading.Event()
    release = threading.Event()

    def slow_runner(prompt, *, session_id=None, cwd=None, config_values=None):
        entered.set()
        release.wait(timeout=5)
        return {
            "session_id": "session-old-999",
            "usage": {"totalTokens": 90},
            "text": json.dumps(
                {"reply": "慢任务完成", "value_maps": {"材质": {"304不锈钢": "不锈钢"}}},
                ensure_ascii=False,
            ),
        }

    r1 = start_dsh_chat(ws, {"expected_version": state["version"], "message": "慢任务"}, {}, runner=slow_runner)
    assert entered.wait(timeout=3)
    # O3: 新任务运行期间 grid 不应返回旧 pending_proposal
    assert build_grid_payload(ws)["chat"]["pending_proposal"] is None

    # Concurrent second dsh-chat on same workspace must be rejected
    with pytest.raises(ValueError, match="已有 DeepSeek CLI 对话任务正在处理"):
        start_dsh_chat(ws, {"expected_version": state["version"], "message": "并发任务"}, {}, runner=slow_runner)

    # Reset while slow task is running must prevent old session/messages from resurrecting AND avoid orphan proposal (O2)
    proposals_dir = ws.store / "proposals"
    proposals_before = len(list(proposals_dir.glob("P*.json"))) if proposals_dir.is_dir() else 0
    reset_res = reset_dsh_chat(ws)
    assert reset_res["generation"] == 1
    release.set()

    jid = r1["job_id"]
    for _ in range(60):
        st = job_status(ws, jid)
        if st["status"] in ("done", "failed", "cancelled"):
            break
        time.sleep(0.05)

    assert st["status"] == "cancelled"
    proposals_after = len(list(proposals_dir.glob("P*.json"))) if proposals_dir.is_dir() else 0
    assert proposals_after == proposals_before
    grid_after = build_grid_payload(ws)
    assert grid_after["chat"]["session_id"] == ""
    assert grid_after["chat"]["messages"] == []
    assert grid_after["chat"]["pending_proposal"] is None


def test_step18_dynamic_text_limits_and_highlights_in_prompts():
    """步骤 18 上下文与步骤 16 同步：动态最大长度 + 200，完整包含标题/亮点/五点/详细参数不截断。"""
    from webui.step18_dsh_chat import _build_multimodal_rejudge_prompt, _compute_dynamic_text_limits

    long_bullets = "B" * 2600 + "湿粮最长保鲜48小时"
    ev_rows = [
        {
            "row_id": "2",
            "asin": "B0TEST0001",
            "text": {
                "标题": "T" * 190,
                "亮点": "核心亮点-半导体制冷",
                "五点描述": long_bullets,
                "详细参数": "S" * 950 + "|厚度:12mm",
            },
            "images": {"image_urls": ["https://img.example/1.jpg"]},
            "attributes": {"保鲜时长": {"value": "未明确", "round1": "未明确", "round2": "48小时"}},
        }
    ]
    limits = _compute_dynamic_text_limits(ev_rows, pad=200)
    assert limits["title"] == 390
    assert limits["highlights"] == len("核心亮点-半导体制冷") + 200
    assert limits["bullets"] == len(long_bullets) + 200
    assert limits["specs"] == len("S" * 950 + "|厚度:12mm") + 200

    prompt = _build_multimodal_rejudge_prompt(
        ev_rows[0],
        [{"name": "保鲜时长", "shape": "数值", "unit": "小时", "hint": "按原文"}],
        "核查保鲜时长",
        1,
        text_limits=limits,
    )
    assert "亮点：核心亮点-半导体制冷" in prompt
    assert "湿粮最长保鲜48小时" in prompt
    assert "厚度:12mm" in prompt


def test_dsh_chat_advice_then_confirm_apply_and_prompt_contract(tmp_path: Path):
    """步骤18两阶段：先 advise 只给建议不改表；回复「按上面执行」才 apply 生成预览。"""
    ws = _make_workspace(tmp_path)
    state = ws.open()
    base_version = state["version"]
    prompts: list[str] = []
    sessions: list[str | None] = []

    def fake_runner(prompt, *, session_id=None, cwd=None, config_values=None):
        prompts.append(prompt)
        sessions.append(session_id)
        if len(prompts) == 1:
            # 即使模型在 advise 轮误带 value_maps，后端也必须拦截且不生成 proposal
            return {
                "session_id": "session-advice-001",
                "usage": {"totalTokens": 100},
                "text": json.dumps(
                    {
                        "mode": "advise",
                        "reply": "建议：材质统一为不锈钢/塑料；水箱容量统一为 L；是否带过滤空值填未明确。确认后回复「按上面执行」。",
                        "value_maps": {"材质": {"304不锈钢": "不锈钢"}},
                    },
                    ensure_ascii=False,
                ),
            }
        return {
            "session_id": "session-advice-001",
            "usage": {"totalTokens": 120},
            "text": json.dumps(
                {
                    "mode": "apply",
                    "reply": "已按建议执行：材质统一为不锈钢/塑料。",
                    "value_maps": {"材质": {"304不锈钢": "不锈钢", "ABS塑料": "塑料"}},
                },
                ensure_ascii=False,
            ),
        }

    advice = run_dsh_chat_turn(
        ws,
        "先帮我看看哪些属性/取值需要标准化，给一轮建议，不要改表",
        expected_version=base_version,
        runner=fake_runner,
    )
    assert advice["mode"] == "advise"
    assert advice["proposal"] is None
    assert advice["changed_cells"] == 0
    assert advice["changed_rows"] == 0
    assert advice["reply"].startswith("建议：")
    assert advice["session_id"] == "session-advice-001"
    assert advice["messages"][-1]["mode"] == "advise"
    assert "mode" in prompts[0] and "advise" in prompts[0] and "apply" in prompts[0]
    assert sessions[0] is None
    assert ws.open()["version"] == base_version
    assert load_dsh_chat_state(ws)["pending_proposal_id"] == ""
    assert len(load_dsh_chat_state(ws)["messages"]) == 2

    apply_res = run_dsh_chat_turn(
        ws,
        "按上面执行",
        expected_version=base_version,
        runner=fake_runner,
    )
    assert apply_res["mode"] == "apply"
    assert apply_res["proposal"] is not None
    assert apply_res["changed_cells"] == 2
    assert apply_res["session_id"] == "session-advice-001"
    assert sessions[1] == "session-advice-001"
    assert apply_res["messages"][-1]["mode"] == "apply"
    assert len(apply_res["messages"]) == 4
    # apply 轮也只生成预览，真正落盘必须经过 Workspace.apply
    assert ws.open()["version"] == base_version
    applied = ws.apply(apply_res["proposal"]["id"], base_version)
    assert applied["version"] != base_version
    assert get_grid_payload(ws)["rows"][0]["values"]["材质"] == "不锈钢"


def test_dsh_chat_advice_suggestions_normalized_one_per_attribute(tmp_path: Path):
    """advise 轮 suggestions 按属性归一化：一个属性一条、可编辑文本/值映射随消息落盘，不生成 proposal。"""
    ws = _make_workspace(tmp_path)
    state = ws.open()
    prompts: list[str] = []

    def fake_runner(prompt, *, session_id=None, cwd=None, config_values=None):
        prompts.append(prompt)
        return {
            "session_id": "session-sug-1",
            "usage": {"totalTokens": 90},
            "text": json.dumps(
                {
                    "mode": "advise",
                    "reply": "共 2 个属性需要标准化。",
                    "suggestions": [
                        {
                            "attribute": "材质",
                            "text": "304 应归并为不锈钢",
                            "value_maps": {"304不锈钢": "不锈钢"},
                            "cell_edits": [
                                {"asin": "b0001aaa01", "attribute": "材质", "value": "不锈钢", "reason": "304"}
                            ],
                        },
                        {
                            "attribute": "材质",
                            "text": "ABS 应归并为塑料",
                            "value_maps": {"ABS塑料": "塑料"},
                        },
                        {
                            "attribute": "水箱容量",
                            "issue": "单位不统一",
                            "mappings": {"2500ml": "2.5L", "2.5 L": "2.5L"},
                        },
                        {
                            "attribute": "不存在的属性",
                            "text": "应被忽略",
                            "value_maps": {"a": "b"},
                        },
                    ],
                    # 即使误带顶层修改字段，advise 轮也不得生成预览/改版本
                    "value_maps": {"材质": {"陶瓷": "陶瓷"}},
                },
                ensure_ascii=False,
            ),
        }

    res = run_dsh_chat_turn(ws, "先给一轮结构化建议，不改表", expected_version=state["version"], runner=fake_runner)
    assert res["mode"] == "advise"
    assert res["proposal"] is None
    assert res["changed_cells"] == 0
    assert ws.open()["version"] == state["version"]
    sugs = res["suggestions"]
    assert [s["attribute"] for s in sugs] == ["材质", "水箱容量"]
    mat = sugs[0]
    assert "304 应归并为不锈钢" in mat["text"] and "ABS 应归并为塑料" in mat["text"]
    assert mat["value_maps"] == {"304不锈钢": "不锈钢", "ABS塑料": "塑料"}
    assert mat["cell_edits"][0]["asin"] == "B0001AAA01"
    assert mat["cell_edits"][0]["value"] == "不锈钢"
    cap = sugs[1]
    assert cap["text"] == "单位不统一"
    assert cap["value_maps"] == {"2500ml": "2.5L", "2.5 L": "2.5L"}
    saved = load_dsh_chat_state(ws)
    assert saved["messages"][-1]["suggestions"] == sugs
    assert saved["pending_proposal_id"] == ""
    assert "suggestions" in prompts[0] and "一个属性一条" in prompts[0]


def test_dsh_chat_accepts_large_adopted_suggestions_message(tmp_path: Path):
    """批量采纳多个属性建议时，超过旧 12000 字上限的结构化指令仍应被接受。"""
    ws = _make_workspace(tmp_path)
    state = ws.open()

    def fake_runner(prompt, *, session_id=None, cwd=None, config_values=None):
        assert len(prompt) > 15000
        return {
            "session_id": "session-large-adopt",
            "usage": {"totalTokens": 50},
            "text": json.dumps(
                {"mode": "apply", "reply": "已按采纳建议生成预览。", "value_maps": {"材质": {"304不锈钢": "不锈钢", "ABS塑料": "塑料"}}},
                ensure_ascii=False,
            ),
        }

    huge = "用户明确要求采纳以下建议（mode 必须为 apply）：\n" + ("【建议】材质：旧值→新值\n" * 1200)
    assert len(huge) > 12000
    res = run_dsh_chat_turn(ws, huge, expected_version=state["version"], runner=fake_runner)
    assert res["mode"] == "apply"
    assert res["proposal"] is not None
    assert res["changed_cells"] == 2


def test_dsh_prompt_lists_every_unique_value_without_truncation():
    """每个属性必须把全部唯一值交给模型，不得再只给前 40 个。"""
    values = [f"取值{i:02d}" for i in range(85)]
    rows = [
        {"id": str(i + 1), "attributes": {"材质": {"value": v}}}
        for i, v in enumerate(values)
    ]
    # 低频值同样必须完整出现（旧逻辑按频次截断到 40 个）。
    rows.append({"id": "86", "attributes": {"材质": {"value": "取值00"}}})
    state = {
        "attributes": [
            {"name": "材质", "shape": "single_enum", "rule": "enum", "unit": "", "hint": ""},
        ],
        "rows": rows,
    }
    prompt = _build_dsh_prompt(state, "先给建议", is_followup=False)
    context_json = prompt.split("【当前步骤18全量属性状态与证据摘要】\n", 1)[1].split(
        "\n\n【用户指令】", 1
    )[0]
    context = json.loads(context_json)
    attr = context["attributes"][0]

    assert attr["unique_count"] == 85
    assert attr["values_complete"] is True
    assert "truncated" not in attr
    assert len(attr["values"]) == 85
    assert {item.rsplit("×", 1)[0] for item in attr["values"]} == set(values)
    assert "取值00×2" in attr["values"]
    assert "全量唯一值覆盖（强制）" in prompt


def test_dsh_chat_adopt_marks_persist_on_suggestions(tmp_path: Path):
    """采纳后持久化 suggestions[].adopted=True 与编辑文本/值映射，未采纳建议保持未标记。"""
    ws = _make_workspace(tmp_path)
    state = ws.open()
    base = state["version"]
    calls = {"n": 0}

    def fake_runner(prompt, *, session_id=None, cwd=None, config_values=None):
        calls["n"] += 1
        if calls["n"] == 1:
            payload = {
                "mode": "advise",
                "reply": "建议如下",
                "suggestions": [
                    {"attribute": "材质", "text": "原建议", "value_maps": {"304不锈钢": "不锈钢"}},
                    {"attribute": "水箱容量", "text": "容量建议", "value_maps": {"2500ml": "2.5L"}},
                ],
            }
        else:
            payload = {
                "mode": "apply",
                "reply": "已按采纳建议生成预览",
                "value_maps": {"材质": {"304不锈钢": "不锈钢"}},
            }
        return {"session_id": "s18-mark", "text": json.dumps(payload, ensure_ascii=False), "usage": {}}

    r1 = run_dsh_chat_turn(ws, "先给建议", expected_version=base, runner=fake_runner)
    assert r1["suggestions"][0].get("adopted") is not True
    assert len(r1["suggestions"]) == 2
    r2 = run_dsh_chat_turn(
        ws, "采纳材质建议", expected_version=base, runner=fake_runner,
        adopt_marks=[{
            "turn": 1, "suggestion": 0, "text": "用户编辑后的材质建议",
            "value_maps": {"304不锈钢": "不锈钢"},
        }],
    )
    assert r2["proposal"] is not None
    advice = r2["messages"][1]["suggestions"]
    assert advice[0]["adopted"] is True and advice[0]["adopted_at"]
    assert advice[0]["text"] == "用户编辑后的材质建议"
    assert advice[1].get("adopted") is not True
    saved = load_dsh_chat_state(ws)
    assert saved["messages"][1]["suggestions"][0]["adopted"] is True
    assert saved["messages"][1]["suggestions"][1].get("adopted") is not True


def test_dsh_chat_rejudge_round_persists_adopted_mark(tmp_path: Path):
    """只重判轮不套用映射，但用户已勾选采纳的建议不能重新显示成「未采纳」。"""
    ws = _make_workspace(tmp_path)
    state = ws.open()
    base = state["version"]
    calls = {"n": 0}

    class Vision:
        def vision(self, prompt, image_urls, **kwargs):
            return {"attributes": {"材质": {"value": "陶瓷", "source": "标题+五点+图片",
                                             "basis": "图片显示陶瓷"}}}

        def chat_json(self, prompt, **kwargs):
            return self.vision(prompt, [])

    def fake_dsh(prompt, *, session_id=None, cwd=None, config_values=None):
        calls["n"] += 1
        if calls["n"] == 1:
            payload = {
                "mode": "advise",
                "reply": "建议先重判材质",
                "suggestions": [{
                    "attribute": "材质",
                    "text": "原材质建议",
                    "value_maps": {"304不锈钢": "陶瓷"},
                    "rejudge_requests": [{"attributes": ["材质"], "scope": "explicit",
                                          "row_ids": ["1"], "requirement": "图片重判材质"}],
                }],
            }
        else:
            payload = {
                "mode": "apply",
                "reply": "收到仅复核请求",
                "value_maps": {},
                "rejudge_requests": [{"attributes": ["材质"], "scope": "explicit",
                                      "row_ids": ["1"], "requirement": "图片重判材质"}],
            }
        return {"session_id": "s18-rejudge-mark", "text": json.dumps(payload, ensure_ascii=False), "usage": {}}

    r1 = run_dsh_chat_turn(ws, "先给建议", expected_version=base, runner=fake_dsh, vision_client=Vision())
    assert r1["suggestions"][0].get("adopted") is not True
    r2 = run_dsh_chat_turn(
        ws, "采纳材质建议", expected_version=base, runner=fake_dsh,
        vision_client=Vision(),
        adopt_marks=[{
            "turn": 1, "suggestion": 0, "text": "用户编辑后的材质建议",
            "value_maps": {"304不锈钢": "陶瓷"},
            "rejudge_requests": [{"attributes": ["材质"], "scope": "explicit",
                                  "row_ids": ["1"], "requirement": "图片重判材质"}],
        }],
    )
    assert r2["proposal"] is not None
    assert not any(d["attribute"] == "水箱容量" for d in r2["unique_value_diff"])
    sn = r2["messages"][1]["suggestions"][0]
    assert sn["adopted"] is True and sn["adopted_at"]
    assert sn["adoption_stage"] == "rejudge_only"
    assert sn["text"] == "用户编辑后的材质建议"
    saved = load_dsh_chat_state(ws)
    assert saved["messages"][1]["suggestions"][0]["adopted"] is True
    assert saved["messages"][1]["suggestions"][0]["adoption_stage"] == "rejudge_only"


def test_step18_atom_maps_deterministic_format_and_baseline_diff(tmp_path: Path):
    """验证原子词展开、确定性格式/防跨概念换算、以及 build_grid_payload 的改动前后唯一值对比。"""
    from webui.step18_dsh_chat import (
        _deterministic_format_map,
        _expand_atom_maps,
        _extract_atomic_tokens,
    )

    # 1) 复合多选原子词拆分与确定性展开
    uvals = [
        {"value": "防滑橡胶脚垫、防倾倒宽底座", "count": 5},
        {"value": "防滑垫、防夹保护", "count": 3},
        {"value": "未明确", "count": 10},
    ]
    atoms = _extract_atomic_tokens(uvals)
    assert any(a["token"] == "防滑橡胶脚垫" and a["count"] == 5 for a in atoms)
    expanded = _expand_atom_maps(
        uvals,
        {"防滑橡胶脚垫": "防滑底座", "防滑垫": "防滑底座", "防倾倒宽底座": "防倾倒设计", "防夹保护": "防夹感应"},
    )
    assert expanded == {
        "防滑橡胶脚垫、防倾倒宽底座": "防滑底座、防倾倒设计",
        "防滑垫、防夹保护": "防滑底座、防夹感应",
    }

    # 2) 商品尺寸确定性格式化（跳过残缺/1x1x1）+ 保鲜时长跳过储粮可喂天数噪声
    size_map = _deterministic_format_map(
        {"name": "商品尺寸", "rule": "open", "unit": ""},
        [
            {"value": "10×8×12 Inch", "count": 2},
            {"value": "1x1x1 inches", "count": 1},
            {"value": "缺 x 8 x 12 inches", "count": 1},
        ],
    )
    assert size_map == {"10×8×12 Inch": "10 x 8 x 12 inches"}

    fresh_map = _deterministic_format_map(
        {"name": "保鲜时长", "rule": "numeric", "unit": "小时"},
        [
            {"value": "48H", "count": 2},
            {"value": "猫32天、狗11天", "count": 2},
            {"value": "最长14天（单猫）", "count": 1},
        ],
    )
    assert "猫32天、狗11天" not in fresh_map
    assert "最长14天（单猫）" not in fresh_map

    # 3) build_grid_payload 返回改动前后唯一值对比（baseline vs current）
    ws = _make_workspace(tmp_path)
    base_state = ws.open()
    g0 = get_grid_payload(ws)
    assert g0["suggestions"]["材质"]["changed_from_baseline"] is False
    assert g0["suggestions"]["材质"]["baseline_unique_count"] == g0["suggestions"]["材质"]["unique_count"]

    r = run_dsh_chat_turn(
        ws,
        "将材质归并",
        expected_version=base_state["version"],
        runner=lambda prompt, **kw: {
            "session_id": "s-atom",
            "usage": {},
            "text": json.dumps(
                {"mode": "apply", "reply": "已按原子词归并", "atom_maps": {"材质": {"304不锈钢": "不锈钢", "ABS塑料": "塑料"}}},
                ensure_ascii=False,
            ),
        },
    )
    assert r["proposal"] is not None
    assert r["changed_cells"] == 2
    ws.apply(r["proposal"]["id"], base_state["version"])
    g1 = get_grid_payload(ws)
    assert g1["suggestions"]["材质"]["changed_from_baseline"] is True
    assert g1["suggestions"]["材质"]["baseline_unique_count"] > g1["suggestions"]["材质"]["unique_count"]


def test_step18_rejudge_retries_transient_network_errors_and_preserves_other_chunks(monkeypatch):
    """多模态复核遇到瞬时网络超时/连接异常应退避重试2次；非瞬时鉴权错误不重试；单个分片彻底失败不影响其他分片。"""
    import webui.step18_dsh_chat as mod

    sleeps: list[float] = []
    monkeypatch.setattr(mod.time, "sleep", lambda s: sleeps.append(s))

    # 1) 前两次超时、第三次成功
    attempts = {"n": 0}

    class FlakyClient:
        def vision(self, prompt, urls, **kw):
            attempts["n"] += 1
            if attempts["n"] <= 2:
                raise TimeoutError("ReadTimeout: remote server timed out")
            return {"attributes": {"材质": {"value": "不锈钢", "source": "图片", "basis": "实拍可见"}}}

    out = mod._call_vision_with_fallback(FlakyClient(), "prompt", ["https://img.example/1.jpg"])
    assert attempts["n"] == 3
    assert sleeps == [2.0, 5.0]
    assert out["attributes"]["材质"]["value"] == "不锈钢"

    # 2) 401 鉴权错误不重试
    sleeps.clear()
    auth_calls = {"n": 0}

    class AuthFailClient:
        def vision(self, prompt, urls, **kw):
            auth_calls["n"] += 1
            raise RuntimeError("HTTP 401 Unauthorized: invalid_api_key")

    with pytest.raises(RuntimeError, match="401"):
        mod._call_vision_with_fallback(AuthFailClient(), "prompt", ["https://img.example/1.jpg"])
    assert auth_calls["n"] == 1
    assert sleeps == []

    # 3) 多分片场景：第1片成功，第2片耗尽重试失败，第1片结果仍保留且产生 warning
    monkeypatch.setattr(mod, "_REJUDGE_NET_RETRY_DELAYS", (0.0, 0.0))
    attrs = [f"属性{i:02d}" for i in range(1, 13)]
    current = {"attributes": [{"name": a, "hint": ""} for a in attrs]}
    evidence_bundle = {
        "rows": [
            {
                "row_id": "1",
                "asin": "B0RETRY001",
                "title": "Test",
                "bullets": "Test bullets",
                "images": {"image_urls": ["https://img.example/1.jpg"]},
                "attributes": {a: {"value": "未明确"} for a in attrs},
            }
        ]
    }
    chunk_calls = {"n": 0}

    class PartialFailClient:
        def vision(self, prompt, urls, **kw):
            chunk_calls["n"] += 1
            if "- 属性11" in prompt:
                raise ConnectionError("Connection reset by peer")
            return {"attributes": {"属性01": {"value": "已核对", "source": "图片", "basis": "ok"}}}

    edits, warnings = mod._execute_multimodal_rejudge(
        current,
        [{"attributes": attrs, "scope": "all", "requirement": "全量核对"}],
        evidence_bundle=evidence_bundle,
        config_values={},
        vision_client=PartialFailClient(),
    )
    # 第1片调用1次成功，第2片调用1+2=3次后失败
    assert chunk_calls["n"] == 4
    assert len(edits) == 1 and edits[0]["attribute"] == "属性01" and edits[0]["value"] == "已核对"
    assert any("调用失败" in w.get("reason", "") for w in warnings)


def test_step17_vision_prompt_hints_and_step18_advise_batch_coverage():
    """验证步骤17视觉提示词注入完整hint，以及步骤18先给建议的分批拆分与唯一值覆盖统计。"""
    from tools.attr_stability.gapfill import build_vision_prompt
    import webui.step18_dsh_chat as mod

    vp = build_vision_prompt(
        {"xl_row": 2, "标题": "Countertop Ice Maker"},
        ["取冰方式"],
        n_images=5,
        hints_by_attr={"取冰方式": "形态：多选；翻盖取冰→顶部开盖取冰；冰铲/冰篮→需手动取冰"},
        values_by_attr={"取冰方式": ["顶部开盖取冰", "冰篮取冰", "需手动取冰"]},
    )
    assert "完整填写说明与判定边界" in vp
    assert "翻盖取冰→顶部开盖取冰" in vp

    attrs = [{"name": f"属性{i:02d}"} for i in range(1, 24)]
    uvals = {a["name"]: [{"value": f"v{j}", "count": 1} for j in range(1, 6)] for a in attrs}
    batches = mod._partition_advise_attr_batches(attrs, uvals, max_attrs=10, max_unique=180)
    assert [len(b) for b in batches] == [10, 10, 3]

    sugs = [{"attribute": "属性01", "text": "归并", "value_maps": {"v1": "v2", "v3": "v2"}}]
    mod._attach_suggestion_coverage(sugs, uvals)
    cov = sugs[0]["coverage"]
    # v1, v3 in froms; v2 in target -> 3 covered; v4, v5 uncovered
    assert cov["covered"] == 3 and cov["total"] == 5 and cov["uncovered_count"] == 2
    assert set(cov["uncovered_sample"]) == {"v4", "v5"}


def test_step18_rename_attribute_preserves_order_values_and_supports_rollback(tmp_path: Path):
    """步骤18重命名属性：保持列顺序、保留所有行取值与定义、拦截重名，且支持回滚恢复。"""
    ws = _make_workspace(tmp_path)
    base = ws.open()
    orig_order = [a["name"] for a in base["attributes"]]
    orig_vals = [r["attributes"]["材质"]["value"] for r in base["rows"]]

    # 重名拦截
    with pytest.raises(ValueError, match="已存在"):
        ws.rename_attribute("材质", "水箱容量", base["version"])

    # 正常重命名
    renamed = ws.rename_attribute("材质", "主体材质", base["version"])
    assert [a["name"] for a in renamed["attributes"]] == ["主体材质" if x == "材质" else x for x in orig_order]
    assert [r["attributes"]["主体材质"]["value"] for r in renamed["rows"]] == orig_vals
    assert all("材质" not in r["attributes"] for r in renamed["rows"])
    assert any(d.get("name") == "主体材质" for d in renamed["definitions"]["attributes"])

    # 回滚/撤销恢复原属性名（验证 attribute patch 可逆）
    undo_prop = ws.restore_proposal(renamed["version"], selective=True, expected=renamed["version"])
    rolled = ws.apply(undo_prop["id"], renamed["version"])
    assert [a["name"] for a in rolled["attributes"]] == orig_order
    assert [r["attributes"]["材质"]["value"] for r in rolled["rows"]] == orig_vals


def test_dsh_cli_timeout_resolution_defaults_and_overrides(monkeypatch):
    monkeypatch.delenv("DSH_CLI_TIMEOUT", raising=False)
    assert DEFAULT_DSH_CLI_TIMEOUT == 600.0
    assert _resolve_dsh_timeout() == 600.0
    assert _resolve_dsh_timeout(config_values={"DSH_CLI_TIMEOUT": 120}) == 120.0
    monkeypatch.setenv("DSH_CLI_TIMEOUT", "300")
    assert _resolve_dsh_timeout(config_values={}) == 300.0
    assert _resolve_dsh_timeout(timeout=90, config_values={"DSH_CLI_TIMEOUT": 120}) == 90.0
    assert _resolve_dsh_timeout(timeout=1) == 30.0
    assert _resolve_dsh_timeout(timeout=99999) == 3600.0
    assert _resolve_dsh_timeout(timeout="bad") == 600.0


def test_invoke_dsh_timeout_kills_process_tree_and_reports_chinese_error(monkeypatch):
    import os
    import subprocess
    from types import SimpleNamespace

    mod = __import__("webui.step18_dsh_chat", fromlist=["invoke_dsh"])
    monkeypatch.setattr(mod, "find_dsh_executable", lambda *a, **k: "dsh.cmd")

    class FakeProc:
        pid = 43210
        returncode = None

        def __init__(self):
            self.communicate_calls = 0
            self.killed = False

        def communicate(self, input=None, timeout=None):
            self.communicate_calls += 1
            if self.communicate_calls == 1:
                raise subprocess.TimeoutExpired("dsh.cmd", timeout, output="partial-out", stderr="partial-err")
            return ("partial-out", "partial-err")

        def kill(self):
            self.killed = True

    fake_proc = FakeProc()
    calls = {}

    def fake_popen(cmd, **kwargs):
        calls["cmd"] = cmd
        calls["kwargs"] = kwargs
        return fake_proc

    def fake_run(cmd, **kwargs):
        calls["kill_cmd"] = cmd
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError) as exc_info:
        invoke_dsh("hello", timeout=45, cwd=".")
    msg = str(exc_info.value)
    assert "DeepSeek CLI 执行超时（45秒）" in msg
    assert "已终止本次调用进程" in msg
    assert "新建会话" in msg and "DSH_CLI_TIMEOUT" in msg
    assert "输出尾部" in msg and "partial-err" in msg
    assert "Command '" not in msg and "timed out after" not in msg
    assert fake_proc.communicate_calls == 2
    if os.name == "nt":
        assert calls["kill_cmd"][:2] == ["taskkill", "/PID"]
        assert calls["kill_cmd"][-2:] == ["/T", "/F"]
    else:
        assert fake_proc.killed or calls.get("kill_cmd")


def test_invoke_dsh_uses_config_timeout_and_parses_ndjson(monkeypatch):
    mod = __import__("webui.step18_dsh_chat", fromlist=["invoke_dsh"])
    monkeypatch.setattr(mod, "find_dsh_executable", lambda *a, **k: "dsh.cmd")
    monkeypatch.delenv("DSH_CLI_TIMEOUT", raising=False)
    captured = {}
    ndjson = (
        '{"type":"session","sessionId":"session-ok"}\n'
        '{"type":"final","sessionId":"session-ok","reason":{"kind":"completed"},"text":"ok"}\n'
    )

    class OkProc:
        pid = 1
        returncode = 0

        def communicate(self, input=None, timeout=None):
            captured["input"] = input
            captured["timeout"] = timeout
            return (ndjson, "")

    monkeypatch.setattr(mod.subprocess, "Popen", lambda cmd, **kwargs: OkProc())
    out = invoke_dsh("prompt", config_values={"DSH_CLI_TIMEOUT": 123})
    assert captured == {"input": "prompt", "timeout": 123.0}
    assert out["session_id"] == "session-ok" and out["text"] == "ok"



