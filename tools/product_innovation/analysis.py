"""所有分母以最终细分类型内的唯一变体为单位。"""
import re
from collections import Counter, defaultdict
from functools import lru_cache
from itertools import combinations
from statistics import mean

from tools.attr_stability.unknowns import is_unknown

from .growth import CONFIRMED, EARLY, PENDING
from .sources import DIMENSIONS, UNKNOWN
from .verify import PSEUDO_LEVEL

# 已明确缺少配置仍然是已知记录，保留原词供分布、复核和对照使用。
_ABSENT = frozenset({
    "否", "无", "没有", "不带", "不含", "不支持", "不具备", "未配备", "不配备", "未配置",
    "不适配", "不提供", "无此项", "无此配置", "无此功能", "无识别", "无联网", "不联网",
    "无需电源", "无需供电", "未安装", "未配", "不配", "未设", "未设置", "no", "false", "absent", "not supported", "not included",
})
_AFFIRMATIVE = {"是", "有", "支持", "具备", "配备", "yes", "true"}
_BINARY = _AFFIRMATIVE | {"否", "无", "不支持", "不具备", "no", "false"}
_ZERO = re.compile(r"0+(?:\.0+)?(?:个|台|颗|只|片|格|餐|次|组|条|件|ml|l|w|v|mah|db|cm|mm|kg|g)?")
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
        return "不适用"
    if rate >= .6:
        return "基础候选"
    if rate >= .2:
        return "可选"
    return "差异"


@lru_cache(maxsize=8192)
def _tokens(k, v):
    """按商品拆多选，显式否定也算已知，重复项只记一次。"""
    raw = "" if v is None else str(v).strip()
    if k.startswith("是否"):
        # 是否列无法解释的文字仍按未知处理。
        if not raw or raw in UNKNOWN or is_unknown(raw):
            return ()
        return (raw,) if raw.casefold() in _AFFIRMATIVE | {"1"} or not _positive(k, raw) else ()
    parts = (t.strip() for t in raw.split("、"))
    return tuple(dict.fromkeys(t for t in parts if t not in UNKNOWN and not is_unknown(t)))


def _valid(k, v):
    return bool(_tokens(k, v))


@lru_cache(maxsize=8192)
def _positive(k, token):
    """按单个已知选项判断是否实际配备，不对“无”字前缀一刀切。"""
    val = re.sub(r"\s+", "", token.casefold())
    base = re.split(r"[(（]", val, maxsplit=1)[0]
    if token.casefold() in _ABSENT or base in _ABSENT or _ZERO.fullmatch(base):
        return False
    if base.startswith(("不具备", "不支持", "不可", "不能", "无法", "未配备", "未配置", "不配备", "未安装", "没有",
                        "不含", "不带", "未带", "未含", "未提供", "未设置", "未集成")):
        return False
    attr = k.casefold()
    # “不 + 所问能力”是明确否定，不能据首字排除“不锈钢”“不粘涂层”等方案。
    if base.startswith("不") and len(base) > 1 and base[1:] in attr and base not in attr:
        return False
    if re.match(r"^(?:no|without)\s+", token, re.I):
        return False
    # “无”可能是方案名的一部分。保护有明确构造、工艺、感官含义的词和独立方案。
    if not base.startswith("无") or base.startswith(("无线", "无刷", "无级", "无纺", "无香", "无绳", "无缝")):
        return True
    if base.endswith(("式", "型", "工艺", "方案")) or base.startswith(
        ("无工具", "无需工具", "无接触", "无损", "无螺丝", "无打孔", "无需打孔")
    ):
        return True
    # 比对“无 + 缺失对象”和属性名，兼容“无内置X”“无X功能”“无X设计”等写法。
    subject = re.sub(r"^无(?:内置|外置|独立|附加)?", "", base)
    if subject.endswith("功能"):
        return False
    if subject and subject in attr:
        return False
    stem = re.sub(r"(?:设计|装置|配置|模块|系统|结构)$", "", subject)
    if any(stem[i:i + 2] in attr for i in range(len(stem) - 1)):
        return False
    # 短组件名与方式列的核心词可能只重合一个字，如“无滤芯 / 过滤方式”。
    if len(stem) == 2 and attr.endswith(("方式", "配置", "类型", "介质", "材质")) and stem[0] in attr[:-2]:
        return False
    return True


def _has_positive(k, cell):
    return any(_positive(k, t) for t in _tokens(k, cell))


def _has_token(k, cell_val, token):
    return token in _tokens(k, cell_val)


_BRAND_NOISE_PATTERNS = (
    re.compile(r"^\s*see\s+more\s+(.+?)\s+products\s*$", re.I),
    re.compile(r"^\s*visit\s+(?:the\s+)?(.+?)\s+store\s*$", re.I),
    re.compile(r"^\s*(?:brand|品牌)\s*[:：]\s*(.+?)\s*$", re.I),
)


def clean_brand_name(raw) -> str:
    """清洗亚马逊页面残留的品牌文案（如 'See more PETSDA products' -> 'PETSDA'）。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    # 截断混入的页面脚本片段
    s = re.split(r"\s*\(function\b|\s*Search this page\b", s, maxsplit=1, flags=re.I)[0].strip()
    for _ in range(2):
        changed = False
        for pat in _BRAND_NOISE_PATTERNS:
            m = pat.match(s)
            if m and m.group(1).strip():
                s = m.group(1).strip()
                changed = True
        if not changed:
            break
    return s


def _brand_key(p):
    brand = clean_brand_name(p.get("brand")).casefold()
    return "" if is_unknown(brand) or brand in {"无品牌", "未明确品牌", "unknown"} else brand


def _brands(group):
    return {key for p in group if (key := _brand_key(p))}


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
    options = [_tokens(k, p["attrs"][k]) for p in group]
    token_counts = Counter(t for row in options for t in row)
    n = len(group)
    known = sum(bool(row) for row in options)
    hits = sum(any(_positive(k, t) for t in row) for row in options)
    values = dict(token_counts.most_common())
    top = next((t for t in values if _positive(k, t)), "")
    matched = [p for p, row in zip(group, options) if top in row] if top else []
    return dict(n=n, hits=hits, rate=_rate(hits, n), known=known, known_rate=_rate(known, n),
                top=top, value_rate=_rate(token_counts[top], n) if top else None,
                top_brands=len(_brands(matched)),
                top_families=len({p["family"] for p in matched if p.get("family")}),
                values=values)


def _combo_weights(items, sales_by_asin=None, rev_by_asin=None) -> list[float]:
    """计算组内各 SKU 的「12个月销量(50%) + 12个月销额(50%)」综合权重。"""
    n = len(items or [])
    if not n:
        return []
    sales_list = [max(0.0, float((sales_by_asin or {}).get(p.get("asin"), 0.0) or 0.0)) for p in items]
    rev_list = [max(0.0, float((rev_by_asin or {}).get(p.get("asin"), 0.0) or 0.0)) for p in items]
    components = []
    tot_s, tot_r = sum(sales_list), sum(rev_list)
    if tot_s > 0:
        components.append([s / tot_s for s in sales_list])
    if tot_r > 0:
        components.append([r / tot_r for r in rev_list])
    if not components:
        return []
    k = len(components)
    return [sum(comp[i] for comp in components) / k for i in range(n)]


def _sales_distribution(group, k, sales_by_asin=None, rev_by_asin=None):
    """按「12个月销量(50%) + 12个月销额(50%)」综合权重统计属性分布。

    调用方显式传入销量/销额映射（即使为空）表示加权模式：若组内12个月销量与销额
    全为0/缺失，标记 no_data=True 并由页面直接显示「无数据」；不传映射的历史直调保持
    等权计数兼容。"""
    base = _distribution(group, k)
    weighted_mode = sales_by_asin is not None or rev_by_asin is not None
    if not group or not weighted_mode:
        return base
    weights = _combo_weights(group, sales_by_asin, rev_by_asin)
    total_w = sum(weights)
    if total_w <= 0:
        return {**base, "rate": None, "known_rate": None, "top": "", "value_rate": None,
                "value_shares": {}, "weighted_by": "sales_and_revenue",
                "no_data": True}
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


def sales_rev_maps(facts, products=None, *, month=None, all_months=True):
    """聚合事实表为 ASIN → 12个月总销量 / 总销额，供步骤19属性分布按销量+销额加权。"""
    sales_by_asin: dict[str, float] = {}
    rev_by_asin: dict[str, float] = {}
    rows = list(facts or [])
    target = str(month or "")[:7]
    if not all_months and not target:
        months = [str(r.get("month") or "")[:7] for r in rows if r.get("month")]
        target = max(months) if months else ""
    for row in rows:
        if not all_months and target and str(row.get("month") or "")[:7] != target:
            continue
        asin = row.get("asin")
        if not asin:
            continue
        sales = row.get("sales")
        if sales is not None:
            try:
                sales_by_asin[asin] = sales_by_asin.get(asin, 0.0) + float(sales)
            except (TypeError, ValueError):
                pass
        rev = row.get("revenue")
        price = row.get("price")
        if price is None and products and asin in products:
            price = (products.get(asin) or {}).get("price")
        if rev is None and sales is not None and price is not None:
            try:
                rev = float(sales) * float(price)
            except (TypeError, ValueError):
                rev = None
        if rev is not None:
            try:
                rev_by_asin[asin] = rev_by_asin.get(asin, 0.0) + float(rev)
            except (TypeError, ValueError):
                pass
    return sales_by_asin, rev_by_asin


def _weighted(group, k, v, field):
    buckets = defaultdict(list)
    for p in group:
        key = _brand_key(p) if field == "brand" else p.get(field)
        if key:
            cell = p["attrs"][k]
            buckets[key].append(_has_positive(k, cell) if v is None else _has_token(k, cell, v))
    return mean(mean(xs) for xs in buckets.values()) if buckets else None


def _attr_kind(k, sample):
    """把属性归为 4 类：描述属性 / 能力有无(是否*) / 规格档位(数值或区间) / 方案选型(离散枚举/多值)。"""
    if k in DESCRIPTORS:
        return "描述属性"
    if k.startswith("是否"):
        return "能力有无"
    tokens = [tok for p in sample for tok in _tokens(k, p["attrs"][k])]
    if tokens and all(t.casefold() in _BINARY for t in tokens):
        return "能力有无"
    pos = [tok for tok in tokens if _positive(k, tok)]
    if not pos:
        return "方案选型"
    num_cnt = sum(_num_span(tok) is not None for tok in pos)
    return "规格档位" if num_cnt / len(pos) >= 0.7 else "方案选型"


def _spec_summary(dist, k):
    """格式化规格档位型或分流方案型的 Top2 分布与数值区间摘要。"""
    if dist.get("no_data"):
        return "无数据"
    n = dist["n"] or 1
    pos = [(tok, cnt) for tok, cnt in dist["values"].items() if _positive(k, tok)]
    if not pos:
        return ""
    shares = dist.get("value_shares")
    pct_of = (lambda tok, cnt: round(float(shares.get(tok, 0.0)) * 100)) if shares else (lambda tok, cnt: round(cnt * 100 / n))
    top_str = " / ".join(f"{tok}({pct_of(tok, cnt)}%)" for tok, cnt in pos[:2])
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


def _config(old, k, dist, end, attr_kind=None):
    kind = attr_kind or _attr_kind(k, old)
    value = dist["top"]
    if not old:
        return {"attr_kind": kind, "decision": "不适用", "summary_text": "", "multi_solution": False}
    if dist.get("no_data"):
        return {"attr_kind": kind, "decision": "无数据", "summary_text": "无数据",
                "brands": 0, "families": 0, "brand_rate": None, "family_rate": None,
                "recent_rate": None, "examples": "", "multi_solution": False}
    if kind == "描述属性" or not dist["hits"] or not value:
        return {"attr_kind": kind, "decision": "不适用", "summary_text": "", "multi_solution": False}

    # 模块覆盖与单方案覆盖分开。规格档位和多方案模块按任一正向值统计。
    pos_matched = [p for p in old if _has_positive(k, p["attrs"][k])]
    pos_brands = _brands(pos_matched)
    pos_families = {p["family"] for p in pos_matched if p.get("family")}
    pos_brand_rate = _weighted(old, k, None, "brand")
    pos_family_rate = _weighted(old, k, None, "family")
    recent = [p for p in old if p.get("last_month") == end]
    pos_recent_rate = _rate(sum(_has_positive(k, p["attrs"][k]) for p in recent), len(recent))
    if kind == "规格档位":
        decision = "主流规格带" if (dist["rate"] or 0) >= .6 else tier(dist["rate"])
        return dict(attr_kind=kind, decision=decision, summary_text=_spec_summary(dist, k),
                    brands=len(pos_brands), families=len(pos_families),
                    brand_rate=pos_brand_rate, family_rate=pos_family_rate,
                    recent_rate=pos_recent_rate,
                    examples="、".join(p["asin"] for p in pos_matched[:3]),
                    multi_solution=False)

    matched = [p for p in old if _has_token(k, p["attrs"][k], value)]
    brand_rate = _weighted(old, k, value, "brand")
    family_rate = _weighted(old, k, value, "family")
    recent_rate = _rate(sum(_has_token(k, p["attrs"][k], value) for p in recent), len(recent))

    mod_rate = dist["rate"] or 0.0
    val_rate = dist["value_rate"] or 0.0
    locked_ok_large = (
        val_rate >= .8 and len(old) >= 20 and dist["top_brands"] >= 3 and dist["top_families"] >= 5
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

    multi_solution = False
    if locked_ok_large:
        decision = "必备方案"
        summary_text = f"{value}({round(val_rate * 100)}%)"
    elif module_ok_large and kind == "方案选型":
        decision = "必备方案"
        multi_solution = True
        summary_text = _spec_summary(dist, k)
    elif locked_ok_small:
        decision = "必备方案"
        summary_text = f"{value}({round(val_rate * 100)}%)"
    elif module_ok_small and kind == "方案选型":
        decision = "必备方案"
        multi_solution = True
        summary_text = _spec_summary(dist, k)
    else:
        # 方案选型看模块覆盖率落入 基础候选(60-79%) / 可选(20-59%) / 差异(<20%)
        decision = tier(mod_rate)
        summary_text = _spec_summary(dist, k) if kind == "方案选型" else f"{value}({round(val_rate * 100)}%)"

    use_pos = decision == "必备方案" and multi_solution
    return dict(attr_kind=kind, decision=decision, summary_text=summary_text,
                multi_solution=multi_solution,
                brands=len(pos_brands) if use_pos else dist["top_brands"],
                families=len(pos_families) if use_pos else dist["top_families"],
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
                                   brands=len(_brands(members)),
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
    if not _valid(k, value) or k in DESCRIPTORS or not _positive(k, value):
        return None
    if not known:
        return "老品均未标明该属性"
    # 连续数值/范围规格(如 3L/8餐/1-12份)：落入老品同单位已有区间内的普通档位不列为创新机会。
    span = _num_span(value)
    if span is not None:
        same_unit = [s for item in known if _positive(k, item)
                     and (s := _num_span(item)) is not None and s[2] == span[2]]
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
    if k.startswith("是否") or value.casefold() in _AFFIRMATIVE:
        return "新增能力候选"
    if span is not None:
        return "规格差异"
    return "老品未见该属性值"


def _weighted_token_rate(group, k, value, sales_by_asin=None, rev_by_asin=None):
    """按12个月销量+销额权重计算组内包含某方案的占比；无有效权重返回 None（页面显示无数据）。"""
    if not group:
        return None
    weighted_mode = sales_by_asin is not None or rev_by_asin is not None
    weights = _combo_weights(group, sales_by_asin, rev_by_asin)
    total_w = sum(weights)
    if total_w > 0:
        hit_w = sum(w for p, w in zip(group, weights) if _has_token(k, p["attrs"][k], value))
        return round(hit_w / total_w, 4)
    if weighted_mode:
        return None
    return _rate(sum(_has_token(k, p["attrs"][k], value) for p in group), len(group))


def _delta(subtype, group, matched, old, new, controls, k, dim, value, kind, dist,
           new_dist=None, sales_by_asin=None, rev_by_asin=None):
    matches = [p for p in group if _has_token(k, p["attrs"][k], value)]
    families = {p.get("family", p["asin"]) for p in matches}
    brands = _brands(matches)
    brand_display = {}
    for p in matches:
        key = _brand_key(p)
        if key and key not in brand_display:
            brand_display[key] = clean_brand_name(p.get("brand")) or key
    brand_names = sorted(brand_display.values(), key=lambda s: s.casefold())
    comparisons = []
    for p in matches:
        peers = matched[p["asin"]]
        comparisons.append(dict(asin=p["asin"], price=p["price"], source_row=p["source_row"],
                                peers=[dict(asin=q["asin"], price=q["price"], same_band=same,
                                            value=q["attrs"][k]) for q, same in peers]))
    new_count = sum(_has_token(k, p["attrs"][k], value) for p in new)
    control_hits = sum(_has_token(k, p["attrs"][k], value) for p in controls)
    if dist.get("no_data"):
        base = None
    elif "value_shares" in dist:
        base = round(float(dist["value_shares"].get(value, 0.0)), 4)
    else:
        base = _rate(dist["values"].get(value, 0), len(old))
    observed = _weighted_token_rate(group, k, value, sales_by_asin, rev_by_asin)
    other = _weighted_token_rate(controls, k, value, sales_by_asin, rev_by_asin)
    new_rate = _weighted_token_rate(new, k, value, sales_by_asin, rev_by_asin)
    group_no_data = bool(group) and observed is None and (sales_by_asin is not None or rev_by_asin is not None)
    control_no_data = bool(controls) and other is None and (sales_by_asin is not None or rev_by_asin is not None)
    new_no_data = bool(new) and new_rate is None and (sales_by_asin is not None or rev_by_asin is not None)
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
        and observed is not None
        and base is not None
        and observed > base
        and (not known_controls or other is None or observed > other)
    ):
        level = "优先关注"
    else:
        level = "单品试水"
    return dict(subtype=subtype, dim=dim, attr=k, value=value, kind=kind, level=level, status=status,
                needs_peer_verify=needs_peer_verify,
                old_count=dist["values"].get(value, 0), old_known=dist["known"], old_n=len(old), old_rate=base,
                old_no_data=bool(dist.get("no_data")),
                new_count=new_count, new_rate=new_rate, new_n=len(new),
                new_no_data=new_no_data,
                new_known=sum(_valid(k, p["attrs"][k]) for p in new),
                group_n=len(group), group_known=sum(_valid(k, p["attrs"][k]) for p in group),
                hits=len(matches), group_rate=observed, group_no_data=group_no_data,
                control_known=known_controls,
                confirmed_hits=len(confirmed_matches),
                control_hits=control_hits,
                control_n=len(controls), control_rate=other, control_no_data=control_no_data,
                vs_old=observed - base if base is not None else None,
                vs_control=observed - other if other is not None else None,
                brands=len(brands), brand_names=brand_names, families=len(families), examples=comparisons,
                asins="、".join(x["asin"] for x in matches), task=TASKS[dim])


METRICS_VERSION = 3


def _sample_counts(sample):
    ages = Counter(p["age"] for p in sample)
    statuses = Counter(p.get("status") for p in sample if p["age"] == "新品")
    return dict(total=len(sample), old=ages["老品"], new=ages["新品"],
                unknown=len(sample) - ages["老品"] - ages["新品"],
                confirmed=statuses[CONFIRMED], pending=statuses[PENDING],
                controls=statuses["未成长对照"], early=statuses[EARLY],
                missing_last=statuses["末月未观察到"])


def update_signals(data, products):
    """核验前后统一聚合。商品与家族在各自范围内取并集，不能加总各维度的去重数。"""
    active = [d for d in data["deltas"] if d["level"] != PSEUDO_LEVEL]
    by_dim, by_sub, by_cell = defaultdict(list), defaultdict(list), defaultdict(list)
    for d in active:
        by_dim[d["dim"]].append(d)
        by_sub[d["subtype"]].append(d)
        by_cell[d["subtype"], d["dim"]].append(d)

    def metrics(rows):
        # examples 是每个命中新品的完整明细。同商品不同属性的证据都保留。
        asins = {e["asin"] for d in rows for e in d["examples"]}
        families = {products[a].get("family") or a for a in asins}
        return dict(signal_count=len(rows), signal_asins=len(asins), signal_families=len(families))

    data["summary"].update(metrics(active), dimensions={dim: len(by_dim[dim]) for dim in DIMENSIONS})
    for row in data["counts"]:
        row.update(metrics(by_sub[row["subtype"]]))
    for row in data["matrix"]:
        rows = by_cell[row["subtype"], row["dim"]]
        row.update(metrics(rows))
        lines = []
        for level, field, label in (("优先关注", "priority", "优先"),
                                    ("单品试水", "trial", "单品"), ("待核", "pending", "待核")):
            items = sorted(f"{x['attr']}={x['value']}" for x in rows if x["level"] == level)
            row[field] = len(items)
            if items:
                lines.append(f"{label}({len(items)})：" + "、".join(items))
        row.update(confirmed=row["priority"] + row["trial"], observations="\n".join(lines))

    overview = []
    for dim in DIMENSIONS:
        rows = by_dim[dim]
        levels = Counter(row["level"] for row in rows)
        overview.append(dict(dim=dim, total=len(rows), priority=levels["优先关注"], trial=levels["单品试水"],
                             pending=levels["待核"], unclear=sum(bool(row.get("needs_peer_verify")) for row in rows),
                             missing=sum(row.get("kind") == "新细分观察" for row in rows),
                             examples="\n".join(f'{x["subtype"]} · {x["attr"]}={x["value"]} · {x["asins"]}'
                                                for x in rows[:3]), task=TASKS[dim], **metrics(rows)))
    data["overview"] = overview


def analyze(products, dims, variants, end, *, sales_by_asin=None, rev_by_asin=None):
    groups = defaultdict(list)
    for v in variants:
        p = products[v["asin"]]
        p["status"] = v["status"]
        if not p.get("family") and v.get("family"):
            p["family"] = v["family"]
    # 真实月表、标准化导出与重放工作区的排序可以不同。固定样本顺序以稳定同票取值与例证。
    for p in sorted(products.values(), key=lambda p: p["asin"]):
        if p["subtype"]:
            groups[p["subtype"]].append(p)
    counts, baseline, combos, deltas, matrix = [], [], [], [], []
    for sub, sample in sorted(groups.items(), key=lambda pair: (-len(pair[1]), pair[0])):
        old = [p for p in sample if p["age"] == "老品"]
        new = [p for p in sample if p["age"] == "新品"]
        controls = [p for p in new if p["status"] == "未成长对照"]
        state = ("有新老品" if old else "缺老品基线") if new else ("仅老品" if old else "分龄未知")
        counts.append(dict(subtype=sub, brands=len(_brands(old)), state=state, **_sample_counts(sample)))
        candidates = defaultdict(list)
        growth_group = [p for p in new if p["status"] in (CONFIRMED, PENDING)]
        matched = {p["asin"]: _match(p, old) for p in growth_group}
        for k, dim in dims.items():
            left = _sales_distribution(old, k, sales_by_asin, rev_by_asin)
            right = _sales_distribution(new, k, sales_by_asin, rev_by_asin)
            kind = _attr_kind(k, old or sample)
            review = _config(old, k, left, end, attr_kind=kind)
            baseline.append(dict(subtype=sub, attr=k, dim=dim, old=left, new=right, **review))
            if review["decision"] == "基础候选" or (
                review["decision"] == "必备方案" and not review.get("multi_solution")
            ):
                candidates[dim].append((left["value_rate"] or 0.0, dim, k, left["top"]))
            tokens = sorted({tok for p in growth_group for tok in _tokens(k, p["attrs"][k])})
            for value in tokens:
                diff_kind = _difference(k, value, left["values"], len(old))
                if not diff_kind:
                    continue
                d = _delta(sub, growth_group, matched, old, new, controls, k, dim, value,
                           diff_kind if old else "新细分观察", left, new_dist=right,
                           sales_by_asin=sales_by_asin, rev_by_asin=rev_by_asin)
                # 有老品基线时仅保留新品组占比确实高于老品基线的正向差异
                if old and d["old_rate"] is not None and d["group_rate"] is not None and d["group_rate"] <= d["old_rate"]:
                    continue
                deltas.append(d)
        combos.extend(_combos(sub, old, candidates))
        for dim in DIMENSIONS:
            items = [x for x in baseline if x["subtype"] == sub and x["dim"] == dim]

            def locked_str():
                return "、".join(
                    f"{b['attr']}={b['old']['top']}" for b in items
                    if b["decision"] == "必备方案" and not b.get("multi_solution")
                )

            def multi_str():
                return "、".join(
                    f"{b['attr']}[{b.get('summary_text') or b['old']['top']}]"
                    for b in items if b["decision"] == "必备方案" and b.get("multi_solution")
                )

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

            def no_data_str():
                return "、".join(b["attr"] for b in items if b["decision"] == "无数据")

            matrix.append(dict(subtype=sub, dim=dim, old=len(old), new=len(new),
                               required=locked_str(), required_multi=multi_str(),
                               common=common_str(), specs=spec_str(), no_data=no_data_str()))

    summary = dict(metrics_version=METRICS_VERSION, variants=len(products), subtypes=len(counts),
                   untyped=sum(not p["subtype"] for p in products.values()),
                   **_sample_counts(products.values()))
    result = dict(summary=summary, counts=counts, baseline=baseline, combos=combos,
                  deltas=deltas, matrix=matrix)
    update_signals(result, products)
    return result
