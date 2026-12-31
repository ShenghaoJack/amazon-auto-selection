"""14.6 单段规则逐月销量估算与 12 个月独立工作簿、审计记录导出。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import math
import os
import re
import statistics
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

import openpyxl
import pandas as pd

from core.mcp import MCPClient, _marketplace
from core.traffic_fields import classify_lifecycle, parse_listed_date_local, parse_monthly_sales_min
from steps.step14_traffic_split import (
    Step14TrafficSplit,
    _clean_mcp_str,
    _find_buybox_col,
    _is_amazon_seller,
    _norm_images,
    _positive_price,
    _price_cols_in,
)
from tools.brand_monthly_split.config import (
    ALGORITHM_VERSION,
    SPLIT_FILENAME,
    norm_asin,
    parse_reference_date,
    read_json,
    to_float,
    write_json_atomic,
)

TIER_BANDS = [
    50, 100, 200, 300, 400, 500, 600, 700, 800, 900,
    1000, 2000, 3000, 4000, 5000, 6000, 7000, 8000, 9000,
    10000, 20000, 30000, 40000, 50000,
]
# 2026-12-29(用户确认): 50+→75, 100+→150, 200+→250, 500+→750([500,1000)), 1000+→1500
TIER_BAND_UPPER = {500: 1000}
TIER_MID = {50: 75, 100: 150, 200: 250, 500: 750, 1000: 1500}
UNTIERED_LOW_SALES_CAP = 49
SINGLE_UNTIERED_SALES_CAP = 25
DEFAULT_PARENT_SALES_CONCURRENCY = 3
MAX_PARENT_SALES_CONCURRENCY = 6
DEFAULT_PARENT_SALES_MIN_INTERVAL = 1.58  # 卖家精灵 asin_sales_trend 实测每分钟上限 40 次，平滑控速 ~38次/分避免 429
_RATE_LIMIT_BASE_SECONDS = 5.0


def _tier_band_midpoint(tier_num: float) -> tuple[int, int, int]:
    """返回子体销量档位 (>=50) 对应的区间 [下限, 上限) 与代表中点。"""
    lo = float(tier_num)
    lo_int = int(lo)
    hi = float(TIER_BAND_UPPER[lo_int]) if lo_int in TIER_BAND_UPPER else next(
        (float(b) for b in TIER_BANDS if b > lo), lo * 2
    )
    mid = int(TIER_MID.get(lo_int) or round((lo + hi) / 2))
    return lo_int, int(hi), mid


def _build_tier_ruler_indexes(
    families_by_month: dict,
    months: list[str],
    *,
    tier_mapping: dict[str, float] | None = None,
) -> dict:
    """预扫全周期：建立各变体历史档位表，以及同父体/同月全类目的「件/流量词」中位标尺（仅用档位+流量双全记录）。"""
    asin_tier_months: dict[str, dict[str, int]] = {}
    parent_rulers: dict[str, list[float]] = {}
    cat_month_ratios: dict[str, list[float]] = {}
    all_cat_ratios: list[float] = []

    for m in months:
        for pa, fam in (families_by_month.get(m) or {}).items():
            ps = _unify_family_metrics(fam)
            dual_sales = 0.0
            dual_traffic = 0.0
            for ch in fam.get("children") or []:
                asin = str(ch.get("asin") or "").strip()
                if not asin:
                    continue
                t_num, _ = parse_sales_tier(ch.get("child_sales_tier_raw"), tier_mapping=tier_mapping)
                if t_num is None or float(t_num) < 50:
                    continue
                _, _, mid = _tier_band_midpoint(float(t_num))
                asin_tier_months.setdefault(asin, {})[m] = mid
                if ps is None or ps <= 0:
                    continue
                tr = to_float(ch.get("traffic_count"))
                if tr is not None and tr > 0:
                    dual_sales += float(mid)
                    dual_traffic += float(tr)
                    ratio = float(mid) / float(tr)
                    cat_month_ratios.setdefault(m, []).append(ratio)
                    all_cat_ratios.append(ratio)
            if dual_traffic > 0:
                parent_rulers.setdefault(pa, []).append(dual_sales / dual_traffic)

    return {
        "asin_tier_months": asin_tier_months,
        "parent_ruler_median": {pa: statistics.median(vals) for pa, vals in parent_rulers.items() if vals},
        "cat_month_ruler": {m: statistics.median(vals) for m, vals in cat_month_ratios.items() if vals},
        "cat_global_ruler": statistics.median(all_cat_ratios) if all_cat_ratios else None,
    }


DEFAULT_PROCESSED_COLUMNS = [
    "父ASIN", "变体ASIN", "标题", "五点描述", "主图", "图片链接",
    "品牌", "价格", "月销量", "流量词", "流量词数", "流量占比",
    "变体月销量", "变体月销额", "评分", "商品标题", "配送方式", "上架时间",
    "上架天数", "新老品", "变体数",
]

_TIER_K_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*k\s*\+?$", re.I)
_TIER_PLUS_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*\+$")
_TIER_LT_RE = re.compile(r"^<\s*([0-9]+(?:\.[0-9]+)?)$")


def parse_sales_tier(raw, *, tier_mapping: dict[str, float] | None = None) -> tuple[float | None, str]:
    """解析卖家精灵子体销量档位（支持精确数、50+/100+/300+/1K+/2K+/<50 及自定义映射）。"""
    if raw is None or isinstance(raw, bool):
        return None, ""
    if isinstance(raw, (int, float)):
        f = float(raw)
        if f != f or f < 0:
            return None, ""
        return f, str(int(f) if f.is_integer() else f)

    s = str(raw).strip().replace(",", "")
    if not s or s.lower() in ("nan", "none", "null", "na", "n/a", "-", "--"):
        return None, ""

    if tier_mapping:
        for k, v in tier_mapping.items():
            if k.strip().casefold() == s.casefold():
                return float(v), s

    m_lt = _TIER_LT_RE.match(s)
    if m_lt:
        return float(m_lt.group(1)) * 0.5, s

    m_k = _TIER_K_RE.match(s)
    if m_k:
        return float(m_k.group(1)) * 1000.0, s

    m_p = _TIER_PLUS_RE.match(s)
    if m_p:
        return float(m_p.group(1)), s

    num = to_float(s)
    if num is not None and num >= 0:
        return num, s
    return None, s


def largest_remainder_round(allocations: list[float], target_total: int) -> list[int]:
    """最大余数法取整：确保 sum(结果) == target_total，且单调稳定。"""
    if not allocations:
        return []
    floors = [int(math.floor(max(0.0, x))) for x in allocations]
    diff = int(target_total) - sum(floors)
    if diff <= 0:
        return floors
    rems = sorted(
        [(round(max(0.0, allocations[i]) - floors[i], 12), -i, i) for i in range(len(allocations))],
        reverse=True,
    )
    for k in range(min(diff, len(rems))):
        floors[rems[k][2]] += 1
    return floors


def _save_wb_atomic(wb: openpyxl.Workbook, path: Path) -> Path:
    """原子保存; 目标文件被 Excel 占用时改存带时间戳的副本(不阻断流程)。

    2026-12-09(实测): 用户开着成品 xlsx 时, Windows 不允许 os.replace 覆盖 →
    `PermissionError: [WinError 5]` 直接把整个 14.6 判失败。现在改为重试几次,
    仍被占用就落到 `<名字>-YYYYmmdd-HHMMSS.xlsx` 并返回实际路径, 由调用方记日志。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    os.close(fd)
    try:
        wb.save(tmp)
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                os.replace(tmp, path)
                return path
            except PermissionError as exc:
                last_err = exc
                time.sleep(1.5 * (attempt + 1))
        alt = path.with_name(f"{path.stem}-{time.strftime('%Y%m%d-%H%M%S')}{path.suffix}")
        os.replace(tmp, alt)
        return alt
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def estimate_family_month(
    children: list[dict],
    parent_sales: float | None,
    *,
    month: str = "",
    parent_asin: str = "",
    expected_variant_count: int | None = None,
    ruler_indexes: dict | None = None,
    member_completeness: str = "complete",
    tier_mapping: dict[str, float] | None = None,
    reconcile_records: list[dict] | None = None,
    # 兼容旧调用方入参（已彻底移除旧 30/70 权重初算，保留参数签名避免报错）
    traffic_weight: float | None = None,
    tier_weight: float | None = None,
) -> dict:
    """单段式规则计算同父体单月子体销量（彻底移除旧 30/70 初算）。

    规则（只看当月子体销量，不跨月参考历史占比）：
    1) 父体销量缺失(None) → 排除并记录 excluded_missing_parent_sales；
    2) 父体销量 <= 0 → 所有子体输出 0 并保留行；
    3) 单变体且无有效档位(<50/空) → min(父体月销, 25)；
    4) 有有效档位(>=50)的变体 → 一律直接取档位中点（50+→75、100+→150、200+→250、500+→750、1000+→1500 等）；
    5) 无有效档位的多变体（含混档组与全无档位多变体组）：
       - 有档位合计 >= 父体月销时，全部置 0；
       - 无流量词（双空）→ 当月直接置 0（全周期全 0 自动从主表剔除）；
       - 有流量词 → 按「同组当月 → 同父体历史中位 → 同月全类目中位 → 全局全类目中位」双全标尺换算，
         单变体一律封顶 49（极端无任何标尺时按组内流量占比分摊父体余量并封顶 49）；
       - 所有无档位变体合计不超过父体剩余销量，超出按比例最大余数法缩回，差额记入父体级审计。
    """
    if not children:
        return {"rows": [], "audit": [], "status": "no_valid_children"}

    n = len(children)
    parsed_tiers = [parse_sales_tier(c.get("child_sales_tier_raw"), tier_mapping=tier_mapping) for c in children]
    traffics = [to_float(c.get("traffic_count")) for c in children]

    if parent_sales is None:
        audits = []
        for i, c in enumerate(children):
            t_num, t_norm = parsed_tiers[i]
            audits.append({
                "asin": c["asin"],
                "traffic_raw": traffics[i],
                "tier_raw": t_norm,
                "tier_numeric": t_num,
                "tier_month": c.get("tier_month", ""),
                "is_tier_cross_month_proxy": bool(c.get("is_tier_cross_month_proxy")),
                "final_sales": None,
                "final_share": 0.0,
                "member_completeness": member_completeness,
                "status": "excluded_missing_parent_sales",
                "confidence": "none",
            })
        return {"rows": [], "audit": audits, "status": "missing_parent_sales"}

    p_float = max(0.0, float(parent_sales))
    p_int = int(round(p_float))
    conf_prefix = "conditional_incomplete|" if member_completeness == "incomplete" else ""

    if p_int <= 0:
        main_rows: list[dict] = []
        audits: list[dict] = []
        for i, c in enumerate(children):
            t_num, t_norm = parsed_tiers[i]
            conf = f"{conf_prefix}exact_zero|parent_zero"
            row_item = dict(c)
            row_item.update({
                "share": 0.0,
                "estimated_sales": 0,
                "tier_raw": t_norm,
                "tier_numeric": t_num,
                "mode_tag": "parent_zero",
                "confidence": conf,
                "member_completeness": member_completeness,
            })
            main_rows.append(row_item)
            audits.append({
                "asin": c["asin"],
                "traffic_raw": traffics[i],
                "tier_raw": t_norm,
                "tier_numeric": t_num,
                "tier_month": c.get("tier_month", ""),
                "is_tier_cross_month_proxy": bool(c.get("is_tier_cross_month_proxy")),
                "final_sales": 0,
                "final_share": 0.0,
                "member_completeness": member_completeness,
                "status": "kept_zero_sales|parent_zero",
                "confidence": conf,
            })
        return {"rows": main_rows, "audit": audits, "status": "parent_zero"}

    idx_info = ruler_indexes or {}
    parent_ruler_median: dict[str, float] = idx_info.get("parent_ruler_median") or {}
    cat_month_ruler: dict[str, float] = idx_info.get("cat_month_ruler") or {}
    cat_global_ruler: float | None = idx_info.get("cat_global_ruler")

    tiered_idxs: list[int] = []
    untiered_idxs: list[int] = []
    tier_meta: dict[int, tuple[int, int, int]] = {}
    for i, (t_num, _t_norm) in enumerate(parsed_tiers):
        if t_num is not None and float(t_num) >= 50:
            tiered_idxs.append(i)
            tier_meta[i] = _tier_band_midpoint(float(t_num))
        else:
            untiered_idxs.append(i)

    final_sales_list = [0] * n
    conf_tags = [""] * n
    ruler: float | None = None
    ruler_source = "none"
    capped_by_parent = False
    untiered_exhausted = False
    record_audit_event = False
    audit_note = ""

    if not tiered_idxs and n == 1:
        # 单变体无有效档位：维持封顶 25（<=25 保留父体月销）
        if p_int > SINGLE_UNTIERED_SALES_CAP:
            final_sales_list[0] = SINGLE_UNTIERED_SALES_CAP
            conf_tags[0] = "low_estimated|single_untiered_cap25"
            mode_tag = "single_untiered_cap25"
            record_audit_event = True
            audit_note = "单变体无子体销量档位（或<50），直接取25"
        else:
            final_sales_list[0] = p_int
            conf_tags[0] = "low_estimated|single_untiered_keep"
            mode_tag = "single_untiered_keep"
    else:
        # 1. 有档位变体直接取档位中点
        for i in tiered_idxs:
            _lo, _hi, mid = tier_meta[i]
            final_sales_list[i] = mid
            conf_tags[i] = "high|tier_midpoint"

        tiered_sum = sum(final_sales_list[i] for i in tiered_idxs)
        rem_budget = max(0, p_int - tiered_sum)

        # 2. 无档位变体（混档组或全无档位多变体组统一口径）
        if untiered_idxs:
            if rem_budget <= 0:
                untiered_exhausted = True
                for i in untiered_idxs:
                    final_sales_list[i] = 0
                    conf_tags[i] = "low_estimated|untiered_parent_exhausted_zero"
            else:
                untiered_traffics = [traffics[i] for i in untiered_idxs]
                pos_tr_sum = sum(float(tr) for tr in untiered_traffics if tr is not None and tr > 0)
                if pos_tr_sum > 0:
                    dual_sales = 0.0
                    dual_traffic = 0.0
                    for i in tiered_idxs:
                        tr = traffics[i]
                        if tr is not None and tr > 0:
                            dual_sales += float(final_sales_list[i])
                            dual_traffic += float(tr)
                    if dual_traffic > 0:
                        ruler = dual_sales / dual_traffic
                        ruler_source = "group_ruler"
                    elif parent_asin in parent_ruler_median:
                        ruler = float(parent_ruler_median[parent_asin])
                        ruler_source = "parent_hist_ruler"
                    elif month in cat_month_ruler:
                        ruler = float(cat_month_ruler[month])
                        ruler_source = "cat_month_ruler"
                    elif cat_global_ruler is not None:
                        ruler = float(cat_global_ruler)
                        ruler_source = "cat_global_ruler"

                raw_untiered: list[float] = []
                tags_untiered: list[str] = []
                for pos, i in enumerate(untiered_idxs):
                    tr = untiered_traffics[pos]
                    if tr is None or tr <= 0:
                        est = 0.0
                        tag = "low_estimated|untiered_no_traffic_zero"
                    elif ruler is not None:
                        est = float(tr) * ruler
                        level = "medium_ruler" if ruler_source in ("group_ruler", "parent_hist_ruler") else "low_estimated"
                        tag = f"{level}|{ruler_source}"
                        if est > UNTIERED_LOW_SALES_CAP:
                            est = float(UNTIERED_LOW_SALES_CAP)
                            tag += "|untiered_cap49"
                    else:
                        # 极端兜底：全类目无任何双全标尺时，按组内流量占比分摊余量并封顶 49
                        est = rem_budget * (float(tr) / pos_tr_sum) if pos_tr_sum > 0 else 0.0
                        tag = "low_estimated|traffic_fallback"
                        if est > UNTIERED_LOW_SALES_CAP:
                            est = float(UNTIERED_LOW_SALES_CAP)
                            tag += "|untiered_cap49"
                    raw_untiered.append(max(0.0, est))
                    tags_untiered.append(tag)

                raw_sum = sum(raw_untiered)
                if raw_sum > rem_budget and raw_sum > 0:
                    scaled = [x * (rem_budget / raw_sum) for x in raw_untiered]
                    final_untiered = largest_remainder_round(scaled, rem_budget)
                    capped_by_parent = True
                else:
                    final_untiered = [int(round(x)) for x in raw_untiered]
                    capped_by_parent = False

                for pos, i in enumerate(untiered_idxs):
                    final_sales_list[i] = int(final_untiered[pos])
                    tag = tags_untiered[pos]
                    if capped_by_parent and raw_untiered[pos] > 0:
                        tag += "|parent_rem_scaled"
                    conf_tags[i] = tag

        final_sum = sum(final_sales_list)
        gap = p_int - final_sum
        if not tiered_idxs:
            mode_tag = "untiered_all_zero" if final_sum == 0 else "untiered_ruler"
        elif not untiered_idxs:
            mode_tag = "tier_anchored"
        else:
            mode_tag = "tier_and_ruler"

        if gap != 0 or capped_by_parent or untiered_exhausted or not tiered_idxs:
            record_audit_event = True
            exp_cnt = int(expected_variant_count) if expected_variant_count else n
            if not tiered_idxs:
                if final_sum == 0:
                    audit_note = "全组无档位且无流量，当月未分配（全周期均0的变体自动从主表剔除）"
                elif capped_by_parent:
                    audit_note = "全无档位多变体组按标尺换算超出父体月销，已按比例缩回父体余量"
                elif gap > 0 and n >= exp_cnt:
                    audit_note = "全无档位多变体组按标尺换算并封顶49，剩余正差额未强行分摊"
                elif gap > 0:
                    audit_note = "全无档位多变体组按标尺换算并封顶49（含表外/未捕获兄弟变体差额）"
                else:
                    audit_note = "全无档位多变体组按标尺换算（有流量封顶49，无流量置0）"
            elif untiered_exhausted and gap < 0:
                audit_note = "有档位变体合计高于父体月销，无档位变体置0（仅保留有档位变体）"
            elif untiered_exhausted:
                audit_note = "有档位变体合计已满父体月销，无档位变体置0"
            elif gap > 0 and n >= exp_cnt:
                audit_note = "完整家族仍存在正未分配差额（可能父体月销与子体档位口径冲突）"
            elif gap > 0:
                audit_note = "表外/未捕获兄弟变体差额"
            elif gap < 0:
                audit_note = "有档位变体中点和高于父体月销"
            elif capped_by_parent:
                audit_note = "无档位估算超出父体剩余销量，已按比例缩回父体余量"

    main_rows = []
    audits = []
    any_proxy = any(bool(c.get("is_tier_cross_month_proxy")) for c in children)
    for i, c in enumerate(children):
        t_num, t_norm = parsed_tiers[i]
        sales_i = int(final_sales_list[i])
        share_i = round(sales_i / p_float, 6) if p_float > 0 else 0.0
        conf = f"{conf_prefix}{conf_tags[i]}" if conf_tags[i] else conf_prefix.rstrip("|")
        if c.get("is_tier_cross_month_proxy") or (any_proxy and bool(tiered_idxs)):
            conf = f"{conf}|cross_month_tier_proxy" if conf else "cross_month_tier_proxy"

        status_i = f"kept_zero_sales|{mode_tag}" if sales_i <= 0 else f"kept|{mode_tag}"
        row_item = dict(c)
        row_item.update({
            "share": share_i,
            "estimated_sales": sales_i,
            "tier_raw": t_norm,
            "tier_numeric": t_num,
            "mode_tag": mode_tag,
            "confidence": conf,
            "member_completeness": member_completeness,
        })
        main_rows.append(row_item)
        audits.append({
            "asin": c["asin"],
            "traffic_raw": traffics[i],
            "tier_raw": t_norm,
            "tier_numeric": t_num,
            "tier_month": c.get("tier_month", ""),
            "is_tier_cross_month_proxy": bool(c.get("is_tier_cross_month_proxy")),
            "final_sales": sales_i,
            "final_share": share_i,
            "member_completeness": member_completeness,
            "status": status_i,
            "confidence": conf,
        })

    if reconcile_records is not None and record_audit_event:
        final_sum = sum(final_sales_list)
        exp_cnt = int(expected_variant_count) if expected_variant_count else n
        reconcile_records.append({
            "month": month,
            "parent_asin": parent_asin,
            "parent_sales": p_int,
            "n_members": n,
            "expected_variant_count": exp_cnt,
            "tiered_count": len(tiered_idxs),
            "untiered_count": len(untiered_idxs),
            "ruler_source": ruler_source,
            "ruler_value": round(ruler, 4) if ruler is not None else None,
            "final_sum": final_sum,
            "unallocated_gap": p_int - final_sum,
            "share_sum": round(sum(float(item["share"]) for item in main_rows), 6),
            "note": audit_note,
        })

    return {"rows": main_rows, "audit": audits, "status": mode_tag}


_STATIC_FALLBACK_COLS = (
    "SKU", "详细参数", "品牌链接", "亮点", "商品详情页链接", "商品主图",
    "类目路径", "大类目", "小类目",
    "商品重量", "商品重量（单位换算）", "商品尺寸", "商品尺寸（单位换算）",
    "包装重量", "包装重量（单位换算）", "包装尺寸", "包装尺寸（单位换算）", "包装尺寸分段",
)


def _excel_cell(val):
    if val is None or val is pd.NA:
        return None
    if isinstance(val, float) and math.isnan(val):
        return None
    if isinstance(val, str) and val.strip() == "":
        return ""
    return val


def _num_or_int(val):
    f = to_float(val)
    if f is None:
        return None
    return int(f) if float(f).is_integer() else f


def _format_child_sales(raw):
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        f = float(raw)
        if not math.isfinite(f):
            return None
        return int(f) if f.is_integer() else f
    s = str(raw).strip()
    if not s or s.lower() in ("nan", "none", "null", "na", "n/a", "-", "--"):
        return None
    if re.fullmatch(r"\d+(?:\.0+)?", s):
        return int(float(s))
    return s


def _month_ord(m: str) -> int:
    try:
        y, mo = str(m).strip().split("-")[:2]
        return int(y) * 12 + int(mo)
    except Exception:
        return 0


def _build_cross_month_indexes(families_by_month: dict, site: str) -> tuple[dict, dict, dict]:
    """从 12 个月快照构建按距离排序的跨月兜底索引（价格、物流/上架时间、静态目录属性）。"""
    price_idx: dict[str, list[tuple[str, float]]] = {}
    logistics_idx: dict[str, list[tuple[str, dict]]] = {}
    static_idx: dict[str, dict] = {}

    for m, mf in (families_by_month or {}).items():
        if not isinstance(mf, dict):
            continue
        for fam in mf.values():
            for ch in fam.get("children") or []:
                asin = norm_asin(ch.get("asin"))
                if not asin:
                    continue
                for p_cand in (ch.get("price"), ch.get("价格($)"), ch.get("价格"), ch.get("prime价格($)")):
                    pv = _positive_price(p_cand, site)
                    if pv is not None:
                        price_idx.setdefault(asin, []).append((m, float(pv)))
                        break
                bb = _clean_mcp_str(ch.get("BuyBox卖家"))
                nat = _clean_mcp_str(ch.get("卖家所属地"))
                ful = _clean_mcp_str(ch.get("delivery") or ch.get("配送方式"))
                _dt, l_iso = parse_listed_date_local(ch.get("listed_date") or ch.get("listed_raw") or ch.get("上架时间"))
                if bb or nat or ful or l_iso:
                    logistics_idx.setdefault(asin, []).append((m, {
                        "BuyBox卖家": bb,
                        "卖家所属地": nat,
                        "配送方式": ful,
                        "上架时间": l_iso,
                    }))
                st_slot = static_idx.setdefault(asin, {})
                for col in _STATIC_FALLBACK_COLS:
                    val = ch.get(col)
                    if val not in (None, "") and st_slot.get(col) in (None, ""):
                        st_slot[col] = val
    return price_idx, logistics_idx, static_idx


def _unify_family_metrics(fam: dict) -> float | None:
    """对齐步骤14 _unify_sales / _unify_ratings：同父体组内取最大有效月销量、评分与评分数。"""
    children = fam.get("children") or []
    sales_cands = []
    ps_top = to_float(fam.get("parent_monthly_sales"))
    if ps_top is not None and ps_top >= 0:
        sales_cands.append(ps_top)
    rating_cands = []
    rcnt_cands = []
    for ch in children:
        sv = to_float(ch.get("monthly_sales") if ch.get("monthly_sales") not in (None, "") else ch.get("月销量"))
        if sv is not None and sv >= 0:
            sales_cands.append(sv)
        rv = to_float(ch.get("rating") if ch.get("rating") not in (None, "") else ch.get("评分"))
        if rv is not None and 0 <= rv <= 5:
            rating_cands.append(rv)
        rcv = to_float(ch.get("评分数"))
        if rcv is not None and rcv >= 0 and rcv % 1 == 0:
            rcnt_cands.append(int(rcv))

    unified_sales = max(sales_cands, default=None)
    unified_rating = max(rating_cands) if rating_cands else None
    unified_rcnt = max(rcnt_cands) if rcnt_cands else None
    if unified_sales is not None:
        fam["parent_monthly_sales"] = unified_sales
    for ch in children:
        if unified_sales is not None:
            ch["monthly_sales"] = unified_sales
        if unified_rating is not None:
            ch["rating"] = unified_rating
            ch["评分"] = unified_rating
        if unified_rcnt is not None:
            ch["评分数"] = unified_rcnt
    return unified_sales


def _build_raw_month_row(
    item: dict,
    fam: dict,
    *,
    month: str,
    columns: list[str],
    price_main_col: str,
    price_prime_col: str | None,
    enrichment: dict | None,
    cross_price: dict[str, list[tuple[str, float]]],
    cross_logistics: dict[str, list[tuple[str, dict]]],
    cross_static: dict[str, dict],
    site: str,
) -> dict:
    """组装单行步骤14口径明细（先保留原始列与步骤10/14全量补齐，再交由月表清洗）。"""
    asin = norm_asin(item.get("asin"))
    pa = fam["parent_asin"]
    enr_all = enrichment or {}
    enr_asin = (enr_all.get("by_asin") or {}).get(asin) or {}
    p_imgs = (enr_all.get("parent_images") or {}).get(pa) or []
    p_aplus = (enr_all.get("parent_aplus") or {}).get(pa) or []
    p_brand = (enr_all.get("parent_brand") or {}).get(pa) or ""

    # 1. 卖家精灵原始扩展列底表（静态跨月兜底 -> 当月明细覆盖）
    row: dict = {}
    for k, v in (cross_static.get(asin) or {}).items():
        if v not in (None, ""):
            row[k] = v
    for k, v in item.items():
        if k in ("tags", "标签"):
            continue
        if v not in (None, ""):
            row[k] = v

    # 2. 标题与完整五点描述（优先步骤10/14完整文本，不被400字旧缓存覆盖）
    title_best = (
        str(enr_asin.get("title") or "").strip()
        or str(item.get("title") or "").strip()
        or str(item.get("ss_title") or "").strip()
    )
    ss_title = str(item.get("ss_title") or item.get("商品标题") or item.get("title") or "").strip()

    item_bullets = str(item.get("bullets") or "").strip()
    enr_bullets = str(enr_asin.get("bullets") or "").strip()
    bullets_best = enr_bullets if len(enr_bullets) >= len(item_bullets) else item_bullets
    if not bullets_best:
        bullets_best = str(enr_asin.get("highlights") or item.get("highlights") or item.get("亮点") or "").strip()

    # 3. 图片链接 / 主图 / A+图片链接 / 来源ASIN / 文本来源
    imgs_item = _norm_images(item.get("image_urls") or item.get("main_image"))
    imgs_enr = list(enr_asin.get("images") or [])
    imgs = imgs_enr if len(imgs_enr) >= len(imgs_item) else imgs_item
    if not imgs and p_imgs:
        imgs = list(p_imgs)
    if not imgs:
        imgs = _norm_images(row.get("商品主图") or enr_asin.get("main_image"))
    image_links = ", ".join(imgs)
    main_img = imgs[0] if imgs else str(row.get("商品主图") or enr_asin.get("main_image") or "").strip()

    aplus_item = [u for u in (x.strip() for x in re.split(r"[;,\s]+", str(item.get("aplus_images") or ""))) if u]
    aplus_enr = list(enr_asin.get("aplus_images") or [])
    aplus = aplus_enr if len(aplus_enr) >= len(aplus_item) else aplus_item
    if not aplus and p_aplus:
        aplus = list(p_aplus)
    aplus_str = ";".join(aplus)

    src_asin = str(enr_asin.get("source_asin") or item.get("input_asin") or "").strip() or asin
    rel_src = str(item.get("relation_source") or "")
    text_src = str(enr_asin.get("text_source") or "").strip()
    if not text_src:
        text_src = "自有" if (enr_bullets or ("step10" in rel_src)) else ("卖家精灵" if bullets_best else "")

    # 4. 品牌清洗（SS品牌 -> 14.3页品牌 -> 步骤10/14 -> 目标品牌 -> 未知）
    brand_val = ""
    for b_cand in (
        row.get("品牌"),
        item.get("brand"),
        item.get("page_brand"),
        enr_asin.get("brand"),
        p_brand,
        item.get("target_brand"),
    ):
        cleaned_b = _clean_mcp_str(b_cand)
        if cleaned_b:
            brand_val = cleaned_b
            break
    if not brand_val:
        brand_val = "未知"

    # 5. 价格补齐（当月主价 -> prime价 -> 步骤10/14 -> 12个月最近有效月价）
    cur_ord = _month_ord(month)
    price = None
    price_cands = [
        item.get(price_main_col),
        row.get(price_main_col),
        item.get("price"),
        row.get("价格($)"),
        row.get("价格"),
    ]
    if price_prime_col:
        price_cands.extend([item.get(price_prime_col), row.get(price_prime_col)])
    else:
        price_cands.extend([item.get("prime价格($)"), row.get("prime价格($)")])
    price_cands.append(enr_asin.get("price"))
    for p_cand in price_cands:
        pv = _positive_price(p_cand, site)
        if pv is not None:
            price = float(pv)
            break
    if price is None and asin in cross_price:
        nearest = sorted(
            cross_price[asin],
            key=lambda mp: (abs(_month_ord(mp[0]) - cur_ord), -_month_ord(mp[0])),
        )
        if nearest:
            price = float(nearest[0][1])

    est_sales = int(item["estimated_sales"])
    est_rev = round(est_sales * price, 2) if price is not None else None

    # 6. 物流与上架时间清洗（清除 NA 等无效串，先用同ASINS跨月最近有效月 + 步骤14回填，后续整月再做 AMZ/所属地统一）
    bb_val = _clean_mcp_str(row.get("BuyBox卖家")) or _clean_mcp_str(enr_asin.get("buybox_seller"))
    nat_val = _clean_mcp_str(row.get("卖家所属地")) or _clean_mcp_str(enr_asin.get("seller_nation"))
    deliv_val = _clean_mcp_str(item.get("delivery") or row.get("配送方式")) or _clean_mcp_str(enr_asin.get("delivery"))
    _, listed_iso = parse_listed_date_local(item.get("listed_date") or item.get("listed_raw") or row.get("上架时间"))
    if not listed_iso:
        _, listed_iso = parse_listed_date_local(enr_asin.get("listed_date"))

    if (not bb_val or not nat_val or not deliv_val or not listed_iso) and asin in cross_logistics:
        for _cm, c_info in sorted(
            cross_logistics[asin],
            key=lambda mc: (abs(_month_ord(mc[0]) - cur_ord), -_month_ord(mc[0])),
        ):
            if not bb_val and c_info.get("BuyBox卖家"):
                bb_val = c_info["BuyBox卖家"]
            cur_amz = _is_amazon_seller(bb_val) or deliv_val.upper() == "AMZ"
            if not cur_amz and not nat_val and c_info.get("卖家所属地"):
                nat_val = c_info["卖家所属地"]
            if not deliv_val and c_info.get("配送方式"):
                deliv_val = c_info["配送方式"]
            if not listed_iso and c_info.get("上架时间"):
                listed_iso = c_info["上架时间"]
            if bb_val and deliv_val and listed_iso and (nat_val or cur_amz):
                break

    # 7. 统一写入标准字段与计算字段
    rating_val = to_float(item.get("rating") if item.get("rating") not in (None, "") else row.get("评分"))
    if rating_val is None or rating_val < 0 or rating_val > 5:
        rating_val = 0.0

    rcnt_val = to_float(item.get("评分数") if item.get("评分数") not in (None, "") else row.get("评分数"))
    rcnt_out = int(rcnt_val) if (rcnt_val is not None and rcnt_val >= 0 and rcnt_val % 1 == 0) else None
    # 2026-12-11(用户口径): 评分=0 等价于"还没有任何评论" → 评分数必为 0, 补 0 而非留空
    if rcnt_out is None and rating_val == 0:
        rcnt_out = 0

    row.update({
        "父ASIN": pa,
        "变体ASIN": asin,
        "卖家精灵-父ASIN": item.get("ss_parent_asin") or row.get("卖家精灵-父ASIN") or pa,
        "标题": title_best,
        "商品标题": ss_title or title_best,
        "五点描述": bullets_best,
        "图片链接": image_links,
        "主图": main_img,
        "来源ASIN": src_asin,
        "文本来源": text_src,
        "A+图片链接": aplus_str,
        "SKU": row.get("SKU") or enr_asin.get("sku") or "",
        "详细参数": row.get("详细参数") or enr_asin.get("detail_params") or "",
        "亮点": row.get("亮点") or enr_asin.get("highlights") or "",
        "类目路径": row.get("类目路径") or enr_asin.get("category_path") or "",
        "品牌": brand_val,
        price_main_col: price,
        "月销量": _num_or_int(fam.get("parent_monthly_sales")),
        "子体销量": _format_child_sales(item.get("child_sales_tier_raw") or row.get("子体销量")),
        "流量词": item.get("traffic_words") or "",
        "流量词数": _num_or_int(item.get("traffic_count")),
        "流量占比": item["share"],
        "变体月销量": est_sales,
        "变体月销额": est_rev,
        "评分": rating_val,
        "评分数": rcnt_out,
        "BuyBox卖家": bb_val,
        "卖家所属地": nat_val,
        "配送方式": deliv_val,
        "上架时间": listed_iso,
        "变体数": fam.get("expected_variant_count") or len(fam.get("children") or []),
    })
    for col in columns:
        row.setdefault(col, None)
    return row


def _finalize_month_rows(
    raw_rows: list[dict],
    columns: list[str],
    ref_dt,
    price_main_col: str,
) -> tuple[list[list], list[dict], dict]:
    """对单月行集合执行步骤14后置清洗：Amazon→AMZ校正、卖家所属地同表同步、配送未知兜底、上架天数/新老品重算。"""
    if not raw_rows:
        return [], [], {"amz_fixed": 0, "sync_seller": 0, "sync_brand": 0, "missing_price": 0}

    df = pd.DataFrame(raw_rows)
    buybox_col = _find_buybox_col(df) or "BuyBox卖家"
    for col in (buybox_col, "卖家所属地", "配送方式", "上架时间", "品牌"):
        if col not in df.columns:
            df[col] = ""
        df[col] = df[col].fillna("").astype(str).map(_clean_mcp_str)

    amz_fixed = Step14TrafficSplit._enforce_amazon_fulfillment(df, buybox_col)
    by_seller, by_brand = Step14TrafficSplit._sync_seller_nation(df, buybox_col)
    df["配送方式"] = df["配送方式"].replace("", "未知")

    # 按最终回填后的 上架时间 重算 上架天数 与 新老品
    listed_dates: list[str] = []
    days_list: list[int | None] = []
    lifecycle_list: list[str] = []
    for raw_l in df["上架时间"].tolist():
        dt_l, iso_l = parse_listed_date_local(raw_l)
        d_val, lc_val = classify_lifecycle(dt_l, ref_dt)
        listed_dates.append(iso_l)
        days_list.append(d_val)
        lifecycle_list.append(lc_val)
    df["上架时间"] = listed_dates
    df["上架天数"] = pd.Series(days_list, dtype="object")
    df["新老品"] = lifecycle_list

    rows_out: list[list] = []
    manual_rows: list[dict] = []
    missing_price = 0
    recs = df.to_dict(orient="records")
    for r in recs:
        pv = to_float(r.get(price_main_col))
        if pv is None:
            missing_price += 1
        out_line = [_excel_cell(r.get(col)) for col in columns]
        rows_out.append(out_line)
        if r.get("配送方式") == "未知" or r.get("新老品") == "未知" or pv is None:
            manual_rows.append({col: _excel_cell(r.get(col)) for col in columns})

    return rows_out, manual_rows, {
        "amz_fixed": amz_fixed,
        "sync_seller": by_seller,
        "sync_brand": by_brand,
        "missing_price": missing_price,
    }


def _to_step14_row(item: dict, fam: dict, columns: list[str], ref_date, price_main_col: str = "价格") -> list:
    price = to_float(item.get("price"))
    est_sales = int(item["estimated_sales"])
    est_rev = round(est_sales * price, 2) if price is not None else None
    listed_dt, listed_iso = parse_listed_date_local(item.get("listed_date") or item.get("listed_raw"))
    days, lifecycle = classify_lifecycle(listed_dt, ref_date)

    mapping = {
        "父ASIN": fam["parent_asin"],
        "变体ASIN": item["asin"],
        "标题": item.get("title") or "",
        "五点描述": item.get("bullets") or "",
        "主图": item.get("main_image") or "",
        "图片链接": item.get("image_urls") or "",
        "品牌": _clean_mcp_str(item.get("brand") or item.get("page_brand") or item.get("target_brand")) or "未知",
        price_main_col: price,
        "月销量": _num_or_int(fam["parent_monthly_sales"]),
        "子体销量": _format_child_sales(item.get("child_sales_tier_raw")),
        "流量词": item.get("traffic_words") or "",
        "流量词数": _num_or_int(item.get("traffic_count")),
        "流量占比": item["share"],
        "变体月销量": est_sales,
        "变体月销额": est_rev,
        "评分": item.get("rating") if item.get("rating") is not None else 0.0,
        "商品标题": item.get("ss_title") or item.get("title") or "",
        "配送方式": _clean_mcp_str(item.get("delivery")) or "未知",
        "上架时间": listed_iso,
        "上架天数": days,
        "新老品": lifecycle,
        "变体数": fam.get("expected_variant_count") or len(fam.get("children") or []),
    }
    return [_excel_cell(mapping.get(col, item.get(col))) for col in columns]


def _resolve_parent_sales_concurrency(explicit: int | None = None) -> int:
    """解析 14.6 在线父体销量补查的并发度（默认 3，支持环境变量微调，上限 6）。"""
    raw = explicit
    if raw is None:
        env = str(os.environ.get("PIPELINE_S14_6_MCP_CONCURRENCY", "") or "").strip()
        if env:
            try:
                raw = int(env)
            except ValueError:
                raw = DEFAULT_PARENT_SALES_CONCURRENCY
        else:
            raw = DEFAULT_PARENT_SALES_CONCURRENCY
    try:
        val = int(raw)
    except (TypeError, ValueError):
        val = DEFAULT_PARENT_SALES_CONCURRENCY
    return max(1, min(MAX_PARENT_SALES_CONCURRENCY, val))


def _resolve_parent_sales_min_interval(explicit: float | None = None) -> float:
    """解析 14.6 在线父体销量补查发包最小间隔（默认 1.58s ≈ 38次/分，避开卖家精灵 40次/分 429 上限）。"""
    raw = explicit
    if raw is None:
        env = str(os.environ.get("PIPELINE_S14_6_MCP_MIN_INTERVAL", "") or "").strip()
        if env:
            try:
                raw = float(env)
            except ValueError:
                raw = DEFAULT_PARENT_SALES_MIN_INTERVAL
        else:
            raw = DEFAULT_PARENT_SALES_MIN_INTERVAL
    try:
        val = float(raw)
    except (TypeError, ValueError):
        val = DEFAULT_PARENT_SALES_MIN_INTERVAL
    return max(0.0, min(10.0, val))


def _is_multi_variant_all_dual_empty(
    fam: dict, *, tier_mapping: dict[str, float] | None = None
) -> bool:
    """判断家族是否为「多变体(>=2)且全员双空（均无有效子体档位>=50 且均无正流量词）」。

    单段规则下，这类家族无论父体月销量是多少，当月所有子体的估算销量恒为 0，
    在线补查时可直接跳过 MCP 请求以节省时间与积分。
    """
    children = fam.get("children") or []
    if len(children) < 2:
        return False
    for ch in children:
        t_num, _ = parse_sales_tier(ch.get("child_sales_tier_raw"), tier_mapping=tier_mapping)
        if t_num is not None and float(t_num) >= 50:
            return False
        tr = to_float(ch.get("traffic_count"))
        if tr is not None and tr > 0:
            return False
    return True


def _is_rate_limit_error(exc: Exception) -> bool:
    resp = getattr(exc, "response", None)
    if resp is not None and getattr(resp, "status_code", None) == 429:
        return True
    msg = f"{type(exc).__name__} {exc}".lower()
    return any(tok in msg for tok in ("429", "too many requests", "rate limit", "限流"))


def _is_timeout_error(exc: Exception) -> bool:
    msg = f"{type(exc).__name__} {exc}".lower()
    return "timeout" in msg


def _fetch_parent_sales(provider, asin: str, site: str, months: list[str]) -> dict:
    """一次查询子 ASIN 对应的整段父体月销量。"""
    raw = provider("asin_sales_trend", {
        "marketplace": _marketplace(site), "asin": asin, "metrics": ["parentSales"],
        "monthRange": {"startDate": min(months), "endDate": max(months)},
    })
    if raw.get("error") or raw.get("code") not in (None, "OK", 0, 200):
        raise ValueError(f"asin_sales_trend 请求失败 ({raw.get('code')})")
    series = (raw.get("data", raw) or {}).get("series") or {}
    values = {}
    for point in series.get("parentSales") or []:
        month = str(point.get("date") or "")[:7]
        sales = to_float(point.get("value"))
        if month in months and sales is not None and sales >= 0:
            values[month] = sales
    return values


def _fetch_missing_parent_sales_batch(
    pending_asins: list[str],
    *,
    provider: Callable[[str, dict], dict],
    site: str,
    months: list[str],
    keepa_parent_sales: dict[str, dict],
    sales_path: Path,
    reuse_parent_sales_cache: bool,
    concurrency: int = 1,
    min_interval: float | None = None,
    log: Callable[[str], None] | None = None,
) -> None:
    """批量在线补查缺失的父体月销量，支持受控并发、平滑发包限速(~38次/分)、每线程独立 MCP 会话、429 退避降速与每 20 条分批落盘。"""
    total_pending = len(pending_asins)
    if total_pending <= 0:
        return
    workers = max(1, min(MAX_PARENT_SALES_CONCURRENCY, int(concurrency), total_pending))
    eff_interval = _resolve_parent_sales_min_interval(min_interval)

    t_fetch0 = time.monotonic()
    last_log_t = t_fetch0
    done_cnt = 0
    ok_cnt = 0
    err_cnt = 0
    state_lock = threading.Lock()
    flush_lock = threading.Lock()

    def _snapshot_clean() -> dict:
        return {
            k: v
            for k, v in keepa_parent_sales.items()
            if isinstance(v, dict) and "_error" not in v
        }

    def _write_clean_doc(clean_doc: dict) -> None:
        if clean_doc or not reuse_parent_sales_cache:
            with flush_lock:
                write_json_atomic(sales_path, clean_doc)

    owner = getattr(provider, "__self__", None)
    use_cloned_mcp = (
        isinstance(owner, MCPClient)
        and getattr(provider, "__name__", "") == "call_raw"
        and getattr(owner, "_mock", None) is None
    )

    if workers == 1:
        serial_client = owner.clone(allow_concurrent=False, min_interval=eff_interval) if use_cloned_mcp else None
        call_fn = serial_client.call_raw if serial_client is not None else provider
        try:
            for idx_a, asin in enumerate(pending_asins, 1):
                try:
                    keepa_parent_sales[asin] = _fetch_parent_sales(call_fn, asin, site, months)
                    ok_cnt += 1
                except Exception as exc:
                    keepa_parent_sales[asin] = {"_error": type(exc).__name__}
                    err_cnt += 1
                    if log:
                        log(f"父体销量在线补查失败 {asin} ({idx_a}/{total_pending})，原因 {type(exc).__name__}")
                now_t = time.monotonic()
                if log and (idx_a == 1 or idx_a == total_pending or idx_a % 10 == 0 or (now_t - last_log_t) >= 15.0):
                    log(
                        f"父体销量在线补查进度: {idx_a}/{total_pending}"
                        f"（成功 {ok_cnt}, 失败 {err_cnt}, 耗时 {now_t - t_fetch0:.1f}s）"
                    )
                    last_log_t = now_t
                if ok_cnt > 0 and idx_a % 20 == 0:
                    _write_clean_doc(_snapshot_clean())
        finally:
            if serial_client is not None:
                try:
                    serial_client.close()
                except Exception:  # noqa: BLE001
                    pass
            _write_clean_doc(_snapshot_clean())
        return

    # 受控并发模式：若 provider 是 live MCPClient.call_raw，为每个 worker 线程克隆独立连接/会话，
    # 并启用 allow_concurrent=True + 平滑发包间隔(默认 1.58s ≈ 38次/分，避开卖家精灵 40次/分 429 上限)。
    tls = threading.local()
    cloned_clients: list[MCPClient] = []
    clones_lock = threading.Lock()

    def _thread_provider() -> Callable[[str, dict], dict]:
        if not use_cloned_mcp:
            return provider
        fn = getattr(tls, "call_raw", None)
        if fn is None:
            cli = owner.clone(allow_concurrent=True, min_interval=eff_interval)
            with clones_lock:
                cloned_clients.append(cli)
            fn = cli.call_raw
            tls.call_raw = fn
        return fn

    # 自适应限流/超时退避门控：遇 429 或连续超时自动冷却并逐步降低并发度(3 -> 2 -> 1)
    gate_cond = threading.Condition()
    in_flight = 0
    active_limit = workers
    cooldown_until = 0.0
    consec_rate_limit = 0
    consec_timeout = 0

    def _worker_task(asin: str) -> None:
        nonlocal in_flight, active_limit, cooldown_until, consec_rate_limit, consec_timeout
        nonlocal done_cnt, ok_cnt, err_cnt, last_log_t
        while True:
            with gate_cond:
                wait_cool = cooldown_until - time.monotonic()
                if wait_cool <= 0:
                    while in_flight >= active_limit:
                        gate_cond.wait(timeout=0.5)
                        wait_cool = cooldown_until - time.monotonic()
                        if wait_cool > 0:
                            break
                    if wait_cool <= 0:
                        in_flight += 1
                        break
            if wait_cool > 0:
                time.sleep(min(wait_cool, 2.0))

        result_val: dict | None = None
        err_exc: Exception | None = None
        try:
            result_val = _fetch_parent_sales(_thread_provider(), asin, site, months)
        except Exception as exc:  # noqa: BLE001
            err_exc = exc
        finally:
            backoff_msg = ""
            with gate_cond:
                in_flight -= 1
                if err_exc is None:
                    consec_rate_limit = 0
                    consec_timeout = 0
                elif _is_rate_limit_error(err_exc):
                    consec_rate_limit += 1
                    wait_s = min(30.0, _RATE_LIMIT_BASE_SECONDS * consec_rate_limit)
                    cooldown_until = max(cooldown_until, time.monotonic() + wait_s)
                    if active_limit > 1:
                        active_limit -= 1
                    backoff_msg = (
                        f"父体销量补查触发 429 限流退避: 并发降为 {active_limit}，冷却 {wait_s:.0f}s"
                    )
                elif _is_timeout_error(err_exc):
                    consec_timeout += 1
                    if consec_timeout >= 3 and active_limit > 1:
                        active_limit -= 1
                        consec_timeout = 0
                        cooldown_until = max(cooldown_until, time.monotonic() + 3.0)
                        backoff_msg = (
                            f"父体销量补查连续超时退避: 并发降为 {active_limit}，冷却 3s"
                        )
                cur_limit = active_limit
                gate_cond.notify_all()

        if backoff_msg and log:
            log(backoff_msg)

        flush_doc: dict | None = None
        progress_msg = ""
        fail_msg = ""
        with state_lock:
            done_cnt += 1
            if err_exc is None and result_val is not None:
                keepa_parent_sales[asin] = result_val
                ok_cnt += 1
            else:
                err_name = type(err_exc).__name__ if err_exc is not None else "UnknownError"
                keepa_parent_sales[asin] = {"_error": err_name}
                err_cnt += 1
                fail_msg = f"父体销量在线补查失败 {asin} ({done_cnt}/{total_pending})，原因 {err_name}"
            now_t = time.monotonic()
            if log and (done_cnt == 1 or done_cnt == total_pending or done_cnt % 10 == 0 or (now_t - last_log_t) >= 15.0):
                progress_msg = (
                    f"父体销量在线补查进度: {done_cnt}/{total_pending}"
                    f"（成功 {ok_cnt}, 失败 {err_cnt}, 并发 {cur_limit}, 耗时 {now_t - t_fetch0:.1f}s）"
                )
                last_log_t = now_t
            if ok_cnt > 0 and done_cnt % 20 == 0:
                flush_doc = _snapshot_clean()

        if fail_msg and log:
            log(fail_msg)
        if progress_msg and log:
            log(progress_msg)
        if flush_doc is not None:
            _write_clean_doc(flush_doc)

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_worker_task, asin) for asin in pending_asins]
            for fut in as_completed(futs):
                fut.result()
    finally:
        for cli in cloned_clients:
            try:
                cli.close()
            except Exception:  # noqa: BLE001
                pass
        with state_lock:
            final_doc = _snapshot_clean()
        _write_clean_doc(final_doc)


def run_plan_e_estimation(
    monthly_valid_data: dict,
    months: list[str],
    out_dir,
    *,
    template_columns: list[str] | None = None,
    reference_date: str = "",
    source_sha256: str = "",
    traffic_weight: float | None = None,
    tier_weight: float | None = None,
    tier_mapping: dict[str, float] | None = None,
    enrichment: dict | None = None,
    site: str = "",
    provider: Callable[[str, dict], dict] | None = None,
    reuse_parent_sales_cache: bool = True,
    parent_sales_concurrency: int = 1,
    parent_sales_min_interval: float | None = None,
    min_monthly_sales: float | str | None = 10.0,
    log: Callable[[str], None] | None = None,
) -> dict:
    """运行 14.6 单段规则逐月销量拆分，输出 12 个月独立 Excel（对齐步骤14列名顺序）及审计记录。"""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    columns = list(template_columns or DEFAULT_PROCESSED_COLUMNS)
    ref_dt = parse_reference_date(reference_date) if reference_date else datetime.now().date()
    families_by_month = monthly_valid_data.get("families_by_month") or {}
    min_sales = parse_monthly_sales_min(min_monthly_sales)

    price_main_col, price_prime_col, cur = _price_cols_in(pd.DataFrame(columns=columns), site)
    if not price_main_col:
        price_main_col = "价格($)" if "价格($)" in columns else "价格"

    if log:
        log(
            f"开始 14.6 月度销量拆分(单段规则版): 有档位取中点 / 多变体无档位有流量按标尺封顶{UNTIERED_LOW_SALES_CAP} / "
            f"双空置0 / 单变体无档位封顶{SINGLE_UNTIERED_SALES_CAP}, "
            f"输出列数={len(columns)}, 主价列=[{price_main_col}]({cur or site or 'auto'}), "
            f"月销量阈值=不过滤(只要有值就保留), 基准日={ref_dt.isoformat()}"
        )

    cross_price, cross_logistics, cross_static = _build_cross_month_indexes(families_by_month, site)

    # 2026-12-30(用户确认): 在线补查默认增量复用本地已成功缓存的 keepa_parent_sales.json，
    # 仅对未命中或上次失败的 ASIN 调用 MCP，并输出进度日志、分批落盘防中断白跑。
    sales_path = out_path / "keepa_parent_sales.json"
    raw_cached_sales = read_json(sales_path, {}) or {}
    if provider is not None:
        if reuse_parent_sales_cache and isinstance(raw_cached_sales, dict):
            keepa_parent_sales = {
                norm_asin(k): v
                for k, v in raw_cached_sales.items()
                if norm_asin(k) and isinstance(v, dict) and "_error" not in v
            }
        else:
            keepa_parent_sales = {}
    else:
        keepa_parent_sales = raw_cached_sales if isinstance(raw_cached_sales, dict) else {}

    if provider is not None:
        missing_asins: list[str] = []
        seen_missing: set[str] = set()
        all_missing_asins: set[str] = set()
        for _m in months:
            _mf = families_by_month.get(_m) or {}
            for _pa in sorted(_mf):
                _fam = _mf[_pa]
                if _unify_family_metrics(_fam) is not None:
                    continue
                _fam_asins = [
                    norm_asin(_ch.get("asin"))
                    for _ch in (_fam.get("children") or [])
                    if norm_asin(_ch.get("asin"))
                ]
                all_missing_asins.update(_fam_asins)
                # 多变体且全员双空（无有效子体档位、无流量）的家族当月销量恒为 0，无需消耗 MCP 补查
                if _is_multi_variant_all_dual_empty(_fam, tier_mapping=tier_mapping):
                    continue
                for _a in _fam_asins:
                    if _a not in seen_missing:
                        seen_missing.add(_a)
                        missing_asins.append(_a)

        skipped_dual_empty = len(all_missing_asins - seen_missing)
        pending_asins = [a for a in missing_asins if a not in keepa_parent_sales]
        cached_hits = len(missing_asins) - len(pending_asins)
        eff_workers = max(1, min(MAX_PARENT_SALES_CONCURRENCY, int(parent_sales_concurrency or 1)))
        eff_interval = _resolve_parent_sales_min_interval(parent_sales_min_interval)
        is_live_mcp = (
            isinstance(getattr(provider, "__self__", None), MCPClient)
            and getattr(provider, "__name__", "") == "call_raw"
            and getattr(getattr(provider, "__self__", None), "_mock", None) is None
        )
        if all_missing_asins and log:
            skip_note = f"，跳过纯多变体全员双空 {skipped_dual_empty} 个" if skipped_dual_empty else ""
            conc_note = f"，并发={min(eff_workers, len(pending_asins))}" if (pending_asins and eff_workers > 1) else ""
            pace_note = (
                f"，平滑限速={eff_interval:g}s(约{int(round(60.0 / eff_interval))}次/分)"
                if (pending_asins and is_live_mcp and eff_interval > 0)
                else ""
            )
            log(
                f"父体销量补查: 缺失父体涉及 {len(all_missing_asins)} 个子体ASIN"
                f"（本地缓存命中 {cached_hits} 个，需在线补查 {len(pending_asins)} 个{skip_note}{conc_note}{pace_note}）"
            )
        if pending_asins:
            _fetch_missing_parent_sales_batch(
                pending_asins,
                provider=provider,
                site=site,
                months=months,
                keepa_parent_sales=keepa_parent_sales,
                sales_path=sales_path,
                reuse_parent_sales_cache=reuse_parent_sales_cache,
                concurrency=eff_workers,
                min_interval=eff_interval,
                log=log,
            )

    asin_sales_total: dict[str, float] = {}   # 累计每个变体的全周期销量，用于剔除全 0 变体
    reconcile_records: list[dict] = []

    # 预扫全周期：构建「档位+流量双全」三级标尺（同父体历史中位 / 同月全类目中位 / 全局全类目中位）
    ruler_indexes = _build_tier_ruler_indexes(families_by_month, months, tier_mapping=tier_mapping)

    wb_main = openpyxl.Workbook()
    wb_main.remove(wb_main.active)

    all_audit_rows: list[dict] = []
    all_manual_rows: list[dict] = []
    month_summaries: list[dict] = []
    rows_by_month: dict[str, list[dict]] = {}

    for month in months:
        month_fams = families_by_month.get(month) or {}
        incomplete_fams = 0
        below_min_fams = 0
        raw_month_rows: list[dict] = []
        est_sum = 0

        for parent_asin in sorted(month_fams):
            fam = month_fams[parent_asin]
            if fam.get("member_completeness") == "incomplete":
                incomplete_fams += 1
            unified_sales = _unify_family_metrics(fam)
            if unified_sales is None and (provider is not None or keepa_parent_sales):
                candidates = []
                checked = provider is None
                for child in fam.get("children") or []:
                    asin = norm_asin(child.get("asin"))
                    if not asin:
                        continue
                    record = keepa_parent_sales.get(asin)
                    if isinstance(record, dict) and "_error" not in record:
                        checked = True
                        value = to_float(record.get(month))
                        if value is not None:
                            candidates.append(value)
                # 多变体全员双空家族跳过在线补查且无缓存时，按单段规则销量恒为 0，直接置 0 保持行口径一致
                if not checked and provider is not None and _is_multi_variant_all_dual_empty(
                    fam, tier_mapping=tier_mapping
                ):
                    checked = True
                # 已核实但无值按 0 处理。接口全部失败时保留缺失，避免伪造零销量。
                if checked:
                    unified_sales = max(candidates, default=0.0)
                    fam = dict(fam, parent_monthly_sales=unified_sales)

            # 2026-12-10(用户定调): **取消"月销量 ≤10 就整族过滤"的老规则** ——
            #   低销新品（3~9 件/月）恰恰是生命周期研究的早期样本, 过滤后表里会变成空白,
            #   看起来像"没数据"。现在只要当月父体销量**有值(含 0)**就保留输出行;
            #   仅在父体销量确实缺失(既无导出值, 也无 keepa 兜底)时才排除。
            if unified_sales is None:
                below_min_fams += 1  # 该计数现在含义=“父体销量缺失”, 保留字段兼容旧报表
                for ch in fam.get("children") or []:
                    t_num, t_norm = parse_sales_tier(ch.get("child_sales_tier_raw"), tier_mapping=tier_mapping)
                    all_audit_rows.append({
                        "parent_asin": parent_asin,
                        "child_asin": ch["asin"],
                        "month": month,
                        "parent_sales": None,
                        "traffic_raw": to_float(ch.get("traffic_count")),
                        "tier_raw": t_norm,
                        "tier_numeric": t_num,
                        "tier_month": ch.get("tier_month", ""),
                        "is_tier_cross_month_proxy": bool(ch.get("is_tier_cross_month_proxy")),
                        "final_sales": None,
                        "final_share": 0.0,
                        "member_completeness": fam.get("member_completeness") or "complete",
                        "status": "excluded_missing_parent_sales",
                        "confidence": "none",
                        "algorithm_version": ALGORITHM_VERSION,
                        "reference_date": ref_dt.isoformat(),
                        "source_sha256": source_sha256,
                    })
                continue

            res = estimate_family_month(
                fam.get("children") or [],
                unified_sales,
                month=month,
                parent_asin=parent_asin,
                expected_variant_count=fam.get("expected_variant_count"),
                ruler_indexes=ruler_indexes,
                member_completeness=fam.get("member_completeness") or "complete",
                tier_mapping=tier_mapping,
                reconcile_records=reconcile_records,
            )

            for item in res["rows"]:
                _a = str(item.get("asin") or "").strip()
                raw_month_rows.append(_build_raw_month_row(
                    item,
                    fam,
                    month=month,
                    columns=columns,
                    price_main_col=price_main_col,
                    price_prime_col=price_prime_col,
                    enrichment=enrichment,
                    cross_price=cross_price,
                    cross_logistics=cross_logistics,
                    cross_static=cross_static,
                    site=site,
                ))
                est_sum += int(item["estimated_sales"])
                asin_sales_total[_a] = asin_sales_total.get(_a, 0) + int(item["estimated_sales"])
            for aud in res["audit"]:
                all_audit_rows.append({
                    "parent_asin": parent_asin,
                    "child_asin": aud["asin"],
                    "month": month,
                    "parent_sales": unified_sales,
                    "traffic_raw": aud["traffic_raw"],
                    "tier_raw": aud["tier_raw"],
                    "tier_numeric": aud["tier_numeric"],
                    "tier_month": aud["tier_month"],
                    "is_tier_cross_month_proxy": aud["is_tier_cross_month_proxy"],
                    "final_sales": aud["final_sales"],
                    "final_share": aud["final_share"],
                    "member_completeness": aud["member_completeness"],
                    "status": aud["status"],
                    "confidence": aud["confidence"],
                    "algorithm_version": ALGORITHM_VERSION,
                    "reference_date": ref_dt.isoformat(),
                    "source_sha256": source_sha256,
                })

        rows_by_month[month] = raw_month_rows
        month_summaries.append({
            "month": month,
            "families": len(month_fams),
            "incomplete_families": incomplete_fams,
            "below_min_sales_families": below_min_fams,
            "estimated_sales_sum": est_sum,
        })

    if provider is not None and keepa_parent_sales:
        clean_cache = {
            k: v
            for k, v in keepa_parent_sales.items()
            if isinstance(v, dict) and "_error" not in v
        }
        if clean_cache:
            write_json_atomic(sales_path, clean_cache)

    # 先剔除全周期零销量的变体，避免事后删 Excel 行导致汇总和人工待补表与主表不符。
    zero_asins = {a for a, total in asin_sales_total.items() if total <= 0}
    removed = 0
    for summary in month_summaries:
        month = summary["month"]
        raw_rows = rows_by_month.pop(month)
        kept = [r for r in raw_rows if r["变体ASIN"] not in zero_asins]
        removed += len(raw_rows) - len(kept)
        final_rows, manual_rows, fstats = _finalize_month_rows(kept, columns, ref_dt, price_main_col)
        ws = wb_main.create_sheet(month)
        ws.append(columns)
        for row in final_rows:
            ws.append(row)
        all_manual_rows.extend({"月份": month, **row} for row in manual_rows)
        summary.update(kept_rows=len(final_rows), manual_rows=len(manual_rows),
                       missing_price_rows=fstats["missing_price"])
        if log:
            log(
                f"月度估算 {month}: 父体组 {summary['families']} (不完整 {summary['incomplete_families']}, "
                f"父体销量缺失 {summary['below_min_sales_families']}), 保留 {len(final_rows)} 行, "
                f"AMZ校正 {fstats['amz_fixed']}, 所属地同步 {fstats['sync_seller']}+{fstats['sync_brand']}, "
                f"无价 {fstats['missing_price']}, 人工待补 {len(manual_rows)}, 估算销量合计={summary['estimated_sales_sum']}"
            )
    if log and zero_asins:
        log(f"剔除全周期 0 销量变体: {len(zero_asins)} 个 ASIN / {removed} 行")

    p_main = out_path / SPLIT_FILENAME

    saved_main = _save_wb_atomic(wb_main, p_main)
    if log and Path(saved_main) != p_main:
        log(f"⚠ 成品文件被占用(可能开着 Excel)，已另存为: {Path(saved_main).name}")

    # 独立审计工作簿（审计明细 / 月度汇总 / 人工待补充表 / 档位锚定与差额审计）
    wb_aud = openpyxl.Workbook()
    ws_det = wb_aud.active
    ws_det.title = "审计明细"
    aud_cols = [
        "parent_asin", "child_asin", "month", "parent_sales",
        "traffic_raw", "tier_raw", "tier_numeric", "tier_month",
        "is_tier_cross_month_proxy",
        "final_sales", "final_share",
        "member_completeness", "status", "confidence",
        "algorithm_version", "reference_date", "source_sha256",
    ]
    ws_det.append(aud_cols)
    for r in all_audit_rows:
        ws_det.append([_excel_cell(r.get(c, "")) for c in aud_cols])

    ws_sum = wb_aud.create_sheet("月度汇总")
    sum_cols = [
        "month", "families", "incomplete_families", "below_min_sales_families",
        "kept_rows", "manual_rows", "missing_price_rows", "estimated_sales_sum",
    ]
    ws_sum.append(sum_cols)
    for ms in month_summaries:
        ws_sum.append([ms.get(c, 0) for c in sum_cols])

    ws_man = wb_aud.create_sheet("人工待补充表")
    man_cols = ["月份"] + columns
    ws_man.append(man_cols)
    for mr in all_manual_rows:
        ws_man.append([_excel_cell(mr.get(c)) for c in man_cols])

    # 档位锚定、标尺换算与父体未分配差额审计表
    ws_rec = wb_aud.create_sheet("档位锚定与差额审计")
    ws_rec.append([
        "月份", "父体ASIN", "父体月销量", "当月成员数", "父体变体数",
        "有档位变体数", "无档位变体数", "标尺来源", "标尺(件/流量词)",
        "估算合计", "未分配差额", "估算占比合计", "说明",
    ])
    for rec in reconcile_records:
        ws_rec.append([
            rec["month"], rec["parent_asin"], rec["parent_sales"],
            rec["n_members"], rec["expected_variant_count"],
            rec["tiered_count"], rec["untiered_count"],
            rec["ruler_source"], _excel_cell(rec["ruler_value"]),
            rec["final_sum"], rec["unallocated_gap"],
            rec["share_sum"], rec["note"],
        ])
    if log and reconcile_records:
        log(f"档位锚定与标尺估算审计: {len(reconcile_records)} 组 "
            f"(总未分配差额 {sum(r['unallocated_gap'] for r in reconcile_records)})")

    p_aud = out_path / "月度拆分审计记录.xlsx"
    saved_aud = _save_wb_atomic(wb_aud, p_aud)

    summary_doc = {
        "algorithm_version": ALGORITHM_VERSION,
        "reference_date": ref_dt.isoformat(),
        "source_sha256": source_sha256,
        "months": list(months),
        "month_summaries": month_summaries,
        "audit_row_count": len(all_audit_rows),
        "manual_row_count": len(all_manual_rows),
        "audit_workbook": saved_aud.name,
    }
    p_sum = out_path / "estimate_summary.json"
    write_json_atomic(p_sum, summary_doc)

    return {
        "summary": summary_doc,
        "files": {
            "monthly_workbook": str(saved_main),
            "audit_workbook": str(saved_aud),
            "estimate_summary": str(p_sum),
        },
    }

