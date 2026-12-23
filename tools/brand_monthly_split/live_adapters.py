"""14.x 在线适配器与本地目录接入层（复用步骤10/12/13/MCP/LLM 基础设施，零侵入主流程）。"""
from __future__ import annotations

import json
import re
import tempfile
import time
from pathlib import Path
from typing import Callable

import openpyxl

from tools.brand_monthly_split.config import (
    norm_asin,
    now_iso,
    read_json,
    to_float,
    write_json_atomic,
)
from tools.brand_monthly_split.s14_2_expand import build_expand_batches

_MONTH_FILE_RE = re.compile(r"(20\d{2}[-_.](?:0[1-9]|1[0-2]))")


# ---------------------------------------------------------------- 上下文构造
def build_live_context(cat: str, cat_root):
    """基于类目 config.yaml（缺失回退仓根 config.yaml）构造 StepContext。"""
    from core.config import Config
    from core.paths import Paths
    from steps.base import StepContext

    root = Path(cat_root)
    cfg_path = root / "config.yaml"
    if not cfg_path.is_file():
        repo_cfg = Path(__file__).resolve().parent.parent.parent / "config.yaml"
        cfg_path = repo_cfg if repo_cfg.is_file() else cfg_path

    if cfg_path.is_file():
        cfg = Config.load(cfg_path)
        cfg.data["CAT"] = cat
        cfg.data["DATA_ROOT"] = str(root.parent)
    else:
        cfg = Config({"CAT": cat, "DATA_ROOT": str(root.parent)})
    _fill_llm_keys_from_user_env(cfg)
    paths = Paths(cfg)
    return StepContext(cfg, paths)


def _fill_llm_keys_from_user_env(cfg) -> None:
    """2026-12-09: 补读 Windows「用户环境变量」里的 LLM/VISION 密钥。

    现象: 用户把 LLM_API_KEY 设在用户级环境变量里, 但本进程(由服务/父进程启动)没有继承,
    于是 14.3 一直认为"未配置密钥"、整体跳过 LLM 复核。这里在配置缺失时从注册表
    HKCU\\Environment 兜底读取一次(只读, 不改系统环境), 让 LLM 复核自动可用。
    """
    try:
        import os
        import sys

        if sys.platform != "win32":
            return
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            for name in ("LLM_API_KEY", "VISION_API_KEY"):
                if str(cfg.get(name, "") or "").strip() or str(os.environ.get(name, "") or "").strip():
                    continue
                try:
                    val, _ = winreg.QueryValueEx(key, name)
                except OSError:
                    continue
                if str(val or "").strip():
                    cfg.set(name, str(val).strip())
    except Exception:  # noqa: BLE001 - 读不到就按"未配置"处理, 不影响主流程
        return


# ---------------------------------------------------------------- 14.3 页面抓取与 LLM 复核适配
def load_step10_local_cache(cat_root: Path, cat: str) -> dict[str, dict]:
    """读取步骤10已有 `<CAT>-results.jsonl`，缓存命中的 ASIN 无需重复抓取。"""
    p = Path(cat_root) / f"{cat}-results.jsonl"
    out: dict[str, dict] = {}
    if not p.is_file():
        return out
    for ln in p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        asin = norm_asin(obj.get("request_asin") or obj.get("asin"))
        if not asin:
            continue
        if obj.get("ok") or obj.get("status") == "skipped_page_not_found":
            out[asin] = obj
    return out


def _step10_record_to_snapshot(rec: dict, req_asin: str, *, relation_source: str) -> dict:
    status = str(rec.get("status") or "")
    if status == "skipped_page_not_found":
        return {"status_code": 404, "page_selected_asin": req_asin, "relation_source": relation_source}
    if not rec.get("ok"):
        return {
            "unavailable": True,
            "page_selected_asin": req_asin,
            "relation_source": relation_source,
            "error": str(rec.get("error") or status),
        }
    final_url = str(rec.get("final_url") or "")
    m_dp = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})", final_url, re.I)
    selected_asin = norm_asin(m_dp.group(1)) if m_dp else norm_asin(rec.get("request_asin") or req_asin)
    child_asins = [norm_asin(x) for x in (rec.get("variant_asins") or []) if norm_asin(x)]
    images = [str(x).strip() for x in (rec.get("images") or []) if str(x).strip()]
    aplus = [str(x).strip() for x in (rec.get("aplus_images") or []) if str(x).strip()]
    bullets_raw = rec.get("bullets") or []
    return {
        "status_code": 200,
        "page_selected_asin": selected_asin or req_asin,
        "parent_asin": norm_asin(rec.get("parent_asin") or selected_asin or req_asin),
        "child_asins": child_asins or [selected_asin or req_asin],
        "title": str(rec.get("title") or "").strip(),
        "bullets": bullets_raw,
        "page_brand": str(rec.get("page_brand") or rec.get("brand") or "").strip(),
        "price": rec.get("price", rec.get("价格")),
        # 对齐步骤10/14：图片链接使用 ", " 拼接、A+图片链接使用 ";" 拼接，不截断图片数
        "main_image": images[0] if images else "",
        "image_urls": ", ".join(images),
        "aplus_images": ";".join(aplus),
        "highlights": str(rec.get("highlights") or "").strip(),
        "category_path": str(rec.get("category_path") or "").strip(),
        "fetched_at": str(rec.get("fetched_at") or now_iso()),
        "relation_source": relation_source,
    }


def make_step10_page_fetcher(
    ctx,
    cat_root,
    cat: str,
    *,
    attempts: int = 2,
    fresh: bool = False,
    log: Callable[[str], None] | None = None,
) -> Callable[[str], dict]:
    """14.3 直接抓取页面，独立工具可先读步骤 10 的本地记录。

    2026-12-08(实测): 只走 HTTP 时 Amazon 一律返回"页面不可访问(status=unavailable)",
    14.3 会把这些**本来有效的** ASIN 误判成 excluded(如 PETLIBRO / HoneyGuaridan 的正品链接)。
    步骤10 主流程本来就有"无头 → 有头浏览器"兜底(`_browser_fallback`), 这里把它接到 14.3 上。
    """
    cache = {} if fresh else load_step10_local_cache(Path(cat_root), cat)
    if log and not fresh:
        log(f"已加载步骤10本地缓存 {len(cache)} 个 ASIN（未命中先走 HTTP, 被挡再走浏览器兜底）")
    step10 = None
    http = None
    stats = {"cache": 0, "http": 0, "headless": 0, "headed": 0, "failed": 0}
    http_fail_streak = 0        # 连续被挡就跳过 HTTP, 别每个 ASIN 白等 20s 重试

    def _final_snapshot(rec: dict, a: str, relation_source: str) -> dict:
        return _step10_record_to_snapshot(rec, a, relation_source=relation_source)

    def _fetch(asin: str) -> dict:
        nonlocal step10, http, http_fail_streak
        a = norm_asin(asin)
        if a in cache:
            stats["cache"] += 1
            return _step10_record_to_snapshot(cache[a], a, relation_source="step10_local_cache")
        if step10 is None:
            from steps.step10_variants import Step10Variants
            step10 = Step10Variants()
            http = ctx.http()
        snap = None
        if http_fail_streak < 3:
            rec = step10._fetch_one(ctx, http, a, attempts=attempts)
            snap = _final_snapshot(rec, a, relation_source="step10_live_http")
            if not snap.get("unavailable"):
                stats["http"] += 1
                http_fail_streak = 0
                return snap
            # 404 为终态（页面不存在）：直接返回，不计入 HTTP 熔断，也不浪费无头/有头浏览器补抓
            if snap.get("status_code") == 404:
                stats["http"] += 1
                return snap
            http_fail_streak += 1
            if http_fail_streak == 3 and log:
                log("步骤10 HTTP 连续 3 次被挡(页面不可访问), 后续直接走浏览器兜底, 不再空等 HTTP 重试")
        # HTTP 被挡 → 无头浏览器补抓 → 仍有问题再用有头(用户可盯着解决验证码)
        for headed, tag in ((False, "headless"), (True, "headed")):
            try:
                recs = step10._browser_fallback(ctx, [a], headed=headed) or []
            except Exception as exc:  # noqa: BLE001 - 兜底失败按 HTTP 结果返回, 不炸整批
                if log:
                    log(f"浏览器兜底({'有头' if headed else '无头'}) {a} 异常: {exc}")
                continue
            got = next((r for r in recs
                        if norm_asin(r.get("request_asin") or r.get("asin")) == a), None)
            if got and got.get("ok"):
                stats[tag] += 1
                if log:
                    log(f"浏览器兜底({'有头' if headed else '无头'})补抓成功: {a}")
                return _final_snapshot(got, a, relation_source=f"step10_browser_{tag}")
            if log:
                log(f"浏览器兜底({'有头' if headed else '无头'})仍不可用: {a}"
                    f"({(got or {}).get('status') or (got or {}).get('error') or 'no record'})")
        stats["failed"] += 1
        return snap or {"unavailable": True, "page_selected_asin": a,
                        "relation_source": "step10_browser_failed"}


    _fetch.stats = stats          # 便于调用方汇总命中/兜底情况
    return _fetch


def _build_step10_filter_prompt(ctx, product_scope: dict | None) -> dict:
    """将 14.3/14.4 的 product_scope 组装为与步骤 10 一致的 filter_prompt（复用 STEP10_SCOPE_RULES）。"""
    from core.catname import display_cat
    from steps._filtering import STEP10_SCOPE_RULES, enrich_prompt_with_keywords

    raw = product_scope if isinstance(product_scope, dict) else {}
    cat_raw = str(raw.get("category") or "").strip()
    if not cat_raw:
        cfg = getattr(ctx, "config", None)
        if isinstance(cfg, dict):
            cat_raw = str(cfg.get("CAT") or cfg.get("cat") or "").strip()
        elif cfg is not None:
            cat_raw = str(getattr(cfg, "cat", "") or "").strip()
    category = display_cat(cat_raw) if cat_raw else ""

    fp: dict = {
        "category": category,
        "requirement": str(raw.get("requirement") or "").strip(),
        "产品": str(raw.get("product_scope") or raw.get("产品") or "").strip(),
        "hard_exclude": list(raw.get("hard_exclude") or []),
        "related_title": list(raw.get("related_title") or []),
        "related_bullets": list(raw.get("related_bullets") or []),
        "accessories": list(raw.get("accessories") or []),
        "consumables": list(raw.get("consumables") or []),
    }
    qualify = list(raw.get("达标关键词") or raw.get("keywords") or [])
    if qualify:
        fp = enrich_prompt_with_keywords(fp, qualify) or fp
    fp["step10_scope"] = True
    fp["rules"] = list(STEP10_SCOPE_RULES)
    return fp


def make_llm_relevance_reviewer(
    ctx,
    product_scope: dict,
    *,
    log: Callable[[str], None] | None = None,
) -> Callable[[dict], dict]:
    """构造 14.3/14.4 规则+LLM 联合相关性复核器（直接复用步骤10过滤规则、提示词与解析校验）。"""
    from steps._filtering import (
        build_judgment_prompt,
        match_hard_accessory_pattern,
        parse_judgments,
    )

    llm = ctx.llm()
    filter_prompt = _build_step10_filter_prompt(ctx, product_scope)
    if log:
        log("已启用步骤10同源过滤规则+LLM语义复核（复用 STEP10_SCOPE_RULES 与 parse_judgments；身份硬规则保留护栏）")

    # 2026-12-09: LLM 熔断。实测 LLM 端偶发 SSL EOF / 限流时, 原实现每条都要重试 5-8 秒才失败,
    #   14.4 的历史兄弟有几百条 → 整步被拖成几十分钟且全是"转人工"。连续失败达阈值后直接短路,
    #   后续记录立刻返回 review(不再发请求), 保证整条流水线能跑完。
    llm_state = {"fails": 0, "tripped": False}

    def _review(record: dict) -> dict:
        title = str(record.get("title") or "").strip()
        # 前置硬规则直拦：与步骤 10 judge_batch 保持一致，100% 纯替换件/独立配件 0 Token 直接排除
        acc_label = match_hard_accessory_pattern(title)
        if acc_label:
            return {
                "decision": "exclude",
                "reason": f"前置硬规则剔除(命中通用配件/替换件句式: {acc_label})",
            }
        if llm_state["tripped"]:
            return {"decision": "review", "reason": "LLM已熔断(连续失败)，转人工复核"}

        bullets_val = record.get("bullets")
        if isinstance(bullets_val, list):
            bullets_list = [str(b).strip() for b in bullets_val if str(b).strip()]
        else:
            bullets_list = [s.strip() for s in str(bullets_val or "").split(" | ") if s.strip()]
        step10_rec = {
            "title": title,
            "bullets": bullets_list,
            "category_path": str(record.get("category_path") or "").strip(),
        }
        prompt = build_judgment_prompt(filter_prompt, [step10_rec])

        max_attempts = 3
        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                raw = llm.chat_json(prompt, temperature=0.0, max_tokens=800)
                if not isinstance(raw, dict):
                    raise ValueError("LLM返回非JSON对象")
                if "judgments" in raw:
                    parsed = parse_judgments(raw, 1, step10_records=[step10_rec])
                    if 0 not in parsed:
                        raise ValueError("LLM返回judgments缺少index=0")
                    keep, parsed_reason = parsed[0]
                    raw_items = raw.get("judgments") if isinstance(raw.get("judgments"), list) else []
                    raw_item0 = next(
                        (it for it in raw_items if isinstance(it, dict) and str(it.get("index", "")).strip() == "0"),
                        {},
                    )
                    raw_scope = str(raw_item0.get("unit_scope") or "").strip().lower()
                    if not keep:
                        decision = "exclude"
                    elif raw_scope == "uncertain" or "保留待复核" in parsed_reason:
                        decision = "review"
                    else:
                        decision = "keep"
                    llm_state["fails"] = 0
                    return {"decision": decision, "reason": parsed_reason}
                if "decision" in raw:
                    decision = str(raw.get("decision") or "").strip().lower()
                    if decision not in ("keep", "exclude", "review"):
                        raise ValueError("LLM返回无效decision")
                    llm_state["fails"] = 0
                    return {
                        "decision": decision,
                        "reason": str(raw.get("reason") or "").strip(),
                    }
                raise ValueError("LLM返回缺少judgments或decision字段")
            except Exception as exc:  # noqa: BLE001 - chat_json 内部重试后仍失败，再做有限外层重试
                last_error = exc
                if attempt < max_attempts:
                    delay = min(2 ** (attempt - 1), 4)
                    if log:
                        log(
                            f"LLM复核失败，{delay}s 后重试({attempt}/{max_attempts - 1}): "
                            f"ASIN={record.get('asin')}, {type(exc).__name__}"
                        )
                    time.sleep(delay)

        llm_state["fails"] += 1
        if llm_state["fails"] >= 5 and not llm_state["tripped"]:
            llm_state["tripped"] = True
            if log:
                log("LLM 连续 5 个 ASIN 在完成外层重试后仍失败 → 熔断；后续记录转人工复核")
        if log:
            log(
                f"LLM复核重试耗尽，转人工复核: ASIN={record.get('asin')}, "
                f"{type(last_error).__name__ if last_error else 'UnknownError'}"
            )
        return {
            "decision": "review",
            "reason": f"LLM复核重试{max_attempts}次仍失败，转人工复核: "
                      f"{type(last_error).__name__ if last_error else 'UnknownError'}",
        }

    return _review


# ---------------------------------------------------------------- 14.4 历史月份拉取与本地加载
def normalize_mcp_competitor_item(item: dict, month: str) -> dict:
    """将卖家精灵 MCP `asin_list` 返回条目映射为 14.4 标准历史月记录。"""
    def _first(*keys):
        for k in keys:
            if k in item and item[k] not in (None, ""):
                return item[k]
        return None

    return {
        "month": month,
        "asin": norm_asin(_first("asin", "ASIN")),
        "parent_asin": norm_asin(_first("parentAsin", "parent_asin", "parent")),
        "monthly_sales": to_float(_first("units", "monthlySales", "sales", "parentSales")),
        "child_sales_tier": str(_first("subUnits", "childSales", "childUnits", "boughtInPastMonth") or "").strip(),
        "variant_count": to_float(_first("variationCount", "variations", "variantCount")),
        "listed_date_raw": _first("availableDate", "listedDate", "上架时间"),
        "price": to_float(_first("price", "buyBoxPrice")),
        "traffic_count": to_float(_first("trafficKeywords", "keywordCount", "trafficCount")),
        "page_brand": str(_first("brand", "brandName") or "").strip(),
        "title": str(_first("title", "productTitle") or "").strip(),
        "delivery": str(_first("fulfillment", "delivery") or "").strip(),
        "rating": to_float(_first("rating", "stars")),
    }


def _read_excel_rows(path: Path, default_month: str = "") -> list[dict]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        out: list[dict] = []
        for ws in wb.worksheets:
            it = ws.iter_rows(values_only=True)
            head_raw = next(it, None)
            if not head_raw:
                continue
            head = [str(c or "").strip() for c in head_raw]
            ws_m = _MONTH_FILE_RE.search(ws.title)
            sheet_month = ws_m.group(1).replace("_", "-").replace(".", "-") if ws_m else default_month
            for row in it:
                rec = {head[i]: (row[i] if i < len(row) else None) for i in range(len(head)) if head[i]}
                if sheet_month and not (rec.get("month") or rec.get("月份")):
                    rec["month"] = sheet_month
                out.append(rec)
        return out
    finally:
        wb.close()


def load_local_monthly_ss_dir(monthly_dir: Path) -> list[dict]:
    """读取本地目录中按月导出的卖家精灵 Excel/JSON 文件（如 2026-08.xlsx / 2026-08.json）。"""
    d = Path(monthly_dir)
    if not d.is_dir():
        return []
    out: list[dict] = []
    for p in sorted(d.iterdir()):
        if p.name.startswith("~$") or not p.is_file():
            continue
        m_hit = _MONTH_FILE_RE.search(p.stem)
        default_m = m_hit.group(1).replace("_", "-").replace(".", "-") if m_hit else ""
        if p.suffix.lower() == ".json":
            data = read_json(p, default=[])
            rows = data.get("items") if isinstance(data, dict) else data
            if isinstance(rows, list):
                for r in rows:
                    if isinstance(r, dict):
                        rec = dict(r)
                        if default_m and not rec.get("month"):
                            rec["month"] = default_m
                        out.append(rec)
        elif p.suffix.lower() in (".xlsx", ".xlsm"):
            out.extend(_read_excel_rows(p, default_month=default_m))
    return out


# -------------------------------------------------- 14.4 历史月: 网页导出(不走 MCP 兜底)
_EXPORT_COL_MAP: dict[str, tuple[str, ...]] = {
    "asin": ("ASIN", "变体ASIN", "子ASIN"),
    "parent_asin": ("父ASIN", "父体ASIN"),
    "monthly_sales": ("月销量", "销量(父)", "销量"),
    "child_sales_tier": ("子体销量", "子体销售量"),
    "variant_count": ("变体数",),
    "listed_date_raw": ("上架时间",),
    "price": ("价格($)", "价格"),
    "traffic_count": ("自然搜索词", "流量词数"),
    "page_brand": ("品牌",),
    "title": ("商品标题", "标题"),
    "delivery": ("配送方式",),
    "rating": ("评分",),
}
_EXPORT_NUM_FIELDS = {"monthly_sales", "variant_count", "price", "traffic_count", "rating"}


def _normalize_export_row(row: dict, month: str) -> dict:
    """把卖家精灵「查竞品」导出表的一行映射成 14.4 历史月记录(与 MCP 口径同名同义)。

    2026-12-09(用户问"为什么这么多空的列"): 导出表有 66 列, 之前只映射 12 个标准字段、
    **其余原始列全被丢掉**, 而步骤14 的模板列里正好有 62 列来自这张表(主图/图片链接/类目/
    BSR/月销售额/价格($)/FBA/卖家信息/A+/广告/包装…), 于是成品里它们全空。
    现在把导出行的**其余原始列原样透传**(键名保持中文原名), 14.6 的 `item.get(列名)` 就能取到。
    """
    rec: dict = {"month": month}
    for field, keys in _EXPORT_COL_MAP.items():
        val = next((row.get(k) for k in keys if row.get(k) not in (None, "")), None)
        if field in ("asin", "parent_asin"):
            rec[field] = norm_asin(val)
        elif field in _EXPORT_NUM_FIELDS:
            rec[field] = to_float(val)
        elif field == "child_sales_tier":
            if isinstance(val, (int, float)) and float(val).is_integer():
                rec[field] = str(int(val))
            else:
                rec[field] = str(val).strip() if val is not None else ""
        else:
            rec[field] = str(val).strip() if val is not None else ""
    rec["ss_parent_asin"] = rec.get("parent_asin") or ""
    rec["ss_title"] = rec.get("title") or ""
    # 全部原始中文列原样透传（保留数值型，跳过空值和标签列），确保 14.6 可完整对齐步骤14模板列
    for k, v in (row or {}).items():
        key = str(k or "").strip()
        if not key or key == "标签" or key in rec or v in (None, ""):
            continue
        rec[key] = v if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)
    return rec


def enrich_monthly_ss_from_raw_exports(
    ss_records: list[dict],
    raw_exports_dir: Path,
    *,
    log: Callable[[str], None] | None = None,
) -> list[dict]:
    """若本地月度 JSON 缓存缺少原始卖家精灵扩展列，从 `14_4_raw_exports/*.xlsx` 自动补齐（不联网）。"""
    if not ss_records or not raw_exports_dir or not Path(raw_exports_dir).is_dir():
        return ss_records

    # 检查是否存在扩展列缺失的月份
    month_max_keys: dict[str, int] = {}
    for r in ss_records:
        m = str(r.get("month") or r.get("月份") or "").strip()
        if m:
            klen = len(r)
            if klen > month_max_keys.get(m, 0):
                month_max_keys[m] = klen

    need_months = {m for m, kl in month_max_keys.items() if kl < 25}
    if not need_months:
        return ss_records

    raw_by_ma: dict[tuple[str, str], dict] = {}
    for p in sorted(Path(raw_exports_dir).glob("*.xlsx")):
        if p.name.startswith("~$") or not p.is_file():
            continue
        m_hit = _MONTH_FILE_RE.search(p.stem)
        default_m = m_hit.group(1).replace("_", "-").replace(".", "-") if m_hit else ""
        for row in _read_excel_rows(p, default_month=default_m):
            m_val = str(row.get("month") or row.get("月份") or default_m or "").strip()
            if need_months and m_val not in need_months:
                continue
            norm_rec = _normalize_export_row(row, m_val)
            a_val = norm_rec.get("asin")
            if m_val and a_val and (m_val, a_val) not in raw_by_ma:
                raw_by_ma[(m_val, a_val)] = norm_rec

    if not raw_by_ma:
        return ss_records

    enriched_cnt = 0
    out: list[dict] = []
    for r in ss_records:
        m = str(r.get("month") or r.get("月份") or "").strip()
        a = norm_asin(r.get("asin") or r.get("ASIN") or r.get("变体ASIN"))
        raw_rec = raw_by_ma.get((m, a))
        if raw_rec:
            merged = dict(raw_rec)
            for k, v in r.items():
                if v not in (None, "") or k not in merged:
                    merged[k] = v
            out.append(merged)
            enriched_cnt += 1
        else:
            out.append(r)
    if log and enriched_cnt:
        log(f"14.4 从 14_4_raw_exports 自动补齐历史月扩展列: {enriched_cnt} 条记录")
    return out


def load_step10_and_step14_enrichment(
    cat_root: Path,
    cat: str,
    *,
    site: str = "",
    log: Callable[[str], None] | None = None,
) -> dict:
    """只读加载步骤10（父项变体明细/variant-texts/results）与步骤14（AI已补充/原始表）全量元数据，按变体/父ASIN对齐补齐。"""
    from steps.step14_traffic_split import _clean_mcp_str, _norm_images, _positive_price

    root = Path(cat_root)
    by_asin: dict[str, dict] = {}
    parent_images: dict[str, list[str]] = {}
    parent_aplus: dict[str, list[str]] = {}
    parent_brand: dict[str, str] = {}

    def _slot(asin: str) -> dict:
        return by_asin.setdefault(asin, {})

    def _split_aplus(raw) -> list[str]:
        if raw is None:
            return []
        if isinstance(raw, (list, tuple)):
            return [str(u).strip() for u in raw if str(u).strip()]
        return [u for u in (x.strip() for x in re.split(r"[;,\s]+", str(raw))) if u]

    def _set_text_prefer_longer(entry: dict, key: str, val: str) -> None:
        s = str(val or "").strip()
        if not s or s.lower() in ("nan", "none"):
            return
        cur = str(entry.get(key) or "")
        if len(s) > len(cur):
            entry[key] = s

    def _set_if_empty(entry: dict, key: str, val) -> None:
        if val in (None, ""):
            return
        if isinstance(val, str):
            s = val.strip()
            if not s or s.lower() in ("nan", "none"):
                return
            if not entry.get(key):
                entry[key] = s
        elif entry.get(key) in (None, ""):
            entry[key] = val

    # 1. 步骤10 <CAT>-父项变体明细.xlsx
    detail_xlsx = root / f"{cat}-父项变体明细.xlsx"
    det_cnt = 0
    if detail_xlsx.is_file():
        wb = openpyxl.load_workbook(detail_xlsx, read_only=True, data_only=True)
        try:
            ws = wb["变体明细"] if "变体明细" in wb.sheetnames else wb.worksheets[0]
            it = ws.iter_rows(values_only=True)
            head_raw = next(it, None)
            if head_raw:
                head = [str(c or "").strip() for c in head_raw]
                hidx = {h: i for i, h in enumerate(head) if h}
                for row in it:
                    def _dget(name: str):
                        i = hidx.get(name)
                        return row[i] if (i is not None and i < len(row)) else None

                    va = norm_asin(_dget("变体ASIN") or _dget("ASIN"))
                    if not va:
                        continue
                    pa = norm_asin(_dget("父ASIN"))
                    slot = _slot(va)
                    det_cnt += 1
                    _set_text_prefer_longer(slot, "title", _dget("标题"))
                    _set_text_prefer_longer(slot, "bullets", _dget("五点描述"))
                    _set_if_empty(slot, "source_asin", norm_asin(_dget("来源ASIN")) or va)
                    _set_if_empty(slot, "text_source", _dget("文本来源"))
                    _set_if_empty(slot, "highlights", _dget("亮点"))
                    imgs = _norm_images(_dget("图片链接"))
                    if imgs and len(imgs) > len(slot.get("images") or []):
                        slot["images"] = imgs
                    aplus = _split_aplus(_dget("A+图片链接"))
                    if aplus and len(aplus) > len(slot.get("aplus_images") or []):
                        slot["aplus_images"] = aplus
                    if pa:
                        if imgs and len(imgs) > len(parent_images.get(pa) or []):
                            parent_images[pa] = imgs
                        if aplus and len(aplus) > len(parent_aplus.get(pa) or []):
                            parent_aplus[pa] = aplus
        finally:
            wb.close()

    # 2. 步骤10 JSONL (<CAT>-variant-texts.jsonl, <CAT>-results.jsonl)
    res_cnt = 0
    for jname in (f"{cat}-variant-texts.jsonl", f"{cat}-results.jsonl"):
        jpath = root / jname
        if not jpath.is_file():
            continue
        with jpath.open("r", encoding="utf-8-sig", errors="replace") as fh:
            for ln in fh:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    rec = json.loads(ln)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                res_cnt += 1
                req = norm_asin(rec.get("request_asin") or rec.get("asin"))
                pa = norm_asin(rec.get("parent_asin"))
                imgs = _norm_images(rec.get("images"))
                aplus = _split_aplus(rec.get("aplus_images"))
                title = str(rec.get("title") or "").strip()
                b_raw = rec.get("bullets") or []
                bullets = " | ".join(str(x).strip() for x in b_raw if str(x).strip()) if isinstance(b_raw, list) else str(b_raw).strip()
                brand = _clean_mcp_str(rec.get("brand") or rec.get("page_brand") or rec.get("品牌"))
                highlights = str(rec.get("highlights") or "").strip()
                cat_path = str(rec.get("category_path") or "").strip()

                if pa:
                    if imgs and len(imgs) > len(parent_images.get(pa) or []):
                        parent_images[pa] = imgs
                    if aplus and len(aplus) > len(parent_aplus.get(pa) or []):
                        parent_aplus[pa] = aplus
                    if brand and pa not in parent_brand:
                        parent_brand[pa] = brand

                targets = []
                if req:
                    targets.append(req)
                if pa and pa not in targets:
                    targets.append(pa)

                # price 支持按 variant_asin 映射 dict 或单值
                raw_price = rec.get("price", rec.get("价格"))
                if isinstance(raw_price, dict):
                    for va in (rec.get("variant_asins") or []):
                        van = norm_asin(va)
                        if not van:
                            continue
                        pv = _positive_price(raw_price.get(str(va)) or raw_price.get(van), site)
                        if pv is not None:
                            _set_if_empty(_slot(van), "price", pv)
                else:
                    pv = _positive_price(raw_price, site)
                    if pv is not None and req:
                        _set_if_empty(_slot(req), "price", pv)

                for ta in targets:
                    slot = _slot(ta)
                    if ta == req:
                        _set_text_prefer_longer(slot, "title", title)
                        _set_text_prefer_longer(slot, "bullets", bullets)
                        _set_if_empty(slot, "source_asin", req)
                        if bullets:
                            _set_if_empty(slot, "text_source", "自有")
                        _set_if_empty(slot, "highlights", highlights)
                        _set_if_empty(slot, "category_path", cat_path)
                    if imgs and len(imgs) > len(slot.get("images") or []):
                        slot["images"] = imgs
                    if aplus and len(aplus) > len(slot.get("aplus_images") or []):
                        slot["aplus_images"] = aplus
                    if brand:
                        _set_if_empty(slot, "brand", brand)

                for va in (rec.get("variant_asins") or []):
                    van = norm_asin(va)
                    if not van:
                        continue
                    slot = _slot(van)
                    if brand:
                        _set_if_empty(slot, "brand", brand)

    # 3. 步骤14 流量拆分/流量拆分数据-需人工补充.xlsx (AI已补充 → 原始表)
    step14_xlsx = root / "14_流量拆分" / "流量拆分数据-需人工补充.xlsx"
    s14_cnt = 0
    if step14_xlsx.is_file():
        wb = openpyxl.load_workbook(step14_xlsx, read_only=True, data_only=True)
        try:
            for sname in ("AI已补充", "原始表"):
                if sname not in wb.sheetnames:
                    continue
                ws = wb[sname]
                it = ws.iter_rows(values_only=True)
                head_raw = next(it, None)
                if not head_raw:
                    continue
                head = [str(c or "").strip() for c in head_raw]
                hidx = {h: i for i, h in enumerate(head) if h}
                price_cols = [
                    c for c in head
                    if re.match(r"^(?:价格|price)(?:\([^)]*\))?$", c, re.I)
                ]
                for row in it:
                    def _sget(name: str):
                        i = hidx.get(name)
                        return row[i] if (i is not None and i < len(row)) else None

                    va = norm_asin(_sget("变体ASIN") or _sget("ASIN"))
                    if not va:
                        continue
                    pa = norm_asin(_sget("父ASIN"))
                    slot = _slot(va)
                    if sname == "AI已补充":
                        s14_cnt += 1
                    _set_text_prefer_longer(slot, "title", _sget("标题") or _sget("商品标题"))
                    _set_text_prefer_longer(slot, "bullets", _sget("五点描述"))
                    _set_if_empty(slot, "source_asin", norm_asin(_sget("来源ASIN")))
                    _set_if_empty(slot, "text_source", _sget("文本来源"))
                    _set_if_empty(slot, "brand", _clean_mcp_str(_sget("品牌")))
                    _set_if_empty(slot, "buybox_seller", _clean_mcp_str(_sget("BuyBox卖家")))
                    _set_if_empty(slot, "seller_nation", _clean_mcp_str(_sget("卖家所属地")))
                    _set_if_empty(slot, "delivery", _clean_mcp_str(_sget("配送方式")))
                    _set_if_empty(slot, "listed_date", _sget("上架时间"))
                    _set_if_empty(slot, "sku", _sget("SKU"))
                    _set_if_empty(slot, "detail_params", _sget("详细参数"))
                    _set_if_empty(slot, "highlights", _sget("亮点"))
                    for pc in price_cols:
                        pv = _positive_price(_sget(pc), site)
                        if pv is not None:
                            _set_if_empty(slot, "price", pv)
                            break
                    imgs = _norm_images(_sget("图片链接") or _sget("主图"))
                    if imgs and len(imgs) > len(slot.get("images") or []):
                        slot["images"] = imgs
                    aplus = _split_aplus(_sget("A+图片链接"))
                    if aplus and len(aplus) > len(slot.get("aplus_images") or []):
                        slot["aplus_images"] = aplus
                    if pa:
                        if imgs and len(imgs) > len(parent_images.get(pa) or []):
                            parent_images[pa] = imgs
                        if aplus and len(aplus) > len(parent_aplus.get(pa) or []):
                            parent_aplus[pa] = aplus
                        br = _clean_mcp_str(_sget("品牌"))
                        if br and pa not in parent_brand:
                            parent_brand[pa] = br
        finally:
            wb.close()

    if log:
        log(
            f"14.6 加载步骤10/14全量补齐索引: 明细={det_cnt}行, JSONL={res_cnt}条, "
            f"步骤14={s14_cnt}行 → 唯一ASIN={len(by_asin)}, 父体图集={len(parent_images)}"
        )
    return {
        "by_asin": by_asin,
        "parent_images": parent_images,
        "parent_aplus": parent_aplus,
        "parent_brand": parent_brand,
    }


def _download_folder(folder: Path, fresh: bool) -> Path:
    """步骤 11/13 按下载目录识别断点。每次正式采集使用空目录，保留以往下载。"""
    folder = folder.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="run-", dir=folder)) if fresh else folder


def _find_task_xlsx(export_dir: Path, task_name: str) -> Path | None:
    """按导出任务名找到解压出来的 xlsx(文件名可能被清洗过)。"""
    cands = [export_dir / f"{task_name}.xlsx"]
    try:
        from steps.step13_competitor_download import Step13CompetitorDownload
        cands.append(export_dir / f"{Step13CompetitorDownload()._safe_filename(task_name)}.xlsx")
    except Exception:  # noqa: BLE001
        pass
    for p in cands:
        if p.is_file() and p.stat().st_size > 0:
            return p
    hits = [p for p in export_dir.glob("*.xlsx") if task_name in p.stem]
    return hits[0] if hits else None


def _open_ss_browser(ctx, acct: dict, downloads_path: Path):
    """按步骤12规则为指定主/备账号构造浏览器上下文（备用账号独立 Profile 与有头登录）。"""
    import os
    backup = acct.get("kind") != "main"
    shared_profile = bool(str(os.environ.get("PIPELINE_WORKBENCH_USER") or "").strip())
    kwargs: dict = {"downloads_path": str(downloads_path)}
    if backup and not shared_profile and hasattr(ctx, "paths") and hasattr(ctx.paths, "profile_ss_backup"):
        kwargs["profile_dir"] = ctx.paths.profile_ss_backup(acct["index"])
        kwargs["use_cdp"] = False
    return ctx.browser("sellersprite", **kwargs)


def _download_and_extract_with_retry(
    ctx,
    step13,
    browser,
    page,
    export_dir: Path,
    tasks: list[dict],
    *,
    label: str,
    log: Callable[[str], None] | None = None,
) -> None:
    """下载刚提交的导出任务并解压（3次重试 + 20s 间隔，任务已创建不重复扣配额）。"""
    from datetime import datetime
    earliest = min(datetime.fromisoformat(t["submitted_at"]) for t in tasks)
    latest = max(datetime.fromisoformat(t["submitted_at"]) for t in tasks)
    last_err: Exception | None = None
    for attempt in range(1, 4):
        try:
            step13._download_real(ctx, browser, page, str(export_dir), tasks, earliest, latest)
            last_err = None
            break
        except Exception as exc:  # noqa: BLE001 - 下载失败可重试
            last_err = exc
            if attempt >= 3:
                break
            if log:
                log(f"{label} 下载第 {attempt}/3 次失败, 20s 后重试: {exc}")
            time.sleep(20)
    if last_err is not None:
        raise last_err
    step13._extract_zips(ctx, str(export_dir))


def _browser_month_exports(ctx, need_by_month: dict[str, list[str]], out_dir,
                           *, log: Callable[[str], None] | None = None,
                           batch_size: int | None = None, fresh: bool = False,
                           on_month_done: Callable[[str, list[dict], list[str]], None] | None = None) -> dict[str, list[dict]]:
    """网页导出: 用「查竞品」按 ASIN 批量导出各月（对齐步骤12 每批上限1000 + 主/备多账号切换）。"""
    from datetime import datetime
    from core.errors import StepFailedError
    from steps._ss_accounts import QuotaExhausted, account_plan, login_as_account, wait_until_window
    from steps.step12_competitor_submit import Step12CompetitorSubmit
    from steps.step13_competitor_download import Step13CompetitorDownload

    if batch_size is None:
        raw_bs = ctx.config.get("BATCH_VARIANT", 1000) if hasattr(ctx, "config") else 1000
        try:
            batch_size = int(raw_bs or 1000)
        except (TypeError, ValueError):
            batch_size = 1000
    batch_size = max(1, min(int(batch_size), 1000))

    export_dir = _download_folder(Path(out_dir) / "14_4_raw_exports", fresh)
    step12 = Step12CompetitorSubmit()
    step13 = Step13CompetitorDownload()
    site = str(ctx.config.get("SITE", "美国") or "美国")
    accounts = account_plan(ctx.config)
    if not accounts:
        raise RuntimeError("缺少卖家精灵账号配置, 无法网页导出历史月")
    orig_month = ctx.config.get("COMPETITOR_MONTH")
    orig_keep = ctx.config.get("SS_KEEP_SHOW_ALL_VARIANTS")
    out: dict[str, list[dict]] = {}
    pending_months: list[tuple[str, list[str]]] = [
        (m, list(asins)) for m, asins in need_by_month.items() if asins
    ]
    errors: list[str] = []
    try:
        # 2026-12-08(用户定调): 14.4 要拿到**当月的全部变体 ASIN** 各一行,
        #   所以这里必须勾着"展示所有变体"(与 14.2 只导畅销变体的口径相反)。
        ctx.config.set("SS_KEEP_SHOW_ALL_VARIANTS", "true")
        for acct in accounts:
            if not pending_months:
                break
            if acct.get("kind") != "main":
                wait_until_window(ctx, lambda msg: log(msg) if log else None)
            with _open_ss_browser(ctx, acct, export_dir) as b:
                page = b.new_page()
                b.set_download_dir(page, str(export_dir))
                page = login_as_account(b, page, acct) or page
                b.set_download_dir(page, str(export_dir))

                first = True
                next_pending: list[tuple[str, list[str]]] = []
                quota_hit = False

                for month, asins in pending_months:
                    if quota_hit:
                        next_pending.append((month, asins))
                        continue
                    ctx.config.set("COMPETITOR_MONTH", month)
                    month_tasks: list[dict] = []
                    remaining_chunks: list[str] = []
                    month_failed = False
                    for bi, start in enumerate(range(0, len(asins), batch_size), 1):
                        chunk = asins[start:start + batch_size]
                        if quota_hit:
                            remaining_chunks.extend(chunk)
                            continue
                        try:
                            task = step12._submit_group_real(
                                ctx, b, page, site, chunk, is_first_group=first
                            )
                            first = False
                            month_tasks.append({
                                "group": f"{month}-{bi}",
                                "task_name": task,
                                "submitted_at": datetime.now().isoformat(timespec="seconds"),
                                "month": month,
                                "asins": list(chunk),
                            })
                            if log:
                                log(f"网页导出已提交 {month} 批次 {bi}（{len(chunk)} ASIN）→ {task}")
                        except QuotaExhausted as exc:
                            quota_hit = True
                            remaining_chunks.extend(chunk)
                            acct_lbl = acct.get("note") or acct.get("account") or "账号"
                            if log:
                                log(f"历史月 {month} 批次 {bi}: [{acct_lbl}] 配额耗尽({exc}) → 切换下一账号")
                        except Exception as exc:  # noqa: BLE001 - 记录失败月份，全部月份尝试完后统一抛错不静默丢数
                            if "[MONTH_FALLBACK_CONFIRM]" in str(exc):
                                raise
                            month_failed = True
                            msg = f"{month}: 网页提交失败({type(exc).__name__}: {exc})"
                            errors.append(msg)
                            if log:
                                log(f"历史月 {msg}，跳过该月剩余批次")
                            break

                    completed_asins: list[str] = []
                    if month_tasks:
                        try:
                            _download_and_extract_with_retry(
                                ctx, step13, b, page, export_dir, month_tasks,
                                label=f"历史月 {month}", log=log,
                            )
                            for t in month_tasks:
                                xlsx = _find_task_xlsx(export_dir, t["task_name"])
                                if xlsx is None:
                                    month_failed = True
                                    msg = f"{month}: 未找到任务 {t['task_name']} 的导出文件"
                                    errors.append(msg)
                                    if log:
                                        log(msg)
                                    continue
                                seen = {r.get("asin") for r in out.get(month, [])}
                                added = 0
                                for row in _read_excel_rows(xlsx, default_month=month):
                                    rec = _normalize_export_row(row, month)
                                    if rec.get("asin") and rec["asin"] not in seen:
                                        seen.add(rec["asin"])
                                        out.setdefault(month, []).append(rec)
                                        added += 1
                                completed_asins.extend(t.get("asins") or [])
                                if log:
                                    log(f"历史月 {month} 网页导出解析新增 {added} 条(该月累计 {len(out.get(month, []))} 条)")
                        except Exception as exc:  # noqa: BLE001 - 记录失败月份，避免静默缺数据
                            month_failed = True
                            msg = f"{month}: 下载/解析失败({type(exc).__name__}: {exc})"
                            errors.append(msg)
                            if log:
                                log(f"历史月 {msg}")

                    if completed_asins and on_month_done is not None:
                        on_month_done(month, list(out.get(month, [])), completed_asins)
                    if quota_hit and remaining_chunks:
                        next_pending.append((month, remaining_chunks))

                pending_months = next_pending
        if pending_months:
            left_months = ", ".join(m for m, _ in pending_months)
            raise QuotaExhausted(
                f"14.4 所有已配置卖家精灵账号导出配额已耗尽，仍有 {len(pending_months)} 个月份未完成: {left_months}"
            )
        if errors:
            raise StepFailedError(
                "14.4 网页导出存在失败月份（为防静默缺数据已中止，可修复后断点续跑）: " + "；".join(errors[:5])
            )
    finally:
        ctx.config.set("COMPETITOR_MONTH", orig_month)
        ctx.config.set("SS_KEEP_SHOW_ALL_VARIANTS", orig_keep)
    return out


def fetch_live_monthly_ss_records(
    ctx,
    asins: list[str],
    months: list[str],
    out_dir,
    *,
    cat_root: Path | None = None,
    log: Callable[[str], None] | None = None,
    browser_first: bool = True,
    fresh: bool = False,
) -> list[dict]:
    """按月拉取历史竞品记录。正式采集跳过本地缓存和步骤 13 的同月合并表。

    仅使用卖家精灵网页「查竞品」按 ASIN 批量导出（已移除 MCP 兜底，避免未上架 ASIN 触发大量无效 MCP 查询）。
    """
    cache_dir = Path(out_dir) / "14_4_monthly_ss"
    cache_dir.mkdir(parents=True, exist_ok=True)
    clean_asins = list(dict.fromkeys(norm_asin(a) for a in asins if norm_asin(a)))
    if not clean_asins:
        return []

    # 步骤13 已经下载过同月竞品全量合并表就复用
    step13_month = str(ctx.config.get("COMPETITOR_MONTH", "") or "").strip()
    step13_map: dict[str, dict] = {}
    if not fresh and cat_root and step13_month in months:
        merged_13 = Path(cat_root) / "13_查竞品下载" / "合并-13_查竞品下载.xlsx"
        if merged_13.is_file():
            for row in _read_excel_rows(merged_13, default_month=step13_month):
                a = norm_asin(row.get("ASIN") or row.get("变体ASIN"))
                if a:
                    step13_map[a] = row
            if log:
                log(f"复用步骤13已下载月份 {step13_month} 数据 {len(step13_map)} 条")

    # 阶段1: 缓存 + 步骤13 → 算出每个月还缺哪些 ASIN（对齐 14.5：记录已查 ASIN，新增 ASIN 自动补导）
    per_month: dict[str, list[dict]] = {}
    need: dict[str, list[str]] = {}
    queried_by_month: dict[str, set[str]] = {}
    for mi, month in enumerate(months, 1):
        m_cache = cache_dir / f"{month}.json"
        q_cache = cache_dir / f"{month}.queried.json"
        cached = None if fresh else read_json(m_cache, default=None)
        q_meta = None if fresh else read_json(q_cache, default=None)
        has_queried = isinstance(q_meta, dict) and isinstance(q_meta.get("queried_asins"), list) and bool(q_meta["queried_asins"])
        if isinstance(cached, list) and (cached or has_queried):
            if has_queried:
                q_set = {norm_asin(a) for a in q_meta["queried_asins"] if norm_asin(a)}
            else:
                q_set = {norm_asin(r.get("asin")) for r in cached if isinstance(r, dict) and norm_asin(r.get("asin"))}
            queried_by_month[month] = set(q_set)
            missing = [a for a in clean_asins if a not in q_set]
            per_month[month] = list(cached)
            need[month] = missing
            if log:
                if not missing:
                    log(f"历史月 {month} ({mi}/{len(months)}): 命中本地缓存 {len(cached)} 条")
                else:
                    log(f"历史月 {month} ({mi}/{len(months)}): 命中缓存 {len(cached)} 条，新增 {len(missing)} 个 ASIN 待补导")
            continue
        rows: list[dict] = []
        remaining: list[str] = []
        if month == step13_month and step13_map:
            for a in clean_asins:
                if a in step13_map:
                    rec = dict(step13_map[a])
                    rec["month"] = month
                    rows.append(rec)
                else:
                    remaining.append(a)
        else:
            remaining = list(clean_asins)
        per_month[month] = rows
        need[month] = remaining
        queried_by_month[month] = {norm_asin(r.get("asin")) for r in rows if norm_asin(r.get("asin"))}

    # 阶段2: 网页导出(一次会话跑完所有缺数据的月份；每完成1批/1个月立即落盘已查 ASIN 与数据，防中途失败丢进度)
    def _persist_month(month: str, recs: list[dict], queried_chunk: list[str]) -> None:
        existing_asins = {norm_asin(r.get("asin")) for r in per_month.get(month, []) if norm_asin(r.get("asin"))}
        for r in recs:
            a = norm_asin(r.get("asin"))
            if a and a not in existing_asins:
                existing_asins.add(a)
                per_month.setdefault(month, []).append(r)
        write_json_atomic(cache_dir / f"{month}.json", per_month.setdefault(month, []))
        chunk_clean = {norm_asin(a) for a in queried_chunk if norm_asin(a)}
        merged_q = sorted(queried_by_month.get(month, set()) | chunk_clean)
        queried_by_month[month] = set(merged_q)
        write_json_atomic(cache_dir / f"{month}.queried.json", {"month": month, "queried_asins": merged_q})

    pending_months = {m: v for m, v in need.items() if v}
    if browser_first and pending_months and not getattr(ctx, "dry_run", False):
        got = _browser_month_exports(
            ctx, pending_months, out_dir, log=log, fresh=fresh, on_month_done=_persist_month
        )
        for month, recs in got.items():
            if not recs:
                continue
            existing_asins = {norm_asin(r.get("asin")) for r in per_month.get(month, []) if norm_asin(r.get("asin"))}
            for r in recs:
                a = norm_asin(r.get("asin"))
                if a and a not in existing_asins:
                    existing_asins.add(a)
                    per_month.setdefault(month, []).append(r)
            done = {norm_asin(r.get("asin")) for r in recs if norm_asin(r.get("asin"))}
            need[month] = [a for a in need.get(month, []) if a not in done]

    # 阶段3: 落盘汇总（网页未返回的 ASIN 多为当月尚未上架/无记录，不再调 MCP 兜底）
    all_records: list[dict] = []
    for mi, month in enumerate(months, 1):
        rows = per_month.setdefault(month, [])
        left = need.get(month) or []
        if left and log:
            log(f"历史月 {month} ({mi}/{len(months)}): 网页导出汇总 {len(rows)} 条（其余 {len(left)} 个 ASIN 当月无记录，已跳过）")
        write_json_atomic(cache_dir / f"{month}.json", rows)
        if not getattr(ctx, "dry_run", False):
            merged_queried = sorted(queried_by_month.get(month, set()) | set(clean_asins))
            write_json_atomic(cache_dir / f"{month}.queried.json", {"month": month, "queried_asins": merged_queried})
        all_records.extend(rows)
        if log and month not in need:
            log(f"历史月 {month} ({mi}/{len(months)}): 汇总 {len(rows)} 条")

    return all_records


# -------------------------------------------------- 14.5 按月查流量来源(本地加载 + 复用Step11)
_TRAFFIC_EXPORT_COL_MAP: dict[str, tuple[str, ...]] = {
    "asin": ("变体ASIN", "子ASIN", "ASIN", "asin", "variant_asin"),
    "parent_asin": ("父ASIN", "父体ASIN", "parent_asin"),
    "traffic_count": ("全部流量词", "流量词数", "流量关键词数", "关键词数", "词数", "traffic_count"),
    "traffic_words": ("流量词", "流量关键词", "关键词", "traffic_words"),
}


def normalize_traffic_export_row(row: dict, month: str) -> dict:
    """将卖家精灵「查流量来源」导出表行映射为 14.5 标准流量记录。"""
    def _first(keys: tuple[str, ...]):
        for k in keys:
            if k in row and row[k] not in (None, ""):
                return row[k]
        return None

    m_val = str(row.get("month") or row.get("月份") or month or "").strip()
    asin_val = norm_asin(_first(_TRAFFIC_EXPORT_COL_MAP["asin"]))
    pa_val = norm_asin(_first(_TRAFFIC_EXPORT_COL_MAP["parent_asin"]))
    cnt_val = to_float(_first(_TRAFFIC_EXPORT_COL_MAP["traffic_count"]))
    words_raw = _first(_TRAFFIC_EXPORT_COL_MAP["traffic_words"])
    words_val = str(words_raw).strip() if words_raw is not None else ""
    return {
        "month": m_val,
        "asin": asin_val,
        "parent_asin": pa_val,
        "traffic_count": cnt_val,
        "traffic_words": words_val,
    }


def _dedup_traffic_rows(rows: list[dict]) -> list[dict]:
    """按 (month, asin) 去重，保留 traffic_count 更大的记录（对齐步骤14降序去重口径）。"""
    best: dict[tuple[str, str], dict] = {}
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        m = str(raw.get("month") or "").strip()
        a = norm_asin(raw.get("asin"))
        if not m or not a:
            continue
        cnt = to_float(raw.get("traffic_count"))
        words = str(raw.get("traffic_words") or "").strip()
        pa = norm_asin(raw.get("parent_asin"))
        rec = {
            "month": m,
            "asin": a,
            "parent_asin": pa,
            "traffic_count": cnt,
            "traffic_words": words,
        }
        key = (m, a)
        prev = best.get(key)
        if prev is None:
            best[key] = rec
            continue
        prev_cnt = prev.get("traffic_count")
        take_new = (
            (cnt is not None and (prev_cnt is None or cnt > prev_cnt))
            or (cnt == prev_cnt and words and not prev.get("traffic_words"))
        )
        if take_new:
            best[key] = {
                "month": m,
                "asin": a,
                "parent_asin": pa or prev.get("parent_asin") or "",
                "traffic_count": cnt,
                "traffic_words": words or prev.get("traffic_words") or "",
            }
        else:
            if words and not prev.get("traffic_words"):
                prev["traffic_words"] = words
            if pa and not prev.get("parent_asin"):
                prev["parent_asin"] = pa
    return list(best.values())


def load_local_monthly_traffic_dir(traffic_dir: Path) -> list[dict]:
    """读取本地目录中按月导出的流量来源文件（<YYYY-MM>.json / <YYYY-MM>.xlsx / <YYYY-MM>/合并-*.xlsx）。"""
    d = Path(traffic_dir)
    if not d.is_dir():
        return []
    out: list[dict] = []
    for p in sorted(d.iterdir()):
        if p.name.startswith("~$"):
            continue
        if p.is_file():
            m_hit = _MONTH_FILE_RE.search(p.stem)
            default_m = m_hit.group(1).replace("_", "-").replace(".", "-") if m_hit else ""
            if p.suffix.lower() == ".json":
                data = read_json(p, default=[])
                rows = data.get("items") if isinstance(data, dict) else data
                if isinstance(rows, list):
                    for r in rows:
                        if isinstance(r, dict):
                            out.append(normalize_traffic_export_row(r, default_m))
            elif p.suffix.lower() in (".xlsx", ".xlsm"):
                for r in _read_excel_rows(p, default_month=default_m):
                    out.append(normalize_traffic_export_row(r, default_m))
        elif p.is_dir():
            m_hit = _MONTH_FILE_RE.match(p.name)
            if not m_hit:
                continue
            dir_m = m_hit.group(1).replace("_", "-").replace(".", "-")
            for xp in sorted(p.glob("合并-*.xlsx")):
                if xp.name.startswith("~$") or not xp.is_file():
                    continue
                for r in _read_excel_rows(xp, default_month=dir_m):
                    out.append(normalize_traffic_export_row(r, dir_m))
    return _dedup_traffic_rows(out)


def fetch_live_monthly_traffic_records(
    ctx,
    parents_by_month: dict[str, list[str]],
    months: list[str],
    out_dir,
    *,
    cat_root: Path | None = None,
    log: Callable[[str], None] | None = None,
    fresh: bool = False,
) -> list[dict]:
    """按月、同站点、按父 ASIN 查流量来源。正式采集跳过本地缓存和步骤 11 的同月结果。"""
    from steps._month_fallback import MonthUnavailableError
    from steps._ss_accounts import QuotaExhausted
    from steps.step11_traffic_source import (
        SellerSpriteSessionError,
        Step11TrafficSource,
        WaitingForHuman,
        _query_wait_timeout,
    )
    from core.errors import StepFailedError

    # 2026-12-08(下载失败根因, 与 14.2/14.4 同源): 这里最终会交给
    #   `BrowserAutomation.set_download_dir()` 设置浏览器下载目录, 必须是**绝对路径** ——
    #   传相对路径时 Chrome 按自身工作目录解析(通常不可写), 下载直接失败并弹"出了点问题"。
    cache_dir = (Path(out_dir) / "14_5_monthly_traffic").resolve()
    cache_dir.mkdir(parents=True, exist_ok=True)
    # 2026-12-08: 步骤11 的 _run_real 要求 ctx 里已绑定 SS_CDP_URL（它复用普通 Chrome 的登录态），
    # 而 14.x 的上下文由 build_live_context 造出来、默认没有这一项（14.2/14.4 是在 ctx.browser()
    # 内部才补的）→ 这里按同一规则补：优先复用同 Profile 已在跑的 Chrome 端口，否则分配空闲端口，
    # 由浏览器层自动启动。
    if not str(ctx.config.get("SS_CDP_URL", "") or "").strip():
        try:
            from core.ss_lock import pick_port
            _profile = ctx.paths.profile_ss()
            ctx.config.set("SS_CDP_URL", "http://127.0.0.1:%d" % pick_port("", profile_dir=_profile))
            if log:
                log(f"14.5 已绑定 SS_CDP_URL={ctx.config.get('SS_CDP_URL')}（步骤11 需要）")
        except Exception as exc:  # noqa: BLE001 - 绑不上就让步骤11 自己报错, 不掩盖
            if log:
                log(f"14.5 绑定 SS_CDP_URL 失败: {type(exc).__name__}: {exc}")
    site = str(ctx.config.get("SITE", "美国") or "美国")
    cat_name = str(
        getattr(ctx.config, "cat", "")
        or ctx.config.get("CAT", "")
        or (Path(cat_root).name if cat_root else "")
    )
    step11_month = str(ctx.config.get("TRAFFIC_MONTH", "") or "").strip()

    # 若步骤11已跑过同月流量来源，直接读取合并结果并识别已覆盖父ASIN
    step11_rows: list[dict] = []
    step11_queried_parents: set[str] = set()
    if not fresh and cat_root and step11_month in months:
        merged_11 = Path(cat_root) / "11_查流量来源" / "合并-11_查流量来源.xlsx"
        if merged_11.is_file():
            step11_rows = _dedup_traffic_rows([
                normalize_traffic_export_row(r, step11_month)
                for r in _read_excel_rows(merged_11, default_month=step11_month)
            ])
            parents_txt = Path(cat_root) / f"{cat_name}-parents.txt" if cat_name else None
            if parents_txt and parents_txt.is_file():
                for ln in parents_txt.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                    s = ln.strip()
                    if s and not s.startswith("#"):
                        pa = norm_asin(s)
                        if pa:
                            step11_queried_parents.add(pa)
            for r in step11_rows:
                if r.get("parent_asin"):
                    step11_queried_parents.add(r["parent_asin"])
            if log:
                log(
                    f"14.5 发现步骤11同月({step11_month})流量结果 {len(step11_rows)} 条，"
                    f"已覆盖父ASIN {len(step11_queried_parents)} 个"
                )

    all_records: list[dict] = []
    for mi, month in enumerate(months, 1):
        month_parents = sorted({
            norm_asin(p) for p in (parents_by_month.get(month) or []) if norm_asin(p)
        })
        m_cache = cache_dir / f"{month}.json"
        cached = None if fresh else read_json(m_cache, default=None)
        if isinstance(cached, list) and cached:
            rows = _dedup_traffic_rows([normalize_traffic_export_row(r, month) for r in cached if isinstance(r, dict)])
            all_records.extend(rows)
            if log:
                log(f"流量月 {month} ({mi}/{len(months)}): 命中本地缓存 {len(rows)} 条")
            continue
        if isinstance(cached, dict) and isinstance(cached.get("items"), list) and (cached["items"] or not month_parents):
            rows = _dedup_traffic_rows([normalize_traffic_export_row(r, month) for r in cached["items"] if isinstance(r, dict)])
            all_records.extend(rows)
            if log:
                log(f"流量月 {month} ({mi}/{len(months)}): 命中本地缓存 {len(rows)} 条")
            continue

        rows: list[dict] = []
        if month == step11_month and step11_rows:
            rows.extend(step11_rows)
            remaining_parents = [p for p in month_parents if p not in step11_queried_parents]
            if log and not remaining_parents:
                log(f"流量月 {month} ({mi}/{len(months)}): 完全复用步骤11结果，无需补查")
        else:
            remaining_parents = list(month_parents)

        if remaining_parents:
            step11 = Step11TrafficSource()
            step11._cat = cat_name
            batch = max(1, int(ctx.config.get("BATCH_PARENT", 20)))
            timeout = max(10, int(ctx.config.get("DOWNLOAD_TIMEOUT", 120)))
            step11._query_timeout = _query_wait_timeout(ctx.config, timeout)
            screenshot_every = max(1, int(ctx.config.get("SCREENSHOT_EVERY", 5)))
            month_dl_dir = _download_folder(cache_dir / month, fresh)
            merged_month_xlsx = month_dl_dir / f"合并-14_5_流量来源-{month}.xlsx"
            groups = [remaining_parents[i:i + batch] for i in range(0, len(remaining_parents), batch)]
            if log:
                log(
                    f"流量月 {month} ({mi}/{len(months)}): 站点={site}, 待查父ASIN={len(remaining_parents)} 个, "
                    f"分批={batch}, 组数={len(groups)}"
                )
            try:
                if getattr(ctx, "dry_run", False):
                    step11._run_dry(ctx, groups, site, month)
                else:
                    step11._run_real(ctx, groups, site, month, timeout, screenshot_every, str(month_dl_dir))
                if merged_month_xlsx.is_file():
                    merged_month_xlsx.unlink()
                step11._merge(
                    ctx,
                    str(month_dl_dir),
                    str(merged_month_xlsx),
                    include_names=getattr(step11, "_completed_names", None) if not getattr(ctx, "dry_run", False) else None,
                )
                if merged_month_xlsx.is_file():
                    parsed = [
                        normalize_traffic_export_row(r, month)
                        for r in _read_excel_rows(merged_month_xlsx, default_month=month)
                    ]
                    rows.extend(parsed)
                    if log:
                        log(f"流量月 {month} 网页导出解析 {len(parsed)} 条")
            except MonthUnavailableError as exc:
                if log:
                    log(f"流量月 {month} 在平台不可用，跳过该月继续后续月份: {exc}")
                continue
            except (SellerSpriteSessionError, WaitingForHuman, QuotaExhausted, StepFailedError) as exc:
                if log:
                    log(f"流量月 {month} 中断（已保存本次下载）: {type(exc).__name__}: {exc}")
                raise

        rows = _dedup_traffic_rows(rows)
        write_json_atomic(m_cache, {
            "month": month,
            "site": site,
            "queried_parents": month_parents,
            "items": rows,
        })
        all_records.extend(rows)
        if log:
            log(f"流量月 {month} ({mi}/{len(months)}): 汇总去重 {len(rows)} 条")

    return all_records


# ---------------------------------------------------------------- 14.2 本地目录加载 & 卖家精灵查竞品浏览器扩搜
def load_local_expand_dir(expand_dir: Path) -> list[dict]:
    """扫描本地扩搜导出目录（卖家精灵导出 + amazon_web_search 网页扩搜缓存），返回 ingest_expand_exports 可用的来源列表。"""
    d = Path(expand_dir)
    if not d.is_dir():
        return []
    out: list[dict] = []
    for p in sorted(d.iterdir()):
        if p.name.startswith("~$") or not p.is_file():
            continue
        if p.suffix.lower() in (".xlsx", ".xlsm", ".csv", ".json", ".jsonl"):
            out.append({"path": str(p), "batch_id": p.stem, "source": "sellersprite_competitor"})
    web_dir = d / "amazon_web_search"
    if web_dir.is_dir():
        for p in sorted(web_dir.glob("*.json")):
            if p.name.startswith("~$") or not p.is_file():
                continue
            out.append({"path": str(p), "batch_id": p.stem, "source": "amazon_web_brand_search"})
    return out


_LOOKUP_TAG_LIMIT = 20   # 平台弹窗原话: "最多输入20个关键词/品牌"


def _open_lookup_tag_dialog(page, field_ph: str, *,
                            log: Callable[[str], None] | None = None,
                            attempts: int = 2):
    """点"关键词/品牌"输入框右端的上传图标, 打开平台的多值录入弹窗。返回 (dialog, input) 或 (None, None)。

    2026-12-23: 服务器实测出现"关键词 0/4、品牌 20/20"—— 关键词入口首次点击时被推广浮层/页面渲染竞态挡住,
    旧实现等待弹窗 8s 超时后**静默返回 None**，既不重试也不写日志，随后品牌填写成功才在最终校验里报错。
    现在每次尝试先尝试关闭推广浮层，弹窗未出现时自动重试（含图标点击/坐标兜底），并把未打开原因写日志；
    若上一次点击延迟弹出的弹窗仍在，则直接复用它，避免重复点击把弹窗关掉。
    """
    from steps._browser_ux import dismiss_sellersprite_promotions, first_visible

    last = "未尝试"
    for attempt in range(1, max(1, int(attempts)) + 1):
        try:
            dismiss_sellersprite_promotions(page)
        except Exception:  # noqa: BLE001 - 关浮层失败不影响主流程
            pass
        # 上一次点击可能延迟弹出弹窗：先复用匹配当前字段的已打开弹窗。
        try:
            opening = page.locator(".el-dialog:visible")
            if opening.count() > 0:
                cand = opening.first
                cand_inp = cand.locator("input.el-input__inner").first
                if cand_inp.count() > 0:
                    ph = str(cand_inp.get_attribute("placeholder") or "")
                    txt = str(cand.inner_text(timeout=1200) or "")
                    if field_ph in ph or field_ph in txt:
                        cand_inp.wait_for(state="visible", timeout=1500)
                        return cand, cand_inp
        except Exception:  # noqa: BLE001
            pass

        inp = first_visible(page, [f"input[placeholder*='{field_ph}']"])
        if inp is None:
            last = "未找到可见输入框"
            if log:
                log(f"多值录入[{field_ph}] 第{attempt}/{attempts}次: {last}")
            page.wait_for_timeout(400)
            continue
        try:
            inp.scroll_into_view_if_needed(timeout=2000)
        except Exception:  # noqa: BLE001
            pass
        opened = False
        try:
            icon = inp.locator(
                "xpath=following-sibling::span//i[contains(@class,'icon-shangchuan')]"
            ).first
            if icon.count() > 0:
                try:
                    icon.scroll_into_view_if_needed(timeout=2000)
                except Exception:  # noqa: BLE001
                    pass
                if icon.is_visible():
                    icon.click(timeout=5000)
                    opened = True
        except Exception as exc:  # noqa: BLE001 - 图标结构变化时走坐标兜底
            last = f"上传图标点击异常: {exc}"
            if log:
                log(f"多值录入[{field_ph}] 第{attempt}/{attempts}次 {last}，尝试坐标兜底")
        if not opened:
            try:
                box = inp.bounding_box()
                if box:
                    page.mouse.click(box["x"] + box["width"] - 10, box["y"] + box["height"] / 2)
                    opened = True
            except Exception as exc:  # noqa: BLE001
                last = f"坐标兜底点击异常: {exc}"
        if not opened:
            if log:
                log(f"多值录入[{field_ph}] 第{attempt}/{attempts}次未点到上传入口: {last}")
            page.wait_for_timeout(400)
            continue
        try:
            dlg = page.locator(".el-dialog:visible").first
            dlg.wait_for(state="visible", timeout=5000)
            dlg_inp = dlg.locator("input.el-input__inner").first
            if dlg_inp.count() == 0:
                last = "弹窗内未找到输入框"
                if log:
                    log(f"多值录入[{field_ph}] 第{attempt}/{attempts}次: {last}")
                page.wait_for_timeout(400)
                continue
            dlg_inp.wait_for(state="visible", timeout=1500)
            return dlg, dlg_inp
        except Exception as exc:  # noqa: BLE001 - 弹窗未出现可重试
            last = f"弹窗未出现: {type(exc).__name__}"
            if log:
                log(f"多值录入[{field_ph}] 第{attempt}/{attempts}次 {last}: {exc}")
            page.wait_for_timeout(400)
    if log:
        log(f"多值录入[{field_ph}] {attempts}次尝试后仍未打开弹窗: {last}")
    return None, None


def _fill_lookup_tags(page, field_ph: str, values: list[str], label: str,
                      log: Callable[[str], None] | None = None) -> int:
    """把 values 逐项录成查竞品页的"关键词/品牌"标签, 返回确认写入的条数。

    2026-12-08(用户报障"所有关键词/品牌都合并成一个"): 这两个框是**多值标签**输入,
    空格拼接或整串一次写入只会得到 1 条 —— 平台把整句当成一个关键词去查, 必然 0 结果。
    平台自己的交互是(2026-12-08 实测):
      点输入框右端的上传图标 → 弹窗里"每敲一条回车提交一个标签"
      (占位符原话: "最多输入20个关键词，回车提交单个关键词；或直接从txt或Excel按列复制粘贴")
      → 点「确定」写回, 写回后输入框里的真实值是**英文逗号**拼接(实测 automatic cat feeder,cat feeder)。
    """
    vals = [str(v).strip() for v in values if str(v).strip()]
    if not vals:
        return 0
    if len(vals) > _LOOKUP_TAG_LIMIT:
        raise RuntimeError(f"{label} 共 {len(vals)} 个, 超过平台上限 {_LOOKUP_TAG_LIMIT}, 需先分批")
    dlg, dlg_inp = _open_lookup_tag_dialog(page, field_ph, log=log)
    if dlg is None or dlg_inp is None:
        if log:
            log(f"{label} 多值录入弹窗未打开，本次填写失败")
        return 0
    # 弹窗会把输入框里已有内容带进来 → 先「清除」, 否则会与上一批词语叠加
    try:
        clear = dlg.locator("button:has-text('清除')").first
        if clear.count() > 0:
            clear.click(timeout=5000)
            page.wait_for_timeout(300)
    except Exception:  # noqa: BLE001
        pass
    base = dlg.locator(".el-tag").count()
    added = 0
    for v in vals:
        ok = False
        for attempt in range(1, 4):
            try:
                dlg_inp.click(timeout=5000)
                dlg_inp.fill(v)
                page.keyboard.press("Enter")      # 平台: 回车提交单个关键词/品牌
                page.wait_for_timeout(300)
                if dlg.locator(".el-tag").count() >= base + added + 1:
                    ok = True
                    break
            except Exception as exc:  # noqa: BLE001
                if log:
                    log(f"{label} 录入 {v!r} 第 {attempt}/3 次异常: {exc}")
            page.wait_for_timeout(200)
        if not ok:
            if log:
                log(f"{label} 录入 {v!r} 未生成标签(已成功 {added}/{len(vals)}), 放弃本次填写")
            break
        added += 1
    try:
        dlg.locator("button:has-text('确定')").first.click(timeout=5000)
    except Exception as exc:  # noqa: BLE001 - 关不掉弹窗就报失败, 不能带着遮挡继续
        if log:
            log(f"{label} 弹窗「确定」点击失败: {exc}")
        return 0
    page.wait_for_timeout(400)
    from steps._browser_ux import first_visible
    try:
        cur = first_visible(page, [f"input[placeholder*='{field_ph}']"])
        text = str(cur.input_value()) if cur is not None else ""
    except Exception:  # noqa: BLE001
        text = ""
    missing = [v for v in vals[:added] if v not in text]
    if missing:
        if log:
            log(f"{label} 确定后输入框缺少 {len(missing)} 条(如 {missing[:2]}), 实际值={text[:120]!r}")
        return 0
    return added


def _wait_lookup_ready(page, *, log: Callable[[str], None] | None = None,
                       timeout: float = 30.0) -> bool:
    """等卖家精灵「查竞品」页真正渲染出**可见的站点下拉**(SPA 渲染竞态兜底)。

    2026-12-08: `b.goto()` 只等到 `domcontentloaded`(core/browser.py::goto), 而查竞品是
    Vue SPA —— 站点下拉 `[class*=market-select] input` 要等首屏接口回来才挂载。14.2 扩搜
    原来是 goto 完**立刻**调 `_select_site`, 撞上这段空窗就报"未找到可见的站点下拉"
    (步骤12 真实分支在选站点前有 `_RENDER_WAIT` 停等 + 关推广弹窗, 扩搜这条路径漏了)。
    这里用**轮询**代替固定 sleep: 冷启动/慢网络下也能等够, 顺带每轮尝试关掉推广弹窗。
    """
    from steps._browser_ux import dismiss_sellersprite_promotions, first_visible

    deadline = time.monotonic() + max(3.0, float(timeout))
    while time.monotonic() < deadline:
        try:
            dismiss_sellersprite_promotions(page)
        except Exception:  # noqa: BLE001 - 关推广弹窗失败不影响主流程
            pass
        try:
            if first_visible(page, "[class*=market-select] input") is not None:
                return True
        except Exception:  # noqa: BLE001 - 页面切换/刷新中取元素可能瞬时失败
            pass
        time.sleep(0.5)
    if log:
        log(f"查竞品页 {float(timeout):.0f}s 内未渲染出站点下拉(可能被弹窗遮挡或页面结构已变化)")
    return False


def _keep_failed_tab(browser, page) -> bool:
    """把标签页从"退出时要关的页"里摘出来, 让失败现场留在浏览器里(仅 CDP 模式有效)。

    2026-12-08: `with ctx.browser(...)` 退出时 `BrowserAutomation.__exit__` 会关掉本流程
    新建的全部标签页 —— 失败瞬间页面直接消失, 就成了"连查竞品页面都没打开就把页面关了"。
    """
    try:
        pages = getattr(browser, "_pages", None)
        if pages is not None and page in pages:
            pages.remove(page)
            return True
    except Exception:  # noqa: BLE001 - 摘不掉就按原逻辑关闭, 不能影响异常抛出
        pass
    return False


def _capture_failure(ctx, browser, page, tag: str, log: Callable[[str], None] | None = None) -> None:
    """失败现场留证: 记 URL/标题/截图, 并按 `SS_KEEP_FAILED_TAB`(默认开)把标签页留下。

    任何一步抛异常, with 块都会立刻关页 —— 不在这里落盘, 人工就什么都看不到。
    """
    info: list[str] = []
    try:
        info.append(f"url={page.url}")
    except Exception:  # noqa: BLE001
        info.append("url=?")
    try:
        info.append(f"title={str(page.title())[:80]!r}")
    except Exception:  # noqa: BLE001
        pass
    try:
        shot = Path(ctx.paths.screenshot_dir()) / f"14_2-{tag}.png"
        browser.screenshot(page, str(shot))
        info.append(f"截图={shot}")
    except Exception as exc:  # noqa: BLE001
        info.append(f"截图失败={exc}")
    if log:
        log("14.2 失败现场: " + " | ".join(info))
    raw = str(ctx.config.get("SS_KEEP_FAILED_TAB", "true") or "true").strip().lower()
    if raw not in ("0", "false", "no", "off") and _keep_failed_tab(browser, page) and log:
        log("已保留失败页面的标签页(可在浏览器里直接查看; 手动关掉即可, 不影响后续运行)")


def run_live_sellersprite_expand(
    ctx,
    keywords: list[str],
    brands: list[str],
    out_dir,
    *,
    batch_limit: int = 20,
    month: str = "",
    mode: str = "auto",
    log: Callable[[str], None] | None = None,
    fresh: bool = False,
) -> list[dict]:
    """复用步骤12/13浏览器与多账号切换能力，按批查询卖家精灵「查竞品」关键词+品牌并导出 Excel。"""
    from datetime import datetime
    from steps._ss_accounts import QuotaExhausted, account_id, account_plan, login_as_account, wait_until_window
    from steps.step12_competitor_submit import Step12CompetitorSubmit
    from steps.step13_competitor_download import Step13CompetitorDownload

    batches = build_expand_batches(keywords, brands, batch_limit=batch_limit, mode=mode)
    if not batches:
        return []

    export_dir = _download_folder(Path(out_dir) / "14_2_raw_exports", fresh)
    target_month = month or str(ctx.config.get("COMPETITOR_MONTH", "") or "")
    site = str(ctx.config.get("SITE", "美国") or "美国")
    step12 = Step12CompetitorSubmit()
    step13 = Step13CompetitorDownload()
    sources: list[dict] = []
    pending: list[dict] = []

    for binfo in batches:
        target_xlsx = export_dir / f"{binfo['batch_id']}.xlsx"
        if target_xlsx.is_file() and target_xlsx.stat().st_size > 0:
            sources.append({
                "path": str(target_xlsx),
                "batch_id": binfo["batch_id"],
                "keyword": ";".join(binfo["keywords"]),
                "brand_query": ";".join(binfo["brands"]),
                "source": "sellersprite_competitor",
                "month": target_month,
            })
        else:
            pending.append(binfo)

    if log:
        log(f"14.2 扩搜批次数={len(batches)}（命中缓存 {len(sources)}, 待浏览器导出 {len(pending)}）")
    if not pending:
        return sources

    accounts = account_plan(ctx.config)
    if not accounts:
        raise RuntimeError("缺少卖家精灵账号配置，无法执行在线扩搜")

    for acct in accounts:
        if not pending:
            break
        if acct.get("kind") != "main":
            wait_until_window(ctx, lambda msg: log(msg) if log else None)
        with _open_ss_browser(ctx, acct, export_dir) as b:
            page = b.new_page()
            b.set_download_dir(page, str(export_dir))
            try:
                page = login_as_account(b, page, acct) or page
            except Exception:  # noqa: BLE001 - 先留证, 再原样抛出
                _capture_failure(ctx, b, page, "login", log)
                raise
            b.set_download_dir(page, str(export_dir))
            if log:
                log(f"卖家精灵已就绪(账号={acct.get('note') or acct.get('account') or '?'}), 下载目录={export_dir}")

            submitted_tasks: list[dict] = []
            remaining_pending: list[dict] = []
            for idx, binfo in enumerate(pending):
                kw_str = " ".join(binfo["keywords"])
                prev_names = step12._export_task_snapshot(b, page)
                # 2026-12-08: 打开查竞品页 → 等 SPA 渲染 → 选站点 → 选月份(带重试)。
                for attempt in range(1, 4):
                    try:
                        b.goto(page, step12.LOOKUP_URL, timeout=60000)
                        if not _wait_lookup_ready(page, log=log):
                            raise RuntimeError(
                                "查竞品页面 30s 内没有渲染出站点下拉"
                                "(可能被登录/权限墙或推广弹窗挡住, 页面结构也可能变了)"
                            )
                        if log:
                            log(f"批次 {binfo['batch_id']} 查竞品页已打开并渲染完成(站点下拉可见)")
                        step12._select_site(ctx, page, site)
                        if log:
                            log(f"批次 {binfo['batch_id']} 已选站点: {site}")
                        time.sleep(step12._RENDER_WAIT)
                        step12._select_month(ctx, page, target_month)
                        if log:
                            log(f"批次 {binfo['batch_id']} 已选月份: {target_month or '(页面默认)'}")
                        time.sleep(step12._RENDER_WAIT)
                        break
                    except Exception as exc:  # noqa: BLE001
                        if "[MONTH_FALLBACK_CONFIRM]" in str(exc):
                            _capture_failure(ctx, b, page, f"{binfo['batch_id']}-month", log)
                            raise
                        if attempt >= 3:
                            _capture_failure(ctx, b, page, f"{binfo['batch_id']}-open", log)
                            raise
                        if log:
                            log(f"批次 {binfo['batch_id']} 打开页面/选站点月份第 {attempt}/3 次失败, 重试: {exc}")
                        time.sleep(2.0)
                kw_n = _fill_lookup_tags(page, "关键词", binfo["keywords"], "关键词", log)
                br_n = _fill_lookup_tags(page, "品牌", binfo["brands"], "品牌", log)
                if log:
                    log(f"批次 {binfo['batch_id']} 已录入关键词 {kw_n}/{len(binfo['keywords'])} 个, "
                        f"品牌 {br_n}/{len(binfo['brands'])} 个")
                if kw_n != len(binfo["keywords"]) or br_n != len(binfo["brands"]):
                    raise RuntimeError(
                        f"批次 {binfo['batch_id']} 关键词/品牌录入不完整(关键词 {kw_n}/{len(binfo['keywords'])}, "
                        f"品牌 {br_n}/{len(binfo['brands'])}); 平台多值录入弹窗可能改版, 已保留失败页面供核对"
                    )
                step12._click_by_text(ctx, page, "立即查询", required=True)
                step12._wait_query_results(
                    ctx, b, page, first_asin=binfo["batch_id"], attempt=1, timeout_sec=60
                )
                step12._uncheck_show_all_variants(ctx, page)
                time.sleep(step12._RENDER_WAIT)
                try:
                    step12._check_quota(ctx, page)
                    submitted_at = datetime.now()
                    step12._click_export(ctx, page)
                except QuotaExhausted as exc:
                    acct_lbl = acct.get("note") or acct.get("account") or "账号"
                    if log:
                        log(f"批次 {binfo['batch_id']}: [{acct_lbl}] 导出配额耗尽({exc}) → 切换下一账号")
                    remaining_pending = pending[idx:]
                    break
                step12._handle_export_dialog(ctx, page, first_group=(idx == 0))
                task_name = step12._wait_export_task_created(
                    ctx, b, page, target_month, submitted_at, previous_names=prev_names
                )
                if not task_name:
                    raise RuntimeError(f"批次 {binfo['batch_id']} 提交导出后未在我的导出中确认到任务")
                if log:
                    log(f"已提交扩搜批次 {binfo['batch_id']}（关键词={kw_str} / 品牌数={len(binfo['brands'])}）→ 任务 {task_name}")
                submitted_tasks.append({
                    "group": binfo["batch_id"],
                    "task_name": task_name,
                    "submitted_at": submitted_at.isoformat(timespec="seconds"),
                    "account_id": account_id(acct["account"]),
                    "binfo": binfo,
                })

            if submitted_tasks:
                _download_and_extract_with_retry(
                    ctx, step13, b, page, export_dir, submitted_tasks, label="14.2 批量扩搜", log=log
                )
                for t in submitted_tasks:
                    binfo = t["binfo"]
                    target_xlsx = export_dir / f"{binfo['batch_id']}.xlsx"
                    if not target_xlsx.is_file():
                        cand_files = sorted(export_dir.glob("*.xlsx"), key=lambda p: p.stat().st_mtime, reverse=True)
                        matched = next((p for p in cand_files if t["task_name"] in p.stem), None)
                        if matched:
                            matched.replace(target_xlsx)
                    if target_xlsx.is_file():
                        sources.append({
                            "path": str(target_xlsx),
                            "batch_id": binfo["batch_id"],
                            "keyword": ";".join(binfo["keywords"]),
                            "brand_query": ";".join(binfo["brands"]),
                            "source": "sellersprite_competitor",
                            "month": target_month,
                        })
            pending = remaining_pending

    if pending:
        raise RuntimeError(
            f"所有已配置卖家精灵账号的导出配额已耗尽，仍有 {len(pending)} 个扩搜批次未完成；"
            "已完成批次的下载文件已保留，请补充配额后重试"
        )
    return sources


# ---------------------------------------------------------------- 14.2 第二路: 亚马逊前台「白名单品牌 + 全部核心词 × 5页」搜索
_AMZ_SITE_MARKET = {
    "US": "www.amazon.com", "美国": "www.amazon.com",
    "UK": "www.amazon.co.uk", "GB": "www.amazon.co.uk", "英国": "www.amazon.co.uk",
    "DE": "www.amazon.de", "德国": "www.amazon.de",
    "FR": "www.amazon.fr", "法国": "www.amazon.fr",
    "IT": "www.amazon.it", "意大利": "www.amazon.it",
    "ES": "www.amazon.es", "西班牙": "www.amazon.es",
    "CA": "www.amazon.ca", "加拿大": "www.amazon.ca",
    "JP": "www.amazon.co.jp", "日本": "www.amazon.co.jp",
    "AU": "www.amazon.com.au", "澳大利亚": "www.amazon.com.au",
}


def build_amazon_brand_search_tasks(
    keywords: list[str],
    brands: list[str],
    *,
    kw_limit: int | None = None,
    pages: int = 5,
) -> list[dict]:
    """构造 14.2 亚马逊网页扩搜任务清单：白名单品牌 × 核心词（kw_limit<=0/None 时使用全部核心词），各取 pages 页。"""
    clean_kws = list(dict.fromkeys(str(k).strip() for k in (keywords or []) if str(k).strip()))
    clean_brands = list(dict.fromkeys(str(b).strip() for b in (brands or []) if str(b).strip()))
    if not clean_kws or not clean_brands:
        return []
    limit_val = int(kw_limit) if kw_limit is not None else 0
    picked_kws = clean_kws[:limit_val] if limit_val > 0 else clean_kws
    page_cap = max(1, int(pages or 5))
    tasks: list[dict] = []
    for bi, br in enumerate(clean_brands, start=1):
        for ki, kw in enumerate(picked_kws, start=1):
            tasks.append({
                "task_id": f"AMZ_B{bi:03d}_K{ki}",
                "brand": br,
                "keyword": kw,
                "query": f"{br} {kw}",
                "pages": page_cap,
            })
    return tasks


def run_live_amazon_brand_expand(
    ctx,
    keywords: list[str],
    brands: list[str],
    out_dir,
    *,
    kw_limit: int | None = None,
    pages: int = 5,
    log: Callable[[str], None] | None = None,
    fresh: bool = False,
) -> list[dict]:
    """在亚马逊前台网页执行「白名单品牌 + 全部核心词（或前 kw_limit 词），各取5页」搜索，落盘缓存并返回 ingest_expand_exports 来源列表。"""
    import random
    from urllib.parse import quote_plus
    from steps.step09_search_collect import (
        _extract_next_page_url,
        _extract_result_items,
        _is_genuine_no_results_page,
    )

    tasks = build_amazon_brand_search_tasks(keywords, brands, kw_limit=kw_limit, pages=pages)
    if not tasks:
        return []
    if not hasattr(ctx, "browser") or not callable(getattr(ctx, "browser", None)):
        if log:
            log("14.2 亚马逊网页扩搜跳过: 当前运行上下文未提供浏览器能力")
        return []

    cache_dir = _download_folder(Path(out_dir) / "14_2_raw_exports" / "amazon_web_search", fresh)
    site = str(ctx.config.get("SITE", "US") or "US").strip()
    market = _AMZ_SITE_MARKET.get(site.upper(), _AMZ_SITE_MARKET.get(site, "www.amazon.com"))
    target_month = str(ctx.config.get("COMPETITOR_MONTH", "") or "")

    sources: list[dict] = []
    pending: list[dict] = []
    for t in tasks:
        fp = cache_dir / f"{t['task_id']}.json"
        if fp.is_file() and fp.stat().st_size > 0:
            sources.append({
                "path": str(fp),
                "batch_id": t["task_id"],
                "keyword": t["keyword"],
                "brand_query": t["brand"],
                "source": "amazon_web_brand_search",
                "month": target_month,
            })
        else:
            pending.append(t)

    if log:
        used_kw_n = len({t["keyword"] for t in tasks})
        log(
            f"14.2 亚马逊网页扩搜任务={len(tasks)}（白名单品牌 {len(set(t['brand'] for t in tasks))} 个 × "
            f"核心词 {used_kw_n} 个 × 各 {max(1, int(pages or 5))} 页; "
            f"命中缓存 {len(sources)}, 待抓取 {len(pending)}）"
        )
    if not pending:
        return sources

    page_retries = 2
    task_retries = max(1, int(ctx.config.get("REQUEST_RETRY", 2))) if hasattr(ctx, "config") else 2
    http_fallback = None

    def _http_fetch_page(target_url: str) -> tuple[list[dict], str]:
        nonlocal http_fallback
        try:
            if http_fallback is None:
                if hasattr(ctx, "http") and callable(getattr(ctx, "http", None)):
                    http_fallback = ctx.http()
                else:
                    from core.http_client import HttpFetcher
                    _slot = ctx.amz_slot() if hasattr(ctx, "amz_slot") else None
                    http_fallback = HttpFetcher(
                        ctx.config,
                        proxy_url=(_slot or {}).get("proxy_url") or None,
                        slot_id=(_slot or {}).get("slot_id") or "",
                    )
            for _ in range(2):
                resp = http_fallback.get(target_url, retries=2)
                if resp and getattr(resp, "text", ""):
                    h_items = _extract_result_items(resp.text) or []
                    if h_items:
                        return h_items, resp.text
        except Exception as exc:  # noqa: BLE001
            if log:
                log(f"  [14.2 亚马逊网页] HttpFetcher 兜底异常: {exc}")
        return [], ""

    def _scrape_query(browser, page, url: str, page_cap: int) -> tuple[list[dict], str]:
        found: dict[str, dict] = {}
        cur_url = url
        trace: list[str] = []
        stop_reason = "page_cap"
        for pno in range(1, page_cap + 1):
            if not cur_url:
                stop_reason = "empty_url"
                break
            html = ""
            items: list[dict] = []
            hit_captcha = False
            for p_try in range(1, page_retries + 1):
                browser.goto(page, cur_url, timeout=45000)
                try:
                    page.wait_for_selector("div[data-asin], #search", timeout=10000)
                except Exception:
                    pass
                html = page.content() or ""
                low = html[:12000].lower()
                hit_captcha = ("validatecaptcha" in low or "enter the characters you see below" in low)
                if not hit_captcha:
                    items = _extract_result_items(html) or []
                    if items or _is_genuine_no_results_page(html):
                        break
                if p_try < page_retries:
                    cooldown = 3.5 * p_try
                    if log:
                        reason_txt = "命中验证码" if hit_captcha else "解析为0个ASIN"
                        log(f"  [14.2 亚马逊网页] 第{pno}页{reason_txt}，冷却 {cooldown:.1f}s 后重试({p_try}/{page_retries})")
                    time.sleep(cooldown)
            # 浏览器重试仍被挡或 0 结果（非明确无结果页）→ 对齐步骤09，走 HttpFetcher 直连兜底
            if not items and not _is_genuine_no_results_page(html):
                h_items, h_html = _http_fetch_page(cur_url)
                if h_items:
                    items, html, hit_captcha = h_items, h_html, False
                    if log:
                        log(f"  [14.2 亚马逊网页] 第{pno}页 HttpFetcher 直连兜底成功: {len(items)} 条")
            # 无头被验证码挡住且 HttpFetcher 兜底仍失败 → 尝试有头浏览器补抓该页（对齐步骤09/10 无头→有头）
            if hit_captcha and not items and not getattr(browser, "headed", False):
                try:
                    with ctx.browser("amazon", headed=True) as h_browser:
                        h_page = h_browser.new_page()
                        h_browser.goto(h_page, cur_url, timeout=45000)
                        if hasattr(h_browser, "is_amazon_captcha_page") and h_browser.is_amazon_captcha_page(h_page):
                            from core.remote_verify import wait_for_human_verification
                            wait_for_human_verification(
                                ctx, h_browser, h_page,
                                step_label=f"步骤14.2 网页扩搜 第{pno}页",
                                url=str(getattr(h_page, "url", "") or cur_url),
                                is_resolved=lambda p: not h_browser.is_amazon_captcha_page(p),
                                log_fn=log,
                            )
                        h_html2 = h_page.content() or ""
                        h_items2 = _extract_result_items(h_html2) or []
                        if h_items2:
                            items, html, hit_captcha = h_items2, h_html2, False
                            if log:
                                log(f"  [14.2 亚马逊网页] 第{pno}页有头浏览器补抓成功: {len(items)} 条")
                except Exception as exc:  # noqa: BLE001
                    if log:
                        log(f"  [14.2 亚马逊网页] 第{pno}页有头浏览器补抓失败: {exc}")
            if hit_captcha and not items:
                stop_reason = f"captcha@p{pno}"
                if log:
                    log(f"  [14.2 亚马逊网页] 命中验证码且兜底失败，暂停当前页: {cur_url}")
                break
            added = 0
            for it in items:
                a = str(it.get("asin") or "").strip().upper()
                title = str(it.get("title") or "").strip()
                if not a:
                    continue
                if a not in found:
                    found[a] = {"asin": a, "title": title, "page_no": pno}
                    added += 1
                elif len(title) > len(found[a]["title"]):
                    found[a]["title"] = title
            trace.append(f"p{pno}:{len(items)}(+{added})")
            nxt = _extract_next_page_url(html, market)
            if not nxt or nxt == cur_url:
                stop_reason = "no_next_page"
                break
            cur_url = nxt
            time.sleep(random.uniform(1.2, 2.2))
        return list(found.values()), f"{','.join(trace)} | stop={stop_reason}"

    with ctx.browser("amazon") as browser:
        page = browser.new_page()
        for t in pending:
            br, kw, page_cap = t["brand"], t["keyword"], int(t["pages"])
            q_enc = quote_plus(f"{br} {kw}")
            br_enc = quote_plus(br)
            # 先带品牌筛选参数 rh=p_89:<Brand> 降噪；若第 1 页无结果再回退纯品牌+词搜索
            url_filtered = f"https://{market}/s?k={q_enc}&rh=p_89%3A{br_enc}"
            url_plain = f"https://{market}/s?k={q_enc}"
            hits: list[dict] = []
            page_trace = ""
            used_mode = "brand_filter"
            ok_task = False
            for t_try in range(1, task_retries + 1):
                try:
                    hits, page_trace = _scrape_query(browser, page, url_filtered, page_cap)
                    used_mode = "brand_filter"
                    if not hits:
                        hits, page_trace = _scrape_query(browser, page, url_plain, page_cap)
                        used_mode = "plain_fallback"
                    ok_task = True
                    break
                except Exception as exc:  # noqa: BLE001
                    if log:
                        log(f"  [14.2 亚马逊网页] {t['task_id']}({br} + {kw}) 第{t_try}/{task_retries}次失败: {exc}")
                    if t_try < task_retries:
                        time.sleep(4.0 * t_try)
            if not ok_task:
                continue

            qtime = now_iso()
            rows = [
                {
                    "asin": h["asin"],
                    "title": h["title"],
                    "keyword": kw,
                    "brand_query": br,
                    "source": "amazon_web_brand_search",
                    "query_time": qtime,
                    "batch_id": t["task_id"],
                    "month": target_month,
                    "search_mode": used_mode,
                    "page_no": h["page_no"],
                }
                for h in hits
            ]
            fp = cache_dir / f"{t['task_id']}.json"
            write_json_atomic(fp, rows)
            sources.append({
                "path": str(fp),
                "batch_id": t["task_id"],
                "keyword": kw,
                "brand_query": br,
                "source": "amazon_web_brand_search",
                "month": target_month,
            })
            if log:
                log(f"  [14.2 亚马逊网页] {t['task_id']}({br} + {kw}, {used_mode}) 命中 {len(rows)} 个唯一 ASIN [{page_trace}]")
            time.sleep(random.uniform(1.0, 2.0))

    return sources
