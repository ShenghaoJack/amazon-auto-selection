"""全类目通用的「产品细分类型」后置全自动归类模块。

时机：步骤 18 所有四维属性标准化完成之后（回填扩搜月表之前）。
设计：两阶段全自动，不依赖任何写死类目规则：
  1. 归纳类目细分体系：汇总该类目标准化后的核心四维属性分布与高频组合，
     由大模型生成一套互斥、清晰、覆盖全量样本的二级「产品细分类型」清单及判定口径。
  2. 基于全量标准化属性逐条归类：由大模型严格按第 1 步确定的受控清单与互斥优先级，
     结合每个 ASIN 已标准化的全量四维属性（辅以标题）分批归类。

产物与幂等：
  结果原子落盘到 `<cat_root>/18_标准化/产品细分类型归类.json`，包含输入指纹、
  受控细分体系、逐条归类结果与分布统计；若输入属性未变化则直接复用缓存，不重复调用 LLM。
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .config import read_json, write_json_atomic

UNKNOWN_VALUES = frozenset({
    "", "未明确", "未知", "未提及", "不详", "待确认", "未分类", "不适用", "-", "NA", "N/A", "None",
})
META_ATTRS = frozenset({"产品类型", "产品细分类型"})
CACHE_FILENAME = "产品细分类型归类.json"
DEFAULT_BATCH_SIZE = 25
DEFAULT_WORKERS = 3


def _clean(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _is_known(value: Any) -> bool:
    return _clean(value) not in UNKNOWN_VALUES


def _effective_dims(dims: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in (dims or {}).items() if k not in META_ATTRS}


def _row_known_attrs(row: dict[str, Any], eff_dims: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k in eff_dims:
        v = _clean(row.get(k))
        if v not in UNKNOWN_VALUES:
            out[k] = v
    return out


def compute_fingerprint(
    cat_name: str,
    rows: dict[str, dict[str, Any]],
    dims: dict[str, str],
) -> str:
    """基于类目名、四维属性清单与每条 ASIN 的标准化属性值计算稳定指纹。"""
    eff_dims = _effective_dims(dims)
    payload = {
        "v": 1,
        "cat": _clean(cat_name),
        "dims": sorted(eff_dims.items()),
        "rows": [
            [asin, sorted(_row_known_attrs(rows[asin], eff_dims).items())]
            for asin in sorted(rows)
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def load_cached_assignments(
    cache_path: Path | None,
    fingerprint: str,
) -> dict[str, dict[str, str]] | None:
    """若缓存存在且输入指纹一致，返回 {asin: {'产品类型': ..., '产品细分类型': ...}}。"""
    if cache_path is None or not Path(cache_path).is_file():
        return None
    data = read_json(Path(cache_path), default=None)
    if not isinstance(data, dict) or data.get("input_fingerprint") != fingerprint:
        return None
    assignments = data.get("assignments")
    if not isinstance(assignments, dict) or not assignments:
        return None
    return assignments


def _summarize_category_attrs(
    rows: dict[str, dict[str, Any]],
    eff_dims: dict[str, str],
    unique_meta: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """汇总类目四维属性分布 + 高频属性组合样例，供阶段 1 归纳细分体系。"""
    total = len(rows) or 1
    attr_stats: list[dict[str, Any]] = []
    for k, dim in eff_dims.items():
        cnt = Counter()
        for r in rows.values():
            v = _clean(r.get(k))
            if v not in UNKNOWN_VALUES:
                cnt[v] += 1
        known = sum(cnt.values())
        if known == 0:
            continue
        attr_stats.append({
            "attr": k,
            "dim": dim,
            "coverage": round(known / total, 3),
            "top_values": [
                f"{val}({n})" for val, n in cnt.most_common(8)
            ],
        })
    attr_stats.sort(key=lambda x: (-x["coverage"], x["dim"], x["attr"]))

    # 选出区分度最高的非唯一属性构造组合签名，统计高频产品形态样例
    discriminative = [
        a["attr"] for a in attr_stats
        if a["coverage"] >= 0.08 and len(a["top_values"]) >= 2
    ][:14]
    combo_counter: Counter[tuple[tuple[str, str], ...]] = Counter()
    combo_sample: dict[tuple[tuple[str, str], ...], tuple[str, dict[str, str]]] = {}
    for asin in sorted(rows):
        known = _row_known_attrs(rows[asin], eff_dims)
        sig = tuple((k, known[k]) for k in discriminative if k in known)
        if not sig:
            continue
        combo_counter[sig] += 1
        if sig not in combo_sample:
            combo_sample[sig] = (asin, known)

    examples: list[dict[str, Any]] = []
    meta = unique_meta or {}
    for sig, n in combo_counter.most_common(25):
        asin, known = combo_sample[sig]
        title = _clean((meta.get(asin) or {}).get("标题") or (meta.get(asin) or {}).get("商品标题"))[:100]
        examples.append({
            "count": n,
            "sample_asin": asin,
            "sample_title": title,
            "attrs": dict(list(known.items())[:12]),
        })
    return attr_stats[:45], examples


def _build_taxonomy_prompt(
    cat_name: str,
    total_products: int,
    attr_stats: list[dict[str, Any]],
    examples: list[dict[str, Any]],
) -> str:
    stats_lines = [
        f"- [{a['dim']}] {a['attr']} (覆盖{round(a['coverage']*100)}%): " + "、".join(a["top_values"])
        for a in attr_stats
    ]
    example_lines = [
        f"- 样本数={e['count']} | 示例标题={e['sample_title'] or '无'} | 属性={json.dumps(e['attrs'], ensure_ascii=False)}"
        for e in examples
    ]
    return (
        f"你是资深跨境电商产品经理。请基于「{cat_name}」类目（共 {total_products} 个唯一产品变体）"
        "已经标准化完成的全量四维属性分布与高频组合样例，为该类目归纳一套**互斥、清晰、全覆盖**的"
        "二级「产品细分类型」分类体系。\n\n"
        "【划分原则（必须严格遵守）】\n"
        "1. 按产品的**核心功能、结构形态、核心技术方案或决定性材质路线**划分二级细分类型；\n"
        "2. **严禁**按品牌、颜色、外观款式、或单一容量/尺寸/件数档位（如 3L/5L、2件套/3件套）划分类型；\n"
        "3. 数量控制在 **3～12 个**，每个细分类型名称简洁、规范、符合中文行业习惯（如 4～12 个汉字）；\n"
        "4. 必须给出明确的**互斥优先级（priority 从 1 开始，数字越小优先级越高）**：\n"
        "   - 具备强特征/高阶技术或复合功能的类型优先级靠前；\n"
        "   - 基础通用款放在最后作为兜底类型；\n"
        "   - 特别注意：若某产品同时具备高阶/智能特征（如含手机APP/联网/特定驱动或材质），绝不能被误归入纯基础款；\n"
        "5. `criteria` 必须引用上方真实存在的**标准化属性名与取值**写清判定条件与排除边界；\n"
        "6. 每个细分类型同时给出对应的 `parent_type`（一级产品大类，可与 `name` 相同或为其上位大类）。\n\n"
        "【类目标准化四维属性分布】\n"
        + "\n".join(stats_lines)
        + "\n\n【高频属性组合样例】\n"
        + "\n".join(example_lines)
        + "\n\n请只输出一个 JSON 对象，格式如下：\n"
        "{\n"
        '  "taxonomy": [\n'
        "    {\n"
        '      "priority": 1,\n'
        '      "name": "二级产品细分类型名称",\n'
        '      "parent_type": "一级产品大类名称",\n'
        '      "criteria": "基于标准化属性组合的明确判定条件与互斥边界"\n'
        "    }\n"
        "  ]\n"
        "}\n"
    )


def _normalize_taxonomy(raw: Any) -> list[dict[str, Any]]:
    items = raw.get("taxonomy") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for idx, it in enumerate(items, 1):
        if not isinstance(it, dict):
            continue
        name = _clean(it.get("name"))
        if not name or name in UNKNOWN_VALUES or name in seen:
            continue
        seen.add(name)
        parent = _clean(it.get("parent_type")) or name
        criteria = _clean(it.get("criteria"))
        try:
            prio = int(it.get("priority") or idx)
        except (TypeError, ValueError):
            prio = idx
        out.append({
            "priority": prio,
            "name": name,
            "parent_type": parent,
            "criteria": criteria,
        })
    out.sort(key=lambda x: (x["priority"], x["name"]))
    return out


def _build_classify_prompt(
    cat_name: str,
    taxonomy: list[dict[str, Any]],
    batch_items: list[dict[str, Any]],
) -> str:
    tax_lines = [
        f"{t['priority']}. 【{t['name']}】（大类：{t['parent_type']}）— 判定口径：{t['criteria']}"
        for t in taxonomy
    ]
    allowed = "、".join(t["name"] for t in taxonomy)
    item_lines = [
        json.dumps(it, ensure_ascii=False)
        for it in batch_items
    ]
    return (
        f"你是资深产品分类专家。请将以下「{cat_name}」类目的产品，严格按照下方受控「产品细分类型」"
        "清单与优先级进行单选归类。\n\n"
        "【受控产品细分类型清单（按互斥优先级从高到低）】\n"
        + "\n".join(tax_lines)
        + "\n\n【归类规则】\n"
        f"1. 每个 ASIN 只能从受控清单中选择**完全一致的一个名称**（可选值：{allowed}）；\n"
        "2. 严格以该 ASIN 已标准化的四维属性为主、标题为辅；若同时命中多个类型，选**优先级数字更小**的那一个；\n"
        "3. 严禁自造新名称；只有当属性和标题信息完全不足以判断任何产品形态时，才填 \"未明确\"；\n"
        "4. 返回 JSON 对象，key 为 ASIN，value 为对应的产品细分类型名称。\n\n"
        "【待归类产品】\n"
        + "\n".join(item_lines)
        + '\n\n请只输出 JSON 对象，格式：{"ASIN1": "细分类型名称", "ASIN2": "细分类型名称"}'
    )


def _match_allowed(value: str, allowed_names: list[str]) -> str:
    v = _clean(value)
    if not v or v in UNKNOWN_VALUES:
        return "未明确"
    if v in allowed_names:
        return v
    low = re.sub(r"\s+", "", v).casefold()
    for name in allowed_names:
        if re.sub(r"\s+", "", name).casefold() == low:
            return name
    return ""


def _classify_batch(
    llm: Any,
    cat_name: str,
    taxonomy: list[dict[str, Any]],
    batch_items: list[dict[str, Any]],
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """对单批 ASIN 做归类，返回 (成功映射 {asin: subtype}, 需要重试的项列表)。"""
    allowed = [t["name"] for t in taxonomy]
    prompt = _build_classify_prompt(cat_name, taxonomy, batch_items)
    resp = llm.chat_json(prompt, temperature=0.0, max_tokens=2000)
    mapping: dict[str, Any] = {}
    if isinstance(resp, dict):
        if isinstance(resp.get("assignments"), dict):
            mapping = resp["assignments"]
        elif isinstance(resp.get("results"), list):
            for entry in resp["results"]:
                if isinstance(entry, dict) and entry.get("asin"):
                    mapping[str(entry["asin"]).strip().upper()] = entry.get("subtype") or entry.get("name")
        else:
            mapping = {str(k).strip().upper(): v for k, v in resp.items()}
    ok: dict[str, str] = {}
    retry: list[dict[str, Any]] = []
    for item in batch_items:
        asin = item["asin"]
        raw_val = mapping.get(asin)
        if isinstance(raw_val, dict):
            raw_val = raw_val.get("产品细分类型") or raw_val.get("subtype") or raw_val.get("name")
        matched = _match_allowed(_clean(raw_val), allowed) if raw_val is not None else ""
        if matched:
            ok[asin] = matched
        else:
            retry.append(item)
    return ok, retry


def classify_subtypes(
    cat_name: str,
    rows: dict[str, dict[str, Any]],
    dims: dict[str, str],
    *,
    unique_meta: dict[str, dict[str, Any]] | None = None,
    llm: Any = None,
    cache_path: Path | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    workers: int = DEFAULT_WORKERS,
    log: Callable[[str], None] | None = None,
) -> dict[str, dict[str, str]]:
    """全类目通用、全自动两阶段归纳与归类「产品细分类型」。

    - 若命中有效缓存（输入指纹一致），直接复用；
    - 未传 `llm` 且无缓存时返回空字典（由调用方保留既有值，兼容离线/单测模式）；
    - 传入 `llm` 时执行：阶段1 归纳细分体系 -> 阶段2 分批归类（非法/漏判自动降批重试）-> 写缓存。
    """
    emit = log or (lambda _msg: None)
    eff_dims = _effective_dims(dims)
    if not rows or not eff_dims:
        return {}

    fp = compute_fingerprint(cat_name, rows, eff_dims)
    cached = load_cached_assignments(cache_path, fp)
    if cached is not None:
        emit(f"产品细分类型归类: 命中缓存({len(cached)} 条, 指纹一致)")
        return cached

    if llm is None:
        return {}

    # 阶段 1: 归纳全类目受控二级细分类型体系
    attr_stats, examples = _summarize_category_attrs(rows, eff_dims, unique_meta)
    if not attr_stats:
        return {}

    tax_prompt = _build_taxonomy_prompt(cat_name, len(rows), attr_stats, examples)
    tax_raw = llm.chat_json(tax_prompt, temperature=0.1, max_tokens=2500)
    taxonomy = _normalize_taxonomy(tax_raw)
    if not taxonomy:
        raise ValueError(f"产品细分类型体系归纳失败: LLM 未返回有效 taxonomy ({cat_name})")
    parent_by_name = {t["name"]: t["parent_type"] for t in taxonomy}
    emit(
        f"产品细分类型体系归纳完成({len(taxonomy)} 类): "
        + " / ".join(t["name"] for t in taxonomy)
    )

    # 准备阶段 2 逐条输入（全量标准化非空四维属性 + 精简标题）
    meta = unique_meta or {}
    items: list[dict[str, Any]] = []
    for asin in sorted(rows):
        known = _row_known_attrs(rows[asin], eff_dims)
        title = _clean((meta.get(asin) or {}).get("标题") or (meta.get(asin) or {}).get("商品标题"))[:120]
        entry: dict[str, Any] = {"asin": asin, "attrs": known}
        if title:
            entry["title"] = title
        items.append(entry)

    # 阶段 2: 并发分批归类 + 失败降批重试
    bs = max(1, int(batch_size or DEFAULT_BATCH_SIZE))
    batches = [items[i:i + bs] for i in range(0, len(items), bs)]
    resolved: dict[str, str] = {}
    pending_retry: list[dict[str, Any]] = []

    max_w = max(1, min(int(workers or 1), len(batches)))
    if max_w == 1:
        for batch in batches:
            ok, retry = _classify_batch(llm, cat_name, taxonomy, batch)
            resolved.update(ok)
            pending_retry.extend(retry)
    else:
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            futs = [pool.submit(_classify_batch, llm, cat_name, taxonomy, b) for b in batches]
            for fut in as_completed(futs):
                ok, retry = fut.result()
                resolved.update(ok)
                pending_retry.extend(retry)

    # 降批重试漏判/非受控值
    if pending_retry:
        emit(f"产品细分类型归类: {len(pending_retry)} 条待降批重试")
        small_bs = max(1, min(8, bs // 3 or 1))
        for i in range(0, len(pending_retry), small_bs):
            sub_batch = pending_retry[i:i + small_bs]
            try:
                ok, still = _classify_batch(llm, cat_name, taxonomy, sub_batch)
                resolved.update(ok)
                for miss in still:
                    resolved[miss["asin"]] = "未明确"
            except Exception:
                for miss in sub_batch:
                    resolved[miss["asin"]] = "未明确"

    assignments: dict[str, dict[str, str]] = {}
    dist = Counter()
    for asin in sorted(rows):
        sub = resolved.get(asin) or "未明确"
        parent = parent_by_name.get(sub, "未明确" if sub == "未明确" else sub)
        assignments[asin] = {"产品类型": parent, "产品细分类型": sub}
        dist[sub] += 1

    emit(
        f"产品细分类型归类完成({len(assignments)} 条): "
        + "、".join(f"{k}({v})" for k, v in dist.most_common())
    )

    if cache_path is not None:
        record = {
            "version": 1,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "cat": cat_name,
            "input_fingerprint": fp,
            "taxonomy": taxonomy,
            "stats": dict(dist.most_common()),
            "assignments": assignments,
        }
        write_json_atomic(Path(cache_path), record)

    return assignments
