# -*- coding: utf-8 -*-
"""S7 输出与编排：把 S1–S6 的结果落成 Excel + summary.json。"""
from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from . import stages
from .config import AnalysisConfig

Record = dict[str, Any]
HEAD_FILL = PatternFill("solid", fgColor="DDEBF7")


# --------------------------------------------------------------------------- #
# 输入
# --------------------------------------------------------------------------- #
def read_prod_workbook(path: Path, cfg: AnalysisConfig) -> list[Record]:
    """读取成品（每月一个 sheet 的宽表）→ 行记录。"""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows: list[Record] = []
    for sheet in wb.sheetnames:
        if sheet not in cfg.months:
            continue
        ws = wb[sheet]
        it = ws.iter_rows(values_only=True)
        header = [str(c or "").strip() for c in next(it, [])]
        if not header:
            continue
        idx = {k: n for n, k in enumerate(header)}
        for r in it:
            if not r or not r[idx.get("变体ASIN", 0)]:
                continue
            rows.append({
                "月份": sheet,
                "父ASIN": r[idx.get("父ASIN")] if "父ASIN" in idx else None,
                "变体ASIN": r[idx.get("变体ASIN")],
                "品牌": r[idx.get("品牌")] if "品牌" in idx else None,
                "上架时间": r[idx.get("上架时间")] if "上架时间" in idx else None,
                "月销量": r[idx.get("月销量")] if "月销量" in idx else None,
                "变体月销量": r[idx.get("变体月销量")] if "变体月销量" in idx else None,
                "大类BSR": r[idx.get("大类BSR")] if "大类BSR" in idx else None,
                "评分数": r[idx.get("评分数")] if "评分数" in idx else None,
                "评分": r[idx.get("评分")] if "评分" in idx else None,
            })
    wb.close()
    return rows


def read_keepa_cache(path: Path | None) -> Record:
    if not path or not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# 编排
# --------------------------------------------------------------------------- #
def run(prod_rows: list[Record], keepa_cache: Record, cfg: AnalysisConfig,
        overrides: Record | None = None) -> Record:
    facts_all = stages.build_fact_table(prod_rows, keepa_cache, cfg, overrides)
    facts = stages.filter_new_products(facts_all, cfg)   # S0 新品写死过滤
    new_parents, old_parents = stages.split_new_old_parents(facts_all, cfg)   # S0b 老品父体识别
    if cfg.exclude_old_parents:
        facts = [f for f in facts if f["parent"] in new_parents]              # A 口径：整父体剔除
    # B 口径：保留父体，仅保留新品变体的行（已由 S0 完成），并把"家族是否含老品"作为标注
    families = stages.merge_family_chains(facts, cfg, facts_all)

    by_parent: dict[str, list[Record]] = defaultdict(list)
    for f in facts:
        by_parent[f["parent"]].append(f)

    variants_all = defaultdict(set)
    for f in facts_all:
        variants_all[f["parent"]].add(f["asin"])
    variants_new = defaultdict(set)
    for f in facts:
        variants_new[f["parent"]].add(f["asin"])

    monthly_by_family: dict[str, Record] = {}
    continuity: dict[str, Record] = {}
    variant_rows: list[Record] = []
    contrib_rows: list[Record] = []
    contrib_summary: list[Record] = []
    results: list[Record] = []
    all_events: list[Record] = []
    trajectories: list[Record] = []

    for fam in families:
        monthly = stages.family_monthly(facts, fam, cfg)
        months = [m for m in cfg.months if m in monthly]
        if len(months) < cfg.min_months:
            continue
        if sum(monthly[m]["sales"] for m in months) <= cfg.min_total_sales:
            continue

        monthly_by_family[fam["family_id"]] = monthly
        cont = stages.continuity_timeline(facts_all, fam, cfg)
        continuity[fam["family_id"]] = cont
        cont_months = [m for m in cfg.months if m in cont]
        cont_roll = None
        cont_last = None
        cont_metrics = stages.rolling_metrics(cont, cfg) if cont else None
        cont_trend = stages.rolling_trend(cont_metrics, cfg) if cont_metrics else None
        cont_concl = None
        if cont_metrics and cont_trend:
            cont_concl = stages.classify(cont_metrics, {"merge_share": None}, "在售", cfg, cont_trend)
            cont_roll = cont_metrics["last_roll"]
            cont_last = cont_metrics["months"][-1] if cont_metrics["months"] else None
        variant_rows.extend(stages.variant_rollup(monthly, facts, fam, cfg, facts_all))
        contrib = stages.variant_contribution(fam, facts, monthly, cfg)
        contrib_rows.extend(contrib["rows"])
        contrib_summary.append(contrib["summary"])
        csum = contrib["summary"]
        growth = csum["累计变化"]
        stock_c = csum["累计存量贡献"]
        new_c = csum["累计新增贡献"]
        if growth is None or growth <= 0:
            quality = "未增长"
        else:
            share_new = (new_c / growth) if growth else 0
            if stock_c < 0 and new_c > 0:
                quality = f"存量下滑靠新增填补(新增占{share_new:.0%})"
            elif share_new >= 0.7:
                quality = f"靠新增变体(新增占{share_new:.0%})"
            elif share_new <= 0.3:
                quality = f"存量内生(新增占{share_new:.0%})"
            else:
                quality = f"混合驱动(新增占{share_new:.0%})"
        events = stages.detect_variant_events(fam, monthly, cfg)
        metrics = stages.rolling_metrics(monthly, cfg)
        impact = stages.merge_impact(monthly, events, cfg)
        onsale = stages.onsale_status(monthly, cfg)
        # MCP 覆盖层：有价格但月销 0 → 在售(0销量)，不是停售
        if not onsale.startswith("在售") and overrides:
            o = overrides.get(fam["family_id"]) or {}
            p_ = o.get("price")
            ms_ = o.get("monthlySales")
            if p_ and (ms_ in (0, 0.0)):
                onsale = "在售(0销量,MCP核对)"
        # 父体"消失"但变体在别的父体下继续卖 → 是迁移，不是停售
        if not onsale.startswith("在售"):
            last_seen = max((f["month"] for f in facts_all if f["asin"] in set(fam["variants"])),
                            key=cfg.month_index, default=None)
            if last_seen and cfg.month_index(last_seen) > cfg.month_index(months[-1]):
                later_parents = {f["parent"] for f in facts_all
                                 if f["asin"] in set(fam["variants"])
                                 and cfg.month_index(f["month"]) > cfg.month_index(months[-1])}
                if later_parents:
                    onsale = "在售(父体已迁移→" + ",".join(sorted(later_parents)[:2]) + ")"
        trend = stages.rolling_trend(metrics, cfg)
        conclusion = stages.classify(metrics, impact, onsale, cfg, trend)
        issue_code, issue_text = stages.diagnose(monthly, metrics, trend, events, cfg)

        results.append({
            "家族ID": fam["family_id"],
            "品牌": fam["brand"],
            "父ASIN个数": len(fam["chain"]),
            "父ASIN链": " → ".join(fam["chain"]),
            "变体数": len(fam["variants"]),
            "首月": months[0],
            "末月": months[-1],
            "有数据月数": len(months),
            "末月销量": monthly[months[-1]]["sales"],
            "规模档位": stages.scale_tier(metrics["last_roll"], cfg),
            "起量月": metrics["ramp_month"] or "",
            "末期roll3": metrics["last_roll"],
            "roll3斜率": metrics["slope"],
            "roll3_R2": metrics["r2"],
            "roll3首期": trend["first"],
            "roll3峰值": trend["peak"],
            "回撤幅度": trend["drawdown"],
            "连续下降期数": trend["streak_down"],
            "滚动方向": trend["direction"],
            "延续末月": cont_last,
            "延续末期roll3": cont_roll,
            "延续起量月": (cont_trend or {}).get("_ramp") or (cont_metrics or {}).get("ramp_month") or "",
            "延续回撤": (cont_trend or {}).get("drawdown"),
            "延续连续降": (cont_trend or {}).get("streak_down"),
            "延续结论": cont_concl,
            "在售状态": onsale,
            "合并累计增量": impact["merge_gain"],
            "拆分累计减量": impact["split_loss"],
            "增长中合并占比": impact["merge_share"],
            "变体事件数": len(events),
            "事件明细": "; ".join(f"{e['month']}{e['kind']}({e['n_from']}→{e['n_to']})" for e in events) or "无",
            "含老品父体": "是" if any(p in old_parents for p in fam["chain"]) else "否",
            "老品父体数": sum(1 for p in fam["chain"] if p in old_parents),
            "老品变体数": len({a for p in fam["chain"] for a in variants_all[p]}
                              - {a for p in fam["chain"] for a in variants_new[p]}),
            "数据纯度提示": ("家族含老品变体，评分数/评分/BSR 可能来自老 listing"
                          if any(p in old_parents for p in fam["chain"]) else "纯新品"),
            "累计存量贡献": round(stock_c, 0),
            "累计新增贡献": round(new_c, 0),
            "累计消失贡献": csum["累计消失贡献"],
            "增长质量": quality,
            "问题类型": issue_code,
            "诊断要点": issue_text,
            "运营标记": (op_flag := stages.operation_flag(
                impact["merge_share"], events, onsale.startswith("在售(父体已迁移"), cfg)),
            "综合结论": stages.final_verdict(cont_concl or conclusion, op_flag, cfg),
            "结论": conclusion,
        })
        all_events.extend(events)
        for m in months:
            d = monthly[m]
            trajectories.append([fam["family_id"], fam["brand"], conclusion, m,
                                 d["sales"], d["n"], d["bsr"], d["reviews"], d["rating"]])

    order = list(cfg.labels.values())
    results.sort(key=lambda x: (order.index(x["结论"]) if x["结论"] in order else 99,
                                -(x["末期roll3"] or 0)))

    # S7 大模型复核（默认关闭；开启后只写 AI 三列，不改结论）
    from . import review as review_mod

    if cfg.llm_review_enabled and not cfg.llm_review_labels:
        cfg = replace(cfg, llm_review_labels=tuple(cfg.labels.values()))
    annotations = review_mod.review_families(results, monthly_by_family, cfg)
    review_mod.annotate(results, annotations)
    return {"results": results, "events": all_events, "trajectories": trajectories,
            "monthly_by_family": monthly_by_family, "variants": variant_rows,
            "contribution_rows": contrib_rows, "contribution_summary": contrib_summary,
            "facts_rows": facts, "facts_all_rows": facts_all, "continuity": continuity,
            "parent_changes": stages.detect_parent_changes(facts, cfg),
            "facts_count": len(facts), "facts_all": len(facts_all), "old_parents": len(old_parents), "families_count": len(families)}


# --------------------------------------------------------------------------- #
# 输出
# --------------------------------------------------------------------------- #
def _style_header(ws) -> None:
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = HEAD_FILL


def write_report(bundle: Record, cfg: AnalysisConfig, out_path: Path) -> Path:
    wb = openpyxl.Workbook()

    ws = wb.active
    ws.title = "口径说明"
    rows = [
        ["阶段", "判定标准", "阈值/参数"],
        # ---------- S1 ----------
        ["S1 抽取-来源", "读成品工作簿中 sheet 名 ∈ months 的表；其它 sheet 跳过", "months=2025-11~2026-10"],
        ["S1 抽取-必需字段", "变体ASIN 非空 且 父ASIN 非空，否则整行丢弃", "月份取 sheet 名，不读行内月份"],
        ["S1 抽取-数字解析", "空串/None/非法 → 缺失；仅销量缺失兜底为 0", "BSR 取 keepa 日级月均；评分数/评分取月末"],
        ["S1 抽取-评分0", "评分=0 视为'还没有评分'→ 缺失，避免 0→4 的假变化", "—"],
        # ---------- S0 ----------
        ["S0 新品截断", "上架日 ≥ 基准月末 − 360 天（含当天）才纳入；上架日无法解析则丢弃",
         f"基准月末={cfg.reference_month}月末；截断日=2025-11-05"],
        ["S0b 老品标注", "父体下出现过'上架>截断日'的变体 → 标为老品父体；B口径只标注不剔除",
         f"exclude_old_parents={cfg.exclude_old_parents}"],
        # ---------- S2 ----------
        ["S2 家族链", "以变体ASIN 为连接键做并查集：两个父体在不同月份共用同一变体 → 同一家族",
         "家族ID=最新月份的父ASIN"],
        ["S2 聚合口径", "销量=家族当月各变体之和（同变体只计一次）；BSR/评分数/评分取'主父体'（当月变体数最多的父体）的中位数",
         "主父体切换且变体不重叠时提示 BSR 不可比"],
        # ---------- S3 ----------
        ["S3 合并/拆分", "相邻月变体数增加=合并、减少=拆分；同变体跨月换父体=换父体事件",
         f"跳升判定：销量或评论环比 ≥{cfg.jump_ratio}"],
        ["S3 合并影响", "合并累计增量 ÷ (末月−首月) ≥ 阈值 → 结论改为'增长主要来自合并'",
         f"merge_share_dominant={cfg.merge_share_dominant}"],
        # ---------- S4 ----------
        ["S4 在售校验", "基准月无数据 或 近3月销量全0 → 结论不可用；可用 MCP 复核覆盖为'在售(MCP核对)'",
         f"基准月={cfg.reference_month}"],
        # ---------- S5 ----------
        ["S5 滚动均值", f"roll3[k] = mean(销量[k-2..k])，尾随 {cfg.roll_window} 期；前 2 期为空(warm-up)",
         "不用回归斜率/R²，只看滚动序列"],
        ["S5 起量月", f"第一次出现'连续 {cfg.ramp_consecutive} 期 roll3 ≥ {cfg.tier_scaled:.0f}'的月份",
         "无满足则留空"],
        ["S5 方向-上升", f"末期 roll3 ≥ 首期 roll3 × {cfg.rise_ratio}", "—"],
        ["S5 方向-显著衰退", f"回撤(1−末期/峰值) ≥ {cfg.decline_drop:.0%} 且 连续下降 ≥ {cfg.decline_streak} 期", "—"],
        ["S5 方向-回落走弱", f"回撤 ≥ {cfg.weak_drop:.0%}（但<40%）且 连续下降 ≥ {cfg.decline_streak} 期", "—"],
        ["S5 方向-走平", "以上都不满足", "—"],
        ["S5 规模档位", "末期 roll3 分四档", f"未起量<{cfg.tier_scaled:.0f}｜已起量 {cfg.tier_scaled:.0f}-{cfg.tier_qualified-1:.0f}"
         f"｜合格 {cfg.tier_qualified:.0f}-{cfg.tier_major-1:.0f}｜主力≥{cfg.tier_major:.0f}"],
        # ---------- S6 ----------
        ["S6 结论优先级", "停售 → 增长主要来自合并 → 显著衰退 → 回落走弱 → 稳定成长 → 成长但波动 → 已起量走平 → 未起量",
         "命中即停，不再往下判"],
        ["S6 稳定成长", f"方向=上升 且 末期 roll3 ≥ {cfg.tier_scaled:.0f} 且 回撤 ≤ {1-cfg.pullback_tolerance:.0%}",
         "回撤大则降级为'成长但波动'"],
        ["S6 问题类型(归因)", "合并>拆分>未起量(峰值<门槛)>冲高回落(峰值≥门槛但末期<门槛)>口碑(评分降且样本≥10)>流量竞争/转化价格>平稳",
         "评分样本<10 不据此归因"],
        # ---------- 锚点 ----------
        ["榜单锚点(2026-12-11 MCP实测)", "新品榜(Best New Releases) 月销 P50=27 / P75=154 / P90=385；总榜(Best Sellers) P25=396 / P50=836 / P90=4152",
         "100≈新品榜P65~P70；300≈总榜P25；800≈总榜中位"],
        ["样本门槛", "家族有 ≥N 个月数据 且 累计销量>0", f"min_months={cfg.min_months}"],
        ["S8 图表范围", "变体趋势图为每个'含≥2个变体'的家族各生成一页",
         f"variant_charts_limit={cfg.variant_charts_limit}（0=全部，N=前N，-1=不生成）"],
        ["S8 变体层下钻", "家族内部逐变体（子体ASIN）看销量：首末/峰值、末月占家族比、起量月、滚动方向、新增/消失/主力标记",
         f"variant_min_months={cfg.variant_min_months}；主力占比≥{cfg.variant_major_share:.0%}"],
        ["S7 大模型复核(可选)", "规则结论 + 证据包 → 大模型只提异议，写入 AI复核/AI意见/AI建议 三列，不覆盖结论",
         f"llm_review_enabled={cfg.llm_review_enabled}；批量={cfg.llm_review_batch}"],
    ]
    for row in rows:   ws.append(row)
    _style_header(ws)

    cols = list(bundle["results"][0].keys()) if bundle["results"] else []
    ws1 = wb.create_sheet("家族评估")
    ws1.append(cols)
    for r in bundle["results"]:
        ws1.append([r[c] for c in cols])
    _style_header(ws1)
    ws1.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{ws1.max_row}"
    ws1.freeze_panes = "B2"

    ws2 = wb.create_sheet("变体事件")
    ev_cols = ["family_id", "month", "kind", "n_from", "n_to", "sales_delta",
               "sales_ratio", "reviews_delta", "jump_sales", "jump_reviews"]
    ws2.append(ev_cols)
    for e in bundle["events"]:
        ws2.append([e.get(c) for c in ev_cols])
    _style_header(ws2)
    ws2.auto_filter.ref = f"A1:J{ws2.max_row}"

    ws3 = wb.create_sheet("换父体事件")
    pc_cols = ["asin", "month_from", "month_to", "parent_from", "parent_to"]
    ws3.append(pc_cols)
    for e in bundle["parent_changes"]:
        ws3.append([e.get(c) for c in pc_cols])
    _style_header(ws3)
    ws3.auto_filter.ref = f"A1:E{ws3.max_row}"

    ws_v = wb.create_sheet("变体汇总")
    vcols = ["家族ID", "变体ASIN", "品牌", "上架时间", "是否新品", "计入家族汇总", "迁移轨迹",
             "首次出现月", "最后出现月", "有数据月数",
             "首月销量", "末月销量", "累计销量", "末月占家族比", "起量月", "滚动方向", "标记", "结论", "月度序列"]
    ws_v.append(vcols)
    for r in bundle.get("variants") or []:
        ws_v.append([r.get(c_) for c_ in vcols])
    _style_header(ws_v)
    ws_v.auto_filter.ref = f"A1:{get_column_letter(len(vcols))}{ws_v.max_row}"
    ws_v.freeze_panes = "C2"

    ws_c = wb.create_sheet("变体贡献分解")
    ccols = ["家族ID", "月份", "家族销量_上月", "家族销量_本月", "家族变化",
             "存量变体贡献", "新增变体贡献", "消失变体贡献", "校验差额"]
    ws_c.append(ccols)
    for r in bundle.get("contribution_rows") or []:
        ws_c.append([r.get(k) for k in ccols])
    _style_header(ws_c)
    ws_c.auto_filter.ref = f"A1:{get_column_letter(len(ccols))}{ws_c.max_row}"
    ws_c.freeze_panes = "C2"

    ws_cs = wb.create_sheet("变体贡献汇总")
    scol = ["家族ID", "品牌", "期数", "累计变化", "累计存量贡献", "累计新增贡献", "累计消失贡献"]
    ws_cs.append(scol)
    for r in sorted(bundle.get("contribution_summary") or [], key=lambda x: -(x.get("累计变化") or 0)):
        ws_cs.append([r.get(k) for k in scol])
    _style_header(ws_cs)
    ws_cs.auto_filter.ref = f"A1:G{ws_cs.max_row}"

    ws4 = wb.create_sheet("家族月度轨迹")
    ws4.append(["家族ID", "品牌", "结论", "月份", "月销量", "变体数", "大类BSR月均", "评分数", "评分"])
    for row in bundle["trajectories"]:
        ws4.append(row)
    _style_header(ws4)
    ws4.auto_filter.ref = f"A1:I{ws4.max_row}"

    # 全量校验（对全部家族/变体/月份，不止被点名的 ASIN）
    try:
        from . import validate as validate_mod

        checks = validate_mod.run_checks(bundle, bundle.get("facts_rows") or [],
                                         bundle.get("facts_all_rows") or [], cfg)
    except Exception as exc:  # noqa: BLE001 —— 校验失败不阻塞主流程
        checks = [{"检查项": "校验模块异常", "结果": "警告", "数量": 0,
                   "说明": f"{type(exc).__name__}: {exc}", "样例": ""}]
    ws_ck = wb.create_sheet("全量校验")
    ws_ck.append(["检查项", "结果", "数量", "说明", "样例"])
    for chk in checks:
        ws_ck.append([chk.get("检查项"), chk.get("结果"), chk.get("数量"),
                      chk.get("说明"), chk.get("样例")])
    _style_header(ws_ck)
    ws_ck.auto_filter.ref = f"A1:E{ws_ck.max_row}"
    summary = Counter(chk.get("结果") for chk in checks)
    ws_ck.append([])
    ws_ck.append(["汇总", f"通过 {summary.get('通过',0)} / 警告 {summary.get('警告',0)} / 失败 {summary.get('失败',0)}"])

    _write_variant_charts(wb, bundle, cfg)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    from datetime import datetime

    candidates = [out_path] + [
        out_path.with_name(f"{out_path.stem}_v{n}{out_path.suffix}") for n in range(2, 10)
    ] + [out_path.with_name(f"{out_path.stem}-{datetime.now():%Y%m%d-%H%M%S}{out_path.suffix}")]
    last_err: Exception | None = None
    for cand in candidates:
        try:
            wb.save(cand)
            return cand
        except PermissionError as exc:   # 被 Excel 占用 → 换下一个候选名
            last_err = exc
            continue
    raise last_err if last_err else RuntimeError("保存失败")


def _write_variant_charts(wb, bundle: Record, cfg: AnalysisConfig) -> None:
    """为末月销量最大的 N 个家族各生成一页：各变体 roll3 曲线 + 家族 roll3。"""
    from openpyxl.chart import LineChart, Reference

    limit = getattr(cfg, "variant_charts_limit", 0)
    if limit == -1:          # -1 = 显式关闭
        return
    monthly = bundle.get("monthly_by_family") or {}
    variants = bundle.get("variants") or []

    by_family: dict[str, list[Record]] = defaultdict(list)
    for v in variants:
        by_family[v["家族ID"]].append(v)

    fam_sales = {r["家族ID"]: (r["末月销量"] or 0) for r in bundle["results"]}
    candidates = sorted([f for f in by_family if len(by_family[f]) >= 2],
                        key=lambda f: -fam_sales.get(f, 0))
    picks = candidates if not limit else candidates[:limit]

    for fid in picks:
        sh = wb.create_sheet(f"图_变体_{fid}"[:31])
        fam_months = [m for m in cfg.months if m in (monthly.get(fid) or {})]
        cont_map = (bundle.get("continuity") or {}).get(fid) or {}
        months = [m for m in cfg.months if m in fam_months or m in cont_map]
        plotted = [v for v in by_family[fid] if v.get("计入家族汇总") == "是"] or by_family[fid]
        header = ["月份", "家族roll3", "延续roll3(含迁移)"] + [
            (v["变体ASIN"] + "(新品)") if v.get("是否新品") == "是" else v["变体ASIN"] for v in plotted]
        sh.append(header)

        fam_vals = [(monthly[fid][m]["sales"] if m in (monthly.get(fid) or {}) else 0) for m in months]
        w = cfg.roll_window
        fam_roll = [None] * (w - 1) + [
            round(statistics.mean(fam_vals[k - w + 1:k + 1]), 2) for k in range(w - 1, len(fam_vals))
        ]

        var_roll = {}
        for v in plotted:
            series = dict(v.get("_series") or [])
            vals = [series.get(m) or 0 for m in months]
            var_roll[v["变体ASIN"]] = [None] * (w - 1) + [
                round(statistics.mean(vals[k - w + 1:k + 1]), 2) for k in range(w - 1, len(vals))
            ]

        # 延续序列：用 family variants 在全部父体下的合计
        cont = bundle.get("continuity") or {}
        cont_vals = [((cont.get(fid) or {}).get(m) or {}).get("sales", 0) for m in months]
        cont_roll = [None] * (cfg.roll_window - 1) + [
            round(statistics.mean(cont_vals[k - cfg.roll_window + 1:k + 1]), 2)
            for k in range(cfg.roll_window - 1, len(cont_vals))
        ]
        for k, m in enumerate(months):
            sh.append([m, fam_roll[k], cont_roll[k]] + [var_roll[v["变体ASIN"]][k] for v in plotted])

        ch = LineChart()
        ch.title = f"{fid} 变体 roll3 对比"
        ch.y_axis.title = "roll3 销量"
        ch.x_axis.title = "月份"
        ch.height, ch.width = 10, 20
        # 列布局：A=月份，B=家族roll3，C..=各变体 → 最后一个变体列 = 2 + 变体数
        ch.add_data(Reference(sh, min_col=2, max_col=3 + len(plotted),
                              min_row=1, max_row=1 + len(months)), titles_from_data=True)
        ch.set_categories(Reference(sh, min_col=1, min_row=2, max_row=1 + len(months)))
        sh.add_chart(ch, "F2")


def write_summary(bundle: Record, cfg: AnalysisConfig, out_path: Path) -> Path:
    counter = Counter(r["结论"] for r in bundle["results"])
    payload = {
        "config": {k: v for k, v in cfg.__dict__.items() if k != "labels"},
        "labels": cfg.labels,
        "facts": bundle["facts_count"],
        "families": bundle["families_count"],
        "evaluated": len(bundle["results"]),
        "conclusions": dict(counter),
        "grow_clean": [r["家族ID"] for r in bundle["results"] if r["结论"] == cfg.labels["grow_clean"]],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path
