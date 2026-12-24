"""14.3 商品身份与父子体核验：复用步骤10解析能力，结合步骤02 product_scope 核验身份、品牌与相关性。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Callable

from steps._filtering import match_hard_accessory_pattern
from tools.brand_monthly_split.config import (
    norm_asin,
    normalize_product_scope,
    now_iso,
    write_csv,
    write_json_atomic,
)


def _norm_brand(b: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(b or "").lower())


def _brands_match(page_brand: str, target_brand: str) -> bool:
    p = _norm_brand(page_brand)
    t = _norm_brand(target_brand)
    if not p or not t:
        return False
    return p == t or (len(t) >= 3 and (t in p or p in t))


def _parse_html_snapshot(html: str, request_asin: str) -> dict:
    """复用步骤10的 HTML 解析能力，抽取父ASIN/子ASIN列表/标题/五点/品牌/图片/A+。"""
    from steps.step10_variants import _extract_aplus_images, _extract_page_brand, _extract_text_fields, parse_variants

    parent, variants, _labels, gallery = parse_variants(html, request_asin)
    title, bullets, main_img = _extract_text_fields(html)
    aplus = _extract_aplus_images(html)
    images = [str(u).strip() for u in (gallery or []) if str(u).strip()]
    if main_img and main_img not in images:
        images.insert(0, main_img)
    page_brand = _extract_page_brand(html)
    m_cur = re.search(r'"currentAsin"\s*:\s*"([A-Z0-9]{10})"', html)
    selected_asin = norm_asin(m_cur.group(1)) if m_cur else norm_asin(request_asin)
    is_haul = bool(re.search(r"\bAmazon\s+Haul\b", html, re.I))
    return {
        "page_selected_asin": selected_asin,
        "parent_asin": norm_asin(parent),
        "child_asins": [norm_asin(x) for x in (variants or []) if norm_asin(x)],
        "title": title,
        "bullets": bullets or [],
        "page_brand": page_brand,
        "main_image": main_img or (images[0] if images else ""),
        "image_urls": ", ".join(images),
        "aplus_images": ";".join(str(u).strip() for u in (aplus or []) if str(u).strip()),
        "status_code": 200,
        "is_haul": is_haul,
    }


def check_relevance_detail(title: str, bullets_text: str, scope: dict) -> tuple[str, str, bool]:
    """依据步骤02 filter-<CAT>-prompt.json 与共享通用配件句式进行相关性初筛（返回 action, reason, is_hard_pattern）。"""
    tl = title.lower()
    bl = bullets_text.lower()
    combined = f"{tl} {bl}"

    # 1. 纯替换件/适配某主机的硬配件句式（复用 steps._filtering 单一真源）：无需再问大模型，直接硬排除
    acc_label = match_hard_accessory_pattern(title or "")
    if acc_label:
        return "exclude", f"命中通用配件/替换件句式: {acc_label}", True

    # 2. 步骤02词表排除项：无大模型时直接排除；开启大模型时交由大模型结合上下文语义复核（避免误杀自带配件/摄像头的主机）
    for term in scope.get("hard_exclude") or []:
        if term in tl:
            return "exclude", f"命中硬排除词: {term}", False
    for term in scope.get("accessories") or []:
        if term in tl:
            return "exclude", f"命中配件词: {term}", False
    for term in scope.get("consumables") or []:
        if term in tl:
            return "exclude", f"命中耗材词: {term}", False

    rel_title = scope.get("related_title") or []
    rel_bullets = scope.get("related_bullets") or []
    if rel_title or rel_bullets:
        hit_t = any(term in tl for term in rel_title)
        hit_b = any(term in combined for term in rel_bullets)
        if hit_t or hit_b:
            return "keep", "命中类目相关关键词", False
        return "review", "未命中相关标题/卖点词，待复核相关性", False
    return "keep", "未配置过滤词表，默认保留", False


def check_relevance(title: str, bullets_text: str, scope: dict) -> tuple[str, str]:
    """依据步骤02 filter-<CAT>-prompt.json 与通用配件句式进行相关性初筛（零类目硬编码）。"""
    act, reason, _is_hard = check_relevance_detail(title, bullets_text, scope)
    return act, reason


_check_relevance = check_relevance


def verify_candidate_record(
    candidate: dict,
    *,
    product_scope: dict | None = None,
    target_brands: list[str] | None = None,
    page_snapshot: dict | None = None,
    llm_reviewer: Callable[[dict], dict] | None = None,
) -> dict:
    """对单条候选 ASIN 做身份、品牌、相关性与父子体核验。"""
    scope = normalize_product_scope(product_scope)
    input_asin = norm_asin(candidate.get("asin") or candidate.get("input_asin"))
    target_brand = str(candidate.get("brand_query") or "").strip()
    if not target_brand and candidate.get("matched_brands"):
        mb = candidate["matched_brands"]
        if isinstance(mb, str):
            target_brand = next((x.strip() for x in mb.split(";") if x.strip()), "")
        elif isinstance(mb, (list, tuple)):
            target_brand = str(mb[0]).strip()
    allowed_norm = {_norm_brand(b) for b in (target_brands or []) if _norm_brand(b)}

    snap = dict(page_snapshot or {})
    if snap.get("html") and "child_asins" not in snap:
        parsed = _parse_html_snapshot(str(snap["html"]), input_asin)
        parsed.update({k: v for k, v in snap.items() if k != "html" and v not in (None, "", [])})
        snap = parsed

    status_code = snap.get("status_code")
    is_haul = bool(snap.get("is_haul"))
    page_selected_asin = norm_asin(snap.get("page_selected_asin") or input_asin)
    parent_asin = norm_asin(snap.get("parent_asin") or candidate.get("parent_asin") or page_selected_asin)
    title = str(snap.get("title") or candidate.get("title") or "").strip()
    bullets_raw = snap.get("bullets") or candidate.get("bullets") or []
    bullets = bullets_raw if isinstance(bullets_raw, list) else [str(bullets_raw)]
    bullets_text = " | ".join(str(x).strip() for x in bullets if str(x).strip())
    from steps.step10_variants import _clean_page_brand
    page_brand = _clean_page_brand(snap.get("page_brand") or candidate.get("page_brand") or "")

    raw_imgs = snap.get("image_urls") or snap.get("images") or candidate.get("image_urls") or ""
    if isinstance(raw_imgs, (list, tuple)):
        img_list = [str(u).strip() for u in raw_imgs if str(u).strip()]
    else:
        img_list = [u for u in (x.strip() for x in re.split(r"[,;\s]+", str(raw_imgs))) if u]
    main_image = str(snap.get("main_image") or candidate.get("main_image") or (img_list[0] if img_list else "")).strip()
    if main_image and main_image not in img_list:
        img_list.insert(0, main_image)
    image_urls = ", ".join(img_list)

    raw_aplus = snap.get("aplus_images") or candidate.get("aplus_images") or ""
    if isinstance(raw_aplus, (list, tuple)):
        aplus_images = ";".join(str(u).strip() for u in raw_aplus if str(u).strip())
    else:
        aplus_images = ";".join(u for u in (x.strip() for x in re.split(r"[;,\s]+", str(raw_aplus))) if u)

    child_asins: list[str] = []
    raw_children = snap.get("child_asins") or []
    if isinstance(raw_children, str):
        raw_children = [x.strip() for x in raw_children.split(";") if x.strip()]
    for c in raw_children:
        cn = norm_asin(c)
        if cn and cn not in child_asins:
            child_asins.append(cn)
    if not child_asins and page_selected_asin:
        child_asins = [page_selected_asin]

    asin_reselected = bool(input_asin and page_selected_asin and page_selected_asin != input_asin)
    flags: list[str] = []
    status = "verified"
    reasons: list[str] = []

    if status_code in (404, 410) or bool(snap.get("unavailable")):
        status = "excluded"
        flags.append("404_unavailable")
        reasons.append(f"页面不可访问(status={status_code or 'unavailable'})")

    if is_haul:
        status = "excluded"
        flags.append("haul")
        reasons.append("Amazon Haul 商品，按范围排除")

    if asin_reselected:
        flags.append("页面改选")
        if status != "excluded":
            status = "review"
        reasons.append(f"页面改选: 输入 {input_asin} → 实际选中 {page_selected_asin}")

    # 品牌核验：以页面品牌证据为主，不得仅凭搜索词推断
    brand_conflict = False
    brand_missing = False
    if not page_brand:
        brand_missing = True
        flags.append("brand_missing")
        if status == "verified":
            status = "review"
        reasons.append("页面品牌缺失，待人工复核")
    else:
        if target_brand:
            if not _brands_match(page_brand, target_brand):
                if allowed_norm and _norm_brand(page_brand) in allowed_norm:
                    pass
                else:
                    brand_conflict = True
        elif allowed_norm and _norm_brand(page_brand) not in allowed_norm:
            brand_conflict = True

        if brand_conflict:
            flags.append("brand_conflict")
            status = "excluded" if target_brand or allowed_norm else "review"
            reasons.append(f"非目标品牌冲突: 页面品牌「{page_brand}」≠ 目标「{target_brand or ','.join(target_brands or [])}」")

    # 产品相关性
    rel_action, rel_reason, _rel_hard_pattern = check_relevance_detail(title, bullets_text, scope)
    # 文本词表命中是相关性疑点，不直接作为最终排除结论；有 LLM 时交由其复核。
    if rel_action == "exclude":
        flags.append("irrelevant_or_accessory")
        if status != "excluded":
            status = "review"  # 文本规则只提疑点，最终由 LLM 或人工复核。
        reasons.append(rel_reason)
    elif rel_action == "review":
        flags.append("relevance_review")
        if status == "verified":
            status = "review"
        reasons.append(rel_reason)

    # 五点提到范围排除参考词、标题未提及，仅是待核查提示；标题不必罗列所有功能。
    bullet_only_scope_terms: list[str] = []
    if title and bullets_text:
        title_l, bullets_l = title.lower(), bullets_text.lower()
        for raw_term in scope.get("hard_exclude") or []:
            term = str(raw_term or "").strip()
            term_l = term.lower()
            if term_l and term_l in bullets_l and term_l not in title_l and term not in bullet_only_scope_terms:
                bullet_only_scope_terms.append(term)
        if bullet_only_scope_terms:
            flags.append("scope_term_bullets_only")
            if status == "verified":
                status = "review"
            reasons.append(
                "五点提及范围排除参考词、标题未提及（仅作疑点，需语义复核）: "
                + ", ".join(bullet_only_scope_terms)
            )

    rule_hints: list[str] = []
    if rel_action in ("exclude", "review") and rel_reason:
        rule_hints.append(rel_reason)
    if bullet_only_scope_terms:
        rule_hints.append(
            "五点出现而标题未提及的参考词: " + ", ".join(bullet_only_scope_terms)
            + "；这是疑点提示，不代表标题与五点矛盾"
        )

    hard_locked = any(
        f in flags for f in ("404_unavailable", "haul", "页面改选", "brand_conflict", "brand_missing")
    )

    record = {
        "input_asin": input_asin,
        "page_selected_asin": page_selected_asin,
        "asin": page_selected_asin or input_asin,
        "asin_reselected": asin_reselected,
        "parent_asin": parent_asin,
        "child_asins": child_asins,
        "relation_source": snap.get("relation_source") or ("step10_html" if page_snapshot else "expand_record"),
        "target_brand": target_brand,
        "page_brand": page_brand,
        "title": title,
        "bullets": bullets_text,
        "main_image": main_image,
        "image_urls": image_urls,
        "aplus_images": aplus_images,
        "highlights": str(snap.get("highlights") or candidate.get("highlights") or "").strip(),
        "category_path": str(snap.get("category_path") or candidate.get("category_path") or "").strip(),
        "status": status,
        "flags": flags,
        "reason": "；".join(reasons) if reasons else "身份与相关性核验通过",
        "llm_decision": "",
        "llm_reason": "",
        "source_time": str(snap.get("fetched_at") or candidate.get("query_time") or now_iso()),
        "monthly_sales": candidate.get("monthly_sales"),
        "child_sales_tier": candidate.get("child_sales_tier", ""),
        "listed_date_raw": snap.get("listed_date_raw") or candidate.get("listed_date_raw", ""),
        "price": snap.get("price") if snap.get("price") is not None else candidate.get("price"),
        "variant_count": snap.get("variant_count") if snap.get("variant_count") is not None else candidate.get("variant_count"),
        "traffic_count": candidate.get("traffic_count"),
    }

    # 规则只提供疑点；LLM 对文本相关性与商品主体作最终语义裁决。
    # 404/Haul、页面改选及明确品牌问题仍由身份硬规则保护，不交给相关性 LLM 覆盖。
    if llm_reviewer is not None and not hard_locked:
        try:
            payload = dict(record)
            payload["rule_hint"] = "；".join(rule_hints) or "未命中需要复核的文本规则"
            advice = llm_reviewer(payload) or {}
            dec = str(advice.get("decision") or "").strip().lower()
            why = str(advice.get("reason") or "").strip()
            if dec not in ("keep", "exclude", "review"):
                raise ValueError("LLM 返回了无效 decision")
            record["llm_decision"] = dec
            record["llm_reason"] = why
            if dec == "exclude":
                record["status"] = "excluded"
                if "irrelevant_or_accessory" not in record["flags"]:
                    record["flags"].append("irrelevant_or_accessory")
                record["reason"] = f"LLM复核确认排除: {why}" if why else "LLM复核确认商品主体无关"
            elif dec == "review":
                record["status"] = "review"
                record["reason"] = f"LLM建议人工复核: {why}" if why else "LLM认为商品身份或相关性仍不确定"
            else:  # keep：移除所有可由语义复核解决的软规则标记
                soft_flags = {
                    "irrelevant_or_accessory",
                    "relevance_review",
                    "scope_term_bullets_only",
                    "title_bullet_conflict",  # 兼容旧断点记录
                }
                had_soft_flag = any(f in soft_flags for f in record["flags"])
                record["flags"] = [f for f in record["flags"] if f not in soft_flags]
                if had_soft_flag and "llm_rescued_from_rule" not in record["flags"]:
                    record["flags"].append("llm_rescued_from_rule")
                record["status"] = "verified"
                record["reason"] = f"LLM复核确认保留: {why}" if why else "LLM复核确认商品主体属于目标类目"
        except Exception as exc:  # noqa: BLE001 - 失败进入 review，不让规则疑点替代最终判断
            record["llm_decision"] = "review"
            record["llm_reason"] = f"LLM复核失败: {type(exc).__name__}"
            record["status"] = "review"
            record["reason"] = f"LLM复核失败，转人工复核: {type(exc).__name__}"

    return record


# 兼容旧断点：旧规则曾把“标题未提及、五点提及”标成冲突；若当时 LLM 已判 keep，
# 这里按当前裁决优先级清除旧软标记，避免 resume 后仍卡在 review。
def _is_retryable_llm_failure_record(rec: dict) -> bool:
    if str(rec.get("llm_decision") or "").strip().lower() != "review":
        return False
    detail = " ".join(str(rec.get(k) or "") for k in ("llm_reason", "reason"))
    return any(marker in detail for marker in (
        "LLM复核失败", "LLM复核重试", "LLM已熔断", "LLM异常",
    ))


def _normalize_cached_llm_keep(rec: dict) -> dict:
    item = dict(rec)
    flags = list(item.get("flags") or [])
    soft_flags = {
        "irrelevant_or_accessory", "relevance_review", "scope_term_bullets_only",
        "title_bullet_conflict",
    }
    hard_flags = {"404_unavailable", "haul", "页面改选", "brand_conflict", "brand_missing"}
    if (
        str(item.get("llm_decision") or "").strip().lower() == "keep"
        and any(f in soft_flags for f in flags)
        and not any(f in hard_flags for f in flags)
    ):
        item["flags"] = [f for f in flags if f not in soft_flags]
        if "llm_rescued_from_rule" not in item["flags"]:
            item["flags"].append("llm_rescued_from_rule")
        item["status"] = "verified"
        item["reason"] = (
            "LLM复核确认保留，旧版文本疑点已解除: "
            + str(item.get("llm_reason") or "标题未提及某功能不构成冲突")
        )
    return item


def _is_dirty_brand_conflict_record(rec: dict) -> bool:
    """历史断点里因未清洗 'See more ... products' 或脚本噪声被误判 brand_conflict 的记录。"""
    flags = rec.get("flags") or []
    if "brand_conflict" not in flags:
        return False
    raw_b = str(rec.get("page_brand") or "").strip()
    if not raw_b:
        return False
    from steps.step10_variants import _clean_page_brand
    return _clean_page_brand(raw_b) != raw_b


def run_identity_verification(
    candidates: list[dict],
    out_dir,
    *,
    product_scope: dict | None = None,
    target_brands: list[str] | None = None,
    page_fetcher: Callable[[str], dict] | None = None,
    llm_reviewer: Callable[[dict], dict] | None = None,
    resume: bool = True,
    retry_review: bool = False,
    log: Callable[[str], None] | None = None,
) -> dict:
    """按候选 ASIN 逐条核验并支持单 ASIN 级 JSONL 断点续跑。"""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    ckpt_path = out_path / "verify_checkpoint.jsonl"

    done_map: dict[str, dict] = {}
    retry_records: dict[str, dict] = {}
    retryable_llm_failures = 0
    retryable_reviews = 0
    if resume and ckpt_path.is_file():
        for ln in ckpt_path.read_text(encoding="utf-8-sig").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict) and obj.get("input_asin"):
                    cached = _normalize_cached_llm_keep(obj)
                    if retry_review and (
                        str(cached.get("status") or "").strip().lower() == "review"
                        or _is_dirty_brand_conflict_record(cached)
                    ):
                        retryable_reviews += 1
                        retry_records[obj["input_asin"]] = cached
                        done_map.pop(obj["input_asin"], None)
                        continue
                    if llm_reviewer is not None and _is_retryable_llm_failure_record(cached):
                        retryable_llm_failures += 1
                        retry_records[obj["input_asin"]] = cached
                        continue
                    done_map[obj["input_asin"]] = cached
            except ValueError:
                continue

    if log:
        extra = f"，review待重核 {retryable_reviews} 个" if retry_review else ""
        log(
            f"开始身份与父子体核验: 候选 {len(candidates)} 个, 断点已命中 {len(done_map)} 个"
            f"，LLM失败待重试 {retryable_llm_failures} 个{extra}"
        )

    results: list[dict] = []
    with ckpt_path.open("a" if resume else "w", encoding="utf-8") as ckpt_fh:
        for idx, cand in enumerate(candidates, 1):
            in_asin = norm_asin(cand.get("asin") or cand.get("input_asin"))
            if not in_asin:
                continue
            if in_asin in done_map:
                results.append(done_map[in_asin])
                continue
            snap = cand.get("page_snapshot")
            if snap is None and page_fetcher is not None:
                snap = page_fetcher(in_asin)
            elif snap is None and in_asin in retry_records:
                cached = retry_records[in_asin]
                snap = {
                    "page_selected_asin": cached.get("page_selected_asin"),
                    "parent_asin": cached.get("parent_asin"),
                    "child_asins": cached.get("child_asins") or [],
                    "relation_source": cached.get("relation_source"),
                    "target_brand": cached.get("target_brand"),
                    "page_brand": cached.get("page_brand"),
                    "title": cached.get("title"),
                    "bullets": cached.get("bullets"),
                    "main_image": cached.get("main_image"),
                    "image_urls": cached.get("image_urls"),
                    "aplus_images": cached.get("aplus_images"),
                    "listed_date_raw": cached.get("listed_date_raw"),
                    "price": cached.get("price"),
                    "variant_count": cached.get("variant_count"),
                    "traffic_count": cached.get("traffic_count"),
                    "highlights": cached.get("highlights"),
                    "category_path": cached.get("category_path"),
                }
            rec = verify_candidate_record(
                cand,
                product_scope=product_scope,
                target_brands=target_brands,
                page_snapshot=snap,
                llm_reviewer=llm_reviewer,
            )
            done_map[in_asin] = rec
            results.append(rec)
            ckpt_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            ckpt_fh.flush()
            if log and (idx % 20 == 0 or idx == len(candidates)):
                log(f"核验进度 {idx}/{len(candidates)}: {in_asin} → {rec['status']} ({rec['reason'][:60]})")

    verified = [r for r in results if r["status"] == "verified"]
    excluded = [r for r in results if r["status"] == "excluded"]
    review = [r for r in results if r["status"] == "review"]

    # 父子体映射（绝不按 variant_count 虚构占位 ASIN）
    parent_child_map: dict[str, dict] = {}
    for r in verified:
        pa = r["parent_asin"] or r["asin"]
        grp = parent_child_map.setdefault(pa, {
            "parent_asin": pa,
            "relation_source": r["relation_source"],
            "children": [],
        })
        for ch in r.get("child_asins") or [r["asin"]]:
            if ch not in grp["children"]:
                grp["children"].append(ch)
        if r["asin"] not in grp["children"]:
            grp["children"].append(r["asin"])

    cols = [
        "input_asin", "page_selected_asin", "asin", "asin_reselected", "parent_asin",
        "child_asins", "relation_source", "target_brand", "page_brand", "status",
        "flags", "reason", "llm_decision", "llm_reason", "source_time", "title", "bullets", "main_image",
        "image_urls", "aplus_images", "listed_date_raw", "price",
        "child_sales_tier", "variant_count", "traffic_count",
    ]
    p_ver = out_path / "verified_asins.csv"
    p_exc = out_path / "excluded_asins.csv"
    p_rev = out_path / "review_queue.csv"
    p_pcm = out_path / "parent_child_map.json"

    write_csv(p_ver, verified, cols)
    write_csv(p_exc, excluded, cols)
    write_csv(p_rev, review, cols)
    write_json_atomic(p_pcm, parent_child_map)
    if log:
        resel_cnt = sum(1 for r in results if r.get("asin_reselected"))
        brand_conf_cnt = sum(1 for r in results if "brand_conflict" in (r.get("flags") or []))
        log(
            f"核验完成: 通过 {len(verified)}, 排除 {len(excluded)}, 待复核 {len(review)} "
            f"(页面改选 {resel_cnt}, 品牌冲突 {brand_conf_cnt}, 有效父体组 {len(parent_child_map)})"
        )

    return {
        "verified": verified,
        "excluded": excluded,
        "review": review,
        "parent_child_map": parent_child_map,
        "files": {
            "verified_asins": str(p_ver),
            "excluded_asins": str(p_exc),
            "review_queue": str(p_rev),
            "parent_child_map": str(p_pcm),
            "verify_checkpoint": str(ckpt_path),
        },
    }
