"""从同一份步骤 19 快照准备总结证据。数量、比较范围、分级和引用均由程序决定。"""
from collections import defaultdict
from hashlib import sha256
import json

from . import refresh_metrics
from .analysis import METRICS_VERSION, _brand_key, _has_token, _valid
from .growth import CONFIRMED, PENDING
from .sources import DIMENSIONS
from .verify import PSEUDO_LEVEL, VERDICT_CONFIRMED


ACTIONS = ("优先验证", "保持观察", "补充对照", "核对原文")
COUNT_KEYS = ("total", "old", "new", "unknown", "confirmed", "pending", "controls", "early",
              "missing_last", "signal_count", "signal_asins", "signal_families")


def fields(row, keys):
    return {key: row.get(key) for key in keys}


def _id(row):
    key = [row[k] for k in ("subtype", "dim", "attr", "value")]
    return "E" + sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()[:16]


def _group_stats(rows, attr, value):
    cells = [p["attrs"].get(attr) for p in rows]
    return [sum(_has_token(attr, cell, value) for cell in cells),
            sum(_valid(attr, cell) for cell in cells), len(rows)]


def _example(row, products, variants, months, families):
    asin = row["asin"]
    product, variant = products[asin], variants[asin]
    history = months.get(asin, [])
    family = product.get("family") or variant.get("family")
    return dict(asin=asin, price=row.get("price"), source_row=row.get("source_row"),
                family=family, brand=product.get("brand"), family_label=families.get(family),
                **fields(variant, ("status", "sales_before", "sales_after", "sales_ratio", "months",
                                   "start_month", "last_seen", "rating_after", "reviews_after", "bsr_ratio", "reasons")),
                estimated_months=len({r["month"] for r in history if r.get("confidence") == "low_equal_fallback"}),
                migrated=len({r["parent"] for r in history if r.get("parent")}) > 1,
                peers=[{**fields(p, ("asin", "price", "same_band", "value")),
                        "family": products.get(p["asin"], {}).get("family")} for p in row.get("peers", ())])


def _review_action(delta, groups, examples, confirmed_brands, confirmed_families):
    if delta.get("needs_peer_verify") and delta.get("ai_verify") != VERDICT_CONFIRMED:
        return "核对原文"
    attr, value = delta["attr"], delta["value"]
    comparable = any(p.get("same_band") and p["family"] and e["family"] and p["family"] != e["family"]
                     and _valid(attr, p.get("value"))
                     and not _has_token(attr, p["value"], value)
                     for e in examples if e["status"] == CONFIRMED for p in e["peers"])
    old, control, growth = groups["old"], groups["controls"], groups["confirmed"]
    if not old[1] or not control[1] or (growth[0] and not comparable):
        return "补充对照"
    if (delta["level"] == "优先关注" and confirmed_brands >= 2 and confirmed_families >= 2
            and comparable and growth[0] / growth[2] > max(old[0] / old[2], control[0] / control[2])):
        return "优先验证"
    return "保持观察"


def _baseline(row):
    old = row["old"]
    return dict(attr=row["attr"], decision=row["decision"], top=old.get("top"),
                hits=old["hits"], known=old["known"], total=old["n"],
                top_hits=(old.get("values") or {}).get(old.get("top")), brands=old.get("top_brands"),
                new_known=row["new"].get("known"), new_total=row["new"].get("n"))


def _quality(monthly):
    months = sorted({m["month"] for m in monthly if m.get("month")})
    estimated = [m for m in monthly if m.get("confidence") == "low_equal_fallback"]
    return dict(first=months[0] if months else None, last=months[-1] if months else None,
                rows=len(monthly), estimated_rows=len(estimated),
                bsr_known=sum(m.get("bsr") is not None for m in monthly))


def build_evidence(snapshot):
    try:
        return _build_evidence(snapshot)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("这份结果缺少证据字段，请重新运行步骤 19 后生成总结。") from exc


def _build_evidence(snapshot):
    data = refresh_metrics(snapshot)
    summary = data.get("summary") or {}
    if (summary.get("metrics_version") != METRICS_VERSION
            or not isinstance(data.get("products"), (list, dict))
            or any(not isinstance(data.get(k), list) for k in ("counts", "variants", "baseline", "matrix", "deltas"))):
        raise ValueError("这份结果缺少新版统计或商品明细，请重新运行步骤 19 后生成总结。")
    source = data["products"]
    products = {p["asin"]: p for p in (source.values() if isinstance(source, dict) else source)}
    variants = {v["asin"]: v for v in data["variants"]}
    if (len(products) != summary.get("total") or len(products) != len(source)
            or len(variants) != len(data["variants"])
            or set(variants) != {a for a, p in products.items() if p["age"] == "新品"}):
        raise ValueError("本批样本明细与步骤 19 汇总数量不一致，请刷新交付后重试。")
    by_sub = defaultdict(list)
    for p in products.values():
        by_sub[p["subtype"]].append(p)
    monthly = data.get("monthly") or []
    by_asin = defaultdict(list)
    for row in monthly:
        by_asin[row["asin"]].append(row)
    families = {r["family"]: r.get("label") for r in data.get("families", ())}
    base = defaultdict(list)
    for row in data["baseline"]:
        base[row["subtype"], row["dim"]].append(_baseline(row))
    matrix = {(r["subtype"], r["dim"]): r for r in data["matrix"]}
    deltas = defaultdict(list)
    for row in data["deltas"]:
        if row["level"] != PSEUDO_LEVEL:
            deltas[row["subtype"], row["dim"]].append(row)
    brand_rows = defaultdict(list)
    for row in (data.get("brand_analysis") or {}).get("evolution", ()):
        brand_rows[row["subtype"], row["dim"], row["attr"]].append(row)
    combos = defaultdict(list)
    for row in data.get("combos", ()):
        combos[row["subtype"]].append(row)

    evidence, segments = {}, []
    for segment_index, count in enumerate(data["counts"], 1):
        sub = count["subtype"]
        sub_products = by_sub[sub]
        if len(sub_products) != count.get("total"):
            raise ValueError("细分商品明细与统计不一致，请重新运行步骤 19。")
        by_status = defaultdict(list)
        for p in sub_products:
            if p["asin"] in variants:
                by_status[variants[p["asin"]]["status"]].append(p)
        cells = []
        for dim_index, dim in enumerate(DIMENSIONS, 1):
            key = sub, dim
            baselines = base[key]
            ids = []
            for delta in deltas[key]:
                attr, value = delta["attr"], delta["value"]
                eid = _id(delta)
                if eid in evidence:
                    raise ValueError("同一细分和维度的属性差异重复，请重新运行步骤 19。")
                groups = {"old": [delta["old_count"], delta["old_known"], delta["old_n"]],
                          "new": [delta["new_count"], delta["new_known"], delta["new_n"]],
                          "controls": [delta["control_hits"], delta["control_known"], delta["control_n"]]}
                groups["confirmed"] = _group_stats(by_status[CONFIRMED], attr, value)
                groups["pending"] = _group_stats(by_status[PENDING], attr, value)
                matched = {p["asin"] for status in (CONFIRMED, PENDING) for p in by_status[status]
                           if _has_token(attr, p["attrs"].get(attr), value)}
                if (len(delta["examples"]) != len(matched)
                        or {r["asin"] for r in delta["examples"]} != matched
                        or any(not 0 <= hits <= known <= total for hits, known, total in groups.values())):
                    raise ValueError("差异商品与本组证据数量不一致，请刷新步骤 19 的交付结果。")
                examples = [_example(r, products, variants, by_asin, families) for r in delta["examples"]]
                certain = [products[e["asin"]] for e in examples if e["status"] == CONFIRMED]
                brands = len({k for p in certain if (k := _brand_key(p))})
                parents = len({e["family"] for e in examples if e["status"] == CONFIRMED and e.get("family")})
                action = _review_action(delta, groups, examples, brands, parents)
                supporting_brands = {_brand_key(products[e["asin"]]) for e in examples}
                evolution = [fields(r, ("brand", "change_type", "old_val", "new_val"))
                             for r in brand_rows[sub, dim, attr] if _brand_key(r) in supporting_brands]
                controls = [p["asin"] for p in by_status["未成长对照"] if _has_token(attr, p["attrs"].get(attr), value)]
                evidence[eid] = dict(**fields(delta, ("subtype", "dim", "attr", "value", "kind", "level",
                                                       "ai_verify", "ai_evidence", "brands", "families")),
                                     action=action, groups=groups, confirmed_brands=brands,
                                     confirmed_families=parents, examples=examples, controls=controls,
                                     brand_comparisons=evolution)
                ids.append(eid)
            ids.sort(key=lambda i: (ACTIONS.index(evidence[i]["action"]), -evidence[i]["confirmed_families"],
                                    -evidence[i]["groups"]["confirmed"][0], evidence[i]["attr"], evidence[i]["value"]))
            m = matrix.get(key) or {}
            if m.get("signal_count") != len(ids):
                raise ValueError("四维矩阵与属性差异条数不一致，请重新运行步骤 19。")
            if not count["new"]:
                state = "无新品"
            elif not count["old"]:
                state = "缺老品对照"
            elif not any(b["new_known"] for b in baselines):
                state = "缺新品属性记录"
            elif not any(b["known"] for b in baselines):
                state = "缺老品属性记录"
            else:
                state = "有差异" if ids else "未见差异"
            cells.append(dict(id=f"C{segment_index}.{dim_index}", dim=dim, state=state, ids=ids, baseline=baselines,
                              **fields(m, ("signal_asins", "signal_families", "required", "required_multi", "specs"))))
        common = sorted(combos[sub], key=lambda r: (-r["count"], -r["dimensions"], r["config"]))
        segments.append(dict(**fields(count, ("subtype", *COUNT_KEYS, "brands", "price_min", "price_max",
                                              "sales_share", "revenue_share")),
                             cells=cells, common_combo=fields(common[0], ("config", "count", "n")) if common else None))
    if len(evidence) != summary.get("signal_count"):
        raise ValueError("类目差异总数与可追溯的证据不一致，请重新运行步骤 19。")
    return dict(summary=fields(summary, (*COUNT_KEYS, "as_of", "market", "untyped")), quality=_quality(monthly),
                dimensions=[fields(row, ("dim", "signal_count", "signal_asins", "signal_families"))
                            for row in data["overview"]], segments=segments, evidence=evidence)
