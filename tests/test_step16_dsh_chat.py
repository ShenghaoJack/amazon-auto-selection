"""Tests for Step 16 DeepSeek Harness CLI attribute set assistant (`webui/step16_dsh_chat.py`)."""
from __future__ import annotations

import json

import pytest

from webui.step16_dsh_chat import (
    load_step16_dsh_chat,
    reset_step16_dsh_chat,
    run_step16_dsh_chat,
)


def test_step16_dsh_chat_merge_dedupe_split_and_persist(tmp_path):
    cat_root = tmp_path / "CatFountains-US"
    cat_root.mkdir()
    attrs = [
        {"name": "出水模式", "dim": "核心功能", "hint": "多选：感应出水/定时出水/喷泉式/瀑布式"},
        {"name": "支架高度调节", "dim": "结构与规格", "hint": "单选：三档/四档/固定"},
        {"name": "高度调节结构", "dim": "结构与规格", "hint": "单选：可调高度支架/固定高度"},
    ]

    seen_prompts: list[str] = []

    def fake_invoker(prompt, *, session_id=None, cwd=None, config_values=None):
        seen_prompts.append(prompt)
        payload = {
            "mode": "apply",
            "reply": "已识别 1 组可合并属性、1 组 hint 去重、1 个需拆分的混杂属性。",
            "operations": [
                {
                    "op": "merge",
                    "title": "合并「支架高度调节」与「高度调节结构」",
                    "reason": "两列同义重复",
                    "sources": ["支架高度调节", "高度调节结构"],
                    "targets": [
                        {
                            "name": "高度调节结构",
                            "dim": "结构与规格",
                            "hint": "形态：单选（闭集：可调高度支架/固定高度/无；缺失填未明确）。",
                        }
                    ],
                },
                {
                    "op": "split",
                    "title": "拆分「出水模式」为「出水模式」与「出水口形态」",
                    "reason": "混杂了控制方式与水流造型两个正交维度",
                    "sources": ["出水模式"],
                    "targets": [
                        {
                            "name": "出水模式",
                            "dim": "核心功能",
                            "hint": "形态：多选（闭集，、分隔：持续循环出水/间歇循环出水/定时循环出水/感应触发出水；缺失填未明确）。",
                        },
                        {
                            "name": "出水口形态",
                            "dim": "结构与规格",
                            "hint": "形态：多选（闭集，、分隔：水龙头式/瀑布式/喷泉式/气泡涌泉式；缺失填未明确）。",
                        },
                    ],
                },
                {
                    "op": "dedupe_hint",
                    "title": "去重 hint",
                    "reason": "移除冗余项",
                    "sources": ["高度调节结构"],
                    "targets": [
                        {"name": "高度调节结构", "dim": "未知维度", "hint": "形态：单选（闭集：可调高度支架/固定高度；缺失填未明确）。"}
                    ],
                },
                {"op": "invalid_op", "title": "should drop", "sources": ["x"], "targets": []},
            ],
        }
        return {"session_id": "sess-s16-001", "text": json.dumps(payload, ensure_ascii=False), "usage": {"total_tokens": 123}}

    res = run_step16_dsh_chat(
        cat_root,
        "CatFountains-US",
        "帮我诊断合并、去重和拆分",
        attrs,
        high_price_candidates=[{"name": "废水箱容量", "dim": "结构与规格", "hint": "形态：数值；单一单位：ml"}],
        invoker=fake_invoker,
    )
    assert res["ok"] is True
    assert res["session_id"] == "sess-s16-001"
    assert res["turn"]["mode"] == "apply"
    assert len(res["messages"]) == 2
    ops = res["turn"]["operations"]
    assert [o["op"] for o in ops] == ["merge", "split", "dedupe_hint"]
    # 非法维度兜底为「核心功能」
    assert ops[2]["targets"][0]["dim"] == "核心功能"
    assert "废水箱容量" in seen_prompts[0]

    loaded = load_step16_dsh_chat(cat_root)
    assert loaded["session_id"] == "sess-s16-001"
    assert len(loaded["messages"]) == 2

    reset_res = reset_step16_dsh_chat(cat_root)
    assert reset_res["session_id"] == ""
    assert reset_res["messages"] == []


def test_step16_dsh_chat_plain_text_fallback_and_empty_message(tmp_path):
    with pytest.raises(ValueError):
        run_step16_dsh_chat(tmp_path, "Demo", "   ", [], invoker=lambda *a, **kw: {})

    res = run_step16_dsh_chat(
        tmp_path,
        "Demo",
        "当前属性集还需要改吗？",
        [{"name": "主体材质", "dim": "材料材质", "hint": "形态：多选"}],
        invoker=lambda *a, **kw: {"session_id": "s2", "text": "当前属性集结构清晰，暂无需调整。", "usage": {}},
    )
    assert res["turn"]["text"] == "当前属性集结构清晰，暂无需调整。"
    assert res["turn"]["mode"] == "advise"
    assert res["turn"]["operations"] == []


def test_step16_dsh_chat_injects_review_acceptance_excluded_and_evidence(tmp_path):
    cat_root = tmp_path / "CatFountains-US"
    s16 = cat_root / "16_产品属性标注"
    s16.mkdir(parents=True)
    (s16 / "属性合并与删除审查.json").write_text(
        json.dumps(
            {
                "待人工复核合并建议": [
                    {"规范名": "高度调节结构", "建议并入": ["支架高度调节"], "理由": "同义重复"}
                ],
                "定义问题": [
                    {"属性": "出水模式", "问题": [{"原因": "控制方式与造型混排"}]}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (s16 / "hint_schema验收报告.json").write_text(
        json.dumps(
            {
                "summary": {
                    "blocking_total": 1,
                    "rules_diff_count": 2,
                    "range_review_needed_attrs": ["单次加水续航天数"],
                    "zero_candidate_number_attrs": ["废水箱容量"],
                    "invalid_cross_check_count": 1,
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    seen_prompts: list[str] = []

    def fake_invoker(prompt, **kwargs):
        seen_prompts.append(prompt)
        return {"session_id": "s-ctx", "text": json.dumps({"mode": "advise", "reply": "ok", "operations": []})}

    run_step16_dsh_chat(
        cat_root,
        "CatFountains-US",
        "全面诊断一下",
        [{"name": "出水模式", "dim": "核心功能", "hint": "形态：多选"}],
        high_price_candidates=[
            {
                "name": "废水箱容量",
                "dim": "结构与规格",
                "hint": "形态：数值；单一单位：ml",
                "closest_existing": "是否净废分离",
                "gap_reason": "布尔折叠无法量化",
                "evidence": [{"asin": "B0HIGH0001", "price": "$129.99", "quote": "1200ml dirty water tank"}],
            }
        ],
        excluded_attrs=[{"属性": "品牌Logo颜色", "范围": "_catalog.json"}],
        invoker=fake_invoker,
    )
    p = seen_prompts[0]
    assert "B0HIGH0001" in p and "1200ml dirty water tank" in p
    assert "品牌Logo颜色" in p
    assert "高度调节结构 ↔ 支架高度调节" in p
    assert "控制方式与造型混排" in p
    assert "阻断 1 项" in p and "单次加水续航天数" in p and "悬空跨属性规则 1 条" in p


def test_step16_adopted_marks_persist_and_lock_suggestion(tmp_path):
    """勾选采纳后后端在历史建议操作上持久化 adopted 状态与编辑后的 targets。"""
    cat_root = tmp_path / "Cat-US"
    cat_root.mkdir()
    attrs = [{"name": "出水模式", "dim": "核心功能", "hint": "多选：感应/定时/喷泉/瀑布"}]
    calls = {"n": 0}

    def fake_invoker(prompt, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            payload = {
                "mode": "advise",
                "reply": "建议拆分出水模式",
                "operations": [{
                    "op": "split",
                    "title": "拆分出水模式",
                    "sources": ["出水模式"],
                    "targets": [
                        {"name": "出水控制方式", "dim": "核心功能", "hint": "原 hint A"},
                        {"name": "出水口形态", "dim": "结构与规格", "hint": "原 hint B"},
                    ],
                }],
            }
        else:
            payload = {
                "mode": "apply",
                "reply": "已按采纳意见修改",
                "operations": [{
                    "op": "split",
                    "title": "拆分出水模式",
                    "sources": ["出水模式"],
                    "targets": [
                        {"name": "出水控制方式", "dim": "核心功能", "hint": "编辑 hint A"},
                        {"name": "出水口形态", "dim": "结构与规格", "hint": "编辑 hint B"},
                    ],
                }],
            }
        return {"session_id": "s16-mark", "text": json.dumps(payload, ensure_ascii=False), "usage": {}}

    r1 = run_step16_dsh_chat(cat_root, "Cat-US", "先给建议", attrs, invoker=fake_invoker)
    assert r1["messages"][1]["operations"][0].get("adopted") is not True
    r2 = run_step16_dsh_chat(
        cat_root, "Cat-US", "采纳这些意见", attrs, invoker=fake_invoker,
        adopted_marks=[{"turn": 1, "op": 0, "targets": [
            {"name": "出水控制方式", "dim": "核心功能", "hint": "编辑 hint A"},
            {"name": "出水口形态", "dim": "结构与规格", "hint": "编辑 hint B"},
        ]}],
    )
    op = r2["messages"][1]["operations"][0]
    assert op["adopted"] is True and op.get("adopted_at")
    assert op["targets"][0]["hint"] == "编辑 hint A"
    assert op["targets"][1]["hint"] == "编辑 hint B"
    loaded = load_step16_dsh_chat(cat_root)
    assert loaded["messages"][1]["operations"][0]["adopted"] is True
