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
