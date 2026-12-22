"""14.6 方案 E 逐月销量估算与 12 个月独立工作簿、审计记录导出。"""
from __future__ import annotations

import math
import os
import re
import statistics
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

import openpyxl
import pandas as pd

from core.mcp import _marketplace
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

TIER_BANDS = [50, 100, 150, 200, 300, 400, 500, 600, 700, 900, 1000, 2000, 4000, 5000, 10000]
# 2026-12-10(用户给定): 档位 → 修正值(该档位的代表销量)
TIER_MID = {50: 75, 100: 150, 150: 175, 200: 250}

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
    traffic_weight: float = 0.30,
    tier_weight: float = 0.70,
    member_completeness: str = "complete",
    tier_mapping: dict[str, float] | None = None,
) -> dict:
    """对单父体单月有效子体执行方案 E（30% 流量词 + 70% 卖家精灵子体档位）拆分。"""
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
                "traffic_weight_used": 0.0,
                "tier_weight_used": 0.0,
                "final_score": 0.0,
                "float_alloc": 0.0,
                "rounded_sales": None,
                "rounding_diff": None,
                "member_completeness": member_completeness,
                "status": "excluded_missing_parent_sales",
                "confidence": "none",
            })
        return {"rows": [], "audit": audits, "status": "missing_parent_sales"}

    if parent_sales <= 0:
        # 2026-12-10(用户定调): 父体销量=0 也**保留**输出行（0 是有效值, 不是"没数据"）,
        #   继续走下面的分配逻辑即可（分配结果自然全是 0）, 由末尾的“零销量保留”分支落表。
        parent_sales = 0

    no_signal_imputed = False
    t_vals = [max(0.0, v) if v is not None else 0.0 for v in traffics]
    k_vals = [max(0.0, v[0]) if v[0] is not None else 0.0 for v in parsed_tiers]
    t_sum = sum(t_vals)
    k_sum = sum(k_vals)
    has_traffic = any(v is not None and v > 0 for v in traffics) and t_sum > 0
    has_tier = any(v[0] is not None and v[0] > 0 for v in parsed_tiers) and k_sum > 0

    if has_traffic and has_tier:
        w_t, w_k = traffic_weight, tier_weight
        mode_tag = "plan_e_30_70"
        base_conf = "high"
    elif has_traffic:
        w_t, w_k = 1.0, 0.0
        mode_tag = "single_traffic_only"
        base_conf = "medium_single_signal"
    elif has_tier:
        w_t, w_k = 0.0, 1.0
        mode_tag = "single_tier_only"
        base_conf = "medium_single_signal"
    else:
        # 两类信号都缺失：优先用同类同月锚点分，否则等权兜底
        anchors = [to_float(c.get("anchor_score")) for c in children]
        a_vals = [max(0.0, a) if a is not None else 0.0 for a in anchors]
        if sum(a_vals) > 0:
            w_t, w_k = 0.0, 0.0
            mode_tag = "anchor_fallback"
            base_conf = "medium_anchor"
            scores = [a / sum(a_vals) for a in a_vals]
        else:
            w_t, w_k = 0.0, 0.0
            mode_tag = "equal_weight_fallback"
            base_conf = "low_equal_fallback"
            scores = [1.0 / n] * n

    if has_traffic or has_tier:
        scores = [
            w_t * (t_vals[i] / t_sum if has_traffic else 0.0)
            + w_k * (k_vals[i] / k_sum if has_tier else 0.0)
            for i in range(n)
        ]

    total_score = sum(scores)
    if total_score <= 0:
        scores = [1.0 / n] * n
        total_score = 1.0
    elif len(scores) > 1 and any(s <= 0 for s in scores):
        # 2026-12-10(用户反馈 "父体有销量但该变体为空/0"): 家族里**无任何信号**(既无 tier
        #   也无流量)的成员原先是 score=0 → 分到 0 件, 成品里就成了 0/空白。
        #   现在把无信号成员按“有信号成员的平均权重”补位（假设未知变体≈家族平均水平），
        #   既不改变父体总销量, 也不会让它们凭空归零。审计里用 no_signal_imputed 标记。
        pos = [s for s in scores if s > 0]
        if pos:
            fill = sum(pos) / len(pos)
            scores = [s if s > 0 else fill for s in scores]
            total_score = sum(scores)
            no_signal_imputed = True
    if no_signal_imputed:
        base_conf = f"{base_conf}|no_signal_imputed"

    p_int = int(round(parent_sales))
    allocs = [p_int * (scores[i] / total_score) for i in range(n)]
    rounded = largest_remainder_round(allocs, p_int)

    main_rows: list[dict] = []
    audits: list[dict] = []
    any_proxy = any(bool(c.get("is_tier_cross_month_proxy")) for c in children)
    for i, c in enumerate(children):
        t_num, t_norm = parsed_tiers[i]
        share = scores[i] / total_score
        r_sales = rounded[i]
        r_diff = round(r_sales - allocs[i], 4)

        conf = base_conf
        if member_completeness == "incomplete":
            conf = f"conditional_incomplete|{conf}"
        if c.get("is_tier_cross_month_proxy") or (any_proxy and has_tier):
            conf = f"{conf}|cross_month_tier_proxy"

        if r_sales <= 0:
            # 2026-12-10: 分配到 0 也保留该行（用户口径：只要不空就行），
            #   否则低销/零销变体会在成品里表现为"空白"，掩盖真实情况。
            row_item = dict(c)
            row_item.update({
                "share": round(share, 6),
                "estimated_sales": 0,
                "float_alloc": round(allocs[i], 4),
                "rounding_diff": r_diff,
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
                "traffic_weight_used": w_t,
                "tier_weight_used": w_k,
                "final_score": round(share, 6),
                "float_alloc": round(allocs[i], 4),
                "rounded_sales": 0,
                "rounding_diff": r_diff,
                "member_completeness": member_completeness,
                "status": f"kept_zero_sales|{mode_tag}",
                "confidence": conf,
            })
            continue

        row_item = dict(c)
        row_item.update({
            "share": round(share, 6),
            "estimated_sales": r_sales,
            "float_alloc": round(allocs[i], 4),
            "rounding_diff": r_diff,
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
            "traffic_weight_used": w_t,
            "tier_weight_used": w_k,
            "final_score": round(share, 6),
            "float_alloc": round(allocs[i], 4),
            "rounded_sales": r_sales,
            "rounding_diff": r_diff,
            "member_completeness": member_completeness,
            "status": f"kept|{mode_tag}",
            "confidence": conf,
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


def run_plan_e_estimation(
    monthly_valid_data: dict,
    months: list[str],
    out_dir,
    *,
    template_columns: list[str] | None = None,
    reference_date: str = "",
    source_sha256: str = "",
    traffic_weight: float = 0.30,
    tier_weight: float = 0.70,
    tier_mapping: dict[str, float] | None = None,
    enrichment: dict | None = None,
    site: str = "",
    provider: Callable[[str, dict], dict] | None = None,
    min_monthly_sales: float | str | None = 10.0,
    log: Callable[[str], None] | None = None,
) -> dict:
    """运行方案 E 逐月拆分，输出 12 个月独立 Excel（全面对齐步骤14处理与列名顺序）及审计记录。"""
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
            f"开始方案E月度销量拆分: 权重(流量 {traffic_weight:.0%} / 档位 {tier_weight:.0%}), "
            f"输出列数={len(columns)}, 主价列=[{price_main_col}]({cur or site or 'auto'}), "
            f"月销量阈值=不过滤(只要有值就保留), 基准日={ref_dt.isoformat()}"
        )

    cross_price, cross_logistics, cross_static = _build_cross_month_indexes(families_by_month, site)

    # 正式运行只使用本轮响应。独立离线复算仍可读取已有的月销量索引。
    sales_path = out_path / "keepa_parent_sales.json"
    keepa_parent_sales = {} if provider is not None else read_json(sales_path, {}) or {}

    share_history: dict[str, list[float]] = {}
    asin_sales_total: dict[str, float] = {}   # 累计每个变体的全周期销量，用于剔除全 0 变体
    cap_records: list[dict] = []
    tier_fix_records: list[dict] = []

    # 2026-12-10(用户要求): 先做一遍"预扫", 只用**多成员家族**的月份统计每个变体的历史占比,
    #   这样即使某变体在最早月份就是单成员家族(没有先前历史), 也能用全周期的历史占比兜底。
    parent_max_members: dict[str, int] = {}
    for _m in months:
        for _pa, _fam in (families_by_month.get(_m) or {}).items():
            _kids = _fam.get("children") or []
            parent_max_members[_pa] = max(parent_max_members.get(_pa, 0), len(_kids))
            if len(_kids) < 2:
                continue
            _ps = _unify_family_metrics(_fam)
            if not _ps or _ps <= 0:
                continue
            try:
                _r = estimate_family_month(
                    _kids, _ps,
                    traffic_weight=traffic_weight,
                    tier_weight=tier_weight,
                    member_completeness=_fam.get("member_completeness") or "complete",
                    tier_mapping=tier_mapping,
                )
            except Exception:  # noqa: BLE001
                continue
            for _it in _r.get("rows") or []:
                _sh = _it.get("share")
                if _sh:
                    share_history.setdefault((_pa, str(_it.get("asin") or "").strip()), []).append(float(_sh))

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
                    if provider is not None and asin not in keepa_parent_sales:
                        try:
                            keepa_parent_sales[asin] = _fetch_parent_sales(provider, asin, site, months)
                        except Exception as exc:
                            keepa_parent_sales[asin] = {"_error": type(exc).__name__}
                            if log:
                                log(f"父体销量在线补查失败 {asin}，原因 {type(exc).__name__}")
                    record = keepa_parent_sales.get(asin) or {}
                    if "_error" not in record:
                        checked = True
                        value = to_float(record.get(month))
                        if value is not None:
                            candidates.append(value)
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
                        "traffic_weight_used": 0.0,
                        "tier_weight_used": 0.0,
                        "final_score": 0.0,
                        "float_alloc": 0.0,
                        "rounded_sales": None,
                        "rounding_diff": None,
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
                traffic_weight=traffic_weight,
                tier_weight=tier_weight,
                member_completeness=fam.get("member_completeness") or "complete",
                tier_mapping=tier_mapping,
            )
            _n_members = len(fam.get("children") or [])
            for item in res["rows"]:
                # 2026-12-10(用户要求): “家族成员塌缩”→ 单成员家族不再独占 100%,
                #   改用该变体在**多成员月份**的历史占比中位数兜底; 原始独占值同时保留,
                #   写进审计工作簿的「异常值修正对比」sheet 供比对。
                _a = str(item.get("asin") or "").strip()
                _share = float(item.get("share") or 0.0)
                _pmax = parent_max_members.get(parent_asin, _n_members)
                _collapsed = (_n_members < max(2, _pmax) * 0.5) or (_n_members == 1 and _pmax >= 2)
                if _collapsed and _share >= 0.99 and share_history.get((parent_asin, _a)):
                    _hist = list(share_history[(parent_asin, _a)])
                    _med = statistics.median(_hist)
                    _raw_val = int(item["estimated_sales"])
                    _new_val = int(round(float(unified_sales) * _med))
                    if _new_val != _raw_val:
                        cap_records.append({
                            "month": month,
                            "parent_asin": parent_asin,
                            "child_asin": _a,
                            "parent_sales": unified_sales,
                            "raw_sales": _raw_val,
                            "corrected_sales": _new_val,
                            "hist_share_median": round(_med, 6),
                            "hist_sample_months": len(_hist),
                            "diff": _new_val - _raw_val,
                        })
                        item["estimated_sales"] = _new_val
                        item["share"] = round(_med, 6)
                        item["confidence"] = f"{item.get('confidence') or ''}|share_capped"
                        item["raw_estimated_sales"] = _raw_val
                # 2026-12-10(用户口径): 用"子体销量档位"修正 —— 档位是亚马逊 "X+ bought" 的下界,
                #   取 [档位, 下一档) 的中点: 50→75、100→150、150→175、200→250 …
                #   仅当当前值落在区间之外才改, 原始值保留进审计对比表。
                _tier_n = item.get("tier_numeric")
                if _tier_n is None:
                    _tier_n = to_float(str(item.get("child_sales_tier") or item.get("tier_raw") or "").strip())
                if unified_sales > 0 and _tier_n is not None and float(_tier_n) >= 50:
                    _lo = float(_tier_n)
                    _hi = next((b for b in TIER_BANDS if b > _lo), _lo * 2)
                    _cur = int(item["estimated_sales"])
                    if _cur < _lo or _cur >= _hi:
                        _mid = int(TIER_MID.get(int(_lo)) or round((_lo + _hi) / 2))
                        tier_fix_records.append({
                            "month": month, "parent_asin": parent_asin, "child_asin": _a,
                            "tier_raw": int(_lo), "band_low": int(_lo), "band_high": int(_hi),
                            "tier_mid": _mid, "raw_sales": _cur, "corrected_sales": _mid,
                            "diff": _mid - _cur,
                        })
                        item["estimated_sales"] = _mid
                        if unified_sales:
                            item["share"] = round(_mid / float(unified_sales), 6)
                        item["confidence"] = str(item.get("confidence") or "") + "|tier_band_fix"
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
                    "traffic_weight_used": aud["traffic_weight_used"],
                    "tier_weight_used": aud["tier_weight_used"],
                    "final_score": aud["final_score"],
                    "float_alloc": aud["float_alloc"],
                    "rounded_sales": aud["rounded_sales"],
                    "rounding_diff": aud["rounding_diff"],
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
        write_json_atomic(sales_path, keepa_parent_sales)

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

    # 独立审计工作簿（审计明细 / 月度汇总 / 人工待补充表）
    wb_aud = openpyxl.Workbook()
    ws_det = wb_aud.active
    ws_det.title = "审计明细"
    aud_cols = [
        "parent_asin", "child_asin", "month", "parent_sales",
        "traffic_raw", "tier_raw", "tier_numeric", "tier_month",
        "is_tier_cross_month_proxy", "traffic_weight_used", "tier_weight_used",
        "final_score", "float_alloc", "rounded_sales", "rounding_diff",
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

    # 2026-12-10(用户要求): 单成员家族"独占 100%"的异常值与历史占比修正值并列保留
    ws_cap = wb_aud.create_sheet("异常值修正对比")
    ws_cap.append(["月份", "父体ASIN", "变体ASIN", "父体销量",
                   "原始分配(独占100%)", "修正分配(历史占比)", "历史占比中位",
                   "历史样本月数", "差额(修正-原始)"])
    for rec in cap_records:
        ws_cap.append([rec["month"], rec["parent_asin"], rec["child_asin"], rec["parent_sales"],
                       rec["raw_sales"], rec["corrected_sales"], rec["hist_share_median"],
                       rec["hist_sample_months"], rec["diff"]])
    ws_cap.append([])
    ws_cap.append(["合计修正行数", len(cap_records),
                   "原始合计", sum(r["raw_sales"] for r in cap_records),
                   "修正合计", sum(r["corrected_sales"] for r in cap_records)])

    # 2026-12-10(用户口径): 档位中点修正的对比表（50→75、100→150、150→175、200→250 …）
    ws_tier = wb_aud.create_sheet("档位修正对比")
    ws_tier.append(["月份", "父体ASIN", "变体ASIN", "档位", "区间下限", "区间上限",
                    "档位中点", "原始值", "修正值", "差额(修正-原始)"])
    for rec in tier_fix_records:
        ws_tier.append([rec["month"], rec["parent_asin"], rec["child_asin"], rec["tier_raw"],
                        rec["band_low"], rec["band_high"], rec["tier_mid"],
                        rec["raw_sales"], rec["corrected_sales"], rec["diff"]])
    ws_tier.append([])
    ws_tier.append(["合计修正行数", len(tier_fix_records),
                    "原始合计", sum(r["raw_sales"] for r in tier_fix_records),
                    "修正合计", sum(r["corrected_sales"] for r in tier_fix_records)])
    if log:
        log(f"档位中点修正: {len(tier_fix_records)} 行 "
            f"(原始合计 {sum(r['raw_sales'] for r in tier_fix_records)} → "
            f"修正合计 {sum(r['corrected_sales'] for r in tier_fix_records)})")
    if log:
        log(f"单成员独占总比修正: {len(cap_records)} 行 "
            f"(原始合计 {sum(r['raw_sales'] for r in cap_records)} → "
            f"修正合计 {sum(r['corrected_sales'] for r in cap_records)})")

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

