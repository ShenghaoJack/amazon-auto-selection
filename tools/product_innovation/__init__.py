"""新老品四维分析。可由步骤 19 调用或独立复算已交付的标准化月表。"""
from collections import Counter
from datetime import date
from pathlib import Path

from core.mcp import _marketplace
from tools.brand_monthly_split.config import write_json_atomic
from .analysis import analyze
from .brand_ladder import analyze_brands
from .growth import CONFIRMED, EARLY, PENDING, evaluate
from .sources import DIMENSIONS, attach_bsr, read_source
from .verify import PSEUDO_LEVEL, verify_pending_deltas


def _refresh_matrix_after_verify(data: dict) -> None:
    """AI 定向核验剔除伪创新后，同步刷新四维架构矩阵中的机会数与待验证方案。"""
    active = [d for d in data.get("deltas", []) if d.get("level") != PSEUDO_LEVEL]
    for row in data.get("matrix", []):
        sub, dim = row.get("subtype"), row.get("dim")
        diff = [d for d in active if d.get("subtype") == sub and d.get("dim") == dim]
        pri_obs = sorted({f"{x['attr']}={x['value']}" for x in diff if x.get("level") == "优先关注"})
        tri_obs = sorted({f"{x['attr']}={x['value']}" for x in diff if x.get("level") == "单品试水"})
        pen_obs = sorted({f"{x['attr']}={x['value']}" for x in diff if x.get("level") == "待核"})
        obs_lines = []
        if pri_obs:
            obs_lines.append(f"优先({len(pri_obs)})：" + "、".join(pri_obs))
        if tri_obs:
            obs_lines.append(f"单品({len(tri_obs)})：" + "、".join(tri_obs))
        if pen_obs:
            obs_lines.append(f"待核({len(pen_obs)})：" + "、".join(pen_obs))
        row["priority"] = len(pri_obs)
        row["trial"] = len(tri_obs)
        row["confirmed"] = len(pri_obs) + len(tri_obs)
        row["pending"] = len(pen_obs)
        row["observations"] = "\n".join(obs_lines)


def _enrich_counts_market_metrics(counts: list[dict], products: dict, facts: list[dict]) -> None:
    """为每个细分类型补充价格带、12个月总销量/销额、占比与新品销量占比。"""
    sales_by_asin: dict[str, float] = {}
    rev_by_asin: dict[str, float] = {}
    for row in facts or []:
        asin = row["asin"]
        if row.get("sales") is not None:
            sales_by_asin[asin] = sales_by_asin.get(asin, 0.0) + float(row["sales"])
        rev = row.get("revenue")
        if rev is None and row.get("sales") is not None and row.get("price") is not None:
            rev = float(row["sales"]) * float(row["price"])
        if rev is not None:
            rev_by_asin[asin] = rev_by_asin.get(asin, 0.0) + float(rev)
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
        c["price_avg"] = round(sum(prices) / len(prices), 2) if prices else None
        c["sales_total"] = round(sub_sales, 1)
        c["sales_share"] = round(sub_sales / total_cat_sales, 4) if total_cat_sales > 0 else 0.0
        c["revenue_total"] = round(sub_rev, 2)
        c["revenue_share"] = round(sub_rev / total_cat_rev, 4) if total_cat_rev > 0 else 0.0
        c["new_sales_share"] = round(new_sales / sub_sales, 4) if sub_sales > 0 else 0.0
        c["new_revenue_share"] = round(new_rev / sub_rev, 4) if sub_rev > 0 else 0.0


def run_analysis(source, output, *, market, cache=None, provider=None, llm=None, verify_cache=None, log=print):
    from .report import export

    source, output = Path(source), Path(output)
    cache = Path(cache) if cache else source.with_name("keepa_monthly_cache.json")
    vcache = Path(verify_cache) if verify_cache else (output / "ai_peer_verify_cache.json")
    end, products, facts, dims, warnings = read_source(source, online=provider is not None)
    month = end.isoformat()[:7]
    site = _marketplace(market)
    attach_bsr(facts, products, cache, site, provider, log, warnings)
    families, cohorts, variants, events = evaluate(facts, products, month)
    data = analyze(products, dims, variants, month)
    _enrich_counts_market_metrics(data["counts"], products, facts)
    brand_analysis = analyze_brands(products, dims, facts, variants)
    verify_stats = verify_pending_deltas(source, data["deltas"], llm=llm, cache_path=vcache, log=log)
    if verify_stats.get("pseudo"):
        _refresh_matrix_after_verify(data)
    ages = Counter(p["age"] for p in products.values())
    statuses = Counter(v["status"] for v in variants)
    summary = dict(market=site, as_of=end.isoformat(), source=source.name,
                   variants=len(products), rows=len(facts), subtypes=len(data["counts"]),
                   old=ages["老品"], new=ages["新品"], unknown=ages["未知"],
                   untyped=sum(not p["subtype"] for p in products.values()),
                   attrs=len(dims), bsr_rows=sum(f["bsr"] is not None for f in facts),
                   families=len(families), evaluated=sum(x["label"] != EARLY for x in families),
                   stable=sum(x["label"] == "稳定成长" for x in families),
                   confirmed=statuses[CONFIRMED], pending=statuses[PENDING],
                   dimensions={d: sum(x["dim"] == d and x.get("level") != PSEUDO_LEVEL for x in data["deltas"]) for d in DIMENSIONS},
                   ai_verify=verify_stats,
                   warnings=warnings)
    data.update(summary=summary, families=families, cohorts=cohorts, variants=variants, events=events,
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
