"""读取步骤 14.6 与步骤 18 关联后的标准化月表。"""
from __future__ import annotations

import calendar
import json
import re
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from statistics import mean

import openpyxl
from openpyxl.utils.datetime import from_excel

from core.errors import StepDataError
from core.traffic_fields import classify_lifecycle, parse_listed_date_local
from tools.brand_monthly_split.config import SubtaskStateStore, write_json_atomic

DIMENSIONS = ("功能", "结构", "材料", "技术")
DIM_ALIASES = {
    "核心功能": "功能", "结构与规格": "结构", "结构形态": "结构", "规格适配": "结构",
    "材料材质": "材料", "材质": "材料", "技术方案": "技术", "规格与适配": "结构",
}
UNKNOWN = {"", "未明确", "未知", "未提及", "不详", "待确认", "未分类", "不适用", "-", "NA", "N/A"}


def text(value):
    return "" if value is None else str(value).strip()


def number(value):
    try:
        return float(text(value).replace(",", ""))
    except ValueError:
        return None


def month_end(month):
    year, m = map(int, month.split("-"))
    return date(year, m, calendar.monthrange(year, m)[1])


def _records(sheet, *required):
    stream = sheet.values
    for _ in range(2):  # 老版单表头、标准化双表头
        header = [text(v) for v in next(stream, ())]
        if set(required).issubset(header):
            break
    else:
        raise StepDataError(f"{sheet.title} 缺少列 {', '.join(required)}")
    for i, row in enumerate(stream, _ + 2):
        if any(v is not None for v in row):
            yield i, dict(zip(header, row))


def _dimensions(book):
    dims = {}
    for _, row in _records(book["属性维度归类"], "维度归类", "属性名"):
        col = text(row.get("表内展示列名") or row["属性名"])
        dim = text(row["维度归类"])
        dim = DIM_ALIASES.get(dim, dim)
        if dim in DIMENSIONS and col and text(row["属性名"]) not in {"产品类型", "产品细分类型"}:
            dims[col] = dim
    return dict(sorted(dims.items(), key=lambda pair: DIMENSIONS.index(pair[1])))


def _resolve_audit_path(source: Path) -> Path:
    outputs = SubtaskStateStore(source.parent).get("14.6").get("outputs", {})
    configured = outputs.get("audit_workbook")
    if configured:
        cand = source.with_name(Path(configured).name)
        if cand.is_file():
            return cand
        p = Path(configured)
        if p.is_file():
            return p
    sum_path = source.with_name("estimate_summary.json")
    if sum_path.is_file():
        sum_aud = str(_read_json(sum_path).get("audit_workbook") or "").strip()
        if sum_aud:
            cand = source.with_name(Path(sum_aud).name)
            if cand.is_file():
                return cand
    default = source.with_name("月度拆分审计记录.xlsx")
    candidates = [p for p in source.parent.glob("月度拆分审计记录*.xlsx") if not p.name.startswith("~$")]
    if not candidates:
        return default
    if sum_path.is_file():
        anchor = sum_path.stat().st_mtime
        return min(candidates, key=lambda x: abs(x.stat().st_mtime - anchor))
    return max(candidates, key=lambda x: x.stat().st_mtime)


def _audit(path):
    if not path.is_file():
        return {}, {}
    book = openpyxl.load_workbook(path, data_only=True, read_only=True)
    exact, by_child = {}, {}
    try:
        for _, r in _records(book["审计明细"], "month", "child_asin", "parent_asin"):
            child = text(r["child_asin"]).upper()
            month = text(r["month"])[:7]
            parent = text(r["parent_asin"]).upper() or child
            conf = text(r.get("confidence"))
            if child and month:
                exact[(child, month, parent)] = conf
                by_child.setdefault((child, month), conf)
        return exact, by_child
    finally:
        book.close()


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}


def _listed(value):
    if isinstance(value, (int, float)) and 10000 <= value < 100000:
        return from_excel(value).date()
    return parse_listed_date_local(value)[0]


def read_source(source: Path, *, online=False):
    book = openpyxl.load_workbook(source, data_only=True, read_only=True)
    facts, products, warnings = {}, {}, []
    dates = defaultdict(set)
    # 14.6 遇到打开中的 Excel 会另存，审计也须跟随本轮实际产物(缺失时回落同目录最新时间戳审计表)。
    audit_exact, audit_by_child = _audit(_resolve_audit_path(source))
    overrides = {} if online else _read_json(source.with_name("mcp_asin_overrides.json"))
    try:
        months = sorted(s for s in book.sheetnames if re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", s))
        if not months or not {"属性维度归类", "唯一ASIN属性汇总"}.issubset(book.sheetnames):
            raise StepDataError("需要包含月表、唯一ASIN属性汇总和属性维度归类的标准化交付。")
        end = month_end(months[-1])
        dims = _dimensions(book)
        for month in months:
            for i, r in _records(book[month], "变体ASIN", "父ASIN", "变体月销量"):
                asin = text(r["变体ASIN"]).upper()
                parent = text(r["父ASIN"]).upper() or asin
                if not asin:
                    continue
                listed = _listed(r.get("上架时间"))
                if listed:
                    dates[asin].add(listed)
                rating = number(r.get("评分"))
                f = dict(asin=asin, month=month, parent=parent, sales=number(r["变体月销量"]),
                         parent_sales=number(r.get("月销量")), rating=rating or None,
                         reviews=number(r.get("评分数")), rank_snapshot=number(r.get("大类BSR")),
                         node=text(r.get("大类目")), price=number(r.get("价格($)", r.get("价格"))),
                         revenue=number(r.get("变体月销额")),
                         confidence=(audit_exact.get((asin, month, parent))
                                     or audit_by_child.get((asin, month))
                                     or "未附审计"),
                         source_row=i)
                key = (asin, month)
                if key in facts:
                    if any(f[k] != facts[key][k] for k in f if k != "source_row"):
                        raise StepDataError(f"{month} 的变体 {asin} 重复且数据不一致")
                    continue
                facts[key] = f

        for i, r in _records(book["唯一ASIN属性汇总"], "变体ASIN", "产品细分类型"):
            asin = text(r["变体ASIN"]).upper()
            if not asin:
                continue
            listed = _listed(r.get("上架时间"))
            if listed:
                dates[asin].add(listed)
            if not dates[asin]:
                fallback = _listed(overrides.get(asin, {}).get("availableDate"))
                if fallback:
                    dates[asin].add(fallback)
            if dates[asin]:
                listed = min(dates[asin])
            days, age = classify_lifecycle(listed, end)
            if len(dates[asin]) > 1:
                warnings.append(f"{asin} 上架日不一致：" + "、".join(map(str, sorted(dates[asin]))))
                if len({classify_lifecycle(d, end)[1] for d in dates[asin]}) > 1 or max(dates[asin]) > end:
                    age = "未知"
            if days is None or days < 0:
                age = "未知"
            subtype = text(r.get("产品细分类型"))
            if subtype in UNKNOWN:
                subtype = ""
            from .analysis import clean_brand_name
            products[asin] = dict(asin=asin, brand=clean_brand_name(text(r.get("品牌"))), subtype=subtype,
                                  title=text(r.get("标题") or r.get("商品标题")),
                                  rating=number(r.get("评分")),
                                  listed=listed.isoformat() if listed else "", days=days, age=age,
                                  price=number(r.get("价格($)", r.get("价格"))),
                                  attrs={k: text(r.get(k)) for k in dims}, source_row=i)
        if not products or not dims:
            raise StepDataError("标准化交付缺少有效变体或四维属性。")
    finally:
        book.close()

    early_months: dict[str, list[str]] = defaultdict(list)
    for (asin, month), f in facts.items():
        p = products.get(asin)
        if not p:
            warnings.append(f"{month} {asin} 未匹配到唯一变体")
            continue
        if p.get("rating") is None and f.get("rating") is not None:
            p["rating"] = f["rating"]
        if p["listed"][:7] > month:
            early_months[asin].append(month)
            f["sales"] = None
        if month >= p.get("last_month", ""):
            p["last_month"] = month
            if f["price"] is not None:
                p["price"] = f["price"]
    for asin, ms in sorted(early_months.items()):
        ms_sorted = sorted(ms)
        if len(ms_sorted) == 1:
            warnings.append(f"{ms_sorted[0]} {asin} 月份早于上架日，已排除该月")
        else:
            warnings.append(f"{asin} 共 {len(ms_sorted)} 个月({ms_sorted[0]}~{ms_sorted[-1]})早于上架日，已排除")
    return end, products, list(facts.values()), dims, warnings


def _aggregate(raw, months):
    if raw.get("error") or raw.get("code") not in (None, "OK", 200, 0):
        raise ValueError("Keepa 未返回可用的历史序列")
    raw = raw.get("data", raw)
    if not raw or "ts" not in raw or "bsr" not in (raw.get("series") or {}):
        raise ValueError("Keepa 缺少 BSR 序列")
    by_day = defaultdict(dict)
    ranks = (raw.get("series") or {}).get("bsr") or []
    for stamp, rank in zip(raw.get("ts") or [], ranks):
        day = datetime.fromtimestamp(int(stamp), tz=timezone.utc).date()
        if rank and rank > 0:
            by_day[day.isoformat()[:7]][day] = rank
    return {m: {"覆盖天数": len(by_day[m]),
                "大类BSR_月均": round(mean(by_day[m].values()), 1) if by_day[m] else None}
            for m in months}


def attach_bsr(facts, products, cache_path, market, provider, log, warnings):
    cache = _read_json(cache_path)
    if not isinstance(cache, dict):
        cache = {}
    needs = defaultdict(set)
    for f in facts:
        if products.get(f["asin"], {}).get("age") == "新品":
            needs[f["asin"]].add(f["month"])
    if needs:
        pending = []
        cached_hits = 0
        for asin in sorted(needs):
            months = sorted(needs[asin])
            entry = cache.get(asin)
            if isinstance(entry, dict) and all(m in entry for m in months):
                cached_hits += 1
            else:
                pending.append((asin, months))
        log(f"历史 BSR 补查: 新品变体 {len(needs)} 个（本地缓存命中 {cached_hits} 个，需在线补查 {len(pending)} 个）")
        if provider is not None and pending:
            log(f"在线获取 {len(pending)} 个新品变体的历史 BSR")
            changed = False
            for asin, months in pending:
                try:
                    raw = provider("keepa_trend", {
                        "marketplace": market, "asin": asin, "metrics": ["bsr"],
                        "dateRange": {"startDate": min(months) + "-01", "endDate": month_end(max(months)).isoformat()},
                    })
                    fetched = _aggregate(raw, months)
                    entry = dict(cache.get(asin) or {}) if isinstance(cache.get(asin), dict) else {}
                    entry.update(fetched)
                    cache[asin] = entry
                    changed = True
                except Exception as exc:
                    warnings.append(f"{asin} BSR 在线采集失败：{type(exc).__name__}")
            if changed:
                write_json_atomic(cache_path, cache)
    for f in facts:
        point = cache.get(f["asin"], {}).get(f["month"], {})
        f.update(bsr=number(point.get("大类BSR_月均")), bsr_days=number(point.get("覆盖天数")))
    log(f"月均 BSR 匹配 {sum(f['bsr'] is not None for f in facts)}/{len(facts)} 条")
