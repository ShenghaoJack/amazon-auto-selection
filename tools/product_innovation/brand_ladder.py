"""品牌维度下不同细分产品类型的属性统计、产品阶梯变化与老品→新品四维演进分析。"""
from __future__ import annotations

from collections import defaultdict
from statistics import mean, median

from .analysis import (
    DESCRIPTORS,
    clean_brand_name,
    _brand_key,
    _attr_kind,
    _has_positive,
    _positive,
    _distribution,
    _has_token,
    _num_span,
    _spec_summary,
    _tokens,
)
from .growth import CONFIRMED, PENDING
from .sources import DIMENSIONS

DIM_RANK = {d: i for i, d in enumerate(DIMENSIONS)}
CHANGE_RANK = {
    "新增配置": 0,
    "新品新增": 0,
    "方案切换": 1,
    "规格拓展": 2,
    "规格变化": 2,
    "配置强化": 3,
    "精简配置": 4,
    "配置精简": 4,
}


BRAND_LADDER_VERSION = 7


def _avg(nums):
    xs = [float(x) for x in nums if x is not None]
    return round(mean(xs), 2) if xs else None


def _combo_weights(items, sales_by_asin=None, rev_by_asin=None) -> list[float]:
    """计算组内各 SKU 的「销量 + 销额」两项归一化综合权重（50% 销量占比 + 50% 销额占比）。"""
    n = len(items or [])
    if not n:
        return []
    components = []
    sales_list = [max(0.0, float((sales_by_asin or {}).get(p.get("asin"), 0.0) or 0.0)) for p in items]
    rev_list = [max(0.0, float((rev_by_asin or {}).get(p.get("asin"), 0.0) or 0.0)) for p in items]
    tot_s = sum(sales_list)
    tot_r = sum(rev_list)
    if tot_s > 0:
        components.append([s / tot_s for s in sales_list])
    if tot_r > 0:
        components.append([r / tot_r for r in rev_list])
    if not components:
        return []
    k = len(components)
    return [sum(comp[i] for comp in components) / k for i in range(n)]


def _sales_distribution(group, k, sales_by_asin=None, rev_by_asin=None):
    """按「12个月销量(50%) + 12个月销额(50%)」两项综合权重统计属性分布（两者全为 0 时自动回退等权 SKU 覆盖率）。"""
    base = _distribution(group, k)
    if not group or (not sales_by_asin and not rev_by_asin):
        return base
    weights = _combo_weights(group, sales_by_asin, rev_by_asin)
    total_w = sum(weights)
    if total_w <= 0:
        return base
    options = [_tokens(k, p["attrs"][k]) for p in group]
    token_w = defaultdict(float)
    token_c = defaultdict(int)
    hits_w = 0.0
    known_w = 0.0
    for w, row in zip(weights, options):
        if row:
            known_w += w
        if any(_positive(k, t) for t in row):
            hits_w += w
        for t in dict.fromkeys(row):
            token_w[t] += w
            token_c[t] += 1
    ordered_tokens = sorted(token_c, key=lambda t: (-token_w[t], -token_c[t], t))
    values = {t: token_c[t] for t in ordered_tokens}
    value_shares = {t: token_w[t] / total_w for t in ordered_tokens}
    top = next((t for t in ordered_tokens if _positive(k, t)), "")
    return dict(
        **{key: val for key, val in base.items() if key not in ("rate", "known_rate", "top", "value_rate", "values")},
        rate=round(hits_w / total_w, 4),
        known_rate=round(known_w / total_w, 4),
        top=top,
        value_rate=round(value_shares[top], 4) if top else None,
        values=values,
        value_shares=value_shares,
        weighted_by="sales_and_revenue",
    )


def _tier_price(items, sales_by_asin=None, rev_by_asin=None):
    """计算细分价格阶梯代表价：按「12个月销量(50%) + 12个月销额(50%)」综合加权均价，无有效销量/销额时回退中位数。"""
    priced = []
    for p in items or []:
        pr = p.get("price")
        if pr is None:
            continue
        try:
            v = float(pr)
        except (TypeError, ValueError):
            continue
        if v > 0:
            priced.append((p, v))
    if not priced:
        return None
    weights = _combo_weights([p for p, _ in priced], sales_by_asin, rev_by_asin)
    total_w = sum(weights)
    if total_w > 0:
        return round(sum(v * w for (_, v), w in zip(priced, weights)) / total_w, 2)
    return round(median(v for _, v in priced), 2)


def _fmt_price(v):
    if v is None:
        return "—"
    return f"${v:.0f}"


def _positive_top(dist):
    # top 已由分布统计限定为有实际配置的值。
    return dist["top"], float(dist.get("value_rate") or 0.0)


def _cell_display(k, dist, attr_kind):
    hits = dist["hits"]
    n = dist["n"]
    if not n or not dist["known"]:
        return "—"
    if not hits:
        return f"未配备（已知 {dist['known']}/{n}）"
    rate_pct = round(float(dist.get("rate") or 0.0) * 100)
    if k.startswith("是否"):
        return f"是 ({rate_pct}%)"
    if attr_kind == "规格档位":
        spec = _spec_summary(dist, k)
        return spec or f"{dist['top']} ({rate_pct}%)"
    values = dist.get("values") or {}
    shares = dist.get("value_shares")
    pct_of = (lambda tok, cnt: round(float(shares.get(tok, 0.0)) * 100)) if shares else (lambda tok, cnt: round(cnt * 100 / n))
    pos = [(tok, cnt) for tok, cnt in values.items() if _positive(k, tok)]
    neg = [(tok, cnt) for tok, cnt in values.items() if not _positive(k, tok)]
    parts = [f"{tok}({pct_of(tok, cnt)}%)" for tok, cnt in pos]
    parts.extend(f"{tok}({pct_of(tok, cnt)}%)" for tok, cnt in neg)
    unknown_pct = round((1.0 - float(dist.get("known_rate") or 0.0)) * 100) if shares else round((n - int(dist.get("known") or 0)) * 100 / n)
    if unknown_pct > 0:
        parts.append(f"未明确({unknown_pct}%)")
    return " / ".join(parts)


def _dim_config_summary(items, dims, sales_by_asin=None, rev_by_asin=None):
    """汇总某品牌在单个细分产品类型下的四维核心配置摘要（按销量+销额综合加权）。"""
    out = {d: [] for d in DIMENSIONS}
    for k, dim in dims.items():
        if k in DESCRIPTORS:
            continue
        dist = _sales_distribution(items, k, sales_by_asin, rev_by_asin)
        rate = dist["rate"] or 0.0
        if dist["hits"] == 0 or rate < 0.5:
            continue
        kind = _attr_kind(k, items)
        if k.startswith("是否"):
            txt = f"{k}=是({round(rate * 100)}%)"
        elif kind == "规格档位":
            spec = _spec_summary(dist, k)
            if not spec:
                continue
            txt = f"{k}: {spec}"
        else:
            top, v_rate = _positive_top(dist)
            if not top:
                continue
            txt = f"{k}={top}({round(v_rate * 100)}%)"
        out[dim].append((rate, dist["hits"], txt))
    result = {}
    for dim in DIMENSIONS:
        ranked = sorted(out[dim], key=lambda x: (-x[0], -x[1], x[2]))
        result[dim] = "、".join(x[2] for x in ranked)
    return result


def _compare_ladder_step(brand, prev_sub, prev_items, cur_sub, cur_items, dims, sales_by_asin=None, rev_by_asin=None):
    """对比品牌产品阶梯中相邻两个细分产品类型的四维属性变化（按销量+销额综合加权）。"""
    changes = []
    for k, dim in dims.items():
        if k in DESCRIPTORS:
            continue
        d_prev = _sales_distribution(prev_items, k, sales_by_asin, rev_by_asin)
        d_cur = _sales_distribution(cur_items, k, sales_by_asin, rev_by_asin)
        r_prev = d_prev["rate"] or 0.0
        r_cur = d_cur["rate"] or 0.0
        if not d_prev["known"] or not d_cur["known"]:
            continue
        if d_prev["hits"] == 0 and d_cur["hits"] == 0:
            continue

        kind = _attr_kind(k, prev_items + cur_items)
        top_prev, vr_prev = _positive_top(d_prev)
        top_cur, vr_cur = _positive_top(d_cur)

        change_type = None
        from_val = _cell_display(k, d_prev, kind)
        to_val = _cell_display(k, d_cur, kind)
        prev_known_rate = float(d_prev.get("known_rate") if d_prev.get("known_rate") is not None else d_prev["known"] / (d_prev["n"] or 1))
        cur_known_rate = float(d_cur.get("known_rate") if d_cur.get("known_rate") is not None else d_cur["known"] / (d_cur["n"] or 1))

        if r_prev < 0.2 and r_cur >= 0.5 and top_cur:
            change_type = "新增配置"
        elif r_prev >= 0.6 and r_cur < 0.2 and top_prev and (prev_known_rate - cur_known_rate) < 0.25:
            change_type = "精简配置"
        elif r_prev >= 0.4 and r_cur >= 0.4:
            if kind == "规格档位":
                if top_prev and top_cur and top_prev != top_cur:
                    change_type = "规格变化"
            elif kind != "能力有无" and top_prev and top_cur and top_prev != top_cur:
                # 确认主方案确实发生切换（按销量加权占比判定，避免冷门 SKU 噪音）
                cur_shares = d_cur.get("value_shares")
                cur_prev_share = float(cur_shares.get(top_prev, 0.0)) if cur_shares else (d_cur["values"].get(top_prev, 0) / (d_cur["n"] or 1))
                if vr_cur >= 0.4 and vr_cur - cur_prev_share >= 0.2:
                    change_type = "方案切换"

        if not change_type:
            continue

        if change_type == "新增配置":
            short = f"+{k}={top_cur or to_val}"
        elif change_type == "精简配置":
            short = f"-{k}({top_prev or from_val})"
        else:
            short = f"{k}: {top_prev}→{top_cur}"

        prev_avg_p = _tier_price(prev_items, sales_by_asin, rev_by_asin)
        cur_avg_p = _tier_price(cur_items, sales_by_asin, rev_by_asin)
        p_delta = round(cur_avg_p - prev_avg_p, 2) if (prev_avg_p is not None and cur_avg_p is not None) else None
        changes.append(
            dict(
                brand=brand,
                from_subtype=prev_sub,
                to_subtype=cur_sub,
                price_from=prev_avg_p,
                price_to=cur_avg_p,
                price_delta=p_delta,
                dim=dim,
                attr=k,
                change_type=change_type,
                from_val=from_val,
                to_val=to_val,
                from_rate=round(r_prev, 4),
                to_rate=round(r_cur, 4),
                rate_delta=round(r_cur - r_prev, 4),
                short=short,
            )
        )

    changes.sort(
        key=lambda x: (
            DIM_RANK.get(x["dim"], 9),
            CHANGE_RANK.get(x["change_type"], 9),
            -abs(x["rate_delta"]),
            x["attr"],
        )
    )
    return changes


def _listed_span(items) -> str:
    dates = sorted(str(p.get("listed") or "").strip()[:10] for p in (items or []) if str(p.get("listed") or "").strip())
    if not dates:
        return ""
    lo, hi = dates[0][:7], dates[-1][:7]
    return lo if lo == hi else f"{lo} ~ {hi}"


def _compare_old_new_evolution(brand, subtype, old_items, new_items, dims):
    """对比同品牌、同细分产品类型下 老品 → 新品 的四维属性演进。"""
    if not old_items or not new_items:
        return []
    old_avg_p = _avg(p.get("price") for p in old_items)
    new_avg_p = _avg(p.get("price") for p in new_items)
    old_listed_range = _listed_span(old_items)
    new_listed_range = _listed_span(new_items)
    evolutions = []

    for k, dim in dims.items():
        if k in DESCRIPTORS:
            continue
        d_old = _distribution(old_items, k)
        d_new = _distribution(new_items, k)
        r_old = d_old["rate"] or 0.0
        r_new = d_new["rate"] or 0.0
        if not d_old["known"] or not d_new["known"]:
            continue
        if d_old["hits"] == 0 and d_new["hits"] == 0:
            continue

        kind = _attr_kind(k, old_items + new_items)
        top_old, vr_old = _positive_top(d_old)
        top_new, vr_new = _positive_top(d_new)

        change_type = None
        focus_val = top_new

        # 1. 新品新增（老品未出现有效正例，新品出现）
        if d_old["hits"] == 0 and d_new["hits"] > 0 and r_new >= 0.2:
            change_type = "新品新增"
        # 2. 规格档位拓展（新品超出老品同单位区间上限或下限，遵循 0 起点不误判）
        elif kind == "规格档位" and d_old["hits"] > 0 and d_new["hits"] > 0:
            old_spans = [s for tok in d_old["values"] if _positive(k, tok) and (s := _num_span(tok)) is not None]
            new_tokens = [tok for tok in d_new["values"] if _positive(k, tok)]
            expanded = []
            for tok in new_tokens:
                sp = _num_span(tok)
                if sp is None:
                    continue
                same = [s for s in old_spans if s[2] == sp[2]]
                if not same:
                    continue
                old_lo = min(s[0] for s in same)
                old_hi = max(s[1] for s in same)
                if sp[1] > old_hi or (sp[0] < old_lo and not (sp[0] == 0 and sp[1] > 0 and sp[1] <= old_hi)):
                    expanded.append(tok)
            if expanded:
                change_type = "规格拓展"
                focus_val = "、".join(expanded[:2])
        # 3. 方案切换（主方案变更且新方案占比较老品提升明显）
        if not change_type and kind == "方案选型":
            if top_old and top_new and top_old != top_new:
                old_share_of_new_top = d_old["values"].get(top_new, 0) / (d_old["n"] or 1)
                if vr_new >= 0.35 and vr_new - old_share_of_new_top >= 0.25:
                    change_type = "方案切换"
                    focus_val = top_new
        # 4. 配置强化 / 精简（覆盖率变化 >= 25%；若新品下降主要是"未明确"标注缺失所致，不误判为配置精简）
        if not change_type:
            old_known_rate = d_old["known"] / (d_old["n"] or 1)
            new_known_rate = d_new["known"] / (d_new["n"] or 1)
            if r_new - r_old >= 0.25:
                change_type = "配置强化"
            elif r_old - r_new >= 0.25 and (old_known_rate - new_known_rate) < 0.25:
                change_type = "配置精简"
                focus_val = top_old

        if not change_type:
            continue

        # 找到采用新方案/变化方案的代表新品 ASIN
        if change_type == "配置精简":
            matched_new = [p for p in new_items if not _has_token(k, p["attrs"][k], top_old)]
        elif focus_val and "、" not in focus_val:
            matched_new = [p for p in new_items if _has_token(k, p["attrs"][k], focus_val)]
        else:
            matched_new = [p for p in new_items if _has_positive(k, p["attrs"][k])]
        if not matched_new:
            matched_new = new_items

        confirmed_asins = [p["asin"] for p in matched_new if p.get("status") == CONFIRMED]
        old_disp = _cell_display(k, d_old, kind)
        new_disp = _cell_display(k, d_new, kind)
        summary = f"{k}：{old_disp} → {new_disp}"

        evolutions.append(
            dict(
                brand=brand,
                subtype=subtype,
                dim=dim,
                attr=k,
                change_type=change_type,
                old_val=old_disp,
                old_rate=round(r_old, 4),
                old_n=len(old_items),
                new_val=new_disp,
                new_rate=round(r_new, 4),
                new_n=len(new_items),
                rate_delta=round(r_new - r_old, 4),
                old_avg_price=old_avg_p,
                new_avg_price=new_avg_p,
                old_listed_range=old_listed_range,
                new_listed_range=new_listed_range,
                new_asins="、".join(p["asin"] for p in matched_new[:4]),
                confirmed_asins="、".join(confirmed_asins[:4]),
                note="",
                summary=summary,
            )
        )

    evolutions.sort(
        key=lambda x: (
            DIM_RANK.get(x["dim"], 9),
            CHANGE_RANK.get(x["change_type"], 9),
            -abs(x["rate_delta"]),
            x["attr"],
        )
    )
    return evolutions


def analyze_brands(products: dict, dims: dict, facts: list, variants: list) -> dict:
    """生成品牌下不同细分产品类型的属性统计、产品阶梯变化与老品→新品四维演进分析。"""
    sales_by_asin = defaultdict(float)
    rev_by_asin = defaultdict(float)
    for row in facts or []:
        asin = row["asin"]
        if row.get("sales") is not None:
            sales_by_asin[asin] += float(row["sales"])
        rev = row.get("revenue")
        if rev is None and row.get("sales") is not None:
            pr = row.get("price")
            if pr is None and asin in products:
                pr = products[asin].get("price")
            if pr is not None:
                rev = float(row["sales"]) * float(pr)
        if rev is not None:
            rev_by_asin[asin] += float(rev)

    status_by_asin = {v["asin"]: v.get("status", "") for v in (variants or [])}

    by_brand = defaultdict(lambda: defaultdict(list))
    brand_names = {}
    for p in sorted(products.values(), key=lambda x: x["asin"]):
        key = _brand_key(p)
        subtype = (p.get("subtype") or "").strip()
        if not key or not subtype:
            continue
        cleaned_brand = clean_brand_name(p.get("brand"))
        brand = brand_names.setdefault(key, cleaned_brand)
        item = dict(p, brand=cleaned_brand)
        if not item.get("status") and p["asin"] in status_by_asin:
            item["status"] = status_by_asin[p["asin"]]
        by_brand[brand][subtype].append(item)

    brand_summaries = []
    ladders = []
    step_up_all = []
    evolution_all = []
    attr_matrix = []

    for brand, sub_map in by_brand.items():
        all_items = [p for xs in sub_map.values() for p in xs]
        brand_sales = sum(sales_by_asin[p["asin"]] for p in all_items)
        brand_prices = [p.get("price") for p in all_items if p.get("price")]

        # 品牌内细分按「销量+销额」综合加权均价（无销量/销额回退中位数）从低到高排序，构成产品价格阶梯
        rung_meta = []
        for sub, items in sub_map.items():
            avg_p = _tier_price(items, sales_by_asin, rev_by_asin)
            rung_meta.append((avg_p is None, avg_p if avg_p is not None else 0.0, -len(items), sub, items))
        rung_meta.sort()

        brand_ladders = []
        brand_step_ups = []
        brand_evolutions = []

        for idx, (_, avg_p, _, sub, items) in enumerate(rung_meta, 1):
            old_items = [p for p in items if p.get("age") == "老品"]
            new_items = [p for p in items if p.get("age") == "新品"]
            prices = [p.get("price") for p in items if p.get("price")]
            listed = sorted(p["listed"] for p in items if p.get("listed"))
            sub_sales = sum(sales_by_asin[p["asin"]] for p in items)
            fams = len({p.get("family") or p["asin"] for p in items})
            confirmed_n = sum(1 for p in new_items if p.get("status") == CONFIRMED)
            pending_n = sum(1 for p in new_items if p.get("status") == PENDING)

            dim_configs = _dim_config_summary(items, dims, sales_by_asin, rev_by_asin)
            step_changes = []
            if idx > 1:
                prev_sub, prev_items = rung_meta[idx - 2][3], rung_meta[idx - 2][4]
                step_changes = _compare_ladder_step(brand, prev_sub, prev_items, sub, items, dims, sales_by_asin, rev_by_asin)
                brand_step_ups.extend(step_changes)

            step_up_by_dim = {
                d: "；".join(c["short"] for c in step_changes if c["dim"] == d)[:180]
                for d in DIMENSIONS
            }
            step_up_summary = " | ".join(
                f"{d}: {step_up_by_dim[d]}" for d in DIMENSIONS if step_up_by_dim[d]
            )

            rung = dict(
                brand=brand,
                tier_rank=idx,
                subtype=sub,
                total=len(items),
                old=len(old_items),
                new=len(new_items),
                unknown=len(items) - len(old_items) - len(new_items),
                families=fams,
                confirmed=confirmed_n,
                pending=pending_n,
                price_min=round(min(prices), 2) if prices else None,
                price_max=round(max(prices), 2) if prices else None,
                price_avg=avg_p,
                sales_total=round(sub_sales, 1),
                sales_share=round(sub_sales / brand_sales, 4) if brand_sales > 0 else 0.0,
                first_listed=listed[0][:7] if listed else "",
                last_listed=listed[-1][:7] if listed else "",
                dim_configs=dim_configs,
                prev_subtype=rung_meta[idx - 2][3] if idx > 1 else "",
                prev_price_avg=rung_meta[idx - 2][1] if (idx > 1 and not rung_meta[idx - 2][0]) else None,
                price_delta=(
                    round(avg_p - rung_meta[idx - 2][1], 2)
                    if (idx > 1 and avg_p is not None and not rung_meta[idx - 2][0]) else None
                ),
                step_up_count=len(step_changes),
                step_up_by_dim=step_up_by_dim,
                step_up_summary=step_up_summary,
                step_up_changes=step_changes,
            )
            brand_ladders.append(rung)

            # 同品牌同细分：老品 → 新品四维演进
            evos = _compare_old_new_evolution(brand, sub, old_items, new_items, dims)
            brand_evolutions.extend(evos)

        # 品牌跨细分四维属性矩阵（按阶梯序排列）
        ordered_subs = [(r[3], r[4]) for r in rung_meta]
        for k, dim in dims.items():
            if k in DESCRIPTORS:
                continue
            kind = _attr_kind(k, all_items)
            cells = []
            any_hit = False
            tops = set()
            rates = []
            for sub, items in ordered_subs:
                dist = _sales_distribution(items, k, sales_by_asin, rev_by_asin)
                if dist["hits"] > 0:
                    any_hit = True
                top, _ = _positive_top(dist)
                r = dist["rate"] or 0.0
                if top:
                    tops.add(top)
                rates.append(r)
                cells.append(
                    dict(
                        subtype=sub,
                        top=top,
                        rate=round(r, 4),
                        hits=dist["hits"], known=dist["known"],
                        n=dist["n"],
                        display=_cell_display(k, dist, kind),
                    )
                )
            if not any_hit:
                continue
            varies = len(ordered_subs) >= 2 and (len(tops) >= 2 or (max(rates) - min(rates) >= 0.3))
            attr_matrix.append(
                dict(
                    brand=brand,
                    dim=dim,
                    attr=k,
                    attr_kind=kind,
                    varies=varies,
                    cells=cells,
                )
            )

        dim_change_attrs = {d: set() for d in DIMENSIONS}
        for c in brand_step_ups:
            dim_change_attrs[c["dim"]].add(c["attr"])
        for e in brand_evolutions:
            dim_change_attrs[e["dim"]].add(e["attr"])

        ladder_chain = " → ".join(
            f"{r['subtype']}({_fmt_price(r['price_avg'])})" for r in brand_ladders
        )
        old_n = sum(1 for p in all_items if p.get("age") == "老品")
        new_n = sum(1 for p in all_items if p.get("age") == "新品")
        brand_summaries.append(
            dict(
                brand=brand,
                total=len(all_items),
                old=old_n,
                new=new_n,
                unknown=len(all_items) - old_n - new_n,
                families=len({p.get("family") or p["asin"] for p in all_items}),
                subtypes_count=len(brand_ladders),
                multi_subtype=len(brand_ladders) >= 2,
                price_min=round(min(brand_prices), 2) if brand_prices else None,
                price_max=round(max(brand_prices), 2) if brand_prices else None,
                price_avg=_tier_price(all_items, sales_by_asin, rev_by_asin),
                sales_total=round(brand_sales, 1),
                confirmed=sum(r["confirmed"] for r in brand_ladders),
                pending=sum(r["pending"] for r in brand_ladders),
                ladder_summary=ladder_chain,
                step_up_count=len(brand_step_ups),
                evolution_count=len(brand_evolutions),
                dim_changes={d: len(dim_change_attrs[d]) for d in DIMENSIONS},
            )
        )
        ladders.extend(brand_ladders)
        step_up_all.extend(brand_step_ups)
        evolution_all.extend(brand_evolutions)

    total_all_brand_sales = sum(b["sales_total"] for b in brand_summaries)
    for b in brand_summaries:
        b["sales_share"] = round(b["sales_total"] / total_all_brand_sales, 4) if total_all_brand_sales > 0 else 0.0

    brand_summaries.sort(key=lambda b: (-b["total"], -b["sales_total"], b["brand"]))
    brand_rank = {b["brand"]: i for i, b in enumerate(brand_summaries)}
    ladders.sort(key=lambda r: (brand_rank.get(r["brand"], 999), r["tier_rank"]))
    step_up_all.sort(
        key=lambda r: (
            brand_rank.get(r["brand"], 999),
            DIM_RANK.get(r["dim"], 9),
            CHANGE_RANK.get(r["change_type"], 9),
            r["attr"],
        )
    )
    evolution_all.sort(
        key=lambda r: (
            brand_rank.get(r["brand"], 999),
            r["subtype"],
            DIM_RANK.get(r["dim"], 9),
            CHANGE_RANK.get(r["change_type"], 9),
            r["attr"],
        )
    )
    attr_matrix.sort(
        key=lambda r: (
            brand_rank.get(r["brand"], 999),
            DIM_RANK.get(r["dim"], 9),
            0 if r["varies"] else 1,
            r["attr"],
        )
    )

    return dict(
        brands=brand_summaries,
        ladders=ladders,
        step_ups=step_up_all,
        evolution=evolution_all,
        attr_matrix=attr_matrix,
    )
