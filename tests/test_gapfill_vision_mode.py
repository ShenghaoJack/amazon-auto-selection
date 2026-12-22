# -*- coding: utf-8 -*-
"""Regression tests for Step 17/18 vision gapfill final-mode detection."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from steps.step18_standardization import Step18Standardization
from tools.attr_stability.gapfill import find_gaps, merge_candidates


def test_find_gaps_and_merge_include_mode_unknown_despite_single_guess():
    cells = {
        "3|attr.食盆数量": {
            "kind": "value",
            "mode": "未明确",
            "values": [
                {"value": "未明确", "by": ["a2", "a3_conflict"]},
                {"value": "1", "by": ["a1"]},
            ],
        }
    }
    plan = find_gaps(cells, ["食盆数量"])
    assert plan.n_gaps == 1
    assert plan.items == [{"xl_row": 3, "待补属性": ["食盆数量"]}]

    merged = merge_candidates(
        cells,
        [{"xl_row": 3, "追问": {"食盆数量": "2"}, "来源": {"食盆数量": "图片视觉"}}],
    )
    assert merged["并入"] == 1
    assert merged["按属性"]["食盆数量"] == [{"行号": 3, "值": "2", "来源": "图片视觉"}]


def test_find_gaps_and_merge_include_blank_mode_on_three_way_split():
    cells = {
        "39|attr.食盆数量": {
            "kind": "value",
            "mode": "",
            "values": [
                {"value": "1", "by": ["a1"]},
                {"value": "2", "by": ["a2"]},
                {"value": "未明确", "by": ["a3_conflict"]},
            ],
        }
    }
    plan = find_gaps(cells, ["食盆数量"])
    assert plan.n_gaps == 1

    merged = merge_candidates(
        cells,
        [{"xl_row": 39, "追问": {"食盆数量": "2"}, "来源": {"食盆数量": "图片视觉"}}],
    )
    assert merged["并入"] == 1
    assert merged["按属性"]["食盆数量"][0]["值"] == "2"


def test_find_gaps_and_merge_protect_na_and_real_mode():
    cells = {
        "5|attr.食盆数量": {
            "kind": "value",
            "mode": "2",
            "values": [{"value": "2", "by": ["a1", "a2"]}],
        },
        "6|attr.木材种类": {
            "kind": "value",
            "mode": "不适用",
            "values": [{"value": "不适用", "by": ["a1", "a2"]}],
        },
    }
    plan = find_gaps(cells, ["食盆数量", "木材种类"])
    assert plan.n_gaps == 0

    merged = merge_candidates(
        cells,
        [
            {"xl_row": 5, "追问": {"食盆数量": "1"}, "来源": {"食盆数量": "图片视觉"}},
            {"xl_row": 6, "追问": {"木材种类": "竹木"}, "来源": {"木材种类": "图片视觉"}},
        ],
    )
    assert merged["并入"] == 0
    assert merged["跳过已有值"] == 2


def test_find_gaps_backward_compat_without_mode_key():
    cells = {
        "7|attr.颜色": {
            "kind": "value",
            "values": [{"value": "未明确", "by": ["a1"]}],
        },
        "8|attr.颜色": {
            "kind": "value",
            "values": [{"value": "黑色", "by": ["a1"]}],
        },
    }
    plan = find_gaps(cells, ["颜色"])
    assert plan.n_gaps == 1
    assert plan.items == [{"xl_row": 7, "待补属性": ["颜色"]}]


def test_step18_merge_vision_updates_unknown_mode_and_dedupes_by():
    res = SimpleNamespace(
        cells={
            "3|attr.食盆数量": {
                "kind": "value",
                "mode": "未明确",
                "values": [
                    {"value": "未明确", "by": ["a2", "a3_conflict"]},
                    {"value": "1", "by": ["a1"]},
                ],
                "n_votes": 2,
            }
        }
    )
    Step18Standardization._merge_vision_into_cells(
        res,
        {(3, "食盆数量"): "1"},
        {(3, "食盆数量"): "图片视觉"},
    )
    cell = res.cells["3|attr.食盆数量"]
    assert cell["mode"] == "1"
    one_votes = [g["by"] for g in cell["values"] if g["value"] == "1"][0]
    assert one_votes == ["a1", "vision"]
