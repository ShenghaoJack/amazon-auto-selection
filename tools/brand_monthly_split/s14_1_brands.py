"""14.1 品牌筛选：只读步骤14「AI已补充」页，按新老品 × 销量/销额 60% 累计筛选品牌白名单。"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Callable

import openpyxl

from core.traffic_fields import (
    NEW_PRODUCT_MAX_DAYS,
    classify_lifecycle,
    parse_listed_date_local,
)
from tools.brand_monthly_split.config import (
    STEP14_SHEET,
    file_sha256,
    norm_asin,
    parse_reference_date,
    to_float,
    write_csv,
    write_json_atomic,
)

_EMPTY_BRANDS = {"", "未知", "nan", "none", "null", "na", "n/a", "-"}

_COL_ALIASES = {
    "asin": ("变体ASIN", "ASIN", "子ASIN", "子体ASIN"),
    "parent_asin": ("父ASIN", "parent_asin"),
    "brand": ("品牌", "Brand", "brand"),
    "sales": ("变体月销量", "月销量", "销量", "monthly_sales"),
    "revenue": ("变体月销额", "月销售额($)", "月销额", "销售额", "monthly_revenue"),
    "price": ("价格", "价格($)", "price"),
    "listed_date": ("上架时间", "上架日期", "上市时间", "list_date"),
    "listed_days": ("上架天数", "listed_days"),
    "lifecycle": ("新老品",),
    "title": ("标题", "商品标题", "title"),
}


def _find_col(headers: list[str], aliases: tuple[str, ...]) -> int | None:
    hmap = {h: i for i, h in enumerate(headers)}
    for a in aliases:
        if a in hmap:
            return hmap[a]
    lower_map = {h.lower(): i for i, h in enumerate(headers)}
    for a in aliases:
        if a.lower() in lower_map:
            return lower_map[a.lower()]
    return None


def _cumulative_cutoff(rows: list[dict], metric_key: str, group: str, threshold: float) -> list[dict]:
    """对单组单指标降序累计至 >= threshold（含跨线那一行）。"""
    valid = [r for r in rows if (r.get(metric_key) or 0.0) > 0]
    total = sum(r[metric_key] for r in valid)
    if total <= 0:
        return []
    sec_key = "revenue" if metric_key == "sales" else "sales"
    ordered = sorted(
        valid,
        key=lambda r: (-(r.get(metric_key) or 0.0), -(r.get(sec_key) or 0.0), r["asin"]),
    )
    cum = 0.0
    out: list[dict] = []
    reached = False
    for rank, r in enumerate(ordered, start=1):
        val = r[metric_key]
        share = val / total
        cum += share
        selected = not reached
        if cum >= threshold:
            reached = True
        out.append({
            "lifecycle": group,
            "metric": metric_key,
            "rank": rank,
            "asin": r["asin"],
            "brand": r["brand"],
            "metric_value": round(val, 4),
            "total_value": round(total, 4),
            "share": round(share, 6),
            "cum_share": round(cum, 6),
            "selected": selected,
        })
    return out


@contextmanager
def open_brand_rows(xlsx_path: Path, sheet_name: str = STEP14_SHEET):
    """预检与正式筛选共享工作表、表头和列别名的校验。"""
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        if sheet_name not in wb.sheetnames:
            raise ValueError(f"工作簿 {xlsx_path.name} 缺少工作表「{sheet_name}」")
        ws = wb[sheet_name]
        it = ws.iter_rows(values_only=True)
        raw_head = next(it, None)
        if not raw_head:
            raise ValueError(f"工作表「{sheet_name}」为空")
        headers = [str(c or "").strip() for c in raw_head]
        idx = {k: _find_col(headers, aliases) for k, aliases in _COL_ALIASES.items()}
        if idx["asin"] is None or idx["brand"] is None:
            raise ValueError("AI已补充页缺少必备列（变体ASIN / 品牌）")
        if idx["sales"] is None:
            raise ValueError("AI已补充页缺少销量列（变体月销量 / 月销量）")
        yield headers, idx, it
    finally:
        wb.close()


def run_brand_selection(
    step14_xlsx_path,
    out_dir,
    *,
    reference_date,
    cum_threshold: float = 0.60,
    sheet_name: str = STEP14_SHEET,
    max_new_days: int = NEW_PRODUCT_MAX_DAYS,
    log: Callable[[str], None] | None = None,
) -> dict:
    """读取步骤14工作簿 AI已补充 页，输出品牌白名单、入选ASIN明细、累计占比与未知生命周期清单。"""
    xlsx_path = Path(step14_xlsx_path)
    if not xlsx_path.is_file():
        raise FileNotFoundError(f"缺少步骤14输入工作簿: {xlsx_path}")
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    ref_date = parse_reference_date(reference_date)
    source_hash = file_sha256(xlsx_path)
    if log:
        log(f"读取步骤14工作簿: {xlsx_path.name} (sheet={sheet_name}, sha256={source_hash[:12]}), 基准日={ref_date.isoformat()}, 阈值={cum_threshold:.0%}")

    with open_brand_rows(xlsx_path, sheet_name) as (headers, idx, it):
        raw_rows: list[dict] = []
        skipped_empty_brand = 0
        for rno, row in enumerate(it, start=2):
            def _val(key: str):
                ci = idx.get(key)
                return row[ci] if (ci is not None and ci < len(row)) else None

            asin = norm_asin(_val("asin"))
            brand = str(_val("brand") or "").strip()
            if not asin or brand.lower() in _EMPTY_BRANDS:
                skipped_empty_brand += 1
                continue

            sales = to_float(_val("sales"))
            revenue = to_float(_val("revenue"))
            price = to_float(_val("price"))
            if revenue is None and sales is not None and price is not None and sales >= 0 and price >= 0:
                revenue = round(sales * price, 2)

            listed_raw = _val("listed_date")
            listed_dt, listed_iso = parse_listed_date_local(listed_raw)
            listed_days_raw = to_float(_val("listed_days"))
            if listed_dt is None and listed_days_raw is not None and listed_days_raw >= 0:
                listed_dt = ref_date - timedelta(days=int(round(listed_days_raw)))
                listed_iso = listed_dt.isoformat()

            days, lifecycle = classify_lifecycle(listed_dt, ref_date, max_new_days=max_new_days)
            raw_rows.append({
                "source_row": rno,
                "asin": asin,
                "parent_asin": norm_asin(_val("parent_asin")),
                "brand": brand,
                "brand_key": brand.casefold(),
                "sales": sales,
                "revenue": revenue,
                "price": price,
                "listed_raw": "" if listed_raw is None else str(listed_raw).strip(),
                "listed_date": listed_iso,
                "listed_days": days,
                "lifecycle": lifecycle,
                "title": str(_val("title") or "").strip()[:160],
            })
    # 按 ASIN 去重（保留销量/销额更高的有效记录）
    by_asin: dict[str, dict] = {}
    duplicate_count = 0
    for r in raw_rows:
        prev = by_asin.get(r["asin"])
        if prev is None:
            by_asin[r["asin"]] = r
        else:
            duplicate_count += 1
            prev_score = ((prev["sales"] or -1.0), (prev["revenue"] or -1.0))
            cur_score = ((r["sales"] or -1.0), (r["revenue"] or -1.0))
            if cur_score > prev_score:
                by_asin[r["asin"]] = r

    deduped = list(by_asin.values())
    unknown_rows = [r for r in deduped if r["lifecycle"] == "未知"]
    invalid_sales_rows = [
        r for r in deduped
        if r["lifecycle"] != "未知" and (r["sales"] is None or r["sales"] <= 0)
    ]
    eligible = [
        r for r in deduped
        if r["lifecycle"] in ("新品", "老品") and r["sales"] is not None and r["sales"] > 0
    ]

    cum_details: list[dict] = []
    selected_sources: dict[str, list[dict]] = {}
    for grp in ("新品", "老品"):
        grp_rows = [r for r in eligible if r["lifecycle"] == grp]
        for metric in ("sales", "revenue"):
            det = _cumulative_cutoff(grp_rows, metric, grp, cum_threshold)
            cum_details.extend(det)
            for item in det:
                if item["selected"]:
                    selected_sources.setdefault(item["asin"], []).append(item)

    selected_asins_rows: list[dict] = []
    brand_map: dict[str, dict] = {}
    for asin, hits in sorted(selected_sources.items()):
        rec = by_asin[asin]
        bkey = rec["brand_key"]
        if bkey not in brand_map:
            brand_map[bkey] = {
                "brand": rec["brand"],
                "brand_key": bkey,
                "asins": set(),
                "lifecycles": set(),
                "metrics": set(),
                "provenance": [],
            }
        bm = brand_map[bkey]
        bm["asins"].add(asin)
        for h in hits:
            bm["lifecycles"].add(h["lifecycle"])
            bm["metrics"].add(h["metric"])
            bm["provenance"].append({
                "asin": asin,
                "lifecycle": h["lifecycle"],
                "metric": h["metric"],
                "rank": h["rank"],
                "share": h["share"],
                "cum_share": h["cum_share"],
            })
        selected_asins_rows.append({
            "asin": asin,
            "parent_asin": rec["parent_asin"],
            "brand": rec["brand"],
            "lifecycle": rec["lifecycle"],
            "listed_date": rec["listed_date"],
            "listed_days": rec["listed_days"],
            "sales": rec["sales"],
            "revenue": rec["revenue"],
            "selected_by": sorted({f"{h['lifecycle']}:{h['metric']}" for h in hits}),
            "title": rec["title"],
        })

    brands_out = []
    for bm in sorted(brand_map.values(), key=lambda x: (-len(x["asins"]), x["brand"].casefold())):
        brands_out.append({
            "brand": bm["brand"],
            "selected_asin_count": len(bm["asins"]),
            "selected_asins": sorted(bm["asins"]),
            "lifecycles": sorted(bm["lifecycles"]),
            "metrics": sorted(bm["metrics"]),
            "provenance": bm["provenance"],
        })

    unknown_out = [
        {
            "asin": r["asin"],
            "parent_asin": r["parent_asin"],
            "brand": r["brand"],
            "listed_raw": r["listed_raw"],
            "sales": r["sales"],
            "revenue": r["revenue"],
            "reason": "上架时间缺失或无法解析" if r["lifecycle"] == "未知" else "销量缺失或<=0",
            "title": r["title"],
        }
        for r in (unknown_rows + invalid_sales_rows)
    ]

    whitelist_doc = {
        "reference_date": ref_date.isoformat(),
        "cum_threshold": cum_threshold,
        "max_new_days": max_new_days,
        "source_xlsx": str(xlsx_path),
        "source_sheet": sheet_name,
        "source_sha256": source_hash,
        "ai_supplement_columns": headers,
        "stats": {
            "raw_valid_rows": len(raw_rows),
            "skipped_empty_brand": skipped_empty_brand,
            "duplicate_asins": duplicate_count,
            "deduped_asins": len(deduped),
            "unknown_lifecycle": len(unknown_rows),
            "invalid_sales": len(invalid_sales_rows),
            "eligible_new": sum(1 for r in eligible if r["lifecycle"] == "新品"),
            "eligible_old": sum(1 for r in eligible if r["lifecycle"] == "老品"),
            "selected_asins": len(selected_asins_rows),
            "selected_brands": len(brands_out),
        },
        "brands": brands_out,
    }

    p_wl = out_path / "brand_whitelist.json"
    p_asins = out_path / "selected_asins.csv"
    p_cum = out_path / "cum_share_detail.csv"
    p_unk = out_path / "unknown_lifecycle.csv"

    write_json_atomic(p_wl, whitelist_doc)
    write_csv(
        p_asins,
        selected_asins_rows,
        ["asin", "parent_asin", "brand", "lifecycle", "listed_date", "listed_days",
         "sales", "revenue", "selected_by", "title"],
    )
    write_csv(
        p_cum,
        cum_details,
        ["lifecycle", "metric", "rank", "asin", "brand", "metric_value",
         "total_value", "share", "cum_share", "selected"],
    )
    write_csv(
        p_unk,
        unknown_out,
        ["asin", "parent_asin", "brand", "listed_raw", "sales", "revenue", "reason", "title"],
    )
    if log:
        st = whitelist_doc["stats"]
        top_names = ", ".join(b["brand"] for b in brands_out[:12]) + (" ..." if len(brands_out) > 12 else "")
        log(
            f"清洗统计: 有效行 {st['raw_valid_rows']}, 跳空品牌 {st['skipped_empty_brand']}, "
            f"去重重复 {st['duplicate_asins']}, 未知生命周期 {st['unknown_lifecycle']}, 无效销量 {st['invalid_sales']}"
        )
        log(
            f"60%筛选完成: 新品候选 {st['eligible_new']} / 老品候选 {st['eligible_old']} → "
            f"入选 ASIN {st['selected_asins']} 个 → 去重品牌 {st['selected_brands']} 个 ({top_names})"
        )

    return {
        "brand_whitelist": whitelist_doc,
        "files": {
            "brand_whitelist": str(p_wl),
            "selected_asins": str(p_asins),
            "cum_share_detail": str(p_cum),
            "unknown_lifecycle": str(p_unk),
        },
    }
