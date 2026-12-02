# -*- coding: utf-8 -*-
"""Tests for Step 16 speed (parallel + early-stop verify), native unit rule, and innovative green-channel."""
from __future__ import annotations

from types import SimpleNamespace

import pandas as pd

from core.config import Config
from steps.step16_attribute_annotation import Step16AttributeAnnotation


class _FakeLLM:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[str] = []

    def chat_json(self, prompt: str, **kwargs):
        self.calls.append(prompt)
        return self.handler(prompt, len(self.calls))


def _make_ctx(llm, *, dry_run: bool = False):
    cfg = Config({"CAT": "CatFeeders", "SITE": "美国"})
    return SimpleNamespace(
        config=cfg,
        dry_run=dry_run,
        llm=lambda: llm,
        log=SimpleNamespace(info=lambda _m: None, warning=lambda _m: None, error=lambda _m: None),
    )


def test_backfill_band_data_early_stops_once_all_confirmed():
    """When chunk 1 confirms all attributes in a 120-row band, chunks 2 & 3 must NOT call LLM."""
    step = Step16AttributeAnnotation()
    df_band = pd.DataFrame({
        "标题": [f"Smart Cat Feeder #{i} with 5G WiFi" for i in range(120)],
        "五点描述": ["Supports 2.4G/5G WiFi and stainless steel bowl."] * 120,
    })
    attrs = [
        {"name": "联网频段", "hint": "2.4G / 5G"},
        {"name": "食碗材质", "hint": "不锈钢 / 塑料"},
    ]

    def handler(prompt, _n):
        return {"present": ["联网频段", "食碗材质"]}

    llm = _FakeLLM(handler)
    ctx = _make_ctx(llm, dry_run=False)
    out = step._backfill_band_data(ctx, [("L01", "$50-100", df_band)], attrs, per_round=20)

    assert len(llm.calls) == 1  # 120 rows = 3 chunks of 50, early-stopped after chunk 1!
    assert out["联网频段"] == ["$50-100"]
    assert out["食碗材质"] == ["$50-100"]


def test_backfill_band_data_only_queries_remaining_attributes():
    """Chunk 2 should only ask about attributes still unconfirmed after chunk 1."""
    step = Step16AttributeAnnotation()
    df_band = pd.DataFrame({
        "标题": [f"Feeder #{i}" for i in range(80)],
        "五点描述": ["Desc"] * 80,
    })
    attrs = [
        {"name": "联网频段", "hint": "2.4G / 5G"},
        {"name": "云台追踪能力", "hint": "360度追踪"},
    ]

    def handler(prompt, call_no):
        if call_no == 1:
            return {"present": ["联网频段"]}
        return {"present": ["云台追踪能力"]}

    llm = _FakeLLM(handler)
    ctx = _make_ctx(llm, dry_run=False)
    out = step._backfill_band_data(ctx, [("L01", "$100+", df_band)], attrs, per_round=20)

    assert len(llm.calls) == 2
    assert "联网频段" in llm.calls[0] and "云台追踪能力" in llm.calls[0]
    assert "联网频段" not in llm.calls[1] and "云台追踪能力" in llm.calls[1]
    assert out["联网频段"] == ["$100+"]
    assert out["云台追踪能力"] == ["$100+"]


def test_extract_attrs_records_innovative_and_uses_native_dominant_unit_rule():
    step = Step16AttributeAnnotation()
    df = pd.DataFrame({
        "标题": ["AI Vision Pet Feeder 12 inch"],
        "五点描述": ["Built-in AI visual pet recognition and 4L hopper."],
    })

    def handler(prompt, _n):
        assert "5 大维度" in prompt
        assert "高差异化/前沿新技术绿色保送" in prompt
        assert "出现频率最高的原生主单位" in prompt
        assert "inch" in prompt
        return {
            "attributes": [
                {"name": "宠物识别方式", "hint": "形态：单选；典型取值 无 / RFID / AI视觉识别", "innovative": True},
                {"name": "储粮容量", "hint": "形态：数值；统一用L保留1位小数", "innovative": False},
            ]
        }

    llm = _FakeLLM(handler)
    ctx = _make_ctx(llm, dry_run=False)
    step._innovative_names = set()
    keys, desc = step._extract_attrs(ctx, df)

    assert keys == ["宠物识别方式", "储粮容量"]
    assert "宠物识别方式" in step._innovative_names
    assert "储粮容量" not in step._innovative_names


def test_v2_extraction_only_schedules_price_bands(tmp_path, monkeypatch):
    from tools.attr_stability import v2_pipeline

    step = Step16AttributeAnnotation()
    step._cat = "CatFeeders"
    step._ignore_prev_spec = True
    step._anchor_only = True
    monkeypatch.setattr(step, "_write_attr_pending", lambda *args: None)
    monkeypatch.setattr(step, "_parse_attr_exclude", lambda *args: set())
    seen = []
    cfg = Config({"CAT": "CatFeeders", "STEP16_EXTRACT_WORKERS": 1})

    class Model:
        config = cfg

        def chat_json(self, prompt, **kwargs):
            seen.append(kwargs.get("purpose"))
            return {"attrs": [{"name": "容量", "hint": "容量", "dim": "规格适配"}]}

    def merge(llm, agg, **kwargs):
        assert agg["容量"]["bands"] == {"low", "high"}
        assert agg["容量"]["runs"] == 2
        item = {"name": "容量", "hint": "容量", "runs": 2, "innovative": False}
        stats = dict(raw=1, dim_m=0, lex_m=0, cross_m=0, judge_rej=0,
                     anchored=0, polish_m=0, core=1, innov_cand=0)
        return [item], [], {"容量": "容量"}, stats

    monkeypatch.setattr(v2_pipeline, "v2_merge_pipeline", merge)
    model = Model()
    ctx = _make_ctx(model, dry_run=True)
    ctx.config = cfg
    ctx.paths = SimpleNamespace(cat_root=str(tmp_path))
    df = pd.DataFrame({"父ASIN": ["P1", "P2"], "__price": [10, 100],
                       "上架天数": [1, 300], "月销量": [1, 99], "标题": ["a", "b"]})
    groups = [("L01", "low", df.iloc[:1]), ("L02", "high", df.iloc[1:])]
    attrs = step._extract_spec_attrs_v2(ctx, df, groups, 30)
    assert [a["name"] for a in attrs] == ["容量"]
    assert "innovative" not in attrs[0]
    assert seen == ["s16v2_ext_L01_0", "s16v2_ext_L02_0"]


