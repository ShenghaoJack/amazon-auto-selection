"""14.5 按月查流量来源合并：按 (month, asin) 关联各月流量词数与流量词。"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Callable

from tools.brand_monthly_split.config import (
    norm_asin,
    to_float,
    write_csv,
    write_json_atomic,
)


def _iter_filtered_families(
    monthly_valid_data: dict,
    month: str,
    *,
    multi_variant_only: bool = True,
    positive_sales_only: bool = True,
):
    """按剪枝条件遍历指定月的历史父体组（单变体恒100%、父体销量<=0/缺失不进主表，默认均剪枝）。"""
    families_by_month = (monthly_valid_data or {}).get("families_by_month") or {}
    fams = families_by_month.get(month) or {}
    for pa, fam in fams.items():
        clean_pa = norm_asin(pa)
        if not clean_pa or not isinstance(fam, dict):
            continue
        children = fam.get("children") or []
        if multi_variant_only and len(children) <= 1:
            continue
        if positive_sales_only and (to_float(fam.get("parent_monthly_sales")) or 0) <= 0:
            continue
        yield clean_pa, fam


def extract_parents_by_month(
    monthly_valid_data: dict,
    months: list[str],
    *,
    multi_variant_only: bool = True,
    positive_sales_only: bool = True,
) -> dict[str, list[str]]:
    """从 14.4 `monthly_valid_variants.json` 提取每个月待查的历史父ASIN（默认剪枝单变体及无销量父体）。"""
    out: dict[str, list[str]] = {}
    for month in months:
        parents = sorted({
            clean_pa
            for clean_pa, _fam in _iter_filtered_families(
                monthly_valid_data,
                month,
                multi_variant_only=multi_variant_only,
                positive_sales_only=positive_sales_only,
            )
        })
        out[month] = parents
    return out


def _traffic_field(rec: dict, *keys: str):
    for k in keys:
        if k in rec and rec[k] not in (None, ""):
            return rec[k]
    return None


def run_monthly_traffic_merge(
    monthly_valid_data: dict,
    monthly_traffic_records: list[dict],
    months: list[str],
    out_dir,
    *,
    log: Callable[[str], None] | None = None,
) -> dict:
    """将 14.5 按月流量来源记录按 (month, asin) 合并回月度有效变体快照。"""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    # 按 (month, asin) 建索引；同一 ASIN 多条时保留 traffic_count 更大者（对齐步骤14口径）
    traffic_by_ma: dict[tuple[str, str], dict] = {}
    for rec in monthly_traffic_records or []:
        if not isinstance(rec, dict):
            continue
        m = str(_traffic_field(rec, "month", "月份") or "").strip()
        a = norm_asin(_traffic_field(rec, "asin", "变体ASIN", "子ASIN", "ASIN", "variant_asin"))
        if not m or not a:
            continue
        cnt = to_float(_traffic_field(rec, "traffic_count", "全部流量词", "流量词数", "流量关键词数", "关键词数", "词数"))
        words = str(_traffic_field(rec, "traffic_words", "流量词", "流量关键词", "关键词") or "").strip()
        pa = norm_asin(_traffic_field(rec, "parent_asin", "父ASIN", "父体ASIN"))

        key = (m, a)
        prev = traffic_by_ma.get(key)
        if prev is None:
            traffic_by_ma[key] = {
                "month": m,
                "asin": a,
                "parent_asin": pa,
                "traffic_count": cnt,
                "traffic_words": words,
            }
            continue

        prev_cnt = prev.get("traffic_count")
        take_new = (
            (cnt is not None and (prev_cnt is None or cnt > prev_cnt))
            or (cnt == prev_cnt and words and not prev.get("traffic_words"))
        )
        if take_new:
            traffic_by_ma[key] = {
                "month": m,
                "asin": a,
                "parent_asin": pa or prev.get("parent_asin") or "",
                "traffic_count": cnt,
                "traffic_words": words or prev.get("traffic_words") or "",
            }
        elif words and not prev.get("traffic_words"):
            prev["traffic_words"] = words

    merged_doc = copy.deepcopy(monthly_valid_data or {})
    merged_doc["months"] = list(months)
    families_by_month = merged_doc.setdefault("families_by_month", {})

    if log:
        log(f"开始 14.5 按月流量来源合并: 流量记录={len(monthly_traffic_records or [])}, 去重索引={len(traffic_by_ma)}, 月份数={len(months)}")

    csv_rows: list[dict] = []
    month_stats: dict[str, dict] = {}

    for month in months:
        fams = families_by_month.get(month) or {}
        m_children = 0
        hit_traffic = 0
        hit_comp = 0
        missing = 0

        for parent_asin in sorted(fams):
            fam = fams[parent_asin]
            for child in fam.get("children") or []:
                m_children += 1
                asin = norm_asin(child.get("asin"))
                t_rec = traffic_by_ma.get((month, asin))
                if t_rec is not None and t_rec.get("traffic_count") is not None:
                    child["traffic_count"] = t_rec["traffic_count"]
                    if t_rec.get("traffic_words"):
                        child["traffic_words"] = t_rec["traffic_words"]
                    child["traffic_source"] = "ss_traffic_month"
                    hit_traffic += 1
                else:
                    if t_rec is not None and t_rec.get("traffic_words") and not child.get("traffic_words"):
                        child["traffic_words"] = t_rec["traffic_words"]
                    existing_cnt = to_float(child.get("traffic_count"))
                    if existing_cnt is not None:
                        child["traffic_count"] = existing_cnt
                        child["traffic_source"] = "ss_competitor_month"
                        hit_comp += 1
                    else:
                        child["traffic_count"] = None
                        child["traffic_source"] = ""
                        missing += 1

                csv_rows.append({
                    "month": month,
                    "parent_asin": fam.get("parent_asin") or parent_asin,
                    "asin": asin,
                    "traffic_count": child.get("traffic_count"),
                    "traffic_words": child.get("traffic_words") or "",
                    "traffic_source": child.get("traffic_source") or "",
                })

        month_stats[month] = {
            "families": len(fams),
            "children": m_children,
            "ss_traffic_month": hit_traffic,
            "ss_competitor_month": hit_comp,
            "missing": missing,
        }
        if log:
            log(
                f"月份 {month}: 父体 {len(fams)}, 变体 {m_children} | "
                f"流量命中(ss_traffic_month={hit_traffic}, ss_competitor_month={hit_comp}, 缺失={missing})"
            )

    p_json = out_path / "monthly_valid_variants_with_traffic.json"
    p_csv = out_path / "monthly_traffic.csv"
    write_json_atomic(p_json, merged_doc)
    write_csv(
        p_csv,
        csv_rows,
        ["month", "parent_asin", "asin", "traffic_count", "traffic_words", "traffic_source"],
    )

    return {
        "data": merged_doc,
        "stats": month_stats,
        "files": {
            "monthly_valid_variants_with_traffic": str(p_json),
            "monthly_traffic_csv": str(p_csv),
        },
    }
