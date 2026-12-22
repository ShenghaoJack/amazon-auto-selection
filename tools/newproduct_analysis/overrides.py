# -*- coding: utf-8 -*-
"""MCP 核查结果覆盖层（补齐本地缺失字段 / 修正在售状态）。

数据来源：MCP `asin_detail` / `asin_list` 的人工或脚本核查结果，落成 JSON：
    {
      "B0HNJPH68Z": {"availableDate": "2024-01-17", "checkedAt": "2026-12-11"},
      "B0FSRXSZ9H": {"monthlySales": 0, "price": 149.99, "checkedAt": "2026-12-11"}
    }

用途：
1. `listed` 缺失时用 availableDate 兜底（否则该变体无法判定新品/老品）
2. 在售状态：MCP 有价格但月销 0 → 标 "在售(0销量)"，而不是误判成 "停售"
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

Record = dict[str, Any]


def load_overrides(path: Path | None) -> Record:
    if not path or not Path(path).is_file():
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def listed_of(asin: str, overrides: Record) -> str | None:
    rec = (overrides or {}).get(asin) or {}
    return rec.get("availableDate")


def monthly_sales_of(asin: str, overrides: Record) -> float | None:
    rec = (overrides or {}).get(asin) or {}
    v = rec.get("monthlySales")
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def price_of(asin: str, overrides: Record) -> float | None:
    rec = (overrides or {}).get(asin) or {}
    v = rec.get("price")
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None
