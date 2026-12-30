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


LOW_CONFIDENCE_TOKENS = frozenset({
    "low_equal_fallback",             # 兼容旧版两段式 14.6 审计表
    "low_estimated",                  # 新版单段式 14.6 低置信估算统一标记
    "single_untiered_cap25",          # 兼容无前缀单段式快照
    "single_untiered_keep",
    "untiered_no_traffic_zero",
    "untiered_parent_exhausted_zero",
    "cat_month_ruler",
    "cat_global_ruler",
    "traffic_fallback",
})


def _equal_fallback(row):
    # 兼容旧版 14.6（low_equal_fallback）与新版单段式 14.6（low_estimated / 无档位低置信估算）
    tokens = set(str(row.get("confidence") or "").split("|"))
    return bool(tokens & LOW_CONFIDENCE_TOKENS)


def _example(row, products, variants, months, families):
    asin = row["asin"]
    product, variant = products[asin], variants[asin]
    history = months.get(asin, [])
    family = product.get("family") or variant.get("family")
    return dict(asin=asin, price=row.get("price"), source_row=row.get("source_row"),
                family=family, brand=product.get("brand"), family_label=families.get(family),
                **fields(variant, ("status", "sales_before", "sales_after", "sales_ratio", "months",
                                   "start_month", "last_seen", "rating_after", "reviews_after", "bsr_ratio", "reasons")),
                estimated_months=len({r["month"] for r in history if _equal_fallback(r)}),
                migrated=len({r["parent"] for r in history if r.get("parent")}) > 1,
                peers=[{**fields(p, ("asin", "price", "same_band", "value")),
                        "family": products.get(p["asin"], {}).get("family")} for p in row.get("peers", ())])


def _peer_comparison(delta, examples, products):
    """仅统计实际配对的同价带异父体老品。跨新品重复引用按 ASIN 去重。"""
    attr, value = delta["attr"], delta["value"]
    matches = {}
    confirmed_contrast = False
    for e in examples:
        for p in e["peers"]:
            product = products.get(p["asin"])
            if (not product or product["age"] != "老品" or product["subtype"] != delta["subtype"]
                    or not p["same_band"] or not p["family"] or not e["family"] or p["family"] == e["family"]
                    or not _valid(attr, p["value"])):
                continue
            hit = _has_token(attr, p["value"], value)
            matches[p["asin"]] = hit
            # 待核新品也展示对照，但不能替成长充分的新品提供差异证据。
            if e["status"] == CONFIRMED and not hit:
                confirmed_contrast = True
    return dict(hits=sum(matches.values()), known=len(matches)), confirmed_contrast


def _review_action(delta, groups, comparable, confirmed_brands, confirmed_families):
    if delta.get("needs_peer_verify") and delta.get("ai_verify") != VERDICT_CONFIRMED:
        return "核对原文"
    old, control, growth = groups["old"], groups["controls"], groups["confirmed"]
    if not old[1] or not control[1] or (growth[0] and not comparable):
        return "补充对照"
    if (delta["level"] == "优先关注" and confirmed_brands >= 2 and confirmed_families >= 2
            and comparable and growth[0] / growth[2] > max(old[0] / old[2], control[0] / control[2])):
        return "优先验证"
    return "保持观察"


def _group_fact(label, stats):
    hits, known, total = stats
    if not total:
        return f"无{label}样本"
    if not known:
        return f"{label} {total} 款属性均未知"
    unknown = f"（{total - known} 款未知）" if total > known else ""
    return f"{label} {hits}/{total} 款命中{unknown}"


def _fact(groups, brands, parents, peers):
    confirmed = _group_fact("成长充分", groups["confirmed"])
    if groups["confirmed"][0]:
        confirmed += f"，涉及 {brands} 个已知品牌、{parents} 个已知父体"
    comparison = (f"匹配的同价带异父体老品中，属性已知 {peers['known']} 款，{peers['hits']} 款命中"
                  if peers["known"] else "未匹配到属性已知的同价带异父体老品")
    return (f"{confirmed}。{_group_fact('成长待核', groups['pending'])}，"
            f"{_group_fact('未成长对照', groups['controls'])}。{comparison}。")


def _limit(action, groups, peers, parents, examples):
    if action == "核对原文":
        return "老品是否具备该方案仍需核对商品图文。"
    if peers["hits"]:
        return "同价带老品也有该方案，不能认定为新品独有。"
    if not groups["controls"][2]:
        return "缺少未成长对照，无法区分该方案与其他因素的影响。"
    if not groups["controls"][1]:
        return "未成长对照的属性均未知，无法比较方案命中率。"
    if not groups["confirmed"][0]:
        return "命中新品均为成长待核，尚无成长充分的样本支持。"
    if not peers["known"]:
        return "缺少同价带可比老品，无法排除价位差异。"
    if parents == 1 and all(e["family"] for e in examples if e["status"] == CONFIRMED):
        return "成长充分的命中款集中在一个父体，仍需跨父体验证。"
    if groups["controls"][0]:
        return "未成长对照也有该方案，需结合其他配置比较。"
    return "还需控制品牌和其他配置差异，不能据此归因销量增长。"


def _baseline(row):
    old = row["old"]
    return dict(attr=row["attr"], decision=row["decision"], top=old.get("top"),
                hits=old["hits"], known=old["known"], total=old["n"],
                top_hits=(old.get("values") or {}).get(old.get("top")), brands=old.get("top_brands"),
                new_known=row["new"].get("known"), new_total=row["new"].get("n"))


def _quality(monthly):
    months = sorted({m["month"] for m in monthly if m.get("month")})
    estimated = [m for m in monthly if _equal_fallback(m)]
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
                peers, comparable = _peer_comparison(delta, examples, products)
                action = _review_action(delta, groups, comparable, brands, parents)
                supporting_brands = {_brand_key(products[e["asin"]]) for e in examples}
                evolution = [fields(r, ("brand", "change_type", "old_val", "new_val"))
                             for r in brand_rows[sub, dim, attr] if _brand_key(r) in supporting_brands]
                controls = [p["asin"] for p in by_status["未成长对照"] if _has_token(attr, p["attrs"].get(attr), value)]
                evidence[eid] = dict(**fields(delta, ("subtype", "dim", "attr", "value", "kind", "level",
                                                       "ai_verify", "ai_evidence", "brands", "families")),
                                     action=action, groups=groups, confirmed_brands=brands,
                                     peer_comparison=peers, fact=_fact(groups, brands, parents, peers),
                                     limit=_limit(action, groups, peers, parents, examples),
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
