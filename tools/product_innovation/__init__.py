"""新老品四维分析。可由步骤 19 调用或独立复算已交付的标准化月表。"""
from datetime import date
from pathlib import Path
from collections import defaultdict

from core.mcp import _marketplace
from tools.brand_monthly_split.config import write_json_atomic
from .analysis import METRICS_VERSION, analyze, clean_brand_name, sales_rev_maps, update_signals
from .brand_ladder import BRAND_LADDER_VERSION, _tier_price, analyze_brands
from .growth import CONFIRMED, EARLY, PENDING, evaluate
from .sources import DIMENSIONS, attach_bsr, read_source
from .verify import PSEUDO_LEVEL, verify_pending_deltas


def _attach_variant_sales_series(data: dict) -> dict:
    """为旧快照/旧版variants补充当前ASIN月度销量序列（不修改调用方传入对象）。"""
    variants = data.get("variants") or []
    monthly = data.get("monthly") or []
    if not variants or not monthly:
        return data
    if all(isinstance(v.get("sales_series"), list) for v in variants):
        return data
    by_asin = defaultdict(list)
    for row in monthly:
        asin = str(row.get("asin") or "").upper()
        if not asin or row.get("sales") is None:
            continue
        try:
            by_asin[asin].append((str(row.get("month") or ""), float(row["sales"])))
        except (TypeError, ValueError):
            continue
    out = []
    for v in variants:
        if isinstance(v.get("sales_series"), list):
            out.append(v)
            continue
        asin = str(v.get("asin") or "").upper()
        pts = sorted(by_asin.get(asin) or [], key=lambda item: item[0])
        out.append({**v, "sales_series": [{"month": m, "sales": s} for m, s in pts]})
    return {**data, "variants": out}


def refresh_metrics(data: dict) -> dict:
    """旧版完整快照只在内存复算。沿用当时的商品、成长状态和核验结论，不读取后续交付。"""
    data = _attach_variant_sales_series(data)
    summary = data.get("summary") or {}
    if summary.get("metrics_version") is not None:
        mv = int(summary.get("metrics_version") or 0)
        if mv >= METRICS_VERSION and summary.get("brand_ladder_version") == BRAND_LADDER_VERSION:
            return data
        if mv >= METRICS_VERSION:
            source = data.get("products") or []
            rows = list(source.values()) if isinstance(source, dict) else source
            dims = {b["attr"]: b["dim"] for b in data.get("baseline") or []
                    if b.get("attr") and b.get("dim") in DIMENSIONS}
            monthly = data.get("monthly") or []
            variants = data.get("variants") or []
            if rows and dims and monthly:
                products = {r["asin"]: {**r, "brand": clean_brand_name(r.get("brand"))} for r in rows if r.get("asin")}
                return {
                    **data,
                    "summary": {**summary, "brand_ladder_version": BRAND_LADDER_VERSION},
                    "brand_analysis": analyze_brands(products, dims, monthly, variants),
                }
            return data
    source = data.get("products") or []
    rows = list(source.values()) if isinstance(source, dict) else source
    dims = {b["attr"]: b["dim"] for b in data.get("baseline") or []
            if b.get("attr") and b.get("dim") in DIMENSIONS}
    variants = data.get("variants") or []
    end = str(summary.get("as_of") or "")[:7]
    # 早期只有汇总或裁剪过的报告，无法可靠推断各方案覆盖率或去重数。
    monthly = data.get("monthly") or []
    if (not rows or not dims or not end or len(rows) != summary.get("variants", len(rows))
            or len(dims) != summary.get("attrs", len(dims))
            or len(monthly) != summary.get("rows", len(monthly))
            or (data.get("brand_analysis") and not monthly)):
        return data
    if any(not isinstance(v, dict) or v.get("status") not in
           {CONFIRMED, PENDING, EARLY, "未成长对照", "末月未观察到"} for v in variants):
        return data
    if any(not isinstance(p, dict) or not p.get("asin") or "age" not in p or "subtype" not in p
           or not isinstance(p.get("attrs"), dict) or not dims.keys() <= p["attrs"].keys()
           for p in rows):
        return data
    products = {p["asin"]: dict(p) for p in rows}
    new_ids = {a for a, p in products.items() if p["age"] == "新品"}
    if (len(products) != len(rows) or len(variants) != len(new_ids)
            or {v.get("asin") for v in variants} != new_ids):
        return data
    for p in products.values():
        p.setdefault("brand", "")
        p.setdefault("source_row", None)
        p.setdefault("price", None)

    if monthly:
        sales_by_asin, rev_by_asin = sales_rev_maps(monthly, products=products)
    else:
        # 极老快照没有monthly字段时保持等权兼容；有monthly但销量/销额全0则按方案C无数据。
        sales_by_asin = rev_by_asin = None
    fresh = analyze(products, dims, variants, end, sales_by_asin=sales_by_asin, rev_by_asin=rev_by_asin)
    # 只恢复同一差异的 AI 证据，已剔除项仍参与留痕但不计为有效线索。
    def delta_key(row):
        return tuple(row.get(k) for k in ("subtype", "dim", "attr", "value"))

    prior = {delta_key(row): row for row in data.get("deltas") or []}
    for row in fresh["deltas"]:
        prev = prior.get(delta_key(row), {})
        row.update({k: prev[k] for k in ("ai_verify", "ai_evidence", "ai_stats") if k in prev})
        if prev.get("level") == PSEUDO_LEVEL:
            row["level"] = PSEUDO_LEVEL
    update_signals(fresh, products)
    old_counts = {r["subtype"]: r for r in data.get("counts") or []}
    fresh["counts"] = [{**old_counts.get(c["subtype"], {}), **c} for c in fresh["counts"]]
    if monthly:
        _enrich_counts_market_metrics(fresh["counts"], products, monthly)
    fresh_summary = {**summary, **fresh["summary"], "metrics_replayed": True}
    if monthly:
        fresh_summary["brand_ladder_version"] = BRAND_LADDER_VERSION
    fresh["summary"] = fresh_summary
    if monthly:
        fresh["brand_analysis"] = analyze_brands(products, dims, monthly, variants)
    return {**data, **fresh}


def _enrich_counts_market_metrics(counts: list[dict], products: dict, facts: list[dict]) -> None:
    """为每个细分类型补充价格带、12个月总销量/销额、占比与新品销量占比。"""
    sales_by_asin, rev_by_asin = sales_rev_maps(facts, products=products)
    by_sub: dict[str, list[dict]] = {}
    for p in products.values():
        sub = (p.get("subtype") or "").strip()
        if sub:
            by_sub.setdefault(sub, []).append(p)
    total_cat_sales = sum(sales_by_asin.get(p["asin"], 0.0) for xs in by_sub.values() for p in xs)
    total_cat_rev = sum(rev_by_asin.get(p["asin"], 0.0) for xs in by_sub.values() for p in xs)
    for c in counts:
        items = by_sub.get(c["subtype"], [])
        prices = [float(p["price"]) for p in items if p.get("price") is not None]
        ratings = [float(p["rating"]) for p in items
                   if isinstance(p.get("rating"), (int, float)) and p["rating"] > 0]
        days = [int(p["days"]) for p in items
                if isinstance(p.get("days"), (int, float)) and p["days"] >= 0]
        listed = []
        for p in items:
            try:
                listed.append(date.fromisoformat(str(p.get("listed") or "")[:10]))
            except ValueError:
                pass
        c["rating_avg"] = round(sum(ratings) / len(ratings), 2) if ratings else None
        c["rating_count"] = len(ratings)
        c["listed_avg_days"] = round(sum(days) / len(days)) if days else None
        c["listed_avg_date"] = (
            date.fromordinal(round(sum(d.toordinal() for d in listed) / len(listed))).isoformat()
            if listed else None
        )
        sub_sales = sum(sales_by_asin.get(p["asin"], 0.0) for p in items)
        sub_rev = sum(rev_by_asin.get(p["asin"], 0.0) for p in items)
        new_sales = sum(sales_by_asin.get(p["asin"], 0.0) for p in items if p.get("age") == "新品")
        new_rev = sum(rev_by_asin.get(p["asin"], 0.0) for p in items if p.get("age") == "新品")
        c["price_min"] = round(min(prices), 2) if prices else None
        c["price_max"] = round(max(prices), 2) if prices else None
        c["price_avg"] = _tier_price(items, sales_by_asin, rev_by_asin)
        c["sales_total"] = round(sub_sales, 1)
        c["sales_share"] = round(sub_sales / total_cat_sales, 4) if total_cat_sales > 0 else 0.0
        c["revenue_total"] = round(sub_rev, 2)
        c["revenue_share"] = round(sub_rev / total_cat_rev, 4) if total_cat_rev > 0 else 0.0
        c["new_sales_share"] = round(new_sales / sub_sales, 4) if sub_sales > 0 else 0.0
        c["new_revenue_share"] = round(new_rev / sub_rev, 4) if sub_rev > 0 else 0.0


def run_analysis(source, output, *, market, cache=None, provider=None, llm=None, verify_cache=None, log=print):
    from core.substep_progress import SubstepTracker
    from .report import export

    source, output = Path(source), Path(output)
    tracker = SubstepTracker(output, 19)
    tracker.reset()
    cache = Path(cache) if cache else source.with_name("keepa_monthly_cache.json")
    vcache = Path(verify_cache) if verify_cache else (output / "ai_peer_verify_cache.json")

    with tracker.stage("19.1"):
        end, products, facts, dims, warnings = read_source(source, online=provider is not None)
        month = end.isoformat()[:7]
        site = _marketplace(market)

    with tracker.stage("19.2"):
        attach_bsr(facts, products, cache, site, provider, log, warnings)

    with tracker.stage("19.3"):
        families, cohorts, variants, events = evaluate(facts, products, month)

    with tracker.stage("19.4"):
        sales_by_asin, rev_by_asin = sales_rev_maps(facts, products=products)
        data = analyze(products, dims, variants, month, sales_by_asin=sales_by_asin, rev_by_asin=rev_by_asin)
        _enrich_counts_market_metrics(data["counts"], products, facts)

    with tracker.stage("19.5"):
        brand_analysis = analyze_brands(products, dims, facts, variants)

    if llm is None:
        tracker.skip("19.6", "未启用 AI 定向核验")
        verify_stats = verify_pending_deltas(source, data["deltas"], llm=None, cache_path=vcache, log=log)
    else:
        with tracker.stage("19.6"):
            verify_stats = verify_pending_deltas(source, data["deltas"], llm=llm, cache_path=vcache, log=log)
            if verify_stats.get("pseudo"):
                update_signals(data, products)

    with tracker.stage("19.7"):
        summary = data["summary"]
        summary.update(market=site, as_of=end.isoformat(), source=source.name, rows=len(facts),
                       brand_ladder_version=BRAND_LADDER_VERSION,
                       attrs=len(dims), bsr_rows=sum(f["bsr"] is not None for f in facts),
                       families=len(families), evaluated=sum(x["label"] != EARLY for x in families),
                       stable=sum(x["label"] == "稳定成长" for x in families),
                       ai_verify=verify_stats, warnings=warnings)
        data.update(families=families, cohorts=cohorts, variants=variants, events=events,
                    products=list(products.values()), monthly=facts, brand_analysis=brand_analysis)
        voc = [dict(asin=v["asin"], family=v["family"], subtype=v["subtype"], status=v["status"],
                    reasons=v["reasons"], features=[dict(dim=d["dim"], attr=d["attr"], value=d["value"],
                                                         level=d["level"], task=d["task"])
                                                  for d in data["deltas"]
                                                  if d.get("level") != PSEUDO_LEVEL and v["asin"] in d["asins"].split("、")])
               for v in variants if v["status"] in (CONFIRMED, PENDING)]
        output.mkdir(parents=True, exist_ok=True)
        export(data, output / "新老品四维分析.xlsx")
        write_json_atomic(output / "innovation.json", data)
        write_json_atomic(output / "voc_candidates.json", voc)
        write_json_atomic(output / "summary.json", summary)
    return summary
