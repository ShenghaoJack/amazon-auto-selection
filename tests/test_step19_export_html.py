"""Tests for Step 19 standalone interactive HTML report export."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from webui.step19_export import build_step19_panel_html, safe_export_filename  # noqa: E402


def _sample_innovation_payload() -> dict:
    return {
        "ok": True,
        "ready": True,
        "cat": "Cat Fountains-US-20261216",
        "source_id": "src-001",
        "mtime": "2026-12-28 11:20:00",
        "summary": {
            "as_of": "2026-12-16",
            "metrics_version": 2,
            "variants": 20,
            "old": 12,
            "new": 8,
            "unknown_age": 0,
            "rows": 120,
            "subtypes": 1,
            "attrs": 4,
            "untyped": 0,
            "bsr_rows": 100,
            "evaluated": 6,
            "confirmed": 2,
            "pending": 2,
            "control": 2,
            "signal_count": 1,
            "signal_asins": 1,
            "signal_families": 1,
            "warnings": [],
        },
        "counts": [
            {
                "subtype": "无线便携饮水机",
                "total": 20,
                "old": 12,
                "new": 8,
                "unknown_age": 0,
                "brands": 5,
                "confirmed": 2,
                "pending": 2,
                "control": 2,
                "signal_count": 1,
                "signal_asins": 1,
                "signal_families": 1,
            }
        ],
        "baseline": [
            {
                "subtype": "无线便携饮水机",
                "dim": "功能",
                "attr": "出水模式",
                "old_n": 12,
                "old_known": 12,
                "old_known_rate": 1.0,
                "old_cov": 1.0,
                "new_n": 8,
                "new_known": 8,
                "new_known_rate": 1.0,
                "new_cov": 1.0,
                "top_val": "水龙头式",
                "top_hits": 8,
                "top_rate": 0.667,
                "top_brands": 4,
                "top_families": 6,
                "all_brands": 5,
                "all_families": 9,
                "decision": "必备·锁定方案",
                "value_dist": [{"val": "水龙头式", "n": 8}, {"val": "涌泉式", "n": 4}],
            }
        ],
        "deltas": [
            {
                "subtype": "无线便携饮水机",
                "dim": "功能",
                "attr": "出水模式",
                "value": "涌泉式</script><img src=x onerror=alert(1)>",
                "level": "L1-新方案",
                "old_rate": 0.0,
                "new_rate": 0.25,
                "confirmed_n": 1,
                "confirmed_asins": "B0TEST0001",
                "new_asins": "B0TEST0001",
                "control_asins": "",
            }
        ],
        "variants": [
            {
                "subtype": "无线便携饮水机",
                "age_group": "新品",
                "asin": "B0TEST0001",
                "brand": "PETLIBRO",
                "growth": "成长证据充分",
                "price": 39.99,
            }
        ],
        "brand_analysis": {
            "brands": [
                {
                    "brand": "PETLIBRO",
                    "total": 10,
                    "old": 6,
                    "new": 4,
                    "subtypes_n": 1,
                    "rungs": [
                        {
                            "tier_rank": 1,
                            "subtype": "无线便携饮水机",
                            "total": 10,
                            "old": 6,
                            "new": 4,
                            "unknown_age": 0,
                            "price_min": 29.99,
                            "price_max": 49.99,
                            "price_avg": 39.99,
                            "sales_total": 1200,
                            "sales_share": 1.0,
                            "step_ups": [],
                        }
                    ],
                    "step_ups": [],
                    "evolutions": [],
                    "matrix": [
                        {
                            "dim": "功能",
                            "attr": "出水模式",
                            "varies": False,
                            "cells": [{"hits": 10, "display": "水龙头式 (8)"}],
                        }
                    ],
                }
            ]
        },
    }


def _sample_summary_payload() -> dict:
    return {
        "ok": True,
        "can_generate": True,
        "model": "deepseek-flash",
        "revision": "rev-1",
        "progress": {"state": "ready", "done": 1, "total": 1},
        "pack": {
            "summary": {
                "as_of": "2026-12-16",
                "total": 20,
                "signal_asins": 1,
                "signal_families": 1,
                "signal_count": 1,
            },
            "quality": {"first": "2026-01", "last": "2026-12"},
            "dimensions": [{"dim": "功能", "signal_asins": 1, "signal_count": 1}],
            "segments": [
                {
                    "subtype": "无线便携饮水机",
                    "total": 20,
                    "old": 12,
                    "new": 8,
                    "unknown_age": 0,
                    "cells": [
                        {
                            "id": "c-func",
                            "dim": "功能",
                            "state": "有差异",
                            "signal_asins": 1,
                            "signal_families": 1,
                            "ids": ["e-1"],
                            "baseline": [
                                {"attr": "出水模式", "top": "水龙头式", "top_hits": 8, "total": 12, "brands": 4, "known": 12}
                            ],
                        },
                        {"id": "c-struct", "dim": "结构", "state": "无明显差异", "signal_asins": 0, "signal_families": 0, "ids": [], "baseline": []},
                        {"id": "c-mat", "dim": "材料", "state": "无明显差异", "signal_asins": 0, "signal_families": 0, "ids": [], "baseline": []},
                        {"id": "c-tech", "dim": "技术", "state": "无明显差异", "signal_asins": 0, "signal_families": 0, "ids": [], "baseline": []},
                    ],
                }
            ],
            "evidence": {
                "e-1": {
                    "attr": "出水模式",
                    "value": "涌泉式</script><img src=x onerror=alert(1)>",
                    "level": "L1-新方案",
                    "action": "优先验证",
                    "confirmed_brands": 1,
                    "confirmed_families": 1,
                    "controls": [],
                    "brand_comparisons": [],
                    "groups": {
                        "old": [0, 12, 12],
                        "new": [2, 8, 8],
                        "confirmed": [1, 2, 2],
                        "pending": [1, 2, 2],
                        "controls": [0, 2, 2],
                    },
                    "examples": [
                        {
                            "asin": "B0TEST0001",
                            "status": "成长证据充分",
                            "brand": "PETLIBRO",
                            "price": 39.99,
                            "family": "F001",
                            "sales_before": 100,
                            "sales_after": 280,
                            "bsr_ratio": -0.35,
                            "peers": [],
                        }
                    ],
                }
            },
        },
        "report": {
            "id": "r-001",
            "created": "2026-12-28T11:20:00",
            "format_version": "19.1",
            "headline": {"text": "重点验证无线便携饮水机的涌泉式出水方案。", "refs": ["e-1"]},
            "dimensions": [{"dim": "功能", "text": "功能维度出现涌泉式出水新品。", "refs": ["e-1"]}],
            "notes": {
                "e-1": {
                    "reading": "涌泉式在新品中起量明显。",
                    "limit": "仅 1 个家族验证。",
                    "test": "补充同价带对照样本。",
                    "stop_if": "复购与评论反馈负向。",
                }
            },
        },
    }


def test_safe_export_filename():
    assert safe_export_filename('Cat/Dog: "Fountains"*') == "Cat_Dog_ _Fountains-步骤19新老品四维分析报告.html"
    assert safe_export_filename("") == "Step19-步骤19新老品四维分析报告.html"


def test_build_step19_panel_html_escapes_script_and_renders_offline():
    innovation = _sample_innovation_payload()
    summary = _sample_summary_payload()
    html = build_step19_panel_html(innovation, summary, initial_sub="__ALL__")

    assert "<!doctype html>" in html.lower()
    assert "</script><img" not in html
    assert '"can_generate":false' in html

    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("Local Chromium is required")
        browser = pw.chromium.launch(executable_path=pw.chromium.executable_path)
        page = browser.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.set_content(html, wait_until="domcontentloaded")
        page.locator("#s19Content").wait_for(state="visible")

        # 导出文件隐藏「刷新」与「导出 HTML 报告」按钮
        assert page.locator("#s19Reload").is_hidden()
        assert page.locator("#s19ExportHtml").is_hidden()

        # 初始落在全部细分总览
        assert page.locator("#s19OverviewAll").is_visible()
        assert "无线便携饮水机" in page.locator("#s19OverviewAll").inner_text()

        # 切到品牌产品阶梯
        page.locator('[data-s19-sub="__BRANDS__"]').click()
        assert page.locator("#s19BrandView").is_visible()
        assert "PETLIBRO" in page.locator("#s19BrandView").inner_text()

        # 切到 AI 创新总结：只读展示（无生成按钮），并支持点「看原明细」跳回细分
        page.locator('[data-s19-sub="__SUMMARY__"]').click()
        page.locator("#s19aiEvidence").wait_for(state="visible")
        assert "重点验证无线便携饮水机的涌泉式出水方案" in page.locator("#s19SummaryView").inner_text()
        assert page.locator('[data-command="generate"]').count() == 0
        page.locator('[data-command="detail"]').click()
        assert page.locator("#s19SubView").is_visible()
        assert page.locator("#s19SummaryBack").is_visible()

        # 切换属性覆盖率与新品表现页签
        page.locator('[data-s19-tab="cov"]').click()
        assert page.locator("#s19PaneCov").is_visible()
        assert "出水模式" in page.locator("#s19PaneCov").inner_text()
        assert "必备·锁定方案" in page.locator("#s19PaneCov").inner_text()
        page.locator('[data-s19-tab="newperf"]').click()
        assert page.locator("#s19PaneNewperf").is_visible()
        assert "B0TEST0001" in page.locator("#s19PaneNewperf").inner_text()

        assert errors == []
        browser.close()
