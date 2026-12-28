# -*- coding: utf-8 -*-
"""新品成长分析——结构化数据操作。

每个 stage 都是纯函数：输入事实表 / 家族表，输出新的表，不产生副作用（MCP 除外，显式传入）。
数据流：
    facts (变体×月份)
      ├─ S2 merge_family_chains   → families（父ASIN 家族链）
      ├─ S3 detect_variant_events → events / parent_changes
      ├─ S4 check_onsale          → onsale（在售状态）
      ├─ S5 rolling_metrics       → 家族级滚动指标
      └─ S6 classify              → 结论
"""
from __future__ import annotations

import math
import statistics
from collections import defaultdict
from typing import Any, Iterable

from .config import AnalysisConfig

Record = dict[str, Any]


# --------------------------------------------------------------------------- #
# 通用工具
# --------------------------------------------------------------------------- #
def _num(v: Any) -> float | None:
    """把 Excel 单元格转成 float；空/非法返回 None。"""
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def median(vals: Iterable[float | None]) -> float | None:
    vs = [v for v in vals if v is not None]
    return statistics.median(vs) if vs else None


def linear_fit(xs: list[float], ys: list[float]) -> tuple[float, float]:
    """一元线性回归，返回 (斜率, R²)；样本不足返回 (0, 0)。"""
    n = len(xs)
    if n < 2:
        return 0.0, 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    if sxx == 0:
        return 0.0, 0.0
    slope = sxy / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    r2 = max(0.0, 1 - ss_res / ss_tot) if ss_tot > 0 else 0.0
    return slope, r2


# --------------------------------------------------------------------------- #
# S1 抽取：变体 × 月份 事实表
# --------------------------------------------------------------------------- #
def build_fact_table(prod_rows: Iterable[Record], keepa_cache: Record, cfg: AnalysisConfig,
                     overrides: Record | None = None) -> list[Record]:
    """生成事实表：一行 = (变体ASIN, 月份)。

    prod_rows 需含字段：父ASIN/变体ASIN/品牌/上架时间/月销量/变体月销量/大类BSR/评分数/评分
    keepa_cache: {asin: {month: {"大类BSR_月均": x, "覆盖天数": n, ...}}}
    """
    facts: list[Record] = []
    for r in prod_rows:
        month = str(r.get("月份") or "").strip()
        asin = str(r.get("变体ASIN") or "").strip()
        parent = str(r.get("父ASIN") or "").strip()
        if not (month and asin and parent):
            continue
        cache = (keepa_cache.get(asin) or {}).get(month) or {}
        facts.append({
            "month": month,
            "asin": asin,
            "parent": parent,
            "brand": r.get("品牌"),
            "listed": _listed_with_override(asin, r.get("上架时间"), overrides),
            "sales": _num(r.get("变体月销量")) or 0.0,
            "parent_sales": _num(r.get("月销量")),
            "bsr": _num(cache.get("大类BSR_月均")),
            "bsr_days": _num(cache.get("覆盖天数")),
            "reviews": _num(r.get("评分数")),
            # 2026-12-11: 评分 0 表示"还没有评分"，视为缺失，避免出现 0.0→4.0(+4.00) 这种假变化
            "rating": (None if (_num(r.get("评分")) == 0) else _num(r.get("评分"))),
        })
    return facts


# --------------------------------------------------------------------------- #
# S2 家族链：把因换父体/合并拆分而断裂的父ASIN 串成连续时间线
# --------------------------------------------------------------------------- #
def merge_family_chains(facts: Iterable[Record], cfg: AnalysisConfig,
                        facts_all: Iterable[Record] | None = None) -> list[Record]:
    """以变体ASIN 为连接键做并查集，输出家族表（一行 = 一个家族）。"""
    facts = list(facts)
    first_seen: dict[str, dict[str, str]] = defaultdict(dict)
    for f in facts:
        by_parent = first_seen[f["asin"]]
        parent, month = f["parent"], f["month"]
        by_parent[parent] = min(month, by_parent.get(parent, month))

    parents = sorted({f["parent"] for f in facts})
    idx = {p: n for n, p in enumerate(parents)}
    uf = list(range(len(parents)))

    def find(x: int) -> int:
        while uf[x] != x:
            uf[x] = uf[uf[x]]
            x = uf[x]
        return x

    # 父体活跃月份集合：必须用**全量事实**判断是否同期共存
    # （只用新品过滤后的事实会漏掉"父体靠老变体继续存活"的情况，导致误合并）
    active: dict[str, set[str]] = defaultdict(set)
    for f in (facts_all if facts_all is not None else facts):
        active[f["parent"]].add(f["month"])

    def coexists(a: str, b: str) -> bool:
        """两个父体是否在同一个月都活跃（同月共存 → 是两条不同链接，不能合并）。"""
        return bool(active.get(a) and active.get(b) and (active[a] & active[b]))

    merged_pairs: list[tuple[str, str, str]] = []
    blocked_pairs: list[tuple[str, str, str]] = []
    # 只有"父体 A 退场、父体 B 接手同一变体"（活动月份不重叠）才算同一条链接的延续
    for asin, seen in first_seen.items():
        # 父体同月开始活跃时，按该变体实际进入各父体的月份排序。
        # 仍并列时以父 ASIN 兜底，避免相邻合并随集合遍历顺序漂移。
        ps = sorted(seen, key=lambda p: (min(active.get(p) or {"9999-99"}), seen[p], p))
        for k in range(1, len(ps)):
            a, b = ps[k - 1], ps[k]
            if coexists(a, b):
                blocked_pairs.append((asin, a, b))
                continue
            ra, rb = find(idx[a]), find(idx[b])
            if ra != rb:
                uf[rb] = ra
            merged_pairs.append((asin, a, b))

    global _LAST_LINK_DIAG
    _LAST_LINK_DIAG = {"merged": merged_pairs, "blocked": blocked_pairs}

    groups: dict[int, list[str]] = defaultdict(list)
    for p in parents:
        groups[find(idx[p])].append(p)

    last_month: dict[str, str] = {}
    for f in facts:
        p, m = f["parent"], f["month"]
        if p not in last_month or cfg.month_index(m) > cfg.month_index(last_month[p]):
            last_month[p] = m

    families: list[Record] = []
    for members in groups.values():
        members.sort(key=lambda p: (cfg.month_index(last_month.get(p, "")) if last_month.get(p) else -1, p),
                     reverse=True)
        families.append({
            "family_id": members[0],
            "chain": members,
            "brand": next((f["brand"] for f in facts if f["parent"] == members[0]), None),
            "variants": sorted({f["asin"] for f in facts if f["parent"] in members}),
        })
    return families


def family_monthly(facts: Iterable[Record], family: Record, cfg: AnalysisConfig) -> dict[str, Record]:
    """把家族内所有变体按月聚合（同一变体当月只计一次；共享指标取中位）。"""
    facts = list(facts)
    chain = set(family["chain"])
    bucket: dict[str, dict[str, Record]] = defaultdict(dict)
    for f in facts:
        if f["parent"] in chain:
            bucket[f["month"]][f["asin"]] = f

    out: dict[str, Record] = {}
    for month, variants in bucket.items():
        sales = sum(v["sales"] for v in variants.values())
        # 按父体分组：BSR/评分数/评分取"当月变体数最多的父体"（主父体），保证口径一致
        by_parent: dict[str, list[Record]] = defaultdict(list)
        for v in variants.values():
            by_parent[v["parent"]].append(v)
        primary = max(by_parent, key=lambda p: (len(by_parent[p]), p)) if by_parent else None
        prim_vals = by_parent.get(primary, []) if primary else []
        out[month] = {
            "sales": round(sales, 2),
            "n": len(variants),
            "bsr": median(v["bsr"] for v in prim_vals),
            "reviews": median(v["reviews"] for v in prim_vals),
            "rating": median(v["rating"] for v in prim_vals),
            "primary_parent": primary,
            "primary_asins": {x["asin"] for x in prim_vals},
            "primary_reviews": median(v["reviews"] for v in prim_vals),
            "parents_with_data": len([p for p, vs in by_parent.items() if any(x["bsr"] is not None for x in vs)]),
        }
    return out


# --------------------------------------------------------------------------- #
# S3 事件识别：变体增删 + 换父体 + 跳升
# --------------------------------------------------------------------------- #
def detect_variant_events(family: Record, monthly: dict[str, Record], cfg: AnalysisConfig) -> list[Record]:
    months = [m for m in cfg.months if m in monthly]
    events: list[Record] = []
    for k in range(1, len(months)):
        m0, m1 = months[k - 1], months[k]
        n0, n1 = monthly[m0]["n"], monthly[m1]["n"]
        if n0 == n1:
            continue
        d_sales = monthly[m1]["sales"] - monthly[m0]["sales"]
        r0, r1 = monthly[m0]["reviews"], monthly[m1]["reviews"]
        jump_sales = bool(monthly[m0]["sales"]) and monthly[m1]["sales"] >= monthly[m0]["sales"] * cfg.jump_ratio
        jump_rev = bool(r0) and r1 is not None and r1 >= r0 * cfg.jump_ratio
        events.append({
            "family_id": family["family_id"],
            "month": m1,
            "kind": "合并" if n1 > n0 else "拆分",
            "n_from": n0,
            "n_to": n1,
            "sales_delta": round(d_sales, 2),
            "sales_ratio": round(monthly[m1]["sales"] / monthly[m0]["sales"], 3) if monthly[m0]["sales"] else None,
            "reviews_delta": (r1 - r0) if (r0 is not None and r1 is not None) else None,
            "jump_sales": jump_sales,
            "jump_reviews": jump_rev,
        })
    return events


def detect_parent_changes(facts: Iterable[Record], cfg: AnalysisConfig) -> list[Record]:
    """变体换父体事件（同一变体在相邻月份挂到不同父ASIN）。"""
    hist: dict[str, dict[str, str]] = defaultdict(dict)
    for f in facts:
        hist[f["asin"]][f["month"]] = f["parent"]
    out: list[Record] = []
    for asin, by_month in hist.items():
        ms = [m for m in cfg.months if m in by_month]
        for k in range(1, len(ms)):
            if by_month[ms[k]] != by_month[ms[k - 1]]:
                out.append({"asin": asin, "month_from": ms[k - 1], "month_to": ms[k],
                            "parent_from": by_month[ms[k - 1]], "parent_to": by_month[ms[k]]})
    return out


# --------------------------------------------------------------------------- #
# S4 在售校验
# --------------------------------------------------------------------------- #
def onsale_status(monthly: dict[str, Record], cfg: AnalysisConfig) -> str:
    """离线判定：基准月是否有数据、近3月是否全 0。"""
    months = [m for m in cfg.months if m in monthly]
    if not months:
        return "无数据"
    if months[-1] != cfg.reference_month:
        return f"末期无数据(末月{months[-1]})"
    tail = [monthly[m]["sales"] for m in months[-3:]]
    if tail and all(s == 0 for s in tail):
        return "近3月0销量(疑似停售)"
    return "在售"


def apply_mcp_onsale(onsale: Record[str, str], mcp_found: dict[str, Record]) -> None:
    """用 MCP 查询结果覆盖离线判定：查到记录且价格>0 的视为仍在售。"""
    for family_id, rec in mcp_found.items():
        if family_id not in onsale:
            continue
        prices = [r.get("price") for r in rec.get("variants", []) if _num(r.get("price"))]
        if rec.get("variants") and prices and max(prices) > 0:
            onsale[family_id] = "在售(MCP核对)"


# --------------------------------------------------------------------------- #
# S5 滚动窗口指标
# --------------------------------------------------------------------------- #
def rolling_metrics(monthly: dict[str, Record], cfg: AnalysisConfig) -> Record:
    months = [m for m in cfg.months if m in monthly]
    sales = [monthly[m]["sales"] for m in months]
    w = cfg.roll_window
    roll: list[float | None] = [None] * (w - 1) + [
        round(statistics.mean(sales[k - w + 1:k + 1]), 2) for k in range(w - 1, len(sales))
    ]

    ramp_month = None
    for k in range(cfg.ramp_consecutive, len(roll)):
        if all(roll[k - j] is not None and roll[k - j] >= cfg.min_scale_roll3
               for j in range(cfg.ramp_consecutive)):
            ramp_month = months[k]
            break

    pts = [(k, roll[k]) for k in range(len(roll)) if roll[k] is not None]
    slope, r2 = linear_fit([p[0] for p in pts], [p[1] for p in pts]) if len(pts) >= 3 else (0.0, 0.0)

    last_roll = roll[-1] if roll and roll[-1] is not None else None
    first_roll = pts[0][1] if pts else None
    return {
        "months": months,
        "sales": sales,
        "roll3": roll,
        "ramp_month": ramp_month,
        "slope": round(slope, 2),
        "r2": round(r2, 3),
        "first_roll": first_roll,
        "last_roll": last_roll,
        "scaled": bool(last_roll is not None and last_roll >= cfg.min_scale_roll3),
    }


def merge_impact(monthly: dict[str, Record], events: list[Record], cfg: AnalysisConfig) -> Record:
    """合并/拆分对销量的影响：累计增量、扣除合并跳升后的序列。"""
    months = [m for m in cfg.months if m in monthly]
    adj = [monthly[m]["sales"] for m in months]
    merge_gain = sum(e["sales_delta"] for e in events if e["kind"] == "合并" and e["sales_delta"] > 0)
    split_loss = sum(-e["sales_delta"] for e in events if e["kind"] == "拆分" and e["sales_delta"] < 0)
    for e in events:
        if e["kind"] == "合并" and e["sales_delta"] > 0:
            start = cfg.month_index(e["month"])
            for k in range(start, len(adj)):
                adj[k] -= e["sales_delta"]
    # 2026-12-11: 分母从"末月-首月"改成"峰值-首月"，避免首末接近时比值爆表/为 None
    sales_seq = [monthly[m]["sales"] for m in months]
    peak = max(sales_seq) if sales_seq else 0
    base_gap = (peak - sales_seq[0]) if sales_seq else 0
    merge_share = (merge_gain / base_gap) if (base_gap and base_gap > 0) else None
    return {"adj": adj, "merge_gain": round(merge_gain, 2), "split_loss": round(split_loss, 2),
            "merge_share": round(merge_share, 3) if merge_share is not None else None}


# --------------------------------------------------------------------------- #
# S5b 纯滚动窗口趋势（不用回归，只看 roll3 自身的变化）
# --------------------------------------------------------------------------- #
def rolling_trend(metrics: Record, cfg: AnalysisConfig) -> Record:
    """只看滚动均值序列：首期/峰值/末期、回撤幅度、是否连续下降。"""
    roll = [v for v in metrics["roll3"] if v is not None]
    if not roll:
        return {"direction": "无数据", "first": None, "peak": None, "last": None,
                "rise_ratio": None, "drawdown": None, "streak_down": 0, "pullback_ok": False}

    first, peak, last = roll[0], max(roll), roll[-1]
    rise = (last / first) if first else None
    drawdown = (1 - last / peak) if peak else None
    streak = 0
    for k in range(len(roll) - 1, 0, -1):
        if roll[k] < roll[k - 1]:
            streak += 1
        else:
            break

    if peak <= 0:
        direction = "无销量"
    elif drawdown is not None and drawdown >= cfg.decline_drop and streak >= cfg.decline_streak:
        direction = "衰退"
    elif drawdown is not None and drawdown >= cfg.weak_drop and streak >= cfg.decline_streak:
        direction = "回落走弱"
    elif rise is not None and rise >= cfg.rise_ratio:
        direction = "上升"
    else:
        direction = "走平"

    return {
        "direction": direction, "first": first, "peak": peak, "last": last,
        "rise_ratio": round(rise, 3) if rise is not None else None,
        "drawdown": round(drawdown, 3) if drawdown is not None else None,
        "streak_down": streak,
        "pullback_ok": bool(peak and last >= peak * cfg.pullback_tolerance),
    }


# --------------------------------------------------------------------------- #
# S5c 诊断解读：把「销量/BSR/评分数/评分」的变化写成一句人话 + 问题类型
# --------------------------------------------------------------------------- #
def diagnose(monthly: Record[str, Record], metrics: Record, trend: Record,
             events: list[Record], cfg: AnalysisConfig) -> tuple[str, str]:
    """返回 (问题类型, 诊断要点)。"""
    months = metrics["months"]
    sales = metrics["sales"]
    if not months:
        return ("无数据", "无可用月份")

    # 销量峰值月与末月
    pk = max(range(len(sales)), key=lambda k: sales[k])
    s_peak, s_last = sales[pk], sales[-1]
    s_chg = (s_last / s_peak - 1) if s_peak else None

    # BSR：数值越小越好
    # 2026-12-11: BSR 不再比"历史最好值"（会把不同口径的月份混在一起），
    #   改为"末月 vs 3 个月前"，缺失则回退到"末月 vs 首月"。
    bsr_series = {m: monthly[m]["bsr"] for m in months}
    bsr_months = [m for m in months if bsr_series[m] is not None]
    bsr_txt = ""
    bsr_worse = bsr_better = False
    bsr_base_m = None
    if len(bsr_months) >= 2 and bsr_series[months[-1]] is not None:
        last_v = bsr_series[months[-1]]
        cand = [m for m in bsr_months[:-1]]
        base_m = cand[max(0, len(cand) - 3)] if len(cand) >= 3 else cand[0]
        base_v = bsr_series[base_m]
        bsr_base_m = base_m
        ratio = last_v / base_v if base_v else None
        bsr_txt = f"BSR {int(base_v)}({base_m}) → {int(last_v)}({months[-1]})"
        if ratio:
            bsr_txt += f"（差 {ratio:.1f} 倍）" if ratio >= 1 else f"（好 {(1/ratio):.1f} 倍）"
            bsr_worse = ratio >= 1.2
            bsr_better = ratio <= 0.8
        # 主父体切换提示：只有当两个月份的主父体"变体集几乎不重叠"时，BSR 才真的不可比
        if bsr_base_m:
            s0 = monthly[bsr_base_m].get("primary_asins") or set()
            s1 = monthly[months[-1]].get("primary_asins") or set()
            ov = (len(s0 & s1) / max(1, min(len(s0), len(s1)))) if (s0 and s1) else 0
            if monthly[bsr_base_m].get("primary_parent") != monthly[months[-1]].get("primary_parent") and ov < 0.5:
                bsr_txt += "（主父体已切换且变体不重叠，BSR 不可直接比较）"

    # 评分数与评分
    rev_pairs = [(m, monthly[m]["reviews"]) for m in months if monthly[m]["reviews"] is not None]
    rat_pairs = [(m, monthly[m]["rating"]) for m in months if monthly[m]["rating"] is not None]
    rev_txt = ""
    rev_up = None
    if len(rev_pairs) >= 2:
        rev_up = rev_pairs[-1][1] > rev_pairs[0][1]
        rev_txt = f"评分数 {int(rev_pairs[0][1])}→{int(rev_pairs[-1][1])}{'仍增' if rev_up else '停滞/下降'}"
    rat_txt = ""
    rat_stable = None
    if len(rat_pairs) >= 2:
        delta = rat_pairs[-1][1] - rat_pairs[0][1]
        last_rev = monthly[rat_pairs[-1][0]].get("primary_reviews")
        small_sample = last_rev is not None and last_rev < 10
        rat_stable = abs(delta) <= 0.10
        suffix = "（稳定）" if rat_stable else f"（{delta:+.2f}）"
        if small_sample:
            suffix += f"，评分数仅 {int(last_rev)}，样本太小不据此归因"
            rat_stable = None          # 不参与归因
        rat_txt = f"评分 {rat_pairs[0][1]:.1f}→{rat_pairs[-1][1]:.1f}{suffix}"

    # 滚动峰值/末期，用于"是否曾起量"的前置判断
    roll_vals = [v for v in metrics["roll3"] if v is not None]
    peak_roll = max(roll_vals) if roll_vals else None
    last_roll = metrics["last_roll"]

    # 归因
    days = cfg.month_index(months[-1]) - cfg.month_index(months[pk]) if months else 0
    if peak_roll is not None and peak_roll < cfg.min_scale_roll3:
        code = "未起量（选品/定位）"
        why = f"滚动峰值仅 {peak_roll:.0f}，从未达到 {cfg.min_scale_roll3:.0f} 的起量门槛，属选品/定位层面的问题"
    elif (last_roll is not None and peak_roll is not None
          and last_roll < cfg.min_scale_roll3 <= peak_roll):
        code = "冲高回落（未守住）"
        why = (f"峰值曾达 {peak_roll:.0f} 但末月回落到 {last_roll:.0f}（低于 {cfg.min_scale_roll3:.0f} 门槛），"
               f"说明短期冲量没守住")
    elif events:
        kinds = {e["kind"] for e in events}
        direction_now = trend.get("direction")
        merge_months = [e["month"] for e in events if e["kind"] == "合并"]
        if "合并" in kinds and direction_now in ("衰退", "回落走弱"):
            code = "合并冲高后衰退"
            why = (f"{merge_months[0]} 变体合并把销量冲到 {int(s_peak)}（峰值），"
                   f"随后连跌至末月 {int(s_last)}；合并只解释了峰值来源，不改变走弱结论")
        elif "合并" in kinds:
            code = "变体合并影响"
            why = "家族内发生过变体合并，销量含并入部分"
        elif "拆分" in kinds:
            code = "变体拆分影响"
            why = "家族内发生过变体拆分，销量可能被拆走"
        else:
            code, why = "有变体变更", "变体结构发生变化"
    elif rat_stable is False and rat_pairs and rat_pairs[-1][1] < rat_pairs[0][1]:
        code, why = "口碑问题", "评分下降，可能是差评/质量问题"
    elif (s_chg is not None and s_chg <= -0.15) and bsr_worse and (rat_stable is not False):
        code, why = "流量/竞争问题", "销量与 BSR 同向恶化但评分稳定，更像流量或竞争加剧"
    elif (s_chg is not None and s_chg <= -0.15) and bsr_better:
        code, why = "转化/价格问题", "曝光（BSR）还在改善但销量下滑，更像转化或价格问题"
    elif s_chg is not None and s_chg >= 0.15:
        code, why = "正向增长", "销量较峰值继续上行"
    else:
        code, why = "平稳", "销量在峰值附近波动，无明显恶化"

    parts = []
    if s_peak:
        parts.append(f"销量峰值 {int(s_peak)}({months[pk]}) → 末月 {int(s_last)}({months[-1]})"
                     f"（{s_chg:+.0%}）")
    if bsr_txt:
        parts.append(bsr_txt)
    if rev_txt:
        parts.append(rev_txt)
    if rat_txt:
        parts.append(rat_txt)
    parts.append(f"回落已持续 {days} 个月" if days > 0 else "末月仍在峰值附近")
    text = "；".join(parts) + f" → 判为{why}"
    return (code, text)


# --------------------------------------------------------------------------- #
# S6 分类
# --------------------------------------------------------------------------- #
def classify(metrics: Record, impact: Record, onsale: str, cfg: AnalysisConfig,
             trend: Record | None = None) -> str:
    """trend_mode="rolling" 时只看滚动窗口变化；"regression" 时沿用斜率+R²。"""
    labels = cfg.labels
    if not str(onsale).startswith("在售"):
        return labels["delisted"]
    if cfg.trend_mode == "rolling":
        trend = trend or rolling_trend(metrics, cfg)
        direction = trend["direction"]
        # 2026-12-11: 先判方向（衰退/回落走弱），再判合并——否则"合并冲高后回落"会被误标成"增长主要来自合并"
        if direction == "衰退":
            return labels["decline"]
        if direction == "回落走弱":
            return labels.get("weakening", labels["decline"])
        if impact["merge_share"] is not None and impact["merge_share"] >= cfg.merge_share_dominant:
            return labels["merge_driven"]
        if direction == "上升" and metrics["scaled"]:
            return labels["grow_clean"] if trend["pullback_ok"] else labels["grow_volatile"]
        if metrics["scaled"]:
            return labels["flat_scaled"]
        return labels["not_scaled"]

    if metrics["slope"] > 0 and metrics["r2"] >= cfg.r2_min and metrics["scaled"]:
        return labels["grow_clean"]
    if metrics["slope"] > 0 and metrics["scaled"]:
        return labels["grow_volatile"]
    if metrics["slope"] < 0 and metrics["r2"] >= cfg.r2_min:
        return labels["decline"]
    if metrics["scaled"]:
        return labels["flat_scaled"]
    return labels["not_scaled"]


# --------------------------------------------------------------------------- #
# S0 新品过滤（写死：上架 <= new_product_max_days 天才纳入新品分析）
# --------------------------------------------------------------------------- #
def filter_new_products(facts: Iterable[Record], cfg: AnalysisConfig) -> list[Record]:
    """按上架日期过滤：只保留在基准月末仍属新品的变体行。"""
    from datetime import date, timedelta

    year, month = (int(x) for x in cfg.reference_month.split("-"))
    # 基准月末
    if month == 12:
        ref_end = date(year, 12, 31)
    else:
        ref_end = date(year, month + 1, 1) - timedelta(days=1)
    cutoff = ref_end - timedelta(days=cfg.new_product_max_days)

    out: list[Record] = []
    for f in facts:
        listed = str(f.get("listed") or "")[:10]
        try:
            y, m, d = (int(x) for x in listed.split("-"))
            ld = date(y, m, d)
        except (ValueError, TypeError):
            continue
        if ld < cutoff:
            continue
        out.append(f)
    return out


# --------------------------------------------------------------------------- #
# S0b 老品父体隔离：父体下只要出现过"上架 > cutoff"的变体，就判为老品父体
# --------------------------------------------------------------------------- #
def split_new_old_parents(facts_all: Iterable[Record], cfg: AnalysisConfig) -> tuple[set[str], set[str]]:
    """返回 (新品父体集合, 老品父体集合)。

    判定依据：该父体在**全量事实**中是否出现过上架日期早于截断日的变体。
    """
    from datetime import date, timedelta

    year, month = (int(x) for x in cfg.reference_month.split("-"))
    ref_end = date(year, 12, 31) if month == 12 else date(year, month + 1, 1) - timedelta(days=1)
    cutoff = ref_end - timedelta(days=cfg.new_product_max_days)

    parent_has_old: dict[str, bool] = {}
    parent_has_new: dict[str, bool] = {}
    for f in facts_all:
        p = f["parent"]
        listed = str(f.get("listed") or "")[:10]
        try:
            y, m, d = (int(x) for x in listed.split("-"))
            ld = date(y, m, d)
        except (ValueError, TypeError):
            continue
        if ld < cutoff:
            parent_has_old[p] = True
        else:
            parent_has_new[p] = True

    old_parents = {p for p in parent_has_old if parent_has_old[p]}
    new_parents = {p for p in parent_has_new if p not in old_parents}
    return new_parents, old_parents


# --------------------------------------------------------------------------- #
# S5d 规模档位（依据榜单分位数锚定）
# --------------------------------------------------------------------------- #
def scale_tier(last_roll: float | None, cfg: AnalysisConfig) -> str:
    if last_roll is None:
        return "无数据"
    if last_roll < cfg.tier_scaled:
        return cfg.labels["tier_none"]
    if last_roll < cfg.tier_qualified:
        return cfg.labels["tier_scaled"]
    if last_roll < cfg.tier_major:
        return cfg.labels["tier_qualified"]
    return cfg.labels["tier_major"]


# --------------------------------------------------------------------------- #
# S8 变体层：家族内部逐变体的销量变化（子体 ASIN 粒度）
# --------------------------------------------------------------------------- #
def variant_rollup(timeline: Record[str, Record], facts: list[Record], family: Record,
                   cfg: AnalysisConfig, facts_all: list[Record] | None = None) -> list[Record]:
    """timeline 为 family_monthly 的结果；facts 为 S0 过滤后的事实表。

    每个变体输出：月度序列、首末/峰值、末月占比、起量月、滚动方向、结论。
    """
    chain = set(family["chain"])
    # asin -> {month: {...}}；用全量事实以便同时展示老品变体（标注后不参与家族汇总）
    src = facts_all if facts_all else facts
    new_asins = {f["asin"] for f in facts if f["parent"] in chain}
    by_asin: dict[str, dict[str, Record]] = defaultdict(dict)
    meta: dict[str, Record] = {}
    for f in src:
        if f["parent"] not in chain:
            continue
        by_asin[f["asin"]][f["month"]] = f
        meta.setdefault(f["asin"], {"brand": f["brand"], "listed": f["listed"], "parent": f["parent"]})

    fam_months = [m for m in cfg.months if m in timeline]
    out: list[Record] = []
    for asin, months in by_asin.items():
        ms = [m for m in cfg.months if m in months]
        if not ms:
            continue
        sales = [months[m]["sales"] for m in ms]
        # 用家族时间线补零（变体某月没数据 ≠ 家族没有）
        series = []
        for m in fam_months:
            series.append((m, months[m]["sales"] if m in months else None))
        vals = [v for _, v in series if v is not None]
        w = cfg.roll_window
        roll = [None] * (w - 1) + [
            round(statistics.mean([v if v is not None else 0 for _, v in series[k - w + 1:k + 1]]), 2)
            for k in range(w - 1, len(series))
        ]
        last = series[-1][1] if series else None
        fam_last = timeline.get(fam_months[-1], {}).get("sales") if fam_months else None
        share = (last / fam_last) if (last is not None and fam_last) else None

        ramp = None
        for k in range(cfg.ramp_consecutive, len(roll)):
            if all(roll[k - j] is not None and roll[k - j] >= cfg.min_scale_roll3
                   for j in range(cfg.ramp_consecutive)):
                ramp = series[k][0]
                break

        rr = [v for v in roll if v is not None]
        trend_dir = "无数据"
        first_r = peak_r = last_r = None
        if rr:
            first_r, peak_r, last_r = rr[0], max(rr), rr[-1]
            dd = (1 - last_r / peak_r) if peak_r else None
            streak = 0
            for k in range(len(rr) - 1, 0, -1):
                if rr[k] < rr[k - 1]:
                    streak += 1
                else:
                    break
            if dd is not None and dd >= cfg.decline_drop and streak >= cfg.decline_streak:
                trend_dir = "衰退"
            elif dd is not None and dd >= cfg.weak_drop and streak >= cfg.decline_streak:
                trend_dir = "回落走弱"
            elif first_r and last_r >= first_r * cfg.rise_ratio:
                trend_dir = "上升"
            else:
                trend_dir = "走平"

        # 归属判定
        first_obs, last_obs = ms[0], ms[-1]
        flags = []
        if fam_months and first_obs != fam_months[0]:
            flags.append("中途新增")
        if fam_months and last_obs != fam_months[-1]:
            flags.append("中途消失")
        if share is not None and share >= cfg.variant_major_share:
            flags.append("主力")
        if last is not None and last < 30:
            flags.append("边缘")

        scaled_ok = (
            (last_r is not None and last_r >= cfg.min_scale_roll3)
            or (last is not None and last >= cfg.min_scale_roll3)
        )
        if len(ms) < cfg.variant_min_months:
            concl = "数据不足"
        elif trend_dir == "衰退" or trend_dir == "回落走弱":
            concl = "走弱"
        elif trend_dir == "上升":
            concl = "成长" if scaled_ok else "未起量"
        elif "主力" in flags:
            concl = "主力走平"
        else:
            concl = "边缘/平稳"

        out.append({
            "家族ID": family["family_id"],
            "变体ASIN": asin,
            "品牌": meta[asin]["brand"],
            "上架时间": meta[asin]["listed"],
            "是否新品": ("是" if is_new_listing(meta[asin]["listed"], cfg) else
                       ("否" if is_new_listing(meta[asin]["listed"], cfg) is False else "未知")),
            "计入家族汇总": "是" if asin in new_asins else "否",
            "迁移轨迹": parent_path(by_asin[asin], cfg),
            "首次出现月": first_obs,
            "最后出现月": last_obs,
            "有数据月数": len(ms),
            "首月销量": sales[0],
            "末月销量": last,
            "累计销量": round(sum(sales), 0),
            "末月占家族比": round(share, 3) if share is not None else None,
            "起量月": ramp or "",
            "滚动方向": trend_dir,
            "标记": "、".join(flags) or "—",
            "结论": concl,
            "月度序列": "; ".join(f"{m}:{'—' if v is None else int(v)}" for m, v in series),
            "_series": series,
        })
    out.sort(key=lambda x: (0 if x["计入家族汇总"] == "是" else 1, -(x["末月销量"] or 0), x["变体ASIN"]))
    return out


# --------------------------------------------------------------------------- #
# S9 变体贡献分解：家族月度增量的来源拆解
#   存量变体变化 + 新增变体贡献 + 消失变体损失 = 家族月度变化
# --------------------------------------------------------------------------- #
def variant_contribution(family: Record, facts: list[Record], timeline: Record[str, Record],
                         cfg: AnalysisConfig) -> dict:
    """返回 {"rows": 逐月分解, "summary": 汇总}。"""
    chain = set(family["chain"])
    by_month: dict[str, dict[str, float]] = defaultdict(dict)
    for f in facts:
        if f["parent"] in chain:
            by_month[f["month"]][f["asin"]] = f["sales"]

    months = [m for m in cfg.months if m in timeline]
    rows: list[Record] = []
    tot_stock = tot_new = tot_lost = 0.0
    for k in range(1, len(months)):
        m0, m1 = months[k - 1], months[k]
        a, b = by_month.get(m0, {}), by_month.get(m1, {})
        stock = sum(b[x] - a[x] for x in (set(a) & set(b)))
        new = sum(b[x] for x in (set(b) - set(a)))
        lost = -sum(a[x] for x in (set(a) - set(b)))
        delta = timeline[m1]["sales"] - timeline[m0]["sales"]
        rows.append({
            "家族ID": family["family_id"], "月份": m1,
            "家族销量_上月": timeline[m0]["sales"], "家族销量_本月": timeline[m1]["sales"],
            "家族变化": round(delta, 2),
            "存量变体贡献": round(stock, 2),
            "新增变体贡献": round(new, 2),
            "消失变体贡献": round(lost, 2),
            "校验差额": round(delta - (stock + new + lost), 2),
        })
        tot_stock += stock
        tot_new += new
        tot_lost += lost
    summary = {
        "家族ID": family["family_id"], "品牌": family["brand"],
        "期数": len(rows),
        "累计变化": round(sum(r["家族变化"] for r in rows), 2),
        "累计存量贡献": round(tot_stock, 2),
        "累计新增贡献": round(tot_new, 2),
        "累计消失贡献": round(tot_lost, 2),
    }
    return {"rows": rows, "summary": summary}


def new_cutoff(cfg: AnalysisConfig):
    """新品截断日 = 基准月末 - new_product_max_days。"""
    from datetime import date, timedelta

    year, month = (int(x) for x in cfg.reference_month.split("-"))
    ref_end = date(year, 12, 31) if month == 12 else date(year, month + 1, 1) - timedelta(days=1)
    return ref_end - timedelta(days=cfg.new_product_max_days)


def is_new_listing(listed: str | None, cfg: AnalysisConfig) -> bool | None:
    """上架日是否 >= 截断日；无法解析返回 None。"""
    from datetime import date

    txt = str(listed or "")[:10]
    try:
        y, m, d = (int(x) for x in txt.split("-"))
        return date(y, m, d) >= new_cutoff(cfg)
    except (ValueError, TypeError):
        return None


_LAST_LINK_DIAG: dict = {"merged": [], "blocked": []}


def last_link_diag() -> dict:
    """最近一次 merge_family_chains 的链接诊断：merged=判定同链接；blocked=共用变体但同期共存（不同链接）。"""
    return _LAST_LINK_DIAG


def parent_path(by_month: dict[str, Record], cfg: AnalysisConfig) -> str:
    """把"变体按月所属父体"压成迁移轨迹：P1(2025-12~2026-08) → P2(2026-09~2026-10)。"""
    segs: list[tuple[str, str, str]] = []
    for m in cfg.months:
        f = by_month.get(m)
        if not f:
            continue
        pa = f.get("parent")
        if segs and segs[-1][0] == pa:
            segs[-1] = (pa, segs[-1][1], m)      # 延续当前段
        else:
            segs.append((pa, m, m))
    if not segs:
        return ""
    if len(segs) == 1:
        return f"{segs[0][0]}({segs[0][1]}~{segs[0][2]})"
    return " → ".join(f"{p_}({a}~{b})" for p_, a, b in segs)


def _listed_with_override(asin: str, listed, overrides: Record | None):
    """上架日缺失时用 MCP 覆盖层兜底。"""
    if listed not in (None, ""):
        return listed
    rec = (overrides or {}).get(str(asin)) or {}
    return rec.get("availableDate") or listed


# --------------------------------------------------------------------------- #
# S2b 延续视图：跟着"变体"走，不跟着"父体"走
#   同一批变体在后续月份迁移到别的父体时，把那些月份接在后面，
#   避免"父体改名/变体迁移"导致曲线中途断掉。
# --------------------------------------------------------------------------- #
def continuity_timeline(facts_all: list[Record], family: Record, cfg: AnalysisConfig) -> dict[str, Record]:
    # 只用"本家族的新品变体"（family["variants"]），不混入同父体下的老品
    asins = set(family.get("variants") or [])
    if not asins:
        chain = set(family["chain"])
        asins = {f["asin"] for f in facts_all if f["parent"] in chain}
    out: dict[str, Record] = {}
    for m in cfg.months:
        rows = [f for f in facts_all if f["month"] == m and f["asin"] in asins]
        if not rows:
            continue
        out[m] = {
            "sales": round(sum(r["sales"] for r in rows), 2),
            "n": len({r["asin"] for r in rows}),
            "parents": sorted({r["parent"] for r in rows}),
            "bsr": median(r["bsr"] for r in rows),
            "reviews": median(r["reviews"] for r in rows),
            "rating": median(r["rating"] for r in rows),
        }
    return out


# --------------------------------------------------------------------------- #
# S6b 综合结论：产品竞争力（延续视图）× 运营策略（合并/拆分/迁移）
# --------------------------------------------------------------------------- #
def operation_flag(merge_share: float | None, events: list[Record], parent_moved: bool,
                   cfg: AnalysisConfig) -> str:
    kinds = {e["kind"] for e in events}
    has_merge = "合并" in kinds
    has_split = "拆分" in kinds
    wins = "稳定成长" in ""  # 占位，避免误用
    if has_merge and merge_share is not None and merge_share >= cfg.merge_share_dominant:
        return "合并驱动"
    if has_merge and has_split:
        return "合并+拆分"
    if has_merge:
        return "有合并（影响有限）"
    if has_split:
        return "有拆分"
    if parent_moved:
        return "仅父体迁移"
    return "无操作"


def final_verdict(product_concl: str, op_flag: str, cfg: AnalysisConfig) -> str:
    """产品结论为主，运营策略为辅，组合成一句可执行的结论。"""
    P = product_concl
    grow = "稳定成长" in P
    volatile = "波动" in P
    flat = "走平" in P
    weak = ("回落走弱" in P) or ("衰退" in P)
    not_scaled = "未起量" in P

    if not_scaled:
        return "未起量（无竞争力）" + ("·含合并" if "合并" in op_flag else "")
    if grow:
        if op_flag == "合并驱动":
            return "成长·主要靠合并放大"
        if op_flag in ("合并+拆分", "有合并（影响有限）"):
            return "成长·含合并操作"
        if op_flag == "仅父体迁移":
            return "成长·有迁移但内生"
        return "成长·内生（无操作）"
    if volatile:
        return "成长但不稳" + ("·合并驱动" if op_flag == "合并驱动" else "")
    if flat:
        if op_flag == "合并驱动":
            return "走平·靠合并维持"
        if op_flag == "有拆分":
            return "走平·拆分后残量"
        return "走平"
    if weak:
        if op_flag == "合并驱动":
            return "见顶回落·前期靠合并虚增"
        if op_flag == "有拆分":
            return "见顶回落·拆分导致"
        return "见顶回落（自然）"
    return f"{P}／{op_flag}"
