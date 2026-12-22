"""14.2 多关键词多品牌扩搜：批拆分、批量溯源校验（不清晰回退逐组合）及导出接入留痕。"""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Callable, Iterable

import openpyxl

from tools.brand_monthly_split.config import (
    norm_asin,
    now_iso,
    read_json,
    to_float,
    write_csv,
    write_json_atomic,
)

_FIELD_ALIASES = {
    "asin": ("ASIN", "变体ASIN", "子ASIN", "asin"),
    "parent_asin": ("父ASIN", "parent_asin", "Parent ASIN"),
    "title": ("商品标题", "标题", "title", "Title"),
    "page_brand": ("品牌", "页面品牌", "brand", "Brand", "page_brand"),
    "monthly_sales": ("月销量", "销量", "销量(父)", "monthly_sales", "sales"),
    "child_sales_tier": ("子体销量", "子体月销量", "child_sales", "child_sales_tier"),
    "variant_count": ("变体数", "variant_count"),
    "listed_date_raw": ("上架时间", "上架日期", "listed_date", "listed_date_raw"),
    "price": ("价格($)", "价格", "price", "Price"),
    "keyword": ("关键词", "搜索词", "keyword", "Keyword"),
    "brand_query": ("查询品牌", "目标品牌", "brand_query"),
    "source": ("来源", "source"),
    "query_time": ("查询时间", "query_time"),
    "batch_id": ("批次", "batch_id"),
    "month": ("月份", "月", "month"),
    "traffic_count": ("流量词数", "关键词数", "traffic_count"),
}


def build_expand_batches(
    keywords: list[str],
    brands: list[str],
    *,
    batch_limit: int = 20,
    mode: str = "auto",
) -> list[dict]:
    """按平台上限拆批；batch/auto 走多词×分批品牌，pair 回退到单关键词×单品牌逐组合。"""
    clean_kws = [str(k).strip() for k in keywords if str(k).strip()]
    clean_brands = [str(b).strip() for b in brands if str(b).strip()]
    if not clean_kws or not clean_brands:
        return []
    limit = max(1, int(batch_limit))
    batches: list[dict] = []
    if mode == "pair":
        idx = 0
        for kw in clean_kws:
            for br in clean_brands:
                idx += 1
                batches.append({
                    "batch_id": f"P{idx:04d}",
                    "mode": "pair",
                    "keywords": [kw],
                    "brands": [br],
                })
        return batches

    kw_chunks = [clean_kws[i:i + limit] for i in range(0, len(clean_kws), limit)]
    br_chunks = [clean_brands[i:i + limit] for i in range(0, len(clean_brands), limit)]
    idx = 0
    for kc in kw_chunks:
        for bc in br_chunks:
            idx += 1
            batches.append({
                "batch_id": f"B{idx:03d}",
                "mode": "batch",
                "keywords": kc,
                "brands": bc,
            })
    return batches


def validate_batch_provenance(records: Iterable[dict]) -> bool:
    """校验批量导出是否每条都具备明确的 keyword + brand_query 溯源；否则应回退到逐组合模式。"""
    rows = list(records)
    if not rows:
        return False
    for r in rows:
        if not isinstance(r, dict):
            return False
        kw = str(r.get("keyword") or r.get("关键词") or "").strip()
        br = str(r.get("brand_query") or r.get("查询品牌") or r.get("目标品牌") or "").strip()
        if not kw or not br:
            return False
    return True


def _pick(row: dict, aliases: tuple[str, ...]):
    for a in aliases:
        if a in row and row[a] not in (None, ""):
            return row[a]
    lower = {str(k).lower(): v for k, v in row.items()}
    for a in aliases:
        v = lower.get(a.lower())
        if v not in (None, ""):
            return v
    return None


def _read_source_rows(path: Path) -> list[dict]:
    suf = path.suffix.lower()
    if suf in (".xlsx", ".xlsm"):
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb.active
            it = ws.iter_rows(values_only=True)
            head_raw = next(it, None)
            if not head_raw:
                return []
            head = [str(c or "").strip() for c in head_raw]
            out = []
            for rno, row in enumerate(it, start=2):
                rec = {head[i]: (row[i] if i < len(row) else None) for i in range(len(head)) if head[i]}
                rec["_source_row_no"] = rno
                out.append(rec)
            return out
        finally:
            wb.close()
    if suf == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            out = []
            for rno, rec in enumerate(csv.DictReader(fh), start=2):
                rec["_source_row_no"] = rno
                out.append(rec)
            return out
    if suf == ".jsonl":
        out = []
        for rno, ln in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
            ln = ln.strip()
            if ln:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    obj["_source_row_no"] = rno
                    out.append(obj)
        return out
    if suf == ".json":
        data = read_json(path, default=[])
        items = data.get("items") if isinstance(data, dict) else data
        if not isinstance(items, list):
            return []
        out = []
        for rno, obj in enumerate(items, start=1):
            if isinstance(obj, dict):
                rec = dict(obj)
                rec["_source_row_no"] = rno
                out.append(rec)
        return out
    raise ValueError(f"不支持的扩搜导入格式: {path}")


_ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")


def ingest_expand_exports(
    sources: list[dict | str | Path],
    out_dir,
    *,
    batch_log: list[dict] | None = None,
    failed_batches: list[dict] | None = None,
    log: Callable[[str], None] | None = None,
) -> dict:
    """接入卖家精灵批量/组合导出及 Amazon 搜索补充文件，去重前全量留存溯源信息。"""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    raw_records: list[dict] = []
    if log:
        log(f"开始接入扩搜导出数据: 来源文件/批次数={len(sources)}")

    for src_item in sources:
        if isinstance(src_item, dict) and "records" in src_item:
            meta = src_item
            rows = [dict(r) for r in (src_item.get("records") or []) if isinstance(r, dict)]
            src_name = str(meta.get("source_file") or "memory_records")
        else:
            meta = src_item if isinstance(src_item, dict) else {"path": src_item}
            fpath = Path(meta["path"])
            rows = _read_source_rows(fpath)
            src_name = fpath.name

        for idx, row in enumerate(rows, start=1):
            asin = norm_asin(_pick(row, _FIELD_ALIASES["asin"]))
            if not asin or not _ASIN_RE.fullmatch(asin):
                continue
            rno = row.get("_source_row_no", idx)
            keyword = str(_pick(row, _FIELD_ALIASES["keyword"]) or meta.get("keyword") or "").strip()
            brand_q = str(_pick(row, _FIELD_ALIASES["brand_query"]) or meta.get("brand_query") or "").strip()
            source = str(_pick(row, _FIELD_ALIASES["source"]) or meta.get("source") or "sellersprite_competitor").strip()
            qtime = str(_pick(row, _FIELD_ALIASES["query_time"]) or meta.get("query_time") or now_iso()).strip()
            bid = str(_pick(row, _FIELD_ALIASES["batch_id"]) or meta.get("batch_id") or "").strip()
            month = str(_pick(row, _FIELD_ALIASES["month"]) or meta.get("month") or "").strip()

            raw_records.append({
                "asin": asin,
                "parent_asin": norm_asin(_pick(row, _FIELD_ALIASES["parent_asin"])),
                "title": str(_pick(row, _FIELD_ALIASES["title"]) or "").strip(),
                "page_brand": str(_pick(row, _FIELD_ALIASES["page_brand"]) or "").strip(),
                "monthly_sales": to_float(_pick(row, _FIELD_ALIASES["monthly_sales"])),
                "child_sales_tier": str(_pick(row, _FIELD_ALIASES["child_sales_tier"]) or "").strip(),
                "variant_count": to_float(_pick(row, _FIELD_ALIASES["variant_count"])),
                "listed_date_raw": str(_pick(row, _FIELD_ALIASES["listed_date_raw"]) or "").strip(),
                "price": to_float(_pick(row, _FIELD_ALIASES["price"])),
                "traffic_count": to_float(_pick(row, _FIELD_ALIASES["traffic_count"])),
                "source": source,
                "keyword": keyword,
                "brand_query": brand_q,
                "query_time": qtime,
                "batch_id": bid,
                "month": month,
                "source_file": src_name,
                "source_row_no": rno,
            })

    # 去重前先全量写 JSONL
    p_raw = out_path / "raw_candidates.jsonl"
    p_raw.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in raw_records) + ("\n" if raw_records else ""),
        encoding="utf-8",
    )

    by_asin: dict[str, dict] = {}
    duplicates: list[dict] = []
    for r in raw_records:
        asin = r["asin"]
        if asin not in by_asin:
            norm = dict(r)
            norm["matched_keywords"] = [r["keyword"]] if r["keyword"] else []
            norm["matched_brands"] = [r["brand_query"]] if r["brand_query"] else []
            norm["sources"] = [r["source"]] if r["source"] else []
            norm["hit_count"] = 1
            by_asin[asin] = norm
        else:
            prev = by_asin[asin]
            prev["hit_count"] += 1
            if r["keyword"] and r["keyword"] not in prev["matched_keywords"]:
                prev["matched_keywords"].append(r["keyword"])
            if r["brand_query"] and r["brand_query"] not in prev["matched_brands"]:
                prev["matched_brands"].append(r["brand_query"])
            if r["source"] and r["source"] not in prev["sources"]:
                prev["sources"].append(r["source"])
            for fill_k in ("parent_asin", "title", "page_brand", "child_sales_tier", "listed_date_raw"):
                if not prev.get(fill_k) and r.get(fill_k):
                    prev[fill_k] = r[fill_k]
            for num_k in ("monthly_sales", "variant_count", "price", "traffic_count"):
                if prev.get(num_k) is None and r.get(num_k) is not None:
                    prev[num_k] = r[num_k]
            duplicates.append({
                "asin": asin,
                "source": r["source"],
                "keyword": r["keyword"],
                "brand_query": r["brand_query"],
                "batch_id": r["batch_id"],
                "source_file": r["source_file"],
                "source_row_no": r["source_row_no"],
                "kept_source_file": prev["source_file"],
                "kept_source_row_no": prev["source_row_no"],
            })

    candidates = list(by_asin.values())
    p_norm = out_path / "candidates_normalized.csv"
    p_dup = out_path / "duplicates.csv"
    p_blog = out_path / "batch_log.json"
    p_fail = out_path / "failed_batches.json"

    write_csv(
        p_norm,
        candidates,
        [
            "asin", "parent_asin", "brand_query", "page_brand", "title", "monthly_sales", "child_sales_tier",
            "variant_count", "listed_date_raw", "price", "traffic_count", "hit_count",
            "matched_keywords", "matched_brands", "sources", "source_file", "source_row_no",
        ],
    )
    write_csv(
        p_dup,
        duplicates,
        [
            "asin", "source", "keyword", "brand_query", "batch_id",
            "source_file", "source_row_no", "kept_source_file", "kept_source_row_no",
        ],
    )
    write_json_atomic(p_blog, batch_log or [])
    write_json_atomic(p_fail, failed_batches or [])
    prov_ok = validate_batch_provenance(raw_records)
    if log:
        log(
            f"扩搜汇总完成: 原始记录 {len(raw_records)} 条 → ASIN 去重后 {len(candidates)} 个 "
            f"(重复 {len(duplicates)} 条, 溯源完整={prov_ok})"
        )

    return {
        "raw_count": len(raw_records),
        "unique_count": len(candidates),
        "duplicate_count": len(duplicates),
        "provenance_complete": prov_ok,
        "candidates": candidates,
        "files": {
            "raw_candidates": str(p_raw),
            "candidates_normalized": str(p_norm),
            "duplicates": str(p_dup),
            "batch_log": str(p_blog),
            "failed_batches": str(p_fail),
        },
    }
