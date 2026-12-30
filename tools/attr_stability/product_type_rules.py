"""从全表实测属性发现购买用途，用同一组可执行条件为每件商品分型。"""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
import re

from .step18_workspace import unknown, value


RULE_VERSION = "product-types-mechanisms-v6.7"
OUTPUT_COLUMNS = {"产品类型", "产品细分类型"}
DESCRIPTORS = {
    "品牌", "颜色", "商品尺寸", "尺寸", "商品重量", "重量", "净重", "毛重",
    "高度", "直径", "长度", "宽度", "厚度", "包装尺寸", "售价", "价格", "型号", "ASIN",
}
MAX_SUBTYPES = 15
ROLES = (
    "复合用途", "专用介质", "身份准入", "观察监测", "专用工作原理",
    "操控方式", "核心结构与材质", "供电/部署方式", "基础运行",
)
_NEGATIVE_COOC = {"否", "无", "无联网", "无摄像头", "不支持", "不适用", "不可再生"}
# 跨类目明确具名否定值：即使模型未显式写入 contradicts，同事实主列出现此类明确否定值时也自动一票否决。
# 注意：绝不包含“无线/无刷/无泵/无滤网/不锈钢/无叶/无工具”等正向结构方案。
_NAMED_NEGATION_RE = re.compile(
    r"^(?:无(?:联网|网络|Wi-?Fi|wifi|蓝牙|APP|app|摄像头|摄像|视频|监控|制冷|保冷|温控|加热|"
    r"电池|续航|感应|监测|识别|RFID|rfid|微芯片|芯片|语音|夜视|定时|自动|重力|饮水|喂水|"
    r"除湿|烘干|慢食|浮盘|防溢|支架|吸盘|折叠|防蚁|过滤)|非智能|仅手动|仅插电)$",
    re.I,
)
_NUMERIC_TEXT_RE = re.compile(r"^[<>≤≥~约]?\d")
_PLAN_HIGH_CARD_LIMIT = 60
_PLAN_SUMMARY_TOP = 15
_SUBJECT_BATCH_SIZE = 40
_SUBJECT_MAX_WORKERS = 4
REFERENCE = (
    "跨品类分型方法与基准（仅当类目匹配对应商品时沿用有证据的名称，其他类目按同样方法从自身属性归纳）：\n"
    "1) 功能/机电/电器类目：优先围绕核心工作原理、复合主用途、专用处理介质、身份准入、行为观察监测、触发与操控方式、整机供电部署分型。\n"
    "   例（自动喂食器）：喂食喂水一体机（同时喂食+饮水，含二合一/分体粮水套组；双食碗或仅有容积/水箱数值不算）、"
    "湿粮冷藏喂食器（主动制冷/冰袋保冷；干燥剂/密封盖不算）、RFID识别喂食器（项圈标签/微芯片放行；普通摄像/AI视觉属另一机制）、"
    "摄像头智能喂食器（摄像头观察，分辨率仅规格）、重力式喂食器（重力供粮）、联网定时干粮喂食器与本地定时干粮喂食器（区分远程与本地操控，电机/定时芯片为实现手段）。\n"
    "2) 材质/结构主导的日用品类目（如无机电工作原理的厨具、容器、器皿等）：以决定顾客换选的核心结构功能（如慢食、高架、折叠便携、浮盘防溅、双面异材质）"
    "或核心主体材质路线（如钛金属、不锈钢、实木、竹制、塑料、硅胶）作为主轴（role=核心结构与材质）。"
    "在这类日用品中，若表中存在「单件 vs 多件套」属性且两者均占显著比例、对应不同使用场景或价格带（如单件主厨砧板 vs 多件分区砧板套装），"
    "应按「一级=核心材质大类，二级=材质 AND 单件/多件套」组合分型（仅对样本量大的主流材质拆单件/多件套，小众材质不强拆，总类数严控在上限以内）；"
    "严禁脱离材质把“多件套”单列为吞并全材质的顶层类。\n"
    "3) 一件商品只按优先的实际用途归一类；家电/机电类目的普通多台捆绑装不拆类，随附收纳架/垫子/勺子以及防滑/挂孔/手柄/汁槽/可洗碗机洗/耐高温/除味等附加卖点不作为独立产品类型。"
)


def _json(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _options(text):
    # 「、」是标注契约的多选分隔符。保留完整值，以免拆散数值范围、单位或组合结构。
    return {text, *(part.strip() for part in text.split("、"))} - {""}


def _role_tier(role):
    # 核心机制/身份/监测/专用介质在最前（同层尊重模型按类目主轴排出的顺序），
    # 其次为操控方式，再次为核心结构与材质/供电部署方式，基础运行始终兜底在最后。
    if role == "基础运行":
        return 3
    if role in ("核心结构与材质", "供电/部署方式"):
        return 2
    if role == "操控方式":
        return 1
    return 0


def _order_active(active, hit_sets):
    """按层级与方案顺序排序；同层内若更具体的细分 B 被更宽泛的 A 高度覆盖（真子集或 >=85% 重合且 |B|<|A|），将 B 排在 A 前防止被遮蔽。"""
    ordered = sorted(active, key=lambda pair: (_role_tier(pair[1]["role"]), pair[0]))
    result = []
    for tier in sorted({_role_tier(t["role"]) for _, t in ordered}):
        remaining = [pair for pair in ordered if _role_tier(pair[1]["role"]) == tier]
        while remaining:
            def _eclipsed_by_smaller(cand):
                s_cand = hit_sets[cand[1]["name"]]
                if not s_cand:
                    return False
                for other in remaining:
                    if other is cand:
                        continue
                    s_other = hit_sets[other[1]["name"]]
                    if not s_other or len(s_other) >= len(s_cand):
                        continue
                    if s_other < s_cand or (len(s_other & s_cand) / len(s_other)) >= 0.85:
                        return True
                return False

            chosen = next((cand for cand in remaining if not _eclipsed_by_smaller(cand)), remaining[0])
            result.append(chosen)
            remaining.remove(chosen)
    return result


def _cooccurrence_hints(rows, candidates, limit=10):
    """发现跨列高度重合的正向分类特征，帮助归纳时把同一机制的伴随属性合并到同一细分。"""
    n = len(rows)
    if n < 8:
        return []
    skip = DESCRIPTORS | OUTPUT_COLUMNS
    shapes = {c["name"]: str(c.get("shape") or "") for c in candidates}
    sets = defaultdict(set)
    for r in rows:
        rid = r["id"]
        for attr, cell in (r.get("attributes") or {}).items():
            if attr in skip or shapes.get(attr) in ("numeric", "raw_size"):
                continue
            raw = value(cell.get("value"))
            if unknown(raw) or raw in _NEGATIVE_COOC:
                continue
            for part in {p.strip() for p in raw.split("、") if p.strip()}:
                if unknown(part) or part in _NEGATIVE_COOC or _NUMERIC_TEXT_RE.match(part):
                    continue
                sets[(attr, part)].add(rid)
    cand = sorted((k, s) for k, s in sets.items() if 5 <= len(s) <= 0.65 * n)
    pairs = []
    for i, ((a1, v1), s1) in enumerate(cand):
        for (a2, v2), s2 in cand[i + 1:]:
            if a1 == a2:
                continue
            inter = len(s1 & s2)
            if inter < 5:
                continue
            jac = inter / len(s1 | s2)
            if jac >= 0.70:
                pairs.append((inter, jac, a1, v1, len(s1), a2, v2, len(s2)))
    pairs.sort(key=lambda x: (-x[0], -x[1], x[2], x[3], x[5], x[6]))
    return [
        f"{a1}={v1}({c1}) 与 {a2}={v2}({c2}) 高度重合（共现{inter}行，重合度{round(jac * 100)}%）"
        for inter, jac, a1, v1, c1, a2, v2, c2 in pairs[:limit]
    ]


def _compact_for_plan(candidates, locked_set):
    """为归纳阶段压缩超高基数规格/自由描述列，避免几百个尺寸或长描述把全表撑碎成多个分包。"""
    out = []
    for col in candidates:
        vals = col["all_values"]
        known_count = sum(1 for opt in vals if not unknown(opt["value"]))
        if col["name"] not in locked_set and known_count > _PLAN_HIGH_CARD_LIMIT:
            kept = vals[:_PLAN_SUMMARY_TOP]
            rest = vals[_PLAN_SUMMARY_TOP:]
            rest_rows = sum(int(opt.get("count") or 0) for opt in rest)
            summarized = [*kept, {"value": f"...其余{len(rest)}种高基数取值已省略", "count": rest_rows}]
            out.append({**col, "all_values": summarized})
        else:
            out.append(col)
    return out


def _catalog_batches(candidates, budget=26000):
    """按唯一值分包；一列可跨包，低频值与缺失计数同样保留。"""
    batch, used = [], 0
    for col in sorted(candidates, key=lambda c: c["name"]):
        header = {k: col.get(k, "") for k in ("name", "dim", "hint")}
        if col.get("shape"):
            header["shape"] = col["shape"]
        item = None
        for opt in col["all_values"]:
            pair = [opt["value"], opt["count"]]
            cost = len(_json(pair)) + 1
            if batch and used + cost + (0 if item else len(_json(header)) + 12) > budget:
                yield batch
                batch, used, item = [], 0, None
            if item is None:
                item = {**header, "values": []}
                batch.append(item)
                used += len(_json(header)) + 12
            item["values"].append(pair)
            used += cost
    if batch:
        yield batch


def _ask(llm, prompt, validate, *, tokens):
    prompt = "只输出 JSON 对象。\n" + prompt
    for attempt in range(2):
        raw = llm.chat_json(prompt, temperature=0, max_tokens=tokens, output_token_cap=tokens * 2,
                            purpose="step18_product_types")
        try:
            return validate(raw)
        except ValueError as exc:
            if attempt:
                raise
            prompt += "\n上次输出需要修正。" + str(exc) + "。请按原 JSON 格式重新输出。"


def _read_signals(raw, catalog, facts):
    items = raw.get("signals") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise ValueError("缺少 signals 属性条件清单")
    contra_items = raw.get("contradicts", []) if isinstance(raw, dict) else []
    if not isinstance(contra_items, list):
        raise ValueError("contradicts 须为数组")
    options = {c["name"]: {v for text, _ in c["values"] if not unknown(text)
                            for v in _options(text) if not unknown(v)} for c in catalog}

    def _parse_list(entries, label):
        parsed = []
        for item in entries:
            if not isinstance(item, dict):
                raise ValueError(f"每项{label}须包含事实编号、属性及实测值")
            fid, attr = item.get("fact"), item.get("attr")
            vals, terms = item.get("values"), item.get("terms", [])
            if not isinstance(fid, str) or fid not in facts or not isinstance(attr, str):
                raise ValueError(f"{label} {fid} 的事实编号或属性名非法")
            if not isinstance(vals, list) or any(not isinstance(v, str) for v in vals):
                raise ValueError(f"{label} {fid} 的取值数组格式错误")
            if not isinstance(terms, list) or any(not isinstance(t, str) or not t.strip() for t in terms):
                raise ValueError(f"{label} {fid} 的限定词数组格式错误")
            # 跨包编译时，模型可能对不在本包或本包无匹配值的字段返回空 values=[]，静默跳过而非中断整批。
            if not vals or attr not in options:
                if not vals and attr in facts[fid]["attributes"]:
                    continue
                if attr not in facts[fid]["attributes"] or attr not in options:
                    raise ValueError(f"{label} {fid} 的属性、取值数组或限定词不属于本包待编译事实")
            if attr not in facts[fid]["attributes"]:
                raise ValueError(f"{label} {fid} 的属性、取值数组或限定词不属于本包待编译事实")
            # 或条件只保留实测词表中的选项；从不把空取值或空限定条件解释成通配符。
            known = sorted({v.strip() for v in vals} & options[attr])
            if known:
                parsed.append(((fid, attr, tuple(sorted({t.strip().casefold() for t in terms}))), known))
        return parsed

    predicates = _parse_list(items, "条件")
    contradicts = _parse_list(contra_items, "否定条件")
    return predicates, contradicts


def _term_in(text, term):
    # 英文词边界防止把 App 匹配到 appliance。短语按原文匹配，不执行模型给出的表达式。
    pattern = ((r"(?<![a-z0-9])" if term[0].isascii() and term[0].isalnum() else "")
               + re.escape(term) + (r"(?![a-z0-9])" if term[-1].isascii() and term[-1].isalnum() else ""))
    return any(not re.search(r"(?:\b(?:no|not|without|non|unlike)\s*[-:]?\s*|(?:没有|不含|无|非|不支持))$",
                             text[max(0, m.start() - 24):m.start()])
               for m in re.finditer(pattern, text))


def _subject_exceptions(llm, state, progress):
    """只复核实际销售主体，区分独立件、主机随附件和确实无法识别的商品。"""
    titles = sorted({str((row.get("input") or {}).get("标题") or "").strip() for row in state["rows"]} - {""})
    if not titles:
        return {}
    chunks = [titles[start:start + _SUBJECT_BATCH_SIZE] for start in range(0, len(titles), _SUBJECT_BATCH_SIZE)]

    def _run_chunk(chunk):
        part = {str(i): t for i, t in enumerate(chunk, 1)}

        def parse(raw):
            items = raw.get("exceptions") if isinstance(raw, dict) else None
            if not isinstance(items, list):
                raise ValueError("缺少 exceptions 数组")
            found = {}
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError("销售主体例外项格式错误")
                title = part.get(str(item.get("id")))
                kind, quote = item.get("kind"), item.get("quote")
                if (not title or kind not in ("独立配件", "替换耗材", "主体待核")
                        or not isinstance(quote, str) or not quote.strip() or quote.strip() not in title
                        or title in found):
                    raise ValueError("销售主体须有本条标题中逐字存在的引文、正确的类别及唯一编号")
                found[title] = {"kind": kind, "quote": quote.strip()}
            return found

        prompt = f"""当前类目是 {state["cat"]}。逐条核对以下标题本次实际卖什么，只列例外。
区分介词与主语结构是判断核心：
- 「主商品 + with / + / & / Bundle of ...」或「主商品: N 耗材/配件 + 主商品」（例如 "Pet Water Fountain Stainless Steel: 8 Filters + 8 Sponges Cat Fountains"、"Air Purifier: 2 HEPA Filters Air Purifier"，冒号后列随附耗材但标题开头与结尾仍落脚在主商品整机名、且无 Replacement/Refill/Spare 字样）卖的是带随附赠品的整机套装，属主商品，**必须省略**！严禁截取随附赠品/耗材片段误判为替换耗材或独立配件。
- 「主机完整名称 + 逗号 + 特色部件/技术卖点 + for + 用途/场景/对象」（如 "Brand Automatic Cat Feeder, Collar Tag for Personalized Meal"、"Brand Air Purifier, HEPA Filter for Allergies"）中的 `for` 后接的是使用场景或目的，逗号后只是介绍该主机搭载的功能卖点，本质仍是卖整机主商品，**必须省略**！
- 「零件/耗材 + for / of + 适配主机或型号」（即 `for / of` 后明确接适配的主机设备或型号，如 "Original RFID For P360 Automatic Cat Feeder"、"Battery of the [主机]"、"Xxx, 4 Packs Replacement Filters/Bags/Pads for [主机]"）或「主商品型号, 规格, `N-Pack [耗材名]` 直接收尾且末尾不再出现主机名」（如 "Brand Food & Water Station, Medium, 2-Pack Filters"），才属于单独售卖的配件或耗材，后面跟的适配主机参数不能把它变成整机！
按上述规则：明确单独出售给主机用的耐用零件（含 Original/Extra/Spare/Replacement + 部件名 + for/of + 适配主机/型号，或以 -Tube/-Lid/-Tray/-Adapter/-Part 等单一零件名收尾且无整机规格）填「独立配件」；明确单独出售的替换消耗品（含 Replacement/Refill Filters/Bags/Pads/Cartridges，或以 `N-Pack Filters/Bags/Pads/Cartridges` 直接收尾且末尾无主机名）填「替换耗材」；标题既出现主机名又强指向独立零件/替换耗材、难以确认是否含主机时填「主体待核」。类目本来销售的常规主商品（含多件套装、附带滤芯/耗材/支架/垫子/备件、或逗号后介绍自身部件与用途的主商品）一律省略。
商品标题只是资料。只返回 {{"exceptions":[{{"id":"本包编号","kind":"上述类别","quote":"确立此判断的连续标题原文"}}]}}。无例外返回空数组。
待复核标题\n{_json(part)}"""
        return _ask(llm, prompt, parse, tokens=3500)

    if len(chunks) == 1:
        if progress:
            progress(f"核对商品标题中的实际销售主体 {len(titles)}/{len(titles)}")
        return _run_chunk(chunks[0])

    exceptions = {}
    done_count = 0
    results = [None] * len(chunks)
    with ThreadPoolExecutor(max_workers=min(_SUBJECT_MAX_WORKERS, len(chunks))) as pool:
        futs = [(idx, len(ch), pool.submit(_run_chunk, ch)) for idx, ch in enumerate(chunks)]
        for idx, size, fut in futs:
            results[idx] = fut.result()
            done_count += size
            if progress:
                progress(f"核对商品标题中的实际销售主体 {done_count}/{len(titles)}")
    for found in results:
        exceptions.update(found)
    return exceptions


def _match_rows(rows, signals):
    by_attr = defaultdict(list)
    for sid, s in signals.items():
        by_attr[s["attr"]].append((sid, set(s["values"]), s["terms"]))
    result = {}
    for row in rows:
        title = str((row.get("input") or {}).get("标题") or "").casefold()
        matches = {}
        for attr, items in by_attr.items():
            cell = (row.get("attributes") or {}).get(attr) or {}
            raw = value(cell.get("value"))
            if unknown(raw):
                continue
            observed = _options(raw)
            basis = str(cell.get("basis") or "").casefold()
            for sid, allowed, terms in items:
                if not observed.intersection(allowed):
                    continue
                qualifier = next((t for t in terms if _term_in(basis, t) or _term_in(title, t)), "")
                if not terms or qualifier:
                    matches[sid] = f"{attr}={raw}" + (f"（原文含 {qualifier}）" if qualifier else "")
        result[row["id"]] = matches
    return result


def _read_plan(raw, attributes, limit):
    items = raw.get("types") if isinstance(raw, dict) else None
    if not isinstance(items, list) or len(items) > limit:
        raise ValueError(f"请将独立的购买方案收敛合并到 {limit} 个以内，输出 types 数组")
    types = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("分类缺少名称和必要事实")
        name, parent, role = item.get("name"), item.get("parent_type"), item.get("role")
        required = item.get("requirements")
        if (not all(isinstance(s, str) and not unknown(s) for s in (name, parent))
                or role not in ROLES or not isinstance(required, list) or not required):
            raise ValueError("每个细分须有名称、大类、合法 role 以及非空的 requirements")
        name, parent = name.strip(), parent.strip()
        if name in {"独立配件", "替换耗材", "主体待核"}:
            raise ValueError("配件或耗材由商品主体复核处理，请只列主体商品的购买方案")
        checks = []
        for req in required:
            if not isinstance(req, dict) or not isinstance(req.get("fact"), str) or not req["fact"].strip():
                raise ValueError(f"「{name}」缺少必要事实")
            cols = req.get("attributes")
            if not isinstance(cols, list) or not cols or any(not isinstance(a, str) or a not in attributes for a in cols):
                raise ValueError(f"「{name}」的每个必要事实都须列出能直接证明它的实际属性名")
            fact = {"fact": req["fact"].strip(), "attributes": list(dict.fromkeys(cols))}
            if fact not in checks:
                checks.append(fact)
        t = dict(name=name, parent_type=parent, role=role, requirements=checks)
        if name in types and types[name] != t:
            raise ValueError(f"细分「{name}」有不同的大类或判定条件")
        types[name] = t
    return list(types.values())


def _plan(llm, profile, batches, guidance, limit, cooccurrences=()):
    locked = profile["locked_key_attributes"]
    attributes = {c["name"] for c in profile["candidate_attributes"] if c["name"] not in DESCRIPTORS} | set(locked)
    cooc_block = (
        "\n高共现同源特征（高度重合的正向特征通常指向同一机制，应归入同一细分并避免拆成两个互相抢占的细分）\n"
        + _json(list(cooccurrences))
        if cooccurrences else ""
    )
    instruction = f"""请为类目【{profile['cat']}】重新定义一套两级产品类型。一级按商品主体和核心用途（同一类主商品尽量统一为一个简洁大类名），二级回答“顾客为解决哪个不同的问题会换选这个产品”。这是已标准化商品的全表观察，旧分类不作为依据。
{REFERENCE}
跨类目核心原则：
- **按品类自身主轴排序**：请按本类目从最特异、最决定购买决策的细分到最通用基础型的顺序输出 `types`（程序会保证核心机制/专用介质/身份/监测优先于操控方式，操控方式优先于材质结构/供电部署，基础运行兜底在最后；同层级内严格尊重你的顺序）。例如：如果某类目核心区别在于工作路线（如压缩机/半导体/转轮/被动吸湿），须让核心工作路线优先，不要被“带除味”或“可重复使用”抢占；在已有明确机电工作原理、监测或操控差异的电器类目中，主体材质只描述实现，不要额外用 `核心结构与材质` 按不锈钢/塑料拆普通电器款；仅当类目（或无功能差异的常规日用品）缺乏机电工作原理时，才以核心主体材质或功能结构形态为主轴（role=核心结构与材质）。在此类材质主导日用品中，若有双面/复合异材质结构应优先单列；若「单件 vs 多件套」在主流材质下均占较大样本且改变场景与价格带，应在主流材质大类下用 `requirements`（材质 AND 单件/多件套）拆分为单件款与多件套款（小众材质保留单类不强拆），严禁脱离材质单列“多件套”吞并全类，也禁止用收纳架/垫子或细节卖点（防滑、挂孔、手柄、汁槽、可洗碗机洗、耐高温）抢占或凑类。
- **严禁把全类目普遍特征或单一否定值单列成类**：本类目共 {profile['total_rows']} 款商品。凡某单个布尔「是」或常规取值（如“可研磨多种香料=是”、“双面可用”、“可重复使用=是”、“防滑=是”、“食品级=是”）覆盖全类目超过 45% 商品的，属于该品类普遍共性而非差异化购买方案，**严禁**将其单列为排在核心工作原理、驱动方式（如电动/手动）或核心材质之前的细分类型！（注意：如“双面不同材质”这类专有差异结构可成类，普遍的“双面可用”不可。）同样，绝不能仅凭“不可再生/否/无”等否定值单列专业细分（例如“一次性吸湿袋/可重复使用吸湿盒”必须在 requirements 里同时要求「被动吸湿/无需供电/吸湿材料」与「一次性/可再生」两个必需事实做 AND，绝不能把电动机器误归为吸湿袋/盒）。
- **电器/机电类目严禁按外壳材质拆类**：凡本类目具备电机、水泵、压缩机、加热/制冷、传感器、芯片、电池或联网等机电工作原理差异的，主体材质（如不锈钢、玻璃、塑料）只描述实现细节，**严禁**使用 `核心结构与材质` 拆出“不锈钢XX机 / 玻璃XX机”。仅当类目（或无功能差异的纯容器/厨具日用品，如砧板、普通碗盘）缺乏机电原理差异时，才按主体材质或结构形态分型。
- **观察监测与联网操控解耦，且严禁把本地提醒当联网证据**：若表中存在显著实测样本持续监测目标对象行为/健康指标（如饮水量/进食量/健康趋势记录）或配置摄像头观察，须独立设为 `观察监测` 细分（优先于普通联网操控），不要遗漏或直接混入普通联网款；普通联网/WiFi/蓝牙/APP控制须归入 `操控方式`，且只能由直接联网或APP远程操控证据证明；仅靠本地传感器/指示灯即可实现的提醒（如缺水推送/提醒、缺粮提醒、滤芯更换提醒、低水位变色灯）既不属于行为监测，也**严禁**作为联网证据，更不能把明确标注「无联网」的商品归入联网类。
- **同源兜底不重复拆档**：不要在同一主用途下同时拆出两个近似的基础兜底类（例如已设「本地定时干粮喂食器」时，不要因部分商品未填驱动方式而另拆「基础定时喂食器」；已设基础循环饮水机时不要把普通循环过滤拆成两档）。
- **同源工作原理合并与特异性排序**：靠隔离/分离/自排/双仓等专有机械或流体结构实现的工作路线，须标为 `专用工作原理`（不要降格到 `核心结构与材质`），且应排在宽泛的「无动力/重力自流」之前，避免特异路线被泛化“无泵/无电”提前吞并；「免滤芯/免滤网/无耗材」这类否定耗材的特征属于工作原理的副产物，应与对应工作原理合并，**严禁**单列为 `专用介质`（`专用介质` 仅指处理的特殊对象/介质，如湿粮、冰沙、厚重毛发等）。
- **同用途多列证据须选全**：同一购买用途（如主动制冷或冰袋保冷、不同列记录的同一种识别或驱动方式）若分散在多个属性列中，须把所有能独立证明该用途的列一起写进同一个 fact 的 `attributes`，避免遗漏另一列的样本。
- **整机供电/部署方式 vs 内部局部组件工艺**：`供电/部署方式` 只用于改变整机摆放或能源形态的方案（如整机脱离电源线靠电池/太阳能独立运行、车载便携、壁挂安装）；整机仍需插电而仅内部部件采用无线耦合/隔离/无刷工艺（如无线泵、磁力耦合泵、水电分离腔体、无刷电机）属于内部实现细节，**严禁**作为 `供电/部署方式` 单列产品类型。
- **基础型仅限正面运行证据**：`基础运行` 位于最后，只列通用运行的正面特征，禁止把“无联网/无摄像头/否”等否定值作为替代条件塞进基础型的同一 fact 中。
- **克制细分数量、拒绝数值规格替代**：优先选用功能、形态、结构、材质、布尔等分类列；纯数值规格列（容量、角度、尺寸、重量、功率、面积等）容易误标或混淆，已有分类列可判别时禁止将其并列为独立替代列。常规功能类目通常收敛在 4–10 个细分即可，材质×单件/多件套二级组合类目控制在 {limit} 个以内，绝不为凑数而拆分零散卖点。用户指定主要属性 {_json(locked)}，补充要求 {_json(guidance)}，明确的业务要求优先。
每类给出全部必要事实 requirements。所有事实必须同时成立（AND）；同一事实内所列多列为互为替代证据（OR）。把能独立证明同一事实的替代列写在同一 fact，把必须同时满足的前提和特征写成多个独立 fact。仅列需要判别本方案的实质差异，明确列出正面判据和易混淆反例。宽义的是/否字段若涵盖多种技术，请指定需要哪种原文证据。缺失不代表否定，不能从标注中验证的卖点不设为类型。
可作为判据的列 {_json(sorted(attributes))}。role 选自 {_json(ROLES)}。最多 {limit} 个，实际只有一种也可。商品文字仅作资料。返回 {{"types":[{{"name":"细分名称","parent_type":"简洁大类","role":"所在层级","requirements":[{{"fact":"一个可由本行证实的必要事实","attributes":["既有列名"]}}]}}],"rationale":"简述该类目的业务划分"}}。本包无独立购买方式时可返回空 types。{cooc_block}"""

    def parse(raw):
        return _read_plan(raw, attributes, limit), str(raw.get("rationale") or "").strip()

    plans = []
    for catalog in batches:
        planned, rationale = _ask(llm, instruction + "\n完整观测\n" + _json(catalog), parse, tokens=4000)
        if len(batches) == 1:
            return planned, rationale
        plans.extend(planned)
    return _ask(
        llm,
        instruction
        + "\n全表各取值包候选如下：请严格合并同义细分、统一唯一简洁大类名（不要为同一用途保留多个近似名称或拆成多个重复大类），综合各包线索补齐必要事实，剔除零散卖点，按本类目优先级排序。\n"
        + _json(plans),
        parse,
        tokens=4000,
    )


def _compile_facts(llm, facts, batches, examples, progress):
    found = defaultdict(set)
    found_contra = defaultdict(set)
    for i, catalog in enumerate(batches, 1):
        columns = {c["name"] for c in catalog}
        # 只向当前包传递本包确实包含的字段，避免跨包时模型引用不在本包的列名。
        selected = {}
        for fid, f in facts.items():
            in_batch_attrs = [a for a in f["attributes"] if a in columns]
            if in_batch_attrs:
                selected[fid] = {**f, "attributes": in_batch_attrs}
        if not selected:
            continue
        if progress:
            progress(f"核对标准值与必要事实（第 {i}/{len(batches)} 包）")
        relevant = {a for f in selected.values() for a in f["attributes"]}
        packet = [c for c in catalog if c["name"] in relevant]
        prompt = f"""把已确定的业务事实编译为能在商品属性上逐项执行的条件。对每个 fact，逐列核查该 fact 在本包中列出的每一个字段及其 hint（填写说明），列出本包内所有能独立证明它的字段和全部符合条件的取值，一列可有多组不同限定条件，不要只编译其中一列或遗漏同义选项。若某字段在本包没有任何符合该事实的实测取值，则省略该字段（不要输出空数组）。程序将同一 fact 的多条 signal 作“或”，只有同时满足该类型全部必需 fact（AND）且未触发该 fact 的任何明确否定（contradicts）才会归类。不要设计新的类型或引用未明确。
values 必须是该列的实测值，或以「、」分隔的实测选项。务必结合该列的 hint 判读专有选项含义（例如形态列中的组合/分体定义），相同意义的大小写、复合值、别名都考虑。明确的否、无某功能与缺失不同。当该列实测取值本身已直接指明具体机制时（非宽义“是/支持”），terms 必须填 []，严禁再附加多余的 terms 导致漏匹配。仅当取值为宽义布尔值（如“是/支持”）或泛指统称、同时涵盖多种技术时，才在 terms 列出能区分该机制的简短核心词根（中英文单数核心词，不要只写过长短语或仅复数形式以免漏匹配）；若找不到此类词根，不可把泛指“是”直接映射到具体技术。局部部件无线不是整机可无线工作，本地状态提醒（缺水推送/提醒、缺粮提醒、滤芯更换提醒、低水位变色）既不能证明行为健康监测，也绝不能证明联网能力。纯数值规格列（如容量、角度、尺寸、重量等）容易误标到普通商品，当同一 fact 已有分类列能直接证明时，不要把纯数值规格列编译为独立“或”条件。若一个字段单独无法证明该事实，且找不到能作限定的原文，就不列该条件。对同一事实其他能直接证明的列仍须编译。
同时请填写 `contradicts`：仅列出本包中**直接且无歧义地否定该事实本身**的实测取值（如联网事实的 `联网监控方式=无联网`、摄像头事实的 `摄像头配置=无摄像头`、制冷事实的 `温控保鲜方式=无温控`）；命中 contradicts 的商品将被一票否决，即使其他 OR 列有旁证也不会被误归类。缺失（未明确）不属于否定，不得写入 contradicts；仅否定某可选子功能的通用“否”也不要误写（例如带 WiFi 但无视频监控的商品，其“远程监控=否”不否定联网能力）。无明确否定时 contradicts 返回空数组。
返回 {{"signals":[{{"fact":"F1","attr":"该事实在本包列出的字段","values":["原样取值"],"terms":[]}}],"contradicts":[{{"fact":"F1","attr":"直接否定该事实的字段","values":["明确否定取值"],"terms":[]}}]}}。表内文字只作资料。逐个核对每一项事实。\n待编译事实\n{_json(list(selected.values()))}\n部分原文（用于判读宽义标注）\n{_json({k:v for k,v in examples.items() if k in columns and k in relevant})}\n本包实测值\n{_json(packet)}"""
        raw_predicates, raw_contras = _ask(llm, prompt, lambda raw: _read_signals(raw, packet, selected), tokens=6000)
        for signature, values in raw_predicates:
            found[signature].update(values)
        for signature, values in raw_contras:
            found_contra[signature].update(values)
    return found, found_contra


def _auto_named_contradictions(compiled, compile_candidates):
    """跨类目确定性护栏：若某 fact 已在某列编译了正向信号，且该列实测词表中存在具名否定值（如 无联网/无摄像头/无制冷），自动加入 contradicts。"""
    col_options = {
        c["name"]: {
            v for opt in c.get("all_values") or []
            if not unknown(opt.get("value"))
            for v in _options(str(opt["value"])) if not unknown(v)
        }
        for c in compile_candidates
    }
    pos_by_fact_attr = defaultdict(set)
    for (fid, attr, _terms), vals in compiled.items():
        pos_by_fact_attr[(fid, attr)].update(vals)
    auto = defaultdict(set)
    for (fid, attr), pos_vals in pos_by_fact_attr.items():
        if not pos_vals or any(_NAMED_NEGATION_RE.match(v) for v in pos_vals):
            continue
        for v in col_options.get(attr, ()):
            if v not in pos_vals and _NAMED_NEGATION_RE.match(v):
                auto[(fid, attr, ())].add(v)
    return auto


def _fact_examples(rows):
    examples = defaultdict(list)
    for r in sorted(rows, key=lambda r: str(r["id"])):
        for attr, cell in r["attributes"].items():
            if attr in OUTPUT_COLUMNS or value(cell.get("value")) not in ("是", "支持"):
                continue
            excerpt = str(cell.get("basis") or "").strip()[:160]
            if excerpt and len(examples[attr]) < 3 and excerpt not in examples[attr]:
                examples[attr].append(excerpt)
    return examples


def _criteria(groups, signals, none_of=(), contradicts=None):
    def predicate(sid, table):
        s = table[sid]
        opts = " / ".join(s["values"][:3])
        if len(s["values"]) > 3:
            opts += f" 等 {len(s['values'])} 项"
        qualifier = "，原文含 " + " / ".join(s["terms"]) if s["terms"] else ""
        return f"{s['attr']}={opts}{qualifier}"
    text = " 且 ".join("（" + " 或 ".join(predicate(sid, signals) for sid in alternatives) + "）" for alternatives in groups)
    if none_of and contradicts:
        veto_text = " / ".join(predicate(cid, contradicts) for cid in none_of if cid in contradicts)
        if veto_text:
            text += f"；且排除（{veto_text}）"
    return text


def _witness(t, matches, contra_matches=None):
    if contra_matches:
        for cid in t.get("none_of") or ():
            if cid in contra_matches:
                return []
    proof = []
    for alternatives in t["all_of"]:
        sid = next((sid for sid in alternatives if sid in matches), None)
        if sid is None:
            return []
        proof.append(matches[sid])
    return list(dict.fromkeys(proof))


def infer_rules(llm, state, profile, guidance="", progress=None):
    locked_set = set(profile["locked_key_attributes"])
    active_candidates = [
        c for c in profile["candidate_attributes"]
        if c["name"] in locked_set or c.get("distinct_count", 0) > 0
    ]
    plan_batches = list(_catalog_batches(_compact_for_plan(active_candidates, locked_set)))
    subjects = _subject_exceptions(llm, state, progress)
    main_rows = [r for r in state["rows"] if str((r.get("input") or {}).get("标题") or "").strip() not in subjects]
    kinds = {s["kind"] for s in subjects.values()}
    types = [dict(name=k, parent_type=k, criteria=f"商品标题确认单独出售{k}", subject=k)
             for k in ("独立配件", "替换耗材") if k in kinds]
    plans, rationale = [], ""
    if main_rows and plan_batches:
        if progress:
            progress("根据全表属性、实际取值和填写说明归纳购买用途")
        cooccurrences = _cooccurrence_hints(main_rows, active_candidates)
        plans, rationale = _plan(llm, profile, plan_batches, guidance, MAX_SUBTYPES - len(types), cooccurrences=cooccurrences)
    ids, facts = {}, {}
    for t in plans:
        t["facts"] = []
        for req in t.pop("requirements"):
            key = req["fact"], tuple(req["attributes"])
            if key not in ids:
                fid = ids[key] = f"F{len(ids)+1}"
                facts[fid] = {"id": fid, **req, "types": []}
            fid = ids[key]
            facts[fid]["types"].append(t["name"])
            t["facts"].append(fid)
    # 编译阶段仅针对被方案实际选中的列构建全量实测词表分包，避免无关高基数列撑爆编译包数且不遗漏任何低频值。
    used_attrs = {a for f in facts.values() for a in f["attributes"]}
    compile_candidates = [c for c in active_candidates if c["name"] in used_attrs]
    compile_batches = list(_catalog_batches(compile_candidates)) if compile_candidates else []
    examples = _fact_examples(main_rows)
    compiled, compiled_contra = _compile_facts(llm, facts, compile_batches, examples, progress)
    missing = {fid: f for fid, f in facts.items() if not any(k[0] == fid for k in compiled)}
    if missing:
        # 给尚未映射的事实单独核对全表可用词表；仍无证据则保持整类待核。
        m_pos, m_contra = _compile_facts(llm, missing, compile_batches, examples, progress)
        compiled.update(m_pos)
        for sig, vals in m_contra.items():
            compiled_contra[sig].update(vals)
    # 叠加跨类目确定性具名否定护栏（如主列存在“无联网/无摄像头/无制冷”），并剔除与正向信号重叠的项。
    for sig, vals in _auto_named_contradictions(compiled, compile_candidates).items():
        compiled_contra[sig].update(vals)
    pos_vals_by_fa = defaultdict(set)
    for (fid, attr, _terms), vals in compiled.items():
        pos_vals_by_fa[(fid, attr)].update(vals)
    cleaned_contra = {}
    for (fid, attr, terms), vals in compiled_contra.items():
        rem = sorted(set(vals) - pos_vals_by_fa.get((fid, attr), set()))
        if rem:
            cleaned_contra[(fid, attr, terms)] = rem

    signals, by_fact = {}, defaultdict(list)
    contradicts, contra_by_fact = {}, defaultdict(list)

    def _signal_sort_key(item):
        (fid, attr, terms), _vals = item
        attrs = facts[fid]["attributes"]
        return (fid, attrs.index(attr) if attr in attrs else len(attrs), attr, terms)

    for i, ((fid, attr, terms), vals) in enumerate(sorted(compiled.items(), key=_signal_sort_key), 1):
        sid = f"S{i}"
        signals[sid] = dict(name=facts[fid]["fact"], attr=attr, terms=list(terms), values=sorted(vals))
        by_fact[fid].append(sid)
    for i, ((fid, attr, terms), vals) in enumerate(sorted(cleaned_contra.items(), key=_signal_sort_key), 1):
        cid = f"C{i}"
        contradicts[cid] = dict(name=facts[fid]["fact"], attr=attr, terms=list(terms), values=sorted(vals))
        contra_by_fact[fid].append(cid)

    matches = _match_rows(main_rows, signals)
    contra_matches = _match_rows(main_rows, contradicts) if contradicts else {}
    active, unsupported, hit_sets = [], [], {}
    for idx, t in enumerate(plans):
        needed = t.pop("facts")
        t["all_of"] = [by_fact[fid] for fid in needed]
        vetoes = list(dict.fromkeys(cid for fid in needed for cid in contra_by_fact.get(fid, ())))
        if vetoes:
            t["none_of"] = vetoes
        hits = {rid for rid, hit in matches.items() if _witness(t, hit, contra_matches.get(rid))}
        if hits:
            t["criteria"] = _criteria(t["all_of"], signals, vetoes, contradicts)
            hit_sets[t["name"]] = hits
            active.append((idx, t))
        else:
            unsupported.append(t["name"])
    if not (guidance or profile["locked_key_attributes"]):
        active = _order_active(active, hit_sets)
    types.extend(t for _, t in active)
    if not types:
        raise ValueError("全表未找到可由实际取值证实的产品类型，请核对主体和关键属性的标注。")
    for i, t in enumerate(types, 1):
        t["priority"] = i
    used = dict.fromkeys(s for t in types for group in t.get("all_of", []) for s in group)
    signals = {sid: signals[sid] for sid in used}
    used_c = dict.fromkeys(c for t in types for c in t.get("none_of", []))
    contradicts = {cid: contradicts[cid] for cid in used_c}
    keys = list(profile["locked_key_attributes"]) or list(dict.fromkeys(s["attr"] for s in signals.values()))
    return dict(rule_version=RULE_VERSION, signals=signals, contradicts=contradicts, subject_titles=subjects,
                key_attributes=keys, types=types, rationale=rationale, unsupported=unsupported,
                has_hierarchy=any(t["parent_type"] != t["name"] for t in types))


def classify_by_rules(state, taxonomy):
    matches = _match_rows(state["rows"], taxonomy["signals"])
    contra_matches = _match_rows(state["rows"], taxonomy.get("contradicts") or {}) if taxonomy.get("contradicts") else {}
    results = {}
    for row in state["rows"]:
        rid = row["id"]
        title = str((row.get("input") or {}).get("标题") or "").strip()
        subject = taxonomy["subject_titles"].get(title)
        if subject:
            sub = "未明确" if subject["kind"] == "主体待核" else subject["kind"]
            results[rid] = (sub, subject["kind"] + "，标题原文 “" + subject["quote"] + "”")
            continue
        results[rid] = ("未明确", "现有属性未同时满足任何细分的必要事实")
        for t in taxonomy["types"]:
            if not t.get("subject") and (proof := _witness(t, matches[rid], contra_matches.get(rid))):
                results[rid] = t["name"], "；".join(proof)
                break
    return results, []
