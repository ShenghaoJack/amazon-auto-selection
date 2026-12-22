"""所有分母以最终细分类型内的唯一变体为单位。"""
from collections import Counter, defaultdict
from itertools import combinations
from statistics import mean
import re

from .growth import CONFIRMED, PENDING
from .sources import DIMENSIONS, UNKNOWN

# 与原交付的“有效值覆盖率”一致；具体方案分布仍保留无需电源等有效信息。
EXCLUDED = UNKNOWN | {"0", "无识别", "无联网（纯按键或重力式）", "无需电源", "无"}
DESCRIPTORS = {"颜色", "商品重量(AI标注)", "商品尺寸(AI标注)", "推荐使用场景", "适用宠物种类"}
# 连续数值/规格档位属性：在老品已覆盖的数值区间内的普通档位(如 3L/8餐/1-12份)不算四维创新机会，
# 只有超出老品已观测区间或老品未明确时才记录为规格突破。
NUMERIC_SPEC_RE = re.compile(r"^\d+(?:\.\d+)?(?:\s*[-~至]\s*\d+(?:\.\d+)?)?\s*[a-zA-Z%℃°斤克份餐次格天小时分钟秒月年]*$")
TASKS = {"功能": "对照同场景任务完成率与操作时间", "结构": "同容量或占地约束下测试操作和维护",
         "材料": "同部件换材，比较清洁、耐用性及成本", "技术": "同工况验证成功率、兼容性和故障恢复"}


def _rate(count, total):
    return count / total if total else None


def tier(rate):
    if rate is None:
        return "缺少样本"
    if rate >= .6:
        return "基础候选"
    if rate >= .2:
        return "可选"
    return "差异" if rate else "未观察到"


def _valid(k, v):
    return v in ("是", "否") if k.startswith("是否") else v not in UNKNOWN


def _tokens(k, v):
    """多值属性(顿号分隔)拆为原子项统计，单值与是否类原样返回。"""
    if not _valid(k, v):
        return []
    if k.startswith("是否") or "、" not in v:
        return [v]
    parts = []
    for item in v.split("、"):
        t = item.strip()
        if t and t not in UNKNOWN and t not in parts:
            parts.append(t)
    return parts or [v]


def _has_token(k, cell_val, token):
    if k.startswith("是否") or "、" not in cell_val:
        return cell_val == token
    return token in _tokens(k, cell_val)


def _num_span(value):
    """解析纯数值或区间规格(如 3L / 1-12份 / 2-15mm)的 (min, max, unit)。"""
    s = value.strip()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(?:\s*[-~至]\s*(\d+(?:\.\d+)?))?\s*([a-zA-Z%℃°斤克份餐次格天小时分钟秒月年]*)", s)
    if not m:
        return None
    lo = float(m.group(1))
    hi = float(m.group(2)) if m.group(2) is not None else lo
    return (min(lo, hi), max(lo, hi), m.group(3).lower())


def _distribution(group, k):
    values = [p["attrs"][k] for p in group]
    known_rows = sum(_valid(k, v) for v in values)
    token_counts = Counter()
    for v in values:
        for tok in _tokens(k, v):
            token_counts[tok] += 1
    hits = values.count("是") if k.startswith("是否") else sum(v not in EXCLUDED for v in values)
    # 优先选非排除项作为主配置，避免多值拆完后被排除项占榜首
    if k.startswith("是否") and hits:
        top = "是"
    else:
        positive = [(tok, cnt) for tok, cnt in token_counts.most_common() if tok not in EXCLUDED]
        top = positive[0][0] if positive else (token_counts.most_common(1)[0][0] if token_counts else "")
    return dict(n=len(values), hits=hits, rate=_rate(hits, len(values)), known=known_rows,
                top=top, value_rate=_rate(token_counts[top], len(values)) if top else None,
                values=dict(token_counts.most_common()))


def _weighted(group, k, v, field):
    buckets = defaultdict(list)
    for p in group:
        if p.get(field):
            buckets[p[field]].append(_has_token(k, p["attrs"][k], v))
    return mean(mean(xs) for xs in buckets.values()) if buckets else None


def _attr_kind(k, sample):
    """把属性归为 4 类：描述属性 / 能力有无(是否*) / 规格档位(数值或区间) / 方案选型(离散枚举/多值)。"""
    if k in DESCRIPTORS:
        return "描述属性"
    if k.startswith("是否"):
        return "能力有无"
    pos = [tok for p in sample for tok in _tokens(k, p["attrs"][k]) if tok not in EXCLUDED]
    if not pos:
        return "方案选型"
    num_cnt = sum(_num_span(tok) is not None for tok in pos)
    return "规格档位" if num_cnt / len(pos) >= 0.7 else "方案选型"


def _spec_summary(dist):
    """格式化规格档位型或分流方案型的 Top2 分布与数值区间摘要。"""
    n = dist["n"] or 1
    pos = [(tok, cnt) for tok, cnt in dist["values"].items() if tok not in EXCLUDED]
    if not pos:
        return ""
    top_str = " / ".join(f"{tok}({round(cnt * 100 / n)}%)" for tok, cnt in pos[:2])
    spans = [s for tok, _ in pos if (s := _num_span(tok)) is not None]
    if spans:
        unit = Counter(s[2] for s in spans).most_common(1)[0][0]
        same = [s for s in spans if s[2] == unit]
        if len(same) >= 2:
            lo = min(s[0] for s in same)
            hi = max(s[1] for s in same)
            fmt = lambda x: str(int(x)) if x == int(x) else f"{x:g}"
            if lo < hi:
                return f"{top_str} [{fmt(lo)}–{fmt(hi)}{unit}]"
    return top_str


def _weighted_positive(group, k, field):
    buckets = defaultdict(list)
    for p in group:
        if p.get(field):
            v = p["attrs"][k]
            hit = (v == "是") if k.startswith("是否") else (v not in EXCLUDED)
            buckets[p[field]].append(hit)
    return mean(mean(xs) for xs in buckets.values()) if buckets else None


def _config(old, k, dist, end, attr_kind=None):
    kind = attr_kind or _attr_kind(k, old)
    value = dist["top"]
    if not old:
        return {"attr_kind": kind, "decision": "缺老品基线", "summary_text": ""}
    if kind == "描述属性" or dist["hits"] == 0 or value in EXCLUDED | {"否"}:
        return {"attr_kind": kind, "decision": "描述或缺少正例", "summary_text": ""}

    # 1. 规格档位型（容量/餐数/份数/碗数等）：不按单点值判必备，单独归类为「主流规格带」
    if kind == "规格档位":
        spec_txt = _spec_summary(dist)
        pos_matched = [p for p in old if p["attrs"][k] not in EXCLUDED]
        brands = {p["brand"] for p in pos_matched if p["brand"]}
        families = {p["family"] for p in pos_matched if p.get("family")}
        recent = [p for p in old if p.get("last_month") == end]
        recent_rate = _rate(sum(p["attrs"][k] not in EXCLUDED for p in recent), len(recent))
        decision = "主流规格带" if (dist["rate"] or 0) >= .6 else tier(dist["rate"])
        return dict(attr_kind=kind, decision=decision, summary_text=spec_txt,
                    brands=len(brands), families=len(families),
                    brand_rate=_weighted_positive(old, k, "brand"),
                    family_rate=_weighted_positive(old, k, "family"),
                    recent_rate=recent_rate,
                    examples="、".join(p["asin"] for p in pos_matched[:3]))

    # 2. 能力有无型（是否*）与 3. 方案选型型（离散枚举/多值）：先看模块覆盖率(old_rate)，再看单方案收敛度(value_rate)
    matched = [p for p in old if _has_token(k, p["attrs"][k], value)]
    pos_matched = [p for p in old if (p["attrs"][k] == "是" if k.startswith("是否") else p["attrs"][k] not in EXCLUDED)]
    brands = {p["brand"] for p in matched if p["brand"]}
    families = {p["family"] for p in matched if p.get("family")}
    pos_brands = {p["brand"] for p in pos_matched if p["brand"]}
    pos_families = {p["family"] for p in pos_matched if p.get("family")}

    brand_rate = _weighted(old, k, value, "brand")
    family_rate = _weighted(old, k, value, "family")
    pos_brand_rate = _weighted_positive(old, k, "brand")
    pos_family_rate = _weighted_positive(old, k, "family")
    recent = [p for p in old if p.get("last_month") == end]
    recent_rate = _rate(sum(_has_token(k, p["attrs"][k], value) for p in recent), len(recent))
    pos_recent_rate = _rate(
        sum((p["attrs"][k] == "是" if k.startswith("是否") else p["attrs"][k] not in EXCLUDED) for p in recent),
        len(recent),
    )

    mod_rate = dist["rate"] or 0.0
    val_rate = dist["value_rate"] or 0.0
    locked_ok_large = (
        val_rate >= .8 and len(old) >= 20 and len(brands) >= 3 and len(families) >= 5
        and dist["known"] >= .8 * len(old)
        and min(brand_rate or 0, family_rate or 0, recent_rate or 0) >= .6
    )
    module_ok_large = (
        mod_rate >= .8 and len(old) >= 20 and len(pos_brands) >= 3 and len(pos_families) >= 5
        and dist["known"] >= .8 * len(old)
        and min(pos_brand_rate or 0, pos_family_rate or 0, pos_recent_rate or 0) >= .6
    )
    locked_ok_small = (
        3 <= len(old) < 20 and val_rate >= .8 and dist["known"] >= .8 * len(old)
        and (recent_rate is None or recent_rate >= .6)
    )
    module_ok_small = (
        3 <= len(old) < 20 and mod_rate >= .8 and dist["known"] >= .8 * len(old)
        and (pos_recent_rate is None or pos_recent_rate >= .6)
    )

    if locked_ok_large:
        decision = "必备·锁定方案"
        summary_text = f"{value}({round(val_rate * 100)}%)"
    elif module_ok_large and kind == "方案选型":
        decision = "必备·多方案可选"
        summary_text = _spec_summary(dist)
    elif locked_ok_small:
        decision = "小样本必备·锁定方案"
        summary_text = f"{value}({round(val_rate * 100)}%)"
    elif module_ok_small and kind == "方案选型":
        decision = "小样本必备·多方案可选"
        summary_text = _spec_summary(dist)
    else:
        # 方案选型看模块覆盖率落入 基础候选(60-79%) / 可选(20-59%) / 差异(<20%)
        decision = tier(mod_rate)
        summary_text = _spec_summary(dist) if kind == "方案选型" else f"{value}({round(val_rate * 100)}%)"

    use_pos = decision in ("必备·多方案可选", "小样本必备·多方案可选")
    return dict(attr_kind=kind, decision=decision, summary_text=summary_text,
                brands=len(pos_brands if use_pos else brands),
                families=len(pos_families if use_pos else families),
                brand_rate=pos_brand_rate if use_pos else brand_rate,
                family_rate=pos_family_rate if use_pos else family_rate,
                recent_rate=pos_recent_rate if use_pos else recent_rate,
                examples="、".join(p["asin"] for p in (pos_matched if use_pos else matched)[:3]))


def _combos(subtype, old, candidates):
    # 每维最多取两个真实高频配置，避免枚举全部 65 列的笛卡尔积。
    selected = []
    for dim in DIMENSIONS:
        selected.extend(sorted(candidates[dim], reverse=True)[:2])
    output = []
    for size in (2, 3, 4):
        for combination in combinations(selected, size):
            if len({item[1] for item in combination}) < size:
                continue
            members = [p for p in old if all(_has_token(k, p["attrs"][k], v) for _, _, k, v in combination)]
            if members:
                output.append(dict(subtype=subtype, dimensions=size,
                                   config=" + ".join(k + "=" + v for _, _, k, v in combination),
                                   count=len(members), n=len(old), rate=len(members) / len(old),
                                   brands=len({p["brand"] for p in members if p["brand"]}),
                                   example=members[0]["asin"]))
    return sorted(output, key=lambda r: (-r["dimensions"], -r["count"]))


def _match(p, old):
    def distance(q):
        return abs(q["price"] / p["price"] - 1) if q["price"] and p["price"] else float("inf")
    chosen = {}
    for q in sorted(old, key=lambda q: (distance(q), q["asin"])):
        family = q.get("family", q["asin"])
        if family == p.get("family"):
            continue
        chosen.setdefault(family, q)
        if len(chosen) == 5:
            break
    return [(q, distance(q) <= .20 + 1e-9) for q in chosen.values()]


def _difference(k, value, known, old_n):
    if not _valid(k, value) or k in DESCRIPTORS or value in EXCLUDED | {"否"}:
        return None
    if not known:
        return "老品均未标明该属性"
    # 连续数值/范围规格(如 3L/8餐/1-12份)：落入老品同单位已有区间内的普通档位不列为创新机会。
    span = _num_span(value)
    if span is not None:
        same_unit = [s for item in known if (s := _num_span(item)) is not None and s[2] == span[2]]
        if same_unit:
            old_lo = min(s[0] for s in same_unit)
            old_hi = max(s[1] for s in same_unit)
            # 区间起点写 0（如 0-24份 表示可设 0 份跳过该餐）且上限未超老品最大值(如 1-50份)，不算规格突破。
            if span[1] <= old_hi and (old_lo <= span[0] or (span[0] == 0 and span[1] > 0)):
                return None
            return "规格突破"
    denom = old_n if old_n else sum(known.values())
    if value in known:
        return "已有少数方案" if known[value] / denom < .2 else None
    if k.startswith("是否"):
        return "新增能力候选"
    if span is not None:
        return "规格差异"
    return "老品未见该属性值"


def _delta(subtype, group, matched, old, new, controls, k, dim, value, kind, dist):
    def rate(ps):
        return _rate(sum(_has_token(k, p["attrs"][k], value) for p in ps), len(ps))

    matches = [p for p in group if _has_token(k, p["attrs"][k], value)]
    families = {p.get("family", p["asin"]) for p in matches}
    brands = {p["brand"] for p in matches if p["brand"]}
    comparisons = []
    for p in matches:
        peers = matched[p["asin"]]
        comparisons.append(dict(asin=p["asin"], price=p["price"], source_row=p["source_row"],
                                peers=[dict(asin=q["asin"], price=q["price"], same_band=same,
                                            value=q["attrs"][k]) for q, same in peers]))
    observed = rate(group)
    base = rate(old)
    other = rate(controls)
    known_controls = sum(_valid(k, p["attrs"][k]) for p in controls)
    confirmed_matches = [p for p in matches if p.get("status") == CONFIRMED]
    status = CONFIRMED if confirmed_matches else PENDING
    needs_peer_verify = bool(old) and (
        kind in ("老品未明确", "老品均未标明该属性")
        or not any(
            _valid(k, q["value"]) and not _has_token(k, q["value"], value)
            for c in comparisons for q in c["peers"]
        )
    )
    if not old or needs_peer_verify or not confirmed_matches:
        level = "待核"
    elif (
        len(families) >= 2
        and len(brands) >= 2
        and observed > base
        and (not known_controls or other is None or observed > other)
    ):
        level = "优先关注"
    else:
        level = "单品试水"
    return dict(subtype=subtype, dim=dim, attr=k, value=value, kind=kind, level=level, status=status,
                needs_peer_verify=needs_peer_verify,
                old_count=dist["values"].get(value, 0), old_known=dist["known"], old_n=len(old), old_rate=base,
                new_rate=rate(new), group_n=len(group), hits=len(matches), group_rate=observed,
                confirmed_hits=len(confirmed_matches),
                control_hits=sum(_has_token(k, p["attrs"][k], value) for p in controls),
                control_n=len(controls), control_rate=other,
                vs_old=observed - base if base is not None else None,
                vs_control=observed - other if other is not None else None,
                brands=len(brands), families=len(families), examples=comparisons,
                asins="、".join(x["asin"] for x in matches), task=TASKS[dim])


def analyze(products, dims, variants, end):
    groups = defaultdict(list)
    for v in variants:
        products[v["asin"]]["status"] = v["status"]
    # 真实月表、标准化导出与重放工作区的排序可以不同。固定样本顺序以稳定同票取值与例证。
    for p in sorted(products.values(), key=lambda p: p["asin"]):
        if p["subtype"]:
            groups[p["subtype"]].append(p)
    counts, baseline, combos, deltas, matrix = [], [], [], [], []
    for sub, sample in sorted(groups.items(), key=lambda pair: (-len(pair[1]), pair[0])):
        old = [p for p in sample if p["age"] == "老品"]
        new = [p for p in sample if p["age"] == "新品"]
        controls = [p for p in new if p["status"] == "未成长对照"]
        counts.append(dict(subtype=sub, old=len(old), new=len(new), unknown=len(sample)-len(old)-len(new),
                           brands=len({p["brand"] for p in old if p["brand"]}),
                           confirmed=sum(p["status"] == CONFIRMED for p in new),
                           pending=sum(p["status"] == PENDING for p in new),
                           controls=len(controls), state="缺老品基线" if not old else "仅老品" if not new else "有新老品"))
        candidates = defaultdict(list)
        matched = {p["asin"]: _match(p, old) for p in new if p["status"] in (CONFIRMED, PENDING)}
        for k, dim in dims.items():
            left, right = _distribution(old, k), _distribution(new, k)
            kind = _attr_kind(k, old or sample)
            review = _config(old, k, left, end, attr_kind=kind)
            baseline.append(dict(subtype=sub, attr=k, dim=dim, old=left, new=right, **review))
            if review["decision"] in ("基础候选", "必备·锁定方案", "小样本必备·锁定方案"):
                candidates[dim].append((left["value_rate"] or 0.0, dim, k, left["top"]))
            growth_group = [p for p in new if p["status"] in (CONFIRMED, PENDING)]
            tokens = sorted({tok for p in growth_group for tok in _tokens(k, p["attrs"][k])})
            for value in tokens:
                diff_kind = _difference(k, value, left["values"], len(old))
                if not diff_kind:
                    continue
                d = _delta(sub, growth_group, matched, old, new, controls, k, dim, value,
                           diff_kind if old else "新细分观察", left)
                # 有老品基线时仅保留新品组占比确实高于老品基线的正向差异
                if old and d["old_rate"] is not None and d["group_rate"] is not None and d["group_rate"] <= d["old_rate"]:
                    continue
                deltas.append(d)
        combos.extend(_combos(sub, old, candidates))
        for dim in DIMENSIONS:
            items = [x for x in baseline if x["subtype"] == sub and x["dim"] == dim]
            diff = [x for x in deltas if x["subtype"] == sub and x["dim"] == dim]

            def locked_str():
                big = [f"{b['attr']}={b['old']['top']}" for b in items if b["decision"] == "必备·锁定方案"]
                small = [f"{b['attr']}={b['old']['top']}" for b in items if b["decision"] == "小样本必备·锁定方案"]
                parts = list(big)
                if small:
                    parts.append("[小样本] " + "、".join(small))
                return "、".join(parts)

            def multi_str():
                big = [f"{b['attr']}[{b.get('summary_text') or b['old']['top']}]"
                       for b in items if b["decision"] == "必备·多方案可选"]
                small = [f"{b['attr']}[{b.get('summary_text') or b['old']['top']}]"
                         for b in items if b["decision"] == "小样本必备·多方案可选"]
                parts = list(big)
                if small:
                    parts.append("[小样本] " + "、".join(small))
                return "、".join(parts)

            def common_str():
                return "、".join(
                    f"{b['attr']}={b['old']['top']}" if b.get("attr_kind") == "能力有无"
                    else f"{b['attr']}[{b.get('summary_text') or b['old']['top']}]"
                    for b in items if b["decision"] == "基础候选"
                )

            def spec_str():
                return "、".join(
                    f"{b['attr']}: {b.get('summary_text') or b['old']['top']}"
                    for b in items if b["decision"] == "主流规格带"
                )

            pri_obs = sorted({f"{x['attr']}={x['value']}" for x in diff if x["level"] == "优先关注"})
            tri_obs = sorted({f"{x['attr']}={x['value']}" for x in diff if x["level"] == "单品试水"})
            pen_obs = sorted({f"{x['attr']}={x['value']}" for x in diff if x["level"] == "待核"})
            obs_lines = []
            if pri_obs:
                obs_lines.append(f"优先({len(pri_obs)})：" + "、".join(pri_obs))
            if tri_obs:
                obs_lines.append(f"单品({len(tri_obs)})：" + "、".join(tri_obs))
            if pen_obs:
                obs_lines.append(f"待核({len(pen_obs)})：" + "、".join(pen_obs))

            matrix.append(dict(subtype=sub, dim=dim, old=len(old), new=len(new),
                               required=locked_str(),
                               required_multi=multi_str(),
                               common=common_str(),
                               specs=spec_str(),
                               priority=len(pri_obs),
                               trial=len(tri_obs),
                               confirmed=len(pri_obs) + len(tri_obs),
                               pending=len(pen_obs),
                               observations="\n".join(obs_lines)))
    overview = []
    for dim in DIMENSIONS:
        items = [row for row in deltas if row["dim"] == dim]
        levels = Counter(row["level"] for row in items)
        comparable = [row for row in items if row["level"] in {"优先关注", "单品试水", "待核"}]
        overview.append(dict(dim=dim, total=len(items), priority=levels["优先关注"], trial=levels["单品试水"],
                             pending=levels["待核"], unclear=sum(bool(row.get("needs_peer_verify")) for row in items),
                             missing=sum(row.get("kind") == "新细分观察" for row in items),
                             examples="\n".join(f'{x["subtype"]} · {x["attr"]}={x["value"]} · {x["asins"]}'
                                                for x in comparable[:3]), task=TASKS[dim]))
    return dict(counts=counts, baseline=baseline, combos=combos, deltas=deltas, matrix=matrix, overview=overview)
