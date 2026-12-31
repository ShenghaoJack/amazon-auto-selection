"""Read-only opportunity, attribute-difference and review views for step 20."""
import hashlib
import json
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

import openpyxl

from core.category_config import REGION_PROFILE
from tools.product_innovation.sources import DIMENSIONS


def _json(path):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}


def _id(prefix, *parts):
    data = json.dumps(parts, ensure_ascii=False).encode()
    return prefix + hashlib.sha256(data).hexdigest()[:20]


def _records(path, sheet):
    if not path.is_file():
        return
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet not in book.sheetnames:
            return
        rows = iter(book[sheet].values)
        header = next(rows, ())
        for row in rows:
            yield dict(zip(header, row))
    finally:
        book.close()


def _inputs(root):
    voc = root / "19_VOC报告"
    fast = voc / "极速对齐分析"
    return (fast / "极速痛点好评对齐结果.json", fast / "需求机会与方案链.json",
            fast / f"{root.name}_极速痛点好评对齐报告.xlsx",
            voc / "1_采集原始数据" / "pangolinfo_reviews.jsonl",
            root / "19_新老品四维分析" / "innovation.json",
            root / "18_标准化" / f"{root.name}-属性标注-标准化交付.xlsx",
            Path(__file__).with_name("discovery_cases") / (root.name + ".json"),
            voc / "2_需求机会链" / "chain.json", voc / "2_需求机会链" / "需求机会链摘要.json",
            voc / "VOC流水线摘要.json")


def _review_index(path):
    reviews = {}
    if path.is_file():
        with path.open(encoding="utf-8-sig") as stream:
            for n, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                r = json.loads(line)
                key = r.get("reviewId")
                if not key:
                    continue
                item = dict(asin=r.get("asin") or "", text=r.get("content") or "",
                            date=r.get("date"), country=r.get("country"), line=n)
                if key in reviews:
                    prev = reviews[key]
                    if prev and (prev["asin"], prev["text"]) != (item["asin"], item["text"]):
                        reviews[key] = None
                else:
                    reviews[key] = item
    return reviews


@lru_cache(maxsize=3)
def _index(root, signature):
    aligned_path, chain_path, detail, raw_path, innovation, sheet, curated, full, status, pipeline = _inputs(root)
    aligned, chain, data = _json(aligned_path), _json(chain_path), _json(innovation)
    products = {p["asin"]: p for p in data.get("products", [])}
    catalog = {r["变体ASIN"]: r for r in _records(sheet, "属性标注") if r.get("变体ASIN")}
    raw = _review_index(raw_path)
    cards, evidence, diff, warnings = {}, [], [], []
    pairs = {}
    needs = aligned.get("needs")
    if needs is None:
        needs = chain.get("needs_chain", [])
    for n in needs:
        pair = (n.get("大类", ""), n.get("规范小类", ""))
        key = _id("OP-", root.name, *pair)
        pairs[pair] = key
        attrs = [v.strip() for v in str(n.get("关联步骤18属性") or "").split("、") if v.strip()]
        cards[key] = dict(id=key, title=n.get("Need本质需求") or pair[1], need=n.get("Need编号"),
                          source="步骤 20 机会链" if n.get("Open机会缺口") else "Need 待核",
                          attrs=attrs, gap=n.get("Open机会缺口"), solution=n.get("已有解法核查(步骤18实证)"),
                          concept=n.get("创新点"), plan=n.get("待验证方案"), priority=n.get("优先级"),
                          tradeoff="", scope=[], members=set(), deltas=[])
    seen = set()

    def link_review(cid, rid, asin, role, experience, subtype=""):
        # Current review_key is site::review_id; old workbooks used the native ID directly.
        rid = str(rid or "").split("::")[-1]
        r = raw.get(rid)
        if not r or not asin or r["asin"] != asin or not r["text"]:
            return False
        token = (cid, rid, role, experience)
        if token in seen:
            return True
        seen.add(token)
        product = catalog.get(asin, {})
        p = products.get(asin, {})
        evidence.append(dict(**r, rid=rid, card=cid, role=role, experience=experience,
                             card_title=cards[cid]["title"],
                             attributes={k:product[k] for k in cards[cid]["attrs"] if product.get(k) is not None},
                             brand=product.get("品牌") or p.get("brand"),
                             type=product.get("产品类型"), subtype=p.get("subtype") or subtype or product.get("产品细分类型")))
        cards[cid]["members"].add(asin)
        return True

    for r in _records(detail, "全量提取明细"):
        key = pairs.get((r.get("大类"), r.get("规范小类")))
        if key:
            link_review(key, r.get("review_key"), r.get("子ASIN") or r.get("变体ASIN"),
                        r.get("极性"), r.get("简短中文体验"), r.get("细分产品类型"))
    stage = _json(pipeline).get("voc_stage") or aligned.get("summary", {}).get("voc_stage")
    if stage == "full" and _json(status).get("status") == "complete":
        graph = _json(full)
        aspects = {x["evidence_id"]: x for x in graph.get("aspects", [])}
        solutions = {x["solution_id"]: x for x in graph.get("solutions", [])}
        cells = {x["cell_id"]: x for x in graph.get("standardized_cells", [])}
        need_titles = {x["need_id"]: x.get("outcome") for x in graph.get("needs", [])}
        for op in graph.get("opportunities", []):
            cid = op["open_id"]
            linked = [solutions[k] for k in op.get("solution_ids", []) if k in solutions]
            cards[cid] = dict(id=cid, title=op["remaining_gap"], need="、".join(op.get("need_ids", [])),
                              source="完整机会链", gap=op["remaining_gap"],
                              attrs=sorted({cells[k]["column"] for k in op.get("claimed_cells", []) if k in cells}),
                              solution="；".join(str(s.get("result") or s.get("status") or "") for s in linked),
                              tradeoff="；".join(op.get("tradeoffs", [])), concept="；".join(op.get("mechanisms", [])),
                              plan=op.get("validation_plan"), members=set(), deltas=[],
                              scope=[need_titles[k] for k in op.get("need_ids", []) if need_titles.get(k)])
            for key in op.get("evidence_ids", []):
                a = aspects.get(key, {})
                link_review(cid, a.get("review_key"), a.get("variant_asin"), a.get("evidence_role"), a.get("interpretation"))
    # A reviewed case is published only while every cited quotation still resolves.
    for c in _json(curated).get("cards", []):
        refs = c["references"]
        if not refs or not all((r := raw.get(x["rid"])) and r["asin"] == x["asin"]
                               and x["quote"] and x["quote"] in r["text"] for x in refs):
            warnings.append(f'{c["title"]}：原句或商品归属待复核')
            continue
        cid = c["id"]
        if cid in cards:
            raise ValueError("机会编号重复")
        cards[cid] = dict(c, source="试点自审", members=set(), deltas=[])
        for x in refs:
            link_review(cid, x["rid"], x["asin"], x["role"], x["quote"])
    for d in data.get("deltas", []):
        if d.get("dim") not in DIMENSIONS:
            continue
        members = set(filter(None, d["asins"].split("、")))
        did = _id("D-", root.name, d["subtype"], d["dim"], d["attr"], d["value"], d.get("kind"))
        related = []
        for cid, c in cards.items():
            if d["attr"] in c["attrs"] and members & c["members"]:
                related.append(cid)
                c["deltas"].append(did)
        diff.append(dict(id=did, title=f'{d["attr"]} · {d["value"]}', dim=d["dim"], attr=d["attr"],
                         subtype=d["subtype"], level=d["level"], task=d.get("task"), members=sorted(members),
                         examples=d.get("examples", []), related=related, old_n=d.get("old_n"),
                         old_count=d.get("old_count"), old_known=d.get("old_known")))
    subtypes = defaultdict(set)
    for e in evidence:
        if e["subtype"]:
            subtypes[e["card"]].add(e["subtype"])
    for c in cards.values():
        c["members"] = sorted(c["members"])
        c["subtypes"] = sorted(subtypes[c["id"]])
        c.pop("references", None)
    ordered = sorted(cards.values(), key=lambda c: c["source"] != "试点自审")
    if not innovation.is_file():
        warnings.append("尚无步骤 19 四维分析产物，机会与评论可先行核查。")
    if not raw_path.is_file():
        warnings.append("缺少原始评论文件，无法核验原句。")
    return ordered, diff, evidence, warnings


def discovery_page(root, query, market):
    root = Path(root)
    paths = _inputs(root)
    signature = tuple((p.stat().st_mtime_ns, p.stat().st_size) if p.is_file() else None for p in paths)
    cards, deltas, evidence, warnings = _index(root, signature)
    view = query.get("view", "cards")
    cid, did = query.get("card"), query.get("delta")
    sub, term = query.get("subtype"), query.get("search", "").strip().casefold()
    selected = {c["id"] for c in cards if (not cid or c["id"] == cid) and (not did or did in c["deltas"])}
    if view == "cards":
        rows = [c for c in cards if c["id"] in selected and (not sub or sub in c["subtypes"])]
    elif view == "deltas":
        rows = [d for d in deltas if (not cid or cid in d["related"]) and (not did or did == d["id"])
                and (not sub or sub == d["subtype"]) and (not query.get("dim") or query["dim"] == d["dim"])]
    elif view == "reviews":
        rows = [e for e in evidence if e["card"] in selected and (not sub or e["subtype"] == sub)]
    else:
        raise ValueError("无效的机会工作台页面")
    if term:
        rows = [r for r in rows if term in json.dumps(r, ensure_ascii=False).casefold()]
    size = 8
    pages = max(1, (len(rows) + size - 1) // size)
    page = min(pages, max(1, int(query.get("page") or 1)))
    domain = str(market or "").lower().removeprefix("www.")
    domains = {v["market"] for v in REGION_PROFILE.values() if v["market"]}
    return dict(ok=True, items=rows[(page-1)*size:page*size], page=page, pages=pages, total=len(rows),
                domain=domain if domain in domains else "", warnings=warnings, view=view)
