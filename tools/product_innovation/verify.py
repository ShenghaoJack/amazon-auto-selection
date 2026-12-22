"""步骤19后置 AI 定向核验（方案 A）：仅对「待补对照证据」的老品对照 ASIN 用主图/附图+文本复核，过滤文案省略伪创新。"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import openpyxl

from tools.brand_monthly_split.config import write_json_atomic

URL_RE = re.compile(r"https?://[^\s,;\"'<>]+")
PSEUDO_LEVEL = "伪创新(老品已具备)"
VERDICT_PSEUDO = "伪创新(老品普遍具备)"
VERDICT_CONFIRMED = "核验通过(老品不具备)"
VERDICT_PARTIAL = "部分老品具备"
VERDICT_UNSEEN = "图文均未见"


def _split_urls(raw: Any, limit: int = 7) -> list[str]:
    if not raw:
        return []
    seen: list[str] = []
    for u in URL_RE.findall(str(raw)):
        if u not in seen:
            seen.append(u)
            if len(seen) >= limit:
                break
    return seen


def _load_unique_media(source: Path) -> dict[str, dict[str, Any]]:
    """读取标准化交付表「唯一ASIN属性汇总」中的标题/五点/参数与主图附图链接（不含 A+）。"""
    wb = openpyxl.load_workbook(source, read_only=True, data_only=True)
    try:
        if "唯一ASIN属性汇总" not in wb.sheetnames:
            return {}
        ws = wb["唯一ASIN属性汇总"]
        it = ws.iter_rows(values_only=True)
        first = list(next(it, ()))
        # 兼容单行表头与双行(维度+列名)表头
        if "变体ASIN" in [str(c or "").strip() for c in first]:
            hdr = [str(c or "").strip() for c in first]
        else:
            hdr = [str(c or "").strip() for c in next(it, ())]
        if "变体ASIN" not in hdr:
            return {}
        idx = {name: i for i, name in enumerate(hdr)}
        out: dict[str, dict[str, Any]] = {}
        for row in it:
            if not any(row):
                continue
            asin = str(row[idx["变体ASIN"]] or "").strip().upper()
            if not asin:
                continue
            def _g(col: str) -> str:
                ci = idx.get(col)
                return str(row[ci] or "").strip() if ci is not None and ci < len(row) else ""
            out[asin] = {
                "title": (_g("标题") or _g("商品标题"))[:300],
                "bullets": _g("五点描述")[:900],
                "params": _g("详细参数")[:600],
                "urls": _split_urls(_g("图片链接") or _g("主图"), limit=7),
            }
        return out
    finally:
        wb.close()


def _load_cache(path: Path | None) -> dict[str, dict[str, Any]]:
    if not path or not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _cache_key(asin: str, attr: str, value: str) -> str:
    return f"{asin.upper()}|{attr}|{value}"


def _verify_one_asin(llm: Any, asin: str, media: dict[str, Any], queries: list[dict[str, str]]) -> dict[str, Any]:
    from core.llm import extract_json

    urls = list(media.get("urls") or [])
    q_lines = [
        f"{i}. 属性「{q['attr']}」：新品方案为「{q['value']}」，原标注为「{q['old_val']}」"
        for i, q in enumerate(queries, 1)
    ]
    prompt = (
        "你是严谨的亚马逊商品结构与功能核验专家。请仔细查看提供的商品图片（主图与附图）及商品文本，"
        "逐项核验该老品 ASIN 是否真实具备以下属性/方案。\n\n"
        "【核心规则】\n"
        "1. 只能基于你实际在图片或文本中看到的证据作答，禁止臆测。\n"
        "2. 对于「是否*」类属性：图片/文本明确显示具备→verdict写\"是\"；明确显示不具备或结构上互斥"
        "（例如单碗结构无双碗间距、纯重力干粮款无冰袋等）→写\"否\"且matches_new=false；图文确实完全看不出也没提→写\"图文均未见\"且matches_new=null。\n"
        "3. 对于非布尔属性：写出你在图文看到的实际值（如\"单仓\"、\"单碗\"、\"D型电池\"等）；若与新品方案明显冲突则matches_new=false；图文均未见则写\"图文均未见\"且matches_new=null。\n"
        "4. matches_new：该老品是否与「新品方案」相同/已具备该能力（true / false / null）。\n\n"
        f"【老品 ASIN】{asin}\n"
        f"【标题】{media.get('title', '')}\n"
        f"【五点描述】{media.get('bullets', '')}\n"
        f"【详细参数】{media.get('params', '')}\n\n"
        "【待核验属性清单】\n" + "\n".join(q_lines) + "\n\n"
        "请只输出严格 JSON，不要 markdown 代码块外多余文字：\n"
        '{"results": [{"attr": "属性名", "verdict": "是/否/具体值/图文均未见", "matches_new": true, "source": "主图附图/文本/均未见", "evidence": "25字以内客观依据"}]}'
    )
    try:
        if urls and hasattr(llm, "vision"):
            raw = llm.vision(prompt, urls, temperature=0.1, max_tokens=1200, detail="low")
        elif hasattr(llm, "chat_json"):
            raw = llm.chat_json(prompt, temperature=0.1, max_tokens=1200)
        else:
            raw = llm.chat(prompt, temperature=0.1, max_tokens=1200)
        parsed = extract_json(raw) if isinstance(raw, str) else raw
        res_list = parsed.get("results", []) if isinstance(parsed, dict) else []
        return {"ok": True, "results": res_list}
    except Exception as exc:  # noqa: BLE001 — 核验失败不阻断步骤19主交付
        return {"ok": False, "error": str(exc)[:180], "results": []}


def verify_pending_deltas(
    source: Path,
    deltas: list[dict[str, Any]],
    *,
    llm: Any = None,
    cache_path: Path | None = None,
    log=print,
    max_workers: int = 6,
) -> dict[str, int]:
    """对 deltas 中 level=='待补对照证据' 的未明确老品对照做 AI 定向核验（主图/附图 + 文本）。

    支持磁盘缓存：离线重跑（llm=None）时若缓存命中也会自动回填核验结论，不发起网络请求。
    原地更新 deltas 的 ai_verify / ai_evidence / ai_stats，并将实锤伪创新的 level 降级为「伪创新(老品已具备)」。
    """
    targets = [d for d in deltas if d.get("needs_peer_verify") or d.get("level") == "待补对照证据"]
    stats = {"targets": len(targets), "asins_called": 0, "cache_hits": 0, "pseudo": 0, "confirmed": 0, "partial": 0, "unseen": 0}
    if not targets:
        return stats

    cache = _load_cache(cache_path)
    missing_by_asin: dict[str, dict[tuple[str, str], dict[str, str]]] = defaultdict(dict)
    for item in targets:
        attr, val = str(item.get("attr") or ""), str(item.get("value") or "")
        for ex in item.get("examples") or []:
            for peer in ex.get("peers") or []:
                pasin = str(peer.get("asin") or "").strip().upper()
                old_val = str(peer.get("value") or "未明确").strip() or "未明确"
                if not pasin or old_val not in ("未明确", "", "—"):
                    continue
                if _cache_key(pasin, attr, val) in cache:
                    stats["cache_hits"] += 1
                else:
                    missing_by_asin[pasin][(attr, val)] = {"attr": attr, "value": val, "old_val": old_val}

    dirty_cache = False
    if missing_by_asin and llm is not None:
        media_by_asin = _load_unique_media(Path(source))
        if log:
            log(f"步骤19 AI定向核验：{len(targets)} 项待补对照证据，需在线核验 {len(missing_by_asin)} 个老品对照 ASIN（仅主图/附图+文本）")
        with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(missing_by_asin)))) as pool:
            futs = {
                pool.submit(_verify_one_asin, llm, asin, media_by_asin.get(asin, {}), list(qs.values())): (asin, qs)
                for asin, qs in missing_by_asin.items()
            }
            for fut in as_completed(futs):
                asin, qs = futs[fut]
                stats["asins_called"] += 1
                res = fut.result()
                if not res.get("ok"):
                    if log:
                        log(f"  [AI核验跳过] {asin}: {res.get('error', '')}")
                    continue
                by_attr = {str(r.get("attr") or "").strip(): r for r in res.get("results") or [] if isinstance(r, dict)}
                for (attr, val) in qs:
                    hit = by_attr.get(attr)
                    if hit:
                        cache[_cache_key(asin, attr, val)] = {
                            "verdict": str(hit.get("verdict") or "图文均未见"),
                            "matches_new": hit.get("matches_new"),
                            "source": str(hit.get("source") or ""),
                            "evidence": str(hit.get("evidence") or "")[:60],
                        }
                        dirty_cache = True
        if dirty_cache and cache_path is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            write_json_atomic(cache_path, cache)

    # 回填每条待补对照证据的核验结果
    for item in targets:
        attr, val = str(item.get("attr") or ""), str(item.get("value") or "")
        seen_p: set[str] = set()
        yes_n = no_n = unk_n = 0
        pos_notes: list[str] = []
        neg_notes: list[str] = []
        for ex in item.get("examples") or []:
            for peer in ex.get("peers") or []:
                pasin = str(peer.get("asin") or "").strip().upper()
                old_val = str(peer.get("value") or "未明确").strip() or "未明确"
                if not pasin or pasin in seen_p or old_val not in ("未明确", "", "—"):
                    continue
                seen_p.add(pasin)
                hit = cache.get(_cache_key(pasin, attr, val))
                if not hit:
                    continue
                m = hit.get("matches_new")
                ev = f"{pasin}:{hit.get('verdict', '')}" + (f"({hit['evidence']})" if hit.get("evidence") else "")
                if m is True:
                    yes_n += 1
                    pos_notes.append(ev)
                elif m is False:
                    no_n += 1
                    neg_notes.append(ev)
                else:
                    unk_n += 1

        checked = yes_n + no_n + unk_n
        if checked == 0:
            continue

        if yes_n >= max(2, (yes_n + no_n) * 0.5) and yes_n > 0:
            verdict = VERDICT_PSEUDO
            item["level"] = PSEUDO_LEVEL
            stats["pseudo"] += 1
            ev_txt = f"核验{yes_n}/{checked}老品已具备：" + "；".join(pos_notes[:2])
        elif no_n >= max(2, checked * 0.5) and yes_n == 0:
            verdict = VERDICT_CONFIRMED
            stats["confirmed"] += 1
            ev_txt = f"核验{no_n}/{checked}老品不具备：" + "；".join(neg_notes[:2])
        elif yes_n > 0 or no_n > 0:
            verdict = VERDICT_PARTIAL
            stats["partial"] += 1
            parts = []
            if yes_n:
                parts.append(f"具备{yes_n}(" + "；".join(pos_notes[:1]) + ")")
            if no_n:
                parts.append(f"不具备{no_n}(" + "；".join(neg_notes[:1]) + ")")
            if unk_n:
                parts.append(f"未见{unk_n}")
            ev_txt = "，".join(parts)
        else:
            verdict = VERDICT_UNSEEN
            stats["unseen"] += 1
            ev_txt = f"抽核{checked}个老品主图/附图及文本均未见"

        item["ai_verify"] = verdict
        item["ai_evidence"] = ev_txt
        item["ai_stats"] = {"checked": checked, "match": yes_n, "not_match": no_n, "unseen": unk_n}

    if log and (stats["asins_called"] or stats["cache_hits"]):
        log(
            f"步骤19 AI定向核验完成：共核验 {stats['targets']} 项 "
            f"(在线 {stats['asins_called']} ASIN / 缓存 {stats['cache_hits']}) → "
            f"剔除伪创新 {stats['pseudo']} 项、确认不具备 {stats['confirmed']} 项、"
            f"部分具备 {stats['partial']} 项、仍未见 {stats['unseen']} 项"
        )
    return stats
