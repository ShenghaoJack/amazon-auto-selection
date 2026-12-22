"""Step 14 shared traffic field constants and lifecycle threshold."""
from __future__ import annotations

from datetime import date, datetime
import math
import re

PROCESS_ONLY_TRAFFIC_FIELDS = frozenset({"标签", "流量词数", "父体总流量"})

# 上架天数 <= 本值判定为“新品”，> 本值判定为“老品”（品牌扩搜与创新分析共用，原主线保持既有口径）
NEW_PRODUCT_MAX_DAYS = 360

_CN_DATE_RE = re.compile(r"^\s*(\d{4})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})\s*日?(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?\s*$")


def parse_monthly_sales_min(value) -> float:
    """步骤 14 主表和扩搜月表共用销量下限。空值沿用 10，显式零保留。"""
    return float(10 if value is None or value == "" else value)


def parse_listed_date_local(raw) -> tuple[date | None, str]:
    """按本机时区解析上架时间（支持日期对象、秒/毫秒时间戳及常见日期串）。"""
    if raw is None:
        return None, ""
    if isinstance(raw, float) and math.isnan(raw):
        return None, ""
    if isinstance(raw, datetime):
        d = raw.date()
        return d, d.isoformat()
    if isinstance(raw, date):
        return raw, raw.isoformat()

    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        ts = float(raw)
        if ts <= 0:
            return None, ""
        # 毫秒时间戳与秒级时间戳区分
        if ts > 1e11:
            ts /= 1000.0
        try:
            d = datetime.fromtimestamp(ts).date()
            return d, d.isoformat()
        except (OSError, OverflowError, ValueError):
            return None, ""

    s = str(raw).strip()
    if not s or s.lower() in ("nan", "none", "null", "na", "n/a", "-", "未知"):
        return None, ""

    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        try:
            num = float(s)
        except ValueError:
            num = 0.0
        if num > 1e8:
            ts = num / 1000.0 if num > 1e11 else num
            try:
                d = datetime.fromtimestamp(ts).date()
                return d, d.isoformat()
            except (OSError, OverflowError, ValueError):
                return None, ""

    m = _CN_DATE_RE.match(s)
    if m:
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return d, d.isoformat()
        except ValueError:
            return None, ""

    head = s[:10] if len(s) >= 10 else s
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            d = datetime.strptime(head, fmt).date()
            return d, d.isoformat()
        except ValueError:
            continue

    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone().date()
        return d, d.isoformat()
    except ValueError:
        return None, ""


def classify_lifecycle(
    listed_date: date | None,
    reference_date: date,
    *,
    max_new_days: int = NEW_PRODUCT_MAX_DAYS,
) -> tuple[int | None, str]:
    """按固定分析基准日判定生命周期（<= max_new_days 含 360 为新品，> max_new_days 为老品，缺失为未知）。"""
    if listed_date is None:
        return None, "未知"
    days = (reference_date - listed_date).days
    if days < 0:
        return days, "未知"
    if days <= max_new_days:
        return days, "新品"
    return days, "老品"
