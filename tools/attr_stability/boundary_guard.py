# -*- coding: utf-8 -*-
"""步骤 16/17 负向边界、残缺五点护栏与数值/单位确定性硬校验。

单一真源模块，供 Step 16（规则串味扫描）、Step 17（输入文本体检回补、标注后
负向边界拦截、残缺文本防误判否定、数值/单位硬校验）与单测共同调用。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from .numeric_values import normalize_numeric
from .unknowns import is_unknown

# 明确属于"否定/无此配置"的典型值；五点截断/缺失时禁止从"未提及"推断这些值
_NEGATIVE_VALUES = frozenset({
    "否", "无", "不支持", "不具备", "无联网", "无联网（纯按键或重力式）",
    "无需电源", "无识别", "无内置电池", "无过滤", "无摄像头", "无APP",
})
# 依据中出现这些词说明模型是在从"没提到"推断否定
_ABSENCE_BASIS_RE = re.compile(
    r"(?:未提及|未说明|未标明|未标注|无相关|未找到|未出现|没有提到|未见|未描述|未写|默认|缺少描述|信息不足|无描述)",
    re.I,
)
# 依据中出现这些词说明原文确实显式写了否定/无该配置
_EXPLICIT_NEG_BASIS_RE = re.compile(
    r"(?:\bno\s+(?:wi-?fi|app|bluetooth|camera|battery|power|electricity|cord|plug|sensor|lid|lock|filter|scale)\b"
    r"|\bwithout\s+(?:wi-?fi|app|bluetooth|camera|battery|power|electricity|cord|plug)\b"
    r"|\b(?:non-?electric|gravity|manual|unpowered|cordless|not\s+included|does\s+not|doesn't|no\s+electricity|no\s+batteries)\b"
    r"|(?:重力|纯按键|无需插电|无需电源|不用电|不带|不含|无WiFi|不支持|非电动))",
    re.I,
)
_TERMINAL_PUNCT = set(".!?。！？;；\"'”’）)")
_PURE_NUM_RE = re.compile(r"^\s*[-+]?\d+(?:[.,]\d+)?(?:\s*[-~–—至]\s*[-+]?\d+(?:[.,]\d+)?)?\s*$")


def normalize_exclude_keywords(raw: Any) -> list[str]:
    """将 spec 中的 exclude_keywords 规整为去重非空字符串列表。"""
    if not raw:
        return []
    if isinstance(raw, str):
        parts = re.split(r"[,，;；、|\n]+", raw)
    elif isinstance(raw, Sequence) and not isinstance(raw, (bytes, bytearray)):
        parts = [str(x or "") for x in raw]
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        s = p.strip()
        if not s:
            continue
        low = s.lower()
        if low not in seen:
            seen.add(low)
            out.append(s)
    return out


def _matches_exclude_kw(token: str, keywords: Sequence[str]) -> str:
    """检查单个取值 token 是否命中任一负向排除关键词，命中则返回该关键词。"""
    tok = str(token or "").strip()
    if not tok or not keywords:
        return ""
    tok_low = tok.lower()
    for kw in keywords:
        k = str(kw or "").strip()
        if not k:
            continue
        k_low = k.lower()
        # 纯 ASCII 短词（如 "in" / "oz" / "L" / "W"）走独立词边界（不跨 / 误杀 L/min）
        if k_low.isascii() and len(k_low) <= 3 and k_low.isalpha():
            if re.search(rf"(?<![a-z0-9/]){re.escape(k_low)}(?![a-z0-9/])", tok_low):
                return k
        elif k_low in tok_low:
            return k
    return ""


def _safe_exclude_keywords_for_attr(spec_attr: Mapping[str, Any]) -> list[str]:
    """过滤掉布尔属性以及与本属性自身 hint 典型取值冲突的宽泛排除词，防止误杀合法值。"""
    name = str(spec_attr.get("name") or "").strip()
    if not name or name.startswith("是否"):
        return []
    raw_kws = normalize_exclude_keywords(spec_attr.get("exclude_keywords"))
    if not raw_kws:
        return []
    hint = str(spec_attr.get("hint") or "")
    # 提取 hint 中「典型取值」段（截断在括号/分号/句号前）用于检测自冲突
    m = re.search(r"典型取值[:：]?\s*([^（(。\n；;]+)", hint)
    typical_part = m.group(1) if m else ""
    typical_tokens = [t.strip() for t in re.split(r"[/｜|、,，]+", typical_part) if t.strip()]
    safe: list[str] = []
    for kw in raw_kws:
        if kw == name or kw.startswith("是否"):
            continue
        if typical_tokens and any(_matches_exclude_kw(tok, [kw]) for tok in typical_tokens):
            continue
        safe.append(kw)
    return safe


def audit_rules_pollution(
    spec_attrs: Sequence[Mapping[str, Any]],
    rules_doc: dict[str, Any] | None,
    *,
    remove_polluted: bool = False,
) -> dict[str, Any]:
    """静态扫描 rules.json 受控值是否命中自身 exclude_keywords 或与其他属性受控值串味。

    - remove_polluted=True 时，自动移除命中本属性 `exclude_keywords` 的脏受控值；
    - 跨属性受控值重叠（未配置 exclude_keywords 时）仅作告警记录，避免误删合法共享词（如「塑料」）。
    """
    if not isinstance(rules_doc, dict):
        return {"excluded_hits": [], "cross_overlaps": [], "removed_count": 0}
    spec_by_name = {
        str(a.get("name") or "").strip(): a
        for a in (spec_attrs or [])
        if isinstance(a, Mapping) and str(a.get("name") or "").strip()
    }
    raw_attrs = rules_doc.get("attributes")
    if isinstance(raw_attrs, list):
        entries = [(str(a.get("name") or "").strip(), a) for a in raw_attrs if isinstance(a, dict)]
    elif isinstance(raw_attrs, dict):
        entries = [(str(k).strip(), v) for k, v in raw_attrs.items() if isinstance(v, dict)]
    else:
        entries = []

    excluded_hits: list[dict[str, str]] = []
    removed_count = 0
    enum_values_by_attr: dict[str, list[str]] = {}

    for name, entry in entries:
        params = entry.get("params") if isinstance(entry.get("params"), dict) else {}
        vals = params.get("values") if isinstance(params.get("values"), list) else []
        if not vals:
            continue
        spec_a = spec_by_name.get(name) or {}
        ex_kws = _safe_exclude_keywords_for_attr(spec_a)
        kept: list[Any] = []
        for v in vals:
            sv = str(v or "").strip()
            if not sv or is_unknown(sv):
                kept.append(v)
                continue
            hit_kw = _matches_exclude_kw(sv, ex_kws)
            if hit_kw:
                excluded_hits.append({"attribute": name, "value": sv, "keyword": hit_kw})
                if remove_polluted:
                    removed_count += 1
                    continue
            kept.append(v)
        if remove_polluted and len(kept) != len(vals):
            params["values"] = kept
        enum_values_by_attr[name] = [
            str(x).strip() for x in kept
            if str(x or "").strip() and not is_unknown(str(x))
            and str(x).strip() not in ("是", "否", "无", "不适用")
        ]

    # 检测跨属性完全相同的受控值（排除极短通用词如 1/2/3）
    val_to_attrs: dict[str, list[str]] = {}
    for attr_name, vlist in enum_values_by_attr.items():
        for sv in vlist:
            if len(sv) >= 3 and not _PURE_NUM_RE.fullmatch(sv):
                val_to_attrs.setdefault(sv, []).append(attr_name)
    cross_overlaps = [
        {"value": sv, "attributes": attrs}
        for sv, attrs in sorted(val_to_attrs.items())
        if len(attrs) >= 2
    ]
    return {
        "excluded_hits": excluded_hits,
        "cross_overlaps": cross_overlaps,
        "removed_count": removed_count,
    }


def enforce_negative_boundaries(
    deliverable: Sequence[dict[str, Any]],
    spec_attrs: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """标注后确定性负向边界拦截：命中 exclude_keywords 的 token 自动剥离或置为未明确。"""
    kw_by_attr: dict[str, list[str]] = {}
    for a in (spec_attrs or []):
        if not isinstance(a, Mapping):
            continue
        name = str(a.get("name") or "").strip()
        kws = _safe_exclude_keywords_for_attr(a)
        if name and kws:
            kw_by_attr[name] = kws
    if not kw_by_attr or not deliverable:
        return []

    intercepted: list[dict[str, Any]] = []
    for row in deliverable:
        if not isinstance(row, dict):
            continue
        attrs = row.get("attributes")
        if not isinstance(attrs, dict):
            continue
        xl_row = row.get("xl_row")
        for name, kws in kw_by_attr.items():
            raw = str(attrs.get(name) or "").strip()
            if not raw or is_unknown(raw):
                continue
            tokens = [t.strip() for t in raw.split("、") if t.strip()]
            kept: list[str] = []
            dropped: list[tuple[str, str]] = []
            for tok in tokens:
                hit = _matches_exclude_kw(tok, kws)
                if hit:
                    dropped.append((tok, hit))
                else:
                    kept.append(tok)
            if not dropped:
                continue
            new_val = "、".join(kept) if kept else "未明确"
            attrs[name] = new_val
            if new_val == "未明确":
                attrs[f"{name}_来源"] = ""
            old_basis = str(attrs.get(f"{name}_依据") or "").strip()
            note = "负向边界拦截(%s)" % "、".join(f"{t}命中「{k}」" for t, k in dropped)
            attrs[f"{name}_依据"] = f"{old_basis}；{note}" if old_basis else note
            intercepted.append({
                "xl_row": xl_row,
                "attribute": name,
                "before": raw,
                "after": new_val,
                "hits": [{"token": t, "keyword": k} for t, k in dropped],
            })
    return intercepted


def is_bullets_incomplete(text: Any) -> tuple[bool, str]:
    """判断五点描述是否为空或在 ~400 字处被硬截断。"""
    s = str(text or "").strip()
    if not s:
        return True, "empty"
    n = len(s)
    if n in (399, 400):
        return True, "truncated_400"
    if 395 <= n <= 405 and s[-1] not in _TERMINAL_PUNCT:
        return True, "truncated_400"
    return False, ""


def _extract_bullets_text(val: Any) -> str:
    if isinstance(val, list):
        return " | ".join(str(x).strip() for x in val if str(x or "").strip())
    return str(val or "").strip()


def _read_full_bullets_from_cat_root(cat_root: str | os.PathLike[str]) -> dict[str, str]:
    """从同类目所有本地完整文本源采集 ASIN/父ASIN -> 最长五点描述。"""
    root = Path(cat_root)
    best: dict[str, str] = {}

    def _offer(asin: Any, text: Any) -> None:
        a = str(asin or "").strip().upper()
        t = _extract_bullets_text(text)
        if not a or not t:
            return
        if len(t) > len(best.get(a, "")):
            best[a] = t

    # 1. JSONL 文本源（兼容旧目录 10_竞品抓取/results.jsonl 与根目录实际产物及 14.3 核验断点）
    jsonl_sources: list[Path] = [root / "10_竞品抓取" / "results.jsonl"]
    if root.is_dir():
        for pat in (
            "*-results.jsonl",
            "*-variant-texts.jsonl",
            "*-dual-details.jsonl",
            "*-dual-details-filtered.jsonl",
        ):
            jsonl_sources.extend(sorted(root.glob(pat)))
    jsonl_sources.append(root / "14_品牌扩搜月度拆分" / "verify_checkpoint.jsonl")

    seen_jsonl: set[Path] = set()
    for jpath in jsonl_sources:
        if not jpath.is_file():
            continue
        rj = jpath.resolve()
        if rj in seen_jsonl:
            continue
        seen_jsonl.add(rj)
        try:
            with jpath.open(encoding="utf-8-sig", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    bullets = obj.get("五点描述") or obj.get("bullets") or obj.get("about_this_item")
                    if not bullets:
                        continue
                    for key in ("变体ASIN", "variant_asin", "asin", "ASIN", "request_asin", "page_selected_asin"):
                        if obj.get(key):
                            _offer(obj.get(key), bullets)
                    for key in ("父ASIN", "parent_asin"):
                        if obj.get(key):
                            _offer(obj.get(key), bullets)
        except OSError:
            pass

    # 2. Excel 文本源：根目录 *-父项变体明细.xlsx 与 14_流量拆分/流量拆分数据-需人工补充.xlsx
    xlsx_sources: list[tuple[Path, tuple[str, ...]]] = []
    if root.is_dir():
        for p in sorted(root.glob("*-父项变体明细.xlsx")):
            xlsx_sources.append((p, ("变体明细",)))
    s14 = root / "14_流量拆分" / "流量拆分数据-需人工补充.xlsx"
    xlsx_sources.append((s14, ("AI已补充", "原始表")))

    for xpath, preferred_sheets in xlsx_sources:
        if not xpath.is_file():
            continue
        try:
            import openpyxl
            wb = openpyxl.load_workbook(xpath, read_only=True, data_only=True)
            try:
                sheet_names = [s for s in preferred_sheets if s in wb.sheetnames]
                if not sheet_names and wb.sheetnames and xpath != s14:
                    sheet_names = [wb.sheetnames[0]]
                for sname in sheet_names:
                    it = wb[sname].iter_rows(values_only=True)
                    hdr = [str(h or "").strip() for h in next(it, ())]
                    if "五点描述" not in hdr:
                        continue
                    bi = hdr.index("五点描述")
                    ai = hdr.index("变体ASIN") if "变体ASIN" in hdr else (hdr.index("ASIN") if "ASIN" in hdr else -1)
                    pi = hdr.index("父ASIN") if "父ASIN" in hdr else -1
                    if ai < 0 and pi < 0:
                        continue
                    for r in it:
                        b = r[bi] if bi < len(r) else ""
                        if ai >= 0 and ai < len(r):
                            _offer(r[ai], b)
                        if pi >= 0 and pi < len(r):
                            _offer(r[pi], b)
            finally:
                wb.close()
        except Exception:  # noqa: BLE001
            pass

    return best


def backfill_incomplete_bullets(
    rows: Sequence[dict[str, Any]],
    cat_root: str | os.PathLike[str] | None = None,
    fetcher=None,
) -> dict[str, Any]:
    """检测并尝试从本地完整文本源（及可选在线 fetcher）回补空五点/400字截断五点。"""
    empty_before = 0
    truncated_before = 0
    need_fix: list[tuple[dict[str, Any], str]] = []
    for r in (rows or []):
        if not isinstance(r, dict):
            continue
        inc, reason = is_bullets_incomplete(r.get("五点描述"))
        if inc:
            if reason == "empty":
                empty_before += 1
            else:
                truncated_before += 1
            need_fix.append((r, reason))

    backfilled = 0
    if need_fix and cat_root:
        pool = _read_full_bullets_from_cat_root(cat_root)
        if pool:
            for r, _reason in need_fix:
                cur = str(r.get("五点描述") or "").strip()
                asin = str(r.get("变体ASIN") or r.get("ASIN") or "").strip().upper()
                parent = str(r.get("父ASIN") or "").strip().upper()
                cand = pool.get(asin) or pool.get(parent) or ""
                if cand and len(cand) > len(cur) and not is_bullets_incomplete(cand)[0]:
                    r["五点描述"] = cand
                    backfilled += 1

    online_backfilled = 0
    if callable(fetcher):
        fetched_cache: dict[str, str] = {}
        for r, _reason in need_fix:
            inc, _ = is_bullets_incomplete(r.get("五点描述"))
            if not inc:
                continue
            asin = str(r.get("变体ASIN") or r.get("ASIN") or "").strip().upper()
            if not asin:
                continue
            if asin not in fetched_cache:
                try:
                    fetched_cache[asin] = _extract_bullets_text(fetcher(asin))
                except Exception:  # noqa: BLE001
                    fetched_cache[asin] = ""
            cand = fetched_cache[asin]
            cur = str(r.get("五点描述") or "").strip()
            if cand and len(cand) > len(cur) and not is_bullets_incomplete(cand)[0]:
                r["五点描述"] = cand
                online_backfilled += 1

    still_incomplete: dict[int, str] = {}
    for r in (rows or []):
        if not isinstance(r, dict):
            continue
        inc, reason = is_bullets_incomplete(r.get("五点描述"))
        if inc and r.get("xl_row") is not None:
            still_incomplete[int(r["xl_row"])] = reason

    return {
        "empty_before": empty_before,
        "truncated_before": truncated_before,
        "backfilled": backfilled,
        "online_backfilled": online_backfilled,
        "still_incomplete": still_incomplete,
    }


def guard_incomplete_text_negatives(
    deliverable: Sequence[dict[str, Any]],
    incomplete_xl_rows: Mapping[int, str],
) -> list[dict[str, Any]]:
    """对五点缺失/截断行加护栏：禁止从“未提及”推断出否定/无配置值，降级为未明确。"""
    if not deliverable or not incomplete_xl_rows:
        return []
    guarded: list[dict[str, Any]] = []
    for row in deliverable:
        if not isinstance(row, dict):
            continue
        xl_row = row.get("xl_row")
        if xl_row is None or int(xl_row) not in incomplete_xl_rows:
            continue
        reason = incomplete_xl_rows[int(xl_row)]
        attrs = row.get("attributes")
        if not isinstance(attrs, dict):
            continue
        for k, v in list(attrs.items()):
            if k.endswith("_来源") or k.endswith("_依据"):
                continue
            sv = str(v or "").strip()
            if sv not in _NEGATIVE_VALUES:
                continue
            basis = str(attrs.get(f"{k}_依据") or "").strip()
            # 只有原文明确写出否定词（如 gravity / non-electric / no WiFi / 不支持）才放行；
            # 若依据为空或写的是“未提及/无相关描述”等缺省推断，一律降级为未明确
            if basis and _EXPLICIT_NEG_BASIS_RE.search(basis) and not _ABSENCE_BASIS_RE.search(basis):
                continue
            attrs[k] = "未明确"
            attrs[f"{k}_来源"] = ""
            tag = "五点截断" if reason == "truncated_400" else "五点为空"
            note = f"{tag}护栏：原值「{sv}」不得从残缺文本推断否定"
            attrs[f"{k}_依据"] = f"{basis}；{note}" if basis else note
            guarded.append({
                "xl_row": int(xl_row),
                "attribute": k,
                "reason": reason,
                "before": sv,
                "after": "未明确",
            })
    return guarded


def enforce_numeric_guard(
    deliverable: Sequence[dict[str, Any]],
    rules_attrs: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    clear_failed: bool = False,
    normalize_values: bool = False,
) -> dict[str, Any]:
    """对 numeric 规则属性执行确定性数值+单位硬校验（支持顿号多值如 `23cm、25cm`）。

    - 合法同物理量取值（如 `4L`、`10mm`、`6kg`、`0.35oz`、`23cm、25cm`）全部校验通过并保留原可读单位；
      若 `normalize_values=True`，则同时换算到 `params.unit`；
    - 解析失败的脏串（如 `1g精度`、`12 Portions/Meal`）：记录失败清单；若 `clear_failed=True` 且
      原值不是单纯缺单位的纯数字，自动拦截置为 `未明确`（多值时仅剥离非法项）并留痕。
    """
    numeric_params: dict[str, dict[str, Any]] = {}
    if isinstance(rules_attrs, Mapping):
        for name, spec in rules_attrs.items():
            if isinstance(spec, Mapping):
                rule_t = str(spec.get("rule") or spec.get("type") or "").strip().lower()
                params = spec.get("params") if isinstance(spec.get("params"), dict) else dict(spec)
            else:
                rule_t = str(getattr(spec, "type", "") or getattr(spec, "rule", "") or "").strip().lower()
                params = dict(getattr(spec, "params", None) or {})
                if not params.get("unit") and getattr(spec, "unit", ""):
                    params["unit"] = getattr(spec, "unit")
            if rule_t == "numeric" and params.get("unit"):
                numeric_params[str(name)] = params
    elif isinstance(rules_attrs, Sequence):
        for spec in rules_attrs:
            if not isinstance(spec, Mapping):
                continue
            name = str(spec.get("name") or "").strip()
            rule_t = str(spec.get("rule") or spec.get("type") or "").strip().lower()
            params = spec.get("params") if isinstance(spec.get("params"), dict) else {}
            if name and rule_t == "numeric" and params.get("unit"):
                numeric_params[name] = params

    normalized_cells: list[dict[str, Any]] = []
    failed_cells: list[dict[str, Any]] = []
    if not numeric_params or not deliverable:
        return {"normalized": normalized_cells, "failed": failed_cells}

    def _round_converted(norm_v: str, unit: str) -> str:
        if not unit or not norm_v.endswith(unit):
            return norm_v
        body = norm_v[:-len(unit)]
        if "-" not in body:
            try:
                fv = float(body)
                if abs(fv - round(fv, 2)) > 1e-9:
                    return f"{round(fv, 2):g}{unit}"
            except ValueError:
                pass
            return norm_v
        parts = body.split("-", 1)
        try:
            a, b = float(parts[0]), float(parts[1])
            if abs(a - round(a, 2)) > 1e-9 or abs(b - round(b, 2)) > 1e-9:
                return f"{round(a, 2):g}-{round(b, 2):g}{unit}"
        except ValueError:
            pass
        return norm_v

    for row in deliverable:
        if not isinstance(row, dict):
            continue
        attrs = row.get("attributes")
        if not isinstance(attrs, dict):
            continue
        xl_row = row.get("xl_row")
        for name, params in numeric_params.items():
            raw = str(attrs.get(name) or "").strip()
            if not raw or is_unknown(raw):
                continue
            unit = str(params.get("unit") or "")
            tokens = [t.strip() for t in raw.split("、") if t.strip()]
            kept_tokens: list[str] = []
            bad_tokens: list[str] = []
            any_norm = False
            for tok in tokens:
                norm_v, status = normalize_numeric(tok, params, preserve_target_format=True)
                if status in ("ok", "assumed"):
                    if normalize_values:
                        final_tok = _round_converted(norm_v, unit)
                        if final_tok != tok:
                            any_norm = True
                        kept_tokens.append(final_tok)
                    else:
                        kept_tokens.append(tok)
                else:
                    if clear_failed and not _PURE_NUM_RE.fullmatch(tok):
                        bad_tokens.append(tok)
                    else:
                        kept_tokens.append(tok)
                        bad_tokens.append(tok)

            if bad_tokens and clear_failed and not all(_PURE_NUM_RE.fullmatch(t) for t in bad_tokens):
                new_val = "、".join(kept_tokens) if kept_tokens else "未明确"
                attrs[name] = new_val
                if new_val == "未明确":
                    attrs[f"{name}_来源"] = ""
                old_basis = str(attrs.get(f"{name}_依据") or "").strip()
                note = f"数值/单位硬校验拦截(原值「{'、'.join(bad_tokens)}」不符合单位「{unit}」)"
                attrs[f"{name}_依据"] = f"{old_basis}；{note}" if old_basis else note
                failed_cells.append({
                    "xl_row": xl_row,
                    "attribute": name,
                    "before": raw,
                    "after": new_val,
                    "cleared": True,
                })
            elif bad_tokens:
                failed_cells.append({
                    "xl_row": xl_row,
                    "attribute": name,
                    "before": raw,
                    "after": raw,
                    "cleared": False,
                })
            elif any_norm:
                new_val = "、".join(kept_tokens)
                attrs[name] = new_val
                old_basis = str(attrs.get(f"{name}_依据") or "").strip()
                note = f"数值单位归一：{raw}→{new_val}"
                attrs[f"{name}_依据"] = f"{old_basis}；{note}" if old_basis else note
                normalized_cells.append({
                    "xl_row": xl_row,
                    "attribute": name,
                    "before": raw,
                    "after": new_val,
                    "status": "ok",
                })

    return {"normalized": normalized_cells, "failed": failed_cells}


def fill_unresolved_empty_to_unknown(
    deliverable: Sequence[dict[str, Any]],
    cells: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """终局防空兜底：将表决分歧仍留空 `""` 的交付格统一写为 `未明确` 并在 `_依据` 留痕，防止空串流入步骤 18/19。"""
    if not deliverable:
        return []
    filled: list[dict[str, Any]] = []
    for row in deliverable:
        if not isinstance(row, dict):
            continue
        attrs = row.get("attributes")
        if not isinstance(attrs, dict):
            continue
        xl_row = row.get("xl_row")
        for k, v in list(attrs.items()):
            if k.endswith("_来源") or k.endswith("_依据"):
                continue
            if str(v or "").strip() != "":
                continue
            cands: list[str] = []
            if cells and xl_row is not None:
                c = cells.get(f"{xl_row}|attr.{k}") or {}
                cands = [
                    str(g.get("value") or "").strip()
                    for g in (c.get("values") or [])
                    if str(g.get("value") or "").strip()
                ]
            attrs[k] = "未明确"
            attrs[f"{k}_来源"] = ""
            old_basis = str(attrs.get(f"{k}_依据") or "").strip()
            note = (
                f"表决分歧待复核(候选：{' / '.join(cands[:3])})"
                if cands else "空值防漏兜底：自动置为未明确"
            )
            attrs[f"{k}_依据"] = f"{old_basis}；{note}" if old_basis else note
            filled.append({
                "xl_row": xl_row,
                "attribute": k,
                "candidates": cands,
            })
    return filled

