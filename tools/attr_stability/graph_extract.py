# -*- coding: utf-8 -*-
"""Step 16 V4.0 按图谱骨架原生提取原型（Graph-First Hierarchical Attribute Extraction，零生产仓改动）。

核心范式从“先扁平抽取、后补依赖图”升级为“提取阶段原生按图谱骨架生长”：
1. Stage 1 (`s16v40_root_backbone`): 先抽 14~22 个 Level 0 独立根属性与分叉开关（is_branch_root=True）；
2. Stage 2 (`s16v40_branch_band`): 基于锁定的 Level 0 分叉开关树 + Phase 0B 分段对比显著线索，并发向下生长 Level 1 / Level 2 附属子属性及独立差异化卖点；
3. Stage 3 (Graph-Aware 去重 + 4-rubric 价值裁决 + Phase 3D 4维防漂移 + 解耦两层图谱校验):
   - 去重合并时同步重映射子节点的 parent_attr，并强制 DAG 无环与 max_depth <= 2；
   - 第 1 层（0-LLM 统计标注，绝不删边）：标出 `parent_often_omitted` 与剪枝策略（`explicit_false_only` vs `standard`）及 `reverse_infer_parent`；
   - 第 2 层（1 次物理反例审查，按精确否定态 absent_desc）：仅淘汰真实物理反例（降级为 `implies`），完整保留所有真物理依赖边。
"""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import re
import time
from typing import Any, Callable, Literal

import pandas as pd
from pydantic import BaseModel, Field, ValidationError, field_validator

from steps.step16_attribute_annotation import _band_sort_key, _hint_keywords, _row_text_blob, _unit_pattern
from tools.attr_stability.v2_pipeline import chat_json_retry
from tools.attr_stability.graph_primitives import _norm_unit as _eval_norm_unit, match_semantic_pairs

from tools.attr_stability.graph_primitives import (
    BANNED_VAGUE_NAMES,
    BARE_NAMES_STRICT,
    BOOL_VS_MODE_RULE,
    DIM_DEFINITIONS,
    VALID_DIMS,
    V3AttrGraphResponse,
    V3AttrItem,
    V3ClusterResponse,
    V3DiffJudgeResponse,
    V3GateRule,
    V3GraphVerifyItem,
    V3GraphVerifyResponse,
    V3HintPolishItem,
    V3HintPolishResponse,
    V3ImplyRule,
    V3_BAND_LIMITS,
    V3_SEED_LIMITS,
    GuardrailTracker,
    _arbitrate_dim_generic,
    _clean_tv_list,
    _compute_attr_row_hits,
    _dag_node_depth,
    _filter_conflicting_typical_values,
    _is_cert_text,
    _is_cross_part_conflict,
    _is_volume_only_size_str,
    _mine_band_diff_clues,
    _repair_attr_dict,
    _synthesize_clean_hint,
    _v3_unit_pattern,
    _validate_attr_graph,
    build_v3_sample,
    deterministic_dedupe_parents,
    load_dim_memory,
    load_synonyms_prior,
    mine_local_kv_and_corpus_clues,
    persist_dim_memory,
    select_band_parents,
    select_stratified_parents,
)

_PROTECTED_ROOTS: set[str] = {"产品类型", "颜色", "主体材质", "商品尺寸", "商品重量"}

_MATERIAL_BAN_RE = re.compile(
    r"(能效|等级|功率|噪音|转速|风速|温度|湿度|时长|距离|周期|数量|次数|容量|容积|重量|尺寸|厚度|电压|电流|除湿量|风量|流量|档位|续航)"
)
_MATERIAL_ALLOW_RE = re.compile(
    r"(材质|材料|涂层|面料|内胆|不锈钢|陶瓷|塑料|硅胶|玻璃|木材|木质|竹|纸|过滤介质|滤材)"
)
_TECH_HINT_RE = re.compile(r"(方式|技术|方案|原理|模式)")
_STEM_STRIP_RE = re.compile(
    r"(是否|有无|带|支持|方式|类型|结构|模式|技术|功能|装置|系统|设计|能力|程度|等级)"
)

# 锚点 3：跨行业通用物理基准名表（非品类词典，全电商商品共用）
_GLOBAL_PHYSICAL_CANON: dict[str, str] = {
    "材质": "主体材质", "产品材质": "主体材质", "机身材质": "主体材质",
    "功率": "额定功率", "工作功率": "额定功率", "消耗功率": "额定功率",
    "噪音水平": "噪音", "运行噪音": "噪音", "工作噪音": "噪音",
    "尺寸": "商品尺寸", "整机尺寸": "商品尺寸", "产品尺寸": "商品尺寸", "外形尺寸": "商品尺寸",
    "重量": "商品重量", "整机重量": "商品重量", "产品重量": "商品重量", "净重": "商品重量",
    "包装数量": "套装数量", "商品数量": "套装数量",
    "外观颜色": "颜色",
    "控制模式": "控制方式",
    "安装固定方式": "安装方式",
    "联网控制方式": "联网方式",
    "电池续航": "续航时间", "续航时长": "续航时间",
    "适用宠物": "适用宠物种类",
}


def _clean_attr_name_grammar(name: str, shape: str = "") -> str:
    """通用属性名病句清洗与跨行业物理基准名归一。"""
    s = re.sub(r"\s+", "", str(name or "").strip("[]【】()（） "))
    if not s:
        return s
    if s.count("是否") >= 2:
        rest = re.sub(r"是否", "", s)
        s = f"是否{rest}" if (shape == "bool" or s.startswith("是否")) else rest
    if shape != "bool" and s in _GLOBAL_PHYSICAL_CANON:
        s = _GLOBAL_PHYSICAL_CANON[s]
    if shape == "bool" and s and not s.startswith("是否"):
        s = f"是否{s}"
    return s


def _enforce_material_dim_guard(name: str, aspect: str, shape: str, dim: str) -> str:
    """跨类目防误分：数值/规格/能效类参数绝不允许归入 `材料材质`。"""
    if dim != "材料材质":
        return dim
    txt = f"{name} {aspect}"
    if shape in ("numeric", "raw_size") or (_MATERIAL_BAN_RE.search(txt) and not _MATERIAL_ALLOW_RE.search(txt)):
        return "技术方案" if _TECH_HINT_RE.search(name) else "结构与规格"
    return dim


def _is_unsafe_synonym_merge(canon: V4GraphAttrItem, member: V4GraphAttrItem) -> bool:
    """防止跨形态/跨语义过度误合并（如 布尔列吞掉结构枚举，或 联网方式 吞掉 是否带APP监控）。"""
    # 1. 绝不允许 bool 规范列反向吞并枚举/数值列（合并方向只能是 枚举吸收等价否定 bool）
    if canon.shape == "bool" and member.shape != "bool":
        return True
    # 2. 当 枚举列 吸收 bool 列时，只允许等价否定镜像或核心词干高度重叠
    if canon.shape in ("single_enum", "multi_enum") and member.shape == "bool":
        # 2a. 否定镜像：是否无X / 是否免X / 是否不带X
        m_neg = re.match(r"^是否(?:无|免|不带|不含)(.+)$", member.name)
        if m_neg:
            noun = m_neg.group(1).strip()
            if len(noun) >= 1 and (
                noun in canon.name
                or any(noun in str(v) and any(pfx in str(v) for pfx in ("无", "免", "不")) for v in (canon.typical_values or []))
            ):
                return False
        # 2b. 核心词干重叠校验（例如 `是否联网` vs `联网方式` 共有 `联网`；`是否带APP监控` vs `联网方式` 无重叠）
        c_stem = _STEM_STRIP_RE.sub("", canon.name).lower()
        m_stem = _STEM_STRIP_RE.sub("", member.name).lower()
        if len(c_stem) >= 2 and len(m_stem) >= 2 and (c_stem in m_stem or m_stem in c_stem):
            return False
        return True
    return False


# ======== 无记忆冷启动 4 项确定性锚点 ========
def _mine_dominant_units(pool: pd.DataFrame) -> dict[str, str]:
    """锚点 1 (0-LLM): 统计全表物理量纲众数单位（含站点确定性破平），取代大模型随机猜单位。"""
    w_counts: dict[str, int] = {"pounds": 0, "ounces": 0, "kilograms": 0, "grams": 0}
    l_counts: dict[str, int] = {"inches": 0, "cm": 0, "mm": 0, "feet": 0}
    v_counts: dict[str, int] = {"L": 0, "fl oz": 0, "mL": 0, "gallons": 0, "cups": 0}
    tl_counts: dict[str, int] = {"days": 0, "hours": 0}
    tc_counts: dict[str, int] = {"weeks": 0, "months": 0, "days": 0}
    area_counts: dict[str, int] = {"sq ft": 0, "m2": 0}

    for _, r in pool.iterrows():
        params = str(r.get("详细参数") or "")
        sku = str(r.get("SKU") or "")
        title = str(r.get("标题") or r.get("title") or "")
        bullets = str(r.get("五点描述") or "")
        blob = f"{title} {bullets} {params} {sku}".lower()
        p_low = f"{params} {sku}".lower()

        # 重量优先参考 Item Weight 明确参数行 (3x)
        iw_m = re.search(r"item\s*weight[^|\n;]{0,40}?\b(pounds?|lbs?|ounces?|oz|kilograms?|kg|grams?|g)\b", p_low)
        if iw_m:
            u = iw_m.group(1)
            if u.startswith(("pound", "lb")):
                w_counts["pounds"] += 3
            elif u.startswith(("ounce", "oz")):
                w_counts["ounces"] += 3
            elif u.startswith(("kilogram", "kg")):
                w_counts["kilograms"] += 3
            else:
                w_counts["grams"] += 3
        else:
            if re.search(r"\b\d+(?:\.\d+)?\s*(?:pounds?|lbs?)\b", blob):
                w_counts["pounds"] += 1
            elif re.search(r"(?<!fl\s)(?<!fluid\s)\b\d+(?:\.\d+)?\s*(?:ounces?|oz)\b", blob):
                w_counts["ounces"] += 1
            elif re.search(r"\b\d+(?:\.\d+)?\s*(?:kilograms?|kg)\b", blob):
                w_counts["kilograms"] += 1
            elif re.search(r"\b\d+(?:\.\d+)?\s*(?:grams?|g)\b", blob):
                w_counts["grams"] += 1

        if re.search(r"\b\d+(?:\.\d+)?\s*(?:inches?|inch|in\b|\")", blob):
            l_counts["inches"] += 1
        elif re.search(r"\b\d+(?:\.\d+)?\s*(?:cm|centimeters?)\b", blob):
            l_counts["cm"] += 1
        elif re.search(r"\b\d+(?:\.\d+)?\s*(?:feet|ft)\b", blob):
            l_counts["feet"] += 1
        elif re.search(r"\b\d+(?:\.\d+)?\s*mm\b", blob):
            l_counts["mm"] += 1

        if re.search(r"\b\d+(?:\.\d+)?\s*(?:l\b|liters?|litres?)", blob):
            v_counts["L"] += 1
        elif re.search(r"\b\d+(?:\.\d+)?\s*(?:fl\.?\s*oz|fluid\s*ounces?)\b", blob):
            v_counts["fl oz"] += 1
        elif re.search(r"\b\d+(?:\.\d+)?\s*(?:ml|milliliters?)\b", blob):
            v_counts["mL"] += 1
        elif re.search(r"\b\d+(?:\.\d+)?\s*(?:gallons?|gal)\b", blob):
            v_counts["gallons"] += 1
        elif re.search(r"\b\d+(?:\.\d+)?\s*(?:cups?)\b", blob):
            v_counts["cups"] += 1

        if re.search(r"\b\d+\s*(?:days?)\b", blob):
            tl_counts["days"] += 1
        if re.search(r"\b\d+\s*(?:hours?|hrs?)\b", blob):
            tl_counts["hours"] += 1
        if re.search(r"(?:every|replace)[^.\n]{0,25}\b\d+[^.\n]{0,10}(?:weeks?)", blob):
            tc_counts["weeks"] += 1
        elif re.search(r"(?:every|replace)[^.\n]{0,25}\b\d+[^.\n]{0,10}(?:months?)", blob):
            tc_counts["months"] += 1
        elif re.search(r"(?:every|replace)[^.\n]{0,25}\b\d+[^.\n]{0,10}(?:days?)", blob):
            tc_counts["days"] += 1

        if re.search(r"\b\d+\s*(?:sq\.?\s*ft|square\s*feet|sqft)\b", blob):
            area_counts["sq ft"] += 1
        elif re.search(r"\b\d+\s*(?:m2|m²|square\s*meters?)\b", blob):
            area_counts["m2"] += 1

    def _pick(counts: dict[str, int], pref: list[str]) -> str:
        return max(pref, key=lambda k: (counts.get(k, 0), -pref.index(k)))

    return {
        "weight": _pick(w_counts, ["pounds", "ounces", "kilograms", "grams"]),
        "length": _pick(l_counts, ["inches", "cm", "feet", "mm"]),
        "volume": _pick(v_counts, ["L", "fl oz", "mL", "gallons", "cups"]),
        "time_long": _pick(tl_counts, ["days", "hours"]),
        "time_cycle": _pick(tc_counts, ["weeks", "months", "days"]),
        "area": _pick(area_counts, ["sq ft", "m2"]),
        "power": "W",
        "noise": "dB",
    }


_WEIGHT_FACTORS_TO_LB = {"pounds": 1.0, "ounces": 0.0625, "kilograms": 2.20462, "grams": 0.00220462}
_LENGTH_FACTORS_TO_IN = {"inches": 1.0, "cm": 0.393701, "mm": 0.0393701, "feet": 12.0}
_TIME_FACTORS_TO_HR = {"hours": 1.0, "days": 24.0, "weeks": 168.0, "months": 720.0}
_EVAL_TO_DOM = {
    "lb": "pounds", "oz": "ounces", "kg": "kilograms", "g": "grams",
    "in": "inches", "cm": "cm", "mm": "mm", "ft": "feet",
    "hr": "hours", "day": "days", "week": "weeks", "month": "months",
    "l": "L", "L": "L", "ml": "mL", "mL": "mL", "gal": "gallons", "cup": "cups",
    "w": "W", "W": "W", "db": "dB", "dB": "dB", "sqft": "sq ft",
}


def _convert_numeric_tvs(tvs: list[str], cur_dom: str, target_dom: str, table: dict[str, float]) -> list[str]:
    if cur_dom not in table or target_dom not in table:
        return tvs
    ratio = table[cur_dom] / table[target_dom]
    out: list[str] = []
    for v in tvs:
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(?:-\s*(\d+(?:\.\d+)?))?\s*", str(v))
        if not m:
            continue
        a = round(float(m.group(1)) * ratio, 2)
        a_s = str(int(a)) if a == int(a) else str(a).rstrip("0").rstrip(".")
        if m.group(2):
            b = round(float(m.group(2)) * ratio, 2)
            b_s = str(int(b)) if b == int(b) else str(b).rstrip("0").rstrip(".")
            out.append(f"{a_s}-{b_s}")
        else:
            out.append(a_s)
    return out[:6] if out else tvs


_DIMENSIONLESS_COUNT_CUES = ("层数", "次数", "数量", "件数", "个数", "档位", "餐数", "份数")


def _anchor_numeric_unit(it: V4GraphAttrItem, dom_units: dict[str, str]) -> V4GraphAttrItem:
    """将 numeric 列确定性锚定到全表众数物理单位，消除跨轮单位横跳；无量纲计数列不强挂物理单位。"""
    if it.shape != "numeric":
        return it
    nm = it.name
    if any(k in nm for k in _DIMENSIONLESS_COUNT_CUES):
        return it
    asp = it.aspect or ""
    txt = f"{nm} {asp}"
    target_u: str | None = None
    conv_table: dict[str, float] | None = None

    if ("重量" in txt or "净重" in txt or "毛重" in txt) and "单份" not in txt and "克重" not in txt:
        target_u = dom_units.get("weight")
        conv_table = _WEIGHT_FACTORS_TO_LB
    elif any(k in txt for k in ("长度", "宽度", "高度", "厚度", "直径", "间距", "扬程")):
        target_u = dom_units.get("length")
        conv_table = _LENGTH_FACTORS_TO_IN
    elif "功率" in txt:
        target_u = "W"
    elif "噪音" in txt:
        target_u = "dB"
    elif "面积" in txt:
        target_u = dom_units.get("area")
    elif any(k in txt for k in ("更换周期", "滤网寿命", "滤芯寿命")):
        target_u = dom_units.get("time_cycle")
        conv_table = _TIME_FACTORS_TO_HR
    elif any(k in txt for k in ("续航", "保鲜时长", "持续时间")) and "触发" not in txt and "录音" not in txt:
        target_u = dom_units.get("time_long")
        conv_table = _TIME_FACTORS_TO_HR

    if not target_u:
        return it
    cur_norm = _EVAL_TO_DOM.get(_eval_norm_unit(it.unit, it.hint or ""), str(it.unit or "").strip())
    if cur_norm == target_u:
        return it if it.unit == target_u else it.model_copy(update={"unit": target_u})
    new_tvs = _convert_numeric_tvs(list(it.typical_values or []), cur_norm, target_u, conv_table) if conv_table else []
    new_tvs, _ = _filter_conflicting_typical_values(new_tvs, target_u)
    return it.model_copy(update={"unit": target_u, "typical_values": new_tvs})


_MULTI_ENUM_NAME_CUES = (
    "模式", "场景", "适用", "对象", "认证", "滤材", "过滤方式",
    "控制方式", "操作方式", "排水方式", "净水", "香味", "配件",
    "兼容", "用途", "成分", "提示方式", "提醒方式", "监测方式",
)


def _calibrate_enum_shape(it: V4GraphAttrItem, blobs_full: list[str] | None = None) -> str:
    """锚点 2 (0-LLM): 纯确定性属性名语义角色判别 single_enum vs multi_enum（消除 LLM 随机词引起的形态翻转）。"""
    if it.shape not in ("single_enum", "multi_enum"):
        return it.shape
    if it.name == "颜色":
        return "multi_enum"
    if it.name == "产品类型":
        return "single_enum"
    if any(k in it.name for k in _MULTI_ENUM_NAME_CUES):
        return "multi_enum"
    return "single_enum"


def _select_complementary_parents(
    groups_parents: list[tuple[str, str, pd.DataFrame]],
    strat_df_a: pd.DataFrame,
    total_max: int = 24,
) -> pd.DataFrame:
    """构造与样本 A 互补的价格段分层样本 B（同频段覆盖不同 SKU 代表）。"""
    seen_a = set(strat_df_a["父ASIN"].astype(str).tolist()) if (strat_df_a is not None and not strat_df_a.empty and "父ASIN" in strat_df_a.columns) else set()
    sorted_groups = sorted(groups_parents, key=lambda g: _band_sort_key(g[1]))
    per_band = max(2, total_max // max(1, len(sorted_groups)))
    chunks: list[pd.DataFrame] = []
    for _bid, _lbl, grp in sorted_groups:
        if grp.empty:
            continue
        if "父ASIN" in grp.columns:
            diff_rows = grp[~grp["父ASIN"].astype(str).isin(seen_a)]
            src = diff_rows if len(diff_rows) >= min(per_band, len(grp)) else grp
        else:
            src = grp
        sort_cols = [c for c in ("月销售额($)", "月销量") if c in src.columns]
        if sort_cols:
            src = src.sort_values(sort_cols[0], ascending=False)
        chunks.append(src.head(per_band))
    if not chunks:
        return pd.DataFrame()
    out = pd.concat(chunks, ignore_index=True)
    return out.head(total_max)


def _merge_seed_consensus(
    attrs_a: list[V4GraphAttrItem],
    attrs_b: list[V4GraphAttrItem],
    blobs_full: list[str],
    min_single_cov: float = 0.08,
) -> list[V4GraphAttrItem]:
    """锚点 4 (0-LLM): 无记忆双样本 Seed 共识合并（过滤单样本随机飘词，对齐双边同义命名）。"""
    dicts_a = [a.model_dump() for a in attrs_a]
    dicts_b = [b.model_dump() for b in attrs_b]
    sem = match_semantic_pairs(dicts_a, dicts_b)
    by_a = {a.name: a for a in attrs_a}
    by_b = {b.name: b for b in attrs_b}
    canon_targets = set(_GLOBAL_PHYSICAL_CANON.values()) | _PROTECTED_ROOTS

    merged: dict[str, V4GraphAttrItem] = {}

    # 1. Exact matches
    for d1, d2 in sem["exact_pairs"]:
        a1, a2 = by_a[d1["name"]], by_b[d2["name"]]
        ev_u = sorted(set(a1.evidence_terms) | set(a2.evidence_terms))[:12]
        tv_u = list(a1.typical_values) if len(a1.typical_values) >= len(a2.typical_values) else list(a2.typical_values)
        merged[a1.name] = a1.model_copy(update={"evidence_terms": ev_u, "typical_values": tv_u})

    # 2. Semantic matches across A & B -> pick canonical name deterministically
    for d1, d2, _sim, _via in sem["sem_pairs"]:
        a1, a2 = by_a[d1["name"]], by_b[d2["name"]]
        # 优先规范名 / 更短且非冗余词 / 字典序稳定破平
        score_1 = (0 if a1.name in canon_targets else 1, len(a1.name), a1.name)
        score_2 = (0 if a2.name in canon_targets else 1, len(a2.name), a2.name)
        win, lose = (a1, a2) if score_1 <= score_2 else (a2, a1)
        ev_u = sorted(set(win.evidence_terms) | set(lose.evidence_terms))[:12]
        if win.name not in merged:
            merged[win.name] = win.model_copy(update={"evidence_terms": ev_u})

    # 3. Single-slice leftovers: keep only protected roots or full-table cov >= threshold
    total_n = max(1, len(blobs_full))
    singletons: list[tuple[float, V4GraphAttrItem]] = []
    for nm in sem["unmatched_r1"]:
        it = by_a[nm]
        kws = {k.lower() for k in it.evidence_terms if len(k.strip()) >= 2}
        hits = sum(1 for bl in blobs_full if kws and any(k in bl for k in kws))
        cov = hits / total_n
        if nm in _PROTECTED_ROOTS or cov >= min_single_cov:
            singletons.append((cov, it))
    for nm in sem["unmatched_r2"]:
        it = by_b[nm]
        kws = {k.lower() for k in it.evidence_terms if len(k.strip()) >= 2}
        hits = sum(1 for bl in blobs_full if kws and any(k in bl for k in kws))
        cov = hits / total_n
        if nm in _PROTECTED_ROOTS or cov >= min_single_cov:
            singletons.append((cov, it))

    for _cov, it in sorted(singletons, key=lambda x: (-x[0], x[1].name)):
        if it.name not in merged:
            merged[it.name] = it

    return list(merged.values())


class V4GraphAttrItem(V3AttrItem):
    parent_attr: str | None = None
    when_in: list[str] = Field(default_factory=list)
    gate_reason: str = ""
    is_branch_root: bool = False

    @field_validator("when_in", mode="before")
    @classmethod
    def _split_when_in(cls, v: Any) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            return [x.strip() for x in re.split(r"[,，、/;|]+", v) if x.strip()]
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        return []


class V4RootResponse(BaseModel):
    attrs: list[V4GraphAttrItem] = Field(default_factory=list)


class V4BranchBandResponse(BaseModel):
    present_roots: list[str] = Field(default_factory=list)
    branch_children: list[V4GraphAttrItem] = Field(default_factory=list)


class V4GraphVerifyItem(V3GraphVerifyItem):
    explicit_false_values: list[str] = Field(default_factory=list)


class V4GraphVerifyResponse(BaseModel):
    reviews: list[V4GraphVerifyItem] = Field(default_factory=list)


def _repair_v4_item(
    raw: Any,
    alias_to_canon: dict[str, str],
    *,
    dim_memory: dict[str, str] | None = None,
    force_root: bool = False,
) -> tuple[dict[str, Any] | None, bool]:
    base, repaired = _repair_attr_dict(raw, alias_to_canon, dim_memory=dim_memory)
    if base is None:
        return None, True
    d = dict(raw) if isinstance(raw, dict) else {}

    cleaned_nm = _clean_attr_name_grammar(base["name"], shape=base["shape"])
    if cleaned_nm and cleaned_nm != base["name"]:
        base["name"] = alias_to_canon.get(cleaned_nm, cleaned_nm)
        repaired = True
    guarded_dim = _enforce_material_dim_guard(base["name"], base.get("aspect", ""), base["shape"], base["dim"])
    if guarded_dim != base["dim"]:
        base["dim"] = guarded_dim
        repaired = True
    nm = base["name"]
    parent_raw = _clean_attr_name_grammar(str(d.get("parent_attr") or "").strip())
    if force_root or not parent_raw or parent_raw.lower() in ("none", "null", "无") or parent_raw == nm or nm in _PROTECTED_ROOTS:
        parent_attr: str | None = None
    else:
        parent_attr = alias_to_canon.get(parent_raw, parent_raw)
        if parent_attr == nm:
            parent_attr = None

    when_raw = d.get("when_in")
    if isinstance(when_raw, str):
        when_in = [x.strip() for x in re.split(r"[,，、/;|]+", when_raw) if x.strip()]
    elif isinstance(when_raw, list):
        when_in = [str(x).strip() for x in when_raw if str(x).strip()]
    else:
        when_in = []

    if parent_attr and not when_in:
        when_in = ["存在"]
        repaired = True
    if not parent_attr:
        when_in = []

    is_branch_root = bool(d.get("is_branch_root")) and (parent_attr is None)
    gate_reason = str(d.get("gate_reason") or "").strip()[:30]
    base.update({
        "parent_attr": parent_attr,
        "when_in": when_in,
        "gate_reason": gate_reason if parent_attr else "",
        "is_branch_root": is_branch_root,
    })
    return base, repaired


def _validate_v4_root_raw(
    raw: Any,
    alias_to_canon: dict[str, str],
    dim_memory: dict[str, str] | None = None,
) -> tuple[V4RootResponse | None, bool, str]:
    if not isinstance(raw, dict) or not isinstance(raw.get("attrs"), list):
        return None, True, "顶层必须包含 attrs 数组"
    cleaned: list[dict[str, Any]] = []
    any_rep = False
    for item in raw["attrs"]:
        c, rep = _repair_v4_item(item, alias_to_canon, dim_memory=dim_memory, force_root=True)
        if rep:
            any_rep = True
        if c is not None:
            cleaned.append(c)
    try:
        model = V4RootResponse(attrs=[V4GraphAttrItem(**c) for c in cleaned])
        if not model.attrs:
            return None, True, "attrs 为空"
        return model, any_rep, ""
    except ValidationError as exc:
        return None, True, str(exc)[:400]


def _validate_v4_branch_raw(
    raw: Any,
    alias_to_canon: dict[str, str],
    dim_memory: dict[str, str] | None = None,
) -> tuple[V4BranchBandResponse | None, bool, str]:
    if not isinstance(raw, dict):
        return None, True, "顶层必须是 JSON 对象"
    present = raw.get("present_roots") if isinstance(raw.get("present_roots"), list) else raw.get("present_seeds")
    if not isinstance(present, list):
        return None, True, "缺少 present_roots 数组"
    children_raw = raw.get("branch_children") if raw.get("branch_children") is not None else raw.get("delta_attrs")
    if children_raw is None:
        children_raw = []
    if not isinstance(children_raw, list):
        return None, True, "branch_children 必须是数组"
    cleaned: list[dict[str, Any]] = []
    any_rep = False
    for item in children_raw[:6]:
        c, rep = _repair_v4_item(item, alias_to_canon, dim_memory=dim_memory, force_root=False)
        if rep:
            any_rep = True
        if c is not None:
            cleaned.append(c)
    try:
        model = V4BranchBandResponse(
            present_roots=[str(x).strip() for x in present if str(x).strip()],
            branch_children=[V4GraphAttrItem(**c) for c in cleaned],
        )
        return model, any_rep, ""
    except ValidationError as exc:
        return None, True, str(exc)[:400]


def _call_v4_structured(
    llm: Any,
    prompt: str,
    kind: Literal["root", "branch"],
    alias_to_canon: dict[str, str],
    tracker: GuardrailTracker,
    *,
    dim_memory: dict[str, str] | None = None,
    max_tokens: int = 4400,
    purpose: str = "s16v40",
) -> Any:
    tracker.calls += 1
    try:
        raw = chat_json_retry(llm, prompt, temperature=0.0, max_tokens=max_tokens, purpose=purpose)
    except Exception:
        tracker.failed += 1
        return None

    validator = _validate_v4_root_raw if kind == "root" else _validate_v4_branch_raw
    model, any_rep, err = validator(raw, alias_to_canon, dim_memory=dim_memory)
    if model is not None:
        if any_rep:
            tracker.prog_repaired += 1
        else:
            tracker.first_pass += 1
        return model

    repair_prompt = f"""你上一次输出的 JSON 未通过 Schema 校验：
错误：{err}
原输出：{str(raw)[:1200]}

请立即修复并只输出合法 JSON，严格满足：
1. shape 仅限 bool|single_enum|multi_enum|numeric|raw_size；dim 仅限 核心功能|技术方案|材料材质|结构与规格；
2. bool 属性名必须以 是否 开头且 typical_values=["是","否"]；numeric 严禁混入多个单位或 "是"/"否"；
3. 子属性挂载 parent_attr（无父依赖填 null），且 when_in 写明解锁取值数组。
"""
    try:
        raw2 = chat_json_retry(llm, repair_prompt, temperature=0.0, max_tokens=max_tokens, purpose=f"{purpose}_repair")
        model2, _, _ = validator(raw2, alias_to_canon, dim_memory=dim_memory)
        if model2 is not None:
            tracker.llm_repaired += 1
            return model2
    except Exception:
        pass
    tracker.failed += 1
    return None


def annotate_graph_omission_stats(
    final_attrs: list[dict[str, Any]],
    attr_graph: dict[str, Any],
    pool: pd.DataFrame,
) -> dict[str, Any]:
    """第 1 层统计策略标注（只标注文案省略策略，绝不因文案省略删除物理真边）。"""
    n_rows, row_hits = _compute_attr_row_hits(final_attrs, pool)
    n_denom = max(1, n_rows)
    by_name = {str(a.get("name") or "").strip(): a for a in final_attrs}
    annotated_gates: list[dict[str, Any]] = []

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
        parent_cov = max(
            parent_hits / n_denom,
            float((by_name.get(parent) or {}).get("full_cov") or 0.0) if parent_hits == 0 else parent_hits / n_denom,
        )
        child_cov = max(
            child_hits / n_denom,
            float((by_name.get(child) or {}).get("full_cov") or 0.0) if child_hits == 0 else child_hits / n_denom,
        )
        cov_inversion = (child_cov > parent_cov * 1.25) and (child_cov >= 0.15)
        parent_often_omitted = bool(cov_inversion or (child_hits >= 10 and contradiction_rate > 0.35))
        pruning_policy = "explicit_false_only" if parent_often_omitted else "standard"
        annotated_gates.append({
            **g,
            "parent_often_omitted": parent_often_omitted,
            "pruning_policy": pruning_policy,
            "reverse_infer_parent": parent_often_omitted,
            "stats_check": {
                "child_hits": child_hits,
                "parent_hits": parent_hits,
                "child_cov": round(child_cov, 3),
                "parent_cov": round(parent_cov, 3),
                "rescued": rescued,
                "pruned": pruned,
                "contradiction_rate": contradiction_rate,
                "cov_inversion": cov_inversion,
            },
        })
    return {"annotated_gates": annotated_gates}


_GENERIC_NEG_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "type", "mode", "modes", "system", "feature",
    "features", "function", "design", "style", "size", "color", "material", "power",
    "smart", "auto", "automatic", "built-in", "adjustable", "removable", "portable",
    "easy", "clean", "use", "using", "high", "low", "large", "small", "multi", "dual",
    "single", "double", "level", "levels", "speed", "speeds", "capacity", "weight",
    "length", "width", "height", "inches", "inch", "pounds", "liters", "liter", "watts",
    "yes", "no", "none", "true", "false", "n/a", "other",
})


def _clean_ev_terms(terms: list[str], limit: int = 8) -> list[str]:
    """过滤泛化停用词，保留可用于原文定位的有效特征词（纯通用，不硬编码类目）。"""
    out: list[str] = []
    seen: set[str] = set()
    for raw in terms or []:
        t = re.sub(r"\s+", " ", str(raw or "").strip())
        if len(t) < 2 or len(t) > 28:
            continue
        low = t.lower()
        if low in _GENERIC_NEG_STOPWORDS or low in seen:
            continue
        # 跳过纯数字或纯单位
        if re.fullmatch(r"[\d\.\-\s/%°]+", t):
            continue
        seen.add(low)
        out.append(t)
        if len(out) >= limit:
            break
    return out


def _extract_verbatim_snippets(
    terms: list[str],
    blobs_full: list[str],
    asins: list[str] | None = None,
    max_snippets: int = 2,
) -> list[str]:
    """按特征词从全表商品原文中截取逐字上下文片段（±65 字符），按 ASIN 去重。"""
    clean = _clean_ev_terms(terms, limit=8)
    if not clean or not blobs_full:
        return []
    rx = re.compile("|".join(re.escape(t) for t in sorted(clean, key=len, reverse=True)), re.I)
    snippets: list[str] = []
    seen_txt: set[str] = set()
    for idx, blob in enumerate(blobs_full):
        if not blob:
            continue
        m = rx.search(blob)
        if not m:
            continue
        lo = max(0, m.start() - 65)
        hi = min(len(blob), m.end() + 65)
        q = re.sub(r"\s+", " ", blob[lo:hi]).strip()
        key = q[:50].lower()
        if key in seen_txt:
            continue
        seen_txt.add(key)
        tag = f"[{asins[idx]}] " if (asins and idx < len(asins) and asins[idx]) else ""
        snippets.append(f"{tag}{q}")
        if len(snippets) >= max_snippets:
            break
    return snippets


def _mine_gate_counterexamples(
    final_attrs: list[dict[str, Any]],
    annotated_gates: list[dict[str, Any]],
    pool: pd.DataFrame | None,
    max_per_edge: int = 2,
) -> dict[tuple[str, str], list[str]]:
    """V4.4 通用按需反例挖掘（0-LLM，无类目硬编码）：
    对每条候选门控边 `parent -> child`，在全表商品原文中检索「同一商品明确否定父属性
    (如 No X / without X / non-X / X: No / 无X)，却同时明确提及子属性」的逐字反例片段。
    """
    if pool is None or len(pool) == 0 or not annotated_gates:
        return {}
    by_name = {str(a.get("name") or "").strip(): a for a in final_attrs}
    blobs = [_row_text_blob(row) for _, row in pool.iterrows()]
    asins = [str(row.get("变体ASIN") or row.get("ASIN") or "").strip() for _, row in pool.iterrows()]
    parents = [str(row.get("父ASIN") or "").strip() for _, row in pool.iterrows()]

    # 预先收集每个父属性下所有子属性的特征词，防止子概念词（如 night vision）混入父属性否定正则
    child_terms_by_parent: dict[str, set[str]] = {}
    for g in annotated_gates:
        p_nm, c_nm = str(g.get("parent") or ""), str(g.get("child") or "")
        ca = by_name.get(c_nm) or {}
        ct = {t.lower() for t in _clean_ev_terms(list(ca.get("evidence_terms") or []), limit=12)}
        child_terms_by_parent.setdefault(p_nm, set()).update(ct)

    result: dict[tuple[str, str], list[str]] = {}
    for g in annotated_gates:
        p_nm, c_nm = str(g.get("parent") or ""), str(g.get("child") or "")
        pa = by_name.get(p_nm) or {}
        ca = by_name.get(c_nm) or {}
        blocked_child_terms = child_terms_by_parent.get(p_nm, set())
        raw_p_terms = _clean_ev_terms(list(pa.get("evidence_terms") or []), limit=12)
        p_terms = [t for t in raw_p_terms if t.lower() not in blocked_child_terms][:6]
        c_terms = _clean_ev_terms(list(ca.get("evidence_terms") or []), limit=8)
        if not p_terms or not c_terms:
            continue
        # 构造通用英文/中文显式否定正则：no/without/non- <parent_term> 或 <parent_term>: no/false/none
        en_p = [t for t in p_terms if re.search(r"[A-Za-z]", t)]
        zh_p = [t for t in p_terms if re.search(r"[\u4e00-\u9fff]", t)]
        neg_parts: list[str] = []
        if en_p:
            en_alt = "|".join(re.escape(t) for t in sorted(en_p, key=len, reverse=True))
            neg_parts.append(rf"\b(?:no|without|non[- ]?|free\s+of|ohne|sans|sin)\s+(?:a\s+|an\s+|built[- ]?in\s+)?(?:{en_alt})\b")
            neg_parts.append(rf"\b(?:{en_alt})\s*[:：]\s*(?:no|false|none|n/a|0)\b")
        if zh_p:
            zh_alt = "|".join(re.escape(t) for t in sorted(zh_p, key=len, reverse=True))
            neg_parts.append(rf"(?:无|不含|不带|没有|なし)(?:{zh_alt})")
        if not neg_parts:
            continue
        neg_rx = re.compile("|".join(neg_parts), re.I)
        c_alt = "|".join(re.escape(t) for t in sorted(c_terms, key=len, reverse=True))
        pos_rx = re.compile(rf"(?:{c_alt})", re.I)

        found: list[str] = []
        seen_parents: set[str] = set()
        for idx, blob in enumerate(blobs):
            if not blob:
                continue
            m_neg = neg_rx.search(blob)
            if not m_neg:
                continue
            m_pos = pos_rx.search(blob)
            if not m_pos:
                continue
            # 防止子词本身正好落在同一否定短语内部（如 "without camera recording" 误把 recording 当肯定）
            if abs(m_pos.start() - m_neg.start()) < 22 and m_pos.start() >= m_neg.start():
                continue
            p_key = parents[idx] or asins[idx] or str(idx)
            if p_key in seen_parents:
                continue
            seen_parents.add(p_key)
            q_neg = re.sub(r"\s+", " ", blob[max(0, m_neg.start() - 40):min(len(blob), m_neg.end() + 45)]).strip()
            q_pos = re.sub(r"\s+", " ", blob[max(0, m_pos.start() - 45):min(len(blob), m_pos.end() + 55)]).strip()
            aid = asins[idx] or f"row#{idx}"
            found.append(f"[{aid}] 父否定=\"{q_neg}\" | 子存在=\"{q_pos}\"")
            if len(found) >= max_per_edge:
                break
        if found:
            result[(p_nm, c_nm)] = found
    return result


class _V4MergeSplitGroup(BaseModel):
    members: list[str] = Field(default_factory=list)
    keep_name: str = ""
    reason: str = ""


class _V4MergeReviewEntry(BaseModel):
    canonical: str = ""
    action: str = "keep"  # "keep" | "split"
    groups: list[_V4MergeSplitGroup] = Field(default_factory=list)


class _V4MergeReviewResponse(BaseModel):
    reviews: list[_V4MergeReviewEntry] = Field(default_factory=list)


def _is_controversial_merge(canon_rec: dict[str, Any], popped_recs: list[dict[str, Any]]) -> bool:
    """判断一次 Stage 3B2 合并是否属于高争议合并（按需触发原文复核，避免全量误拆）。"""
    c_it: V4GraphAttrItem = canon_rec["item"]
    c_terms = {t.lower() for t in _clean_ev_terms(c_it.evidence_terms, limit=12)}
    c_bigrams = {c_it.name[i:i + 2] for i in range(max(0, len(c_it.name) - 1))}
    for p_rec in popped_recs:
        p_it: V4GraphAttrItem = p_rec["item"]
        # bool 合并进 enum 是合法收敛，不视为争议拆分
        if (c_it.shape == "bool") != (p_it.shape == "bool"):
            continue
        p_terms = {t.lower() for t in _clean_ev_terms(p_it.evidence_terms, limit=12)}
        if c_terms and p_terms:
            jaccard = len(c_terms & p_terms) / max(1, len(c_terms | p_terms))
        else:
            jaccard = 0.0
        p_bigrams = {p_it.name[i:i + 2] for i in range(max(0, len(p_it.name) - 1))}
        name_overlap = len(c_bigrams & p_bigrams)
        if (c_it.aspect != p_it.aspect and jaccard < 0.25) or (jaccard == 0.0 and name_overlap == 0):
            return True
    return False


def _review_controversial_merges(
    llm: Any,
    cat_name: str,
    merge_events: list[dict[str, Any]],
    kept_records: list[dict[str, Any]],
    blobs_full: list[str],
    asins_full: list[str],
    tracker: GuardrailTracker,
) -> tuple[list[dict[str, Any]], int]:
    """V4.4 按需原文证据复核高争议合并组（最多 1 次批量 LLM 调用；强校验不丢不重不产生重名）。"""
    controversial = [
        ev for ev in merge_events
        if _is_controversial_merge(ev["canon_snapshot"], ev["popped_recs"])
    ][:6]
    if not controversial:
        return kept_records, 0

    blocks: list[str] = []
    for idx, ev in enumerate(controversial, 1):
        all_members = [ev["canon_snapshot"]] + list(ev["popped_recs"])
        m_lines: list[str] = []
        for m_rec in all_members:
            it: V4GraphAttrItem = m_rec["item"]
            snips = _extract_verbatim_snippets(it.evidence_terms, blobs_full, asins_full, max_snippets=2)
            snip_s = " ; ".join(snips) if snips else "（无直接英文词片段）"
            m_lines.append(
                f"  - `{it.name}` | 对象={it.object} | 维度={it.aspect} | 形态={it.shape} "
                f"| 值={' / '.join(it.typical_values[:4]) or '空'} | 证据原文: {snip_s}"
            )
        blocks.append(f"{idx}. 合并组 `{ev['canon_name']}`：\n" + "\n".join(m_lines))

    prompt = f"""你是严谨的电商商品属性合并复核专家。下面是类目【{cat_name}】中被初步合并、但特征词重叠较低的 {len(controversial)} 个高争议属性组，每项附带全表逐字原文证据。
请结合原文证据逐组判断：
1. 若组内各候选本质是**同一功能/同一结构的同义表述或实现路径**（如 `防堵结构` 与 `防卡粮结构`），判 `action: "keep"`；
2. 若组内把**两个不同功能或不同物理结构**误并到了一起（如 `分食结构(food splitter)` 吞并了 `防卡粮结构(anti-jam)`），判 `action: "split"`，并在 `groups` 中把每个原属性名分到独立小组（`keep_name` 必须取自该小组内已有原属性名，禁止编造新名或重复名）。
注意：严禁把同一功能的不同实现方式或近义表述（如 `XX方式` 与 `XX结构`、`XX结构` 与 `XX反转结构`）拆成多列！只有原文明确指向两个完全不同的独立功能或不同物理部件时才拆。

待复核合并组：
{chr(10).join(blocks)}

严格输出 JSON：
{{"reviews": [{{"canonical": "合并组名", "action": "keep|split", "groups": [{{"members": ["原属性名1"], "keep_name": "原属性名1", "reason": "15字内依据"}}]}}]}}
"""
    tracker.calls += 1
    try:
        raw = chat_json_retry(llm, prompt, temperature=0.0, max_tokens=2000, purpose="s16v44_merge_evidence_review")
        parsed = _V4MergeReviewResponse(**(raw if isinstance(raw, dict) else {}))
        tracker.first_pass += 1
    except Exception:
        tracker.failed += 1
        return kept_records, 0

    rev_by_canon = {str(r.canonical or "").strip(): r for r in (parsed.reviews or [])}
    by_name = {r["item"].name: r for r in kept_records}
    splits_applied = 0

    for ev in controversial:
        cname = ev["canon_name"]
        rev = rev_by_canon.get(cname)
        if not rev or rev.action != "split" or len(rev.groups or []) < 2 or cname not in by_name:
            continue
        all_members = [ev["canon_snapshot"]] + list(ev["popped_recs"])
        member_map = {m["item"].name: m for m in all_members}
        # 严格校验：所有原成员名必须不重不漏
        seen_m: list[str] = []
        valid_groups: list[tuple[str, list[str]]] = []
        for grp in rev.groups:
            ms = [str(x).strip() for x in (grp.members or []) if str(x).strip() in member_map]
            if not ms:
                continue
            kn = str(grp.keep_name or "").strip()
            if kn not in ms:
                kn = ms[0]
            seen_m.extend(ms)
            valid_groups.append((kn, ms))
        if len(valid_groups) < 2 or len(seen_m) != len(member_map) or set(seen_m) != set(member_map.keys()):
            continue
        # 严防产生重名列
        existing_others = set(by_name.keys()) - {cname}
        new_keep_names = [kn for kn, _ in valid_groups]
        if len(new_keep_names) != len(set(new_keep_names)) or any(kn in existing_others for kn in new_keep_names):
            continue

        # 执行拆分：用干净的原始记录重建每个子组
        by_name.pop(cname)
        for kn, ms in valid_groups:
            base_rec = dict(member_map[kn])
            base_rec["aliases"] = sorted(
                (set(base_rec.get("aliases") or []) | (set(ms) - {kn}))
                | {a for m in ms if m != kn for a in (member_map[m].get("aliases") or [])}
            )
            for m in ms:
                if m == kn:
                    continue
                other = member_map[m]
                if other["tier"] == "core":
                    base_rec["tier"] = "core"
                base_rec["bands"] = sorted(set(base_rec["bands"]) | set(other["bands"]), key=_band_sort_key)
                base_rec["n_bands"] = len(base_rec["bands"])
                base_rec["full_cov"] = max(base_rec["full_cov"], other["full_cov"])
                base_rec["full_hits"] = max(base_rec["full_hits"], other["full_hits"])
                base_rec["parent_hits"] = max(base_rec["parent_hits"], other["parent_hits"])
                base_rec["parent_cov"] = max(base_rec["parent_cov"], other["parent_cov"])
                base_rec["max_band_cov"] = max(base_rec["max_band_cov"], other["max_band_cov"])
                ev_m = sorted(set(base_rec["item"].evidence_terms) | set(other["item"].evidence_terms))[:12]
                base_rec["item"] = base_rec["item"].model_copy(update={"evidence_terms": ev_m})
            by_name[kn] = base_rec
        splits_applied += 1

    return list(by_name.values()), splits_applied


def verify_graph_physical_truth(
    llm: Any,
    cat_name: str,
    final_attrs: list[dict[str, Any]],
    annotated_gates: list[dict[str, Any]],
    tracker: GuardrailTracker,
    pool: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """第 2 层物理真理对抗校验（V4.4 升级：注入全表同商品显式否定反例原文 + 失败自动重试）。"""
    if not annotated_gates:
        return {"passed_gates": [], "rejected_gates": [], "demoted_implies": [], "counterexamples_mined": 0}

    counterexamples = _mine_gate_counterexamples(final_attrs, annotated_gates, pool, max_per_edge=2)
    by_name = {str(a.get("name") or "").strip(): a for a in final_attrs}
    edge_blocks: list[str] = []
    absent_map: dict[tuple[str, str], list[str]] = {}

    for idx, g in enumerate(annotated_gates, 1):
        pa = by_name.get(g["parent"]) or {}
        ca = by_name.get(g["child"]) or {}
        p_tvs = [str(v).strip() for v in (pa.get("typical_values") or []) if str(v).strip()]
        when_in = [str(v).strip() for v in (g.get("when_in") or []) if str(v).strip()]
        when_set = set(when_in)
        absent_vals = [v for v in p_tvs if v not in when_set]
        if pa.get("shape") == "bool" and "是" in when_set and "否" not in absent_vals:
            absent_vals = ["否"]
        absent_map[(g["parent"], g["child"])] = absent_vals
        absent_desc = (
            " / ".join(absent_vals)
            if absent_vals
            else "完全不属于上述 when_in 列表中的任何一种（即明确没有该硬件/模式/功能，如无电/无过滤/无联网）"
        )
        c_tv = " / ".join((ca.get("typical_values") or [])[:4]) or "是/否"
        ce_list = counterexamples.get((g["parent"], g["child"])) or []
        ce_line = (
            f"\n   - [参考线索·同商品疑似反例 ({len(ce_list)}款，注意甄别多变体共享五点)]: " + " ; ".join(ce_list)
            if ce_list else ""
        )
        edge_blocks.append(
            f"{idx}. {g['parent']} -> {g['child']} (值={c_tv})\n"
            f"   - 解锁条件 when_in: {when_in}\n"
            f"   - 被剪枝的明确否定态 (absent_desc): {absent_desc}\n"
            f"   - 关联依据: {g.get('reason') or '无'}{ce_line}"
        )

    verify_prompt = f"""你是严谨的电商商品物理原理与知识图谱质检专家。
下面是一组在提取阶段生成的“属性依赖硬门控边（`parent -> child`）”。
注意：**不要因为卖家在标题/五点里省略没写父属性就否定一条边**——父属性文本省略已由策略层处理！
你唯一需要核验的是**物理/功能真理**：假设某一款真实【{cat_name}】商品已经**百分之百确定**处于上面的“明确否定态 (`absent_desc`)”，它物理上或功能上**还可能具备 `child` 这个属性吗**？

## 判定标准（物理真理优先 + 参考线索防误杀）
1. **判 `valid_hard_gate: true`（物理定律优先，严防多变体共享五点误导）**：
   - 在 `absent_desc`（即明确没有父硬件/功能）的真实商品上，`child` 在物理上或逻辑上**不可能独立存在**（应填 `不适用`）。
   - **特别警告**：亚马逊多变体链接常在父体共享五点里同时介绍“无摄像头基础版”和“带 1080P 夜视高配版”，导致参考线索里同一商品同时出现 `no camera` 和 `1080P / night vision`。凡**物理上绝不可能脱离父硬件存在的子属性**（如无摄像头绝不可能有 `摄像头分辨率 / 摄像头视角 / 摄像头数量 / 夜视 / 视频存储`；无电绝不可能有 `电池容量 / 水泵功率`；无过滤绝不可能有 `滤芯数量 / 更换周期`），**必须坚持判 `valid_hard_gate: true`**，绝不被共享五点文案误导！
2. **判 `valid_hard_gate: false`**：
   - 仅当**物理/功能逻辑上确实可脱离父属性独立存在**（且若有参考线索佐证则更确信），才判 `false`。例如：无摄像头仍可带独立麦克风/喇叭实现 `录音 / 语音播报`；无 WiFi/APP 仍可支持本地按键 `控制方式 / 定时 / 手动喂食`；无电重力款仍可有透明 `水位窗`。若作为高概率默认结论成立，设 `demote_to_imply: true` 并写 `implied_value`。

## 待逐条校验的候选硬门控边（共 {len(annotated_gates)} 条）
{chr(10).join(edge_blocks)}

严格输出 JSON（必须覆盖全部 {len(annotated_gates)} 条边）：
{{"reviews": [{{"parent": "父属性名", "child": "子属性名", "valid_hard_gate": true, "demote_to_imply": false, "implied_value": "", "explicit_false_values": ["否定态枚举1"], "counterexample": "若false写18字内反例，true写空"}}]}}
"""
    last_exc: Exception | None = None
    for _attempt in range(2):
        tracker.calls += 1
        try:
            v_raw = chat_json_retry(llm, verify_prompt, temperature=0.0, max_tokens=2400, purpose="s16v40_graph_verify")
            v_parsed = V4GraphVerifyResponse(**(v_raw if isinstance(v_raw, dict) else {}))
            tracker.first_pass += 1
            rev_map = {(str(r.parent).strip(), str(r.child).strip()): r for r in (v_parsed.reviews or [])}

            passed: list[dict[str, Any]] = []
            rejected: list[dict[str, Any]] = []
            demoted_implies: list[dict[str, Any]] = []
            for g in annotated_gates:
                rev = rev_map.get((g["parent"], g["child"]))
                default_absent = absent_map.get((g["parent"], g["child"]), [])
                if rev and not rev.valid_hard_gate:
                    reason = rev.counterexample.strip() or "否定态下仍可能存在子属性，解除硬门控"
                    rejected.append({
                        **g,
                        "stage": "physical",
                        "reject_reason": reason,
                        "demote_to_imply": bool(rev.demote_to_imply),
                        "text_counterexamples": counterexamples.get((g["parent"], g["child"])) or [],
                    })
                    if rev.demote_to_imply and rev.implied_value.strip():
                        imp_when = [str(x).strip() for x in (rev.explicit_false_values or default_absent) if str(x).strip()]
                        if not imp_when:
                            imp_when = ["无/未采用" + g["parent"]]
                        demoted_implies.append({
                            "source": g["parent"],
                            "when_in": imp_when,
                            "target": g["child"],
                            "implied_value": rev.implied_value.strip(),
                            "reason": reason[:20],
                        })
                else:
                    exp_false = (
                        [str(x).strip() for x in (rev.explicit_false_values or []) if str(x).strip()]
                        if rev else []
                    ) or default_absent
                    passed.append({
                        **g,
                        "explicit_false_values": exp_false,
                    })
            return {
                "passed_gates": passed,
                "rejected_gates": rejected,
                "demoted_implies": demoted_implies,
                "counterexamples_mined": sum(len(v) for v in counterexamples.values()),
            }
        except Exception as exc:
            last_exc = exc
            if _attempt == 0:
                time.sleep(2.0)
    tracker.failed += 1
    return {
        "passed_gates": [
            {**g, "explicit_false_values": absent_map.get((g["parent"], g["child"]), [])}
            for g in annotated_gates
        ],
        "rejected_gates": [],
        "demoted_implies": [],
        "counterexamples_mined": sum(len(v) for v in counterexamples.values()),
    }


def _validate_strict_dag(
    raw_gates: list[V3GateRule],
    raw_implies: list[V3ImplyRule],
    final_attrs: list[dict[str, Any]],
) -> dict[str, Any]:
    """严格图谱护栏：禁绝 numeric/raw_size 当父节点，禁绝非 bool 父列配仅含 是/否 的 when_in，并强制 DAG 无环与深度<=2。"""
    for a in final_attrs:
        a.pop("gated_by", None)
    by_nm = {str(a.get("name") or "").strip(): a for a in final_attrs}
    filtered_gates: list[V3GateRule] = []
    extra_dropped = 0

    for g in (raw_gates or []):
        pa_nm = str(g.parent or "").strip()
        ch_nm = str(g.child or "").strip()
        pa = by_nm.get(pa_nm)
        ch = by_nm.get(ch_nm)
        if not pa or not ch or ch_nm in _PROTECTED_ROOTS or pa_nm == ch_nm:
            extra_dropped += 1
            continue
        p_shape = str(pa.get("shape") or "").strip()
        if p_shape in ("numeric", "raw_size"):
            extra_dropped += 1
            continue
        w_in = [str(x).strip() for x in (g.when_in or []) if str(x).strip()]
        if not w_in:
            extra_dropped += 1
            continue
        if p_shape == "bool":
            w_in = [x for x in w_in if x in ("是", "否")]
            if not w_in:
                extra_dropped += 1
                continue
            g = g.model_copy(update={"when_in": w_in})
        else:
            if all(x in ("是", "否") for x in w_in):
                extra_dropped += 1
                continue
            if pa_nm != "产品类型":
                pa_tvs = {str(v).strip() for v in (pa.get("typical_values") or []) if str(v).strip()}
                pt_tvs = {str(v).strip() for v in ((by_nm.get("产品类型") or {}).get("typical_values") or []) if str(v).strip()}
                if pa_tvs and not (set(w_in) & pa_tvs) and (set(w_in) & pt_tvs):
                    extra_dropped += 1
                    continue
        filtered_gates.append(g)

    res = _validate_attr_graph(V3AttrGraphResponse(gates=filtered_gates, implies=raw_implies), final_attrs)
    st = res.setdefault("stats", {})
    st["dropped_invalid"] = int(st.get("dropped_invalid", 0)) + extra_dropped
    return res


def _remap_parent_refs(nodes: dict[str, dict[str, Any]], old_name: str, canon_name: str) -> None:
    """当节点 old_name 被合并进 canon_name 时，把所有子节点的 parent_attr 重定向到 canon_name。"""
    for nm, nd in nodes.items():
        if nd.get("parent_attr") == old_name:
            nd["parent_attr"] = None if nm == canon_name else canon_name


def run_v40_graph_extract(
    llm: Any,
    cat_name: str,
    pool: pd.DataFrame,
    groups: list[tuple[str, str, pd.DataFrame]],
    *,
    synonyms_path: str = "data/_catalog/_synonyms.json",
    dim_memory_path: str | None = None,
    max_attrs: int = 0,
    use_seed_consensus: bool = True,
    diff_cap: int = 8,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    _emit = log or (lambda _m: None)
    tracker = GuardrailTracker()
    alias_to_canon, global_priors = load_synonyms_prior(synonyms_path)
    dim_memory = load_dim_memory(synonyms_path, dim_memory_path)

    # Phase 0 + 0B: 0-LLM 全表 KV/短语/单位众数 + 分段对比显著线索
    kv_info = mine_local_kv_and_corpus_clues(pool)
    dom_units = _mine_dominant_units(pool)
    blobs_full = [_row_text_blob(r) for _, r in pool.iterrows()]
    groups_parents: list[tuple[str, str, pd.DataFrame]] = []
    for bid, blabel, g_all in groups:
        g_p = deterministic_dedupe_parents(g_all)
        groups_parents.append((bid, blabel, g_p if not g_p.empty else g_all))
    band_diff_clues = _mine_band_diff_clues(groups_parents)

    # Stage 1: 提取 Level 0 独立根骨架与分叉开关（is_branch_root=True）
    strat_df = select_stratified_parents(groups_parents, total_max=28)
    seed_sample = build_v3_sample(strat_df, V3_SEED_LIMITS, max_chars=30000)
    kv_lines = [
        f"- {x['raw_key']} (覆盖{x['coverage']*100:.0f}%, 命中{x['hits']}行): 示例={' / '.join(x['top_values'][:4])}"
        for x in kv_info["kv_summary"][:18]
    ]
    high_cov_kv_str = "、".join(kv_info["high_cov_kv_keys"]) or "无"
    special_str = "、".join(f"{x['tag']}({x['cov']*100:.0f}%)" for x in kv_info["special_clues"][:16]) or "无"
    corpus_str = "、".join(f"{x['phrase']}({x['cov']*100:.0f}%)" for x in kv_info["corpus_phrases"][:22]) or "无"
    unit_str = "、".join(f"{x['unit']}({x['cov']*100:.0f}%)" for x in kv_info["unit_clues"]) or "无"
    dom_unit_rule = (
        f"重量→`{dom_units['weight']}` | 长度/厚度/间距→`{dom_units['length']}` | 容积→`{dom_units['volume']}` | "
        f"面积→`{dom_units['area']}` | 续航/保鲜→`{dom_units['time_long']}` | 更换周期→`{dom_units['time_cycle']}` | 功率→`W` | 噪音→`dB`"
    )
    size_note = "（⚠ 注意：本类目 SKU:Size 字段主要是容量如 4L/5L，请归入容量属性，不要误塞进商品尺寸！）" if kv_info["size_is_volume"] else ""
    prior_line = "、".join(global_priors[:30]) or "无"

    # Stage 1A: 生成规范核心骨架 Seed（专注高质量命名与高覆盖参数，不被图谱字段分散注意力）
    root_prompt_head = f"""你是资深亚马逊类目产品属性架构师。请为类目【{cat_name}】建立一套规范、无遗漏、零冗余的核心属性骨架（Seed Schema，**26~34 个核心属性**；包含整机基础特征与高覆盖功能/方式/量化参数）。

## 1. 全表 0-LLM 纯统计线索（覆盖 {kv_info['n_rows']} 条商品 — 高覆盖特征与量化单位原则上均应纳入骨架！）
- 结构化 KV 分布：{chr(10).join(kv_lines) if kv_lines else '无'}
- 高覆盖 KV 键（≥8%）：{high_cov_kv_str}{size_note}
- **Special Feature 拆解标签（必须拆解成独立属性，严禁汇总成 `核心功能`）**：{special_str}
- **全表正文高频特征短语（≥6%）**：{corpus_str}
- **全表自动探测高频量化单位**：{unit_str}
- **全表众数单位硬约束（`shape="numeric"` 必须直接选用对应单位，禁止自行换单位）**：{dom_unit_rule}
- **团队高频规范属性名参考（命中同义概念直接复用此规范名）**：{prior_line}

## 2. 4 大正交维度与命名规范
{DIM_DEFINITIONS}
{BOOL_VS_MODE_RULE}
1. 必含 `产品类型` 与 `颜色`（`dim="结构与规格"`）及上述高覆盖 KV/单位参数对应的规范属性；
2. 严禁大杂烩口袋列（`核心功能`/`附带配件` 等），严禁平台元数据，严禁光杆名；
3. `shape="bool"` → `name` 必须以 `是否` 开头，值 `["是","否"]`；`shape="numeric"` 锁死上方众数单位且 `dim="结构与规格"`（材料耐温除外）；`尺寸` 用 `shape="raw_size"` 绝不混入容量。

只输出 JSON：
{{"attrs": [{{"name": "属性名", "object": "部件", "aspect": "2~8字维度", "dim": "核心功能|技术方案|材料材质|结构与规格", "shape": "bool|single_enum|multi_enum|numeric|raw_size", "unit": null, "typical_values": ["值1", "值2"], "evidence_terms": ["t1", "t2", "t3"], "innovative": false, "hint": "20字内边界"}}]}}

## 3. 跨价格段分层样本
"""
    seed_attrs_merged: list[V4GraphAttrItem] = []
    if use_seed_consensus:
        strat_df_b = _select_complementary_parents(groups_parents, strat_df, total_max=24)
        seed_sample_b = build_v3_sample(strat_df_b, V3_SEED_LIMITS, max_chars=26000) if not strat_df_b.empty else ""
        if seed_sample_b:
            with ThreadPoolExecutor(max_workers=2) as ex:
                fut_a = ex.submit(
                    _call_v4_structured, llm, root_prompt_head + seed_sample + "\n", "root",
                    alias_to_canon, tracker, dim_memory=dim_memory, max_tokens=4800, purpose="s16v43_seed_a",
                )
                fut_b = ex.submit(
                    _call_v4_structured, llm, root_prompt_head + seed_sample_b + "\n", "root",
                    alias_to_canon, tracker, dim_memory=dim_memory, max_tokens=4800, purpose="s16v43_seed_b",
                )
                resp_a = fut_a.result()
                resp_b = fut_b.result()
            if resp_a and resp_a.attrs and resp_b and resp_b.attrs:
                seed_attrs_merged = _merge_seed_consensus(resp_a.attrs, resp_b.attrs, blobs_full, min_single_cov=0.20)
                if len(seed_attrs_merged) < 20:
                    seed_attrs_merged = _merge_seed_consensus(resp_a.attrs, resp_b.attrs, blobs_full, min_single_cov=0.08)
                if len(seed_attrs_merged) < 16:
                    seed_attrs_merged = _merge_seed_consensus(resp_a.attrs, resp_b.attrs, blobs_full, min_single_cov=0.0)
            elif resp_a and resp_a.attrs:
                seed_attrs_merged = list(resp_a.attrs)
            elif resp_b and resp_b.attrs:
                seed_attrs_merged = list(resp_b.attrs)

    if not seed_attrs_merged:
        time.sleep(2.0)
        root_resp = _call_v4_structured(
            llm, root_prompt_head + seed_sample + "\n", "root", alias_to_canon, tracker, dim_memory=dim_memory, max_tokens=4800, purpose="s16v42_seed"
        )
        if root_resp is None or not root_resp.attrs:
            time.sleep(3.0)
            compact_sample = build_v3_sample(strat_df, V3_SEED_LIMITS, max_chars=22000)
            root_resp = _call_v4_structured(
                llm, root_prompt_head + compact_sample + "\n", "root", alias_to_canon, tracker, dim_memory=dim_memory, max_tokens=4400, purpose="s16v42_seed_retry"
            )
        if root_resp is None or not root_resp.attrs:
            raise RuntimeError("Stage 1A 核心骨架生成失败")
        seed_attrs_merged = list(root_resp.attrs)

    root_by_name: dict[str, V4GraphAttrItem] = {}
    for it in seed_attrs_merged:
        if it.name not in root_by_name:
            root_by_name[it.name] = _anchor_numeric_unit(it, dom_units)
    for req_nm, req_obj, req_asp, req_sh, req_ev in (
        ("产品类型", "商品", "产品类型", "single_enum", ["type", "style"]),
        ("颜色", "主体", "颜色", "multi_enum", ["color", "black", "white", "silver"]),
    ):
        if req_nm not in root_by_name:
            root_by_name[req_nm] = V4GraphAttrItem(
                name=req_nm, object=req_obj, aspect=req_asp, shape=req_sh,
                typical_values=[], evidence_terms=req_ev, dim="结构与规格",
                hint="依据标题/五点/SKU判断", parent_attr=None, is_branch_root=False,
            )
    root_list = list(root_by_name.values())

    # Stage 1B: 基于干净骨架做 1 次轻量图谱连线（构造初始 Seed 依赖树）
    stage1_implies: list[dict[str, Any]] = []
    if len(root_list) >= 6:
        sg_lines = [
            f"- {r.name} | {r.dim} | {r.shape} | 值={' / '.join(r.typical_values[:5]) or ('是 / 否' if r.shape == 'bool' else '无')}"
            for r in root_list
        ]
        sg_prompt = f"""你是电商商品知识图谱架构师（Stage 1B 初始骨架构树）。
下面是类目【{cat_name}】的 {len(root_list)} 个核心属性。请直接将它们连成一棵**初始属性依赖树**（最多 2 层深度），用于指导下一步按分支补充细节属性：

## 构树铁律
1. **父节点类型限制**：`parent` 必须是离散枚举开关（`bool` 或 `single_enum` / `multi_enum`），**绝对禁止**拿数值列（`numeric`）或尺寸列（`raw_size`）当父节点！
2. **仅建真物理/功能强门控**：只有在 `parent` 不满足 `when_in` 时，`child` 在物理或功能上必然无意义（`不适用`）才建边；`bool` 父列的 `when_in` 只能写 `["是"]` 或 `["否"]`；枚举父列的 `when_in` 请从其上方给出的 `值` 中挑选。
3. **`主体材质`、`商品尺寸`、`商品重量`、`颜色`、`产品类型`** 保持独立根节点，绝不作为子节点。

核心属性表：
{chr(10).join(sg_lines)}

严格输出 JSON：
{{"gates": [{{"parent": "父属性名", "child": "子属性名", "when_in": ["触发值"], "fallback_value": "不适用", "reason": "15字内依据"}}], "implies": []}}
"""
        tracker.calls += 1
        try:
            sg_raw = chat_json_retry(llm, sg_prompt, temperature=0.0, max_tokens=1600, purpose="s16v42_seed_graph")
            sg_parsed = V3AttrGraphResponse(**(sg_raw if isinstance(sg_raw, dict) else {}))
            tracker.first_pass += 1
            seed_dicts = [{"name": r.name, "shape": r.shape, "typical_values": list(r.typical_values)} for r in root_list]
            sg_graph = _validate_strict_dag(sg_parsed.gates, sg_parsed.implies, seed_dicts)
            sg_by_child = {g["child"]: g for g in sg_graph.get("gates", [])}
            sg_parents = {g["parent"] for g in sg_graph.get("gates", [])}
            new_root_list: list[V4GraphAttrItem] = []
            for r in root_list:
                g = sg_by_child.get(r.name)
                if g:
                    r = r.model_copy(update={
                        "parent_attr": g["parent"],
                        "when_in": list(g["when_in"]),
                        "gate_reason": g["reason"],
                        "is_branch_root": (r.name in sg_parents),
                    })
                else:
                    r = r.model_copy(update={"parent_attr": None, "when_in": [], "is_branch_root": (r.name in sg_parents)})
                root_by_name[r.name] = r
                new_root_list.append(r)
            root_list = new_root_list
            stage1_implies = list(sg_graph.get("implies") or [])
        except Exception:
            tracker.failed += 1
    children_of_root: dict[str, list[V4GraphAttrItem]] = defaultdict(list)
    top_roots: list[V4GraphAttrItem] = []
    for r in root_list:
        if r.parent_attr and r.parent_attr in root_by_name and r.parent_attr != r.name:
            children_of_root[r.parent_attr].append(r)
        else:
            top_roots.append(r)

    def _fmt_tree_line(it: V4GraphAttrItem, prefix: str) -> list[str]:
        tv_s = " / ".join(it.typical_values[:5]) if it.typical_values else ("是 / 否" if it.shape == "bool" else "无")
        if prefix:
            w_s = " / ".join(it.when_in[:4]) or "存在"
            lines = [f"{prefix}{it.name} ({it.dim} · {it.shape} | 触发 when_in=[{w_s}] | 取值: {tv_s})"]
        else:
            tag = "[分叉开关]" if (it.is_branch_root or children_of_root.get(it.name)) else "[基础根]"
            lines = [f"- {tag} {it.name} ({it.dim} · {it.shape} | 取值: {tv_s})"]
        if len(prefix) <= 4:
            for ch in children_of_root.get(it.name, []):
                lines.extend(_fmt_tree_line(ch, "  └─ " if not prefix else "    └─ "))
        return lines

    root_block_lines: list[str] = []
    for tr in top_roots:
        root_block_lines.extend(_fmt_tree_line(tr, ""))
    root_block = "\n".join(root_block_lines)

    # Stage 2: 按价格段并发补全分支缺口子属性 + 挖掘本段差异化卖点（每段 <= 6）
    def _run_branch_band(item: tuple[str, str, pd.DataFrame]):
        bid, lbl, g_p = item
        sub_df = select_band_parents(g_p, max_n=24)
        sample = build_v3_sample(sub_df, V3_BAND_LIMITS, max_chars=26000)
        b_clue = band_diff_clues.get(lbl) or {}
        ph_line = "、".join(f"{x['phrase']}({x['lift']:.1f}x/{x['hits']}家)" for x in (b_clue.get("phrases") or [])) or "无显著特异短语"
        tg_line = "、".join(f"{x['tag']}({x['lift']:.1f}x/{x['hits']}家)" for x in (b_clue.get("tags") or [])) or "无"

        prompt = f"""你是资深亚马逊产品属性图谱增量扩展专家（Stage 2）。类目：【{cat_name}】 | 价格段：【{lbl}】。

## Stage 1 已锁定的原生属性树（绝对禁止改名或重复造同义列！）
{root_block}

## 本价格段 0-LLM 对比显著偏高的差异化线索
- 显著富集短语：{ph_line}
- 显著富集 Special Feature：{tg_line}

## 你的任务（克制补漏 + 按图谱挂载差异化卖点）
1. `present_roots`：列出上面原生属性树中在本价格段样本里真实有体现的属性名（逐字符原样抄写，含树中子属性）。
2. `branch_children`（仅当属性树**完全未覆盖**时才输出，**每段最多 6 个**）：
   - **① 补漏分支子属性**：某分叉分支在本段新冒出的专属子参数/子功能，填 `parent_attr`（必须是离散开关 `bool`/`single_enum`/`multi_enum`，严禁挂在 `numeric`/`raw_size` 上）、`when_in`（必须填所选 `parent_attr` 自身的值，严禁在 `parent_attr != "产品类型"` 时误填 `产品类型` 的值）、`gate_reason`；
   - **② 独立差异化/微创新卖点**：本段独有的高区分度特色（`"parent_attr": null`、`"innovative": true`）；
   - 严禁重复或改名已有的树内属性！每个 `evidence_terms` 填写 **5~10 个**英文检索词。
{BOOL_VS_MODE_RULE}
{DIM_DEFINITIONS}

严格输出 JSON：
{{"present_roots": ["属性名1", ...], "branch_children": [{{"name": "新增属性名", "parent_attr": "父属性名或null", "when_in": ["触发值1"], "gate_reason": "15字内依据", "object": "部件", "aspect": "2~8字维度", "dim": "核心功能|技术方案|材料材质|结构与规格", "shape": "bool|single_enum|multi_enum|numeric|raw_size", "unit": null, "typical_values": ["值1"], "evidence_terms": ["t1", "t2", "t3", "t4", "t5"], "innovative": false, "hint": "20字内边界"}}]}}

## 本价格段样本（{lbl}）
{sample}
"""
        resp = _call_v4_structured(
            llm, prompt, "branch", alias_to_canon, tracker, dim_memory=dim_memory, max_tokens=3600, purpose=f"s16v40_branch_{bid}"
        )
        return bid, lbl, resp

    if len(groups_parents) > 1:
        with ThreadPoolExecutor(max_workers=min(8, len(groups_parents))) as ex:
            band_results = list(ex.map(_run_branch_band, groups_parents))
    else:
        band_results = [_run_branch_band(groups_parents[0])]

    root_bands: dict[str, set[str]] = defaultdict(set)
    child_pool: list[tuple[str, V4GraphAttrItem]] = []
    for _bid, lbl, resp in band_results:
        if not resp:
            continue
        for rnm in resp.present_roots:
            if rnm in root_by_name:
                root_bands[rnm].add(lbl)
        for ch in resp.branch_children[:6]:
            if ch.name in root_by_name:
                root_bands[ch.name].add(lbl)
            else:
                child_pool.append((lbl, ch))

    # Stage 3A: 按 (object, aspect, is_bool) 分桶合并同部件同维度分支候选，严防布尔列与多态枚举混桶吞并
    buckets: dict[tuple[str, str, bool], list[tuple[str, V4GraphAttrItem]]] = defaultdict(list)
    for lbl, ch in child_pool:
        part = ch.object or "整机"
        buckets[(part, ch.aspect, ch.shape == "bool")].append((lbl, ch))

    all_nodes: dict[str, dict[str, Any]] = {}
    for r in root_list:
        pa_r = r.parent_attr if (r.parent_attr and r.parent_attr in root_by_name and r.parent_attr != r.name) else None
        all_nodes[r.name] = {
            "item": r,
            "is_seed": True,
            "is_branch_root": bool(r.is_branch_root) and (pa_r is None),
            "parent_attr": pa_r,
            "when_in": list(r.when_in) if pa_r else [],
            "gate_reason": r.gate_reason if pa_r else "",
            "bands": set(root_bands.get(r.name, set())),
            "aliases": [],
        }

    for _bkey, items in buckets.items():
        items_sorted = sorted(items, key=lambda x: (-len(x[1].evidence_terms), len(x[1].name), x[1].name))
        _, rep = items_sorted[0]
        bands_u = {lbl for lbl, _ in items}
        aliases = sorted({it.name for _, it in items if it.name != rep.name})
        ev_u = sorted({t for _, it in items for t in it.evidence_terms if t})[:12]
        # 优先采用带 parent_attr 的代表门控定义
        parent_cands = [it for _, it in items if it.parent_attr]
        chosen_p = parent_cands[0] if parent_cands else rep
        rep_item = rep.model_copy(update={"evidence_terms": ev_u})
        if rep_item.name in all_nodes:
            all_nodes[rep_item.name]["bands"].update(bands_u)
            all_nodes[rep_item.name]["aliases"] = sorted(set(all_nodes[rep_item.name]["aliases"]) | set(aliases))
        else:
            all_nodes[rep_item.name] = {
                "item": rep_item,
                "is_seed": False,
                "is_branch_root": False,
                "parent_attr": chosen_p.parent_attr,
                "when_in": list(chosen_p.when_in),
                "gate_reason": chosen_p.gate_reason,
                "bands": bands_u,
                "aliases": aliases,
            }

    # Stage 3B: 分支子属性之间做跨段同义词合并（保留 Level 0 根节点不被吞并）
    non_roots = [nm for nm, nd in all_nodes.items() if not nd["is_seed"]]
    if len(non_roots) > 1:
        cand_lines = []
        for nm in sorted(non_roots):
            nd = all_nodes[nm]
            it = nd["item"]
            ptag = f" | 父={nd['parent_attr']}" if nd["parent_attr"] else ""
            cand_lines.append(f"- {nm} | {it.dim} | {it.object}·{it.aspect} | {it.shape}{ptag}")
        cluster_prompt = f"""你是电商类目属性语义聚类专家。下面是类目【{cat_name}】从不同价格段分支扩展出的非根属性列表（已附带所在部件与挂载父节点）。
请仅把**绝对同义或同一物理特性只差措辞**的属性名合并为 1 个最规范的中文名：
- 严禁把**不同物理独立部件**的同类度量/材质合并；
- 优先保留挂在相同分支父节点且简洁规范的名。

候选列表：
{chr(10).join(cand_lines)}

严格输出 JSON：
{{"clusters": [{{"canonical": "标准属性名", "members": ["标准属性名", "同义词"]}}]}}
"""
        tracker.calls += 1
        try:
            cl_raw = chat_json_retry(llm, cluster_prompt, temperature=0.0, max_tokens=2000, purpose="s16v40_cluster")
            cl_parsed = V3ClusterResponse(**(cl_raw if isinstance(cl_raw, dict) else {}))
            tracker.first_pass += 1
            for cl in cl_parsed.clusters:
                valid_m = [m for m in cl.members if m in all_nodes and not all_nodes[m]["is_seed"]]
                if len(valid_m) < 2:
                    continue
                canon = cl.canonical if cl.canonical in valid_m else sorted(valid_m, key=lambda m: (len(m), m))[0]
                canon_nd = all_nodes[canon]
                for m in valid_m:
                    if m == canon or m not in all_nodes:
                        continue
                    if _is_cross_part_conflict(canon_nd["item"], all_nodes[m]["item"]) or _is_unsafe_synonym_merge(canon_nd["item"], all_nodes[m]["item"]):
                        continue
                    popped = all_nodes.pop(m)
                    canon_nd["bands"].update(popped["bands"])
                    canon_nd["aliases"] = sorted(set(canon_nd["aliases"]) | {m} | set(popped["aliases"]))
                    if not canon_nd["parent_attr"] and popped["parent_attr"]:
                        canon_nd["parent_attr"] = popped["parent_attr"]
                        canon_nd["when_in"] = list(popped["when_in"])
                        canon_nd["gate_reason"] = popped["gate_reason"]
                    ev_m = sorted(set(canon_nd["item"].evidence_terms) | set(popped["item"].evidence_terms))[:12]
                    canon_nd["item"] = canon_nd["item"].model_copy(update={"evidence_terms": ev_m})
                    _remap_parent_refs(all_nodes, m, canon)
        except Exception:
            tracker.failed += 1

    # Stage 3C: 0-LLM 全表行级 + 父体级覆盖率门槛 + 差异化候选分流
    sorted_groups = sorted(groups, key=lambda g: _band_sort_key(g[1]))
    sorted_parent_groups = sorted(groups_parents, key=lambda g: _band_sort_key(g[1]))
    band_blobs: dict[str, list[str]] = {
        lbl: [_row_text_blob(r) for _, r in grp.iterrows()] for _bid, lbl, grp in sorted_groups
    }
    band_parent_records: dict[str, list[tuple[str, str]]] = {}
    for _bid, lbl, grp in sorted_parent_groups:
        band_parent_records[lbl] = [
            (str(r.get("标题") or r.get("title") or "").strip(), _row_text_blob(r))
            for _, r in grp.iterrows()
        ]
    total_rows_all = max(1, sum(len(v) for v in band_blobs.values()))
    total_parents_all = max(1, sum(len(v) for v in band_parent_records.values()))
    low_lbls = [g[1] for g in sorted_parent_groups[:min(2, len(sorted_parent_groups))]]
    high_lbls = [g[1] for g in sorted_parent_groups[-min(2, len(sorted_parent_groups)):]]

    kept_records: list[dict[str, Any]] = []
    diff_records: list[dict[str, Any]] = []
    dropped_low_cov: list[str] = []
    for nm, nd in all_nodes.items():
        it: V4GraphAttrItem = nd["item"]
        hint_tmp = _synthesize_clean_hint(it)
        kws = {k.lower() for k in it.evidence_terms if len(k.strip()) >= 2} | set(_hint_keywords(hint_tmp))
        pat = _v3_unit_pattern(it.unit, hint_tmp) or _unit_pattern(hint_tmp)
        has_matchers = bool(kws or pat is not None)

        tot_hits = 0
        for _lbl, blobs in band_blobs.items():
            tot_hits += sum(
                1 for b in blobs
                if (kws and any(k in b for k in kws)) or (pat is not None and pat.search(b) is not None)
            )
        parent_hits = low_hits = low_tot = high_hits = high_tot = 0
        max_band_cov = 0.0
        peak_band = ""
        ev_snippets: list[str] = []
        for lbl, precs in band_parent_records.items():
            ph = 0
            for title_v, b in precs:
                mk = next((k for k in kws if k in b), None) if kws else None
                mm = pat.search(b) if (mk is None and pat is not None) else None
                if mk is not None or mm is not None:
                    ph += 1
                    if len(ev_snippets) < 3:
                        pos = b.find(mk) if mk is not None else mm.start()
                        ev_snippets.append(f"[{lbl}] {title_v[:55]} | …{b[max(0, pos - 40):pos + 80].strip()}…")
            parent_hits += ph
            if len(precs) >= 5:
                bcov = ph / len(precs)
                if bcov > max_band_cov:
                    max_band_cov, peak_band = bcov, lbl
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
        if it.name in _PROTECTED_ROOTS:
            tier = "core"
        elif nd["is_seed"]:
            if not has_matchers:
                if n_bands >= 1:
                    tier = "core"
            elif full_cov >= 0.03 and tot_hits >= 3 and parent_hits >= 2:
                tier = "core"
            elif (parent_hits >= 3 and full_cov >= 0.008) or (parent_hits >= 3 and max_band_cov >= 0.06):
                tier = "diff_candidate"
        elif not has_matchers:
            if n_bands >= 2:
                tier = "core"
            elif n_bands >= 1:
                tier = "diff_candidate"
        elif it.innovative:
            if (
                (parent_hits >= 2 and high_cov >= 0.04 and high_cov >= 1.8 * max(low_cov, 0.01))
                or (n_bands >= 2 and full_cov >= 0.03 and parent_hits >= 2)
            ):
                tier = "core"
            elif (parent_hits >= 3 and full_cov >= 0.008) or (parent_hits >= 3 and max_band_cov >= 0.06):
                tier = "diff_candidate"
        else:
            if (
                (n_bands >= 2 and full_cov >= 0.03 and tot_hits >= 3 and parent_hits >= 2)
                or (full_cov >= 0.10 and tot_hits >= 5 and parent_hits >= 3)
                or (nd["parent_attr"] and parent_hits >= 3 and full_cov >= 0.025)
            ):
                tier = "core"
            elif (parent_hits >= 3 and full_cov >= 0.008) or (parent_hits >= 3 and max_band_cov >= 0.06):
                tier = "diff_candidate"

        if tier == "drop":
            dropped_low_cov.append(it.name)
            continue

        rec = {
            "item": it,
            "tier": tier,
            "is_seed": nd["is_seed"],
            "is_branch_root": nd["is_branch_root"],
            "parent_attr": nd["parent_attr"],
            "when_in": list(nd["when_in"]),
            "gate_reason": nd["gate_reason"],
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

    # Stage 3C+: 4 维结构化差异化价值裁决
    dropped_auto_rejected: list[dict[str, str]] = []
    if diff_records:
        core_names_str = "、".join(r["item"].name for r in kept_records)
        cand_blocks: list[str] = []
        for r in diff_records:
            it = r["item"]
            snips = "\n    ".join(r["ev_snippets"]) if r["ev_snippets"] else "(无英文原文片段)"
            ptag = f" | 挂载父节点={r['parent_attr']}" if r["parent_attr"] else ""
            cand_blocks.append(
                f"- {it.name} | {it.dim}·{it.aspect}{ptag} | 命中父体={r['parent_hits']}/{total_parents_all}({r['parent_cov']*100:.1f}%) | 峰值段={r['peak_band']}({r['max_band_cov']*100:.1f}%)\n"
                f"  说明：{it.hint or '无'}\n"
                f"  原文实证：\n    {snips}"
            )
        judge_prompt = f"""你是资深亚马逊选品属性终审裁判。
下面是一批类目【{cat_name}】的差异化候选属性，以及已入选主表属性：

## 已入选主表属性（不得输出重复或近义属性！）
{core_names_str}

## 4 条结构化逐项打分标准（全部为 true 才晋升主表，任一为 false 即淘汰）
1. `is_product_feature`：是商品本体功能/技术/结构/规格，而非边缘附赠配件（清洁刷/说明书/通用线缆/提手等）；
2. `has_real_evidence`：原文实证确凿支持，非关键词误匹配；
3. `not_covered_by_core`：与已入选主表不重复且未被枚举覆盖；
4. `is_comparable_diff`：具备明确选品区分度，非个案噱头。

## 待裁决候选属性（共 {len(diff_records)} 条）
{chr(10).join(cand_blocks)}

严格输出 JSON：
{{"decisions": {{"属性名": {{"is_product_feature": true, "has_real_evidence": true, "not_covered_by_core": true, "is_comparable_diff": true, "reason": "15字内理由"}}}}}}
"""
        tracker.calls += 1
        try:
            j_raw = chat_json_retry(llm, judge_prompt, temperature=0.0, max_tokens=2800, purpose="s16v40_diff_judge")
            j_parsed = V3DiffJudgeResponse(**(j_raw if isinstance(j_raw, dict) else {}))
            tracker.first_pass += 1
            promoted_diffs: list[dict[str, Any]] = []
            for r in diff_records:
                nm = r["item"].name
                dec = j_parsed.decisions.get(nm)
                if dec:
                    rp = dec.is_product_feature or dec.has_real_evidence or dec.not_covered_by_core or dec.is_comparable_diff
                    ok = (
                        bool(dec.is_product_feature and dec.has_real_evidence and dec.not_covered_by_core and dec.is_comparable_diff)
                        if rp else bool(dec.keep)
                    )
                else:
                    ok = False
                if ok and dec:
                    r["tier"] = "diff_auto_kept"
                    r["auto_judge_reason"] = dec.reason.strip()
                    promoted_diffs.append(r)
                else:
                    dropped_auto_rejected.append({
                        "name": nm,
                        "parent_hits": r["parent_hits"],
                        "reason": (dec.reason.strip() if dec and dec.reason.strip() else "未通过4维价值裁决"),
                    })
            promoted_diffs.sort(key=lambda r: (-r["parent_hits"], -r["max_band_cov"], r["item"].name))
            if diff_cap and diff_cap > 0 and len(promoted_diffs) > diff_cap:
                dropped_low_cov.extend(r["item"].name for r in promoted_diffs[diff_cap:])
                promoted_diffs = promoted_diffs[:diff_cap]
            kept_records.extend(promoted_diffs)
        except Exception:
            tracker.failed += 1
            for r in diff_records:
                dropped_auto_rejected.append({"name": r["item"].name, "parent_hits": r["parent_hits"], "reason": "裁决异常"})

    # Stage 3B2: 图谱感知终审全量去重（合并后重定向子节点的 parent_attr）
    stage3b2_merge_events: list[dict[str, Any]] = []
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
                ptag = f" | 父={r['parent_attr']}" if r["parent_attr"] else " | [根节点]"
                grouped_lines.append(f"[{idx_no}] {it.name} | {it.dim} | {it.shape}{ptag} | 值={vals_s}")
                idx_no += 1

        final_dedupe_prompt = f"""你是资深电商选品属性去重终审专家。下面是类目【{cat_name}】经过晋升后的全部候选属性（含根节点与分支子节点）。
请找出所有语义重复、包含或可完全由同一列承载的重复属性组并合并，无重复属性不要输出。

## 必须合并的 4 类重叠
1. 同概念拆分成多个同义结构/功能列（如 `双宠分粮结构`/`分食隔板结构`、`无泵驱动方式`/`无水泵出水方式`）；
2. 父子枚举或否定包含：若多态方式列已含“无XX/无泵/无过滤”枚举，同时又存在 `是否无滤芯`、`是否无泵` 等布尔列，必须合并进多态方式列；同理 `保鲜方式` 已含冷藏时合并 `是否冷藏保鲜`；
3. 同语义布尔开关 vs 方式/结构列（如 `是否联网` vs `联网方式`、`是否可调` vs `高度调节方式`）；
4. 同部件同口径近义参数（如 `电池续航时长` vs `备用电池续航`、`水位显示方式` vs `水位提醒方式`）。

## 严禁合并
- 不同物理独立部件的**材质/容量/容积/尺寸/重量/厚度/数量**，以及 `尺寸` vs `厚度`；
- **`产品类型`、`颜色`** 必须保留原名且不得与其他属性合并；
- **布尔开关与中性结构枚举禁混并**：严禁用 `是否无线`、`是否无泵` 等 `bool` 列吞并 `水泵结构`、`驱动方式`、`电机类型` 等中性结构参数；
- **上游大类禁吞下游专属开关**：严禁用 `联网方式`、`供电方式` 吞并 `是否带APP监控`、`是否支持太阳能` 等下游独立布尔功能开关；
- **不同分支下的独立正交子属性**不得强行合并。

## 待终审属性全表（共 {len(kept_records)} 条）
{chr(10).join(grouped_lines)}

严格输出 JSON（填写精确中文名，不含 `[编号]`，`members` 至少 2 个）：
{{"clusters": [{{"canonical": "保留的规范属性名", "members": ["保留的规范属性名", "被合并属性名"]}}]}}
"""
        tracker.calls += 1
        try:
            fd_raw = chat_json_retry(llm, final_dedupe_prompt, temperature=0.0, max_tokens=2400, purpose="s16v40_final_dedupe")
            fd_parsed = V3ClusterResponse(**(fd_raw if isinstance(fd_raw, dict) else {}))
            tracker.first_pass += 1
            consumed: set[str] = set()
            for cl in fd_parsed.clusters:
                clean_canon = re.sub(r"^\[\d+\]\s*", "", str(cl.canonical or "").strip())
                raw_m = [re.sub(r"^\[\d+\]\s*", "", str(m or "").strip()) for m in (cl.members or [])]
                if clean_canon and clean_canon not in raw_m:
                    raw_m = [clean_canon] + raw_m
                valid_m: list[str] = []
                for m in raw_m:
                    if m in by_name_k and m not in consumed and m not in valid_m and m not in ("产品类型", "颜色"):
                        valid_m.append(m)
                if len(valid_m) < 2:
                    continue
                enum_m = [m for m in valid_m if by_name_k[m]["item"].shape in ("single_enum", "multi_enum")]
                seed_m = [m for m in valid_m if by_name_k[m]["is_seed"]]
                enum_seed_m = [m for m in enum_m if by_name_k[m]["is_seed"]]
                if enum_seed_m:
                    canon_nm = clean_canon if clean_canon in enum_seed_m else sorted(
                        enum_seed_m, key=lambda m: (-by_name_k[m]["parent_hits"], -by_name_k[m]["full_cov"], len(m), m)
                    )[0]
                elif enum_m and any(by_name_k[m]["item"].shape == "bool" for m in valid_m):
                    canon_nm = clean_canon if clean_canon in enum_m else sorted(
                        enum_m, key=lambda m: (-by_name_k[m]["parent_hits"], -by_name_k[m]["full_cov"], len(m), m)
                    )[0]
                elif seed_m:
                    canon_nm = clean_canon if clean_canon in seed_m else sorted(
                        seed_m, key=lambda m: (-by_name_k[m]["parent_hits"], -by_name_k[m]["full_cov"], len(m), m)
                    )[0]
                elif clean_canon in valid_m:
                    canon_nm = clean_canon
                else:
                    canon_nm = sorted(
                        valid_m, key=lambda m: (-by_name_k[m]["parent_hits"], -by_name_k[m]["full_cov"], len(m), m)
                    )[0]

                canon_rec = by_name_k[canon_nm]
                mergeable = [
                    m for m in valid_m
                    if m != canon_nm
                    and not _is_cross_part_conflict(canon_rec["item"], by_name_k[m]["item"])
                    and not _is_unsafe_synonym_merge(canon_rec["item"], by_name_k[m]["item"])
                ]
                if not mergeable:
                    continue
                canon_snapshot = dict(canon_rec)
                popped_recs: list[dict[str, Any]] = []
                consumed.add(canon_nm)
                for m in mergeable:
                    pop_rec = by_name_k.pop(m)
                    popped_recs.append(dict(pop_rec))
                    consumed.add(m)
                    if pop_rec["tier"] == "core":
                        canon_rec["tier"] = "core"
                    canon_rec["is_seed"] = canon_rec["is_seed"] or pop_rec["is_seed"]
                    canon_rec["is_branch_root"] = canon_rec["is_branch_root"] or pop_rec["is_branch_root"]
                    canon_rec["bands"] = sorted(set(canon_rec["bands"]) | set(pop_rec["bands"]), key=_band_sort_key)
                    canon_rec["n_bands"] = len(canon_rec["bands"])
                    canon_rec["aliases"] = sorted(set(canon_rec["aliases"]) | {m} | set(pop_rec["aliases"]))
                    canon_rec["full_cov"] = max(canon_rec["full_cov"], pop_rec["full_cov"])
                    canon_rec["full_hits"] = max(canon_rec["full_hits"], pop_rec["full_hits"])
                    canon_rec["parent_hits"] = max(canon_rec["parent_hits"], pop_rec["parent_hits"])
                    canon_rec["parent_cov"] = max(canon_rec["parent_cov"], pop_rec["parent_cov"])
                    canon_rec["max_band_cov"] = max(canon_rec["max_band_cov"], pop_rec["max_band_cov"])
                    if not canon_rec["parent_attr"] and pop_rec["parent_attr"] and not canon_rec["is_seed"]:
                        canon_rec["parent_attr"] = pop_rec["parent_attr"]
                        canon_rec["when_in"] = list(pop_rec["when_in"])
                        canon_rec["gate_reason"] = pop_rec["gate_reason"]
                    ev_m = sorted(set(canon_rec["item"].evidence_terms) | set(pop_rec["item"].evidence_terms))[:12]
                    canon_rec["item"] = canon_rec["item"].model_copy(update={"evidence_terms": ev_m})
                    _remap_parent_refs(by_name_k, m, canon_nm)
                stage3b2_merge_events.append({
                    "canon_name": canon_nm,
                    "canon_snapshot": canon_snapshot,
                    "popped_recs": popped_recs,
                })
            kept_records = [r for r in kept_records if r["item"].name in by_name_k]
        except Exception:
            tracker.failed += 1

    # Stage 3B3 (V4.4): 按需对高争议合并组进行全表原文证据复核（0 类目硬编码，最多 1 次批量 LLM 调用）
    merge_splits_applied = 0
    if stage3b2_merge_events:
        asins_full = [str(row.get("变体ASIN") or row.get("ASIN") or "").strip() for _, row in pool.iterrows()]
        kept_records, merge_splits_applied = _review_controversial_merges(
            llm, cat_name, stage3b2_merge_events, kept_records, blobs_full, asins_full, tracker
        )

    if max_attrs and max_attrs > 0 and len(kept_records) > max_attrs:
        seeds_k = [r for r in kept_records if r["is_seed"] or r["item"].name in _PROTECTED_ROOTS]
        deltas_k = [r for r in kept_records if r not in seeds_k]
        deltas_k.sort(key=lambda r: (-r["n_bands"], -r["full_cov"], r["item"].name))
        allow_d = max(0, max_attrs - len(seeds_k))
        dropped_low_cov.extend(r["item"].name for r in deltas_k[allow_d:])
        kept_records = seeds_k + deltas_k[:allow_d]

    # Stage 3D: 并发中文取值润色 + 确定性单位/形态锚定 + 两层 4 维防漂移锁定
    dim_memory_hits = 0
    if kept_records:
        for r in kept_records:
            it_pre = _anchor_numeric_unit(r["item"], dom_units)
            cal_shape = _calibrate_enum_shape(it_pre, blobs_full)
            if cal_shape != it_pre.shape:
                it_pre = it_pre.model_copy(update={"shape": cal_shape})
            r["item"] = it_pre

        batch_size = 32
        batches = [kept_records[i:i + batch_size] for i in range(0, len(kept_records), batch_size)]

        def _polish_batch(idx_batch: tuple[int, list[dict[str, Any]]]) -> dict[str, V3HintPolishItem]:
            b_idx, b_recs = idx_batch
            lines = [
                f"- {r['item'].name} | dim={r['item'].dim} | object={r['item'].object} | aspect={r['item'].aspect} | shape={r['item'].shape} | unit={r['item'].unit or 'null'} | 当前值={' / '.join(r['item'].typical_values) or '空'}"
                for r in b_recs
            ]
            polish_prompt = f"""你是资深的亚马逊【{cat_name}】属性规范化专家。
请为下面这批属性复核 4 大维度归类与中文取值：
{DIM_DEFINITIONS}
1. `typical_values` 必须全部为简洁规范中文（仅英语型号缩写如 LED / WiFi / HEPA / ABS 保留）；
2. `shape="bool"` 固定 `["是", "否"]`；非 bool 严禁含 "是"/"否"/"未明确"；
3. `shape="numeric"` 必须严格按每行给定的 `unit` 填纯数字或数字区间（不得擅自切换成其他单位）。

属性列表（共 {len(b_recs)} 条）：
{chr(10).join(lines)}

严格输出 JSON：
{{"items": {{"属性名": {{"dim": "核心功能|技术方案|材料材质|结构与规格", "typical_values": ["中文1", "中文2"], "hint": "25字内判定边界"}}}}}}
"""
            for _attempt in range(2):
                tracker.calls += 1
                try:
                    p_raw = chat_json_retry(llm, polish_prompt, temperature=0.0, max_tokens=2600, purpose=f"s16v40_hint_cn_{b_idx}")
                    p_parsed = V3HintPolishResponse(**(p_raw if isinstance(p_raw, dict) else {}))
                    tracker.first_pass += 1
                    return p_parsed.items
                except Exception:
                    if _attempt == 0:
                        time.sleep(2.0)
            tracker.failed += 1
            return {}

        polished_items: dict[str, V3HintPolishItem] = {}
        with ThreadPoolExecutor(max_workers=min(4, len(batches))) as ex:
            for d_part in ex.map(_polish_batch, list(enumerate(batches))):
                polished_items.update(d_part)

        for r in kept_records:
            it = r["item"]
            upd = polished_items.get(it.name)
            new_tv = list(it.typical_values)
            new_hint = it.hint
            cand_dim = upd.dim.strip() if (upd and upd.dim.strip() in VALID_DIMS) else it.dim
            is_cert_item = (it.shape not in ("numeric",)) and (_is_cert_text(it.name) or _is_cert_text(it.aspect))
            new_dim, hit_mem = _arbitrate_dim_generic(
                it.name, it.aspect, it.shape, cand_dim, is_cert=is_cert_item, dim_memory=dim_memory
            )
            new_dim = _enforce_material_dim_guard(it.name, it.aspect, it.shape, new_dim)
            if hit_mem:
                dim_memory_hits += 1
            if it.shape == "bool":
                new_tv = ["是", "否"]
            elif it.shape == "raw_size":
                src_tv = upd.typical_values if (upd and upd.typical_values) else new_tv
                new_tv = [v for v in src_tv if not _is_volume_only_size_str(v)]
            elif upd and upd.typical_values:
                ctv, _ = _clean_tv_list(upd.typical_values)
                ctv = [v for v in ctv if v.lower() not in {"是", "否", "true", "false", "未明确"}]
                if it.shape == "numeric":
                    ctv, _ = _filter_conflicting_typical_values(ctv, it.unit)
                if ctv:
                    new_tv = ctv[:6]
            new_tv = [v for v in new_tv if v.lower() not in {"是", "否", "true", "false", "未明确"}] if it.shape != "bool" else ["是", "否"]
            if upd and upd.hint.strip():
                new_hint = upd.hint.strip()
            it_final = it.model_copy(update={"dim": new_dim, "typical_values": new_tv, "hint": new_hint})
            r["item"] = _anchor_numeric_unit(it_final, dom_units)

    # 序列化最终属性并清理悬浮 parent_attr
    surviving_names = {r["item"].name for r in kept_records}
    final_attrs: list[dict[str, Any]] = []
    raw_gate_rules: list[V3GateRule] = []
    for r in kept_records:
        it = r["item"]
        pa = r["parent_attr"] if r["parent_attr"] in surviving_names and r["parent_attr"] != it.name else None
        wi = list(r["when_in"]) if pa else []
        if pa and wi:
            raw_gate_rules.append(V3GateRule(
                child=it.name,
                parent=pa,
                when_in=wi,
                fallback_value="不适用",
                reason=r["gate_reason"] or f"依赖{pa}",
            ))
        final_attrs.append({
            "name": it.name,
            "object": it.object,
            "aspect": it.aspect,
            "dim": it.dim,
            "shape": it.shape,
            "unit": it.unit,
            "typical_values": it.typical_values,
            "evidence_terms": it.evidence_terms,
            "hint": _synthesize_clean_hint(it),
            "source": "llm_v40",
            "tier": r["tier"],
            "is_branch_root": bool(r["is_branch_root"]),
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
        })

    # Stage 3E: 原生图谱 DAG 严格合法化 + 解耦两层验证（第1层标策略，第2层物理+全表显式反例审查）
    cand_graph = _validate_strict_dag(raw_gate_rules, [V3ImplyRule(**x) for x in stage1_implies], final_attrs)
    stat_res = annotate_graph_omission_stats(final_attrs, cand_graph, pool)
    phys_res = verify_graph_physical_truth(llm, cat_name, final_attrs, stat_res["annotated_gates"], tracker, pool=pool)

    verified_gates = phys_res["passed_gates"]
    rejected_gates = phys_res["rejected_gates"]
    implies_list = list(cand_graph.get("implies") or []) + list(phys_res["demoted_implies"])
    v_by_child = {g["child"]: g for g in verified_gates}
    parent_map = {g["child"]: g["parent"] for g in verified_gates}

    for a in final_attrs:
        nm = a["name"]
        if nm in v_by_child:
            g = v_by_child[nm]
            a["gated_by"] = {
                "parent": g["parent"],
                "when_in": g["when_in"],
                "explicit_false_values": g.get("explicit_false_values") or [],
                "fallback_value": g.get("fallback_value") or "不适用",
                "pruning_policy": g["pruning_policy"],
                "parent_often_omitted": g["parent_often_omitted"],
                "reverse_infer_parent": g["reverse_infer_parent"],
                "contradiction_rate": (g.get("stats_check") or {}).get("contradiction_rate", 0.0),
            }
        else:
            a.pop("gated_by", None)

    final_depths = [d for d in (_dag_node_depth(n, parent_map) for n in parent_map) if d is not None]
    attr_graph = {
        "gates": verified_gates,
        "implies": implies_list,
        "root_attrs": sorted(surviving_names - set(v_by_child.keys())),
        "gated_attrs": [g["child"] for g in verified_gates],
        "stats": {
            "gate_count": len(verified_gates),
            "imply_count": len(implies_list),
            "dropped_invalid": (cand_graph.get("stats") or {}).get("dropped_invalid", 0),
            "max_depth": max(final_depths) if final_depths else 0,
        },
        "verification": {
            "raw_gate_count": len(cand_graph.get("gates") or []),
            "phys_rejected_count": len(rejected_gates),
            "verified_gate_count": len(verified_gates),
            "parent_omitted_count": sum(1 for g in verified_gates if g.get("parent_often_omitted")),
            "standard_gate_count": sum(1 for g in verified_gates if g.get("pruning_policy") == "standard"),
            "explicit_false_gate_count": sum(1 for g in verified_gates if g.get("pruning_policy") == "explicit_false_only"),
            "rejected_gates": rejected_gates,
        },
    }

    # Auto-Gate 质量自检门禁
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
            1 for a in final_attrs if a["dim"] == "核心功能" and a["shape"] in ("numeric", "raw_size")
        ) == 0,
        "cert_in_material_eq_0": sum(
            1 for a in final_attrs
            if "材质" in a["name"] and not any(k in a["name"] for k in ("食品级", "安全"))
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
    vinfo = attr_graph["verification"]
    _emit(
        f"Step16 V4.0 按图谱骨架提取完成: Level0根={len(root_list)} · 最终={len(final_attrs)} "
        f"(自动晋升差异化={diff_auto_kept_cnt}) · 门控={vinfo['verified_gate_count']} "
        f"(标准={vinfo['standard_gate_count']}, 显式否定={vinfo['explicit_false_gate_count']}, 物理反例降级={vinfo['phys_rejected_count']}) · "
        f"记忆锁={dim_memory_hits}/{dim_memory_saved} · AutoGate={'PASS' if auto_gate['passed'] else 'FAIL'}"
    )
    attr_graph["review_todos"] = build_review_todo_items(final_attrs, attr_graph)
    return {
        "attrs": final_attrs,
        "auto_gate": auto_gate,
        "guardrail": tracker.as_dict(),
        "high_cov_kv_count": len(kv_info["high_cov_kv_keys"]),
        "stage1_root_count": len(root_list),
        "dim_memory_hits": dim_memory_hits,
        "dim_memory_saved": dim_memory_saved,
        "dropped_auto_rejected": dropped_auto_rejected,
        "dropped_low_cov": dropped_low_cov,
        "merge_splits_applied": merge_splits_applied,
        "counterexamples_mined": phys_res.get("counterexamples_mined", 0),
        "attr_graph": attr_graph,
    }


# ---------------------------------------------------------------------------
# 生产审核面板支持：0-LLM 高价值待办自动提炼 + 确定性图谱/属性修改应用器
# ---------------------------------------------------------------------------

def _name_bigrams(name: str) -> set[str]:
    s = re.sub(r"[\s·•/|,:：;；()（）\[\]【】\-_]+", "", str(name or "").strip().lower())
    if not s:
        return set()
    return {s} if len(s) == 1 else {s[i:i + 2] for i in range(len(s) - 1)}


def _name_dice(a: str, b: str) -> float:
    ba, bb = _name_bigrams(a), _name_bigrams(b)
    if not ba or not bb:
        return 0.0
    return (2.0 * len(ba & bb)) / (len(ba) + len(bb))


def build_review_todo_items(
    attrs: list[dict[str, Any]],
    attr_graph: dict[str, Any],
    max_items: int = 8,
) -> list[dict[str, Any]]:
    """0-LLM 自动提炼 3~8 条最高价值人工审核待办（全类目通用，零硬编码）：
    1. 覆盖率严重倒挂门控（parent_cov < 0.35 且 child_cov > 0.70，如 `是否可作餐盘 -> 形状`）；
    2. 同维度高字面相似属性对（如 `是否带支架` vs `是否带收纳支架`、`防卡粮结构` vs `防卡粮方式`）；
    3. 物理反例拦截或高反例率边缘门控（供人工快速确认是否保持独立）。
    """
    todos: list[dict[str, Any]] = []
    by_name = {str(a.get("name") or "").strip(): a for a in attrs if a.get("name")}
    gates = list((attr_graph or {}).get("gates") or [])

    # 1. 覆盖率倒挂门控（高优先）
    for idx, g in enumerate(gates, 1):
        p_nm = str(g.get("parent") or "").strip()
        c_nm = str(g.get("child") or "").strip()
        pa, ca = by_name.get(p_nm) or {}, by_name.get(c_nm) or {}
        p_cov = float(pa.get("full_cov") or 0.0)
        c_cov = float(ca.get("full_cov") or 0.0)
        if p_nm and c_nm and p_cov < 0.35 and c_cov >= 0.65:
            todos.append({
                "id": f"todo_inv_{idx}",
                "kind": "gate_inversion",
                "severity": "high",
                "title": f"「{c_nm}」挂在「{p_nm}」下可能过严，是否解除依赖？",
                "desc": f"「{c_nm}」覆盖率 {c_cov*100:.0f}% 远高于父项「{p_nm}」({p_cov*100:.0f}%)，若多数商品脱离「{p_nm}」也具备「{c_nm}」，建议解除依赖改为独立列。",
                "recommended": "unlink",
                "payload": {"parent": p_nm, "child": c_nm, "parent_cov": round(p_cov, 3), "child_cov": round(c_cov, 3)},
                "status": "pending",
                "resolution": "",
            })

    # 2. 同维度高字面相似属性对（防细碎重复列）
    names = [str(a.get("name") or "").strip() for a in attrs if a.get("name")]
    pair_idx = 0
    seen_pairs: set[tuple[str, str]] = set()
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            n1, n2 = names[i], names[j]
            if n1 in ("产品类型", "颜色") or n2 in ("产品类型", "颜色"):
                continue
            a1, a2 = by_name[n1], by_name[n2]
            if a1.get("dim") != a2.get("dim"):
                continue
            if (a1.get("shape") == "bool") != (a2.get("shape") == "bool"):
                continue
            # 排除明确不同物理部件
            if _is_cross_part_conflict(
                V4GraphAttrItem(name=n1, object=str(a1.get("object") or "整机"), aspect=str(a1.get("aspect") or n1), dim=str(a1.get("dim") or "结构与规格"), shape=str(a1.get("shape") or "single_enum")),
                V4GraphAttrItem(name=n2, object=str(a2.get("object") or "整机"), aspect=str(a2.get("aspect") or n2), dim=str(a2.get("dim") or "结构与规格"), shape=str(a2.get("shape") or "single_enum")),
            ):
                continue
            dice = _name_dice(n1, n2)
            # 去掉“是否带/是否”后的字面相似度
            s1 = re.sub(r"^(?:是否带|是否支持|是否可|是否)", "", n1)
            s2 = re.sub(r"^(?:是否带|是否支持|是否可|是否)", "", n2)
            core_dice = _name_dice(s1, s2)
            is_sub = min(len(s1), len(s2)) >= 2 and (s1 in s2 or s2 in s1)
            if max(dice, core_dice) >= 0.65 or is_sub:
                key = (min(n1, n2), max(n1, n2))
                if key in seen_pairs:
                    continue
                seen_pairs.add(key)
                pair_idx += 1
                keep_first = n1 if (float(a1.get("full_cov") or 0) >= float(a2.get("full_cov") or 0)) else n2
                drop_second = n2 if keep_first == n1 else n1
                todos.append({
                    "id": f"todo_pair_{pair_idx}",
                    "kind": "similar_pair",
                    "severity": "medium",
                    "title": f"「{keep_first}」与「{drop_second}」高度相似，保留两列还是合并？",
                    "desc": f"同属「{a1.get('dim')}」，覆盖率分别为 {float(by_name[keep_first].get('full_cov') or 0)*100:.0f}% 与 {float(by_name[drop_second].get('full_cov') or 0)*100:.0f}%；若含义重合建议合并成一列。",
                    "recommended": "merge",
                    "payload": {"a": keep_first, "b": drop_second, "dice": round(max(dice, core_dice), 2)},
                    "status": "pending",
                    "resolution": "",
                })

    # 3. 物理校验驳回的高关注边（仅展示前 2 条有原文反例线索的）
    rej_gates = list(((attr_graph or {}).get("verification") or {}).get("rejected_gates") or [])
    rej_cnt = 0
    for g in rej_gates:
        if not g.get("text_counterexamples"):
            continue
        p_nm, c_nm = str(g.get("parent") or "").strip(), str(g.get("child") or "").strip()
        if p_nm not in by_name or c_nm not in by_name:
            continue
        rej_cnt += 1
        todos.append({
            "id": f"todo_rej_{rej_cnt}",
            "kind": "rejected_gate",
            "severity": "low",
            "title": f"系统已解除「{p_nm} → {c_nm}」依赖，是否确认保持独立？",
            "desc": f"解除理由：{g.get('reject_reason') or '存在独立成立场景'}。如确认无误可保持独立，若确实强依赖可点重新挂载。",
            "recommended": "keep",
            "payload": {"parent": p_nm, "child": c_nm, "when_in": list(g.get("when_in") or ["是"])},
            "status": "pending",
            "resolution": "",
        })
        if rej_cnt >= 2:
            break

    return todos[:max_items]


def _would_create_cycle(gates: list[dict[str, Any]], parent: str, child: str) -> bool:
    if parent == child:
        return True
    p_map = {str(g.get("child") or ""): str(g.get("parent") or "") for g in gates if g.get("child") != child}
    p_map[child] = parent
    cur = parent
    seen = {child}
    while cur:
        if cur in seen:
            return True
        seen.add(cur)
        cur = p_map.get(cur, "")
    return False


def apply_graph_review_actions(
    attrs: list[dict[str, Any]],
    attr_graph: dict[str, Any],
    actions: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """确定性应用前端审核面板的操作序列（支持 unlink_gate / relink_gate / merge_attrs / delete_attr / update_attr / resolve_todo）。"""
    cur_attrs = [dict(a) for a in attrs]
    cur_graph = dict(attr_graph or {})
    gates = [dict(g) for g in (cur_graph.get("gates") or [])]
    todos = [dict(t) for t in (cur_graph.get("review_todos") or [])]

    def _sync_gated_by() -> None:
        g_by_child = {str(g.get("child") or ""): g for g in gates}
        for a in cur_attrs:
            nm = str(a.get("name") or "")
            if nm in g_by_child:
                g = g_by_child[nm]
                a["gated_by"] = {
                    "parent": g["parent"],
                    "when_in": list(g.get("when_in") or ["是"]),
                    "explicit_false_values": list(g.get("explicit_false_values") or []),
                    "fallback_value": g.get("fallback_value") or "不适用",
                    "pruning_policy": g.get("pruning_policy") or "standard",
                    "parent_often_omitted": bool(g.get("parent_often_omitted", False)),
                    "reverse_infer_parent": bool(g.get("reverse_infer_parent", False)),
                }
            else:
                a.pop("gated_by", None)

    for act in actions or []:
        op = str(act.get("op") or "").strip()
        if op == "unlink_gate":
            child = str(act.get("child") or "").strip()
            gates = [g for g in gates if str(g.get("child") or "") != child]
        elif op == "relink_gate":
            child = str(act.get("child") or "").strip()
            parent = str(act.get("parent") or "").strip()
            names_set = {str(a.get("name") or "") for a in cur_attrs}
            if child in names_set and parent in names_set and not _would_create_cycle(gates, parent, child):
                gates = [g for g in gates if str(g.get("child") or "") != child]
                pa = next((a for a in cur_attrs if a.get("name") == parent), {})
                p_shape = str(pa.get("shape") or "").strip()
                p_tvs = [str(v).strip() for v in (pa.get("typical_values") or []) if str(v).strip()]
                raw_wi = [str(v).strip() for v in (act.get("when_in") or []) if str(v).strip()]
                if raw_wi:
                    when_in = raw_wi
                elif p_shape == "bool":
                    when_in = ["是"]
                elif len(p_tvs) >= 2:
                    when_in = p_tvs[: min(2, len(p_tvs) - 1)]
                else:
                    when_in = p_tvs or ["是"]
                if p_shape == "bool":
                    explicit_false = ["否"] if when_in == ["是"] else ["是"]
                else:
                    when_cf = {v.casefold() for v in when_in}
                    explicit_false = [v for v in p_tvs if v.casefold() not in when_cf]
                gates.append({
                    "parent": parent,
                    "child": child,
                    "when_in": when_in,
                    "explicit_false_values": explicit_false,
                    "fallback_value": "不适用",
                    "pruning_policy": "standard",
                    "reason": "人工审核挂载",
                })
        elif op == "merge_attrs":
            keep_nm = str(act.get("keep") or "").strip()
            drop_nm = str(act.get("drop") or "").strip()
            if keep_nm and drop_nm and keep_nm != drop_nm:
                k_attr = next((a for a in cur_attrs if a.get("name") == keep_nm), None)
                d_attr = next((a for a in cur_attrs if a.get("name") == drop_nm), None)
                if k_attr and d_attr:
                    k_attr["aliases"] = sorted(set(k_attr.get("aliases") or []) | {drop_nm} | set(d_attr.get("aliases") or []))
                    k_attr["full_cov"] = max(float(k_attr.get("full_cov") or 0), float(d_attr.get("full_cov") or 0))
                    k_attr["modified"] = True
                    cur_attrs = [a for a in cur_attrs if a.get("name") != drop_nm]
                    new_gates = []
                    for g in gates:
                        if g.get("child") == drop_nm:
                            continue
                        if g.get("parent") == drop_nm:
                            if g.get("child") != keep_nm and not _would_create_cycle(new_gates, keep_nm, g.get("child")):
                                g = dict(g, parent=keep_nm)
                            else:
                                continue
                        new_gates.append(g)
                    gates = new_gates
        elif op == "delete_attr":
            nm = str(act.get("name") or "").strip()
            cur_attrs = [a for a in cur_attrs if a.get("name") != nm]
            gates = [g for g in gates if g.get("child") != nm and g.get("parent") != nm]
        elif op == "update_attr":
            nm = str(act.get("name") or "").strip()
            target = next((a for a in cur_attrs if a.get("name") == nm), None)
            if target:
                new_nm = str(act.get("new_name") or "").strip()
                if new_nm and new_nm != nm and not any(a.get("name") == new_nm for a in cur_attrs):
                    target["name"] = new_nm
                    for g in gates:
                        if g.get("child") == nm:
                            g["child"] = new_nm
                        if g.get("parent") == nm:
                            g["parent"] = new_nm
                if act.get("dim") in VALID_DIMS:
                    target["dim"] = act["dim"]
                if isinstance(act.get("hint"), str) and act["hint"].strip():
                    target["hint"] = act["hint"].strip()
                target["modified"] = True
        todo_id = str(act.get("todo_id") or "").strip()
        if todo_id:
            for t in todos:
                if t.get("id") == todo_id:
                    t["status"] = "resolved"
                    t["resolution"] = str(act.get("resolution") or op)

    _sync_gated_by()
    cur_graph["gates"] = gates
    cur_graph["review_todos"] = todos
    return cur_attrs, cur_graph


_NON_PHYSICAL_GATE_PARENTS: set[str] = {
    "产品类型", "颜色", "风格", "适用场景", "适用人群", "适用食材", "主体材质",
}


def _is_eligible_strong_gate_parent(attr: dict[str, Any]) -> bool:
    """判断单个属性是否适合作为步骤 17 物理/技术强依赖的父节点（单一真源）。"""
    if not isinstance(attr, dict):
        return False
    nm = str(attr.get("name") or "").strip()
    if not nm or nm in _NON_PHYSICAL_GATE_PARENTS:
        return False
    shape = str(attr.get("shape") or "").strip()
    if shape in ("numeric", "raw_size"):
        return False
    dim = str(attr.get("dim") or "").strip()
    return (
        shape == "bool"
        or dim in ("技术方案", "核心功能")
        or (not dim and shape in ("single_enum", "multi_enum"))
    )


def eligible_strong_gate_parents(spec_attrs: list[dict[str, Any]]) -> list[str]:
    """返回可作为物理/技术强依赖父节点的属性名列表。"""
    out: list[str] = []
    seen: set[str] = set()
    for a in (spec_attrs or []):
        if _is_eligible_strong_gate_parent(a):
            nm = str(a.get("name") or "").strip()
            if nm and nm not in seen:
                seen.add(nm)
                out.append(nm)
    return out


def select_strong_physical_gates(
    spec_attrs: list[dict[str, Any]],
    graph_data: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """从图谱或属性规格中筛选可安全注入步骤 17 的物理/技术强依赖边（单一真源）。

    规则：
    1. 过滤 `parent == "产品类型"` 的宽泛门控边（避免在关键属性标注阶段反向依赖未定型的产品类型）；
    2. 过滤非物理/非技术类父属性（颜色/风格/材质/适用场景等）与数值/尺寸列；
    3. 校核 `when_in` 必须归属父属性自身典型取值且为真子集，否则视为脏边过滤。
    """
    by_name: dict[str, dict[str, Any]] = {
        str(a.get("name") or "").strip(): a
        for a in (spec_attrs or [])
        if isinstance(a, dict) and str(a.get("name") or "").strip()
    }

    raw_gates: list[dict[str, Any]] = []
    if isinstance(graph_data, dict) and isinstance(graph_data.get("gates"), list):
        raw_gates = [g for g in graph_data["gates"] if isinstance(g, dict)]
    else:
        for a in (spec_attrs or []):
            if not isinstance(a, dict):
                continue
            gb = a.get("gated_by")
            ch_nm = str(a.get("name") or "").strip()
            if isinstance(gb, dict) and ch_nm and str(gb.get("parent") or "").strip():
                raw_gates.append({"child": ch_nm, **gb})

    stats = {
        "total": len(raw_gates),
        "kept": 0,
        "filtered_product_type": 0,
        "filtered_non_physical": 0,
        "filtered_dirty_when": 0,
    }
    kept: list[dict[str, Any]] = []
    seen_children: set[str] = set()

    for g in raw_gates:
        pa_nm = str(g.get("parent") or "").strip()
        ch_nm = str(g.get("child") or "").strip()
        if not pa_nm or not ch_nm or pa_nm == ch_nm or pa_nm not in by_name or ch_nm not in by_name:
            stats["filtered_non_physical"] += 1
            continue
        if ch_nm in seen_children:
            continue
        if pa_nm == "产品类型":
            stats["filtered_product_type"] += 1
            continue

        pa = by_name[pa_nm]
        p_shape = str(pa.get("shape") or "").strip()
        if not _is_eligible_strong_gate_parent(pa):
            stats["filtered_non_physical"] += 1
            continue

        raw_when = [str(x).strip() for x in (g.get("when_in") or []) if str(x).strip()]
        raw_false = [str(x).strip() for x in (g.get("explicit_false_values") or []) if str(x).strip()]

        if p_shape == "bool":
            valid_when = list(dict.fromkeys(x for x in raw_when if x in ("是", "否")))
            if not valid_when or len(valid_when) >= 2:
                stats["filtered_dirty_when"] += 1
                continue
            false_vals = ["否"] if valid_when[0] == "是" else ["是"]
        else:
            p_tvs = [str(v).strip() for v in (pa.get("typical_values") or []) if str(v).strip()]
            pt_tvs = {
                str(v).strip()
                for v in ((by_name.get("产品类型") or {}).get("typical_values") or [])
                if str(v).strip()
            }
            if p_tvs:
                p_tv_map = {v.casefold(): v for v in p_tvs}
                valid_when = list(dict.fromkeys(p_tv_map[x.casefold()] for x in raw_when if x.casefold() in p_tv_map))
                if not valid_when or len(valid_when) >= len(p_tvs):
                    stats["filtered_dirty_when"] += 1
                    continue
                when_cf = {v.casefold() for v in valid_when}
                false_vals = list(dict.fromkeys(
                    p_tv_map[x.casefold()]
                    for x in raw_false
                    if x.casefold() in p_tv_map and x.casefold() not in when_cf
                ))
                if not false_vals:
                    false_vals = [v for v in p_tvs if v.casefold() not in when_cf]
                if not false_vals or len(false_vals) >= len(p_tvs):
                    stats["filtered_dirty_when"] += 1
                    continue
            else:
                if not raw_when or all(x in ("是", "否") for x in raw_when) or (pt_tvs and (set(raw_when) & pt_tvs)):
                    stats["filtered_dirty_when"] += 1
                    continue
                valid_when = list(dict.fromkeys(raw_when))
                false_vals = list(dict.fromkeys(x for x in raw_false if x not in valid_when))
                if not false_vals:
                    stats["filtered_dirty_when"] += 1
                    continue

        seen_children.add(ch_nm)
        kept.append({
            "parent": pa_nm,
            "child": ch_nm,
            "when_in": valid_when,
            "explicit_false_values": false_vals,
            "fallback_value": str(g.get("fallback_value") or "不适用").strip() or "不适用",
            "reverse_infer_parent": bool(g.get("reverse_infer_parent", False)),
            "reason": str(g.get("reason") or "").strip(),
        })

    stats["kept"] = len(kept)
    return kept, stats


run_v4_graph_extract = run_v40_graph_extract
