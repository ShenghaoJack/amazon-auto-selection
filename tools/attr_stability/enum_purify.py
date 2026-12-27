"""跨类目通用的复杂枚举/多选词表检测与净化（零类目硬编码词）。

职责：
1. `inspect_enum_vocab`：从单一真源检测复杂 enum/multi_enum 词表的 4 类跨类目结构问题：
   - 词表膨胀（允许值过多）
   - 同义后缀冗余（同词干 + 通用结构后缀重复）
   - 混入数量/档位词（如 单/双/三模式、三档可调 与具体模式混排）
   - 跨属性维度串味（枚举值包含同表其他枚举属性的取值）
2. `clean_enum_values_deterministic`：无 LLM 时的确定性安全预清洗（合并严格同义后缀、
   按同表数量属性剥离纯数量/档位词，并将被合并变体记入 `value_aliases`）。
3. `purify_complex_enum_attrs`：仅对被检出的少数复杂 enum/multi_enum 属性触发 1 轮
   跨类目通用 LLM 词表净化（携带全表兄弟属性清单以剔除串味维度、合并同义词、生成排除边界），
   经 `validate_hint_schema` 校验后回写 `hint_schema` 并机械重渲染 `hint`/`hint_short`；
   LLM 不可用或失败时平滑降级到确定性清洗，绝不阻断流程。
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any, Callable, Mapping, Sequence

_RESERVED_VALUES = frozenset({"未明确", "不适用", "未知", "无数据", "不确定"})
_BOOL_VALUES = frozenset({"是", "否"})
_GENERIC_SIBLING_TOKENS = frozenset({
    "无", "有", "支持", "不支持", "内置", "外置", "手动", "自动",
    "标准", "通用", "默认", "其他", "其它", "普通", "常规", "复合",
    "单层", "双层", "多层", "一体", "分体", "固定", "可调", "便携",
    "迷你", "小型", "中型", "大型", "黑色", "白色", "灰色", "银色",
    "红色", "蓝色", "绿色", "黄色", "粉色", "棕色", "透明",
})

# 通用数量/档位词（零类目词）
_COUNT_LEVEL_TOKEN_RE = re.compile(
    r"^(?:"
    r"\d+\s*[种档级](?:模式|可调|可切换)?"
    r"|[单双二两三四五六七八九十多][\u4e00-\u9fff]?(?:模式|档|级)(?:可调|可切换)?"
    r"|多档(?:可调|调节|模式)?"
    r"|\d+\s*[-~～]\s*\d+\s*[种档级]"
    r")$"
)

# 通用枚举结构后缀（用于同义后缀冗余检测与确定性去重）
_DETECT_SYN_SUFFIX_RE = re.compile(r"(?:模式|方式|设计|类型|方案|式|型|流|款)$")
_SAFE_DEDUPE_SUFFIX_RE = re.compile(r"(?:模式|方式|设计|类型|式|型|款)$")

# 触发 LLM 净化的词表上限阈值；definition_review 告警阈值保持 18
PURIFY_VALUE_LIMIT = 12
REVIEW_VALUE_LIMIT = 18
PURIFY_TARGET_MAX = 12

ENUM_PURIFY_PROMPT = """你是跨类目商品属性词表架构师。下面给出：
1. 【全表兄弟属性清单】：当前类目中已经独立存在的全部属性及其取值范围；
2. 【待净化的复杂枚举属性】：被质检发现存在「词表膨胀 / 同义词重复 / 维度混杂 / 与兄弟属性串味」的枚举或多选属性。

请对每个待净化属性做**严格的单一维度词表净化**（跨类目通用，不改属性名，不新增属性）：
1. **锁定单一正交维度**：只保留严格属于该属性名所指**核心维度**的取值；
2. **剔除串味到兄弟属性的值**：凡是属于【全表兄弟属性清单】中其他属性维度的值（例如供电方式、模式/档位数量、安装位置、材质、尺寸重量等），一律从本属性取值中剔除；
3. **剔除营销/性能形容词与数量汇总词**：去掉“静音/低功耗/高端/省电/耐用”等性能评价词，以及“双模式/三模式/三档可调/2种”等数量汇总词（除非本属性本身就是数量/档位属性）；
4. **合并同义表达**：同义或仅后缀不同的变体（如 X式 / X模式 / X流 / 持续X / 连续X）合并为 **1 个最简洁规范的中文词**，并将常见被合并的同义原词写入 `value_aliases`（映射为规范词）；
5. **精简规模与开放性判定**：
   - `allowed_values` 控制在 **4~10 个**最具代表性的规范值（最多不超过 12 个）；严禁包含「未明确 / 未知 / 不适用 / 是 / 否」；
   - 若该维度在现实商品中天然存在较多长尾新方案，设 `"open_vocab": true`（仅作参考取值，允许标注器记录新的规范技术/类型词）；若为固定小集合，设 `"open_vocab": false`；
6. **写清正向范围与负向排除边界（`guidance`）**：用 1 句简明中文说明「本列仅记录什么；**不记录**哪些已由其他列覆盖或无关的维度（如不记供电方式/数量/性能形容词）」，防止下游标注器再次污染。

严格输出 JSON（不要输出任何额外解释）：
{
  "purified": [
    {
      "name": "与输入完全一致的属性名",
      "kind": "enum 或 multi_enum",
      "allowed_values": ["规范值1", "规范值2"],
      "open_vocab": false,
      "value_aliases": {"被合并同义词": "规范值1"},
      "guidance": "仅记...，不记...，多值用顿号分隔（如多选），未明确填未明确"
    }
  ]
}
"""


def extract_enum_values(attr: Mapping[str, Any]) -> list[str]:
    """从属性对象的 `hint_schema` 或 `hint` 中提取枚举允许值（去除保留标记）。"""
    hs = attr.get("hint_schema")
    raw_vals: list[str] = []
    if isinstance(hs, Mapping):
        kind = str(hs.get("kind") or "").strip()
        if kind in ("enum", "multi_enum"):
            sub = hs.get(kind)
            if isinstance(sub, Mapping) and isinstance(sub.get("allowed_values"), list):
                raw_vals = [str(v).strip() for v in sub["allowed_values"] if str(v or "").strip()]
    if not raw_vals:
        hint = str(attr.get("hint") or "").strip()
        m = re.search(r"(?:参考取值|典型取值|取值|选项)\s*[:：]\s*([^；;。\n]+)", hint)
        if m:
            raw_vals = [
                re.split(r"[（(]", v.strip())[0].strip()
                for v in re.split(r"[/｜|、,，]+", m.group(1))
                if v.strip()
            ]
    out: list[str] = []
    for v in raw_vals:
        if v and v not in _RESERVED_VALUES and v not in ("无",) and v not in out:
            out.append(v)
    return out


def _is_enum_like_attr(attr: Mapping[str, Any]) -> bool:
    name = str(attr.get("name") or "").strip()
    if not name or name.startswith("是否"):
        return False
    hs = attr.get("hint_schema")
    if isinstance(hs, Mapping):
        return str(hs.get("kind") or "").strip() in ("enum", "multi_enum")
    hint = str(attr.get("hint") or "").strip()
    if re.search(r"形态\s*[:：]\s*(?:布尔|是否|数值|文本|尺寸原样)", hint):
        return False
    return bool(re.search(r"形态\s*[:：]\s*(?:单选|多选)", hint) or extract_enum_values(attr))


def _is_count_like_attr_name(name: str) -> bool:
    return bool(re.search(r"(?:数量|个数|件数|档位数?|级数|层数|头数|口数|杯数)$", str(name or "").strip()))


_GENERIC_ATTR_SUFFIXES = frozenset({
    "方式", "模式", "类型", "设计", "功能", "方案", "结构", "系统", "配置", "特性", "特点",
})


def _same_domain_sibling(name_a: str, name_b: str) -> bool:
    """判断两个属性名是否属于同一子域（如 主体材质↔接触材质、过滤介质类型↔过滤技术方案），避免误判串味。"""
    if len(name_a) >= 2 and len(name_b) >= 2:
        if name_a[:2] == name_b[:2]:
            return True
        if name_a[-2:] == name_b[-2:] and name_a[-2:] not in _GENERIC_ATTR_SUFFIXES:
            return True
    return False


def _find_sibling_bleed(
    attr: Mapping[str, Any],
    allowed: Sequence[str],
    sibling_attrs: Sequence[Mapping[str, Any]] | None,
) -> list[tuple[str, str]]:
    """检测本属性枚举值是否包含了同表其他正交枚举属性的取值（跨属性维度串味）。

    返回 `[(被污染取值, 来源兄弟属性名), ...]`。
    """
    if not sibling_attrs or not allowed:
        return []
    self_name = str(attr.get("name") or "").strip()
    sib_tokens: list[tuple[str, str]] = []
    for sib in sibling_attrs:
        if not isinstance(sib, Mapping):
            continue
        snm = str(sib.get("name") or "").strip()
        if not snm or snm == self_name or snm.startswith("是否"):
            continue
        if _same_domain_sibling(self_name, snm):
            continue
        if not _is_enum_like_attr(sib):
            continue
        for sv in extract_enum_values(sib):
            if len(sv) < 2 or sv in _GENERIC_SIBLING_TOKENS or sv in _BOOL_VALUES:
                continue
            sib_tokens.append((sv, snm))
    if not sib_tokens:
        return []

    hits: list[tuple[str, str]] = []
    seen_vals: set[str] = set()
    for v in allowed:
        if v in seen_vals or v in _GENERIC_SIBLING_TOKENS:
            continue
        for sv, snm in sib_tokens:
            if v == sv or (len(v) > len(sv) and sv in v):
                hits.append((v, snm))
                seen_vals.add(v)
                break
    return hits


def inspect_enum_vocab(
    attr: Mapping[str, Any],
    sibling_attrs: Sequence[Mapping[str, Any]] | None = None,
    *,
    bloat_threshold: int = REVIEW_VALUE_LIMIT,
) -> dict[str, Any]:
    """跨类目检测单个 enum/multi_enum 属性的词表质量问题。

    返回 `{flagged, reasons, allowed, dup_groups, count_vals, sibling_bleed}`。
    """
    name = str(attr.get("name") or "").strip()
    if not _is_enum_like_attr(attr):
        return {
            "flagged": False,
            "reasons": [],
            "allowed": [],
            "dup_groups": [],
            "count_vals": [],
            "sibling_bleed": [],
        }
    allowed = extract_enum_values(attr)
    if not allowed:
        return {
            "flagged": False,
            "reasons": [],
            "allowed": [],
            "dup_groups": [],
            "count_vals": [],
            "sibling_bleed": [],
        }

    reasons: list[str] = []
    if len(allowed) > bloat_threshold:
        reasons.append(f"允许值过多（{len(allowed)} 个）")

    # 1. 同义后缀重复（零类目词）
    stem_map: dict[str, list[str]] = {}
    for v in allowed:
        stem = _DETECT_SYN_SUFFIX_RE.sub("", v).strip()
        if len(stem) >= 2:
            stem_map.setdefault(stem, []).append(v)
    dup_groups = [sorted(set(vs)) for vs in stem_map.values() if len(set(vs)) >= 2]
    if dup_groups:
        sample = "、".join("/".join(g[:3]) for g in dup_groups[:3])
        reasons.append(f"存在同义后缀重复（如 {sample}）")

    # 2. 混入数量/档位词（非数量类属性）
    count_vals: list[str] = []
    if not _is_count_like_attr_name(name):
        count_vals = [v for v in allowed if _COUNT_LEVEL_TOKEN_RE.match(v)]
        non_count = [v for v in allowed if not _COUNT_LEVEL_TOKEN_RE.match(v)]
        if count_vals and len(non_count) >= 2:
            reasons.append(f"混入模式/档位数量词（{'/'.join(count_vals[:4])}）")

    # 3. 与兄弟属性维度串味（仅当命中 ≥2 个值，避免偶发单字巧合误报）
    bleed = _find_sibling_bleed(attr, allowed, sibling_attrs)
    if len(bleed) >= 2:
        by_sib: dict[str, list[str]] = {}
        for val, snm in bleed:
            by_sib.setdefault(snm, []).append(val)
        parts = [f"{snm}({'/'.join(vs[:3])})" for snm, vs in list(by_sib.items())[:2]]
        reasons.append(f"疑似混入其他属性维度（{'、'.join(parts)}）")

    return {
        "flagged": bool(reasons),
        "reasons": reasons,
        "allowed": allowed,
        "dup_groups": dup_groups,
        "count_vals": count_vals,
        "sibling_bleed": bleed,
    }


def dedupe_enum_values_deterministic(
    values: Sequence[str],
) -> tuple[list[str], dict[str, str]]:
    """确定性轻量去重：合并仅通用结构后缀不同的同义变体，返回 `(cleaned_values, value_aliases)`。"""
    cleaned: list[str] = []
    aliases: dict[str, str] = {}
    stem_to_canon: dict[str, str] = {}
    seen: set[str] = set()

    for raw in values or ():
        v = str(raw or "").strip()
        if not v or v in seen:
            continue
        seen.add(v)
        if v in _RESERVED_VALUES or v in ("无",):
            cleaned.append(v)
            continue
        stem = _SAFE_DEDUPE_SUFFIX_RE.sub("", v).strip()
        if len(stem) >= 2 and stem in stem_to_canon:
            canon = stem_to_canon[stem]
            if v != canon:
                aliases[v] = canon
            continue
        cleaned.append(v)
        if len(stem) >= 2 and stem not in stem_to_canon:
            stem_to_canon[stem] = v
    return cleaned, aliases


def clean_enum_values_deterministic(
    values: Sequence[str],
    *,
    attr_name: str = "",
    sibling_attrs: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[str], dict[str, str]]:
    """无 LLM 时的确定性安全清洗：后缀去重 + 剥离混入的数量/档位词（保留原值安全底线）。"""
    deduped, aliases = dedupe_enum_values_deterministic(values)
    if not deduped:
        return [], aliases
    if not _is_count_like_attr_name(attr_name):
        non_count = [v for v in deduped if not _COUNT_LEVEL_TOKEN_RE.match(v)]
        if len(non_count) >= 2 and len(non_count) < len(deduped):
            deduped = non_count
    # 若存在 ≥2 个明确串味到同一兄弟属性的值，且剥离后仍保留 ≥2 个有效值，则剥离串味值
    if sibling_attrs and len(deduped) >= 4:
        bleed = _find_sibling_bleed({"name": attr_name, "hint": ""}, deduped, sibling_attrs)
        if len(bleed) >= 2:
            bleed_set = {v for v, _ in bleed}
            kept = [v for v in deduped if v not in bleed_set]
            if len(kept) >= 2:
                deduped = kept
    return deduped, aliases


def _apply_purified_to_attr(
    attr: dict[str, Any],
    *,
    kind: str,
    allowed_values: list[str],
    open_vocab: bool,
    value_aliases: Mapping[str, str] | None,
    guidance: str | None,
) -> dict[str, Any] | None:
    """将净化结果回写到 `attr["hint_schema"]` 并机械重渲染 `hint`/`hint_short`，校验不通过返回 None。"""
    from tools.attr_stability.hint_schema import (
        render_hint,
        render_hint_short,
        validate_hint_schema,
    )

    cand = copy.deepcopy(attr)
    hs = cand.get("hint_schema")
    if not isinstance(hs, dict):
        return None

    clean_vals: list[str] = []
    for raw in allowed_values:
        v = str(raw or "").strip()
        if not v or v in _RESERVED_VALUES or v in _BOOL_VALUES or v in clean_vals:
            continue
        clean_vals.append(v)
    if not clean_vals or len(clean_vals) > PURIFY_TARGET_MAX:
        return None

    target_kind = kind if kind in ("enum", "multi_enum") else str(hs.get("kind") or "enum")
    if target_kind not in ("enum", "multi_enum"):
        return None

    old_sub = hs.get(str(hs.get("kind") or "")) if isinstance(hs.get(str(hs.get("kind") or "")), dict) else {}
    merged_aliases = dict(old_sub.get("value_aliases") or {})
    for k, v in (value_aliases or {}).items():
        ks, vs = str(k or "").strip(), str(v or "").strip()
        if ks and vs and ks != vs and vs in clean_vals:
            merged_aliases[ks] = vs

    hs["kind"] = target_kind
    hs["shape_raw"] = "多选" if target_kind == "multi_enum" else "单选"
    if guidance and str(guidance).strip():
        hs["guidance"] = str(guidance).strip()[:160]
    hs.pop("enum", None)
    hs.pop("multi_enum", None)

    if target_kind == "enum":
        hs["enum"] = {
            "allowed_values": clean_vals,
            "open_vocab": bool(open_vocab),
            "value_aliases": merged_aliases,
        }
    else:
        hs["multi_enum"] = {
            "allowed_values": clean_vals,
            "open_vocab": bool(open_vocab),
            "separator": str(old_sub.get("separator") or "、"),
            "ordered": True,
            "canonical_order": list(clean_vals),
            "dedupe": True,
            "max_items": old_sub.get("max_items"),
            "value_aliases": merged_aliases,
        }

    if validate_hint_schema(hs):
        return None

    cand["hint_schema"] = hs
    rendered = render_hint(cand)
    if rendered:
        cand["hint"] = rendered
    rendered_short = render_hint_short(cand)
    if rendered_short:
        cand["hint_short"] = rendered_short
    return cand


def _build_purify_prompt(
    flagged_items: Sequence[tuple[dict[str, Any], dict[str, Any]]],
    all_attrs: Sequence[Mapping[str, Any]],
    cat_name: str,
) -> str:
    sib_lines: list[str] = []
    for a in all_attrs:
        nm = str(a.get("name") or "").strip()
        if not nm:
            continue
        hs = a.get("hint_schema") if isinstance(a.get("hint_schema"), Mapping) else {}
        kind = str(hs.get("kind") or ("bool" if nm.startswith("是否") else "text"))
        vals = extract_enum_values(a)[:8]
        val_txt = f" | 取值: {'/'.join(vals)}" if vals else ""
        sib_lines.append(f"- {nm} ({kind}){val_txt}")

    target_payload = []
    for attr, info in flagged_items:
        hs = attr.get("hint_schema") if isinstance(attr.get("hint_schema"), Mapping) else {}
        target_payload.append({
            "name": str(attr.get("name") or "").strip(),
            "kind": str(hs.get("kind") or "enum"),
            "reasons": info.get("reasons") or [],
            "current_allowed_values": info.get("allowed") or [],
            "current_hint": str(attr.get("hint") or "").strip()[:320],
        })

    parts = [ENUM_PURIFY_PROMPT]
    if cat_name:
        parts.append(f"类目：{cat_name}")
    parts.append("【全表兄弟属性清单】\n" + "\n".join(sib_lines))
    parts.append("【待净化的复杂枚举属性】\n" + json.dumps(target_payload, ensure_ascii=False, indent=2))
    return "\n\n".join(parts)


def purify_complex_enum_attrs(
    attrs: list[dict[str, Any]],
    llm: Any = None,
    *,
    cat_name: str = "",
    bloat_threshold: int = PURIFY_VALUE_LIMIT,
    log: Callable[[str], None] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """对被质检标记的复杂 enum/multi_enum 属性执行跨类目词表净化。

    - 跳过人工创建或人工修改过的属性（`source == "manual"` / `modified == True`）；
    - 无问题属性零开销跳过；
    - 优先 1 次批量 LLM 净化；LLM 不可用/失败/返回非法时自动降级到确定性安全清洗；
    - 返回 `(new_attrs, audit_records)`。
    """
    _emit = log or (lambda _m: None)
    out = [copy.deepcopy(a) if isinstance(a, dict) else a for a in (attrs or [])]
    flagged: list[tuple[int, dict[str, Any], dict[str, Any]]] = []

    for idx, a in enumerate(out):
        if not isinstance(a, dict):
            continue
        if a.get("source") == "manual" or a.get("modified"):
            continue
        hs = a.get("hint_schema")
        if not isinstance(hs, dict) or str(hs.get("kind") or "") not in ("enum", "multi_enum"):
            continue
        info = inspect_enum_vocab(a, out, bloat_threshold=bloat_threshold)
        if info["flagged"]:
            flagged.append((idx, a, info))

    if not flagged:
        return out, []

    llm_by_name: dict[str, dict[str, Any]] = {}
    if llm is not None:
        prompt = _build_purify_prompt([(a, info) for _idx, a, info in flagged], out, cat_name)
        try:
            res = llm.chat_json(prompt, temperature=0.0, max_tokens=2500)
            rows = res.get("purified") if isinstance(res, dict) else None
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict) and str(row.get("name") or "").strip():
                        llm_by_name[str(row["name"]).strip()] = row
        except Exception as exc:  # noqa: BLE001
            _emit(f"⚠ 复杂枚举词表 LLM 净化失败，降级为确定性清洗: {exc}")

    audit: list[dict[str, Any]] = []
    for idx, a, info in flagged:
        nm = str(a.get("name") or "").strip()
        hs = a.get("hint_schema") or {}
        orig_kind = str(hs.get("kind") or "enum")
        orig_sub = hs.get(orig_kind) if isinstance(hs.get(orig_kind), dict) else {}
        orig_vals = list(orig_sub.get("allowed_values") or [])
        orig_open = bool(orig_sub.get("open_vocab", False))

        updated: dict[str, Any] | None = None
        mode = ""

        row = llm_by_name.get(nm)
        if isinstance(row, dict) and isinstance(row.get("allowed_values"), list):
            updated = _apply_purified_to_attr(
                a,
                kind=str(row.get("kind") or orig_kind).strip(),
                allowed_values=row["allowed_values"],
                open_vocab=bool(row.get("open_vocab", orig_open)),
                value_aliases=row.get("value_aliases") if isinstance(row.get("value_aliases"), Mapping) else None,
                guidance=str(row.get("guidance") or "").strip() or None,
            )
            if updated is not None:
                mode = "llm"

        if updated is None:
            det_vals, det_aliases = clean_enum_values_deterministic(
                orig_vals, attr_name=nm, sibling_attrs=out,
            )
            if det_vals and det_vals != orig_vals:
                det_open = orig_open or len(det_vals) > PURIFY_TARGET_MAX
                capped_vals = det_vals[:PURIFY_TARGET_MAX]
                updated = _apply_purified_to_attr(
                    a,
                    kind=orig_kind,
                    allowed_values=capped_vals,
                    open_vocab=det_open,
                    value_aliases=det_aliases,
                    guidance=None,
                )
                if updated is not None:
                    mode = "deterministic"

        if updated is not None:
            new_kind = str((updated.get("hint_schema") or {}).get("kind") or orig_kind)
            new_vals = list(((updated.get("hint_schema") or {}).get(new_kind) or {}).get("allowed_values") or [])
            out[idx] = updated
            audit.append({
                "属性": nm,
                "方式": mode,
                "原取值数": len(orig_vals),
                "净化后取值数": len(new_vals),
                "原因": "；".join(info.get("reasons") or []),
            })
            _emit(
                f"枚举词表净化({mode}): {nm} {len(orig_vals)} → {len(new_vals)} 个取值"
                f"（{'；'.join(info.get('reasons') or [])}）"
            )

    return out, audit
