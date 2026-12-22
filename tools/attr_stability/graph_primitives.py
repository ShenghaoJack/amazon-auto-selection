# -*- coding: utf-8 -*-
"""Step 16 V4 图谱提取共享基础原语（零类目词典、4 维正交定义、全表语料挖掘与维度记忆）。

在 V3.2 基础上针对 5 类目全量审计暴露出的 4 个系统性根因做收口：
1. 5 大维度合并为 4 大正交维度（核心功能 / 技术方案 / 材料材质 / 结构与规格）。
2. 彻底清除类目偏置词（去掉 轮子/手柄/汁槽 等特定类目词）与大杂烩口袋列（禁用 核心功能/附带配件 等空泛名，`Special Feature` 仅作拆解线索）。
3. Phase 0 增加 0-LLM 全表正文语料高频短语+单位家族挖掘（CountVectorizer），防漏高覆盖核心维；同时用 3% 硬覆盖底线过滤 0.8% 伪噪声，并修复 `SKU: Size` 容积误判为尺寸的问题。
4. 保留 1 批 Phase 3D 中文取值与 hint 润色，并彻底清洗列表脏串、非布尔混入是/否、以及纯是/否非布尔属性。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
from typing import Any, Callable, Literal

import pandas as pd
from pydantic import BaseModel, Field, ValidationError, field_validator
from sklearn.feature_extraction.text import CountVectorizer

from steps.step16_attribute_annotation import _band_sort_key, _hint_keywords, _row_text_blob, _unit_pattern
from tools.attr_stability.v2_pipeline import chat_json_retry

# 4 大正交维度（合并 结构形态 + 规格适配 → 结构与规格）
VALID_DIMS: tuple[str, ...] = ("核心功能", "技术方案", "材料材质", "结构与规格")

V3_SAMPLE_COLS: list[tuple[str, tuple[str, ...]]] = [
    ("标题", ("标题", "title")),
    ("五点", ("五点描述", "五点", "卖点", "bullets")),
    ("详细参数", ("详细参数", "产品参数", "商品参数")),
    ("SKU", ("SKU", "sku", "变体SKU", "卖家SKU")),
]

V3_SEED_LIMITS: dict[str, int] = {"标题": 220, "五点": 750, "详细参数": 500, "SKU": 200}
V3_BAND_LIMITS: dict[str, int] = {"标题": 200, "五点": 650, "详细参数": 450, "SKU": 180}

# 零业务词表：仅用 4 句正交维度定义 + 通用优先级仲裁顺位交给大模型归类，跨任意行业零维护
DIM_DEFINITIONS: str = """- `材料材质`：商品主体或关键部件的原材料、表面工艺/涂层、耐温材质特性及安全环保认证资质
- `技术方案`：实现核心性能的底层原理、动力/供电方式、传感识别、联网控制、过滤/杀菌/保鲜/照明/温控等技术路径
- `结构与规格`：商品类型、外观与物理结构（拆洗/便携/安装/密封/防滑等）、所有可量化物理参数（尺寸/重量/容量/功率/噪音/面积/续航/数量/档位/速率/分辨率等）、颜色及适用对象场景
- `核心功能`：面向用户使用体验的独立功能开关、工作模式、定时预约、安全保护机制、状态显示提醒与交互功能（纯数值/尺寸规格一律归入 `结构与规格`）

跨维优先级仲裁铁律（遇到边界争议时按以下顺序唯一裁定）：
1. 材料材质优先：凡涉及原材料、面料、涂层/表面工艺、成分或安全环保认证 → 一律归 `材料材质`；
2. 结构与规格优先于技术/功能：凡可量化数值/尺寸（numeric/raw_size）、物理实体部件/腔体/结构（含 仓/槽/盖/底座/支架/窗口/锁扣/结构/外形/安装/摆放/拆洗/便携/折叠/防滑）、颜色、产品类型、适用对象场景 → 一律归 `结构与规格`；
3. 技术方案 vs 核心功能按形态切分：多态实现原理/路径（`XX方式 / XX技术 / XX原理 / XX系统`，回答“如何实现”）归 `技术方案`；其余面向用户的二元功能开关（`是否带XX / 是否支持XX`）、工作模式、定时、提醒、安全保护 → 一律归 `核心功能`。"""

_DIM_MATERIAL_KEYS: tuple[str, ...] = ("材质", "材料", "面料", "涂层", "表面工艺", "表面处理", "成分")
_DIM_THERMAL_KEYS: tuple[str, ...] = ("耐温", "耐热")
_DIM_STRUCT_KEYS: tuple[str, ...] = (
    "尺寸", "长宽高", "重量", "容量", "容积", "数量", "个数", "件数",
    "间距", "厚度", "高度", "直径", "适用对象", "适用场景", "适用宠物",
    "外观", "造型", "安装", "摆放", "拆洗", "洗碗机", "水洗",
    "便携", "折叠", "堆叠", "防滑", "支架", "底座", "锁盖", "防尘盖",
    "窗口", "锁扣", "结构",
)
_DIM_STRUCT_SUFFIX_RX = re.compile(r"(?:仓|槽|盖)(?:结构|设计|开关)?$")
_DIM_TECH_KEYS: tuple[str, ...] = (
    "技术", "原理", "供电", "电源", "驱动", "联网", "控制方式", "连接",
    "识别", "传感", "过滤", "净化", "杀菌", "制冷", "加热", "温控",
    "除湿", "保鲜", "照明", "电机", "压缩机",
)


def _arbitrate_dim_generic(
    name: str,
    aspect: str,
    shape: str,
    raw_dim: str,
    is_cert: bool = False,
    dim_memory: dict[str, str] | None = None,
) -> tuple[str, bool]:
    """两层联动 4 维仲裁（物理硬不变量 -> 第二层历史记忆锁 -> 第一层通用优先级规则）。"""
    nm = str(name or "").strip()
    asp = str(aspect or "").strip()
    # 0. 物理/格式硬不变量（任何情况不可违背）
    if is_cert or any(k in nm for k in _DIM_THERMAL_KEYS):
        return "材料材质", False
    if shape in ("numeric", "raw_size") or nm in ("产品类型", "颜色"):
        return "结构与规格", False

    # 1. 第二层：历史自沉淀记忆锁（优先锁定历史确认过的 dim）
    if dim_memory:
        mem_dim = dim_memory.get(nm)
        if mem_dim in VALID_DIMS:
            return mem_dim, True

    # 2. 第一层：纯通用 4 维优先级仲裁
    if shape != "bool" and any(k in nm for k in _DIM_MATERIAL_KEYS):
        return "材料材质", False
    if any(k in nm for k in _DIM_STRUCT_KEYS) or _DIM_STRUCT_SUFFIX_RX.search(nm):
        return "结构与规格", False
    if nm.startswith("是否"):
        return "核心功能", False
    if any(k in f"{nm} {asp}" for k in _DIM_TECH_KEYS):
        return "技术方案", False
    return (raw_dim if raw_dim in VALID_DIMS else "核心功能"), False

_CERT_RE = re.compile(
    r"认证|资质|零臭氧|能效等级|环保标准|安全标准|\b(?:carb|aham|energy\s*star|etl|epa|fcc|nsf|fsc|fda|lfgb|rohs|zero\s*ozone)\b",
    re.I,
)

_UNIT_CANON_MAP: dict[str, str] = {
    "w": "W", "watt": "W", "watts": "W",
    "kw": "kW", "kilowatt": "kW", "kilowatts": "kW",
    "ml": "mL", "milliliter": "mL", "milliliters": "mL", "millilitre": "mL", "millilitres": "mL",
    "l": "L", "liter": "L", "liters": "L", "litre": "L", "litres": "L",
    "gal": "gal", "gallon": "gal", "gallons": "gal",
    "pint": "pints", "pints": "pints",
    "ppd": "pints/day", "pints/day": "pints/day", "pint/day": "pints/day",
    "lb": "lb", "lbs": "lb", "pound": "lb", "pounds": "lb",
    "oz": "oz", "ounce": "oz", "ounces": "oz",
    "fl oz": "fl oz", "fl. oz": "fl oz", "fluid ounce": "fl oz", "fluid ounces": "fl oz",
    "g": "g", "gram": "g", "grams": "g",
    "kg": "kg", "kilogram": "kg", "kilograms": "kg",
    "db": "dB", "dba": "dB", "decibel": "dB", "decibels": "dB",
    "sq ft": "sq ft", "sq. ft": "sq ft", "sqft": "sq ft", "square feet": "sq ft", "square_feet": "sq ft", "ft2": "sq ft", "ft²": "sq ft",
    "cfm": "CFM", "cadr": "CADR",
    "hr": "小时", "hrs": "小时", "hour": "小时", "hours": "小时",
    "day": "天", "days": "天",
    "min": "分钟", "mins": "分钟", "minute": "分钟", "minutes": "分钟",
}

_V3_UNIT_REGEX_MAP: dict[str, str] = {
    "W": r"\b\d+(?:\.\d+)?\s*(?:k?w|watt|watts)\b|\bwattage\s*[:：]\s*\d+",
    "kW": r"\b\d+(?:\.\d+)?\s*(?:k?w|watt|watts)\b|\bwattage\s*[:：]\s*\d+",
    "mL": r"\b\d+(?:\.\d+)?\s*(?:ml|milliliters?|millilitres?)\b",
    "L": r"\b\d+(?:\.\d+)?\s*(?:l|liters?|litres?)\b",
    "gal": r"\b\d+(?:\.\d+)?\s*(?:gal|gallons?)\b",
    "pints": r"\b\d+(?:\.\d+)?\s*(?:pints?|ppd)\b",
    "pints/day": r"\b\d+(?:\.\d+)?\s*(?:pints?|ppd)\b",
    "lb": r"\b\d+(?:\.\d+)?\s*(?:lbs?|pounds?)\b",
    "oz": r"\b\d+(?:\.\d+)?\s*(?:fl\.?\s*)?(?:oz|ounces?)\b",
    "fl oz": r"\b\d+(?:\.\d+)?\s*(?:fl\.?\s*)?(?:oz|ounces?)\b",
    "g": r"\b\d+(?:\.\d+)?\s*(?:k?g|grams?|kilograms?)\b",
    "kg": r"\b\d+(?:\.\d+)?\s*(?:k?g|grams?|kilograms?)\b",
    "dB": r"\b\d+(?:\.\d+)?\s*db[a]?\b",
    "sq ft": r"\b\d+(?:,\d+)?\s*(?:sq\.?\s*ft|sqft|square\s*feet|ft²)\b",
    "CFM": r"\b\d+(?:\.\d+)?\s*(?:cfm|cadr|m3/h|m³/h)\b",
    "CADR": r"\b\d+(?:\.\d+)?\s*(?:cfm|cadr|m3/h|m³/h)\b",
    "小时": r"\b\d+(?:\.\d+)?\s*(?:hrs?|hours?|h)\b",
    "天": r"\b\d+(?:\.\d+)?\s*days?\b",
    "分钟": r"\b\d+(?:\.\d+)?\s*(?:mins?|minutes?)\b",
}


def _is_cert_text(text: str) -> bool:
    s = str(text or "").strip()
    return bool(s) and (_CERT_RE.search(s) is not None)


def _normalize_unit(unit: str | None) -> str | None:
    if unit is None:
        return None
    raw = str(unit).strip()
    if not raw or raw.lower() in ("none", "null", "无"):
        return None
    low = re.sub(r"\s+", " ", raw.lower()).strip(".")
    return _UNIT_CANON_MAP.get(low, _UNIT_CANON_MAP.get(raw.lower(), raw))


def _v3_unit_pattern(unit: str | None, hint: str) -> re.Pattern | None:
    u = _normalize_unit(unit)
    if u and u in _V3_UNIT_REGEX_MAP:
        return re.compile(_V3_UNIT_REGEX_MAP[u], re.I)
    if u and len(u) >= 2 and re.search(r"[a-zA-Z\u4e00-\u9fff]", u):
        esc = re.escape(u)
        if re.match(r"^[a-zA-Z0-9%/°².\-\s]+$", u):
            return re.compile(rf"\b\d+(?:\.\d+)?\s*{esc}s?\b", re.I)
        return re.compile(rf"\d+(?:\.\d+)?\s*{esc}")
    m_h = re.search(r"统一用\s*([^\s单位，,;；]+)\s*单位", str(hint or ""))
    if m_h:
        uh = _normalize_unit(m_h.group(1))
        if uh and uh in _V3_UNIT_REGEX_MAP:
            return re.compile(_V3_UNIT_REGEX_MAP[uh], re.I)
        if uh and len(uh) >= 2:
            return re.compile(rf"\b\d+(?:\.\d+)?\s*{re.escape(uh)}s?\b", re.I)
    return None


# 通用泛指对象词（仅用于判断是否为物理独立部件）
GENERIC_OBJECTS: set[str] = {"商品", "整机", "主体", "产品", "机身", "设备", "通用"}

# 禁止拿大维度名或口袋大杂烩名当属性名
BANNED_VAGUE_NAMES: set[str] = {
    "核心功能", "功能", "特性", "产品特性", "附加功能", "特色功能", "核心功能特性", "附加特色功能",
    "附带配件", "配件", "结构与规格", "技术方案", "材料材质", "结构形态", "规格适配",
    "套装内容", "包装内容", "操作模式",
    "是否核心功能", "是否附加功能", "是否结构形态", "是否特色附加功能", "是否安全保护", "是否其他创新",
}

# 零类目部件词表：跨部件隔离与命名保护完全基于结构化 item.object 自动判定，无需人工维护！

KV_METADATA_BLACKLIST: set[str] = {
    "brand", "brand name", "manufacturer", "upc", "ean", "gtin", "asin", "isbn",
    "item model number", "model name", "model number", "part number",
    "country of origin", "warranty", "warranty description", "date first available",
    "best sellers rank", "customer reviews", "package dimensions", "package weight",
    "is discontinued by manufacturer", "global trade identification number",
    "department", "item highlight", "unit count", "batteries", "batteries required",
    "batteries included", "edition",
}

ZH_METADATA_SUBSTRINGS: tuple[str, ...] = (
    "保修", "质保", "售后", "产地", "原产", "品牌", "卖家", "店铺",
    "价格", "售价", "促销价", "原价", "销量", "销额", "评分", "星级",
    "评论数", "排名", "bsr", "asin", "upc", "ean", "运费", "配送",
    "库存", "发货地", "链接", "上架时间", "上架天数", "prime", "型号",
)

BARE_NAMES_STRICT: set[str] = {
    "数量", "规格", "类型", "参数", "容量", "长度", "宽度", "高度",
    "时长", "续航", "方式", "功能", "位置", "尺寸规格", "尺寸", "重量",
}

# 零中英 KV 映射表：所有高覆盖 KV 键直接由大模型按上下文语义译名与归类

_CORPUS_STOP_PHRASES: set[str] = {
    "easy to", "high quality", "great for", "perfect for", "designed to", "make sure",
    "customer service", "years of", "contact us", "peace of", "peace of mind", "of mind",
    "please note", "suitable for", "for your", "with the", "and more", "you can",
    "will not", "does not", "long lasting", "home kitchen", "pet owners", "if you",
    "we are", "best choice", "thank you", "feel free", "free to", "any questions",
    "your pet", "your home", "the best", "is easy", "to clean", "easy clean",
}

_DYNAMIC_UNIT_STOP: set[str] = {
    "to", "of", "in", "and", "or", "for", "the", "with", "by", "a", "an", "is", "are",
    "at", "on", "up", "out", "from", "into", "as", "be", "it", "st", "nd", "rd", "th",
    "x", "s", "pack", "packs", "pcs", "pc", "set", "sets", "piece", "pieces", "item",
    "items", "year", "years", "yr", "yrs", "way", "ways", "in-1", "stage", "stages",
    "step", "steps", "star", "stars", "color", "colors", "size", "sizes", "time", "times",
}
_DYNAMIC_UNIT_RX = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(sq\.?\s*ft|fl\.?\s*oz|°\s*[FC]|[a-zA-Z][a-zA-Z0-9°²/%-]{0,11}|%)\b",
    re.I,
)
_DYNAMIC_PREFIX_UNIT_RX = re.compile(
    r"\b(SPF|UPF|IPX?|AWG|CAT)\s*-?\s*\d+(?:\.\d+)?\+?\b",
    re.I,
)


def _mine_dynamic_units(corpus_docs: list[str], n_rows: int) -> list[dict[str, Any]]:
    """0-LLM 通用单位自动发现：无需预置行业单位表，自动挖出当前类目高频数字+单位模式。"""
    unit_docs: dict[str, set[int]] = defaultdict(set)
    for idx, doc in enumerate(corpus_docs):
        txt = doc or ""
        for m in _DYNAMIC_UNIT_RX.finditer(txt):
            raw_u = re.sub(r"\s+", " ", m.group(1).strip()).strip(".-")
            low = raw_u.lower()
            if not raw_u or low in _DYNAMIC_UNIT_STOP:
                continue
            if len(low) == 1 and low not in ("w", "l", "g", "v", "k", "%"):
                continue
            canon_u = _normalize_unit(raw_u) or raw_u
            unit_docs[canon_u].add(idx)
        for m in _DYNAMIC_PREFIX_UNIT_RX.finditer(txt):
            pu = m.group(1).upper()
            unit_docs[pu].add(idx)
    out: list[dict[str, Any]] = []
    for u, rset in sorted(unit_docs.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        cov = len(rset) / max(1, n_rows)
        if cov >= 0.05 and len(rset) >= 3:
            out.append({"unit": u, "cov": round(cov, 3)})
        if len(out) >= 12:
            break
    return out

_UNIT_FAMILIES: list[tuple[str, re.Pattern]] = [
    ("len_imp", re.compile(r"\b(?:inch|inches|in|ft)\b|英寸|英尺", re.I)),
    ("len_met", re.compile(r"\b(?:cm|mm|m)\b|厘米|毫米", re.I)),
    ("wt_imp", re.compile(r"\b(?:lb|lbs|pound|pounds)\b|磅", re.I)),
    ("wt_met", re.compile(r"\b(?:kg|g|grams?)\b|千克|公斤|(?<!毫)克", re.I)),
    ("vol_imp", re.compile(r"\b(?:fl\s*oz|gal|gallon|gallons|pint|pints|ppd)\b|加仑|品脱", re.I)),
    ("vol_met", re.compile(r"\b(?:ml|l|liter|liters|litre|litres)\b|毫升|(?<!毫)升", re.I)),
    ("temp_f", re.compile(r"°\s*F|\bdeg\s*f\b|华氏", re.I)),
    ("temp_c", re.compile(r"°\s*C|℃|\bdeg\s*c\b|摄氏", re.I)),
    ("time_h", re.compile(r"\b(?:hr|hrs|hour|hours)\b|小时", re.I)),
    ("time_d", re.compile(r"\b(?:day|days)\b|(?<![今每多])天(?=[/、\s，,;；]|$)", re.I)),
]
_UNIT_INCOMPATIBLE = [("len_imp", "len_met"), ("wt_imp", "wt_met"), ("vol_imp", "vol_met"), ("temp_f", "temp_c"), ("time_h", "time_d")]


class V3AttrItem(BaseModel):
    name: str
    object: str
    aspect: str
    shape: Literal["bool", "single_enum", "multi_enum", "numeric", "raw_size"]
    unit: str | None = None
    typical_values: list[str] = Field(default_factory=list)
    evidence_terms: list[str] = Field(default_factory=list)
    innovative: bool = False
    hint: str = ""
    dim: str = "核心功能"

    @field_validator("name", "object", "aspect", mode="before")
    @classmethod
    def _strip_str(cls, v: Any) -> str:
        return str(v or "").strip()

    @field_validator("typical_values", "evidence_terms", mode="before")
    @classmethod
    def _ensure_list(cls, v: Any) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            return [x.strip() for x in re.split(r"[,，、/;|]+", v) if x.strip()]
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        return []


class V3SeedResponse(BaseModel):
    attrs: list[V3AttrItem]


class V3DeltaResponse(BaseModel):
    present_seeds: list[str] = Field(default_factory=list)
    delta_attrs: list[V3AttrItem] = Field(default_factory=list)


class V3ClusterItem(BaseModel):
    canonical: str
    members: list[str] = Field(default_factory=list)


class V3ClusterResponse(BaseModel):
    clusters: list[V3ClusterItem] = Field(default_factory=list)


class V3HintPolishItem(BaseModel):
    dim: str = ""
    typical_values: list[str] = Field(default_factory=list)
    hint: str = ""


class V3HintPolishResponse(BaseModel):
    items: dict[str, V3HintPolishItem] = Field(default_factory=dict)


class V3DiffJudgeItem(BaseModel):
    is_product_feature: bool = False
    has_real_evidence: bool = False
    not_covered_by_core: bool = False
    is_comparable_diff: bool = False
    keep: bool = False
    reason: str = ""


class V3DiffJudgeResponse(BaseModel):
    decisions: dict[str, V3DiffJudgeItem] = Field(default_factory=dict)


class V3GateRule(BaseModel):
    child: str
    parent: str
    when_in: list[str] = Field(default_factory=list)
    when_not_in: list[str] = Field(default_factory=list)
    fallback_value: str = "不适用"
    reason: str = ""


class V3ImplyRule(BaseModel):
    source: str
    when_in: list[str] = Field(default_factory=list)
    target: str
    implied_value: str = ""
    reason: str = ""


class V3AttrGraphResponse(BaseModel):
    gates: list[V3GateRule] = Field(default_factory=list)
    implies: list[V3ImplyRule] = Field(default_factory=list)


class V3GraphVerifyItem(BaseModel):
    child: str
    parent: str
    valid_hard_gate: bool = True
    demote_to_imply: bool = False
    implied_value: str = ""
    counterexample: str = ""


class V3GraphVerifyResponse(BaseModel):
    reviews: list[V3GraphVerifyItem] = Field(default_factory=list)


class GuardrailTracker:
    def __init__(self) -> None:
        self.calls = 0
        self.first_pass = 0
        self.prog_repaired = 0
        self.llm_repaired = 0
        self.failed = 0

    def as_dict(self) -> dict[str, Any]:
        c = max(1, self.calls)
        return {
            "calls": self.calls,
            "first_pass": self.first_pass,
            "prog_repaired": self.prog_repaired,
            "llm_repaired": self.llm_repaired,
            "failed": self.failed,
            "first_pass_rate": round(self.first_pass / c, 4),
            "prog_repair_rate": round(self.prog_repaired / c, 4),
            "llm_repair_rate": round(self.llm_repaired / c, 4),
            "final_fail_rate": round(self.failed / c, 4),
        }


def _clean_attr_name(name: str) -> str:
    s = str(name or "").strip()
    s = re.sub(r"[（(][^()（）]{1,12}[）)]$", "", s).strip()
    s = re.sub(r"^是否(?:带有|具有|含|有|具备)", "是否带", s)
    s = s.replace("可拆卸清洗", "可拆洗")
    if (
        s.startswith("是否")
        and len(s) >= 5
        and s.endswith(("功能", "设计"))
        and not s.endswith(("多功能", "新功能"))
    ):
        s = s[:-2]
    return s


def _is_specific_object(obj: str) -> bool:
    o = str(obj or "").strip()
    return bool(o) and o not in GENERIC_OBJECTS


def _is_metadata_name(name: str) -> bool:
    low = re.sub(r"[\s_\-]+", "", str(name or "").strip().lower())
    if not low:
        return True
    if any(sub in low for sub in ZH_METADATA_SUBSTRINGS):
        return True
    if re.match(r"^是否.*(美国|中国|德国|国产|进口|原产|品牌|官方)", str(name or "")):
        return True
    return False


def _unit_family(text: str) -> str | None:
    for tag, rx in _UNIT_FAMILIES:
        if rx.search(text or ""):
            return tag
    return None


def _filter_conflicting_typical_values(tv: list[str], unit: str | None) -> tuple[list[str], bool]:
    if not unit or not tv:
        return tv, False
    uf = _unit_family(unit)
    if not uf:
        return tv, False
    bad_fams = set()
    for a, b in _UNIT_INCOMPATIBLE:
        if uf == a:
            bad_fams.add(b)
        elif uf == b:
            bad_fams.add(a)
    if not bad_fams:
        return tv, False
    kept, changed = [], False
    for val in tv:
        if _unit_family(val) in bad_fams:
            changed = True
            continue
        kept.append(val)
    return kept, changed


def _clean_tv_list(raw_tv: Any) -> tuple[list[str], bool]:
    changed = False
    if not isinstance(raw_tv, list):
        items = [x.strip() for x in re.split(r"[,，、/;|]+", str(raw_tv or "")) if x.strip()]
        changed = True
    else:
        items = [str(x).strip() for x in raw_tv if str(x).strip()]
    out = []
    for val in items:
        v = re.sub(r"^\[['\"]?|['\"]?\]$", "", val).strip().strip("'\"")
        if v != val:
            changed = True
        if v and v not in out:
            out.append(v)
    return out, changed


def _is_volume_only_size_str(val: str) -> bool:
    s = str(val or "").strip()
    if re.search(r"[x×*]", s, re.I):
        return False
    return bool(re.match(r"^\d+(?:\.\d+)?\s*(?:l|ml|oz|fl\s*oz|gal|qt|cup|cups|升|毫升)\b", s, re.I))


def _repair_attr_dict(
    raw: Any,
    alias_to_canon: dict[str, str],
    dim_memory: dict[str, str] | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    if not isinstance(raw, dict):
        return None, True
    repaired = False
    d = dict(raw)

    nm_orig = str(d.get("name") or "").strip()
    nm = _clean_attr_name(nm_orig)
    if nm == "是否防滑稳定":
        nm = "是否防滑"
    if not nm or _is_metadata_name(nm) or nm in BANNED_VAGUE_NAMES:
        return None, True
    if nm != nm_orig:
        repaired = True

    innov = bool(d.get("innovative") is True)
    aspect_orig = str(d.get("aspect") or "").strip()
    parts = [p.strip() for p in re.split(r"[·•/|,，、;；]+", aspect_orig) if p.strip()]
    if len(parts) > 1:
        aspect = parts[0]
        repaired = True
    elif aspect_orig and aspect_orig not in BANNED_VAGUE_NAMES:
        aspect = aspect_orig
    else:
        aspect = nm
        repaired = True

    obj = str(d.get("object") or "").strip()
    if not obj:
        if nm in ("产品类型", "颜色", "商品尺寸", "商品重量"):
            obj = "商品"
        else:
            obj = "整机"
        repaired = True

    raw_shape = str(d.get("shape") or "").strip().lower()
    raw_dim = str(d.get("dim") or "").strip()
    is_bool_intent = nm.startswith("是否") or raw_shape in ("bool", "boolean", "是否")

    tv, tv_clean_changed = _clean_tv_list(d.get("typical_values"))
    if tv_clean_changed:
        repaired = True

    is_numeric_or_filter = (
        raw_shape in ("numeric", "number", "数值")
        or any(k in nm for k in ("滤网", "过滤", "能效比"))
    )
    is_cert_attr = (not is_numeric_or_filter) and (
        _is_cert_text(nm)
        or _is_cert_text(aspect_orig)
        or (tv and sum(1 for v in tv if _is_cert_text(v)) * 2 >= len(tv))
    )
    if is_cert_attr:
        if aspect != "安全环保认证":
            aspect = "安全环保认证"
            repaired = True
        if nm in ("主体材质", "材质"):
            nm = "安全环保认证"
            repaired = True

    if nm.startswith("是否") and not any(k in nm for k in ("带", "支持", "可")):
        if any(k in nm for k in ("等级", "材质", "材料", "方式", "类型", "范围", "时长", "面积", "重量", "容量", "功率", "噪音", "尺寸", "厚度", "数量", "档位", "寿命")):
            nm = re.sub(r"^是否(?:带|有)?", "", nm).strip() or nm
            is_bool_intent = False
            repaired = True

    if nm in alias_to_canon:
        canon = alias_to_canon[nm]
        if canon and canon not in BANNED_VAGUE_NAMES and canon != nm:
            nm = canon

    if nm in BANNED_VAGUE_NAMES:
        return None, True

    if nm in BARE_NAMES_STRICT:
        if _is_specific_object(obj):
            nm = f"{obj}{nm}"
        elif nm == "尺寸":
            nm = "商品尺寸"
        elif nm == "重量":
            nm = "商品重量"
        elif nm == "类型":
            nm = "产品类型"
        else:
            nm = f"主体{nm}"
        repaired = True

    raw_unit = d.get("unit")
    raw_unit_s = str(raw_unit).strip() if raw_unit is not None and str(raw_unit).strip() not in ("", "none", "None", "null", "无") else None
    unit = _normalize_unit(raw_unit_s)
    if unit != raw_unit_s:
        repaired = True

    shape_alias = {
        "boolean": "bool", "是否": "bool",
        "single": "single_enum", "单选": "single_enum", "enum": "single_enum",
        "multi": "multi_enum", "多选": "multi_enum", "open": "multi_enum",
        "number": "numeric", "数值": "numeric",
        "尺寸原样": "raw_size", "text": "raw_size", "size": "raw_size",
    }
    shape = shape_alias.get(raw_shape, raw_shape)

    # 若非布尔列 typical_values 只有 是/否/未明确，自动转布尔并补 是否
    bool_tokens = {"是", "否", "未明确", "true", "false"}
    if shape != "bool" and tv and all(v.lower() in bool_tokens for v in tv):
        shape = "bool"
        if not nm.startswith("是否"):
            nm = "是否带" + nm if not nm.startswith(("带", "可", "支持")) else "是否" + nm
        repaired = True

    # 若非布尔列 typical_values 混入 是/否/True/False：若是明显二元功能名则转布尔，否则剔除 是/否 噪声
    if shape != "bool" and any(v.lower() in {"是", "否", "true", "false"} for v in tv):
        real_tv = [v for v in tv if v.lower() not in {"是", "否", "true", "false"}]
        if ("模式" in nm or "功能" in nm) and len(real_tv) <= 2:
            shape = "bool"
            if not nm.startswith("是否"):
                nm = "是否带" + nm
        else:
            tv = real_tv
        repaired = True

    if aspect == "尺寸" or "尺寸" in nm:
        shape = "raw_size"
        tv = [v for v in tv if not _is_volume_only_size_str(v)]
    elif nm.startswith("是否"):
        if shape != "bool":
            repaired = True
        shape = "bool"
    elif shape not in ("bool", "single_enum", "multi_enum", "numeric", "raw_size"):
        shape = "numeric" if unit else "single_enum"
        repaired = True
    elif shape == "bool" and not nm.startswith("是否"):
        if any(k in nm for k in ("方式", "类型", "材质", "技术", "结构", "配置", "等级")):
            shape = "single_enum"
            tv = [v for v in tv if v.lower() not in {"是", "否", "true", "false", "未明确"}]
        else:
            nm = _clean_attr_name("是否" + nm)
        repaired = True
    if nm.startswith("是否"):
        nm_cleaned = _clean_attr_name(nm)
        if nm_cleaned != nm:
            nm = nm_cleaned
            repaired = True

    if shape == "bool":
        tv = ["是", "否"]
        if unit is not None:
            unit = None
            repaired = True
    elif shape == "numeric":
        if not unit:
            m_u = re.search(
                r"\d+(?:\.\d+)?\s*(cm|mm|inch|in|kg|g|lb|lbs|pounds?|oz|fl\s*oz|ml|mL|L|watts?|k?W|dB[A]?|cfm|pints?|gal|gallons?|sq\.?\s*ft|m/s|hours?|days?|小时|分钟|天|个月|档|个|片|件)\b",
                " ".join(tv) + " " + str(d.get("hint") or ""),
                re.I,
            )
            if m_u:
                unit = _normalize_unit(m_u.group(1))
                repaired = True
        tv, tv_changed = _filter_conflicting_typical_values(tv, unit)
        if tv_changed:
            repaired = True

    # 两层 4 维优先级仲裁与结构护栏（零行业词）
    dim, _ = _arbitrate_dim_generic(nm, aspect, shape, raw_dim, is_cert=is_cert_attr, dim_memory=dim_memory)
    if raw_dim in VALID_DIMS and dim != raw_dim:
        repaired = True

    ev, _ = _clean_tv_list(d.get("evidence_terms"))

    hint_clean = str(d.get("hint") or "").strip()
    if shape == "numeric" and unit:
        hint_clean = re.sub(r"（[^（）]*?(?:换算|约|=)[^（）]*?）", "", hint_clean)
        hint_clean = re.sub(r"[，,;；]?\s*(?:勿混|不要混|禁止混)[^，。；;\n]*", "", hint_clean).strip(" ，,;；")

    d.update({
        "name": nm,
        "object": obj,
        "aspect": aspect,
        "shape": shape,
        "unit": unit,
        "typical_values": tv[:8],
        "evidence_terms": ev[:12],
        "innovative": innov,
        "hint": hint_clean,
        "dim": dim,
    })
    return d, repaired


def _validate_seed_raw(
    raw: Any,
    alias_to_canon: dict[str, str],
    dim_memory: dict[str, str] | None = None,
) -> tuple[V3SeedResponse | None, bool, str]:
    if not isinstance(raw, dict) or not isinstance(raw.get("attrs"), list):
        return None, True, "顶层必须包含 attrs 数组"
    cleaned: list[dict[str, Any]] = []
    any_rep = False
    for item in raw["attrs"]:
        c, rep = _repair_attr_dict(item, alias_to_canon, dim_memory=dim_memory)
        if rep:
            any_rep = True
        if c is not None:
            cleaned.append(c)
    try:
        model = V3SeedResponse(attrs=[V3AttrItem(**c) for c in cleaned])
        if not model.attrs:
            return None, True, "attrs 为空"
        return model, any_rep, ""
    except ValidationError as exc:
        return None, True, str(exc)[:400]


def _validate_delta_raw(
    raw: Any,
    alias_to_canon: dict[str, str],
    dim_memory: dict[str, str] | None = None,
) -> tuple[V3DeltaResponse | None, bool, str]:
    if not isinstance(raw, dict):
        return None, True, "顶层必须是 JSON 对象"
    present = raw.get("present_seeds")
    if not isinstance(present, list):
        return None, True, "缺少 present_seeds 数组"
    delta_raw = raw.get("delta_attrs")
    if delta_raw is None:
        delta_raw = []
    if not isinstance(delta_raw, list):
        return None, True, "delta_attrs 必须是数组"
    cleaned: list[dict[str, Any]] = []
    any_rep = False
    for item in delta_raw[:6]:
        c, rep = _repair_attr_dict(item, alias_to_canon, dim_memory=dim_memory)
        if rep:
            any_rep = True
        if c is not None:
            cleaned.append(c)
    try:
        model = V3DeltaResponse(
            present_seeds=[str(x).strip() for x in present if str(x).strip()],
            delta_attrs=[V3AttrItem(**c) for c in cleaned],
        )
        return model, any_rep, ""
    except ValidationError as exc:
        return None, True, str(exc)[:400]


def call_structured_v33(
    llm: Any,
    prompt: str,
    kind: Literal["seed", "delta"],
    alias_to_canon: dict[str, str],
    tracker: GuardrailTracker,
    *,
    dim_memory: dict[str, str] | None = None,
    max_tokens: int = 4200,
    purpose: str = "s16v33",
) -> Any:
    tracker.calls += 1
    try:
        raw = chat_json_retry(llm, prompt, temperature=0.0, max_tokens=max_tokens, purpose=purpose)
    except Exception:
        tracker.failed += 1
        return None

    validator = _validate_seed_raw if kind == "seed" else _validate_delta_raw
    parsed, was_rep, err = validator(raw, alias_to_canon, dim_memory=dim_memory)
    if parsed is not None:
        if was_rep:
            tracker.prog_repaired += 1
        else:
            tracker.first_pass += 1
        return parsed

    repair_prompt = (
        f"你上次输出的 JSON 未通过 Schema 校验，错误如下：\n{err}\n"
        f"上次输出片段：{json.dumps(raw, ensure_ascii=False)[:1500]}\n\n"
        "请严格修复上述错误，只输出合法 JSON（不要任何多余文字）。"
    )
    try:
        raw2 = chat_json_retry(llm, repair_prompt, temperature=0.0, max_tokens=max_tokens, purpose=f"{purpose}_fix")
        parsed2, _, _ = validator(raw2, alias_to_canon, dim_memory=dim_memory)
        if parsed2 is not None:
            tracker.llm_repaired += 1
            return parsed2
    except Exception:
        pass
    tracker.failed += 1
    return None


def load_dim_memory(synonyms_path: str, dim_memory_path: str | None) -> dict[str, str]:
    """第二层记忆读库：兼容 `_synonyms.json` 格式，读取规范名与别名的 `"维度"` 锁定值。"""
    dim_map: dict[str, str] = {}
    for p in (synonyms_path, dim_memory_path):
        if not p or not os.path.exists(p):
            continue
        try:
            with open(p, encoding="utf-8-sig") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                continue
            for canon, info in data.items():
                if not isinstance(info, dict):
                    continue
                d_val = str(info.get("维度") or "").strip()
                if d_val not in VALID_DIMS:
                    continue
                cn = str(canon).strip()
                if cn:
                    dim_map[cn] = d_val
                for al in info.get("别名") or []:
                    als = str(al).strip()
                    if als:
                        dim_map[als] = d_val
        except (OSError, ValueError):
            continue
    return dim_map


def persist_dim_memory(dim_memory_path: str | None, final_attrs: list[dict[str, Any]], cat_name: str) -> int:
    """第二层记忆沉淀：按兼容 `_synonyms.json` 的格式写回维度记忆库（如 data/_catalog/_dim_memory.json）。"""
    if not dim_memory_path:
        return 0
    data: dict[str, Any] = {}
    if os.path.exists(dim_memory_path):
        try:
            with open(dim_memory_path, encoding="utf-8-sig") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
    saved = 0
    for a in final_attrs:
        nm = str(a.get("name") or "").strip()
        dim = str(a.get("dim") or "").strip()
        if not nm or dim not in VALID_DIMS:
            continue
        entry = data.get(nm)
        if not isinstance(entry, dict):
            entry = {"别名": [], "维度": dim, "出现次数": 0, "来源": cat_name}
            data[nm] = entry
        if not entry.get("维度") or entry.get("维度") not in VALID_DIMS:
            entry["维度"] = dim
        aliases = set(str(x).strip() for x in (entry.get("别名") or []) if str(x).strip())
        for al in a.get("aliases") or []:
            als = str(al).strip()
            if als and als != nm:
                aliases.add(als)
        entry["别名"] = sorted(aliases)
        entry["出现次数"] = int(entry.get("出现次数") or 0) + 1
        entry["来源"] = cat_name
        saved += 1
    parent = os.path.dirname(os.path.abspath(dim_memory_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = dim_memory_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(data, ensure_ascii=False, indent=2))
    os.replace(tmp, dim_memory_path)
    return saved


def load_synonyms_prior(synonyms_path: str) -> tuple[dict[str, str], list[str]]:
    alias_to_canon: dict[str, str] = {}
    freq_list: list[tuple[int, str]] = []
    if not synonyms_path or not os.path.exists(synonyms_path):
        return alias_to_canon, []
    try:
        with open(synonyms_path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return alias_to_canon, []
        for canon, info in data.items():
            if not isinstance(info, dict):
                continue
            cn = str(canon).strip()
            if not cn or cn in BANNED_VAGUE_NAMES:
                continue
            cnt = int(info.get("出现次数") or 0)
            if cnt >= 2:
                freq_list.append((cnt, cn))
            for al in info.get("别名") or []:
                als = str(al).strip()
                if als and als != cn:
                    alias_to_canon[als] = cn
        freq_list.sort(key=lambda x: (-x[0], x[1]))
        return alias_to_canon, [cn for _, cn in freq_list[:40]]
    except (OSError, ValueError):
        return alias_to_canon, []


def mine_local_kv_and_corpus_clues(pool: pd.DataFrame) -> dict[str, Any]:
    """Phase 0 (0-LLM): 结构化 KV + Special Feature 拆解线索 + 全表正文高频短语与单位探测。"""
    n_rows = max(1, len(pool))
    detail_col = next((c for c in ("详细参数", "产品参数", "商品参数") if c in pool.columns), None)
    sku_col = next((c for c in ("SKU", "sku", "变体SKU", "卖家SKU") if c in pool.columns), None)
    title_col = next((c for c in ("标题", "title") if c in pool.columns), None)
    bullet_col = next((c for c in ("五点描述", "五点", "卖点", "bullets") if c in pool.columns), None)

    key_rows: dict[str, set[int]] = defaultdict(set)
    key_vals: dict[str, Counter] = defaultdict(Counter)
    special_tag_rows: dict[str, set[int]] = defaultdict(set)
    corpus_docs: list[str] = []

    for ridx, (_, row) in enumerate(pool.iterrows()):
        for col in (detail_col, sku_col):
            if not col:
                continue
            raw = str(row.get(col) or "").strip()
            if not raw or raw.lower() in ("nan", "none"):
                continue
            for seg in raw.split("|"):
                if ":" not in seg:
                    continue
                k, v = seg.split(":", 1)
                k, v = k.strip(), v.strip()
                kl = k.lower()
                if not k or len(k) > 45 or kl in KV_METADATA_BLACKLIST:
                    continue
                if not v or v.lower() in ("nan", "none"):
                    continue
                key_rows[k].add(ridx)
                key_vals[k][v[:45]] += 1
                if kl in ("special feature", "special features"):
                    for tag in re.split(r"[,;/]+", v):
                        t = tag.strip()
                        if 2 <= len(t) <= 35:
                            special_tag_rows[t].add(ridx)
        t_txt = str(row.get(title_col) or "") if title_col else ""
        b_txt = str(row.get(bullet_col) or "") if bullet_col else ""
        corpus_docs.append(f"{t_txt} {b_txt}")

    # 判断 SKU: Size 是否主要装的是容积（如 4.0 L / 5L）而非外形尺寸
    size_is_volume = False
    if "Size" in key_vals and key_vals["Size"]:
        tot_sz = sum(key_vals["Size"].values())
        vol_sz = sum(cnt for val, cnt in key_vals["Size"].items() if _is_volume_only_size_str(val))
        if tot_sz > 0 and vol_sz / tot_sz >= 0.4:
            size_is_volume = True

    kv_summary: list[dict[str, Any]] = []
    for k, rset in sorted(key_rows.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        cov = len(rset) / n_rows
        if len(rset) < 2 and cov < 0.01:
            continue
        top_vals = [val for val, _ in key_vals[k].most_common(6)]
        kv_summary.append({
            "raw_key": k,
            "coverage": round(cov, 3),
            "hits": len(rset),
            "top_values": top_vals,
        })

    high_cov_kv_keys = [
        f"{x['raw_key']}({x['coverage']*100:.0f}%)"
        for x in kv_summary if x["coverage"] >= 0.08 and x["raw_key"].lower() not in ("special feature", "special features", "included components")
    ][:12]

    # 1. Special Feature 高频标签按全表覆盖率排序（仅作拆解线索，绝不锁成一列）
    special_clues = [
        {"tag": t, "cov": round(len(rset) / n_rows, 3)}
        for t, rset in sorted(special_tag_rows.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:20]
    ]

    # 2. 全表正文 n-gram 挖掘（防漏 15%-60% 高频特征）
    corpus_phrases: list[dict[str, Any]] = []
    try:
        vec = CountVectorizer(
            ngram_range=(2, 3),
            min_df=max(3, int(n_rows * 0.06)),
            max_df=0.88,
            stop_words="english",
            token_pattern=r"(?u)\b[a-zA-Z0-9][a-zA-Z0-9\-]{1,}\b",
            binary=True,
        )
        X = vec.fit_transform(corpus_docs)
        freqs = X.sum(axis=0).A1
        vocab = vec.get_feature_names_out()
        candidates = []
        for idx in freqs.argsort()[::-1]:
            ph = str(vocab[idx])
            if ph in _CORPUS_STOP_PHRASES or any(st in ph for st in ("customer service", "years of", "peace of", "make sure", "high quality")):
                continue
            if ph.replace(" ", "").isdigit():
                continue
            cov = float(freqs[idx]) / n_rows
            candidates.append((ph, round(cov, 3)))
        # 去子串冗余（如保留 3-gram 或更高覆盖 2-gram）
        kept_ph: list[dict[str, Any]] = []
        for ph, cov in candidates:
            if any(ph != k["phrase"] and ph in k["phrase"] and abs(cov - k["cov"]) < 0.05 for k in kept_ph):
                continue
            kept_ph.append({"phrase": ph, "cov": cov})
            if len(kept_ph) >= 25:
                break
        corpus_phrases = kept_ph
    except Exception:
        corpus_phrases = []

    # 3. 全表通用单位家族自动探测（0 硬编码单位表）
    unit_clues = _mine_dynamic_units(corpus_docs, n_rows)

    return {
        "n_rows": len(pool),
        "kv_summary": kv_summary[:22],
        "high_cov_kv_keys": high_cov_kv_keys,
        "size_is_volume": size_is_volume,
        "special_clues": special_clues,
        "corpus_phrases": corpus_phrases,
        "unit_clues": unit_clues,
    }


def _extract_sf_tags_from_row(row: pd.Series, detail_col: str | None, sku_col: str | None) -> list[str]:
    tags: list[str] = []
    for col in (detail_col, sku_col):
        if not col:
            continue
        raw = str(row.get(col) or "").strip()
        if not raw or raw.lower() in ("nan", "none"):
            continue
        for seg in raw.split("|"):
            if ":" not in seg:
                continue
            k, v = seg.split(":", 1)
            if k.strip().lower() in ("special feature", "special features"):
                for tag in re.split(r"[,;/]+", v.strip()):
                    t = tag.strip()
                    if 2 <= len(t) <= 35 and t not in tags:
                        tags.append(t)
    return tags


def _mine_band_diff_clues(groups_parents: list[tuple[str, str, pd.DataFrame]]) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Phase 0B (0-LLM): 计算每个价格段相对其他价格段统计学显著偏高（lift>=1.6）的英文短语与特性标签。"""
    docs: list[str] = []
    band_indices: dict[str, list[int]] = defaultdict(list)
    band_tag_hits: dict[str, Counter] = defaultdict(Counter)
    total_tag_hits: Counter = Counter()

    for _bid, lbl, g_p in groups_parents:
        if g_p is None or g_p.empty:
            continue
        detail_col = next((c for c in ("详细参数", "产品参数", "商品参数") if c in g_p.columns), None)
        sku_col = next((c for c in ("SKU", "sku", "变体SKU", "卖家SKU") if c in g_p.columns), None)
        for _, row in g_p.iterrows():
            idx = len(docs)
            docs.append(_row_text_blob(row))
            band_indices[lbl].append(idx)
            for tag in _extract_sf_tags_from_row(row, detail_col, sku_col):
                band_tag_hits[lbl][tag] += 1
                total_tag_hits[tag] += 1

    n_total = len(docs)
    out: dict[str, dict[str, list[dict[str, Any]]]] = {lbl: {"phrases": [], "tags": []} for lbl in band_indices}
    if n_total < 8:
        return out

    vec = CountVectorizer(
        ngram_range=(2, 3),
        min_df=2,
        max_df=0.60,
        stop_words="english",
        token_pattern=r"(?u)\b[a-zA-Z0-9][a-zA-Z0-9\-]{1,}\b",
        binary=True,
    )
    try:
        X = vec.fit_transform(docs)
        vocab = vec.get_feature_names_out()
        tot_hits_vec = X.sum(axis=0).A1
    except Exception:
        X = None
        vocab = []
        tot_hits_vec = []

    for lbl, idxs in band_indices.items():
        n_b = len(idxs)
        if n_b < 5:
            continue
        n_other = max(1, n_total - n_b)
        if X is not None:
            b_hits_vec = X[idxs].sum(axis=0).A1
            raw_cands: list[dict[str, Any]] = []
            for j, b_h in enumerate(b_hits_vec):
                bh = int(b_h)
                if bh < 2:
                    continue
                band_cov = bh / n_b
                if band_cov < 0.04:
                    continue
                other_h = int(tot_hits_vec[j]) - bh
                other_cov = other_h / n_other
                lift = band_cov / max(other_cov, 0.015)
                if lift < 1.6:
                    continue
                ph = str(vocab[j])
                if ph in _CORPUS_STOP_PHRASES or any(st in ph for st in ("customer service", "years of", "peace of", "make sure", "high quality")):
                    continue
                if ph.replace(" ", "").replace("-", "").isdigit():
                    continue
                raw_cands.append({
                    "phrase": ph,
                    "hits": bh,
                    "cov": round(band_cov, 3),
                    "lift": round(lift, 2),
                })
            raw_cands.sort(key=lambda x: (-x["lift"], -x["hits"], x["phrase"]))
            kept_ph: list[dict[str, Any]] = []
            for cand in raw_cands:
                ph = cand["phrase"]
                if any(ph != k["phrase"] and ph in k["phrase"] and abs(cand["hits"] - k["hits"]) <= 1 for k in kept_ph):
                    continue
                kept_ph.append(cand)
                if len(kept_ph) >= 12:
                    break
            out[lbl]["phrases"] = kept_ph

        tag_cands: list[dict[str, Any]] = []
        for tag, bh in band_tag_hits[lbl].items():
            if bh < 2:
                continue
            bcov = bh / n_b
            if bcov < 0.04:
                continue
            ocov = (int(total_tag_hits[tag]) - bh) / n_other
            lift = bcov / max(ocov, 0.015)
            if lift >= 1.5:
                tag_cands.append({"tag": tag, "hits": bh, "cov": round(bcov, 3), "lift": round(lift, 2)})
        tag_cands.sort(key=lambda x: (-x["lift"], -x["hits"], x["tag"]))
        out[lbl]["tags"] = tag_cands[:6]
    return out


def deterministic_dedupe_parents(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return df
    parent_col = next((c for c in ("父ASIN", "父体ASIN", "parent_asin", "Parent ASIN", "ASIN", "asin") if c in df.columns), None)
    if not parent_col:
        return df.copy()
    rev_col = next((c for c in ("月销售额($)", "月销额($)", "近30天销售额($)", "销售额", "月销量", "价格($)") if c in df.columns), None)
    work = df.copy()
    work["__v3_pa"] = work[parent_col].astype(str).str.strip()
    work["__v3_rev"] = pd.to_numeric(work[rev_col], errors="coerce").fillna(-1.0) if rev_col else 0.0
    work = work.sort_values(["__v3_rev", "__v3_pa"], ascending=[False, True], kind="mergesort")
    deduped = work.drop_duplicates(subset=["__v3_pa"], keep="first")
    return deduped.drop(columns=["__v3_pa", "__v3_rev"])


def select_band_parents(g_p: pd.DataFrame, max_n: int = 24) -> pd.DataFrame:
    if len(g_p) <= max_n:
        return g_p
    head_n = max(1, max_n // 2)
    tail_df = g_p.iloc[head_n:]
    need = max_n - head_n
    if len(tail_df) <= need:
        return g_p.iloc[:max_n]
    step = len(tail_df) / float(need)
    idxs = [head_n + int(i * step) for i in range(need)]
    return g_p.iloc[list(range(head_n)) + idxs]


def select_stratified_parents(groups_parents: list[tuple[str, str, pd.DataFrame]], total_max: int = 28) -> pd.DataFrame:
    n_bands = max(1, len(groups_parents))
    per_band = max(3, total_max // n_bands)
    parts = []
    for _bid, lbl, g_p in groups_parents:
        sub = select_band_parents(g_p, max_n=per_band).copy()
        sub["__v3_band"] = lbl
        parts.append(sub)
    if not parts:
        return pd.DataFrame()
    merged = pd.concat(parts, ignore_index=True)
    if len(merged) > total_max:
        step = len(merged) / float(total_max)
        merged = merged.iloc[[int(i * step) for i in range(total_max)]]
    return merged


def build_v3_sample(df: pd.DataFrame, field_limits: dict[str, int], *, max_chars: int = 32000) -> str:
    col_map: list[tuple[str, str]] = []
    for label, cands in V3_SAMPLE_COLS:
        for col in cands:
            if col in df.columns:
                col_map.append((label, col))
                break
    price_col = next((c for c in ("价格($)", "价格", "售价", "price", "current_price") if c in df.columns), None)
    lines: list[str] = []
    total = 0
    for idx, (_, row) in enumerate(df.iterrows(), 1):
        parts = [f"#{idx}"]
        if "__v3_band" in df.columns and row.get("__v3_band"):
            parts.append(f"段:{row.get('__v3_band')}")
        if price_col is not None:
            pr = pd.to_numeric(row.get(price_col), errors="coerce")
            if pd.notna(pr):
                parts.append(f"${float(pr):.1f}")
        for label, col in col_map:
            val = str(row.get(col) or "").strip()
            if not val or val.lower() in ("nan", "none"):
                continue
            lim = field_limits.get(label, 400)
            if len(val) > lim:
                val = val[:lim] + "…"
            parts.append(f"{label}:{val}")
        line = " | ".join(parts)
        if total + len(line) > max_chars and lines:
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)


def _synthesize_clean_hint(item: V3AttrItem) -> str:
    shape_label = {
        "bool": "是否",
        "single_enum": "单选",
        "multi_enum": "多选",
        "numeric": "数值",
        "raw_size": "尺寸原样",
    }.get(item.shape, "单选")
    if item.shape == "raw_size" and ("尺寸" in item.name or item.aspect == "尺寸"):
        return "形态：尺寸原样；原样抄录商品外形长宽高含原单位（不要混入容量L/ml），不换算，未明确填未明确"
    parts = [f"形态：{shape_label}"]
    if item.shape == "numeric" and item.unit:
        parts.append(f"本属性统一用 {item.unit} 单位")
    if item.shape == "bool":
        parts.append("典型取值：是 / 否 / 未明确（未提及写未明确，明确相反才写否）")
    elif item.typical_values:
        parts.append("典型取值：" + " / ".join(item.typical_values[:6]))
    if item.hint:
        parts.append(item.hint[:65])
    return "；".join(parts)


_PHYS_METRIC_TOKENS: tuple[str, ...] = ("材质", "容量", "容积", "尺寸", "重量", "厚度", "数量")


def _is_cross_part_conflict(a: V3AttrItem, b: V3AttrItem) -> bool:
    if (a.aspect == "尺寸" and b.aspect == "厚度") or (a.aspect == "厚度" and b.aspect == "尺寸"):
        return True
    both_phys_metric = (
        any(k in a.name and k in b.name for k in _PHYS_METRIC_TOKENS)
        or (a.aspect == b.aspect and a.aspect in _PHYS_METRIC_TOKENS)
    )
    if not both_phys_metric:
        return False
    oa = str(a.object or "").strip()
    ob = str(b.object or "").strip()
    spec_a = _is_specific_object(oa)
    spec_b = _is_specific_object(ob)
    if spec_a and spec_b:
        if oa != ob and oa not in ob and ob not in oa:
            return True
    elif spec_a != spec_b:
        return True
    return False


BOOL_VS_MODE_RULE = """- **布尔 vs 多态方式仲裁规则（必须严格遵守）**：
  1. 若某维度存在多种实现方案或类型（如 `传感识别方式`、`保鲜方式`、`控温方式`、`控制方式`、`排水方式`、`除湿方式`、`供电方式`、`驱动方式`、`调节方式`、`滤网类型`），**一律用多态名词（`XX方式` / `XX类型` / `XX结构`）**，**禁止**写成 `是否支持XX` / `是否带XX`；
  2. 只有纯粹的二元“有无/支持与否”开关或明确独立功能（如 `是否可洗碗机清洗`、`是否可拆洗`、`是否带摄像头`、`是否双向语音`、`是否带定时预约`、`是否带童锁`、`是否自动重启`、`是否防滑`、`是否水满停机`、`是否带睡眠模式`、`是否带夜视`），才用 **`是否*`** 布尔列。"""


def _dag_node_depth(node: str, parent_map: dict[str, str]) -> int | None:
    seen: set[str] = set()
    cur = node
    depth = 0
    while cur in parent_map:
        if cur in seen:
            return None
        seen.add(cur)
        cur = parent_map[cur]
        depth += 1
        if depth > 10:
            return None
    return depth


def _validate_attr_graph(parsed: V3AttrGraphResponse, final_attrs: list[dict[str, Any]]) -> dict[str, Any]:
    valid_names = {str(a.get("name") or "").strip() for a in final_attrs if str(a.get("name") or "").strip()}
    by_name = {str(a.get("name") or "").strip(): a for a in final_attrs}
    parent_map: dict[str, str] = {}
    valid_gates: list[dict[str, Any]] = []
    dropped_cnt = 0

    for rule in parsed.gates or []:
        child = str(rule.child or "").strip()
        parent = str(rule.parent or "").strip()
        when_in = [str(x).strip() for x in (rule.when_in or []) if str(x).strip()]
        when_not_in = [str(x).strip() for x in (rule.when_not_in or []) if str(x).strip()]
        fallback = str(rule.fallback_value or "不适用").strip() or "不适用"
        if (
            child not in valid_names
            or parent not in valid_names
            or child == parent
            or child in ("产品类型", "颜色")
            or child in parent_map
            or not (when_in or when_not_in)
        ):
            dropped_cnt += 1
            continue
        test_map = dict(parent_map)
        test_map[child] = parent
        depths = [_dag_node_depth(n, test_map) for n in test_map]
        if any(d is None or d > 2 for d in depths):
            dropped_cnt += 1
            continue
        parent_map = test_map
        gate_obj = {
            "child": child,
            "parent": parent,
            "when_in": when_in,
            "when_not_in": when_not_in,
            "fallback_value": fallback,
            "reason": str(rule.reason or "").strip(),
        }
        valid_gates.append(gate_obj)
        by_name[child]["gated_by"] = {
            "parent": parent,
            "when_in": when_in,
            "when_not_in": when_not_in,
            "fallback_value": fallback,
        }

    valid_implies: list[dict[str, Any]] = []
    for imp in parsed.implies or []:
        source = str(imp.source or "").strip()
        target = str(imp.target or "").strip()
        when_in = [str(x).strip() for x in (imp.when_in or []) if str(x).strip()]
        implied_val = str(imp.implied_value or "").strip()
        if (
            source not in valid_names
            or target not in valid_names
            or source == target
            or not when_in
            or not implied_val
        ):
            dropped_cnt += 1
            continue
        valid_implies.append({
            "source": source,
            "when_in": when_in,
            "target": target,
            "implied_value": implied_val,
            "reason": str(imp.reason or "").strip(),
        })

    final_depths = [d for d in (_dag_node_depth(n, parent_map) for n in parent_map) if d is not None]
    max_depth = max(final_depths) if final_depths else 0
    gated_set = {g["child"] for g in valid_gates}
    return {
        "gates": valid_gates,
        "implies": valid_implies,
        "root_attrs": sorted(valid_names - gated_set),
        "gated_attrs": [g["child"] for g in valid_gates],
        "stats": {
            "gate_count": len(valid_gates),
            "imply_count": len(valid_implies),
            "dropped_invalid": dropped_cnt,
            "max_depth": max_depth,
        },
    }


def _compute_attr_row_hits(final_attrs: list[dict[str, Any]], pool: pd.DataFrame) -> tuple[int, dict[str, list[bool]]]:
    blobs = [_row_text_blob(r) for _, r in pool.iterrows()] if pool is not None and not pool.empty else []
    n_rows = len(blobs)
    row_hits: dict[str, list[bool]] = {}
    for a in final_attrs:
        nm = str(a.get("name") or "").strip()
        hint_s = str(a.get("hint") or "")
        kws = {str(k).strip().lower() for k in (a.get("evidence_terms") or []) if len(str(k).strip()) >= 2}
        kws.update(_hint_keywords(hint_s))
        pat = _v3_unit_pattern(a.get("unit"), hint_s) or _unit_pattern(hint_s)
        row_hits[nm] = [
            bool((kws and any(k in b for k in kws)) or (pat is not None and pat.search(b) is not None))
            for b in blobs
        ]
    return n_rows, row_hits


def simulate_graph_pruning(
    final_attrs: list[dict[str, Any]],
    attr_graph: dict[str, Any],
    pool: pd.DataFrame,
) -> dict[str, Any]:
    n_rows, row_hits = _compute_attr_row_hits(final_attrs, pool)
    n_attrs = len(final_attrs)

    per_gate: list[dict[str, Any]] = []
    for g in (attr_graph.get("gates") or []):
        child = g["child"]
        parent = g["parent"]
        p_hits = row_hits.get(parent, [False] * n_rows)
        c_hits = row_hits.get(child, [False] * n_rows)
        parent_absent = 0
        pruned = 0
        safety_net_rescued = 0
        for idx in range(n_rows):
            if not p_hits[idx]:
                parent_absent += 1
                if c_hits[idx]:
                    safety_net_rescued += 1
                else:
                    pruned += 1
        per_gate.append({
            "child": child,
            "parent": parent,
            "n_rows": n_rows,
            "parent_absent": parent_absent,
            "pruned": pruned,
            "safety_net_rescued": safety_net_rescued,
        })

    total_cells = n_rows * n_attrs
    total_pruned = sum(x["pruned"] for x in per_gate)
    total_rescued = sum(x["safety_net_rescued"] for x in per_gate)
    return {
        "n_rows": n_rows,
        "n_attrs": n_attrs,
        "total_cells": total_cells,
        "total_pruned": total_pruned,
        "total_rescued": total_rescued,
        "prune_rate": round(total_pruned / max(1, total_cells), 4),
        "per_gate": per_gate,
    }


def verify_attr_graph_stats(
    final_attrs: list[dict[str, Any]],
    attr_graph: dict[str, Any],
    pool: pd.DataFrame,
) -> dict[str, Any]:
    """第 1 层图谱检验（0-LLM 统计学检验）：识别覆盖率倒挂与高文本反例率的伪/高风险硬门控。"""
    n_rows, row_hits = _compute_attr_row_hits(final_attrs, pool)
    n_denom = max(1, n_rows)
    by_name = {str(a.get("name") or "").strip(): a for a in final_attrs}
    passed_gates: list[dict[str, Any]] = []
    rejected_gates: list[dict[str, Any]] = []
    demoted_implies: list[dict[str, Any]] = []

    for g in (attr_graph.get("gates") or []):
        child = g["child"]
        parent = g["parent"]
        p_hits = row_hits.get(parent, [False] * n_rows)
        c_hits = row_hits.get(child, [False] * n_rows)
        parent_hits = sum(1 for x in p_hits if x)
        child_hits = sum(1 for x in c_hits if x)
        rescued = sum(1 for p, c in zip(p_hits, c_hits) if (not p and c))
        pruned = sum(1 for p, c in zip(p_hits, c_hits) if (not p and not c))
        contradiction_rate = round(rescued / max(1, child_hits), 4) if child_hits > 0 else 0.0
        # 若 full_cov 已有父体/行级精确值则兼容，同时以真实命中数为准
        parent_cov = max(parent_hits / n_denom, float((by_name.get(parent) or {}).get("full_cov") or 0.0) if parent_hits == 0 else parent_hits / n_denom)
        child_cov = max(child_hits / n_denom, float((by_name.get(child) or {}).get("full_cov") or 0.0) if child_hits == 0 else child_hits / n_denom)
        cov_inversion = (child_cov > parent_cov * 1.25) and (child_cov >= 0.15)
        stats_check = {
            "child_hits": child_hits,
            "parent_hits": parent_hits,
            "child_cov": round(child_cov, 3),
            "parent_cov": round(parent_cov, 3),
            "rescued": rescued,
            "pruned": pruned,
            "contradiction_rate": contradiction_rate,
            "cov_inversion": cov_inversion,
        }

        if cov_inversion or (child_hits >= 10 and contradiction_rate > 0.35):
            if cov_inversion:
                rej_reason = f"覆盖率倒挂(子{child_cov*100:.1f}%>父{parent_cov*100:.1f}%)"
            else:
                rej_reason = f"文本反例率过高({contradiction_rate*100:.1f}%，{rescued}/{child_hits}款提及子属性但未提父属性)"
            rejected_gates.append({
                **g,
                "stage": "stats",
                "reject_reason": rej_reason,
                "stats_check": stats_check,
            })
        else:
            passed_gates.append({**g, "stats_check": stats_check})

    return {
        "passed_gates": passed_gates,
        "rejected_gates": rejected_gates,
        "demoted_implies": demoted_implies,
    }


def verify_attr_graph_adversarial(
    llm: Any,
    cat_name: str,
    final_attrs: list[dict[str, Any]],
    stat_passed_gates: list[dict[str, Any]],
    tracker: GuardrailTracker,
) -> dict[str, Any]:
    """第 2 层图谱检验（1 次对抗式反例审查）：找出不需要父条件也能合理存在子属性的物理反例。"""
    if not stat_passed_gates:
        return {"passed_gates": [], "rejected_gates": [], "demoted_implies": []}

    by_name = {str(a.get("name") or "").strip(): a for a in final_attrs}
    edge_lines: list[str] = []
    for idx, g in enumerate(stat_passed_gates, 1):
        pa = by_name.get(g["parent"]) or {}
        ca = by_name.get(g["child"]) or {}
        sc = g.get("stats_check") or {}
        p_tv = " / ".join((pa.get("typical_values") or [])[:4]) or "是/否"
        c_tv = " / ".join((ca.get("typical_values") or [])[:4]) or "是/否"
        edge_lines.append(
            f"{idx}. {g['parent']} (when_in={g['when_in']}, 值={p_tv}) -> {g['child']} (值={c_tv}) "
            f"| 理由={g.get('reason') or '无'} | 统计反例率={sc.get('contradiction_rate', 0.0)*100:.1f}%"
        )

    verify_prompt = f"""你是严苛的电商商品物理常识与知识图谱质检专家（对抗式找反例模式）。
下面是类目【{cat_name}】经过统计初筛后的候选“硬门控规则（GATE）”。硬门控的含义是：**一旦父条件不满足，下游商品直接跳过标注并强制填 `不适用`**——一旦判错就会导致大量真属性漏标。

## 审查原则（专门找反例）
对每一条候选边 `parent -> child`，请尽力设想：{cat_name} 类目里**是否存在现实商品，不满足 `parent in when_in`，却依然合理具备 `child` 属性**？
- 只有当反例**在物理/功能逻辑上几乎不可能成立**（例如：无电池怎么有“电池容量”、无摄像头怎么有“摄像头分辨率”、无联网怎么有“APP监控”、无过滤怎么有“滤芯更换周期”），才判 `valid_hard_gate: true`；
- 只要能举出真实存在的反例（例如：无电重力款也可以有透明“水位显示窗”、无过滤倾倒式设计也可以有“净污分离/废水分离结构”、不带某出水花样也可以有“防溅水边缘结构”），一律判 `valid_hard_gate: false` 并写明反例；若其作为高概率软规律仍成立，设 `demote_to_imply: true` 并给 `implied_value`。

## 待逐条找反例的候选硬门控边（共 {len(stat_passed_gates)} 条）
{chr(10).join(edge_lines)}

严格输出 JSON（必须覆盖全部 {len(stat_passed_gates)} 条边的 `parent` 与 `child`）：
{{"reviews": [{{"parent": "父属性名", "child": "子属性名", "valid_hard_gate": true, "demote_to_imply": false, "implied_value": "", "counterexample": "若false写15字内反例，true写空"}}]}}
"""
    tracker.calls += 1
    try:
        v_raw = chat_json_retry(llm, verify_prompt, temperature=0.0, max_tokens=2200, purpose="s16v36_graph_verify")
        v_parsed = V3GraphVerifyResponse(**(v_raw if isinstance(v_raw, dict) else {}))
        tracker.first_pass += 1
        rev_map = {(str(r.parent).strip(), str(r.child).strip()): r for r in (v_parsed.reviews or [])}

        passed: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        demoted_implies: list[dict[str, Any]] = []
        for g in stat_passed_gates:
            rev = rev_map.get((g["parent"], g["child"]))
            if rev and not rev.valid_hard_gate:
                reason = rev.counterexample.strip() or "存在物理反例，降级为软蕴含或解除硬门控"
                rejected.append({
                    **g,
                    "stage": "adversarial",
                    "reject_reason": reason,
                    "demote_to_imply": bool(rev.demote_to_imply),
                })
                if rev.demote_to_imply and rev.implied_value.strip():
                    demoted_implies.append({
                        "source": g["parent"],
                        "when_in": list(g.get("when_not_in") or []) or ["不满足" + "/".join(g.get("when_in") or [])],
                        "target": g["child"],
                        "implied_value": rev.implied_value.strip(),
                        "reason": reason[:20],
                    })
            else:
                passed.append(g)
        return {"passed_gates": passed, "rejected_gates": rejected, "demoted_implies": demoted_implies}
    except Exception:
        tracker.failed += 1
        return {"passed_gates": list(stat_passed_gates), "rejected_gates": [], "demoted_implies": []}


def verify_and_update_attr_graph(
    llm: Any,
    cat_name: str,
    final_attrs: list[dict[str, Any]],
    attr_graph: dict[str, Any],
    pool: pd.DataFrame,
    tracker: GuardrailTracker,
) -> dict[str, Any]:
    """执行两层图谱校验，并同步刷新 attr_graph 与 final_attrs['gated_by']。"""
    raw_gates = list(attr_graph.get("gates") or [])
    stat_res = verify_attr_graph_stats(final_attrs, attr_graph, pool)
    adv_res = verify_attr_graph_adversarial(llm, cat_name, final_attrs, stat_res["passed_gates"], tracker)

    verified_gates = adv_res["passed_gates"]
    all_rejected = stat_res["rejected_gates"] + adv_res["rejected_gates"]
    existing_implies = list(attr_graph.get("implies") or [])
    seen_imp = {(x["source"], x["target"], x.get("implied_value", "")) for x in existing_implies}
    for imp in stat_res["demoted_implies"] + adv_res["demoted_implies"]:
        k = (imp["source"], imp["target"], imp.get("implied_value", ""))
        if k not in seen_imp:
            existing_implies.append(imp)
            seen_imp.add(k)

    # 刷新 final_attrs 上的 gated_by（仅保留经双层检验通过的硬门控）
    v_by_child = {g["child"]: g for g in verified_gates}
    parent_map = {g["child"]: g["parent"] for g in verified_gates}
    for a in final_attrs:
        nm = str(a.get("name") or "").strip()
        if nm in v_by_child:
            g = v_by_child[nm]
            a["gated_by"] = {
                "parent": g["parent"],
                "when_in": g["when_in"],
                "when_not_in": g.get("when_not_in") or [],
                "fallback_value": g.get("fallback_value") or "不适用",
                "contradiction_rate": (g.get("stats_check") or {}).get("contradiction_rate", 0.0),
            }
        else:
            a.pop("gated_by", None)

    valid_names = [str(a.get("name") or "").strip() for a in final_attrs if str(a.get("name") or "").strip()]
    gated_set = set(v_by_child.keys())
    final_depths = [d for d in (_dag_node_depth(n, parent_map) for n in parent_map) if d is not None]
    max_depth = max(final_depths) if final_depths else 0

    return {
        "gates": verified_gates,
        "implies": existing_implies,
        "root_attrs": sorted(set(valid_names) - gated_set),
        "gated_attrs": [g["child"] for g in verified_gates],
        "stats": {
            "gate_count": len(verified_gates),
            "imply_count": len(existing_implies),
            "dropped_invalid": (attr_graph.get("stats") or {}).get("dropped_invalid", 0),
            "max_depth": max_depth,
        },
        "verification": {
            "raw_gate_count": len(raw_gates),
            "stat_rejected_count": len(stat_res["rejected_gates"]),
            "adv_rejected_count": len(adv_res["rejected_gates"]),
            "verified_gate_count": len(verified_gates),
            "rejected_gates": all_rejected,
        },
    }


def run_v36_zero_dict(
    llm: Any,
    cat_name: str,
    pool: pd.DataFrame,
    groups: list[tuple[str, str, pd.DataFrame]],
    *,
    synonyms_path: str = "data/_catalog/_synonyms.json",
    dim_memory_path: str | None = None,
    max_attrs: int = 0,
    build_graph: bool = True,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    _emit = log or (lambda _m: None)
    tracker = GuardrailTracker()
    alias_to_canon, global_priors = load_synonyms_prior(synonyms_path)
    dim_memory = load_dim_memory(synonyms_path, dim_memory_path)

    # Phase 0: 0-LLM KV + 语料短语 + 单位家族反查 + 分价格段对比显著线索
    kv_info = mine_local_kv_and_corpus_clues(pool)
    groups_parents: list[tuple[str, str, pd.DataFrame]] = []
    for bid, blabel, g_all in groups:
        g_p = deterministic_dedupe_parents(g_all)
        groups_parents.append((bid, blabel, g_p if not g_p.empty else g_all))
    band_diff_clues = _mine_band_diff_clues(groups_parents)

    # Phase 1: 跨价段分层代表构建 Seed Schema（22~36 个）
    strat_df = select_stratified_parents(groups_parents, total_max=28)
    seed_sample = build_v3_sample(strat_df, V3_SEED_LIMITS, max_chars=32000)

    kv_lines = [
        f"- {x['raw_key']} (覆盖{x['coverage']*100:.0f}%, 命中{x['hits']}行): 示例={' / '.join(x['top_values'][:4])}"
        for x in kv_info["kv_summary"][:18]
    ]
    high_cov_kv_str = "、".join(kv_info["high_cov_kv_keys"]) or "无"
    special_str = "、".join(f"{x['tag']}({x['cov']*100:.0f}%)" for x in kv_info["special_clues"][:16]) or "无"
    corpus_str = "、".join(f"{x['phrase']}({x['cov']*100:.0f}%)" for x in kv_info["corpus_phrases"][:22]) or "无"
    unit_str = "、".join(f"{x['unit']}({x['cov']*100:.0f}%)" for x in kv_info["unit_clues"]) or "无"
    size_note = "（⚠ 注意：本类目 SKU:Size 字段主要是容量如 4L/5L，请归入容量属性，不要误塞进商品尺寸！）" if kv_info["size_is_volume"] else ""
    prior_line = "、".join(global_priors[:30]) or "无"

    seed_prompt_head = f"""你是资深亚马逊类目产品属性架构师。请为类目【{cat_name}】建立一套规范、无遗漏、零冗余的属性骨架（Seed Schema，**22~34 个核心属性**；结构简单的日用类目约 20~26 个，功能丰富的机电/智能类目请提取 **28~36 个**）。

## 1. 全表 0-LLM 纯统计线索（覆盖 {kv_info['n_rows']} 条商品 — 请直接理解并翻译为规范中文属性，严禁遗漏！）
- 结构化 KV 分布（由程序全表统计，覆盖 ≥8% 的非元数据键原则上均应纳入骨架）：
{chr(10).join(kv_lines) if kv_lines else '无'}
- 高覆盖 KV 键提醒（≥8%）：{high_cov_kv_str}{size_note}
- **Special Feature 高频卖点标签（必须拆解成独立功能/结构属性，严禁汇总成一列 `核心功能`！）**：{special_str}
- **全表正文高频特征短语（≥6%覆盖率，请检查是否已各自对应成明确属性）**：{corpus_str}
- **全表自动探测到的高频量化单位**：{unit_str}

## 2. 团队高频规范属性名参考（命中同义概念请直接复用此规范名）
{prior_line}

## 3. 4 大正交维度定义（每条属性必须从以下 4 个大类里选 1 个填入 `dim`，并用 2~8 字概括其 `aspect`）
{DIM_DEFINITIONS}

## 4. 严格规范（违反会被 Schema 校验拦截）
1. **严禁大杂烩口袋列**：绝对禁止生成 `核心功能`、`功能`、`特性`、`产品特性`、`附带配件`、`配件`、`附加特色功能` 这类模糊汇总列！每一个高频独立卖点必须各自拆成独立属性。
2. 必含 `产品类型` 与 `颜色`（`dim="结构与规格"`）及上述高覆盖 KV 参数对应的规范属性。
3. 禁止提取平台/卖家元数据（品牌/卖家/价格/BSR/评分/评论数/上架时间/ASIN/销量/产地/型号/保修/售后）。
4. 严禁把“单个取值”当属性名；属性名 `name`（2~10 中文字）必须自带对象+维度，严禁光杆名。
{BOOL_VS_MODE_RULE}
5. 名实严格一致：
   - `shape="bool"` → `name` 必须以 `是否` 开头，`typical_values` 固定 `["是", "否"]`，`unit` 为 null；
   - `shape="numeric"` → 锁死 1 个唯一原生高频 `unit`，`typical_values` 严禁混入其他单位或 `"是"/"否"`，且 **`dim` 必须为 `结构与规格`（材料耐温性除外）**；
   - `尺寸` 属性 → `shape="raw_size"`，`dim="结构与规格"`，`unit` 为 null，**绝不能混入容量（如 4L/5L）**；
   - `evidence_terms` 填写原文真实出现的 3~8 个英文/中文检索词（只用于 0-LLM 全表检索）。
6. 只输出 JSON：
{{"attrs": [{{"name": "属性名", "object": "部件", "aspect": "2~8字标准维度", "dim": "核心功能|技术方案|材料材质|结构与规格", "shape": "bool|single_enum|multi_enum|numeric|raw_size", "unit": null, "typical_values": ["值1", "值2"], "evidence_terms": ["term1", "term2"], "innovative": false, "hint": "20字内判定边界"}}]}}

## 5. 跨价格段分层代表样本
"""
    seed_prompt = seed_prompt_head + seed_sample + "\n"
    seed_resp = call_structured_v33(
        llm, seed_prompt, "seed", alias_to_canon, tracker, dim_memory=dim_memory, max_tokens=5200, purpose="s16v36_seed"
    )
    if seed_resp is None or not seed_resp.attrs:
        compact_sample = build_v3_sample(strat_df, V3_SEED_LIMITS, max_chars=24000)
        seed_resp = call_structured_v33(
            llm,
            seed_prompt_head + compact_sample + "\n",
            "seed",
            alias_to_canon,
            tracker,
            dim_memory=dim_memory,
            max_tokens=4800,
            purpose="s16v36_seed_retry",
        )
    if seed_resp is None or not seed_resp.attrs:
        raise RuntimeError("Phase 1 Seed 生成失败，拒绝以空骨架继续")
    seed_items: list[V3AttrItem] = list(seed_resp.attrs)

    seed_by_name: dict[str, V3AttrItem] = {}
    for it in seed_items:
        if it.name not in seed_by_name:
            seed_by_name[it.name] = it
    for req_nm, req_obj, req_asp, req_sh, req_ev in (
        ("产品类型", "商品", "产品类型", "single_enum", ["type", "style"]),
        ("颜色", "主体", "颜色", "multi_enum", ["color", "black", "white", "silver"]),
    ):
        if req_nm not in seed_by_name:
            seed_by_name[req_nm] = V3AttrItem(
                name=req_nm, object=req_obj, aspect=req_asp, shape=req_sh,
                typical_values=[], evidence_terms=req_ev, dim="结构与规格",
                hint="依据标题/五点/SKU判断",
            )
    seed_list = list(seed_by_name.values())
    seed_summary_lines = [
        f"- {a.name} ({a.dim} | {a.object}·{a.aspect}, {a.shape}"
        + (f", 单位={a.unit}" if a.unit else "")
        + (f", 示例={' / '.join(a.typical_values[:3])}" if a.typical_values else "")
        + ")"
        for a in seed_list
    ]
    seed_block = "\n".join(seed_summary_lines)

    # Phase 2: 并发存在性确认 + 限量 Delta（每段 ≤ 6 个，区分基础遗漏与本段差异化微创新）
    def _run_band(item: tuple[str, str, pd.DataFrame]):
        bid, lbl, g_p = item
        sub_df = select_band_parents(g_p, max_n=24)
        sample = build_v3_sample(sub_df, V3_BAND_LIMITS, max_chars=26000)
        b_clue = band_diff_clues.get(lbl) or {}
        ph_line = "、".join(f"{x['phrase']}({x['lift']:.1f}x/{x['hits']}家)" for x in (b_clue.get("phrases") or [])) or "无显著特异短语"
        tg_line = "、".join(f"{x['tag']}({x['lift']:.1f}x/{x['hits']}家)" for x in (b_clue.get("tags") or [])) or "无"
        prompt = f"""你是亚马逊产品属性增量与差异化卖点发现专家。当前类目：【{cat_name}】 | 价格段：【{lbl}】。

## 已有核心骨架（Seed Schema — 绝对禁止改名或重复造同义列！）
{seed_block}

## 本价格段 0-LLM 统计显著偏高的差异化线索（优先核查是否构成独立差异化卖点，已被 Seed 覆盖则忽略）
- 相比其他价格段显著富集的正文短语：{ph_line}
- 相比其他价格段显著富集的 Special Feature 标签：{tg_line}

## 你的任务（克制增量 + 挖掘本段差异化卖点）
1. `present_seeds`：勾选上述 Seed Schema 中在本价格段样本里真实有体现的属性名（逐字符原样抄写）。
2. `delta_attrs`：仅当本段出现 Seed **完全未覆盖**的独立属性时才输出，**每段最多输出 6 个**，分为两类：
   - **① 基础遗漏补全**：本段高覆盖的独立部件或关键规格（`innovative: false`）；
   - **② 本段独有差异化 / 微创新卖点**：少数中高端或差异化爆款才具备的特色结构、智能交互、专属保护或体验升级，此类**务必标 `"innovative": true`**！
   - 严禁输出 `核心功能` / `附带配件` / `附加特色功能` 等口袋汇总列、严禁输出同义改名列、严禁把单个取值开成新列；
   - **检索词要求（重要）**：每条 `delta_attrs` 的 `evidence_terms` 请填写 **5~10 个**该卖点在亚马逊英文标题/五点中常见的同义词或短语，避免全表统计漏检！
{BOOL_VS_MODE_RULE}

4 大正交维度定义（每条 `delta_attrs` 必须选择其一填入 `dim`）：
{DIM_DEFINITIONS}

严格输出 JSON：
{{"present_seeds": ["骨架属性名1", ...], "delta_attrs": [{{"name": "...", "object": "...", "aspect": "2~8字标准维度", "dim": "核心功能|技术方案|材料材质|结构与规格", "shape": "bool|single_enum|multi_enum|numeric|raw_size", "unit": null, "typical_values": [...], "evidence_terms": ["en_term1", "en_term2", ...], "innovative": false, "hint": "..."}}]}}

## 本价格段样本（{lbl}）
{sample}
"""
        resp = call_structured_v33(
            llm, prompt, "delta", alias_to_canon, tracker, dim_memory=dim_memory, max_tokens=3400, purpose=f"s16v36_band_{bid}"
        )
        return bid, lbl, resp

    if len(groups_parents) > 1:
        with ThreadPoolExecutor(max_workers=min(8, len(groups_parents))) as ex:
            band_results = list(ex.map(_run_band, groups_parents))
    else:
        band_results = [_run_band(groups_parents[0])]

    seed_bands: dict[str, set[str]] = defaultdict(set)
    delta_pool: list[tuple[str, V3AttrItem]] = []
    for _bid, lbl, resp in band_results:
        if not resp:
            continue
        for snm in resp.present_seeds:
            if snm in seed_by_name:
                seed_bands[snm].add(lbl)
        for dat in resp.delta_attrs[:6]:
            if dat.name in seed_by_name:
                seed_bands[dat.name].add(lbl)
            else:
                delta_pool.append((lbl, dat))

    # Phase 3A: 确定性分桶合并同部件同维度 Delta（直接基于结构化 item.object）
    delta_buckets: dict[tuple[str, str], list[tuple[str, V3AttrItem]]] = defaultdict(list)
    for lbl, dat in delta_pool:
        part = dat.object or "整机"
        key = (part, dat.aspect) if dat.aspect != "其他创新" else (part, dat.name)
        delta_buckets[key].append((lbl, dat))

    all_nodes: dict[str, dict[str, Any]] = {}
    for a in seed_list:
        all_nodes[a.name] = {
            "item": a,
            "is_seed": True,
            "bands": set(seed_bands.get(a.name, set())),
            "aliases": [],
        }

    for (_obj, _asp), entries in delta_buckets.items():
        name_cnt = Counter(e[1].name for e in entries)
        canon_nm = sorted(name_cnt.keys(), key=lambda n: (-name_cnt[n], len(n), n))[0]
        if canon_nm in all_nodes:
            all_nodes[canon_nm]["bands"].update(e[0] for e in entries)
            continue
        rep_item = next(e[1] for e in entries if e[1].name == canon_nm)
        bands = {e[0] for e in entries}
        ev_all = sorted({t for _, it in entries for t in it.evidence_terms})[:12]
        tv_all = []
        for _, it in entries:
            for v in it.typical_values:
                if v not in tv_all:
                    tv_all.append(v)
        if rep_item.shape == "numeric":
            tv_all, _ = _filter_conflicting_typical_values(tv_all, rep_item.unit)
        rep_item = rep_item.model_copy(update={
            "evidence_terms": ev_all or rep_item.evidence_terms,
            "typical_values": (["是", "否"] if rep_item.shape == "bool" else tv_all[:6]),
            "innovative": any(it.innovative for _, it in entries),
        })
        all_nodes[canon_nm] = {
            "item": rep_item,
            "is_seed": False,
            "bands": bands,
            "aliases": sorted({it.name for _, it in entries if it.name != canon_nm}),
        }

    # Phase 3B: 全量（Seed + Delta）Cluster-First 聚类收口
    if len(all_nodes) >= 2:
        node_lines = [
            f"[{i}] {nm} | {'骨架' if nd['is_seed'] else '增量'} | {nd['item'].object}·{nd['item'].aspect} | {nd['item'].shape} | 示例={' / '.join(nd['item'].typical_values[:3])}"
            for i, (nm, nd) in enumerate(sorted(all_nodes.items(), key=lambda kv: (not kv[1]["is_seed"], kv[0])), 1)
        ]
        cluster_prompt = f"""你是电商产品属性体系终审归并专家。下面是类目【{cat_name}】的候选属性全集（含骨架与增量）。
请把**语义等价、同义重复、前后缀变体、或布尔列与同功能方式列重复**的属性聚成一簇（clusters），并选出最规范的 `canonical` 名称。

硬性规则：
1. 若簇内包含【骨架】属性，**优先以骨架属性名作为 `canonical`**；
2. 必须合并明显重叠的同义结构/过滤列；
   - **同一功能严禁同时保留“布尔开关列”与“方式/技术/结构列”**：若同时存在 `是否带X` / `是否X` 与 `X方式` / `X技术` / `X结构`（例如同时有 `是否防卡粮` + `防卡粮反转技术`、`是否带加热` + `加热方式`、`是否冰袋保鲜` + `冰袋冷藏保鲜`、`是否带冷藏保鲜` + `制冷方式`），或同功能存在多条布尔变体（如 `是否双向语音对讲` + `是否双向语音`、`是否夜视` + `是否带夜视`），**必须聚为一簇收敛为 1 列**；
{BOOL_VS_MODE_RULE}
   （若簇内既有 `是否支持X` 又有 `X方式`，一律保留 `X方式` 为 canonical）
3. 严禁把**不同物理部件**硬合并（如 `主体材质` ≠ `食碗材质`、`水箱容量` ≠ `料仓容量`、`商品尺寸` ≠ `板体厚度`）；
4. 必须保留 `产品类型` 与 `颜色`；
5. 只输出包含 ≥2 个属性的重复簇，无重复输出 `{{"clusters": []}}`。

候选属性全集：
{chr(10).join(node_lines)}

严格输出 JSON：{{"clusters": [{{"canonical": "规范名", "members": ["成员1", "成员2"]}}]}}
"""
        tracker.calls += 1
        try:
            c_raw = chat_json_retry(llm, cluster_prompt, temperature=0.0, max_tokens=3000, purpose="s16v36_cluster")
            c_parsed = V3ClusterResponse(**(c_raw if isinstance(c_raw, dict) else {}))
            tracker.first_pass += 1
            for cl in c_parsed.clusters:
                valid_members = [m for m in cl.members if m in all_nodes]
                if len(valid_members) < 2:
                    continue
                seed_members = [m for m in valid_members if all_nodes[m]["is_seed"]]
                if cl.canonical in seed_members:
                    canon = cl.canonical
                elif seed_members:
                    canon = sorted(seed_members, key=lambda m: (len(m), m))[0]
                elif cl.canonical in all_nodes:
                    canon = cl.canonical
                else:
                    canon = sorted(valid_members, key=lambda m: (len(m), m))[0]

                canon_item = all_nodes[canon]["item"]
                merged_members = [canon]
                for m in valid_members:
                    if m == canon or m not in all_nodes:
                        continue
                    if _is_cross_part_conflict(canon_item, all_nodes[m]["item"]):
                        continue
                    merged_members.append(m)
                if len(merged_members) < 2:
                    continue
                for m in merged_members:
                    if m == canon:
                        continue
                    popped = all_nodes.pop(m)
                    all_nodes[canon]["bands"].update(popped["bands"])
                    all_nodes[canon]["is_seed"] = all_nodes[canon]["is_seed"] or popped["is_seed"]
                    all_nodes[canon]["aliases"] = sorted(
                        set(all_nodes[canon]["aliases"]) | {m} | set(popped["aliases"])
                    )
                    ev_merged = sorted(set(all_nodes[canon]["item"].evidence_terms) | set(popped["item"].evidence_terms))[:12]
                    all_nodes[canon]["item"] = all_nodes[canon]["item"].model_copy(update={"evidence_terms": ev_merged})
        except Exception:
            tracker.failed += 1

    # Phase 3C: 0-LLM 全表行级+父体级覆盖率核验 + 严格主表门槛 + 差异化候选池分流
    sorted_groups = sorted(groups, key=lambda g: _band_sort_key(g[1]))
    sorted_parent_groups = sorted(groups_parents, key=lambda g: _band_sort_key(g[1]))
    band_blobs: dict[str, list[str]] = {
        lbl: [_row_text_blob(r) for _, r in grp.iterrows()]
        for _bid, lbl, grp in sorted_groups
    }
    band_parent_records: dict[str, list[tuple[str, str]]] = {}
    for _bid, lbl, grp in sorted_parent_groups:
        recs_p: list[tuple[str, str]] = []
        for _, r in grp.iterrows():
            title_v = str(r.get("标题") or r.get("title") or "").strip()
            recs_p.append((title_v, _row_text_blob(r)))
        band_parent_records[lbl] = recs_p

    total_rows_all = max(1, sum(len(v) for v in band_blobs.values()))
    total_parents_all = max(1, sum(len(v) for v in band_parent_records.values()))
    low_lbls = [g[1] for g in sorted_parent_groups[:min(2, len(sorted_parent_groups))]]
    high_lbls = [g[1] for g in sorted_parent_groups[-min(2, len(sorted_parent_groups)):]]

    kept_records: list[dict[str, Any]] = []
    diff_records: list[dict[str, Any]] = []
    dropped_low_cov: list[str] = []
    for nm, nd in all_nodes.items():
        it: V3AttrItem = nd["item"]
        hint_tmp = _synthesize_clean_hint(it)
        kws = set(k.lower() for k in it.evidence_terms if len(k.strip()) >= 2)
        kws.update(_hint_keywords(hint_tmp))
        pat = _v3_unit_pattern(it.unit, hint_tmp) or _unit_pattern(hint_tmp)
        has_matchers = bool(kws or pat is not None)

        tot_hits = 0
        for _lbl, blobs in band_blobs.items():
            tot_hits += sum(
                1 for b in blobs
                if (kws and any(k in b for k in kws)) or (pat is not None and pat.search(b) is not None)
            )

        parent_hits = 0
        low_hits, low_tot = 0, 0
        high_hits, high_tot = 0, 0
        max_band_cov = 0.0
        peak_band = ""
        ev_snippets: list[str] = []
        for lbl, precs in band_parent_records.items():
            ph = 0
            for title_v, b in precs:
                matched_k = next((k for k in kws if k in b), None) if kws else None
                matched_m = pat.search(b) if (matched_k is None and pat is not None) else None
                if matched_k is not None or matched_m is not None:
                    ph += 1
                    if len(ev_snippets) < 3:
                        if matched_k is not None:
                            pos = b.find(matched_k)
                        else:
                            pos = matched_m.start()
                        ctx_s = b[max(0, pos - 40):pos + 80].strip()
                        ev_snippets.append(f"[{lbl}] {title_v[:55]} | …{ctx_s}…")
            parent_hits += ph
            if len(precs) >= 5:
                bcov = ph / len(precs)
                if bcov > max_band_cov:
                    max_band_cov = bcov
                    peak_band = lbl
            if lbl in low_lbls:
                low_hits += ph
                low_tot += len(precs)
            if lbl in high_lbls:
                high_hits += ph
                high_tot += len(precs)

        full_cov = tot_hits / total_rows_all
        parent_cov = parent_hits / total_parents_all
        low_cov = low_hits / max(1, low_tot)
        high_cov = high_hits / max(1, high_tot)
        n_bands = len(nd["bands"])

        tier = "drop"
        if it.name in ("产品类型", "颜色"):
            tier = "core"
        elif not has_matchers:
            if (nd["is_seed"] and n_bands >= 1) or (n_bands >= 2):
                tier = "core"
            elif n_bands >= 1:
                tier = "diff_candidate"
        elif it.innovative:
            if (
                (parent_hits >= 2 and high_cov >= 0.04 and high_cov >= 1.8 * max(low_cov, 0.01))
                or (n_bands >= 2 and full_cov >= 0.03 and parent_hits >= 2)
            ):
                tier = "core"
            elif (parent_hits >= 3 and full_cov >= 0.005) or (parent_hits >= 2 and max_band_cov >= 0.06):
                tier = "diff_candidate"
        elif nd["is_seed"]:
            if full_cov >= 0.03 and tot_hits >= 3 and parent_hits >= 2:
                tier = "core"
            elif (parent_hits >= 3 and full_cov >= 0.005) or (parent_hits >= 2 and max_band_cov >= 0.06):
                tier = "diff_candidate"
        else:
            if (
                (n_bands >= 2 and full_cov >= 0.03 and tot_hits >= 3 and parent_hits >= 2)
                or (full_cov >= 0.10 and tot_hits >= 5 and parent_hits >= 3)
            ):
                tier = "core"
            elif (parent_hits >= 3 and full_cov >= 0.005) or (parent_hits >= 2 and max_band_cov >= 0.06):
                tier = "diff_candidate"

        if tier == "drop":
            dropped_low_cov.append(it.name)
            continue

        rec = {
            "item": it,
            "tier": tier,
            "is_seed": nd["is_seed"],
            "n_bands": n_bands,
            "aliases": nd["aliases"],
            "full_cov": round(full_cov, 3),
            "full_hits": tot_hits,
            "parent_hits": parent_hits,
            "parent_cov": round(parent_cov, 3),
            "peak_band": peak_band,
            "max_band_cov": round(max_band_cov, 3),
            "bands": sorted(nd["bands"], key=_band_sort_key),
            "ev_snippets": ev_snippets,
            "auto_judge_reason": "",
        }
        if tier == "core":
            kept_records.append(rec)
        else:
            diff_records.append(rec)

    diff_records.sort(key=lambda r: (-r["parent_hits"], -r["max_band_cov"], r["item"].name))
    if len(diff_records) > 20:
        dropped_low_cov.extend(r["item"].name for r in diff_records[20:])
        diff_records = diff_records[:20]

    # Phase 3C+: 对低覆盖/单段差异化候选池带真实原文做 1 次自动价值裁决（取代人工勾选）
    dropped_auto_rejected: list[dict[str, str]] = []
    if diff_records:
        core_names_str = "、".join(r["item"].name for r in kept_records)
        cand_blocks: list[str] = []
        for r in diff_records:
            it = r["item"]
            snips = "\n    ".join(r["ev_snippets"]) if r["ev_snippets"] else "(无英文原文片段，仅在部分价段被提及)"
            cand_blocks.append(
                f"- {it.name} | {it.dim}·{it.aspect} | 命中父体={r['parent_hits']}/{total_parents_all}({r['parent_cov']*100:.1f}%) | 峰值段={r['peak_band']}({r['max_band_cov']*100:.1f}%)\n"
                f"  说明：{it.hint or '无'}\n"
                f"  原文实证：\n    {snips}"
            )
        judge_prompt = f"""你是资深亚马逊选品属性终审裁判（全自动无人值守模式）。
下面是一批在类目【{cat_name}】中全表覆盖率较低（0.5%~3%）或仅集中在少数价格段的“差异化候选属性”，以及已经入选的主表属性。

## 已入选主表属性（不得输出与主表重复或近义的属性！）
{core_names_str}

## 4 条结构化逐项打分标准（全部为 true 才允许晋升主表，任一为 false 即淘汰）
1. `is_product_feature`：是商品本体功能/技术/结构/规格（如隐私遮蔽、双摄、增氧、可调高度、特定安全结构），而非边缘附赠配件（如清洁刷、说明书、通用线缆、便携提手等非核心选品卖点）；
2. `has_real_evidence`：原文实证确凿证明商家明确提供了该卖点，而非关键词误匹配；
3. `not_covered_by_core`：与上面「已入选主表属性」语义不重复，未被主表属性或枚举值覆盖；
4. `is_comparable_diff`：具备真实类目选品区分度（能明确区分体验/安全/性能/档次），非毫无对比价值的个案噱头。

## 待裁决候选属性（共 {len(diff_records)} 条）
{chr(10).join(cand_blocks)}

严格输出 JSON（必须覆盖全部候选属性名，4 个布尔字段齐全）：
{{"decisions": {{"属性名": {{"is_product_feature": true, "has_real_evidence": true, "not_covered_by_core": true, "is_comparable_diff": true, "reason": "15字内理由"}}}}}}
"""
        tracker.calls += 1
        try:
            j_raw = chat_json_retry(llm, judge_prompt, temperature=0.0, max_tokens=2800, purpose="s16v36_diff_judge")
            j_parsed = V3DiffJudgeResponse(**(j_raw if isinstance(j_raw, dict) else {}))
            tracker.first_pass += 1
            for r in diff_records:
                nm = r["item"].name
                dec = j_parsed.decisions.get(nm)
                if dec:
                    rubric_present = dec.is_product_feature or dec.has_real_evidence or dec.not_covered_by_core or dec.is_comparable_diff
                    accepted = (
                        bool(dec.is_product_feature and dec.has_real_evidence and dec.not_covered_by_core and dec.is_comparable_diff)
                        if rubric_present
                        else bool(dec.keep)
                    )
                else:
                    accepted = False
                if accepted and dec:
                    r["tier"] = "diff_auto_kept"
                    r["auto_judge_reason"] = dec.reason.strip()
                    kept_records.append(r)
                else:
                    dropped_auto_rejected.append({
                        "name": nm,
                        "parent_hits": r["parent_hits"],
                        "reason": (dec.reason.strip() if dec and dec.reason.strip() else "未通过4维价值裁决"),
                    })
        except Exception:
            tracker.failed += 1
            for r in diff_records:
                dropped_auto_rejected.append({
                    "name": r["item"].name,
                    "parent_hits": r["parent_hits"],
                    "reason": "自动裁决调用异常",
                })

    # Phase 3B2: 终审全量语义重叠去重（消除晋升后核心列与差异化列之间的拆列/包容/开关与多态重叠）
    if len(kept_records) > 6:
        by_name_k: dict[str, dict[str, Any]] = {r["item"].name: r for r in kept_records}
        grouped_lines: list[str] = []
        idx_no = 0
        for dim_lbl in VALID_DIMS:
            dim_recs = [r for r in kept_records if r["item"].dim == dim_lbl]
            if not dim_recs:
                continue
            grouped_lines.append(f"### {dim_lbl}")
            for r in dim_recs:
                it = r["item"]
                vals_s = " / ".join(it.typical_values[:4]) if it.typical_values else ("是 / 否" if it.shape == "bool" else "待定")
                hint_s = (it.hint or "")[:45]
                grouped_lines.append(f"[{idx_no}] {it.name} | {it.dim} | {it.shape} | 值={vals_s} | {hint_s}")
                idx_no += 1

        final_dedupe_prompt = f"""你是资深的电商选品属性体系去重终审专家。
下面是类目【{cat_name}】经过晋升后即将进入最终导出的全部候选属性列表（按四大宏观维度分组）。
由于前置多价格段提取和差异化晋升各自独立，列表中可能存在同一概念被拆成多列的“重复/高度重叠列”。
你的唯一任务是：**找出所有语义重复、包含或可完全由同一列承载的属性组并合并为唯一的标准列名**，绝不改变不重复的独立属性。

## 必须合并的 4 类通用重叠模式
1. **同概念拆分成多个同义结构/功能列**：例如同一结构/功能被分别命名为 `X1结构` / `X2结构` / `X3设计`（或 `分餐双碗分流结构` / `分食隔板结构` / `双宠分粮结构`），必须合并为覆盖最全、表述最规范的 1 列；
2. **父子包含重叠（多态列 vs 布尔细分列）**：例如同时存在 `XX方式`（取值含具体方案A）和 `是否方案A` / `是否XX保鲜`（纯粹是 `XX方式` 的某一个枚举值），必须保留多态名词列或信息量更完整的一列，吞并狭窄布尔列；
3. **同语义布尔开关 vs 方式/结构/技术列**：例如同时存在 `是否防翻` 与 `锁扣防翻结构`、`是否联网` 与 `联网控制方式`、`是否可调` 与 `高度调节方式`，保留唯一最准确一列并吞并另一列；
4. **同部件同维度近义参数列**：例如 `电池续航时长` 与 `备用电池续航`、`摄像头视角` 与 `摄像头旋转角度`、`温控档位` 与 `温度调节范围`（同一测试口径可由一列承载），合并为 1 列。

## 严格禁止合并（独立物理部件或独立概念）
- 不同物理独立部件的**材质 / 容量 / 容积 / 尺寸 / 重量 / 厚度 / 数量**（如主体材质 vs 食盆材质、水箱容量 vs 料仓容量）绝不合并；
- **尺寸**与**厚度**绝不合并；
- **产品类型**、**颜色**必须保留原名且不得与其他属性合并；
- 仅在语义确凿重复或包含时才放入 `clusters`，无重复的属性不要输出。

## 待终审属性全表（共 {len(kept_records)} 条）
{chr(10).join(grouped_lines)}

严格输出 JSON（`canonical` 与 `members` 必须填写精确的中文属性名，不含 `[编号]` 前缀，`members` 至少包含 2 个名）：
{{"clusters": [{{"canonical": "保留的规范属性名", "members": ["保留的规范属性名", "被合并的重复属性名"]}}]}}
"""
        tracker.calls += 1
        try:
            fd_raw = chat_json_retry(llm, final_dedupe_prompt, temperature=0.0, max_tokens=2400, purpose="s16v36_final_dedupe")
            fd_parsed = V3ClusterResponse(**(fd_raw if isinstance(fd_raw, dict) else {}))
            tracker.first_pass += 1
            consumed_names: set[str] = set()
            for cl in fd_parsed.clusters:
                clean_canon = re.sub(r"^\[\d+\]\s*", "", str(cl.canonical or "").strip())
                raw_members = [re.sub(r"^\[\d+\]\s*", "", str(m or "").strip()) for m in (cl.members or [])]
                if clean_canon and clean_canon not in raw_members:
                    raw_members = [clean_canon] + raw_members
                valid_members: list[str] = []
                for m in raw_members:
                    if m in by_name_k and m not in consumed_names and m not in valid_members:
                        valid_members.append(m)
                if len(valid_members) < 2:
                    continue
                if "产品类型" in valid_members or "颜色" in valid_members:
                    valid_members = [m for m in valid_members if m not in ("产品类型", "颜色")]
                    if len(valid_members) < 2:
                        continue

                seed_members = [m for m in valid_members if by_name_k[m]["is_seed"]]
                if seed_members:
                    if clean_canon in seed_members:
                        canon_nm = clean_canon
                    else:
                        canon_nm = sorted(
                            seed_members,
                            key=lambda m: (-by_name_k[m]["parent_hits"], -by_name_k[m]["full_cov"], len(m), m),
                        )[0]
                elif clean_canon in valid_members:
                    canon_nm = clean_canon
                else:
                    canon_nm = sorted(
                        valid_members,
                        key=lambda m: (-by_name_k[m]["parent_hits"], -by_name_k[m]["full_cov"], len(m), m),
                    )[0]

                canon_rec = by_name_k[canon_nm]
                canon_item = canon_rec["item"]
                mergeable: list[str] = []
                for m in valid_members:
                    if m == canon_nm:
                        continue
                    if _is_cross_part_conflict(canon_item, by_name_k[m]["item"]):
                        continue
                    mergeable.append(m)
                if not mergeable:
                    continue

                consumed_names.add(canon_nm)
                for m in mergeable:
                    pop_rec = by_name_k.pop(m)
                    consumed_names.add(m)
                    if pop_rec["tier"] == "core" and canon_rec["tier"] != "core":
                        canon_rec["tier"] = "core"
                    canon_rec["is_seed"] = canon_rec["is_seed"] or pop_rec["is_seed"]
                    merged_bands = sorted(set(canon_rec["bands"]) | set(pop_rec["bands"]), key=_band_sort_key)
                    canon_rec["bands"] = merged_bands
                    canon_rec["n_bands"] = len(merged_bands)
                    canon_rec["aliases"] = sorted(set(canon_rec["aliases"]) | {m} | set(pop_rec["aliases"]))
                    canon_rec["full_cov"] = max(canon_rec["full_cov"], pop_rec["full_cov"])
                    canon_rec["full_hits"] = max(canon_rec["full_hits"], pop_rec["full_hits"])
                    canon_rec["parent_hits"] = max(canon_rec["parent_hits"], pop_rec["parent_hits"])
                    canon_rec["parent_cov"] = max(canon_rec["parent_cov"], pop_rec["parent_cov"])
                    canon_rec["max_band_cov"] = max(canon_rec["max_band_cov"], pop_rec["max_band_cov"])
                    ev_merged = sorted(set(canon_rec["item"].evidence_terms) | set(pop_rec["item"].evidence_terms))[:12]
                    canon_rec["item"] = canon_rec["item"].model_copy(update={"evidence_terms": ev_merged})
            kept_records = [r for r in kept_records if r["item"].name in by_name_k]
        except Exception:
            tracker.failed += 1

    if max_attrs and max_attrs > 0 and len(kept_records) > max_attrs:
        seeds_k = [r for r in kept_records if r["is_seed"] or r["item"].name in ("产品类型", "颜色")]
        deltas_k = [r for r in kept_records if r not in seeds_k]
        deltas_k.sort(key=lambda r: (-r["n_bands"], -r["full_cov"], r["item"].name))
        allow_d = max(0, max_attrs - len(seeds_k))
        dropped_low_cov.extend(r["item"].name for r in deltas_k[allow_d:])
        kept_records = seeds_k + deltas_k[:allow_d]

    # Phase 3D: 分批并发中文取值、4大维度复核与 hint 规范润色
    all_polish_records = kept_records
    dim_memory_hits = 0
    if all_polish_records:
        batch_size = 32
        batches = [all_polish_records[i:i + batch_size] for i in range(0, len(all_polish_records), batch_size)]

        def _polish_batch(idx_batch: tuple[int, list[dict[str, Any]]]) -> dict[str, V3HintPolishItem]:
            b_idx, b_recs = idx_batch
            polish_lines = [
                f"- {r['item'].name} | 当前大类={r['item'].dim} | 形态={r['item'].shape} | 单位={r['item'].unit or '无'} | 原典型值={' / '.join(r['item'].typical_values[:6])} | 原说明={r['item'].hint[:50]}"
                for r in b_recs
            ]
            polish_prompt = f"""你是亚马逊商品属性标注规范专家。请把下列类目【{cat_name}】的最终属性取值、4大维度归属与说明统一润色为**规范中文**，供下游标注模型直接执行。

4 大正交维度定义：
{DIM_DEFINITIONS}

硬性规则：
1. 输出 key 必须与输入属性名完全一致，严禁增删或改名；
2. 复核 `dim` 归属（必须为 `核心功能` / `技术方案` / `材料材质` / `结构与规格` 之一；凡数值或尺寸属性一律归入 `结构与规格`，认证一律归入 `材料材质`）；
3. 布尔属性（形态=bool）`typical_values` 固定 `["是", "否"]`，`hint` 写清判“是”的明确依据；
4. 单选/多选属性：`typical_values` 全部译为规范中文枚举（可保留业界通用英文专有名词/型号如 `HEPA H13` / `BPA-Free` / `WiFi 2.4G` / `USB-C` / `R32` / `End Grain`）；绝不允许在枚举里混入 `是`/`否`/`True`/`False`；
5. 数值属性（形态=numeric）：`typical_values` 只写统一单位下的纯数字或单一单位写法，绝不混用第二种单位；
6. `商品尺寸`（raw_size）：`typical_values` 留空或只保留长宽高示例（绝对不要放容量如 4L/5L），`hint` 写“原样抄录外形长宽高含原单位，不换算”；
7. 严格输出 JSON：{{"items": {{"属性名": {{"dim": "4大维度之一", "typical_values": ["中文值1", "中文值2"], "hint": "25字内中文判定边界"}}}}}}

待润色属性：
{chr(10).join(polish_lines)}
"""
            tracker.calls += 1
            try:
                p_raw = chat_json_retry(llm, polish_prompt, temperature=0.0, max_tokens=4096, purpose=f"s16v36_hint_cn_{b_idx}")
                p_parsed = V3HintPolishResponse(**(p_raw if isinstance(p_raw, dict) else {}))
                tracker.first_pass += 1
                return p_parsed.items
            except Exception:
                tracker.failed += 1
                return {}

        polished_items: dict[str, V3HintPolishItem] = {}
        if len(batches) > 1:
            with ThreadPoolExecutor(max_workers=min(3, len(batches))) as ex:
                for part in ex.map(_polish_batch, enumerate(batches)):
                    polished_items.update(part)
        else:
            polished_items.update(_polish_batch((0, batches[0])))

        dim_memory_hits = 0
        for r in all_polish_records:
            it: V3AttrItem = r["item"]
            upd = polished_items.get(it.name)
            new_tv = list(it.typical_values)
            new_hint = it.hint
            cand_dim = upd.dim.strip() if (upd and upd.dim.strip() in VALID_DIMS) else it.dim
            is_cert_item = (it.shape not in ("numeric",)) and (_is_cert_text(it.name) or _is_cert_text(it.aspect))
            new_dim, hit_mem = _arbitrate_dim_generic(
                it.name, it.aspect, it.shape, cand_dim, is_cert=is_cert_item, dim_memory=dim_memory
            )
            if hit_mem:
                dim_memory_hits += 1
            if it.shape == "bool":
                new_tv = ["是", "否"]
                if upd and upd.hint.strip():
                    new_hint = upd.hint.strip()
            elif it.shape == "raw_size":
                src_tv = upd.typical_values if (upd and upd.typical_values) else new_tv
                new_tv = [v for v in src_tv if not _is_volume_only_size_str(v)]
                if upd and upd.hint.strip():
                    new_hint = upd.hint.strip()
            else:
                if upd and upd.typical_values:
                    cleaned_tv, _ = _clean_tv_list(upd.typical_values)
                    cleaned_tv = [v for v in cleaned_tv if v.lower() not in {"是", "否", "true", "false", "未明确"}]
                    if it.shape == "numeric":
                        cleaned_tv, _ = _filter_conflicting_typical_values(cleaned_tv, it.unit)
                    if cleaned_tv:
                        new_tv = cleaned_tv[:6]
                new_tv = [v for v in new_tv if v.lower() not in {"是", "否", "true", "false", "未明确"}]
                if upd and upd.hint.strip():
                    new_hint = upd.hint.strip()
            r["item"] = it.model_copy(update={"dim": new_dim, "typical_values": new_tv, "hint": new_hint})

    def _serialize_rec(r: dict[str, Any]) -> dict[str, Any]:
        it = r["item"]
        return {
            "name": it.name,
            "object": it.object,
            "aspect": it.aspect,
            "dim": it.dim,
            "shape": it.shape,
            "unit": it.unit,
            "typical_values": it.typical_values,
            "evidence_terms": it.evidence_terms,
            "hint": _synthesize_clean_hint(it),
            "source": "llm_v36",
            "tier": r["tier"],
            "auto_judge_reason": r.get("auto_judge_reason", ""),
            "modified": False,
            "runs": max(1, r["n_bands"]) + (2 if r["is_seed"] else 0),
            "innovative": it.innovative,
            "aliases": r["aliases"],
            "full_cov": r["full_cov"],
            "full_hits": r["full_hits"],
            "parent_hits": r["parent_hits"],
            "parent_cov": r["parent_cov"],
            "peak_band": r["peak_band"],
            "max_band_cov": r["max_band_cov"],
            "bands": r["bands"],
        }

    final_attrs = [_serialize_rec(r) for r in kept_records]

    # Phase 3E: 自动生成轻量属性依赖图谱（Attribute Dependency DAG）用于下游条件标注剪枝
    attr_graph: dict[str, Any] = {
        "gates": [],
        "implies": [],
        "root_attrs": [a["name"] for a in final_attrs],
        "gated_attrs": [],
        "stats": {"gate_count": 0, "imply_count": 0, "dropped_invalid": 0, "max_depth": 0},
    }
    if build_graph and len(final_attrs) >= 6:
        graph_lines = [
            f"- {a['name']} | {a['dim']} | {a['shape']} | 值={' / '.join((a.get('typical_values') or [])[:5]) or '是/否'}"
            for a in final_attrs
        ]
        graph_prompt = f"""你是资深电商商品属性知识图谱架构师。
下面是一套为类目【{cat_name}】提取好的最终商品属性表（共 {len(final_attrs)} 列）。
请在不增加或改写任何属性名的前提下，自动构建一张用于**下游商品标注条件剪枝**的“轻量属性依赖有向无环图（Attribute Dependency DAG）”。

## 两种边类型
1. **`gates`（强门控依赖，用于跳过无效标注）**：
   - 仅当某子属性在父开关/父硬件不存在时**物理或功能上必然无意义（应直接填 `不适用`）**，才建立门控边；
   - 例如：没有摄像头则 `摄像头分辨率` / `摄像头视角` / `夜视` 等无意义；无联网能力则 `手机APP控制` / `远程记录` 无意义；无除湿压缩机/无泵则排水泵相关属性无意义；
   - **优先把父节点挂在明确的二元功能开关（`是否*`）或具体实现方式列（如 `联网方式`、`供电方式`、`保鲜方式`）上**，不要拿宽泛的 `产品类型` 硬锁子属性；
   - **宁缺毋滥**：如果是构造简单的纯物理日用品（所有商品都有材质/尺寸/形状且无强依赖硬件开关），返回 `"gates": []` 完全正常，**禁止强行捏造弱依赖**；`主体材质`、`商品尺寸`、`商品重量`、`颜色`、`产品类型` 绝不能作为被门控子属性。
2. **`implies`（类型强先验蕴含，仅作软校验线索）**：
   - 例如当 `产品类型` 明确为纯无电机械型或某专有形态时，可推导另一属性的典型默认值；无把握则留空 `[]`。

## 最终属性列表
{chr(10).join(graph_lines)}

严格输出 JSON（属性名必须逐字匹配上表；无强门控时返回空列表）：
{{
  "gates": [
    {{"child": "子属性名", "parent": "父属性名", "when_in": ["是"], "when_not_in": [], "fallback_value": "不适用", "reason": "15字内依据"}}
  ],
  "implies": [
    {{"source": "源属性名", "when_in": ["某枚举值"], "target": "目标属性名", "implied_value": "先验取值", "reason": "15字内依据"}}
  ]
}}
"""
        tracker.calls += 1
        try:
            g_raw = chat_json_retry(llm, graph_prompt, temperature=0.0, max_tokens=2000, purpose="s16v36_attr_graph")
            g_parsed = V3AttrGraphResponse(**(g_raw if isinstance(g_raw, dict) else {}))
            tracker.first_pass += 1
            attr_graph = _validate_attr_graph(g_parsed, final_attrs)
            if attr_graph.get("gates"):
                attr_graph = verify_and_update_attr_graph(llm, cat_name, final_attrs, attr_graph, pool, tracker)
        except Exception:
            tracker.failed += 1

    # Auto-Gate: 0-LLM 全自动质量自检门禁（纯通用判定，零行业词）
    gate_checks = {
        "attr_count_ge_10": len(final_attrs) >= 10,
        "bare_name_eq_0": sum(1 for a in final_attrs if a["name"] in BARE_NAMES_STRICT) == 0,
        "bool_shape_conflict_eq_0": sum(
            1 for a in final_attrs
            if (a["name"].startswith("是否") and a["shape"] != "bool")
            or (a["shape"] == "bool" and (not a["name"].startswith("是否") or a["typical_values"] != ["是", "否"]))
        ) == 0,
        "dual_unit_eq_0": sum(
            1 for a in final_attrs
            if a["shape"] == "numeric" and a["unit"] and _filter_conflicting_typical_values(a["typical_values"], a["unit"])[1]
        ) == 0,
        "nonbool_yesno_eq_0": sum(
            1 for a in final_attrs
            if a["shape"] != "bool" and any(str(v).lower() in {"是", "否", "true", "false"} for v in (a["typical_values"] or []))
        ) == 0,
        "multi_aspect_eq_0": sum(
            1 for a in final_attrs if re.search(r"[·•/|,，、;；]", str(a.get("aspect") or ""))
        ) == 0,
        "spec_in_core_eq_0": sum(
            1 for a in final_attrs
            if a["dim"] == "核心功能" and a["shape"] in ("numeric", "raw_size")
        ) == 0,
        "cert_in_material_eq_0": sum(
            1 for a in final_attrs
            if "材质" in a["name"]
            and not any(k in a["name"] for k in ("食品级", "安全"))
            and any(_is_cert_text(v) for v in (a["typical_values"] or []))
        ) == 0,
    }
    auto_gate = {
        "passed": all(gate_checks.values()),
        "checks": gate_checks,
        "failed_checks": [k for k, ok in gate_checks.items() if not ok],
    }

    dim_memory_saved = 0
    if auto_gate["passed"] and dim_memory_path:
        dim_memory_saved = persist_dim_memory(dim_memory_path, final_attrs, cat_name)

    diff_auto_kept_cnt = sum(1 for a in final_attrs if a["tier"] == "diff_auto_kept")
    _emit(
        f"Step16 V3.6 零词表全自动完成: Seed={len(seed_list)} · 最终={len(final_attrs)} "
        f"(其中自动晋升差异化={diff_auto_kept_cnt}) · 记忆锁命中={dim_memory_hits}/写入={dim_memory_saved} · "
        f"自动拒收={len(dropped_auto_rejected)} · 底线丢弃={len(dropped_low_cov)} · AutoGate={'PASS' if auto_gate['passed'] else 'FAIL'}"
    )
    return {
        "attrs": final_attrs,
        "auto_gate": auto_gate,
        "guardrail": tracker.as_dict(),
        "high_cov_kv_count": len(kv_info["high_cov_kv_keys"]),
        "seed_count": len(seed_list),
        "delta_count": sum(1 for nd in all_nodes.values() if not nd["is_seed"]),
        "dim_memory_hits": dim_memory_hits,
        "dim_memory_saved": dim_memory_saved,
        "dropped_auto_rejected": dropped_auto_rejected,
        "dropped_low_cov": dropped_low_cov,
        "attr_graph": attr_graph,
    }


# ---- Unit normalization helper (from stability scorer) ----
_UNIT_MAP: dict[str, str] = {
    "l": "L", "liter": "L", "liters": "L", "litre": "L", "litres": "L", "升": "L",
    "ml": "mL", "milliliter": "mL", "milliliters": "mL", "毫升": "mL",
    "gal": "gal", "gallon": "gal", "gallons": "gal", "加仑": "gal",
    "oz": "oz", "fl oz": "oz", "fl.oz": "oz", "ounce": "oz", "ounces": "oz", "盎司": "oz",
    "lb": "lb", "lbs": "lb", "pound": "lb", "pounds": "lb", "磅": "lb",
    "kg": "kg", "kilogram": "kg", "kilograms": "kg", "千克": "kg", "公斤": "kg",
    "g": "g", "gram": "g", "grams": "g", "克": "g",
    "db": "dB", "decibel": "dB", "decibels": "dB", "分贝": "dB",
    "w": "W", "watt": "W", "watts": "W", "瓦": "W", "瓦特": "W",
    "v": "V", "volt": "V", "volts": "V", "伏": "V", "伏特": "V",
    "mah": "mAh", "毫安": "mAh", "毫安时": "mAh",
    "in": "in", "inch": "in", "inches": "in", "英寸": "in",
    "cm": "cm", "厘米": "cm", "mm": "mm", "毫米": "mm",
    "m": "m", "meter": "m", "meters": "m", "米": "m",
    "ft": "ft", "foot": "ft", "feet": "ft", "英尺": "ft",
    "sqft": "sqft", "sq ft": "sqft", "square feet": "sqft", "square_feet": "sqft", "平方英尺": "sqft",
    "pint": "pint", "pints": "pint", "品脱": "pint",
    "day": "day", "days": "day", "天": "day",
    "hr": "hr", "hrs": "hr", "hour": "hr", "hours": "hr", "小时": "hr",
    "min": "min", "mins": "min", "minute": "min", "minutes": "min", "分钟": "min",
    "sec": "sec", "s": "sec", "secs": "sec", "second": "sec", "seconds": "sec", "秒": "sec",
    "week": "week", "weeks": "week", "周": "week",
    "month": "month", "months": "month", "月": "month", "个月": "month",
    "cup": "cup", "cups": "cup", "杯": "cup",
    "档": "gear", "档位": "gear", "gear": "gear", "speed": "gear", "speeds": "gear",
    "个": "pcs", "只": "pcs", "件": "pcs", "支": "pcs", "片": "pcs", "片装": "pcs", "pack": "pcs", "packs": "pcs", "pcs": "pcs", "颗": "pcs", "blades": "pcs", "bowls": "pcs", "items": "pcs",
    "餐": "meal", "餐/天": "meal", "meal": "meal", "meals": "meal", "次": "count", "份": "portion", "portion": "portion", "portions": "portion", "层": "layer", "层数": "layer",
    "rpm": "rpm", "转/分钟": "rpm", "°c": "°C", "c": "°C", "摄氏度": "°C", "°f": "°F", "f": "°F", "华氏度": "°F",
    "度": "deg", "°": "deg", "degree": "deg", "degrees": "deg",
}



def _norm_unit(unit: Any, hint: str = "") -> str:
    raw = str(unit or "").strip()
    if not raw or raw.lower() in ("none", "null", "无"):
        m = re.search(r"单位\s*[=:：]?\s*([^；;，,\n]+)", str(hint or ""))
        if not m:
            m = re.search(r"统一(?:用|为)\s*([^；;，,\n]+?)\s*单位", str(hint or ""))
        raw = m.group(1).strip() if m else ""
    if not raw or raw.lower() in ("none", "null", "无"):
        return ""
    key = re.sub(r"\s+", " ", raw.lower()).strip()
    return _UNIT_MAP.get(key, raw.lower())




# ---- Semantic matching helpers (for Stage 1A dual-sample consensus) ----
_PART_TOKENS = (
    "主箱", "水箱", "废水箱", "净水箱", "清水箱", "料仓", "粮仓", "食盆", "食碗", "碗体",
    "刀片", "刀盘", "底座", "支架", "过滤", "滤芯", "滤网", "海绵", "水泵", "电机",
    "电池", "电源线", "充电器", "出水口", "水龙头", "进料口", "软管", "面板", "盖子", "盖",
)
_STEM_AFFIX_RE = re.compile(r"(是否|有无|带|支持|方式|模式|类型|结构|技术|功能|设计|水平|能力|参数|指标|配置)")


def _bigrams(text: str) -> set[str]:
    s = re.sub(r"[\s·•/|,:：;；()（）\[\]【】\-_]+", "", str(text or "").lower())
    if not s:
        return set()
    if len(s) == 1:
        return {s}
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _dice(a: str, b: str) -> float:
    ba, bb = _bigrams(a), _bigrams(b)
    if not ba or not bb:
        return 0.0
    return (2.0 * len(ba & bb)) / (len(ba) + len(bb))



_GENERIC_OBJECTS = {"", "整机", "机身", "整体", "产品", "设备", "主机"}


def _extract_part_tag(attr: dict[str, Any]) -> str:
    obj = str(attr.get("object") or "").strip()
    nm = str(attr.get("name") or "")
    for tok in _PART_TOKENS:
        if tok in nm or tok in obj:
            return tok
    if obj not in _GENERIC_OBJECTS:
        return obj
    return ""


def _cross_part_conflict(a1: dict[str, Any], a2: dict[str, Any]) -> bool:
    p1, p2 = _extract_part_tag(a1), _extract_part_tag(a2)
    if p1 and p2 and p1 != p2:
        # 容许近义容器词互相映射（如 料仓/粮仓, 碗体/食碗/食盆, 主体/整机）
        syn_groups = ({"料仓", "粮仓"}, {"食盆", "食碗", "碗体"}, {"水箱", "清水箱", "净水箱", "主箱"})
        if not any(p1 in g and p2 in g for g in syn_groups):
            return True
    n1, n2 = str(a1.get("name") or ""), str(a2.get("name") or "")
    if ("厚度" in n1) != ("厚度" in n2):
        return True
    if ("功率" in n1 and "容量" in n2) or ("容量" in n1 and "功率" in n2):
        return True
    return False


def _clean_hint_boundary(hint: str) -> str:
    s = str(hint or "").strip()
    s = re.sub(r"形态[:：][^；;]+[；;]?", "", s)
    s = re.sub(r"典型取值[:：][^；;]+[；;]?", "", s)
    s = re.sub(r"单位[:：=][^；;]+[；;]?", "", s)
    return s.strip()


def _tv_similarity(a1: dict[str, Any], a2: dict[str, Any]) -> float:
    sh1, sh2 = str(a1.get("shape") or ""), str(a2.get("shape") or "")
    if sh1 == "bool" and sh2 == "bool":
        return 1.0 if (a1.get("typical_values") == ["是", "否"] and a2.get("typical_values") == ["是", "否"]) else 0.5
    if sh1 == "numeric" and sh2 == "numeric":
        u1, u2 = _norm_unit(a1.get("unit"), a1.get("hint", "")), _norm_unit(a2.get("unit"), a2.get("hint", ""))
        return 1.0 if u1 == u2 else 0.0
    if sh1 == "raw_size" and sh2 == "raw_size":
        return 1.0
    tv1 = [str(x).strip() for x in (a1.get("typical_values") or []) if str(x).strip()]
    tv2 = [str(x).strip() for x in (a2.get("typical_values") or []) if str(x).strip()]
    if not tv1 or not tv2:
        return 0.5 if sh1 == sh2 else 0.0
    # 枚举 vs bool 只按部分匹配
    s1 = sum(max(_dice(x, y) for y in tv2) for x in tv1) / len(tv1)
    s2 = sum(max(_dice(y, x) for x in tv1) for y in tv2) / len(tv2)
    return 0.5 * (s1 + s2)


def _jaccard(s1: set[str], s2: set[str]) -> float:
    u = s1 | s2
    return (len(s1 & s2) / len(u)) if u else 0.0


def match_semantic_pairs(attrs1: list[dict[str, Any]], attrs2: list[dict[str, Any]]) -> dict[str, Any]:
    m1 = {a["name"]: a for a in attrs1}
    m2 = {a["name"]: a for a in attrs2}

    exact_names = sorted(set(m1) & set(m2))
    exact_pairs = [(m1[nm], m2[nm]) for nm in exact_names]

    u1 = [a for a in attrs1 if a["name"] not in m2]
    u2 = [a for a in attrs2 if a["name"] not in m1]

    cands: list[tuple[float, int, int, str]] = []
    for i, a1 in enumerate(u1):
        for j, a2 in enumerate(u2):
            if _cross_part_conflict(a1, a2):
                continue
            nm1, nm2 = a1["name"], a2["name"]
            al1 = {str(x).strip() for x in (a1.get("aliases") or [])} | {nm1}
            al2 = {str(x).strip() for x in (a2.get("aliases") or [])} | {nm2}
            if al1 & al2:
                cands.append((1.0, i, j, "alias"))
                continue

            st1 = _STEM_AFFIX_RE.sub("", nm1)
            st2 = _STEM_AFFIX_RE.sub("", nm2)
            name_sim = max(_dice(nm1, nm2), _dice(st1, st2) if (st1 and st2) else 0.0)
            ev1 = {str(t).strip().lower() for t in (a1.get("evidence_terms") or []) if len(str(t).strip()) >= 2}
            ev2 = {str(t).strip().lower() for t in (a2.get("evidence_terms") or []) if len(str(t).strip()) >= 2}
            ev_sim = _jaccard(ev1, ev2)
            tv_sim = _tv_similarity(a1, a2)

            if ev1 and ev2:
                sim = 0.45 * name_sim + 0.35 * ev_sim + 0.20 * tv_sim
            else:
                sim = 0.70 * name_sim + 0.30 * tv_sim

            # numeric vs bool 等异构形态提高门槛防止错配
            is_num1 = a1.get("shape") in ("numeric", "raw_size")
            is_num2 = a2.get("shape") in ("numeric", "raw_size")
            min_thr = 0.65 if is_num1 != is_num2 else 0.48
            if sim >= min_thr:
                via = "ev+name" if ev_sim >= 0.25 else "name+val"
                cands.append((sim, i, j, via))

    cands.sort(key=lambda x: (-x[0], x[1], x[2]))
    used_i: set[int] = set()
    used_j: set[int] = set()
    sem_pairs: list[tuple[dict[str, Any], dict[str, Any], float, str]] = []
    for sim, i, j, via in cands:
        if i in used_i or j in used_j:
            continue
        used_i.add(i)
        used_j.add(j)
        sem_pairs.append((u1[i], u2[j], round(sim, 3), via))

    n1_tot, n2_tot = len(attrs1), len(attrs2)
    matched_cnt = len(exact_pairs) + len(sem_pairs)
    denom = n1_tot + n2_tot - matched_cnt
    sem_j = (matched_cnt / denom) if denom else 1.0
    sem_f1 = (2.0 * matched_cnt / (n1_tot + n2_tot)) if (n1_tot + n2_tot) else 1.0

    # Core literal Jaccard & All literal Jaccard
    c1 = {a["name"] for a in attrs1 if a.get("tier") == "core"}
    c2 = {a["name"] for a in attrs2 if a.get("tier") == "core"}
    core_j = _jaccard(c1, c2)
    all_j = _jaccard(set(m1), set(m2))

    return {
        "core_j": round(core_j, 4),
        "all_j": round(all_j, 4),
        "sem_j": round(sem_j, 4),
        "sem_f1": round(sem_f1, 4),
        "rename_lift": round(sem_j - all_j, 4),
        "exact_pairs": exact_pairs,
        "sem_pairs": sem_pairs,
        "unmatched_r1": [u1[i]["name"] for i in range(len(u1)) if i not in used_i],
        "unmatched_r2": [u2[j]["name"] for j in range(len(u2)) if j not in used_j],
    }


