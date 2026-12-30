"""14.1–14.6 隔离子流程调度器：支持独立运行、在线适配、本地文件夹接入与断点续跑。"""
from __future__ import annotations

import csv
import logging
import os
import time
from pathlib import Path
from typing import Callable

from core.traffic_fields import parse_monthly_sales_min
from tools.brand_monthly_split.branch_control import BranchRun, reset_branch
from tools.brand_monthly_split.config import (
    OUTPUT_DIR_NAME,
    SPLIT_FILENAME,
    SUBTASK_IDS,
    SubtaskStateStore,
    TaskConfig,
    norm_asin,
    read_json,
    monthly_path,
)
from tools.brand_monthly_split.s14_1_brands import run_brand_selection
from tools.brand_monthly_split.s14_2_expand import ingest_expand_exports
from tools.brand_monthly_split.s14_3_verify import run_identity_verification
from tools.brand_monthly_split.s14_4_history import run_history_restore
from tools.brand_monthly_split.s14_5_traffic import (
    extract_parents_by_month,
    run_monthly_traffic_merge,
)
from tools.brand_monthly_split.s14_6_estimate import (
    _resolve_parent_sales_concurrency,
    run_plan_e_estimation,
)


class _MainLoggerBridge:
    """把 14.x 子任务的 [tag] 风格日志统一写入主 pipeline logger。

    主 logger 同时写 ``20_备份与监控/pipeline-progress.log`` 和控制台，
    因此 14.1–14.6 的细节会出现在前端「实时日志」里，不再另写
    ``14_品牌扩搜月度拆分/run.log``。
    """

    def __init__(self, logger: logging.Logger):
        self._logger = logger

    def info(self, tag: str, msg: str) -> None:
        self._logger.info("[%s] %s", tag, msg)

    def warn(self, tag: str, msg: str) -> None:
        self._logger.warning("[%s] %s", tag, msg)

    def error(self, tag: str, msg: str) -> None:
        self._logger.error("[%s] %s", tag, msg)

    def bound(self, tag: str):
        return lambda msg: self.info(tag, msg)


def run_step14_branch(ctx) -> Path:
    """兼容主表导出后的旧调用，只返回计划路径。实际采集由编排器在 15 确认后启动。"""
    return Path(ctx.paths.cat_root) / OUTPUT_DIR_NAME / SPLIT_FILENAME


def run_branch_step(ctx, sid: str, *, before_run=None) -> dict:
    """通过上游校验后，仅在线执行指定子任务，并使其后继失效。"""
    if sid not in SUBTASK_IDS:
        raise ValueError(f"未知扩搜子任务 {sid}")
    branch = BranchRun(ctx)
    branch.begin(sid, explicit=True, before_run=before_run)
    return run_isolated_pipeline(
        branch.cfg, only=sid, live=True, live_ctx=ctx, resume=False,
        logger=getattr(ctx, "log", None),
    )[sid]


def collect_after_review(ctx, *, reuse_completed=False, log=None) -> Path:
    """正式流程在可验证的独立运行或中断处续接；真正要执行的子任务始终重新在线采集。"""
    branch = BranchRun(ctx)
    start = SUBTASK_IDS[0]
    if branch.previous.get("pending") or reuse_completed:
        start = branch.first_incomplete()
    if log:
        done = [x for x in SUBTASK_IDS if branch._ready(x)]
        log("品牌扩搜 14.1–14.6 续跑判定: 已完成/可用=%s，将从 %s 开始" % (",".join(done) or "无", start or "全部复用"))
    if start:
        prev_status = str((branch.data.get("subtasks") or {}).get(start, {}).get("status") or "")
        same_branch_resume = bool(
            branch.previous.get("input_sha256") == branch.digest
            and prev_status in ("FAILED", "RUNNING", "INTERRUPTED")
        )
        branch.begin(start)
        result = run_isolated_pipeline(
            branch.cfg, from_subtask=start, live=True, live_ctx=ctx, resume=same_branch_resume,
            logger=getattr(ctx, "log", None),
        )
        path = Path(result["14.6"]["files"]["monthly_workbook"])
    else:
        path = monthly_path(branch.cfg.cat_root)
    branch.delivered()
    return path


def _read_fallback_listed_dates(cfg: TaskConfig, out_dir: Path) -> dict[str, str]:
    """聚合外部元数据（Keepa 缓存 availableDate、步骤14主表上架时间、步骤10详情）作为 14.4 缺失上架日兜底。"""
    from core.traffic_fields import parse_listed_date_local

    best: dict[str, tuple[object, str]] = {}

    def _put(raw_asin, raw_dt):
        a = norm_asin(raw_asin)
        if not a or raw_dt in (None, ""):
            return
        dt, iso = parse_listed_date_local(raw_dt)
        if dt is None:
            return
        prev = best.get(a)
        if prev is None or dt < prev[0]:
            best[a] = (dt, iso)

    # 1. Keepa 缓存（14_品牌扩搜月度拆分/keepa_monthly_cache.json）
    keepa_cache = read_json(out_dir / "keepa_monthly_cache.json", default={})
    if isinstance(keepa_cache, dict):
        for k, v in keepa_cache.items():
            if isinstance(v, dict):
                _put(v.get("asin") or k, v.get("availableDate") or v.get("listed_date"))

    # 2. 步骤14「AI已补充」上架时间
    p14 = Path(cfg.step14_xlsx)
    if p14.is_file():
        try:
            import openpyxl
            wb = openpyxl.load_workbook(p14, read_only=True, data_only=True)
            try:
                ws = wb["AI已补充"] if "AI已补充" in wb.sheetnames else wb[wb.sheetnames[0]]
                it = ws.iter_rows(values_only=True)
                hdr = [str(c or "").strip() for c in next(it, [])]
                if "变体ASIN" in hdr and "上架时间" in hdr:
                    ia, idt = hdr.index("变体ASIN"), hdr.index("上架时间")
                    for row in it:
                        if row and len(row) > max(ia, idt):
                            _put(row[ia], row[idt])
            finally:
                wb.close()
        except Exception:  # noqa: BLE001
            pass

    # 3. 步骤10 results.jsonl（含页面抓到的上架日期）
    res10 = Path(cfg.cat_root) / f"{cfg.cat}-results.jsonl"
    if res10.is_file():
        try:
            import json as _json
            with res10.open(encoding="utf-8-sig", errors="ignore") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = _json.loads(line)
                    except Exception:
                        continue
                    if isinstance(obj, dict):
                        _put(
                            obj.get("asin") or obj.get("变体ASIN"),
                            obj.get("availableDate") or obj.get("date_first_available") or obj.get("listed_date") or obj.get("上架时间"),
                        )
        except Exception:  # noqa: BLE001
            pass

    return {a: iso for a, (_dt, iso) in best.items()}


def _read_step14_sample_asins(cfg: TaskConfig) -> set[str]:
    """读取步骤14「AI已补充」sheet 的 变体ASIN，作为类目已验证样本（14.4 A 方案兜底用）。

    背景(2026-12-10): 部分样本 ASIN 的平台父体不在我们的 parent_child_map 里（父子漂移），
    旧准入规则会把它们静默丢弃。这份清单让 14.4 能"只补漏"地放行它们。
    """
    p = Path(cfg.step14_xlsx)
    if not p.is_file():
        return set()
    try:
        import openpyxl

        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        try:
            ws = wb["AI已补充"] if "AI已补充" in wb.sheetnames else wb[wb.sheetnames[0]]
            it = ws.iter_rows(values_only=True)
            hdr = [str(c or "").strip() for c in next(it, [])]
            if "变体ASIN" not in hdr:
                return set()
            ai = hdr.index("变体ASIN")
            out: set[str] = set()
            for r in it:
                if r and len(r) > ai:
                    a = norm_asin(r[ai])
                    if a:
                        out.add(a)
            return out
        finally:
            wb.close()
    except Exception:  # noqa: BLE001 - 读不到就退化为旧口径
        return set()


def _read_cat_site_and_min_sales(cfg: TaskConfig) -> tuple[str, float]:
    """安全读取类目 config.yaml 的 SITE 与 MONTHLY_SALES_MIN（缺失返回默认值，不影响离线测试）。"""
    cfg_path = Path(cfg.cat_root) / "config.yaml"
    if not cfg_path.is_file():
        return "", 10.0
    try:
        from core.config import Config
        c = Config.load(cfg_path)
        site = str(c.get("SITE", "") or "").strip()
        return site, parse_monthly_sales_min(c.get("MONTHLY_SALES_MIN"))
    except Exception:  # noqa: BLE001
        return "", 10.0


def _read_csv_dicts(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def run_isolated_pipeline(
    cfg: TaskConfig,
    *,
    only: str | None = None,
    from_subtask: str | None = None,
    resume: bool = True,
    retry_review: bool = False,
    expand_sources: list | None = None,
    monthly_ss_records: list[dict] | None = None,
    monthly_traffic_records: list[dict] | None = None,
    page_fetcher: Callable[[str], dict] | None = None,
    llm_reviewer: Callable[[dict], dict] | None = None,
    live: bool = False,
    live_ctx=None,
    live_expand: bool = False,
    live_verify: bool = False,
    live_history: bool = False,
    live_traffic: bool = False,
    expand_dir: str | Path | None = None,
    monthly_ss_dir: str | Path | None = None,
    monthly_traffic_dir: str | Path | None = None,
    logger: logging.Logger | None = None,
) -> dict:
    """按 14.1→14.6 执行隔离月度拆分；详细日志统一写主 logger（pipeline-progress.log）。"""
    if only and only not in SUBTASK_IDS:
        raise ValueError(f"未知子任务 {only}，可选: {SUBTASK_IDS}")
    if from_subtask and from_subtask not in SUBTASK_IDS:
        raise ValueError(f"未知起始子任务 {from_subtask}，可选: {SUBTASK_IDS}")

    out_dir = cfg.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    store = SubtaskStateStore(out_dir)
    if logger is None:
        from core.logger import setup_logger
        logger = setup_logger(str(Path(cfg.cat_root) / "20_备份与监控" / "pipeline-progress.log"))
    log_obj = _MainLoggerBridge(logger)
    fresh = live and not resume

    if only:
        todo = [only]
    elif from_subtask:
        todo = list(SUBTASK_IDS[SUBTASK_IDS.index(from_subtask):])
    else:
        todo = list(SUBTASK_IDS)

    # 正式流程沿用当前编排上下文的配置、登录态和用量账本。独立 CLI 按需创建上下文。
    active_llm_reviewer = llm_reviewer
    _llm_state = {"checked": False, "ok": False}

    def _ctx():
        nonlocal live_ctx
        if live_ctx is None:
            from tools.brand_monthly_split.live_adapters import build_live_context
            live_ctx = build_live_context(cfg.cat, cfg.cat_root)
            log_obj.info("RUNNER", f"已绑定运行上下文: CAT={cfg.cat}, dry_run={live_ctx.dry_run}")
        return live_ctx

    def _llm_ready() -> bool:
        """2026-12-09: 没配 LLM 密钥时**整体跳过** LLM 复核。

        原实现无条件构造 reviewer —— 每条候选都要等 20~30s 才失败、再降级成"人工复核",
        312 条会白跑近 2 小时, 且全部变成 review(下游 verified 为空)。这里先探一次密钥。
        """
        if _llm_state["checked"]:
            return _llm_state["ok"]
        _llm_state["checked"] = True
        key = ""
        try:
            key = str(_ctx().config.get("LLM_API_KEY", "") or "").strip()
        except Exception:  # noqa: BLE001
            key = ""
        key = key or str(os.environ.get("LLM_API_KEY", "") or "").strip()
        _llm_state["ok"] = bool(key)
        if not key:
            log_obj.info("RUNNER", "未配置 LLM_API_KEY → 文本相关性疑点进入 review_queue，不由词表直接排除")
        return _llm_state["ok"]

    def _llm_reviewer():
        nonlocal active_llm_reviewer
        if active_llm_reviewer is not None:
            return active_llm_reviewer
        if not (live or live_verify or live_history):
            return None
        if not _llm_ready():
            return None
        if active_llm_reviewer is None:
            from tools.brand_monthly_split.live_adapters import make_llm_relevance_reviewer
            scope_for_llm = dict(cfg.product_scope or {})
            if cfg.cat and not scope_for_llm.get("category"):
                scope_for_llm["category"] = cfg.cat
            if cfg.keywords and not scope_for_llm.get("达标关键词"):
                scope_for_llm["达标关键词"] = list(cfg.keywords)
            active_llm_reviewer = make_llm_relevance_reviewer(
                _ctx(), scope_for_llm, log=log_obj.bound("RUNNER")
            )
        return active_llm_reviewer

    log_obj.info(
        "RUNNER",
        f"启动 14.x 隔离子流程: CAT={cfg.cat}, 任务={todo}, 基准日={cfg.reference_date}, "
        f"核心词({cfg.keywords_source or '空'})={cfg.keywords}, 月份={len(cfg.months)}",
    )

    results: dict = {}
    params_snap = cfg.snapshot()

    for sid in todo:
        if resume and store.is_done(sid) and not only:
            log_obj.info(sid, "状态已 DONE（resume=True），跳过")
            continue

        step_log = log_obj.bound(sid)
        t0 = time.monotonic()
        log_obj.info(sid, "=== 子任务开始 ===")
        store.mark(sid, "RUNNING", params=params_snap)

        try:
            if sid == "14.1":
                res = run_brand_selection(
                    cfg.step14_xlsx,
                    out_dir,
                    reference_date=cfg.reference_date,
                    cum_threshold=cfg.brand_cum_threshold,
                    log=step_log,
                )
            elif sid == "14.2":
                srcs = expand_sources
                if srcs is None:
                    from tools.brand_monthly_split.live_adapters import (
                        load_local_expand_dir,
                        run_live_amazon_brand_expand,
                        run_live_sellersprite_expand,
                    )
                    if expand_dir:
                        srcs = load_local_expand_dir(Path(expand_dir))
                    elif (live or live_expand):
                        wl = read_json(out_dir / "brand_whitelist.json", default={}) or {}
                        brands = [b["brand"] for b in (wl.get("brands") or []) if b.get("brand")]
                        ss_srcs = run_live_sellersprite_expand(
                            _ctx(),
                            cfg.keywords,
                            brands,
                            out_dir,
                            batch_limit=cfg.ss_batch_limit,
                            fresh=fresh,
                            log=step_log,
                        )
                        web_srcs: list[dict] = []
                        if cfg.web_expand_enabled:
                            web_srcs = run_live_amazon_brand_expand(
                                _ctx(),
                                cfg.keywords,
                                brands,
                                out_dir,
                                kw_limit=cfg.web_expand_keywords_limit,
                                pages=cfg.web_expand_pages,
                                fresh=fresh,
                                log=step_log,
                            )
                        srcs = ss_srcs + web_srcs
                    else:
                        default_exp_dir = out_dir / "14_2_raw_exports"
                        srcs = load_local_expand_dir(default_exp_dir) if default_exp_dir.is_dir() else []
                res = ingest_expand_exports(srcs or [], out_dir, log=step_log)
            elif sid == "14.3":
                wl = read_json(out_dir / "brand_whitelist.json", default={}) or {}
                target_brands = [b["brand"] for b in (wl.get("brands") or []) if b.get("brand")]
                candidates = _read_csv_dicts(out_dir / "candidates_normalized.csv")

                fetcher = page_fetcher
                if fetcher is None and (live or live_verify):
                    from tools.brand_monthly_split.live_adapters import make_step10_page_fetcher
                    fetcher = make_step10_page_fetcher(
                        _ctx(), cfg.cat_root, cfg.cat, fresh=fresh or retry_review, log=step_log
                    )

                res = run_identity_verification(
                    candidates,
                    out_dir,
                    product_scope=cfg.product_scope,
                    target_brands=target_brands,
                    page_fetcher=fetcher,
                    llm_reviewer=_llm_reviewer(),
                    resume=resume,
                    retry_review=retry_review,
                    log=step_log,
                )
            elif sid == "14.4":
                verified = _read_csv_dicts(out_dir / "verified_asins.csv")
                pcm = read_json(out_dir / "parent_child_map.json", default={}) or {}

                ss_recs = monthly_ss_records
                if ss_recs is None:
                    from tools.brand_monthly_split.live_adapters import (
                        fetch_live_monthly_ss_records,
                        load_local_monthly_ss_dir,
                    )
                    if monthly_ss_dir:
                        ss_recs = load_local_monthly_ss_dir(Path(monthly_ss_dir))
                        step_log(f"从本地目录 {monthly_ss_dir} 加载历史月记录 {len(ss_recs)} 条")
                    elif (live or live_history):
                        # 2026-12-09(A/B 实验结论): 很多"父 ASIN"其实是**虚拟父体**(不单独售卖),
                        #   按父体查竞品 0 命中(B07GB8G75R 13 子体、父体查询整年 0 条); 改查其任一子体
                        #   即可带出整族与父体月销量。故输入改为"父体 ∪ 全部子变体"(实测 478 个仍只占
                        #   1 批/月, 导出次数不变; 家族覆盖 126/153 → 218/224, 且每行自带子体价格/档位)。
                        #   平台返回的其它家族行会被 14.4 的准入规则自动丢弃(父体不在 parent_child_map)。
                        asins_need: list[str] = []
                        for _pa, _info in pcm.items():
                            _p = norm_asin(_pa)
                            if _p:
                                asins_need.append(_p)
                            for _ch in (_info.get("children") or []):
                                _c = norm_asin(_ch)
                                if _c:
                                    asins_need.append(_c)
                        asins_need = list(dict.fromkeys(asins_need))
                        if not asins_need:      # 没有父子映射时退回候选项自身, 不至于空跑
                            asins_need = [norm_asin(r.get("asin")) for r in verified if norm_asin(r.get("asin"))]
                        step_log(f"14.4 按月查询输入: 父体+子体 {len(asins_need)} 个（去重）")
                        ss_recs = fetch_live_monthly_ss_records(
                            _ctx(),
                            asins_need,
                            cfg.months,
                            out_dir,
                            cat_root=Path(cfg.cat_root),
                            fresh=fresh,
                            log=step_log,
                        )
                    else:
                        default_ss_dir = out_dir / "14_4_monthly_ss"
                        ss_recs = load_local_monthly_ss_dir(default_ss_dir) if default_ss_dir.is_dir() else []

                    if not fresh:
                        from tools.brand_monthly_split.live_adapters import enrich_monthly_ss_from_raw_exports
                        ss_recs = enrich_monthly_ss_from_raw_exports(
                            ss_recs or [], out_dir / "14_4_raw_exports", log=step_log,
                        )

                excluded_rows = _read_csv_dicts(out_dir / "excluded_asins.csv")
                excluded_set = {
                    norm_asin(r.get("asin") or r.get("page_selected_asin") or r.get("input_asin"))
                    for r in excluded_rows
                    if norm_asin(r.get("asin") or r.get("page_selected_asin") or r.get("input_asin"))
                }
                res = run_history_restore(
                    verified,
                    ss_recs or [],
                    cfg.months,
                    out_dir,
                    parent_child_map=pcm,
                    excluded_asins=excluded_set,
                    product_scope=cfg.product_scope,
                    step14_sample_asins=_read_step14_sample_asins(cfg),
                    llm_reviewer=_llm_reviewer(),
                    relevance_cache_path=None if fresh else out_dir / "14_4_relevance_cache.json",
                    fallback_listed_dates=_read_fallback_listed_dates(cfg, out_dir),
                    reference_date=cfg.reference_date,
                    log=step_log,
                )
            elif sid == "14.5":
                mv = read_json(out_dir / "monthly_valid_variants.json", default={}) or {}
                traffic_recs = monthly_traffic_records
                if traffic_recs is None:
                    from tools.brand_monthly_split.live_adapters import (
                        fetch_live_monthly_traffic_records,
                        load_local_monthly_traffic_dir,
                    )
                    if monthly_traffic_dir:
                        traffic_recs = load_local_monthly_traffic_dir(Path(monthly_traffic_dir))
                        step_log(f"从本地目录 {monthly_traffic_dir} 加载流量来源记录 {len(traffic_recs)} 条")
                    elif (live or live_traffic):
                        import math
                        raw_fams = sum(len((mv.get("families_by_month") or {}).get(m) or {}) for m in cfg.months)
                        parents_by_m = extract_parents_by_month(mv, cfg.months)
                        pruned_fams = sum(len(v) for v in parents_by_m.values())
                        batch_sz = max(1, int(getattr(cfg, "ss_batch_limit", 20) or 20))
                        est_batches = sum(math.ceil(len(v) / batch_sz) for v in parents_by_m.values() if v)
                        step_log(
                            f"14.5 待查父体剪枝（仅多变体+当月销量>0）: 全量={raw_fams} 组次 → "
                            f"保留={pruned_fams} 组次，预计网页导出 {est_batches} 批（每批≤{batch_sz}）"
                        )
                        traffic_recs = fetch_live_monthly_traffic_records(
                            _ctx(),
                            parents_by_m,
                            cfg.months,
                            out_dir,
                            cat_root=Path(cfg.cat_root),
                            fresh=fresh,
                            log=step_log,
                        )
                    else:
                        default_tr_dir = out_dir / "14_5_monthly_traffic"
                        traffic_recs = load_local_monthly_traffic_dir(default_tr_dir) if default_tr_dir.is_dir() else []

                res = run_monthly_traffic_merge(
                    mv,
                    traffic_recs or [],
                    cfg.months,
                    out_dir,
                    log=step_log,
                )
            else:  # 14.6
                from tools.brand_monthly_split.live_adapters import load_step10_and_step14_enrichment

                wl = read_json(out_dir / "brand_whitelist.json", default={}) or {}
                p_with_traffic = out_dir / "monthly_valid_variants_with_traffic.json"
                mv_path = p_with_traffic if p_with_traffic.is_file() else (out_dir / "monthly_valid_variants.json")
                mv = read_json(mv_path, default={}) or {}
                if fresh:
                    config = _ctx().config
                    site = config.get("SITE") or config.market
                    min_sales = config.get("MONTHLY_SALES_MIN")
                    enrichment = None
                else:
                    site, min_sales = _read_cat_site_and_min_sales(cfg)
                    enrichment = load_step10_and_step14_enrichment(
                        Path(cfg.cat_root), cfg.cat, site=site, log=step_log
                    )
                res = run_plan_e_estimation(
                    mv,
                    cfg.months,
                    out_dir,
                    template_columns=wl.get("ai_supplement_columns") or None,
                    reference_date=cfg.reference_date,
                    source_sha256=wl.get("source_sha256") or "",
                    traffic_weight=cfg.traffic_weight,
                    tier_weight=cfg.tier_weight,
                    tier_mapping=cfg.tier_mapping,
                    enrichment=enrichment,
                    site=site,
                    provider=_ctx().mcp().call_raw if fresh else None,
                    parent_sales_concurrency=_resolve_parent_sales_concurrency() if fresh else 1,
                    min_monthly_sales=min_sales,
                    log=step_log,
                )

            store.mark(sid, "DONE", params=params_snap, outputs=res.get("files") or {},
                       duration_sec=time.monotonic() - t0)
            results[sid] = res
            log_obj.info(sid, f"=== 子任务完成 DONE (耗时 {time.monotonic() - t0:.1f}s) ===")
        except (Exception, KeyboardInterrupt, SystemExit) as exc:
            status = "FAILED" if isinstance(exc, Exception) else "INTERRUPTED"
            store.mark(sid, status, params=params_snap, error=str(exc), duration_sec=time.monotonic() - t0)
            log_obj.error(sid, f"=== 子任务失败 {status} (耗时 {time.monotonic() - t0:.1f}s): {exc} ===")
            raise

    return results
