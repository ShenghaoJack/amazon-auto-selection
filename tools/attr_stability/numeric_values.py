"""Dimension-aware numeric parsing shared by convergence and delivery rules."""
from __future__ import annotations

import math
import re
from typing import Any, Mapping

_NUMBER = r"[-+]?\d+(?:[.,]\d+)?"
_INTERVAL = re.compile(
    rf"^({_NUMBER})\s*(.*?)\s*(?:[-~–—至到]|\bto\b)\s*({_NUMBER})\s*(.*?)$",
    flags=re.IGNORECASE,
)
_APPROX_PREFIX = re.compile(
    r"^(?:约|大约|大概|左右|≈|~|少于|小于|不足|低于|最长|最多|至少|最短|最快|最慢|高达|仅需|仅|不超过|"
    r"less\s+than|under|up\s+to|within|about|approx\.?|approximately|around|over|at\s+least|as\s+fast\s+as|in\s+just|"
    r"<=|>=|<|>|≤|≥)\s*",
    flags=re.IGNORECASE,
)
_APPROX_SUFFIX = re.compile(r"\s*(?:左右|以内|以上|以下|或更少|or\s+less|or\s+more)\s*$", flags=re.IGNORECASE)
_TRAILING_PAREN = re.compile(r"\s*[（(][^()（）]*[）)]\s*$")
_PAREN_EQUIV = re.compile(r"[（(]\s*(?:约|大约|≈|~)?\s*([^()（）]+?)\s*[）)]\s*$")
_APPROX_EQUIV = re.compile(r"(?:≈|~)\s*([^\s()（）]+(?:\s*[^\s()（）]+)?)\s*$")
_WEIGHT_OZ_ALIASES = {"oz", "ounce", "ounces"}


def numeric_target(params: Mapping) -> tuple[str, str | None]:
    from .units import QUANTITY_BASE, quantity_of_unit, convert

    unit = str(params.get("unit") or "").strip()
    quantity = params.get("quantity") or params.get("_物理量")
    factors = params.get("unit_factors") or {}
    if not isinstance(factors, Mapping):
        raise ValueError("unit_factors 必须是单位到换算系数的对象")
    for factor in factors.values():
        if isinstance(factor, bool) or not isinstance(factor, (int, float)) or not math.isfinite(factor) or factor <= 0:
            raise ValueError("单位换算系数必须是有限正数")
    if not unit and factors:
        targets = [str(u) for u, f in factors.items() if math.isclose(f, 1.0)]
        if not targets:
            raise ValueError("数值规则缺少目标单位，且系数表没有基准单位")
        unit = next((u for u in targets if u.lower() in {v.lower() for v in QUANTITY_BASE.values()}), targets[0])
        if any(convert(1, u, unit) not in (None, 1.0) for u in targets):
            raise ValueError("系数表存在多个不同的目标单位")
    if not unit and quantity:
        unit = QUANTITY_BASE.get(str(quantity), "")
    target_quantity = quantity_of_unit(unit)
    if quantity and target_quantity and target_quantity != quantity:
        raise ValueError("声明物理量与目标单位不一致")
    known_quantities = {quantity_of_unit(str(u)) for u in factors} - {None, "ambiguous"}
    if len(known_quantities) > 1:
        raise ValueError("单位系数表混入了其他物理量")
    quantity = quantity or target_quantity or (next(iter(known_quantities)) if known_quantities else None)
    if quantity == "ambiguous":
        raise ValueError("目标单位存在物理量歧义")
    for u in factors:
        q = quantity_of_unit(str(u))
        if quantity and q and q not in (quantity, "ambiguous"):
            raise ValueError("单位系数表混入了其他物理量")
    return unit, quantity


def _already_target_spelling(raw, target):
    original = str(raw).strip()
    if re.fullmatch(rf"{_NUMBER}\s*{re.escape(target)}", original):
        return True
    interval = _INTERVAL.fullmatch(original)
    if interval:
        _, left_unit, _, right_unit = interval.groups()
        units = (left_unit.strip(), right_unit.strip())
        return target in units and all(unit in ("", target) for unit in units)
    return False


def normalize_numeric(value: Any, params: Mapping, *, preserve_target_format=False) -> tuple[str, str]:
    from .converge import normalize_form
    from .units import parse_measure, convert

    text = normalize_form(value).strip()
    try:
        target, quantity = numeric_target(params)
    except ValueError:
        return text, "failed"
    if not text:
        return text, "failed"
    if not target:
        if params.get("unit_required") is False:
            m_plain = re.match(r"^\s*(\d+(?:\.\d+)?(?:\s*[-~～]\s*\d+(?:\.\d+)?)?)", text)
            if m_plain:
                return re.sub(r"\s*[-~～]\s*", "-", m_plain.group(1)), "normalized"
        return text, "failed"
    factors = {str(u).strip().lower(): f for u, f in (params.get("unit_factors") or {}).items()}

    def scalar(number_text: str) -> tuple[float | None, bool]:
        number_text = _APPROX_SUFFIX.sub("", _APPROX_PREFIX.sub("", number_text.strip())).strip()
        # A single decimal comma is decimal punctuation; grouped commas stay thousands.
        number_text = re.sub(r"^([-+]?\d+),(\d{1,2})(?=\s*[^\d]|$)", r"\1.\2", number_text)
        if re.fullmatch(_NUMBER, number_text):
            return float(number_text.replace(",", ".")), True
        # Some numeric attributes declare a composite unit that is not in the SI
        # unit table (e.g. 餐/天, 份/餐).  Accept a value already spelled exactly
        # with that target unit before falling back to parse_measure; otherwise
        # normalize_numeric() reports "failed" and the hard guard erases valid
        # ranges such as 1-4餐/天 / 1-24份/餐 to 未明确.
        target_direct = re.fullmatch(
            rf"({_NUMBER})\s*{re.escape(target)}", number_text, flags=re.IGNORECASE
        )
        if target_direct:
            return float(target_direct.group(1).replace(",", ".")), False
        parsed = parse_measure(number_text, prefer=quantity)
        if parsed is None:
            custom = re.fullmatch(rf"({_NUMBER})\s*(.+)", number_text)
            if custom and custom.group(2).strip().lower() in factors:
                return float(custom.group(1).replace(",", ".")) * factors[custom.group(2).strip().lower()], False
            return None, False
        number, actual_quantity, source_unit = parsed
        if not math.isfinite(number) or actual_quantity == "ambiguous" or (quantity and actual_quantity != quantity):
            return None, False
        su_low = source_unit.lower()
        if quantity == "temperature" or actual_quantity == "temperature":
            return convert(number, source_unit, target), False
        if factors:
            factor = factors.get(su_low)
            if factor is None and quantity == "weight" and su_low in _WEIGHT_OZ_ALIASES:
                factor = factors.get("ozw")
                if factor is None:
                    conv = convert(1.0, "ozw", target)
                    if conv is not None:
                        factor = conv
            if factor is None:
                if su_low == target.lower():
                    factor = 1.0
                else:
                    return None, False
            return number * factor, False
        if quantity == "weight" and su_low in _WEIGHT_OZ_ALIASES:
            return convert(number, "ozw", target), False
        return convert(number, source_unit, target), False

    def _parse_expr(raw_expr: str) -> tuple[str, str] | None:
        expr = _APPROX_SUFFIX.sub("", _APPROX_PREFIX.sub("", raw_expr.strip())).strip()
        interval = _INTERVAL.fullmatch(expr)
        if interval:
            lo, lu, hi, hu = interval.groups()
            a, assumed_a = scalar(lo + (lu or hu))
            b, assumed_b = scalar(hi + (hu or lu))
            if a is None or b is None or not math.isfinite(a) or not math.isfinite(b) or a > b:
                return None
            if preserve_target_format and not (assumed_a or assumed_b) and _already_target_spelling(value, target):
                return str(value).strip(), "ok"
            return f"{a:.12g}-{b:.12g}{target}", "assumed" if assumed_a or assumed_b else "ok"
        number, assumed = scalar(expr)
        if number is None or not math.isfinite(number):
            return None
        if preserve_target_format and not assumed and _already_target_spelling(value, target):
            return str(value).strip(), "ok"
        return f"{number:.12g}{target}", "assumed" if assumed else "ok"

    direct = _parse_expr(text)
    if direct is not None:
        return direct
    if _TRAILING_PAREN.search(text):
        stripped = _TRAILING_PAREN.sub("", text).strip()
        if stripped:
            lead = _parse_expr(stripped)
            if lead is not None and lead[1] == "ok":
                return lead
    for pat in (_PAREN_EQUIV, _APPROX_EQUIV):
        m = pat.search(text)
        if m:
            alt = _parse_expr(m.group(1))
            if alt is not None and alt[1] == "ok":
                return alt
    return text, "failed"


def band_for(value: float, bands) -> str:
    for band in bands or []:
        if not isinstance(band, (list, tuple)) or len(band) != 3:
            raise ValueError("分档必须是三元素列表")
        if isinstance(band[0], str):
            label, lo, hi = band
        else:
            lo, hi, label = band
        if (lo is None or value > lo) and (hi is None or value <= hi):
            return str(label)
    return "未明确"


def interval_bounds(value: Any, unit: str = "") -> tuple[float, float] | None:
    """Parse a numeric interval without collapsing it to a representative value."""
    text = str(value).strip()
    if unit:
        text, status = normalize_numeric(text, {"unit": unit})
        if status == "failed":
            return None
        text = text[:-len(unit)]
    match = re.fullmatch(rf"({_NUMBER})\s*[-~–—至]\s*({_NUMBER})", text)
    if not match:
        return None
    lo, hi = (float(n.replace(",", ".")) for n in match.groups())
    return (lo, hi) if math.isfinite(lo) and math.isfinite(hi) and lo <= hi else None
