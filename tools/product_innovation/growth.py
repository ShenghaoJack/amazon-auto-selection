"""直接复用 tools/newproduct_analysis 引擎做家族链评估与变体滚动筛选，避免两套口径分叉。"""
from __future__ import annotations

from collections import defaultdict
from statistics import mean, median

from tools.newproduct_analysis.config import AnalysisConfig
from tools.newproduct_analysis import stages as np_stages

MIN_SCALE = 100
MIN_MONTHS = 6
RISE = 1.20
CONFIRMED = "成长证据充分"
PENDING = "成长待核"
EARLY = "早期观察"

_LABEL_NORM = {
    "稳定成长（滚动窗口）": "稳定成长",
    "衰退（滚动窗口）": "衰退",
    "回落走弱（滚动窗口）": "回落走弱",
    "停售/末期无数据（结论不可用）": "末期无数据或连续零销量",
    "增长主要来自合并": "疑似合并驱动",
}


def _index(month):
    y, m = map(int, month.split("-"))
    return y * 12 + m


def _norm_label(label: str) -> str:
    return _LABEL_NORM.get(label, label)


def _series(rows):
    by_month = defaultdict(dict)
    for row in rows:
        if row["sales"] is not None:
            by_month[row["month"]][row["asin"]] = row["sales"]
    return dict(sorted(by_month.items()))


def _events(series):
    out = []
    months = list(series)
    for a, b in zip(months, months[1:]):
        prev, now = series[a], series[b]
        same = now.keys() & prev.keys()
        added, removed = now.keys() - prev.keys(), prev.keys() - now.keys()
        out.append(dict(month=b, previous=a, gap=_index(b) != _index(a) + 1,
                        entering="、".join(sorted(added)), leaving="、".join(sorted(removed)),
                        delta=sum(now.values()) - sum(prev.values()),
                        stock=sum(now[k] - prev[k] for k in same),
                        added=sum(now[k] for k in added), lost=-sum(prev[k] for k in removed),
                        more=len(now) > len(prev)))
    return out


def trend(series, end):
    """兼容单测与同细分家族初筛：基于 newproduct_analysis 滚动窗口与 added 合并占比。"""
    values = [sum(v.values()) for v in series.values()]
    roll = [round(mean(values[i:i + 3]), 2) for i in range(len(values) - 2)]
    result = dict(months=len(values), first=roll[0] if roll else None, last=roll[-1] if roll else None,
                  merge_share=None, peak=max(roll, default=None), label=EARLY, growth=None)
    if len(values) < MIN_MONTHS or sum(values) <= 1:
        return result
    first, last, peak = roll[0], roll[-1], max(roll)
    ev = _events(series)
    gain = sum(min(max(0, e["delta"]), max(0, e["added"])) for e in ev if e["more"])
    total_gain = sum(max(0, e["delta"]) for e in ev)
    base = max(max(values) - values[0], total_gain)
    share = min(1.0, gain / base) if base > 0 else None
    drawdown = 1 - last / peak if peak else 0
    if end not in series or not any(values[-3:]):
        label = "末期无数据或连续零销量"
    elif roll[-3] > roll[-2] > last and drawdown >= 0.2 - 1e-9:
        label = "衰退" if drawdown >= 0.4 - 1e-9 else "回落走弱"
    elif share is not None and share >= .5:
        label = "疑似合并驱动"
    elif last < MIN_SCALE:
        label = "未起量"
    elif first and last >= first * RISE:
        label = "稳定成长" if last >= peak * .9 else "成长但波动大"
    else:
        label = "已起量但走平" if first else "从零起量"
    result.update(label=label, merge_share=share, growth=last / first - 1 if first else None)
    return result


def _to_np_facts(facts, products):
    all_np, new_np = [], []
    for f in facts:
        if f.get("sales") is None:
            continue
        p = products.get(f["asin"])
        if not p:
            continue
        rec = {
            "month": f["month"],
            "asin": f["asin"],
            "parent": f["parent"],
            "brand": p.get("brand", ""),
            "listed": p.get("listed", ""),
            "sales": float(f["sales"]),
            "parent_sales": f.get("parent_sales"),
            "bsr": f.get("bsr"),
            "bsr_days": f.get("bsr_days"),
            "reviews": f.get("reviews"),
            "rating": None if f.get("rating") == 0 else f.get("rating"),
        }
        all_np.append(rec)
        if p.get("age") == "新品":
            new_np.append(rec)
    return all_np, new_np


def _variant_roll3(rows):
    vals = [r["sales"] for r in rows if r["sales"] is not None]
    if len(vals) < 3:
        return None, None, None
    roll = [round(mean(vals[i:i + 3]), 2) for i in range(len(vals) - 2)]
    return roll[0], roll[-1], max(roll)


def _median_valid(vals):
    xs = [v for v in vals if v is not None]
    return median(xs) if xs else None


def evaluate(facts, products, end):
    """直接调用 tools.newproduct_analysis.stages 执行 S2-S8，并输出步骤 19 精简变体结论。"""
    months_all = sorted({f["month"] for f in facts if f.get("month")})
    if end not in months_all:
        months_all.append(end)
        months_all.sort()
    cfg = AnalysisConfig(months=tuple(months_all), reference_month=end)

    all_np, new_np = _to_np_facts(facts, products)
    np_families = np_stages.merge_family_chains(new_np, cfg, facts_all=all_np)
    _, old_parents = np_stages.split_new_old_parents(all_np, cfg)

    parent_to_fam = {}
    for fam in np_families:
        for par in fam["chain"]:
            parent_to_fam[par] = fam["family_id"]

    by_asin = defaultdict(list)
    typed = defaultdict(list)
    for f in facts:
        fam_id = parent_to_fam.get(f["parent"], f["parent"])
        f["family"] = fam_id
        p = products.get(f["asin"])
        if not p:
            continue
        if f["month"] == p.get("last_month"):
            p["family"] = fam_id
        if p.get("age") == "新品" and f.get("sales") is not None:
            by_asin[f["asin"]].append(f)
            typed[fam_id, p["subtype"]].append(f)

    # 1. 家族级评估（直接调用 newproduct_analysis S2-S6）
    legacy_families = []
    fam_info = {}
    var_rollup_map = {}
    for fam in np_families:
        fid = fam["family_id"]
        monthly = np_stages.family_monthly(new_np, fam, cfg)
        ev_np = np_stages.detect_variant_events(fam, monthly, cfg)
        onsale = np_stages.onsale_status(monthly, cfg)
        metrics = np_stages.rolling_metrics(monthly, cfg)
        tr = np_stages.rolling_trend(metrics, cfg)
        # 用变体级新增销量重算 merge_share（修正存量暴涨被误判为合并驱动）
        fam_rows = [f for f in facts if f.get("family") == fid and products.get(f["asin"], {}).get("age") == "新品"]
        fam_ev = _events(_series(fam_rows))
        gain = sum(min(max(0, e["delta"]), max(0, e["added"])) for e in fam_ev if e["more"])
        total_gain = sum(max(0, e["delta"]) for e in fam_ev)
        vals = metrics["sales"]
        base = max((max(vals) - vals[0]) if vals else 0, total_gain)
        impact = np_stages.merge_impact(monthly, ev_np, cfg)
        impact["merge_share"] = round(min(1.0, gain / base), 3) if base > 0 else None

        raw_verdict = np_stages.classify(metrics, impact, onsale, cfg, tr) if len(monthly) >= cfg.min_months else EARLY
        norm_verdict = _norm_label(raw_verdict)
        tier = np_stages.scale_tier(metrics["last_roll"], cfg)
        diag_code, diag_text = np_stages.diagnose(monthly, metrics, tr, ev_np, cfg)
        has_old_parent = any(par in old_parents for par in fam["chain"])

        fam_rec = dict(
            family=fid, months=len(monthly), first=tr["first"], last=tr["last"], peak=tr["peak"],
            growth=(tr["last"] / tr["first"] - 1) if (tr["first"] and tr["last"] is not None) else None,
            merge_share=impact["merge_share"], label=norm_verdict, scale_tier=tier,
            onsale=onsale, diag_code=diag_code, diag_text=diag_text, has_old_parent=has_old_parent,
        )
        legacy_families.append(fam_rec)
        fam_info[fid] = fam_rec

        for vr in np_stages.variant_rollup(monthly, new_np, fam, cfg, facts_all=all_np):
            if vr["计入家族汇总"] == "是":
                # 若同一变体在多个不合并家族出现，保留有效月数最多/末月最新的记录
                prev = var_rollup_map.get(vr["变体ASIN"])
                if prev is None or (vr["有数据月数"], vr["最后出现月"]) > (prev["有数据月数"], prev["最后出现月"]):
                    var_rollup_map[vr["变体ASIN"]] = vr

    # 2. 同细分家族与事件（保持 downstream 兼容）
    events, cohorts = [], []
    for (fam, sub), rows in sorted(typed.items()):
        series = _series(rows)
        cohorts.append(dict(family=fam, subtype=sub, **trend(series, end)))
        events.extend(dict(family=fam, subtype=sub, **e) for e in _events(series))

    # 3. 新品变体精简结论（直接基于 newproduct_analysis 变体结论 + 规模档位 + 家族结论）
    variants = []
    status_rank = {CONFIRMED: 0, PENDING: 1, "未成长对照": 2, EARLY: 3, "末月未观察到": 4}
    for asin, p in sorted(products.items()):
        if p.get("age") != "新品":
            continue
        rows = sorted(by_asin.get(asin, []), key=lambda r: r["month"])
        vr = var_rollup_map.get(asin)
        fid = vr["家族ID"] if vr else (rows[-1]["family"] if rows else "")
        finfo = fam_info.get(fid, dict(label=EARLY, scale_tier="无数据", diag_code="", has_old_parent=False))

        first_r, last_r, peak_r = _variant_roll3(rows)
        last_seen = rows[-1]["month"] if rows else ""
        last_sales = rows[-1]["sales"] if rows else None
        var_tier = np_stages.scale_tier(last_r if last_r is not None else last_sales, cfg)
        np_verdict = vr["结论"] if vr else ("数据不足" if len(rows) < cfg.variant_min_months else "边缘/平稳")
        flags = vr["标记"] if vr else "—"
        rating_after = _median_valid([r["rating"] for r in rows[-3:]]) if rows else None
        reviews_after = _median_valid([r["reviews"] for r in rows[-3:]]) if rows else None
        bsr_before = _median_valid([r["bsr"] for r in rows[:3] if (r.get("bsr_days") or 0) * 2 >= 15]) if len(rows) >= 3 else None
        bsr_after = _median_valid([r["bsr"] for r in rows[-3:] if (r.get("bsr_days") or 0) * 2 >= 15]) if len(rows) >= 3 else None
        bsr_ratio = ((bsr_after - bsr_before) / bsr_before) if (bsr_before and bsr_after is not None) else None

        notes = []
        if flags and flags != "—":
            notes.append(flags)
        if finfo.get("has_old_parent"):
            notes.append("含老品父体")
        if len({r["parent"] for r in rows}) > 1:
            notes.append("父体迁移")
        if rows and any((r.get("bsr_days") or 0) < 15 for r in rows[-3:]) and bsr_ratio is None:
            notes.append("BSR月均覆盖不足")
        if rating_after is not None and rating_after < 4.0:
            notes.append(f"评分低于4星({rating_after:.1f})")
        if finfo.get("diag_code") and finfo["diag_code"] not in ("无数据", "正向增长", "平稳"):
            notes.append(finfo["diag_code"])

        # 核心映射（完全对齐 newproduct_analysis 结论 + 规模档位）
        scaled_ok = (last_r is not None and last_r >= MIN_SCALE) or (last_sales is not None and last_sales >= MIN_SCALE)
        if not rows or last_seen != end:
            status = "末月未观察到"
            if not notes:
                notes.append("基准月无销量记录")
        elif np_verdict == "数据不足":
            status = EARLY
            notes.insert(0, f"有效月数不足{cfg.variant_min_months}个月")
        elif np_verdict == "成长":
            if not scaled_ok:
                status = "未成长对照"
                notes.insert(0, f"未起量(<{MIN_SCALE})")
            elif not p.get("subtype"):
                status = PENDING
                notes.insert(0, "缺产品细分类型")
            elif rating_after is not None and rating_after < 4.0:
                status = PENDING
            elif finfo["label"] == "疑似合并驱动":
                status = PENDING
                notes.insert(0, "家族疑似合并驱动")
            else:
                status = CONFIRMED
        elif np_verdict == "主力走平" and var_tier in ("主力(≥800)", "合格(300-799)"):
            status = PENDING
            notes.insert(0, f"主力走平({var_tier})")
        else:
            status = "未成长对照"
            if np_verdict == "未起量":
                notes.insert(0, f"未起量(<{MIN_SCALE})")

        variants.append(dict(
            asin=asin, brand=p.get("brand", ""), subtype=p.get("subtype", ""),
            price=p.get("price"), listed=p.get("listed", ""),
            family=fid, family_label=finfo["label"], status=status,
            np_verdict=np_verdict, scale_tier=var_tier, flags=flags,
            months=len(rows), continuous=len(rows),
            start_month=rows[0]["month"] if rows else "", last_seen=last_seen,
            last_sales=last_sales,
            sales_series=[{"month": r["month"], "sales": float(r["sales"])}
                          for r in rows if r.get("sales") is not None],
            first=first_r, last=last_r, peak=peak_r,
            sales_before=first_r, sales_after=last_r,
            sales_ratio=((last_r - first_r) / first_r) if (first_r and last_r is not None) else None,
            growth=((last_r - first_r) / first_r) if (first_r and last_r is not None) else None,
            bsr_ratio=bsr_ratio, rating_after=rating_after, reviews_after=reviews_after,
            label=np_verdict,
            reasons="；".join(dict.fromkeys(notes)) if notes else "—",
        ))

    variants.sort(key=lambda v: (status_rank.get(v["status"], 9), -(v["last_sales"] or 0), v["asin"]))
    return legacy_families, cohorts, variants, events
