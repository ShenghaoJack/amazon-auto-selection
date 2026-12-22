"""14.4 历史月份与有效变体还原：按本机时区切月过滤未上架子体，识别历史跨月换父与成员不完整。"""
from __future__ import annotations

import calendar
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from core.traffic_fields import classify_lifecycle, parse_listed_date_local
from tools.brand_monthly_split.config import (
    norm_asin,
    normalize_product_scope,
    read_json,
    to_float,
    write_csv,
    write_json_atomic,
)
from tools.brand_monthly_split.s14_3_verify import check_relevance_detail


_STATIC_CATALOG_COLS = frozenset({
    "SKU", "详细参数", "品牌链接", "亮点", "商品详情页链接", "商品主图",
    "类目路径", "大类目", "小类目",
    "商品重量", "商品重量（单位换算）", "商品尺寸", "商品尺寸（单位换算）",
    "包装重量", "包装重量（单位换算）", "包装尺寸", "包装尺寸（单位换算）", "包装尺寸分段",
})

_SS_MANAGED_SKIP_KEYS = frozenset({
    "month", "月份", "asin", "ASIN", "变体ASIN", "parent_asin", "父ASIN", "父体ASIN",
    "ss_parent_asin", "ss_title", "标签",
    "monthly_sales", "月销量", "child_sales_tier", "子体销量",
    "variant_count", "变体数", "listed_date_raw", "上架时间",
    "price", "traffic_count", "流量词数", "page_brand", "title", "delivery", "rating",
})


def month_end_date(month_str: str) -> date:
    """返回 YYYY-MM 的月末日期。"""
    parts = str(month_str).strip().split("-")
    year, month = int(parts[0]), int(parts[1])
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, last_day)


def _is_retryable_llm_failure(decision: str, reason: str) -> bool:
    if str(decision or "").strip().lower() != "review":
        return False
    detail = str(reason or "").strip()
    return detail.startswith(("LLM复核失败", "LLM复核重试", "LLM已熔断", "LLM异常"))


def _local_tz_label() -> str:
    tz = datetime.now().astimezone().tzinfo
    return str(tz or "local")


def run_history_restore(
    verified_records: list[dict],
    monthly_ss_records: list[dict],
    months: list[str],
    out_dir,
    *,
    parent_child_map: dict | None = None,
    excluded_asins: set[str] | list[str] | None = None,
    product_scope: dict | None = None,
    step14_sample_asins: set[str] | list[str] | None = None,
    llm_reviewer: Callable[[dict], dict] | None = None,
    relevance_cache_path: Path | None = None,
    fallback_listed_dates: dict[str, str] | None = None,
    reference_date: date | str | None = None,
    log: Callable[[str], None] | None = None,
) -> dict:
    """为 12 个历史月份分别还原有效子体集合、历史归属父ASIN 与家庭完整度。"""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    # 步骤14 样本 ASIN(类目已验证 470) —— 用于"平台父体不在 pcm"时的兜底准入
    step14_sample = {norm_asin(x) for x in (step14_sample_asins or []) if norm_asin(x)}
    sample_rescued_asins: set[str] = set()
    sample_rescued_hits = 0
    tz_label = _local_tz_label()
    if log:
        log(f"开始历史月份还原: 核验通过 ASIN={len(verified_records)}, 历史SS记录={len(monthly_ss_records)}, 月份数={len(months)}, 时区={tz_label}")

    ver_by_asin: dict[str, dict] = {}
    for r in verified_records:
        a = norm_asin(r.get("asin") or r.get("page_selected_asin") or r.get("input_asin"))
        if a:
            ver_by_asin[a] = r

    # 构建按 (month, asin) 索引的卖家精灵月度证据（含历史父ASIN、月销量、子体档位、变体数、流量词数）
    # 同时从 12 个月全量记录中汇总每个 ASIN 的最早有效上架日期，用于全量回补空缺月份
    ss_by_ma: dict[tuple[str, str], dict] = {}
    ss_by_mp: dict[tuple[str, str], dict] = {}
    ss_latest_by_asin: dict[str, dict] = {}
    best_listed_12m: dict[str, tuple[date, str, str, str]] = {}
    listed_dates_12m: dict[str, set[date]] = {}
    sibling_best_meta: dict[str, dict] = {}
    ss_static_meta_by_asin: dict[str, dict] = {}

    fallback_listed_parsed: dict[str, tuple[date, str, str]] = {}
    for raw_a, raw_dt in (fallback_listed_dates or {}).items():
        na = norm_asin(raw_a)
        if not na:
            continue
        dt_f, iso_f = parse_listed_date_local(raw_dt)
        if dt_f is not None:
            prev_f = fallback_listed_parsed.get(na)
            if prev_f is None or dt_f < prev_f[0]:
                fallback_listed_parsed[na] = (dt_f, iso_f, str(raw_dt or "").strip())
    for rec in monthly_ss_records:
        m = str(rec.get("month") or rec.get("月份") or "").strip()
        a = norm_asin(rec.get("asin") or rec.get("ASIN") or rec.get("变体ASIN"))
        pa = norm_asin(rec.get("parent_asin") or rec.get("父ASIN"))
        if m and a:
            ss_by_ma[(m, a)] = rec
        if m and pa:
            prev = ss_by_mp.get((m, pa))
            ps = to_float(rec.get("monthly_sales") if "monthly_sales" in rec else rec.get("月销量"))
            prev_ps = to_float(prev.get("monthly_sales") if "monthly_sales" in prev else prev.get("月销量")) if prev else None
            if prev is None or (ps is not None and ps >= 0 and (prev_ps is None or ps > prev_ps)):
                ss_by_mp[(m, pa)] = rec
        if a:
            prev_lat = ss_latest_by_asin.get(a)
            if prev_lat is None or m >= str(prev_lat.get("month") or prev_lat.get("月份") or ""):
                ss_latest_by_asin[a] = rec
            t_cur = str(rec.get("title") or rec.get("商品标题") or "").strip()
            b_cur = str(rec.get("page_brand") or rec.get("品牌") or "").strip()
            meta = sibling_best_meta.setdefault(a, {"title": "", "page_brand": "", "parent_asin": ""})
            if t_cur and len(t_cur) > len(meta["title"]):
                meta["title"] = t_cur
            if b_cur and not meta["page_brand"]:
                meta["page_brand"] = b_cur
            if pa and not meta["parent_asin"]:
                meta["parent_asin"] = pa
            smeta = ss_static_meta_by_asin.setdefault(a, {})
            for sk in _STATIC_CATALOG_COLS:
                sv = rec.get(sk)
                if sv not in (None, "") and smeta.get(sk) in (None, ""):
                    smeta[sk] = sv
            raw_l = rec.get("listed_date_raw") if "listed_date_raw" in rec else rec.get("上架时间")
            dt_l, iso_l = parse_listed_date_local(raw_l)
            if dt_l is not None:
                listed_dates_12m.setdefault(a, set()).add(dt_l)
                prev_best = best_listed_12m.get(a)
                if prev_best is None or dt_l < prev_best[0]:
                    best_listed_12m[a] = (dt_l, iso_l, str(raw_l or "").strip(), m or "12m")

    excluded_set = {norm_asin(x) for x in (excluded_asins or []) if norm_asin(x)}
    scope_norm = normalize_product_scope(product_scope)
    llm_cache = read_json(relevance_cache_path, default={}) if relevance_cache_path else {}
    if not isinstance(llm_cache, dict):
        llm_cache = {}
    llm_cache_dirty = False
    sibling_excluded: dict[str, str] = {}

    all_candidate_asins = sorted(set(ver_by_asin) | {a for (_m, a) in ss_by_ma})
    for asin in all_candidate_asins:
        if asin in ver_by_asin or asin in excluded_set:
            continue
        meta = sibling_best_meta.get(asin)
        if not meta or not meta.get("title"):
            continue
        rel_action, rel_reason, rel_hard_pattern = check_relevance_detail(meta["title"], "", scope_norm)
        # 已有的相关性判定在离线回放时同样有效，硬性配件规则仍优先。
        cached = llm_cache.get(asin) or {}
        dec = str(cached.get("decision") or "").strip().lower()
        why = str(cached.get("reason") or "").strip()
        cache_hit = dec in ("keep", "exclude", "review") and not _is_retryable_llm_failure(dec, why)
        if rel_action == "exclude" and (rel_hard_pattern or (not cache_hit and llm_reviewer is None)):
            sibling_excluded[asin] = rel_reason
            continue
        if cache_hit or llm_reviewer is not None:
            if not cache_hit:
                try:
                    adv = llm_reviewer({
                        "asin": asin,
                        "page_brand": meta.get("page_brand") or "",
                        "title": meta["title"],
                        "bullets": "",
                        "rule_hint": rel_reason if rel_action in ("exclude", "review") else "",
                    }) or {}
                except Exception as exc:  # noqa: BLE001
                    adv = {"decision": "review", "reason": f"LLM异常: {type(exc).__name__}"}
                dec = str(adv.get("decision") or "review").strip().lower()
                why = str(adv.get("reason") or "").strip()
                if dec in ("keep", "exclude", "review") and not _is_retryable_llm_failure(dec, why):
                    llm_cache[asin] = {"decision": dec, "reason": why}
                    llm_cache_dirty = True
            if dec == "exclude":
                sibling_excluded[asin] = f"规则+LLM建议排除: {why}" if why else "规则+LLM相关性排除"
            elif dec == "review" and rel_action == "exclude":
                sibling_excluded[asin] = f"规则命中({rel_reason})且LLM建议复核: {why}" if why else rel_reason

    if llm_cache_dirty and relevance_cache_path is not None:
        write_json_atomic(relevance_cache_path, llm_cache)

    # 校验 1：跨 12 个月上架日不一致校验（统一取最早有效日，并检测是否跨越 360 天新老品边界）
    ref_dt: date | None = None
    if isinstance(reference_date, date) and not isinstance(reference_date, datetime):
        ref_dt = reference_date
    elif reference_date:
        ref_dt, _ = parse_listed_date_local(reference_date)
    if ref_dt is None and months:
        ref_dt = month_end_date(sorted(months)[-1])

    listed_date_conflicts: list[dict] = []
    conflicted_asins: set[str] = set()
    for a, dset in sorted(listed_dates_12m.items()):
        if len(dset) > 1:
            conflicted_asins.add(a)
            sorted_ds = sorted(dset)
            lifecycles = {classify_lifecycle(d, ref_dt)[1] for d in sorted_ds} if ref_dt else set()
            listed_date_conflicts.append({
                "asin": a,
                "candidates": [d.isoformat() for d in sorted_ds],
                "unified_date": sorted_ds[0].isoformat(),
                "crosses_lifecycle": len(lifecycles) > 1,
            })
    fallback_backfilled_asins: set[str] = set()
    fallback_excluded_future_asins: set[str] = set()

    families_by_month: dict[str, dict[str, dict]] = {}
    audit_rows: list[dict] = []
    anti_resurrect_hits = 0
    irrelevant_month_hits = 0
    irrelevant_unique_asins: set[str] = set()

    for month in months:
        m_end = month_end_date(month)
        month_families: dict[str, dict] = {}

        # 若某 ASIN 在当月没有卖家精灵记录但已被 14.3 核验，或有当前记录，逐一检查是否在该月已上架
        # 优先使用 14.3 已核验清单；若仅有当月卖家精灵记录且父ASIN在 verified 里也纳入检查
        for asin in all_candidate_asins:
            vrec = ver_by_asin.get(asin)
            ss_rec = ss_by_ma.get((month, asin))
            if vrec is None and ss_rec is None:
                continue
            hist_pa_peek = norm_asin(
                (ss_rec or {}).get("parent_asin")
                or (ss_rec or {}).get("父ASIN")
                or (vrec or {}).get("parent_asin")
                or asin
            )
            if asin in excluded_set:
                anti_resurrect_hits += 1
                audit_rows.append({
                    "month": month,
                    "parent_asin": hist_pa_peek,
                    "asin": asin,
                    "status": "excluded_in_14_3",
                    "listed_source": "",
                    "listed_raw": "",
                    "listed_date": "",
                    "timezone": tz_label,
                    "parent_source": "historical_ss" if (ss_rec and (ss_rec.get("parent_asin") or ss_rec.get("父ASIN"))) else "current_snapshot",
                    "reason": "14.3已核验排除，历史月不复活",
                })
                continue
            # 未通过 14.3 核验且不在当月父子映射内的，不盲目纳入
            if vrec is None:
                ss_pa = norm_asin(ss_rec.get("parent_asin") or ss_rec.get("父ASIN"))
                in_pcm = bool(parent_child_map and ss_pa in parent_child_map)
                # 2026-12-10(A方案): 步骤14「AI已补充」的 470 个 ASIN 是类目已验证样本,
                #   它们的平台父体常常不在我们的 parent_child_map 里(父子漂移, 例如 Voluas 的
                #   B09V2ZT74S 平台父体是 B0CMN89KM8) —— 旧规则会直接丢弃且不留审计。
                #   这里允许"样本 ASIN"兜底入族, 只补漏、不改变其它准入口径。
                in_sample = asin in step14_sample
                if not (in_pcm or in_sample):
                    continue
                if asin in sibling_excluded:
                    irrelevant_month_hits += 1
                    irrelevant_unique_asins.add(asin)
                    audit_rows.append({
                        "month": month,
                        "parent_asin": ss_pa,
                        "asin": asin,
                        "status": "excluded_irrelevant",
                        "listed_source": "",
                        "listed_raw": "",
                        "listed_date": "",
                        "timezone": tz_label,
                        "parent_source": "historical_ss",
                        "reason": sibling_excluded[asin],
                    })
                    continue
                if in_sample and not in_pcm:
                    sample_rescued_hits += 1
                    sample_rescued_asins.add(asin)

            # 历史归属父ASIN：优先当月卖家精灵历史父ASIN，其次 14.3 当前父ASIN（解决跨月换父如 B0CRYHGHP5）
            hist_pa = norm_asin((ss_rec or {}).get("parent_asin") or (ss_rec or {}).get("父ASIN"))
            if hist_pa:
                pa_source = "historical_ss"
            else:
                hist_pa = norm_asin((vrec or {}).get("parent_asin") or asin)
                pa_source = "current_snapshot"

            # 上架时间解析（本机时区）：
            # 1) 若跨 12 个月存在多个冲突上架日，统一取最早有效日消除横跳；
            # 2) 当月记录 → 12个月其他月份跨月全量补充 → 14.3 页面记录 → 外部元数据兜底（Keepa/页面 availableDate）
            listed_raw = None
            listed_src = ""
            listed_dt = None
            listed_iso = ""
            listed_backfilled = False
            raw_month = (ss_rec or {}).get("listed_date_raw") or (ss_rec or {}).get("上架时间")
            dt_m, iso_m = parse_listed_date_local(raw_month)
            if asin in conflicted_asins and asin in best_listed_12m:
                dt_b, iso_b, raw_b, src_m = best_listed_12m[asin]
                listed_dt, listed_iso = dt_b, iso_b
                listed_raw = raw_b
                listed_src = f"ss_12m_unified_earliest:{src_m}"
                listed_backfilled = dt_m != dt_b
            elif dt_m is not None:
                listed_dt, listed_iso = dt_m, iso_m
                listed_raw = raw_month
                listed_src = "ss_month"
            elif asin in best_listed_12m:
                dt_b, iso_b, raw_b, src_m = best_listed_12m[asin]
                listed_dt, listed_iso = dt_b, iso_b
                listed_raw = raw_b
                listed_src = f"ss_12m_backfill:{src_m}"
                listed_backfilled = src_m != month
            else:
                raw_v = (vrec or {}).get("listed_date_raw")
                dt_v, iso_v = parse_listed_date_local(raw_v)
                if dt_v is not None:
                    listed_dt, listed_iso = dt_v, iso_v
                    listed_raw = raw_v
                    listed_src = "step14_3"
                elif asin in fallback_listed_parsed:
                    dt_f, iso_f, raw_f = fallback_listed_parsed[asin]
                    listed_dt, listed_iso = dt_f, iso_f
                    listed_raw = raw_f
                    listed_src = "fallback_meta"
                    listed_backfilled = True
                    fallback_backfilled_asins.add(asin)
            if listed_dt is not None and listed_dt > m_end:
                if listed_src == "fallback_meta":
                    fallback_excluded_future_asins.add(asin)
                audit_rows.append({
                    "month": month,
                    "parent_asin": hist_pa,
                    "asin": asin,
                    "status": "not_yet_listed",
                    "listed_source": listed_src,
                    "listed_date_backfilled": listed_backfilled,
                    "listed_raw": str(listed_raw or ""),
                    "listed_date": listed_iso,
                    "timezone": tz_label,
                    "parent_source": pa_source,
                    "reason": f"上架日期 {listed_iso} 晚于月末 {m_end.isoformat()}",
                })
                continue

            has_asin_evidence = ss_rec is not None or (
                listed_dt is not None and vrec is not None
            )
            if not has_asin_evidence:
                audit_rows.append({
                    "month": month,
                    "parent_asin": hist_pa,
                    "asin": asin,
                    "status": "missing_month_evidence",
                    "listed_source": listed_src,
                    "listed_raw": str(listed_raw or ""),
                    "listed_date": listed_iso,
                    "timezone": tz_label,
                    "parent_source": pa_source,
                    "reason": "缺少当月历史证据且上架时间未知，不凭变体数虚构",
                })
                continue

            fam = month_families.setdefault(hist_pa, {
                "month": month,
                "parent_asin": hist_pa,
                "parent_source": pa_source,
                "parent_monthly_sales": None,
                "expected_variant_count": None,
                "member_completeness": "complete",
                "completeness_note": "",
                "children": [],
            })

            # 父体月销量与期望变体数（对齐步骤14 _unify_sales：同父ASIN取最大有效非负月销量）
            ss_pa_row = ss_rec or ss_by_mp.get((month, hist_pa)) or {}
            cand_sales_list = []
            for row_src in (ss_rec, ss_by_mp.get((month, hist_pa))):
                if not row_src:
                    continue
                sv = to_float(row_src.get("monthly_sales") if "monthly_sales" in row_src else row_src.get("月销量"))
                if sv is not None and sv >= 0:
                    cand_sales_list.append(sv)
            if cand_sales_list:
                best_ps = max(cand_sales_list)
                if fam["parent_monthly_sales"] is None or best_ps > fam["parent_monthly_sales"]:
                    fam["parent_monthly_sales"] = best_ps
            exp_vc = to_float(
                ss_pa_row.get("variant_count") if "variant_count" in ss_pa_row else ss_pa_row.get("变体数")
            )
            if fam["expected_variant_count"] is None and exp_vc is not None:
                fam["expected_variant_count"] = int(round(exp_vc))

            # 流量词数与子体销量档位（若当月没有档位但存在最近30天档位，标出 proxy_month）
            lat_rec = ss_latest_by_asin.get(asin) or {}
            traffic_cnt = to_float((ss_rec or {}).get("traffic_count") if ss_rec and "traffic_count" in ss_rec else (ss_rec or {}).get("流量词数"))
            tier_raw = ""
            tier_month = ""
            is_tier_proxy = False
            if ss_rec is not None:
                tier_raw = str(ss_rec.get("child_sales_tier") if ss_rec.get("child_sales_tier") not in (None, "") else (ss_rec.get("子体销量") or "")).strip()
                tier_month = month if tier_raw else ""
            if not tier_raw:
                proxy_raw = str(lat_rec.get("child_sales_tier") if lat_rec.get("child_sales_tier") not in (None, "") else (lat_rec.get("子体销量") or (vrec or {}).get("child_sales_tier") or "")).strip()
                if proxy_raw:
                    tier_raw = proxy_raw
                    tier_month = str(lat_rec.get("month") or lat_rec.get("月份") or "current_30d")
                    is_tier_proxy = True

            base_info = dict(vrec or {})
            for sk, sv in (ss_static_meta_by_asin.get(asin) or {}).items():
                if sv not in (None, "") and base_info.get(sk) in (None, ""):
                    base_info[sk] = sv
            if ss_rec:
                for sk, sv in ss_rec.items():
                    if sk in _SS_MANAGED_SKIP_KEYS or sv in (None, ""):
                        continue
                    base_info[sk] = sv

            ss_pa_val = norm_asin((ss_rec or {}).get("ss_parent_asin") or (ss_rec or {}).get("parent_asin") or (ss_rec or {}).get("父ASIN"))
            ss_title_val = str((ss_rec or {}).get("ss_title") or (ss_rec or {}).get("title") or (ss_rec or {}).get("商品标题") or "").strip()
            ss_price_val = to_float(
                (ss_rec or {}).get("price")
                if ss_rec and ss_rec.get("price") not in (None, "")
                else ((ss_rec or {}).get("价格($)") or (ss_rec or {}).get("价格"))
            )
            ss_rating_val = to_float((ss_rec or {}).get("rating") if ss_rec and ss_rec.get("rating") not in (None, "") else (ss_rec or {}).get("评分"))
            ss_rcnt_val = to_float((ss_rec or {}).get("评分数"))
            if ss_rcnt_val is not None and (ss_rcnt_val < 0 or ss_rcnt_val % 1 != 0):
                ss_rcnt_val = None

            base_info.update({
                "asin": asin,
                "parent_asin": hist_pa,
                "ss_parent_asin": ss_pa_val,
                "parent_source": pa_source,
                "month": month,
                "listed_source": listed_src,
                "listed_date_backfilled": listed_backfilled,
                "listed_raw": "" if listed_raw is None else str(listed_raw),
                "listed_date": listed_iso,
                "timezone": tz_label,
                "traffic_count": traffic_cnt,
                "child_sales_tier_raw": tier_raw,
                "tier_month": tier_month,
                "is_tier_cross_month_proxy": is_tier_proxy,
                "price": ss_price_val if ss_price_val is not None else to_float(base_info.get("price")),
                "title": str(ss_title_val or base_info.get("title") or "").strip(),
                "ss_title": ss_title_val,
                "brand": str((ss_rec or {}).get("page_brand") or (ss_rec or {}).get("品牌") or base_info.get("page_brand") or base_info.get("target_brand") or "").strip(),
                "delivery": str((ss_rec or {}).get("delivery") or (ss_rec or {}).get("配送方式") or "").strip(),
                "rating": ss_rating_val if (ss_rating_val is not None and 0 <= ss_rating_val <= 5) else None,
                "评分数": int(ss_rcnt_val) if ss_rcnt_val is not None else None,
                "traffic_words": str((ss_rec or {}).get("traffic_words") or (ss_rec or {}).get("流量词") or "").strip(),
            })
            fam["children"].append(base_info)
            audit_rows.append({
                "month": month,
                "parent_asin": hist_pa,
                "asin": asin,
                "status": "valid",
                "listed_source": listed_src,
                "listed_date_backfilled": listed_backfilled,
                "listed_raw": "" if listed_raw is None else str(listed_raw),
                "listed_date": listed_iso,
                "timezone": tz_label,
                "parent_source": pa_source,
                "reason": "当月有效子体",
            })

        # 2026-12-09(用户报障: 多变体父体下出现"变体ASIN=父ASIN"的行, 且价格/上架时间全空):
        #   步骤10/查竞品导出的变体列表里常把**父体自身**也算一个 ASIN, 于是它被子体化进了家族。
        #   判定规则: 只要家族声称是**多变体**(变体数>1 或已识别到多个子体), 父体就不是可售变体,
        #   其自引用行一律剔除; 真正的单变体产品(变体数=1)保留(父=子合法)。
        #   (补: B0DCN7PNHQ 变体数=3 但当时只识别到父体自身 → 旧规则因 len(kids)<=1 被漏掉。)
        for hist_pa, fam in month_families.items():
            kids = fam.get("children") or []
            pa_norm = norm_asin(hist_pa)
            exp_cnt = fam.get("expected_variant_count")
            multi_claim = (exp_cnt is not None and float(exp_cnt) > 1) or len(kids) > 1
            if not multi_claim:
                continue
            kept: list[dict] = []
            seen: set[str] = set()
            for c in kids:
                a = norm_asin(c.get("asin"))
                if not a or a in seen:
                    continue
                if a == pa_norm:
                    continue          # 父体自引用行, 不是可售变体
                seen.add(a)
                kept.append(c)
            fam["children"] = kept

        # 家庭级完整度、父级评分/评分数统一（对齐步骤14 _unify_ratings）& 父体销量状态检查
        for hist_pa, fam in month_families.items():
            children = fam["children"]
            actual_cnt = len(children)
            exp_cnt = fam["expected_variant_count"]
            if exp_cnt is not None and exp_cnt > actual_cnt:
                fam["member_completeness"] = "incomplete"
                fam["completeness_note"] = f"成员不完整/条件性估算：当月变体数={exp_cnt}，已核验子体={actual_cnt}"
            else:
                fam["member_completeness"] = "complete"
                fam["completeness_note"] = ""
            if fam["parent_monthly_sales"] is None:
                fam["sales_status"] = "missing_parent_sales"
            elif fam["parent_monthly_sales"] <= 0:
                fam["sales_status"] = "zero_parent_sales"
            else:
                fam["sales_status"] = "ok"

            valid_ratings = []
            valid_rcnts = []
            for ch in children:
                rv = to_float(ch.get("rating"))
                if rv is not None and 0 <= rv <= 5:
                    valid_ratings.append(rv)
                rcv = to_float(ch.get("评分数"))
                if rcv is not None and rcv >= 0 and rcv % 1 == 0:
                    valid_rcnts.append(int(rcv))
            max_rating = max(valid_ratings) if valid_ratings else None
            max_rcnt = max(valid_rcnts) if valid_rcnts else None
            for ch in children:
                if max_rating is not None:
                    ch["rating"] = max_rating
                if max_rcnt is not None:
                    ch["评分数"] = max_rcnt
                if fam["parent_monthly_sales"] is not None:
                    ch["monthly_sales"] = fam["parent_monthly_sales"]

        families_by_month[month] = month_families
        if log:
            m_valid_cnt = sum(len(f["children"]) for f in month_families.values())
            m_inc = sum(1 for f in month_families.values() if f["member_completeness"] == "incomplete")
            m_hist_pa = sum(1 for f in month_families.values() if f["parent_source"] == "historical_ss")
            m_future = sum(1 for a in audit_rows if a["month"] == month and a["status"] == "not_yet_listed")
            m_bf = sum(1 for f in month_families.values() for c in f["children"] if c.get("listed_date_backfilled"))
            log(
                f"月份 {month}: 父体组 {len(month_families)} (SS历史父 {m_hist_pa}, 不完整 {m_inc}), "
                f"有效子体 {m_valid_cnt} (跨月补齐日期 {m_bf}), 未上架排除 {m_future}"
            )

    if log:
        log(
            f"历史还原相关性防线: 14.3排除防复活 {anti_resurrect_hits} 次, "
            f"历史兄弟相关性剔除 {len(irrelevant_unique_asins)} 个唯一ASIN（{irrelevant_month_hits} 月次）"
        )
        if listed_date_conflicts:
            cross_cnt = sum(1 for c in listed_date_conflicts if c["crosses_lifecycle"])
            sample_txt = "；".join(
                f"{c['asin']}({'/'.join(c['candidates'])}→{c['unified_date']})"
                for c in listed_date_conflicts[:5]
            )
            log(
                f"上架日冲突校验: 共 {len(listed_date_conflicts)} 个ASIN跨月上架日不一致"
                f"（跨360天新老品边界 {cross_cnt} 个），已统一取最早有效日: {sample_txt}"
            )
        if fallback_backfilled_asins:
            log(
                f"缺失上架日兜底回填: 共回填 {len(fallback_backfilled_asins)} 个ASIN，"
                f"其中因真实上架日晚于当月末拦截排除 {len(fallback_excluded_future_asins)} 个ASIN"
            )
        if step14_sample:
            log(
                f"步骤14样本兜底: 样本 {len(step14_sample)} 个, 因平台父体不在 pcm 而兜底放行 "
                f"{len(sample_rescued_asins)} 个唯一ASIN（{sample_rescued_hits} 月次）"
            )

    doc = {
        "timezone": tz_label,
        "months": list(months),
        "families_by_month": families_by_month,
        "listed_date_conflicts": listed_date_conflicts,
        "fallback_listed_backfilled_asins": sorted(fallback_backfilled_asins),
        "fallback_excluded_future_asins": sorted(fallback_excluded_future_asins),
    }
    p_valid = out_path / "monthly_valid_variants.json"
    p_audit = out_path / "monthly_audit_status.csv"
    write_json_atomic(p_valid, doc)
    write_csv(
        p_audit,
        audit_rows,
        ["month", "parent_asin", "asin", "status", "listed_source", "listed_date_backfilled",
         "listed_raw", "listed_date", "timezone", "parent_source", "reason"],
    )

    return {
        "data": doc,
        "files": {
            "monthly_valid_variants": str(p_valid),
            "monthly_audit_status": str(p_audit),
        },
    }
