# -*- coding: utf-8 -*-
"""步骤 16→17→18 属性契约单一真源：`hint_schema` 构造、渲染、无损校验、rules 派生与验收报告。

设计原则（跨类目通用，零类目硬编码）：
1. `hint_schema` 是属性级唯一真源；`hint`、`hint_short`、`rules.json` 与校验器均由它派生。
2. v1 范围：`number` 完整约束 + `enum`/`multi_enum` 最小集；`bool`/`text` 做 shape→kind 映射并保留原 hint。
3. 自动修复仅限 100% 无损规则（去空白、去比较符、千分位、确定别名、canonical 排序去重、已登记唯一单位换算）；
   量纲越界、单位存疑、不可解释 OOV 一律标红进验收报告，绝不静默置「未明确」。
4. `blank_policy` 仅支持 `to_unknown | reject`，`not_applicable` 仅支持 cell 级 `reject | to_unknown | keep`
   （绝不由单属性值触发删行）。
5. `semantic_sha256` 仅对语义字段计算哈希，区分“非破坏性渲染/典型值更新”与“语义变更”。
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone, timedelta
import hashlib
import json
import re
from typing import Any, Mapping, Sequence

SCHEMA_VERSION = 1
VALID_KINDS = ("bool", "enum", "multi_enum", "number", "text")
VALID_BLANK_POLICIES = ("to_unknown", "reject")
VALID_NA_POLICIES = ("reject", "to_unknown", "keep")
VALID_RANGE_MODES = ("keep", "max", "min", "mean", "reject")
VALID_UNIT_KINDS = ("simple", "compound", "dimensionless", "structured")

KIND_SYNONYMS: dict[str, str] = {
    "布尔": "bool",
    "是否": "bool",
    "bool": "bool",
    "boolean": "bool",
    "单选": "enum",
    "枚举": "enum",
    "enum": "enum",
    "多选": "multi_enum",
    "multi": "multi_enum",
    "multi_enum": "multi_enum",
    "数值": "number",
    "数字": "number",
    "number": "number",
    "numeric": "number",
    "文本": "text",
    "尺寸原样": "text",
    "尺寸": "text",
    "text": "text",
    "string": "text",
}

DEFAULT_UNKNOWN_VALUES = ["未明确"]
UNKNOWN_SYNONYMS = frozenset({"未明确", "未知", "未标注", "不详", "n/a", "na", "none", "null", "无明确", "-"})

# 通用物理单位规范化与换算表（与类目无关）
UNIT_CANONICAL_ALIASES: dict[str, str] = {
    "°": "度",
    "deg": "度",
    "degree": "度",
    "degrees": "度",
    "inch": "in",
    "inches": "in",
    '"': "in",
    "英寸": "in",
    "gram": "g",
    "grams": "g",
    "克": "g",
    "千克": "kg",
    "公斤": "kg",
    "毫升": "ml",
    "mL": "ml",
    "ML": "ml",
    "升": "L",
    "l": "L",
    "分贝": "dB",
    "db": "dB",
    "瓦": "W",
    "w": "W",
    "小时": "小时",
    "h": "小时",
    "hr": "小时",
    "hrs": "小时",
    "hour": "小时",
    "hours": "小时",
    "天": "天",
    "day": "天",
    "days": "天",
    "厘米": "cm",
    "毫米": "mm",
    "加仑": "gallon",
    "gal": "gallon",
    "gallons": "gallon",
    "fl oz": "fl oz",
    "oz": "oz",
}

# 常见目标单位的通用物理换算系数（源单位 -> 目标单位的乘数）
UNIT_CONVERSION_TABLES: dict[str, dict[str, float]] = {
    "L": {"ml": 0.001, "mL": 0.001, "fl oz": 0.0295735, "oz": 0.0295735, "gallon": 3.78541, "加仑": 3.78541},
    "ml": {"L": 1000.0, "l": 1000.0, "fl oz": 29.5735, "oz": 29.5735},
    "g": {"kg": 1000.0, "oz": 28.3495, "lb": 453.592, "lbs": 453.592},
    "kg": {"g": 0.001, "lb": 0.453592, "lbs": 0.453592},
    "cm": {"mm": 0.1, "in": 2.54, "inch": 2.54, "inches": 2.54, "m": 100.0},
    "mm": {"cm": 10.0, "in": 25.4, "inch": 25.4, "inches": 25.4},
    "in": {"cm": 1.0 / 2.54, "mm": 1.0 / 25.4},
    "天": {"小时": 1.0 / 24.0, "h": 1.0 / 24.0, "hours": 1.0 / 24.0},
    "小时": {"天": 24.0, "day": 24.0, "days": 24.0, "min": 1.0 / 60.0, "分钟": 1.0 / 60.0},
}

# 通用中文计数类属性名判定（零类目硬编码：覆盖任意「数量/个数/总数/档位/X数」，排除数学/工程非计数词）
_COUNT_NAME_RE = re.compile(r"(?:数量|个数|总数|档位|档数|层级|层数|级数|件数|片数|套数|包数|双数|人数|次数|孔数|口数|槽数|格数|[\u4e00-\u9fff]数)$")
_NON_COUNT_SU_RE = re.compile(r"(?:参数|指数|系数|度数|分数|倍数|函数|倒数|常数|余数|整数|小数|负数|正数|质数|偶数|奇数|基数|序数|模数|对数|导数|功率数)$")
_GENERIC_COUNT_UNITS = frozenset({
    "", "个", "格", "次", "档", "种", "件", "片", "套", "包", "双", "份",
    "级", "层", "重", "路", "孔", "口", "槽", "支", "根", "张", "块",
    "颗", "粒", "枚", "把", "只", "台", "组", "盒", "卷", "节", "人",
})
_TEMPLATE_INJECT_RE = re.compile(
    r"(?:（|\()?\s*(?:仅为示例|不限于此|以上仅为示例|与[^；。]*保持自洽|证据里出现别的具体[^；。]*)[^；。)]*(?:）|\))?",
    re.I,
)
_SHAPE_RE = re.compile(r"形态\s*[：:]\s*[^；;。\n]+")
_UNIT_RE = re.compile(r"(?:单一单位|单位)\s*[：:]\s*([^；;。\n（(]+)")
_UNIT_CLAUSE_RE = re.compile(r"(?:^|[；;。\n])\s*(?:单一单位|单位)\s*[：:]\s*[^；;。\n]+")
_VALUES_SECTION_RE = re.compile(
    r"(?:^|[；;。，,\n])\s*(?:(?:按|依|根据|从)[^；;。，,\n：:]{1,18})?(?:取值|允许取值|可选值|参考取值|常见取值)\s*[：:]\s*([^；;。\n]+)"
)
_BARE_NUM_EXAMPLE_RE = re.compile(
    r"[，,]?\s*(?:如|例如)\s*\d+(?:\.\d+)?(?:\s*[、,，/]\s*\d+(?:\.\d+)?)+(?=$|[，,；;。])"
)
_TYPICAL_SECTION_RE = re.compile(r"(?:^|[；;。，,\n])\s*典型取值(?:\s*[：:]\s*|\s+|(?:如|为|包括)\s*)([^；;\n]+)")
_FROM_SELECT_RE = re.compile(r"从\s*([^，,；;。\n]{3,160}?)\s*中选")
_EXAMPLE_LIST_RE = re.compile(r"(?:如|例如)\s*([^，,；;。\n]{3,160})")
# 枚举防数值规格污染：仅匹配“纯数值/区间 + 通用物理/工程量纲”或“中文短前缀 + 数值 + 物理量纲”，不误伤 304不锈钢/2.4GHz Wi-Fi/360°/4级过滤
_PHYS_UNIT_PART = (
    r"(?:mAh|mah|Ah|Wh|mL|ml|fl\s*oz|oz|gallons?|gal|dB|db|kW|kw|mV|kg|mg|lbs?|cm|mm|inches|inch|days?|hours?|hrs?|mins?"
    r"|°C|°F|℃|℉|%|ppm|rpm|RPM|kHz|MHz|GHz|Hz|μm|um|nm|lm|lux|psi|bar|kPa|Pa|BTU|CFM|sq\.?\s*ft|m²|㎡|cm²"
    r"|L|W|V|g|in|天|小时|分钟)"
)
_PURE_NUM_SPEC_RE = re.compile(
    rf"^\s*(?:<=|>=|≤|≥|<|>)?\s*\d+(?:,\d{{3}})*(?:\.\d+)?(?:\s*[-~～至到]\s*\d+(?:,\d{{3}})*(?:\.\d+)?)?\s*{_PHYS_UNIT_PART}\s*$"
)
_PREFIXED_NUM_SPEC_RE = re.compile(
    rf"^[\u4e00-\u9fff]{{1,6}}\s*\d+(?:\.\d+)?(?:\s*[-~～至到]\s*\d+(?:\.\d+)?)?\s*{_PHYS_UNIT_PART}\s*$"
)
# 纯裸数字或纯数字+通用中文计数/量词（如 2/3/4/2级/3层/2套/3包），不误伤带业务词后缀的 4级过滤 / 4档可调 / 304不锈钢
_BARE_OR_COUNT_NUM_RE = re.compile(
    r"^\s*(?:<=|>=|≤|≥|<|>)?\s*\d+(?:\.\d+)?(?:\s*[-~～至到]\s*\d+(?:\.\d+)?)?\s*"
    r"(?:级|层|档|重|个|件|份|次|路|孔|口|槽|格|套|双|包|瓶|袋|支|根|片|张|块|颗|粒|枚|把|只|台|组|盒|卷|节)?\s*$"
)
_NON_NUMERIC_ALLOW_RE = re.compile(
    r"(?:允许(?:填写|填|输出|写作)?|可(?:填写|填)|若无[^；;。，,]{0,8}填)\s*[「“\"']?([\u4e00-\u9fffA-Za-z0-9/、]{1,16})[」”\"']?"
)


def _is_count_attr_name(name: str) -> bool:
    s = str(name or "").strip()
    return bool(s and _COUNT_NAME_RE.search(s) and not _NON_COUNT_SU_RE.search(s))


def _extract_non_numeric_allowed(hint: str) -> list[str]:
    """从 hint 自身声明中动态提取数值属性允许的非数值白名单（零类目硬编码）。"""
    out: list[str] = []
    skip = {"未明确", "空白", "空", "区间", "范围", "小数", "整数", "纯数字", "无单位", "保留区间"}
    for m in _NON_NUMERIC_ALLOW_RE.finditer(str(hint or "")):
        raw = m.group(1)
        for tok in re.split(r"[/、,，]+", raw):
            t = tok.strip()
            if not t or len(t) > 8 or t in skip or t in DEFAULT_UNKNOWN_VALUES:
                continue
            if re.search(r"(?:单位|区间|范围|小数|整数|数字)", t):
                continue
            if t not in out:
                out.append(t)
    return out


def _is_numeric_spec_token(tok: str) -> bool:
    s = str(tok or "").strip()
    if not s:
        return False
    return bool(
        _PURE_NUM_SPEC_RE.match(s)
        or _PREFIXED_NUM_SPEC_RE.match(s)
        or _BARE_OR_COUNT_NUM_RE.match(s)
    )


def _filter_enum_allowed_values(values: Sequence[Any]) -> list[str]:
    out: list[str] = []
    for v in values or []:
        s = str(v or "").strip()
        if not s or s in DEFAULT_UNKNOWN_VALUES or _is_numeric_spec_token(s):
            continue
        if s not in out:
            out.append(s)
    return out
_COMPARE_OP_RE = re.compile(r"^\s*(?:<=|>=|≤|≥|<|>|约|大约|约等于|up\s+to|≤|≥)\s*", re.I)
_RANGE_VAL_RE = re.compile(
    r"^\s*([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*[-~～至到]\s*([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*([^\d\s].*)?$"
)
_SINGLE_NUM_RE = re.compile(r"^\s*([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*([^\d\s].*)?$")
_RANGE_HINT_RE = re.compile(r"(?:区间|范围|取最大|取最小|取上限|取下限|up\s+to|\d+\s*[-~～]\s*\d+)", re.I)


def _now_iso() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def _balance_parens(text: str) -> str:
    """清理不配平的孤立括号，保证渲染后的 hint 语法干净。"""
    s = str(text or "").strip()
    if not s:
        return ""
    for op, cl in (("（", "）"), ("(", ")")):
        diff = s.count(op) - s.count(cl)
        if diff > 0:
            # 尾部多余左括号或未闭合：补齐右括号
            s = s + (cl * diff)
        elif diff < 0:
            # 多余右括号：从右侧移除多余项
            rem = -diff
            chars = list(s)
            for idx in range(len(chars) - 1, -1, -1):
                if rem == 0:
                    break
                if chars[idx] == cl:
                    chars[idx] = ""
                    rem -= 1
            s = "".join(chars)
    return re.sub(r"\s{2,}", " ", s).strip("；; ")


def canonical_unit(unit: str) -> str:
    u = str(unit or "").strip()
    if not u or u in ("无", "无单位", "-", "—"):
        return ""
    if "/" in u:
        return u
    return UNIT_CANONICAL_ALIASES.get(u, UNIT_CANONICAL_ALIASES.get(u.lower(), u))


def infer_kind_and_shape(name: str, hint: str) -> tuple[str, str]:
    """从 hint 的「形态：」与属性名推断规范 kind 与原始 shape_raw。"""
    h = str(hint or "").strip()
    m = re.search(r"形态\s*[：:]\s*([^；;。\n]+)", h)
    shape_raw = m.group(1).strip() if m else ""
    if shape_raw:
        low = shape_raw.lower()
        for key, mapped in KIND_SYNONYMS.items():
            if key in shape_raw or key == low:
                # 消除“单选 + 多色用顿号/、”矛盾：若单选正文明确允许多值/顿号则升为 multi_enum
                if mapped == "enum" and re.search(r"多(?:色|值|项).{0,6}(?:顿号|、)", h):
                    return "multi_enum", shape_raw
                return mapped, shape_raw
    if str(name or "").startswith("是否"):
        return "bool", shape_raw or "布尔"
    if _UNIT_RE.search(h):
        return "number", shape_raw or "数值"
    return "text", shape_raw or "文本"


def _split_value_tokens(segment: str) -> list[str]:
    """从 hint 的取值/典型取值段拆出干净的候选 token 列表。"""
    s = _TEMPLATE_INJECT_RE.sub("", str(segment or "")).strip()
    s = re.sub(r"（[^）]*）|\([^)]*\)", "", s).strip()
    if not s:
        return []
    raw_parts = re.split(r"\s*[/／、，,|]\s*", s)
    out: list[str] = []
    for p in raw_parts:
        tok = p.strip(" 。；;：:\"'()（）[]")
        if not tok or tok in ("等", "等等", "其他", "其它") or len(tok) > 32:
            continue
        if any(bad in tok for bad in ("仅为示例", "不限于此", "保持自洽", "证据里出现")):
            continue
        if tok not in out:
            out.append(tok)
    return out


def _extract_guidance(hint: str) -> str:
    """从原 hint 剥离结构化前缀（形态/单一单位/取值/典型取值）与模板注入句，保留给 LLM 看的自然语言判定依据。"""
    s = str(hint or "").strip()
    if not s:
        return ""
    s = _TEMPLATE_INJECT_RE.sub("", s)
    s = _SHAPE_RE.sub("", s)
    s = _UNIT_CLAUSE_RE.sub("", s)
    s = _VALUES_SECTION_RE.sub("", s)
    s = _TYPICAL_SECTION_RE.sub("", s)
    # 剥离渲染器会统一追加的尾句，避免重渲染时重复
    s = re.sub(r"(?:^|[；;。\n])\s*(?:范围规则|非数值仅允许|未明确/空白填)[^；;。\n]*", "", s)
    s = re.sub(r"^[；;。\s]+|[；;。\s]+$", "", s)
    s = re.sub(r"[；;]{2,}", "；", s)
    return _balance_parens(s)


def _sanitize_number_guidance(guidance: str, unit: str, unit_required: bool) -> str:
    """当数值属性强制带单位输出时，消除 guidance 中与单一单位矛盾的裸数示例或“保留原文数值”表述。"""
    s = str(guidance or "").strip()
    if not (s and unit and unit_required):
        return s
    s = _BARE_NUM_EXAMPLE_RE.sub("", s)
    s = re.sub(r"保留原文数值", f"统一换算为 {unit} 并带单位输出", s)
    s = re.sub(r"[，,]{2,}", "，", s)
    s = re.sub(r"^[，,；;。\s]+|[，,；;\s]+$", "", s)
    return _balance_parens(s)


def _clean_sample_number_candidates(
    raw_values: Sequence[Any],
    unit: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
) -> list[dict[str, Any]]:
    """对步骤 16 样本抽取的数值候选执行清洗门：去千分位、精度规整、量纲过滤、去重计数。"""
    counts: dict[str, int] = {}
    for raw in raw_values or []:
        s = str(raw or "").strip()
        if not s or s.lower() in UNKNOWN_SYNONYMS:
            continue
        s = _COMPARE_OP_RE.sub("", s)
        m_rng = _RANGE_VAL_RE.match(s)
        if m_rng:
            lo_s, hi_s = m_rng.group(1).replace(",", ""), m_rng.group(2).replace(",", "")
            try:
                lo_v, hi_v = float(lo_s), float(hi_s)
            except ValueError:
                continue
            if (min_val is not None and (lo_v < min_val or hi_v < min_val)) or (max_val is not None and (lo_v > max_val or hi_v > max_val)):
                continue
            if ("." in lo_s and len(lo_s.split(".", 1)[1]) > 2) or ("." in hi_s and len(hi_s.split(".", 1)[1]) > 2):
                continue
            lo_f = f"{int(lo_v)}" if lo_v.is_integer() else f"{lo_v:g}"
            hi_f = f"{int(hi_v)}" if hi_v.is_integer() else f"{hi_v:g}"
            tok = f"{lo_f}-{hi_f}{unit}" if unit else f"{lo_f}-{hi_f}"
            counts[tok] = counts.get(tok, 0) + 1
            continue
        m = _SINGLE_NUM_RE.match(s)
        if not m:
            continue
        num_str = m.group(1).replace(",", "")
        try:
            val = float(num_str)
        except ValueError:
            continue
        # 丢弃明显截断噪点（如 5,000mAh 被截成 0mAh）及超长浮点近似值
        if val <= 0 and unit in ("L", "ml", "mAh", "W", "g", "kg", "cm", "mm", "in"):
            continue
        if min_val is not None and val < min_val:
            continue
        if max_val is not None and val > max_val:
            continue
        # 过滤 oz 换算导致的 4+ 位小数噪点（如 3.193938L）
        if "." in num_str and len(num_str.split(".", 1)[1]) > 2:
            continue
        formatted_num = f"{int(val)}" if val.is_integer() else f"{val:g}"
        tok = f"{formatted_num}{unit}" if unit else formatted_num
        counts[tok] = counts.get(tok, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [{"value": k, "source": "sample", "count": v} for k, v in ranked[:12]]


def build_hint_schema(
    attr: Mapping[str, Any],
    *,
    rules_entry: Mapping[str, Any] | None = None,
    sample_values: Sequence[Any] | None = None,
    step17_values: Sequence[Any] | None = None,
    data_version: str = "",
) -> dict[str, Any]:
    """根据属性定义（name/hint）与可选样本/步骤17数据确定性构造 v1 `hint_schema`。"""
    name = str(attr.get("name") or "").strip()
    hint = str(attr.get("hint") or "").strip()
    kind, shape_raw = infer_kind_and_shape(name, hint)
    guidance = _extract_guidance(hint)

    na_allowed = "不适用" in hint
    schema: dict[str, Any] = {
        "version": SCHEMA_VERSION,
        "kind": kind,
        "shape_raw": shape_raw,
        "guidance": guidance,
        "unknown_values": list(DEFAULT_UNKNOWN_VALUES),
        "blank_policy": "to_unknown",
        "not_applicable": {"allowed": na_allowed, "policy": "keep" if na_allowed else "reject"},
        "typical_values": [],
        "typical_candidates": [],
        "provenance": {
            "generated_by": "step16",
            "source": "derived",
            "data_version": str(data_version or ""),
            "checked_at": _now_iso(),
        },
    }

    if kind == "number":
        m_u = _UNIT_RE.search(hint)
        raw_unit = m_u.group(1).strip() if m_u else ""
        # 去掉“（输出须带单位…）”等尾部说明
        raw_unit = re.split(r"[\s，,；;（(]", raw_unit, maxsplit=1)[0].strip()
        is_count = _is_count_attr_name(name)
        _PHYSICAL_CJK_UNITS = frozenset({"天", "日", "周", "月", "年", "时", "分", "秒", "米", "克", "斤", "两", "升", "瓦", "伏", "安", "度", "磅", "寸", "尺"})
        if is_count and raw_unit not in _PHYSICAL_CJK_UNITS and (
            raw_unit in _GENERIC_COUNT_UNITS or (len(raw_unit) == 1 and "\u4e00" <= raw_unit <= "\u9fff")
        ):
            unit = ""
            unit_kind = "dimensionless"
            unit_required = False
        else:
            unit = canonical_unit(raw_unit)
            if not unit:
                unit_kind = "dimensionless"
                unit_required = False
            elif "/" in unit:
                unit_kind = "compound"
                unit_required = True
            else:
                unit_kind = "simple"
                unit_required = True

        aliases = {k: v for k, v in UNIT_CANONICAL_ALIASES.items() if v == unit and k != unit}
        conversions = dict(UNIT_CONVERSION_TABLES.get(unit, {})) if unit else {}
        has_range_signal = bool(_RANGE_HINT_RE.search(hint))
        if step17_values and not has_range_signal:
            has_range_signal = any(_RANGE_VAL_RE.match(str(v or "").strip()) for v in step17_values)

        non_numeric: list[str] = _extract_non_numeric_allowed(hint)

        schema["guidance"] = _sanitize_number_guidance(schema["guidance"], unit, unit_required)
        schema["number"] = {
            "unit": unit,
            "unit_kind": unit_kind,
            "unit_required": unit_required,
            # 2026-12-21 对齐合并方案 §2.1：有目标单位的数值属性默认不允许裸数字输入；无量纲计数类允许
            "allow_unitless_input": not unit_required,
            "unit_aliases": aliases,
            "unit_conversions": conversions,
            "compare_ops": "strip",
            # 2026-12-21 合并修订：严禁默认 max；任何区间属性一律 keep + range_review_needed=True 待确认
            "range_mode": "keep",
            "range_review_needed": has_range_signal,
            "allow_range": True,
            "range_format": "{lo}-{hi}",
            "min": 0,
            "max": None,
            "allow_decimals": not is_count,
            "non_numeric_allowed": non_numeric,
        }
        if sample_values:
            # sample 典型值先入内部候选，不直接渲染进 hint
            schema["typical_candidates"] = _clean_sample_number_candidates(sample_values, unit, min_val=0)
        else:
            m_typ_num = _TYPICAL_SECTION_RE.search(hint)
            if m_typ_num:
                llm_raw_nums = _split_value_tokens(m_typ_num.group(1))
                cleaned_llm = _clean_sample_number_candidates(llm_raw_nums, unit, min_val=0)
                for item in cleaned_llm:
                    item["source"] = "llm"
                schema["typical_candidates"] = cleaned_llm
        if step17_values:
            counts: dict[str, int] = {}
            for v in step17_values:
                res = validate_value(v, schema)
                if res["ok"] and res["value"] not in schema["unknown_values"]:
                    counts[res["value"]] = counts.get(res["value"], 0) + 1
            schema["typical_values"] = [
                {"value": k, "source": "step17", "count": c}
                for k, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:12]
            ]

    elif kind in ("enum", "multi_enum"):
        allowed: list[str] = []
        from_example_only = False
        m_val = _VALUES_SECTION_RE.search(hint)
        if m_val:
            allowed = [t for t in _split_value_tokens(m_val.group(1)) if t not in DEFAULT_UNKNOWN_VALUES]
        if not allowed:
            m_typ = _TYPICAL_SECTION_RE.search(hint)
            if m_typ:
                allowed = [t for t in _split_value_tokens(m_typ.group(1)) if t not in DEFAULT_UNKNOWN_VALUES]
        if not allowed:
            m_from = _FROM_SELECT_RE.search(hint)
            if m_from:
                allowed = [t for t in _split_value_tokens(m_from.group(1)) if t not in DEFAULT_UNKNOWN_VALUES]
        if not allowed:
            m_ex = _EXAMPLE_LIST_RE.search(hint)
            if m_ex and ("、" in m_ex.group(1) or "/" in m_ex.group(1)):
                toks = [t for t in _split_value_tokens(m_ex.group(1)) if t not in DEFAULT_UNKNOWN_VALUES]
                if len(toks) >= 2:
                    allowed = toks
                    from_example_only = True
        if not allowed and isinstance(rules_entry, Mapping):
            params = rules_entry.get("params") or {}
            allowed = [
                str(v).strip() for v in (params.get("values") or [])
                if str(v).strip() and str(v).strip() not in DEFAULT_UNKNOWN_VALUES
            ]
        allowed = _filter_enum_allowed_values(allowed)

        has_compound_plus = any("+" in v for v in allowed)
        hint_open = bool(re.search(r"具体优先|上位词|不限于此|开放词表|包括但不限于|仅供参考|仅为示例", hint))
        # 颜色是全类目通用必选属性，真实商品颜色天然开放，不应因示例只列 5~6 色而闭集误拦
        is_universal_open = name == "颜色" or name.endswith("颜色")
        # v1 策略：含 `+` 复合拼接、仅来自“如/例如”示例、明确开放词表或通用开放属性设 open_vocab=True，避免误闭集阻断
        open_vocab = bool(hint_open or has_compound_plus or from_example_only or is_universal_open or not allowed)

        if kind == "enum":
            schema["enum"] = {
                "allowed_values": allowed,
                "open_vocab": open_vocab,
                "value_aliases": {},
            }
        else:
            schema["multi_enum"] = {
                "allowed_values": allowed,
                "open_vocab": open_vocab,
                "separator": "、",
                "ordered": True,
                "canonical_order": list(allowed),
                "dedupe": True,
                "max_items": None,
                "value_aliases": {},
            }

        if step17_values:
            counts = {}
            sep = "、" if kind == "multi_enum" else None
            for v in step17_values:
                s = str(v or "").strip()
                if not s or s in DEFAULT_UNKNOWN_VALUES or s == "不适用":
                    continue
                atoms = [p.strip() for p in s.split(sep) if p.strip()] if sep else [s]
                for atom in atoms:
                    if atom not in DEFAULT_UNKNOWN_VALUES:
                        counts[atom] = counts.get(atom, 0) + 1
            schema["typical_values"] = [
                {"value": k, "source": "step17", "count": c}
                for k, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:12]
            ]

    elif kind == "bool":
        schema["bool"] = {
            "true_value": "是",
            "false_value": "否",
            "unknown_value": "未明确",
            "absent_policy": "unknown",
            "negative_evidence_required": True,
        }

    else:
        normalizer = "size_lxwxh" if "尺寸" in shape_raw or "尺寸" in name else "trim"
        schema["text"] = {
            "normalizer": normalizer,
            "format": "L x W x H" if normalizer == "size_lxwxh" else None,
            "units_allowed": ["in", "cm"] if normalizer == "size_lxwxh" else [],
            "unit_required": normalizer == "size_lxwxh",
            "pattern": None,
            "examples": [],
        }

    return schema


def validate_hint_schema(schema: Any) -> list[str]:
    """校验 `hint_schema` 结构本身是否合法；返回错误列表（空表示合法）。"""
    errors: list[str] = []
    if not isinstance(schema, Mapping):
        return ["hint_schema 必须是对象"]
    if schema.get("version") != SCHEMA_VERSION:
        errors.append(f"hint_schema.version 必须为 {SCHEMA_VERSION}")
    kind = schema.get("kind")
    if kind not in VALID_KINDS:
        errors.append(f"hint_schema.kind 非法: {kind!r}")
        return errors
    bp = schema.get("blank_policy", "to_unknown")
    if bp not in VALID_BLANK_POLICIES:
        errors.append(f"blank_policy 非法（仅允许 {VALID_BLANK_POLICIES}）: {bp!r}")
    na = schema.get("not_applicable")
    if isinstance(na, Mapping):
        if na.get("policy") not in VALID_NA_POLICIES:
            errors.append(f"not_applicable.policy 非法（仅允许 {VALID_NA_POLICIES}）: {na.get('policy')!r}")
    if kind == "number":
        num = schema.get("number")
        if not isinstance(num, Mapping):
            errors.append("kind=number 缺少 number 子对象")
        else:
            if num.get("range_mode") not in VALID_RANGE_MODES:
                errors.append(f"number.range_mode 非法: {num.get('range_mode')!r}")
            if num.get("unit_kind") not in VALID_UNIT_KINDS:
                errors.append(f"number.unit_kind 非法: {num.get('unit_kind')!r}")
    elif kind == "enum":
        if not isinstance(schema.get("enum"), Mapping):
            errors.append("kind=enum 缺少 enum 子对象")
    elif kind == "multi_enum":
        if not isinstance(schema.get("multi_enum"), Mapping):
            errors.append("kind=multi_enum 缺少 multi_enum 子对象")
    elif kind == "bool":
        if not isinstance(schema.get("bool"), Mapping):
            errors.append("kind=bool 缺少 bool 子对象")
    return errors


def _format_num(val: float, allow_decimals: bool = True) -> str:
    if not allow_decimals or val.is_integer():
        return str(int(round(val)))
    return f"{round(val, 4):g}"


def _convert_number_unit(val: float, raw_unit: str, num_cfg: Mapping[str, Any]) -> tuple[float | None, str | None]:
    """仅当单位在 unit_aliases 或 unit_conversions 中唯一登记时执行无损换算。"""
    target_unit = str(num_cfg.get("unit") or "").strip()
    u = str(raw_unit or "").strip()
    if not u:
        return val, None
    if u == target_unit:
        return val, None
    aliases = num_cfg.get("unit_aliases") or {}
    if u in aliases and aliases[u] == target_unit:
        return val, f"unit_alias:{u}->{target_unit}"
    if u.lower() in aliases and aliases[u.lower()] == target_unit:
        return val, f"unit_alias:{u}->{target_unit}"
    conversions = num_cfg.get("unit_conversions") or {}
    factor = conversions.get(u)
    if factor is None:
        factor = conversions.get(u.lower())
    if isinstance(factor, (int, float)) and factor > 0:
        return val * float(factor), f"unit_convert:{u}->{target_unit}"
    return None, None


def validate_value(value: Any, schema: Mapping[str, Any]) -> dict[str, Any]:
    """对单个单元格值执行契约校验与 100% 无损自动规范化。

    绝不静默把量纲越界、未知单位或 OOV 改成「未明确」——一律标记 blocking=True 供报告展示。
    """
    kind = str(schema.get("kind") or "text")
    unknown_values = list(schema.get("unknown_values") or DEFAULT_UNKNOWN_VALUES)
    primary_unknown = unknown_values[0] if unknown_values else "未明确"
    blank_policy = str(schema.get("blank_policy") or "to_unknown")
    na_cfg = schema.get("not_applicable") or {"allowed": False, "policy": "reject"}

    raw_str = "" if value is None else str(value).strip()
    fixes: list[str] = []
    issues: list[str] = []

    if raw_str == "":
        if blank_policy == "to_unknown":
            return {"ok": True, "value": primary_unknown, "changed": value != primary_unknown,
                    "fixes": ["blank_to_unknown"], "issues": [], "blocking": False}
        return {"ok": False, "value": raw_str, "changed": False,
                "fixes": [], "issues": ["blank_rejected"], "blocking": True}

    if raw_str in unknown_values or raw_str.lower() in UNKNOWN_SYNONYMS:
        changed = raw_str != primary_unknown
        if changed:
            fixes.append(f"unknown_norm:{raw_str}->{primary_unknown}")
        return {"ok": True, "value": primary_unknown, "changed": changed,
                "fixes": fixes, "issues": [], "blocking": False}

    if raw_str == "不适用":
        if na_cfg.get("allowed"):
            return {"ok": True, "value": "不适用", "changed": False, "fixes": [], "issues": [], "blocking": False}
        na_policy = str(na_cfg.get("policy") or "reject")
        if na_policy == "to_unknown":
            return {"ok": True, "value": primary_unknown, "changed": True,
                    "fixes": ["na_to_unknown"], "issues": [], "blocking": False}
        if na_policy == "keep":
            return {"ok": True, "value": "不适用", "changed": False,
                    "fixes": [], "issues": ["not_applicable_warn"], "blocking": False}
        return {"ok": False, "value": raw_str, "changed": False,
                "fixes": [], "issues": ["not_applicable_disallowed"], "blocking": True}

    if kind == "number":
        num_cfg = schema.get("number") or {}
        non_numeric = list(num_cfg.get("non_numeric_allowed") or [])
        if raw_str in non_numeric:
            return {"ok": True, "value": raw_str, "changed": False, "fixes": [], "issues": [], "blocking": False}

        s = raw_str
        if num_cfg.get("compare_ops", "strip") == "strip":
            stripped = _COMPARE_OP_RE.sub("", s)
            if stripped != s:
                fixes.append("strip_compare_op")
                s = stripped

        unit = str(num_cfg.get("unit") or "").strip()
        unit_req = bool(num_cfg.get("unit_required", False))
        allow_dec = bool(num_cfg.get("allow_decimals", True))
        min_v = num_cfg.get("min")
        max_v = num_cfg.get("max")

        m_range = _RANGE_VAL_RE.match(s)
        if m_range:
            lo_raw, hi_raw, u_raw = m_range.group(1), m_range.group(2), (m_range.group(3) or "").strip()
            if "," in lo_raw or "," in hi_raw:
                fixes.append("strip_thousand_sep")
            lo = float(lo_raw.replace(",", ""))
            hi = float(hi_raw.replace(",", ""))
            if u_raw:
                lo_c, fix_u = _convert_number_unit(lo, u_raw, num_cfg)
                hi_c, _ = _convert_number_unit(hi, u_raw, num_cfg)
                if lo_c is None or hi_c is None:
                    return {"ok": False, "value": raw_str, "changed": False, "fixes": fixes,
                            "issues": [f"unknown_unit:{u_raw}"], "blocking": True}
                lo, hi = lo_c, hi_c
                if fix_u:
                    fixes.append(fix_u)
            elif unit_req and unit and not num_cfg.get("allow_unitless_input", True):
                return {"ok": False, "value": raw_str, "changed": False, "fixes": fixes,
                        "issues": ["missing_unit"], "blocking": True}
            elif unit_req and unit:
                fixes.append(f"append_unit:{unit}")

            if (min_v is not None and (lo < min_v or hi < min_v)) or (max_v is not None and (lo > max_v or hi > max_v)):
                return {"ok": False, "value": raw_str, "changed": False, "fixes": fixes,
                        "issues": [f"out_of_bounds:{lo}-{hi}"], "blocking": True}

            rmode = str(num_cfg.get("range_mode") or "keep")
            if rmode == "reject":
                return {"ok": False, "value": raw_str, "changed": False, "fixes": fixes,
                        "issues": ["range_rejected"], "blocking": True}
            if rmode == "max":
                chosen = max(lo, hi)
                out_val = f"{_format_num(chosen, allow_dec)}{unit if unit_req else ''}"
                fixes.append("range_max")
            elif rmode == "min":
                chosen = min(lo, hi)
                out_val = f"{_format_num(chosen, allow_dec)}{unit if unit_req else ''}"
                fixes.append("range_min")
            elif rmode == "mean":
                chosen = (lo + hi) / 2.0
                out_val = f"{_format_num(chosen, allow_dec)}{unit if unit_req else ''}"
                fixes.append("range_mean")
            else:
                fmt = str(num_cfg.get("range_format") or "{lo}-{hi}")
                out_val = fmt.format(lo=_format_num(lo, allow_dec), hi=_format_num(hi, allow_dec))
                if unit_req and unit:
                    out_val = f"{out_val}{unit}"
            return {"ok": True, "value": out_val, "changed": out_val != raw_str,
                    "fixes": fixes, "issues": [], "blocking": False}

        m_single = _SINGLE_NUM_RE.match(s)
        if not m_single:
            return {"ok": False, "value": raw_str, "changed": False, "fixes": fixes,
                    "issues": [f"non_numeric_disallowed:{raw_str}"], "blocking": True}
        num_raw, u_raw = m_single.group(1), (m_single.group(2) or "").strip()
        if "," in num_raw:
            fixes.append("strip_thousand_sep")
        val = float(num_raw.replace(",", ""))
        if u_raw:
            val_c, fix_u = _convert_number_unit(val, u_raw, num_cfg)
            if val_c is None:
                return {"ok": False, "value": raw_str, "changed": False, "fixes": fixes,
                        "issues": [f"unknown_unit:{u_raw}"], "blocking": True}
            val = val_c
            if fix_u:
                fixes.append(fix_u)
        elif unit_req and unit and not num_cfg.get("allow_unitless_input", True):
            return {"ok": False, "value": raw_str, "changed": False, "fixes": fixes,
                    "issues": ["missing_unit"], "blocking": True}
        elif unit_req and unit:
            fixes.append(f"append_unit:{unit}")

        if (min_v is not None and val < min_v) or (max_v is not None and val > max_v):
            return {"ok": False, "value": raw_str, "changed": False, "fixes": fixes,
                    "issues": [f"out_of_bounds:{val}"], "blocking": True}

        out_val = f"{_format_num(val, allow_dec)}{unit if unit_req else ''}"
        return {"ok": True, "value": out_val, "changed": out_val != raw_str,
                "fixes": fixes, "issues": [], "blocking": False}

    if kind == "enum":
        ecfg = schema.get("enum") or {}
        aliases = ecfg.get("value_aliases") or {}
        val = raw_str
        if val in aliases and aliases[val]:
            fixes.append(f"alias:{val}->{aliases[val]}")
            val = str(aliases[val])
        allowed = list(ecfg.get("allowed_values") or [])
        if allowed and val not in allowed and not ecfg.get("open_vocab", False):
            return {"ok": False, "value": val, "changed": val != raw_str, "fixes": fixes,
                    "issues": [f"oov:{val}"], "blocking": True}
        return {"ok": True, "value": val, "changed": val != raw_str, "fixes": fixes, "issues": [], "blocking": False}

    if kind == "multi_enum":
        mcfg = schema.get("multi_enum") or {}
        sep = str(mcfg.get("separator") or "、")
        aliases = mcfg.get("value_aliases") or {}
        allowed = list(mcfg.get("allowed_values") or [])
        order = list(mcfg.get("canonical_order") or allowed)
        open_vocab = bool(mcfg.get("open_vocab", False))

        raw_atoms = [p.strip() for p in raw_str.split(sep) if p.strip()]
        atoms: list[str] = []
        oov_atoms: list[str] = []
        for a in raw_atoms:
            mapped = a
            if a in aliases:
                target = aliases[a]
                if target is None:
                    fixes.append(f"drop_alias:{a}")
                    continue
                fixes.append(f"alias:{a}->{target}")
                mapped = str(target)
            if mcfg.get("dedupe", True) and mapped in atoms:
                fixes.append(f"dedupe:{mapped}")
                continue
            atoms.append(mapped)
            if allowed and mapped not in allowed and not open_vocab:
                oov_atoms.append(mapped)

        if mcfg.get("ordered", True) and order:
            rank = {v: i for i, v in enumerate(order)}
            sorted_atoms = sorted(atoms, key=lambda x: (rank.get(x, len(rank)), atoms.index(x)))
            if sorted_atoms != atoms:
                fixes.append("canonical_sort")
                atoms = sorted_atoms

        max_items = mcfg.get("max_items")
        if isinstance(max_items, int) and max_items > 0 and len(atoms) > max_items:
            issues.append(f"too_many_items:{len(atoms)}>{max_items}")

        out_val = sep.join(atoms) if atoms else primary_unknown
        if oov_atoms:
            issues.extend(f"oov:{a}" for a in oov_atoms)
            return {"ok": False, "value": out_val, "changed": out_val != raw_str,
                    "fixes": fixes, "issues": issues, "blocking": True}
        return {"ok": not issues, "value": out_val, "changed": out_val != raw_str,
                "fixes": fixes, "issues": issues, "blocking": bool(issues)}

    if kind == "bool":
        bcfg = schema.get("bool") or {}
        valid = {str(bcfg.get("true_value", "是")), str(bcfg.get("false_value", "否")),
                 str(bcfg.get("unknown_value", "未明确"))}
        if raw_str not in valid:
            return {"ok": False, "value": raw_str, "changed": False, "fixes": fixes,
                    "issues": [f"invalid_bool:{raw_str}"], "blocking": True}
        return {"ok": True, "value": raw_str, "changed": False, "fixes": fixes, "issues": [], "blocking": False}

    return {"ok": True, "value": raw_str, "changed": False, "fixes": fixes, "issues": [], "blocking": False}


def render_hint(attr: Mapping[str, Any]) -> str:
    """由 `hint_schema` 确定性渲染完整 `hint` 文本；v1 仅重渲染 number/enum/multi_enum，bool/text 保留原 hint。"""
    orig = str(attr.get("hint") or "").strip()
    schema = attr.get("hint_schema")
    if not isinstance(schema, Mapping):
        return orig
    kind = str(schema.get("kind") or "")
    if kind not in ("number", "enum", "multi_enum"):
        return orig

    parts: list[str] = []
    guidance = str(schema.get("guidance") or "").strip()
    unknown_str = "/".join(schema.get("unknown_values") or DEFAULT_UNKNOWN_VALUES)

    if kind == "number":
        ncfg = schema.get("number") or {}
        unit = str(ncfg.get("unit") or "").strip()
        unit_req = bool(ncfg.get("unit_required", False))
        parts.append("形态：数值")
        if unit and unit_req:
            parts.append(f"单一单位：{unit}（输出须带单位 {unit}）")
        else:
            parts.append("无量纲纯数字（不带单位）")
        if guidance:
            parts.append(guidance)
        rmode = str(ncfg.get("range_mode") or "keep")
        rmode_label = {
            "keep": "保留区间（如 lo-hi）",
            "max": "区间取最大值",
            "min": "区间取最小值",
            "mean": "区间取均值",
            "reject": "不允许区间",
        }.get(rmode, "保留区间")
        parts.append(f"范围规则：{rmode_label}")
        non_num = ncfg.get("non_numeric_allowed") or []
        if non_num:
            parts.append("非数值仅允许：" + " / ".join(str(x) for x in non_num))
        parts.append(f"未明确/空白填{unknown_str}")
        # 仅渲染经过验证的 typical_values（source=step17/manual），绝不把未清洗 sample 噪声拼进 hint
        verified_typ = [
            str(t.get("value")) for t in (schema.get("typical_values") or [])
            if isinstance(t, Mapping) and t.get("value") and t.get("source") in ("step17", "manual")
        ]
        if verified_typ:
            parts.append("典型取值：" + " / ".join(verified_typ[:10]))

    elif kind == "enum":
        ecfg = schema.get("enum") or {}
        parts.append("形态：单选")
        if guidance:
            parts.append(guidance)
        allowed = [str(v) for v in (ecfg.get("allowed_values") or []) if str(v).strip()]
        if allowed:
            label = "参考取值" if ecfg.get("open_vocab") else "取值"
            parts.append(f"{label}：" + " / ".join(allowed))
        parts.append(f"未明确/空白填{unknown_str}")

    elif kind == "multi_enum":
        mcfg = schema.get("multi_enum") or {}
        sep = str(mcfg.get("separator") or "、")
        parts.append(f"形态：多选（多值用「{sep}」分隔）")
        if guidance:
            parts.append(guidance)
        allowed = [str(v) for v in (mcfg.get("allowed_values") or []) if str(v).strip()]
        if allowed:
            label = "参考取值" if mcfg.get("open_vocab") else "取值"
            parts.append(f"{label}：" + " / ".join(allowed))
        parts.append(f"未明确/空白填{unknown_str}")

    return _balance_parens("；".join(p.strip("；; ") for p in parts if p.strip("；; ")))


def render_hint_short(attr: Mapping[str, Any]) -> str:
    """由 `hint_schema` 机械生成 `hint_short`（保留形态、单位/取值/范围核心契约，不走 LLM 压缩）。"""
    schema = attr.get("hint_schema")
    if not isinstance(schema, Mapping):
        return str(attr.get("hint_short") or "").strip()
    kind = str(schema.get("kind") or "")
    if kind == "number":
        ncfg = schema.get("number") or {}
        unit = str(ncfg.get("unit") or "").strip()
        unit_desc = f"单位{unit}" if (unit and ncfg.get("unit_required")) else "纯数字"
        rmode = str(ncfg.get("range_mode") or "keep")
        rmode_txt = {"keep": "保留区间", "max": "区间取大", "min": "区间取小", "mean": "区间取均", "reject": "禁区间"}.get(rmode, "")
        non_num = ncfg.get("non_numeric_allowed") or []
        extra = f"；允许{'/'.join(non_num)}" if non_num else ""
        return f"数值({unit_desc}，{rmode_txt}{extra}；缺失填未明确)"[:80]
    if kind == "enum":
        ecfg = schema.get("enum") or {}
        vals = [str(v) for v in (ecfg.get("allowed_values") or [])[:6]]
        mode = "开放" if ecfg.get("open_vocab") else "闭集"
        preview = "/".join(vals) + ("等" if len(ecfg.get("allowed_values") or []) > 6 else "")
        return f"单选({mode}：{preview or '按文本'}；缺失填未明确)"[:80]
    if kind == "multi_enum":
        mcfg = schema.get("multi_enum") or {}
        vals = [str(v) for v in (mcfg.get("allowed_values") or [])[:6]]
        mode = "开放" if mcfg.get("open_vocab") else "闭集"
        sep = str(mcfg.get("separator") or "、")
        preview = "/".join(vals) + ("等" if len(mcfg.get("allowed_values") or []) > 6 else "")
        return f"多选({mode}，{sep}分隔：{preview or '按文本'}；缺失填未明确)"[:80]
    return str(attr.get("hint_short") or "").strip()


def derive_rules_entry(attr: Mapping[str, Any], existing_rule: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """从 `hint_schema` 单向派生单条 rules.json 属性项（保留未受控字段，绝不反向改 schema）。"""
    name = str(attr.get("name") or "").strip()
    out = copy.deepcopy(dict(existing_rule or {"name": name, "rule": "enum", "params": {}}))
    out["name"] = name
    params = out.setdefault("params", {})
    schema = attr.get("hint_schema")
    if not isinstance(schema, Mapping):
        return out

    kind = str(schema.get("kind") or "")
    unknowns = list(schema.get("unknown_values") or DEFAULT_UNKNOWN_VALUES)

    if kind == "number":
        ncfg = schema.get("number") or {}
        out["rule"] = "numeric"
        params["unit"] = str(ncfg.get("unit") or "")
        params["unit_required"] = bool(ncfg.get("unit_required", False))
        params["range_mode"] = str(ncfg.get("range_mode") or "keep")
        if ncfg.get("non_numeric_allowed"):
            params["non_numeric_allowed"] = list(ncfg["non_numeric_allowed"])
    elif kind == "enum":
        ecfg = schema.get("enum") or {}
        out["rule"] = "enum"
        out["vocab_policy"] = "open" if ecfg.get("open_vocab") else "closed"
        params["vocab_policy"] = out["vocab_policy"]
        allowed = [str(v) for v in (ecfg.get("allowed_values") or []) if str(v).strip()]
        if allowed:
            params["values"] = list(dict.fromkeys(allowed + unknowns))
        if ecfg.get("value_aliases"):
            params["value_aliases"] = dict(ecfg["value_aliases"])
    elif kind == "multi_enum":
        mcfg = schema.get("multi_enum") or {}
        out["rule"] = "multi"
        out["value_shape"] = "multi"
        out["vocab_policy"] = "open" if mcfg.get("open_vocab") else "closed"
        params["vocab_policy"] = out["vocab_policy"]
        params["join_sep"] = str(mcfg.get("separator") or "、")
        allowed = [str(v) for v in (mcfg.get("allowed_values") or []) if str(v).strip()]
        if allowed:
            params["values"] = list(dict.fromkeys(allowed + unknowns))
        if mcfg.get("canonical_order"):
            params["canonical_order"] = list(mcfg["canonical_order"])
        if mcfg.get("value_aliases"):
            params["value_aliases"] = dict(mcfg["value_aliases"])
    elif kind == "bool":
        bcfg = schema.get("bool") or {}
        out["rule"] = "enum"
        out["vocab_policy"] = "closed"
        params["vocab_policy"] = "closed"
        params["values"] = [
            str(bcfg.get("true_value", "是")),
            str(bcfg.get("false_value", "否")),
            str(bcfg.get("unknown_value", "未明确")),
        ]
    elif kind == "text":
        tcfg = schema.get("text") or {}
        out["vocab_policy"] = "open"
        params["vocab_policy"] = "open"
        if tcfg.get("normalizer") == "size_lxwxh":
            out["rule"] = "open"
            params.pop("values", None)
            params["normalizer"] = "size_lxwxh"
    return out


def compute_semantic_sha256(spec: Mapping[str, Any] | None) -> str:
    """计算属性集的语义指纹：仅包含会影响步骤 17 标注语义的字段。

    非破坏性更新（hint / hint_short / guidance / typical_values / provenance）不改变该哈希，
    从而允许步骤 18 区分“渲染/提示更新（无需重跑 17）”与“语义变更（必须重跑 17）”。
    """
    if not isinstance(spec, Mapping):
        return ""
    attrs_payload: list[dict[str, Any]] = []
    for entry in spec.get("attributes") or []:
        if not isinstance(entry, Mapping):
            continue
        item: dict[str, Any] = {"name": str(entry.get("name") or "")}
        if entry.get("group_members"):
            item["group_members"] = [
                str(c.get("name") or "") for c in entry.get("group_members") or [] if isinstance(c, Mapping)
            ]
        hs = entry.get("hint_schema")
        if isinstance(hs, Mapping):
            sem_hs: dict[str, Any] = {
                "version": hs.get("version"),
                "kind": hs.get("kind"),
                "unknown_values": hs.get("unknown_values"),
                "blank_policy": hs.get("blank_policy"),
                "not_applicable": hs.get("not_applicable"),
            }
            for sub_k in ("number", "enum", "multi_enum", "bool", "text"):
                if isinstance(hs.get(sub_k), Mapping):
                    sub = dict(hs[sub_k])
                    # examples / range_review_needed 不属于最终语义定义
                    sub.pop("examples", None)
                    sem_hs[sub_k] = sub
            item["hint_schema"] = sem_hs
        attrs_payload.append(item)

    payload = {
        "attributes": attrs_payload,
        "cross_checks": spec.get("cross_checks") if isinstance(spec.get("cross_checks"), Mapping) else None,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def ensure_attr_hint_schema(
    attr: dict[str, Any],
    *,
    previous_attr: Mapping[str, Any] | None = None,
    rules_entry: Mapping[str, Any] | None = None,
    sample_values: Sequence[Any] | None = None,
    data_version: str = "",
    render: bool = True,
) -> dict[str, Any]:
    """为单个属性补齐/继承 `hint_schema`，并按需机械渲染 `hint`/`hint_short`。"""
    out = dict(attr)
    prev_hs = (previous_attr or {}).get("hint_schema") if isinstance(previous_attr, Mapping) else None
    cur_hs = out.get("hint_schema")

    if isinstance(cur_hs, Mapping) and not validate_hint_schema(cur_hs):
        hs = copy.deepcopy(dict(cur_hs))
    elif isinstance(prev_hs, Mapping) and not validate_hint_schema(prev_hs) and (
        (prev_hs.get("provenance") or {}).get("source") == "manual"
    ):
        hs = copy.deepcopy(dict(prev_hs))
    else:
        hs = build_hint_schema(
            out,
            rules_entry=rules_entry,
            sample_values=sample_values,
            data_version=data_version,
        )

    out["hint_schema"] = hs
    if render and hs.get("kind") in ("number", "enum", "multi_enum"):
        if out.get("source") != "manual":
            rendered = render_hint(out)
            if rendered:
                out["hint"] = rendered
        rendered_short = render_hint_short(out)
        if rendered_short:
            out["hint_short"] = rendered_short
    return out


def build_acceptance_report(
    spec: Mapping[str, Any],
    *,
    rules: Mapping[str, Any] | None = None,
    deliverable: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """生成 `16_产品属性标注/hint_schema验收报告.json`：汇总异常项、阻断项、rules diff 与跨属性冲突。"""
    from tools.attr_stability.cross_checks import (
        archived_invalid_cross_checks,
        check_rows,
        find_invalid_cross_check_refs,
        load_cross_checks,
    )
    from tools.attr_stability.definition_review import definition_findings

    rules_by_name = {
        str(r.get("name") or ""): r
        for r in ((rules or {}).get("attributes") or [])
        if isinstance(r, Mapping) and r.get("name")
    }
    attr_reports: list[dict[str, Any]] = []
    blocking_total = 0
    review_needed_attrs: list[str] = []
    rules_diff_attrs: list[str] = []
    zero_candidate_number_attrs: list[str] = []
    quality_warning_attrs: list[str] = []

    for entry in spec.get("attributes") or []:
        if not isinstance(entry, Mapping):
            continue
        name = str(entry.get("name") or "")
        hs = entry.get("hint_schema")
        schema_errors = validate_hint_schema(hs) if isinstance(hs, Mapping) else ["missing_hint_schema"]
        is_zero_cand_num = bool(
            isinstance(hs, Mapping)
            and hs.get("kind") == "number"
            and not (hs.get("typical_candidates") or [])
            and not (hs.get("typical_values") or [])
        )
        if is_zero_cand_num:
            zero_candidate_number_attrs.append(name)
        def_finds = definition_findings([dict(entry)])
        q_warnings = [
            f"{iss.get('类型', '')}: {iss.get('原因', '')}".strip(": ")
            for f in def_finds
            for iss in (f.get("问题") or [])
            if isinstance(iss, Mapping)
        ]
        if q_warnings:
            quality_warning_attrs.append(name)
        item: dict[str, Any] = {
            "name": name,
            "kind": (hs or {}).get("kind") if isinstance(hs, Mapping) else "",
            "schema_errors": schema_errors,
            "quality_warnings": q_warnings,
            "range_review_needed": bool(
                isinstance(hs, Mapping) and isinstance(hs.get("number"), Mapping)
                and hs["number"].get("range_review_needed")
            ),
            "zero_candidate_number": is_zero_cand_num,
            "rules_diff": False,
            "deliverable_checked": 0,
            "blank_count": 0,
            "not_applicable_count": 0,
            "auto_fixed_count": 0,
            "blocking_count": len(schema_errors),
            "blocking_samples": [],
        }
        if item["range_review_needed"]:
            review_needed_attrs.append(name)

        if isinstance(hs, Mapping) and not schema_errors:
            if name in rules_by_name:
                expected_rule = derive_rules_entry(entry, rules_by_name[name])
                if expected_rule != rules_by_name[name]:
                    item["rules_diff"] = True
                    rules_diff_attrs.append(name)

            if deliverable:
                for row in deliverable:
                    row_attrs = row.get("attributes") if isinstance(row, Mapping) else None
                    if not isinstance(row_attrs, Mapping) or name not in row_attrs:
                        continue
                    raw_val = row_attrs.get(name)
                    item["deliverable_checked"] += 1
                    if raw_val is None or str(raw_val).strip() == "":
                        item["blank_count"] += 1
                    if str(raw_val or "").strip() == "不适用":
                        item["not_applicable_count"] += 1
                    res = validate_value(raw_val, hs)
                    if res["changed"] and res["ok"]:
                        item["auto_fixed_count"] += 1
                    if res["blocking"]:
                        item["blocking_count"] += 1
                        if len(item["blocking_samples"]) < 5:
                            item["blocking_samples"].append({
                                "xl_row": row.get("xl_row"),
                                "value": str(raw_val or ""),
                                "issues": res["issues"],
                            })

        blocking_total += item["blocking_count"]
        attr_reports.append(item)

    valid_names = {item["name"] for item in attr_reports if item.get("name")}
    invalid_xc_refs = find_invalid_cross_check_refs(rules if rules is not None else spec, valid_names)
    archived_xc_refs = archived_invalid_cross_checks(rules if rules is not None else spec)
    blocking_total += len(invalid_xc_refs)

    cross_conflicts: list[dict[str, Any]] = []
    if deliverable:
        decl = load_cross_checks(spec) or load_cross_checks(rules)
        if decl:
            cross_conflicts = check_rows(deliverable, decl)

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": _now_iso(),
        "cat": str(spec.get("cat") or ""),
        "semantic_sha256": compute_semantic_sha256(spec),
        "summary": {
            "total_attributes": len(attr_reports),
            "blocking_total": blocking_total,
            "range_review_needed_count": len(review_needed_attrs),
            "range_review_needed_attrs": review_needed_attrs,
            "zero_candidate_number_count": len(zero_candidate_number_attrs),
            "zero_candidate_number_attrs": zero_candidate_number_attrs,
            "rules_diff_count": len(rules_diff_attrs),
            "rules_diff_attrs": rules_diff_attrs,
            "cross_attribute_conflicts": len(cross_conflicts),
            "quality_warning_count": len(quality_warning_attrs),
            "quality_warning_attrs": quality_warning_attrs,
            "invalid_cross_check_count": len(invalid_xc_refs),
            "archived_invalid_cross_check_count": len(archived_xc_refs),
        },
        "attributes": attr_reports,
        "cross_conflicts": cross_conflicts[:100],
        "invalid_cross_check_refs": invalid_xc_refs[:100],
        "archived_invalid_cross_checks": archived_xc_refs[:100],
    }


def post_step17_screen_and_report(
    cat_root: Any,
    spec: Mapping[str, Any],
    rules_path: Any,
    deliverable: Sequence[Mapping[str, Any]],
    *,
    log: Any = None,
) -> dict[str, Any]:
    """步骤17 产出新 deliverable 后自动闭环：
    1) 用新 deliverable 回检 16_产品属性标注/跨属性约束建议.json 中待复验且静态自洽的候选，
       分开记录「验证结果（适用行数/违反行数）」与「是否已写入 rules」；
       在 spec_lock 内重读最新 rules.json、校验人工锁、幂等合入并先写 rules，成功后再更新建议文件；
    2) 用新 deliverable 重跑 build_acceptance_report 刷新 16_产品属性标注/hint_schema验收报告.json。
    """
    from pathlib import Path
    from tools.attr_stability.cross_checks import check_rows, rule_applicable
    from tools.attr_stability.spec_io import spec_lock, write_json_atomic

    root = Path(cat_root)
    sug_dir = root / "16_产品属性标注"
    sug_path = sug_dir / "跨属性约束建议.json"
    rpath = Path(rules_path) if rules_path else None
    rules_obj: dict[str, Any] | None = None

    promoted: list[dict[str, Any]] = []
    suspect_cnt = 0
    insufficient_cnt = 0
    locked_skipped_cnt = 0

    if deliverable and sug_path.is_file() and rpath is not None and rpath.is_file():
        try:
            sug_data = json.loads(sug_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            sug_data = None
        cands = sug_data.get("候选") if isinstance(sug_data, dict) and isinstance(sug_data.get("候选"), list) else []
        if cands:
            verified_ok: list[tuple[dict[str, Any], dict[str, Any]]] = []
            changed_sug = False
            for rec in cands:
                if not isinstance(rec, dict):
                    continue
                lbl = str(rec.get("校验") or "")
                already_written = bool(rec.get("已写入规则"))
                needs_screen = (
                    not already_written
                    and rec.get("静态自洽") is not False
                    and (
                        lbl.startswith("未过检")
                        or lbl.startswith("步骤17回检证据不足")
                        or (lbl.startswith("步骤17回检OK") and not already_written)
                    )
                )
                if not needs_screen:
                    continue
                if not isinstance(rec.get("左"), dict) or not isinstance(rec.get("右"), dict):
                    continue
                rule_item = {k: v for k, v in rec.items() if k in ("说明", "左", "右")}
                applicable = [
                    r for r in deliverable
                    if isinstance(r.get("attributes"), Mapping) and rule_applicable(r["attributes"], rule_item)
                ]
                rec["步骤17适用行数"] = len(applicable)
                if not applicable:
                    rec["步骤17违反行数"] = 0
                    rec["已写入规则"] = False
                    rec["校验"] = "步骤17回检证据不足(0 适用行，待下轮复验)"
                    insufficient_cnt += 1
                    changed_sug = True
                    continue
                hits = check_rows(applicable, {"互斥": [rule_item]})
                rec["步骤17违反行数"] = len(hits)
                if hits:
                    rec["已写入规则"] = False
                    rec["校验"] = f"步骤17回检疑似误报({len(hits)} 命中)"
                    suspect_cnt += 1
                    changed_sug = True
                else:
                    verified_ok.append((rec, rule_item))
                    changed_sug = True

            # 在 spec_lock 内重读最新 rules.json，检查人工锁，先写 rules，成功后再标记「已写入规则」落盘建议文件
            if verified_ok:
                with spec_lock(root):
                    rules_obj = json.loads(rpath.read_text(encoding="utf-8-sig"))
                    existing_xc = rules_obj.get("cross_checks") if isinstance(rules_obj.get("cross_checks"), dict) else {}
                    locked = (
                        existing_xc.get("_锁定") is True
                        or str(existing_xc.get("_来源") or "").strip() == "人工"
                    )
                    if locked:
                        for rec, _item in verified_ok:
                            rec["已写入规则"] = False
                            rec["校验"] = "步骤17回检OK(0 命中，人工锁定未覆盖rules)"
                            locked_skipped_cnt += 1
                    else:
                        cur_list = list(existing_xc.get("互斥") or []) if isinstance(existing_xc.get("互斥"), list) else []
                        seen_sigs = {
                            json.dumps({"左": x.get("左"), "右": x.get("右")}, ensure_ascii=False, sort_keys=True)
                            for x in cur_list if isinstance(x, dict)
                        }
                        added = 0
                        for _rec, item in verified_ok:
                            sig = json.dumps({"左": item.get("左"), "右": item.get("右")}, ensure_ascii=False, sort_keys=True)
                            if sig not in seen_sigs:
                                seen_sigs.add(sig)
                                cur_list.append(item)
                                added += 1
                            promoted.append(item)
                        if added > 0:
                            rules_obj["cross_checks"] = {
                                "_来源": existing_xc.get("_来源") or "步骤16自动生成+步骤17交付回检",
                                "_说明": existing_xc.get("_说明") or "跨属性互斥约束（经步骤17实际交付0命中回检采纳）。",
                                "互斥": cur_list,
                            }
                            write_json_atomic(rpath, rules_obj)
                        for rec, _item in verified_ok:
                            rec["已写入规则"] = True
                            rec["校验"] = "步骤17回检OK(0 命中)"
                        if callable(log) and added > 0:
                            log(
                                f"步骤17跨属性约束回检闭环: 采纳 {added} 条 0 命中约束写入 {rpath.name}"
                                f"（疑似误报 {suspect_cnt} 条 · 证据不足 {insufficient_cnt} 条）"
                            )

            if changed_sug:
                sug_data["步骤17回检行数"] = len(deliverable)
                sug_data["步骤17回检时间"] = _now_iso()
                write_json_atomic(sug_path, sug_data)

    if rules_obj is None and rpath and rpath.is_file():
        try:
            rules_obj = json.loads(rpath.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            rules_obj = None

    report = build_acceptance_report(spec, rules=rules_obj, deliverable=deliverable)
    try:
        sug_dir.mkdir(parents=True, exist_ok=True)
        write_json_atomic(sug_dir / "hint_schema验收报告.json", report)
        if callable(log):
            s = report.get("summary") or {}
            log(
                f"hint_schema验收报告已用步骤17交付刷新({len(deliverable)} 行): "
                f"blocking={s.get('blocking_total', 0)} · cross_conflicts={s.get('cross_attribute_conflicts', 0)}"
            )
    except OSError:
        pass
    return {
        "promoted_count": len(promoted),
        "suspect_count": suspect_cnt,
        "insufficient_count": insufficient_cnt,
        "locked_skipped_count": locked_skipped_cnt,
        "report": report,
    }


# ---------------------------------------------------------------- 属性合并升级（3路召回 + 结构化合并 + 硬护栏）
_BOOL_PREFIX_RE = re.compile(r"^(?:是否带|是否有|是否支持|是否具备|是否可|是否|有无)")
_BOOL_SUFFIX_RE = re.compile(r"(?:功能|设计|结构|模式|互联|控制|保护|能力|系统)$")
_ZH_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]{2,4}")
_EN_PHRASE_RE = re.compile(r"\b[a-z][a-z0-9-]{1,20}(?:\s+[a-z0-9-]{2,20}){0,2}\b", re.I)
_MERGE_STOPWORDS = frozenset({
    "标题", "五点", "描述", "填写", "明确", "未明", "判定", "依据", "方式", "类型", "结构",
    "功能", "设计", "材质", "支持", "显示", "控制", "是否", "有无", "商品", "产品", "整机",
    "部件", "多值", "顿号", "分隔", "允许", "保留", "区间", "范围", "规则", "输出", "单位",
    "单一", "形态", "数值", "单选", "多选", "布尔", "文本", "参考", "取值", "典型", "空白",
    "常见", "实际", "具体", "优先", "说明", "使用", "适用", "主要", "核心", "附加", "数量",
    "with", "from", "that", "this", "only", "when", "none", "true", "false", "unit", "type",
})


def _attr_kind(attr: Mapping[str, Any]) -> str:
    hs = attr.get("hint_schema")
    if isinstance(hs, Mapping) and hs.get("kind") in VALID_KINDS:
        return str(hs["kind"])
    k, _ = infer_kind_and_shape(str(attr.get("name") or ""), str(attr.get("hint") or ""))
    return k


def _attr_allowed_values(attr: Mapping[str, Any]) -> list[str]:
    hs = attr.get("hint_schema")
    if not isinstance(hs, Mapping):
        return []
    kind = str(hs.get("kind") or "")
    sub = hs.get(kind) if kind in ("enum", "multi_enum") else None
    if not isinstance(sub, Mapping):
        return []
    return [str(v).strip() for v in (sub.get("allowed_values") or []) if str(v).strip() and str(v).strip() not in DEFAULT_UNKNOWN_VALUES]


def units_compatible_for_merge(attr_a: Mapping[str, Any], attr_b: Mapping[str, Any]) -> bool:
    """硬护栏：数值属性只能与同量纲数值属性合并；text 杂项不得与 enum/multi_enum/bool 自动合并。"""
    ka, kb = _attr_kind(attr_a), _attr_kind(attr_b)
    if ka == "text" or kb == "text":
        return ka == kb
    if ka == "number" or kb == "number":
        if ka != kb:
            return False
        na = ((attr_a.get("hint_schema") or {}).get("number") or {}) if isinstance(attr_a.get("hint_schema"), Mapping) else {}
        nb = ((attr_b.get("hint_schema") or {}).get("number") or {}) if isinstance(attr_b.get("hint_schema"), Mapping) else {}
        ua = canonical_unit(str(na.get("unit") or ""))
        ub = canonical_unit(str(nb.get("unit") or ""))
        if ua == ub:
            return True
        if not ua or not ub:
            return False
        ca = na.get("unit_conversions") or UNIT_CONVERSION_TABLES.get(ua, {})
        cb = nb.get("unit_conversions") or UNIT_CONVERSION_TABLES.get(ub, {})
        return (ub in ca) or (ua in cb)
    return True


def _bool_stem_tokens(name: str) -> list[str]:
    core = _BOOL_PREFIX_RE.sub("", str(name or "").strip())
    core = _BOOL_SUFFIX_RE.sub("", core).strip()
    if len(core) < 2:
        return []
    toks = [core]
    # 抽英文缩写（如 APP / UVC / WiFi / LED）及 2 字核心词干（如 水位 / 杀菌 / 感应 / 过滤）
    for m in re.findall(r"[A-Za-z]{2,12}", core):
        if m.lower() not in _MERGE_STOPWORDS and m not in toks:
            toks.append(m)
    if len(core) >= 3 and re.fullmatch(r"[\u4e00-\u9fff]+", core):
        p2 = core[:2]
        if p2 not in _MERGE_STOPWORDS and p2 not in toks:
            toks.append(p2)
    return [t for t in toks if len(t) >= 2 and t.lower() not in _MERGE_STOPWORDS]


def _distinctive_terms(attr: Mapping[str, Any]) -> set[str]:
    name = str(attr.get("name") or "")
    hs = attr.get("hint_schema")
    guidance = str(hs.get("guidance") or "") if isinstance(hs, Mapping) else str(attr.get("hint") or "")
    text = f"{name} {guidance}"
    out: set[str] = set()
    for t in _ZH_TOKEN_RE.findall(name):
        if t not in _MERGE_STOPWORDS:
            out.add(t)
    for m in _EN_PHRASE_RE.findall(text):
        ml = m.strip().lower()
        if len(ml) >= 5 and " " in ml and ml not in _MERGE_STOPWORDS:
            out.add(ml)
    return out


def find_schema_overlap_pairs(
    attrs: Sequence[Mapping[str, Any]],
    *,
    max_pairs: int = 60,
) -> list[dict[str, Any]]:
    """3 路联合召回可能重叠的属性对（0-LLM，跨类目通用）：
    1) value_overlap: enum/multi_enum 的 allowed_values 交集 >= 2 或 Jaccard >= 0.30；
    2) bool_enum_pair: 布尔开关词干命中非布尔属性名或 allowed_values；
    3) distinctive_terms: 属性名/guidance 共用高区分度中英文词（df <= 2）。
    """
    valid = [a for a in attrs if isinstance(a, Mapping) and str(a.get("name") or "").strip()]
    if len(valid) < 2:
        return []

    terms_by: dict[str, set[str]] = {}
    df: dict[str, int] = {}
    for a in valid:
        nm = str(a["name"]).strip()
        ts = _distinctive_terms(a)
        terms_by[nm] = ts
        for t in ts:
            df[t] = df.get(t, 0) + 1

    pair_map: dict[tuple[str, str], dict[str, Any]] = {}

    def _add(a_name: str, b_name: str, channel: str, evidence: list[str], score: int) -> None:
        key = (a_name, b_name) if a_name < b_name else (b_name, a_name)
        entry = pair_map.setdefault(key, {
            "a": key[0], "b": key[1], "channels": [], "evidence": [], "score": 0,
        })
        if channel not in entry["channels"]:
            entry["channels"].append(channel)
        for ev in evidence:
            if ev not in entry["evidence"]:
                entry["evidence"].append(ev)
        entry["score"] += score

    for i in range(len(valid)):
        ai = valid[i]
        ni = str(ai["name"]).strip()
        ki = _attr_kind(ai)
        vi = set(_attr_allowed_values(ai))
        mi = bool(ai.get("source") == "manual" or ai.get("modified"))

        for j in range(i + 1, len(valid)):
            aj = valid[j]
            nj = str(aj["name"]).strip()
            kj = _attr_kind(aj)
            vj = set(_attr_allowed_values(aj))
            mj = bool(aj.get("source") == "manual" or aj.get("modified"))

            if mi and mj:
                continue
            if not units_compatible_for_merge(ai, aj):
                continue

            # 路 1：结构化取值交集
            if ki in ("enum", "multi_enum") and kj in ("enum", "multi_enum") and vi and vj:
                shared_v = sorted(vi & vj)
                union_n = len(vi | vj)
                jacc = (len(shared_v) / union_n) if union_n else 0.0
                if len(shared_v) >= 2 or jacc >= 0.30:
                    _add(ni, nj, "value_overlap", shared_v[:6], 30 + len(shared_v) * 5)

            # 路 2：布尔 ↔ 枚举/多选跨形态配对
            if (ki == "bool" and kj in ("enum", "multi_enum")) or (kj == "bool" and ki in ("enum", "multi_enum")):
                b_name, e_name, e_vals = (ni, nj, vj) if ki == "bool" else (nj, ni, vi)
                stems = _bool_stem_tokens(b_name)
                e_haystack = (e_name + " " + " ".join(e_vals)).lower()
                hits = [st for st in stems if st.lower() in e_haystack]
                if hits:
                    _add(ni, nj, "bool_enum_pair", hits[:4], 25 + len(hits) * 5)

            # 路 3：高区分度中英文词
            shared_t = sorted(t for t in (terms_by[ni] & terms_by[nj]) if df.get(t, 0) <= 2)
            if shared_t:
                _add(ni, nj, "distinctive_terms", shared_t[:6], 10 + len(shared_t) * 3)

            # 路 4：同量纲数值属性名称包含或共享核心词干（如 电池续航时长 ↔ 单次充电续航时长）
            if ki == "number" and kj == "number":
                ni_zh = "".join(re.findall(r"[\u4e00-\u9fff]+", ni))
                nj_zh = "".join(re.findall(r"[\u4e00-\u9fff]+", nj))
                if len(ni_zh) >= 2 and len(nj_zh) >= 2:
                    if ni_zh in nj_zh or nj_zh in ni_zh:
                        _add(ni, nj, "numeric_name_overlap", [min(ni_zh, nj_zh, key=len)], 30)
                    else:
                        # 共享 >=3 字连续中文子串（如 续航时长 / 过滤层级）
                        shorter, longer = (ni_zh, nj_zh) if len(ni_zh) <= len(nj_zh) else (nj_zh, ni_zh)
                        hit_sub = ""
                        for length in range(len(shorter), 2, -1):
                            for st in range(0, len(shorter) - length + 1):
                                sub = shorter[st:st + length]
                                if sub in longer and sub not in _MERGE_STOPWORDS:
                                    hit_sub = sub
                                    break
                            if hit_sub:
                                break
                        if hit_sub:
                            _add(ni, nj, "numeric_name_overlap", [hit_sub], 28)

    ranked = sorted(pair_map.values(), key=lambda x: (-x["score"], x["a"], x["b"]))
    return ranked[:max_pairs]


def merge_attr_schemas(keep_attr: Mapping[str, Any], drop_attr: Mapping[str, Any]) -> dict[str, Any]:
    """按 `hint_schema` 结构化合并两个属性（drop 并入 keep），并机械重渲染 hint / hint_short。"""
    ka = copy.deepcopy(dict(keep_attr))
    da = copy.deepcopy(dict(drop_attr))

    # 布尔与非布尔合并时，一律保留非布尔属性
    if _attr_kind(ka) == "bool" and _attr_kind(da) != "bool":
        ka, da = da, ka

    k_name = str(ka.get("name") or "").strip()
    d_name = str(da.get("name") or "").strip()
    ka["runs"] = max(int(ka.get("runs") or 0), int(da.get("runs") or 0))

    aliases: list[str] = []
    for src in (ka.get("aliases") or [], da.get("aliases") or [], [d_name]):
        for x in src:
            xs = str(x or "").strip()
            if xs and xs != k_name and xs not in aliases:
                aliases.append(xs)
    ka["aliases"] = aliases

    khs = ka.get("hint_schema")
    dhs = da.get("hint_schema")
    if isinstance(khs, dict) and isinstance(dhs, dict):
        kk, dk = str(khs.get("kind") or ""), str(dhs.get("kind") or "")
        if kk in ("enum", "multi_enum") and dk in ("enum", "multi_enum"):
            target_kind = "multi_enum" if (kk == "multi_enum" or dk == "multi_enum") else "enum"
            ksub = dict(khs.get(kk) or {})
            dsub = dict(dhs.get(dk) or {})
            merged_allowed_raw = _filter_enum_allowed_values(
                [str(v).strip() for v in (ksub.get("allowed_values") or []) if str(v).strip()]
                + [str(v).strip() for v in (dsub.get("allowed_values") or []) if str(v).strip()]
            )
            from tools.attr_stability.enum_purify import dedupe_enum_values_deterministic
            merged_allowed, dedupe_aliases = dedupe_enum_values_deterministic(merged_allowed_raw)
            merged_aliases = dict(dsub.get("value_aliases") or {})
            merged_aliases.update(ksub.get("value_aliases") or {})
            for ak, av in dedupe_aliases.items():
                if ak not in merged_aliases and av in merged_allowed:
                    merged_aliases[ak] = av
            has_plus = any("+" in v for v in merged_allowed)
            open_vocab = bool(has_plus or (ksub.get("open_vocab") and dsub.get("open_vocab")) or not merged_allowed)
            khs["kind"] = target_kind
            khs.pop("enum", None)
            khs.pop("multi_enum", None)
            if target_kind == "enum":
                khs["enum"] = {
                    "allowed_values": merged_allowed,
                    "open_vocab": open_vocab,
                    "value_aliases": merged_aliases,
                }
            else:
                khs["multi_enum"] = {
                    "allowed_values": merged_allowed,
                    "open_vocab": open_vocab,
                    "separator": str(ksub.get("separator") or dsub.get("separator") or "、"),
                    "ordered": True,
                    "canonical_order": list(merged_allowed),
                    "dedupe": True,
                    "max_items": ksub.get("max_items"),
                    "value_aliases": merged_aliases,
                }
        elif kk == "number" and dk == "number":
            knum = khs.setdefault("number", {})
            dnum = dhs.get("number") or {}
            knum["non_numeric_allowed"] = list(dict.fromkeys(
                list(knum.get("non_numeric_allowed") or []) + list(dnum.get("non_numeric_allowed") or [])
            ))
            knum["range_review_needed"] = bool(knum.get("range_review_needed") or dnum.get("range_review_needed"))
        # 合并 typical_candidates（去重）
        seen_cv = {c.get("value") for c in (khs.get("typical_candidates") or []) if isinstance(c, Mapping)}
        for c in dhs.get("typical_candidates") or []:
            if isinstance(c, Mapping) and c.get("value") and c.get("value") not in seen_cv:
                khs.setdefault("typical_candidates", []).append(dict(c))
                seen_cv.add(c.get("value"))

        if khs.get("kind") in ("number", "enum", "multi_enum"):
            rendered = render_hint(ka)
            if rendered:
                ka["hint"] = rendered
            rendered_short = render_hint_short(ka)
            if rendered_short:
                ka["hint_short"] = rendered_short
    return ka


def apply_schema_overlap_merges(
    attrs: list[dict[str, Any]],
    decisions: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """应用结构化重叠合并裁决（执行硬护栏：人工锁定、不同量纲、低置信均不自动合并）。

    返回 `(new_attrs, applied_merges, review_suggestions)`。
    """
    by_name: dict[str, dict[str, Any]] = {str(a.get("name") or "").strip(): copy.deepcopy(a) for a in attrs}
    applied: list[dict[str, Any]] = []
    suggestions: list[dict[str, Any]] = []
    dropped: set[str] = set()
    redirect: dict[str, str] = {}

    def _resolve(nm: str) -> str:
        cur = nm
        seen: set[str] = set()
        while cur in redirect and cur not in seen:
            seen.add(cur)
            cur = redirect[cur]
        return cur

    for d in decisions or []:
        if not isinstance(d, Mapping):
            continue
        action = str(d.get("action") or "").strip().lower()
        if action != "merge":
            continue
        a = _resolve(str(d.get("a") or "").strip())
        b = _resolve(str(d.get("b") or "").strip())
        if not a or not b or a == b or a not in by_name or b not in by_name:
            continue
        keep = _resolve(str(d.get("keep") or "").strip())
        if keep not in (a, b):
            keep = a
        drop = b if keep == a else a

        # 布尔与非布尔合并时，一律保留非布尔
        if _attr_kind(by_name[keep]) == "bool" and _attr_kind(by_name[drop]) != "bool":
            keep, drop = drop, keep

        reason = str(d.get("reason") or "").strip()
        conf = str(d.get("confidence") or "medium").strip().lower()

        # 硬护栏 1：不同量纲/数值混非数值，直接拒绝合并
        if not units_compatible_for_merge(by_name[keep], by_name[drop]):
            suggestions.append({
                "规范名": keep, "建议并入": drop, "状态": "硬护栏拦截(量纲不兼容)", "理由": reason,
            })
            continue
        # 硬护栏 2：人工确认/修改过的属性严禁自动删除，仅写审查建议
        if by_name[drop].get("source") == "manual" or by_name[drop].get("modified"):
            suggestions.append({
                "规范名": keep, "建议并入": drop, "状态": "人工属性保护(待人工确认)", "理由": reason,
            })
            continue
        # 置信度分流：仅 high 自动合并，medium/low 进审查清单
        if conf != "high":
            suggestions.append({
                "规范名": keep, "建议并入": drop, "状态": f"中低置信度({conf}, 待人工确认)", "理由": reason,
            })
            continue
        # 硬护栏 3（跨类目通用防过度合并）：合并后若取值数 > 25 或别名数 > 12，降级人工复核，防止多维语义被吸成大杂烩
        _cand_merged = merge_attr_schemas(by_name[keep], by_name[drop])
        _cand_vals = _attr_allowed_values(_cand_merged)
        _cand_aliases = list(_cand_merged.get("aliases") or [])
        if len(_cand_vals) > 25 or len(_cand_aliases) > 12:
            suggestions.append({
                "规范名": keep,
                "建议并入": drop,
                "状态": f"防过度合并护栏(合并后{len(_cand_vals)}取值/{len(_cand_aliases)}别名, 待人工确认)",
                "理由": reason,
            })
            continue

        by_name[keep] = merge_attr_schemas(by_name[keep], by_name[drop])
        dropped.add(drop)
        redirect[drop] = keep
        applied.append({"规范名": keep, "并入": [drop], "依据": f"结构化重叠合并(高置信): {reason}", "票数": by_name[keep].get("runs")})

    new_attrs = [by_name[str(a.get("name") or "").strip()] for a in attrs if str(a.get("name") or "").strip() not in dropped]
    return new_attrs, applied, suggestions
