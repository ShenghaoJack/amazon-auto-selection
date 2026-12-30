# -*- coding: utf-8 -*-
"""极速全链路对齐 VOC 引擎（供 Step 20 `VOC_MODE=fast_aligned` 调用）。

六步闭环（全流程断点续跑 + 失败对半拆批自愈 + 优雅降级）：
  1. 极速提取打标：10 维通用大类静态前缀吃满缓存，25 条/批，16 并发，
     每批落盘 `extract_batches_cache.jsonl`；单批失败自动对半拆批降并发补试。
  2. 按大类严格同义归并：
     - Stage A：按 10 大类看 Top 120 高频原始小类，归纳核心规范小类 + 边界锚点（禁“其他细分体验”桶）；
     - Stage B：80 条/批长尾严格同义映射，不等价省略保留原名（带缓存 + 单批失败保留原名降级）。
  3. 字典级独立语义裁判：只审「原始小类 != 规范小类」的唯一映射对（80 对/批），
     仅输出驳回列表并退回原名（带缓存 + 单批失败优雅降级）。
  4. 轻量 Need / 步骤 18 解法实证 / Open / 创新点 / 待验证方案链：
     - 筛选全部核心小类（默认合计提及 >= 10，编号 N001~Nxxx）；
     - 映射步骤 18 功能属性列 → Python 0 Token 精确算出各配置痛点比实证；
     - 6 个/批并发合成 Need / 解决程度 / 已有解法核查 / Open 缺口 / 创新点 / 待验证方案（带缓存）。
  5. 多维关联导出（落盘于 `19_VOC报告/极速对齐分析/`）：
     - `<CAT>_VOC全量分析与机会方案总表.xlsx`（6 个互联 Sheet，关联 100% 品牌 / 父子 ASIN / 步骤 18 配置 / Need 方案）
     - `<CAT>_极速痛点好评对齐报告.xlsx`（3-Sheet 精简对齐表）
     - `极速痛点好评对齐结果.json` / `需求机会与方案链.json` / `极速对齐摘要.json`
     - `分类结果.json`（兼容 `annotate.derive_labels_from_opportunity`，0 Token 派生老版 14 表工作簿）
"""
from __future__ import annotations

import hashlib
import html as _html
import json
import os
import re
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import pandas as pd

from core.llm import LLMClient
from tools.voc.opportunity import review_key as make_review_key
from tools.voc.reference_categories import REFERENCE_TAGS, VERSION as REF_VERSION, metadata as ref_metadata
from tools.voc.storage import save_json

VERSION = "fast-aligned-v2.7"
EXTRACT_CACHE_VERSION = "ext-v3-nlp-clean"
CONSOLIDATE_VERSION = "con-v2-strict-dim"
JUDGE_VERSION = "judge-v2-strict-dim"
SYNTH_CHAIN_VERSION = "chain-v2-bilateral"
# 泛评小类保护集合：禁止被归并进“运行稳定性/可靠性”等具体功能小类，且不进入 Need 方案链
_GENERIC_EFFECT_SUBS = frozenset({"整体运行效果", "整体使用效果", "整体体验", "整体评价", "综合体验"})
CATEGORIES = tuple(REFERENCE_TAGS)
CAT_SET = set(CATEGORIES)
DEFAULT_EXTRACT_BATCH = 25
DEFAULT_SHORT_BATCH_MAX_CHARS = 8000
DEFAULT_LONG_REVIEW_CHARS = 600
DEFAULT_LONG_EXTRACT_BATCH = 6
DEFAULT_LONG_BATCH_MAX_CHARS = 10000
LONG_REVIEW_MAX_CHARS = 3000
ULTRA_LONG_SEG_CHARS = 2500
ULTRA_LONG_OVERLAP_CHARS = 500
DEFAULT_TAIL_BATCH = 80
DEFAULT_JUDGE_BATCH = 80
DEFAULT_WORKERS = 16
DEFAULT_NEED_MIN_MENTIONS = 10
MAX_REVIEW_CHARS = 900

LONG_REVIEW_NOTE = (
    "【长评论精提提醒】以下均为信息丰富的长评论，请逐段通读全文（含 Pros/Cons 列表、追评更正与文末补充），"
    "完整提取每一条独立的具体好评与痛点（切勿只提最显眼的几条而遗漏后半段如续航/清洁/配件/售后/性价比等要点；"
    "若开头或追评已更正此前误操作结论，以最新结论为准）：\n"
)

EXTRACT_SYSTEM_PREFIX = (
    "你是电商评论 VOC 分析专家。请对下面每条评论提取所有具体的正面好评(\"+\")和负面痛点(\"-\")，"
    "并直接归入以下 10 个通用大类之一（必须严格使用大类原名）：\n"
    + "\n".join(f"{i + 1}. {c}" for i, c in enumerate(CATEGORIES))
    + "\n\n规则：\n"
    "1. **标题与正文同等重要**：必须同时完整阅读评论标题与正文，标题中明确提到的核心痛点或好评不可遗漏；若一条评论同时包含好评和痛点，必须拆成多条记录；只提取对**当前所购商品**的真实体验，不要把用户提及的“之前买过的老款/其他品牌商品故障”误记为本品痛点。\n"
    "2. 小类名(sub)采用「具体部位/功能+属性」的中性命名（2~8个中文字，如“密封防漏性”“操作便捷性”“客服响应”），"
    "让好评和痛点能落到同一个中性小类下对齐；禁止空泛词（如“质量”“功能”“问题”“体验”）。\n"
    "3. **严禁脑补具体功能 & 严格区分“日常功能表现”与“硬件/供电/寿命故障”**：\n"
    "   - 对“works great / works well / love it”等泛泛称赞，严禁脑补成原文未提及的具体功能或部件小类；无具体细节时可不提取或仅归入“整体运行效果”；\n"
    "   - 若原文明确描述的是使用一段时间后彻底停机/损坏、供电或电池异常、部件断裂老化等可靠性问题，应归入「耐用性与可靠性」（如“整机使用寿命”“核心部件寿命”“供电稳定性”），不可一刀切归入日常功能表现类小类。\n"
    "4. 体验摘要(exp)用简短中文概括核心事实（不超过15字），不要照抄英文原句。\n"
    "5. 严格输出 JSON：{\"items\": [[评论序号整数, \"大类名\", \"中性小类名\", \"+\"或\"-\", \"简短中文体验\"], ...]}，"
    "不要输出任何多余文字。\n\n待分析评论：\n"
)

DESIGN_TAXONOMY_PROMPT = """你是电商 VOC 分类体系专家。下面是同一个大类下按频次排序的高频原始小类（格式：原始小类名 | 好评数/痛点数 | 示例体验）。
请为该大类归并出核心规范小类，并把下面**确实语义等价或高度近义**的原始小类映射到对应规范小类。

严格规则（防硬塞、防脑补、防跨维度合并）：
1. 规范小类数量控制在 **{target_min}~{target_max} 个**以内，名称必须**中性、具象（2~8个中文字）**，方便同时承载好评与痛点。
2. **只合并真正语义等价或同一部位/功能的近义表达**。
3. **严禁跨维度或跨概念硬塞**：「有无某功能/功能缺失」「规格或协议兼容性」「设置/操作便捷性」「强制依赖/强制注册」「传感器误报」「物理位置/防洒漏」与「运行准确性/长期稳定性」属于不同维度，不可互并；泛评小类（如“整体运行效果”）严禁并入任何具体的可靠性/稳定性小类，必须保留原名（在 map 中省略不写即可）。
4. 严禁输出“其他细分体验”之类的垃圾桶类别。
5. 严格输出 JSON（map 中**仅需包含需要改名合并的项**，保留原名的项可省略）：
{{"canonical": ["规范小类1", "规范小类2", ...], "map": {{"需合并的原始小类名": "规范小类名", ...}}}}
"""

MAP_TAIL_PROMPT = """你是严谨的电商 VOC 同义词归并专家。下面是【{cat}】大类已确立的核心规范小类及其边界锚点（括号内为该小类典型包含的原始表达）：
{canon_list}

请检查以下长尾原始小类（格式：原始小类名 | 真实体验摘要）：
{tail_lines}

严格规则（宁缺毋滥，严禁硬塞、脑补与跨维度合并）：
1. **只有当该原始小类与上述某个规范小类语义严格等价、属于同一部件/同一功能维度时**，才将其映射到该规范小类（目标名必须逐字来自上述清单）。
2. **严禁跨维度吸收**：凡涉及“功能有无/缺失”“协议或规格兼容性”“设置/操作便捷性”“强制依赖”“误报”等独立维度，严禁并入“准确性/稳定性”类规范小类；泛评小类（如“整体运行效果”）严禁并入任何具体稳定性小类。
3. **如果语义不完全匹配，或原文未提及某项技术/概念，必须直接省略不输出（系统将保留其原始小类名）！**
4. 严禁为了凑归并率而牵强联想，严禁输出“其他细分体验”。
5. 严格输出 JSON（仅输出确定需要合并改名的项）：{{"map": {{"原始小类名": "规范小类名", ...}}}}
"""

JUDGE_PREFIX = """你是严谨的电商 VOC 分类质量裁判。下面是一批【原始小类 → 规范小类】的归并映射（格式：[序号] 大类 | 原始小类（真实体验） => 规范小类）。
请逐条严格审核，找出**不合理的映射**并驳回。

什么是【必须驳回】的错误映射：
1. **概念漂移/张冠李戴**：原始小类与规范小类属于不同模块或不同功能（例如不同连接方式、不同部件、不同物理机理被混为一谈）。
2. **脑补未提及的专有技术/部件**：规范小类包含特定技术或部件词，但原始小类与真实体验中完全未提及且不能必然推出。
3. **语义过宽失真**：把非常具体的独立问题强行吞进过于笼统或勉强相关的类别。
4. **跨维度错位（红线必驳）**：“功能有无/功能缺失”“协议或规格兼容性”“设置/操作便捷性”“强制依赖/强制注册”“误报/计划丢失”与“运行准确性/长期稳定性”属于不同维度，互并一律驳回；泛评小类（如“整体运行效果”）被并入“运行稳定性/可靠性”等具体小类一律驳回。

什么是【合理应放行】的映射（不要驳回！）：
- 同义词、近义表达、或同一功能/部位的明确子现象。

规则：
- 只输出需要**驳回**的条目（合理的映射直接忽略不输出！）。
- 严格输出 JSON：{"reject": [[序号整数, "不超过10字的驳回理由"], ...]}，若本批全部合理则输出 {"reject": []}。

待审核映射列表：
"""

MAP_ATTR_PROMPT = """你是亚马逊选品与产品研发数据分析师。
下面是本类目步骤 18 标准化属性表的【功能/结构属性列清单】：
{attr_cols}

下面是基于全量评论清洗出的高频 VOC 核心小类（格式：[序号] 大类 / 规范小类 | 痛点X / 好评Y | 典型体验）：
{need_lines}

请为每个核心小类挑选 **1~3 个最相关的步骤 18 属性列**，用于后续量化核查“带该配置的产品是否解决了这个痛点”。
规则：
1. 属性名必须逐字来自上述【功能/结构属性列清单】，严禁自造列名。
2. 若某个小类属于纯服务/价格/物流（如客服响应、物流配送），在属性表里确实没有对应功能列，则返回空数组 `[]`。
3. 严格输出 JSON：{{"map": {{"序号整数字符串": ["属性列1", "属性列2"], ...}}}}
"""

SYNTH_CHAIN_PROMPT = """你是资深亚马逊硬科技产品经理与 VOC 需求架构师。
下面是一批基于全量真实评论聚合出的高频核心小类，以及**通过变体 ASIN 精确关联步骤 18 标准化属性表算出的真实配置痛点比数据**。

请严格基于提供的真实数据和体验样本，为每一条生成结构化的「Need → 已有解法核查 → Open 机会缺口 → 创新点 → 待验证方案」：

硬性要求：
1. **严禁编造数据**：所有痛点数、痛点比、已有配置效果必须严格引用下方提供的实证数据。
2. `need_statement`：1 句话精准提炼用户本质需求（≤35字），**必须保持中性与双边覆盖**：
   - 同时承接该小类下的高频好评与高频痛点；对存在双向偏差的维度（如尺寸偏大/偏小、容量或份量偏多/偏少、音量过吵/过弱、温度过冷/过热等），必须覆盖双向适配或可控范围（例如写“希望尺寸符合预期且适配使用空间”，不要只写单边“避免比预期小很多”）；
   - **严禁强加高频样本中未普遍存在的窄限定**（如不要把通用功能需求强行限定为某一种控制方式、特定使用人群或特定细分场景，除非下方样本确实集中于该特定群体/形态）。
3. `solution_status`：只能选以下 3 个之一：
   - `"未有效解决"`（高痛点比，且现有宣称功能配置下痛点比仍高，或缺乏有效解法）
   - `"部分解决"`（部分配置明显改善，但仍有显著残余痛点或新衍生痛点）
   - `"已较好解决"`（已有成熟配置痛点比明显偏低，属于行业基本功）
4. `existing_solutions`：2 句话总结市场现有解法及实证表现（引用步骤 18 真实配置对比数据，说明为什么还不够好）。
5. `open_gap`：1~2 句话明确指出**未满足的 Open 机会缺口与适用边界**（若已较好解决，明确说明“常规场景已成熟，仅剩XX细分边界”）。
6. `innovation_point`：1~2 句话提出**具体、可差异化的软硬件/结构/交互创新点**（若为高好评优势项，写明如何强化放大该卖点或锁定黄金配置）。
7. `proposal_to_verify`：1~2 句话写出**可执行的待验证方案与量化验收标准**（如具体结构参数、测试次数、成本/供应链核查点）。
8. `priority`：`"P0-核心突破"`（高频高痛点未解决）/ `"P1-重点改进"`（中高痛点部分解决）/ `"P2-卖点强化"`（高好评低痛点优势项，痛点比<30%）/ `"P2-基础跟进"`。

严格输出 JSON：
{{"items": [{{"id": 序号整数, "need_statement": "...", "solution_status": "...", "existing_solutions": "...", "open_gap": "...", "innovation_point": "...", "proposal_to_verify": "...", "priority": "..."}}, ...]}}

真实 VOC 与步骤 18 实证数据：
{blocks}
"""


SYNTH_NEED_ONLY_PROMPT = """你是资深亚马逊产品经理与 VOC 需求提炼专家。
下面是一批基于全量真实评论聚合出的高频核心小类，以及对应的痛点/好评计数与高频体验样本。

请为每一条提炼用户的本质需求（Need）与优先级（仅需提炼 Need，不需要生成 Open 缺口、已有解法或研发方案）：

硬性要求：
1. `need_statement`：1 句话精准提炼用户本质需求（≤35字），**必须保持中性与双边覆盖**：
   - 同时承接该小类下的高频好评与高频痛点；对存在双向偏差的维度（如尺寸偏大/偏小、容量或份量偏多/偏少、音量过吵/过弱、温度过冷/过热等），必须覆盖双向适配或可控范围；
   - 严禁把具体技术方案当成用户需求，严禁强加样本中未普遍存在的窄限定。
2. `priority`：只能选以下 4 个之一：
   - `"P0-核心痛点"`（高频且痛点占比高，严重影响核心体验）
   - `"P1-重点改进"`（中高痛点，存在明显改进空间）
   - `"P2-卖点强化"`（高好评低痛点优势项，痛点占比<30%）
   - `"P2-基础跟进"`（常规基础体验维度）

严格输出 JSON：
{{"items": [{{"id": 序号整数, "need_statement": "...", "priority": "..."}}, ...]}}

真实 VOC 高频核心小类数据：
{blocks}
"""


def _hash_key(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _load_jsonl_cache(path: Path, key_field: str = "key") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not path.is_file():
        return out
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                out[str(obj[key_field])] = obj
            except (ValueError, KeyError, TypeError):
                continue
    return out


def _append_jsonl_cache(path: Path, lock: threading.Lock, obj: dict) -> None:
    with lock:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(obj, ensure_ascii=False) + "\n")


def _review_text_snippet(row: dict) -> str:
    title = str(row.get("review_title") or row.get("title") or "").strip()
    body = str(row.get("review_body") or row.get("content") or "").strip()
    text = f"{title}. {body}" if title and body else (body or title)
    return text[:60]


_RE_HTML_BREAK = re.compile(r"(?i)<\s*(?:br\s*/?|/p|/div|/li)\s*>")
_RE_HTML_TAG = re.compile(r"</?[a-zA-Z][a-zA-Z0-9:-]{0,30}(?:\s+[^<>]{0,120})?/?>")
_RE_MEDIA_BOILERPLATE = re.compile(r"(?i)\bthe\s+media\s+could\s+not\s+be\s+loaded\.?")
_RE_URL = re.compile(r"https?://\S+")
_RE_EMOJI = re.compile(
    "["
    "\U0001F000-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F3FB-\U0001F3FF"
    "\uFE0E\uFE0F\u200D"
    "]+"
)
_RE_ZERO_WIDTH = re.compile(r"[\u200b-\u200f\ufeff\u2060]")
_RE_CTRL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_RE_MULTI_SPACE = re.compile(r"[ \t\r\f\v]+")
_RE_MULTI_NEWLINE = re.compile(r"\n{3,}")
_RE_REPEAT_PUNCT = re.compile(r"([!?！？。\.])\1{3,}")


def clean_review_text(text: str, *, preserve_newlines: bool = True) -> str:
    """轻量确定性 NLP 清洗：去除 HTML 标签/实体、表情符号、零宽字符、媒体加载占位符与多余空白。

    保留多语种字符、价格/规格符号（如 $199.99、2.4GHz、1/8、< 5 min）及自然段换行，不破坏语义与切段。
    """
    if not text:
        return ""
    s = str(text)
    s = _RE_HTML_BREAK.sub("\n", s)
    s = _RE_HTML_TAG.sub(" ", s)
    s = _html.unescape(s)
    s = _RE_MEDIA_BOILERPLATE.sub(" ", s)
    s = _RE_URL.sub(" ", s)
    s = _RE_EMOJI.sub("", s)
    s = s.replace("\u00a0", " ")
    s = _RE_ZERO_WIDTH.sub("", s)
    s = _RE_CTRL_CHARS.sub("", s)
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = _RE_REPEAT_PUNCT.sub(lambda m: m.group(1) * 2, s)
    if preserve_newlines:
        lines = [_RE_MULTI_SPACE.sub(" ", ln).strip() for ln in s.split("\n")]
        s = "\n".join(lines)
        s = _RE_MULTI_NEWLINE.sub("\n\n", s)
    else:
        s = _RE_MULTI_SPACE.sub(" ", s.replace("\n", " "))
    return s.strip()


def _prepare_cleaned_reviews(reviews: list[dict], site: str) -> tuple[list[dict], int, int]:
    """在提取与分流前统一清洗评论副本，同时锁定原始 review_key 确保下游溯源不变。"""
    out: list[dict] = []
    cleaned_count = 0
    chars_saved = 0
    for r in reviews:
        raw_title = str(r.get("review_title") or r.get("title") or "")
        raw_body = str(r.get("review_body") or r.get("content") or "")
        c_title = clean_review_text(raw_title, preserve_newlines=False)
        c_body = clean_review_text(raw_body, preserve_newlines=True)
        diff = (len(raw_title) + len(raw_body)) - (len(c_title) + len(c_body))
        if c_title != raw_title.strip() or c_body != raw_body.strip():
            cleaned_count += 1
            if diff > 0:
                chars_saved += diff
        copy_r = dict(r)
        if not copy_r.get("_forced_review_key"):
            copy_r["_forced_review_key"] = make_review_key(r, site)
        if not copy_r.get("_forced_quote"):
            copy_r["_forced_quote"] = _review_text_snippet(r)
        copy_r["review_title"] = c_title
        copy_r["title"] = c_title
        copy_r["review_body"] = c_body
        copy_r["content"] = c_body
        out.append(copy_r)
    return out, cleaned_count, chars_saved


def _review_char_len(r: dict) -> int:
    title = str(r.get("review_title") or r.get("title") or "").strip()
    body = str(r.get("review_body") or r.get("content") or "").strip()
    return len(title) + len(body)


def _split_text_natural(text: str, seg_chars: int = ULTRA_LONG_SEG_CHARS) -> list[str]:
    """按自然段落或句末边界将超长正文切分为 <= seg_chars 的多段，避免硬截断丢信息。"""
    s = text.strip()
    if len(s) <= seg_chars:
        return [s] if s else []
    segs: list[str] = []
    pos = 0
    n = len(s)
    min_cut = max(200, seg_chars // 2)
    while pos < n:
        end = min(n, pos + seg_chars)
        if end < n:
            window = s[pos:end]
            cut = -1
            for sep in ("\n\n", "\n", ". ", "! ", "? ", "。", "！", "？", "; ", "；"):
                idx = window.rfind(sep)
                if idx >= min_cut:
                    cut = idx + len(sep)
                    break
            if cut > 0:
                end = pos + cut
        piece = s[pos:end].strip()
        if piece:
            segs.append(piece)
        pos = end
    return segs


def _extract_tail_sentences(text: str, target_chars: int = ULTRA_LONG_OVERLAP_CHARS) -> str:
    """从上一段末尾按完整句子/段落边界回溯截取约 target_chars 字符，用于跨段语义衔接。"""
    s = text.strip()
    if len(s) <= target_chars:
        return s
    # Look slightly further back so we can snap cleanly to a sentence start without cutting mid-sentence
    lookback = min(len(s), target_chars + 160)
    window = s[-lookback:]
    search_end = min(len(window), lookback - max(200, target_chars // 2))
    best_start = -1
    for sep in ("\n\n", "\n", ". ", "! ", "? ", "。", "！", "？"):
        idx = window.find(sep, 0, search_end)
        if idx >= 0:
            cand = idx + len(sep)
            if best_start < 0 or cand < best_start:
                best_start = cand
    if best_start > 0 and len(window) - best_start >= 150:
        return window[best_start:].strip()
    # Fallback: snap to whitespace so we never split inside a word
    tail = s[-target_chars:]
    sp = tail.find(" ")
    return tail[sp + 1 :].strip() if 0 < sp < 40 else tail.strip()


def _expand_ultra_long_review(
    r: dict,
    site: str,
    max_chars: int,
    seg_chars: int = ULTRA_LONG_SEG_CHARS,
    overlap_chars: int = ULTRA_LONG_OVERLAP_CHARS,
) -> list[dict]:
    """单条评论超过 max_chars 时自动按段切块（附带约 500 字完整句前文衔接 + 共享原 review_key），实现 0 输入截断。"""
    if _review_char_len(r) <= max_chars:
        return [r]
    body = str(r.get("review_body") or r.get("content") or "").strip()
    segs = _split_text_natural(body, seg_chars=seg_chars)
    if len(segs) <= 1:
        return [r]
    rk = make_review_key(r, site)
    quote = _review_text_snippet(r)
    total = len(segs)
    out: list[dict] = []
    for k, seg in enumerate(segs, 1):
        copy_r = dict(r)
        copy_r["review_body"] = seg
        copy_r["content"] = seg
        copy_r["_forced_review_key"] = rk
        copy_r["_forced_quote"] = quote
        copy_r["_seg_tag"] = f"第{k}/{total}段"
        if k > 1 and overlap_chars > 0:
            copy_r["_prev_overlap"] = _extract_tail_sentences(segs[k - 2], target_chars=overlap_chars)
        out.append(copy_r)
    return out


# ================================================================ Step 1: Extract (with long-review lane + ultra-long chunking + split-in-half self-healing)
def _extract_single_chunk(
    rows: list[dict],
    site: str,
    llm_factory,
    tag: str,
    *,
    max_chars: int = MAX_REVIEW_CHARS,
    is_long: bool = False,
) -> list[dict]:
    lines = []
    for idx, r in enumerate(rows):
        title = str(r.get("review_title") or r.get("title") or "").strip()
        body = str(r.get("review_body") or r.get("content") or "").strip()
        seg_tag = str(r.get("_seg_tag") or "").strip()
        prev_overlap = str(r.get("_prev_overlap") or "").strip()
        if not title and not body:
            continue
        overlap_prefix = f"[前文衔接(仅供理解上下文，勿重复提取): {prev_overlap}] " if prev_overlap else ""
        if title and body:
            budget = max(80, max_chars - min(len(title), 160) - 24)
            body_s = (body[:budget] + "...") if len(body) > budget else body
            t_hdr = f"{title[:160]} | {seg_tag}" if seg_tag else title[:160]
            body_lbl = "本段正文" if prev_overlap else "正文"
            text = f"[标题: {t_hdr}] {overlap_prefix}{body_lbl}: {body_s}"
        elif title:
            t_hdr = f"{title[:max_chars]} | {seg_tag}" if seg_tag else title[:max_chars]
            text = f"[标题: {t_hdr}]"
        else:
            body_s = (body[:max_chars] + "...") if len(body) > max_chars else body
            text = f"[{seg_tag}] {overlap_prefix}{body_s}" if seg_tag else body_s
        lines.append(f"[{idx}] ({r.get('star', '')}★) {text}")
    if not lines:
        return []
    prompt = EXTRACT_SYSTEM_PREFIX + (LONG_REVIEW_NOTE if is_long else "") + "\n".join(lines)
    res = llm_factory().chat_json(prompt, temperature=0.1, max_tokens=4096, purpose=f"fast_extract_{tag}")
    raw_items = res.get("items", []) if isinstance(res, dict) else []
    parsed: list[dict] = []
    for it in raw_items:
        if not isinstance(it, list) or len(it) < 5:
            continue
        try:
            r_idx = int(it[0])
        except (TypeError, ValueError):
            continue
        if not (0 <= r_idx < len(rows)):
            continue
        cat = str(it[1]).strip()
        sub = str(it[2]).strip()
        pol = str(it[3]).strip()
        exp = str(it[4]).strip()
        if cat not in CAT_SET or not sub or pol not in ("+", "-"):
            continue
        r = rows[r_idx]
        parsed.append({
            "review_key": str(r.get("_forced_review_key") or make_review_key(r, site)),
            "parent_asin": str(r.get("parent_asin") or "").strip().upper(),
            "variant_asin": str(r.get("variant_asin") or r.get("asin") or "").strip().upper(),
            "star": r.get("star"),
            "title": str(r.get("review_title") or r.get("title") or "").strip()[:100],
            "quote": str(r.get("_forced_quote") or _review_text_snippet(r)),
            "category": cat,
            "raw_sub": sub,
            "polarity": "positive" if pol == "+" else "negative",
            "exp": exp,
        })
    return parsed


def _extract_chunk_with_split(
    rows: list[dict],
    site: str,
    llm_factory,
    tag: str,
    *,
    max_chars: int = MAX_REVIEW_CHARS,
    is_long: bool = False,
    depth: int = 0,
    max_depth: int = 4,
    log=print,
) -> list[dict]:
    """单批提取：重试 1 次后仍失败且样本 >= 2 时自动对半拆批自愈（最多拆 4 层，可一路拆至单条兜底）。"""
    last_exc = None
    for attempt in range(2):
        try:
            return _extract_single_chunk(rows, site, llm_factory, tag, max_chars=max_chars, is_long=is_long)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt == 0:
                time.sleep(0.5)
    if depth < max_depth and len(rows) >= 2:
        mid = len(rows) // 2
        log(f"[VOC极速] 批次 {tag}({len(rows)}条) 失败({last_exc})，自动对半拆批为 {mid}+{len(rows)-mid} 重试")
        left = _extract_chunk_with_split(
            rows[:mid], site, llm_factory, f"{tag}a",
            max_chars=max_chars, is_long=is_long, depth=depth + 1, max_depth=max_depth, log=log,
        )
        right = _extract_chunk_with_split(
            rows[mid:], site, llm_factory, f"{tag}b",
            max_chars=max_chars, is_long=is_long, depth=depth + 1, max_depth=max_depth, log=log,
        )
        return left + right
    raise last_exc  # type: ignore[misc]


def _pack_batches_by_budget(rows: list[dict], max_items: int, max_total_chars: int) -> list[list[dict]]:
    """双条件动态组批：同时受单批最大条数(max_items)与单批总字符预算(max_total_chars)约束，事前防止单批过重。"""
    if not rows:
        return []
    batches: list[list[dict]] = []
    cur: list[dict] = []
    cur_chars = 0
    for r in rows:
        item_chars = _review_char_len(r) + len(str(r.get("_prev_overlap") or ""))
        if cur and (len(cur) >= max_items or (max_total_chars > 0 and cur_chars + item_chars > max_total_chars)):
            batches.append(cur)
            cur = []
            cur_chars = 0
        cur.append(r)
        cur_chars += item_chars
    if cur:
        batches.append(cur)
    return batches


def _extract_batches(
    reviews: list[dict],
    site: str,
    llm_factory,
    cache_path: Path,
    *,
    batch_size: int = DEFAULT_EXTRACT_BATCH,
    short_batch_max_chars: int = DEFAULT_SHORT_BATCH_MAX_CHARS,
    long_review_chars: int = DEFAULT_LONG_REVIEW_CHARS,
    long_batch_size: int = DEFAULT_LONG_EXTRACT_BATCH,
    long_batch_max_chars: int = DEFAULT_LONG_BATCH_MAX_CHARS,
    long_max_chars: int = LONG_REVIEW_MAX_CHARS,
    workers: int = DEFAULT_WORKERS,
    log=print,
) -> tuple[list[dict], list[int], int]:
    cleaned_reviews, cleaned_cnt, chars_saved = _prepare_cleaned_reviews(reviews, site)
    if cleaned_cnt:
        log(f"[VOC极速] NLP 预清洗完成：净化 {cleaned_cnt}/{len(reviews)} 条评论（移除噪音 {chars_saved} 字符）")
    short_revs: list[dict] = []
    long_revs: list[dict] = []
    long_rev_count = 0
    ultra_long_count = 0
    for r in cleaned_reviews:
        if long_review_chars > 0 and _review_char_len(r) >= long_review_chars:
            long_rev_count += 1
            expanded = _expand_ultra_long_review(r, site, max_chars=long_max_chars)
            if len(expanded) > 1:
                ultra_long_count += 1
            long_revs.extend(expanded)
        else:
            short_revs.append(r)

    # Each entry: (rows, max_chars, is_long)
    batch_specs: list[tuple[list[dict], int, bool]] = []
    for chunk in _pack_batches_by_budget(short_revs, batch_size, short_batch_max_chars):
        batch_specs.append((chunk, MAX_REVIEW_CHARS, False))
    n_short_batches = len(batch_specs)
    for chunk in _pack_batches_by_budget(long_revs, long_batch_size, long_batch_max_chars):
        batch_specs.append((chunk, long_max_chars, True))
    n_long_batches = len(batch_specs) - n_short_batches
    if long_rev_count:
        ultra_note = f"，含 {ultra_long_count} 条超长评自动切段零截断→共 {len(long_revs)} 段" if ultra_long_count else ""
        log(
            f"[VOC极速] 长短评自动分流：常规 {len(short_revs)} 条（{n_short_batches} 批，≤{batch_size}条/≤{short_batch_max_chars}字）"
            f" + 长评精提 {long_rev_count} 条（{n_long_batches} 批，≤{long_batch_size}段/≤{long_batch_max_chars}字{ultra_note}）"
        )

    # Compute content-addressed batch keys so changing batch size/threshold never reuses mismatched old cache
    batch_keys: list[str] = []
    for rows_b, max_c_b, is_long_b in batch_specs:
        sig = [
            (str(r.get("_forced_review_key") or make_review_key(r, site)), str(r.get("_seg_tag") or ""))
            for r in rows_b
        ]
        batch_keys.append(_hash_key([EXTRACT_CACHE_VERSION, is_long_b, max_c_b, sig]))

    total_batches = len(batch_specs)
    cached_by_key: dict[str, list[dict]] = {}
    if cache_path.is_file():
        with cache_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    bkey = str(obj.get("batch_key") or "").strip()
                    if bkey:
                        cached_by_key[bkey] = list(obj.get("items") or [])
                except (ValueError, KeyError, TypeError):
                    continue
    cached: dict[int, list[dict]] = {
        i: cached_by_key[batch_keys[i]] for i in range(total_batches) if batch_keys[i] in cached_by_key
    }
    if cached:
        log(f"[VOC极速] 提取断点续跑：已复用 {len(cached)}/{total_batches} 批")

    lock = threading.Lock()
    failed: list[int] = []

    def run_one(b_idx: int, spec: tuple[list[dict], int, bool], *, allow_split: bool = False) -> list[dict] | None:
        rows, max_c, is_long = spec
        try:
            if allow_split:
                parsed = _extract_chunk_with_split(
                    rows, site, llm_factory, str(b_idx), max_chars=max_c, is_long=is_long, log=log
                )
            else:
                parsed = _extract_single_chunk(rows, site, llm_factory, str(b_idx), max_chars=max_c, is_long=is_long)
            _append_jsonl_cache(cache_path, lock, {"batch_idx": b_idx, "batch_key": batch_keys[b_idx], "items": parsed})
            return parsed
        except Exception as exc:  # noqa: BLE001
            log(f"[VOC极速] 提取批次 {b_idx} 暂未成功: {exc}")
            return None

    pending = [i for i in range(total_batches) if i not in cached]
    done = len(cached)
    first_round_failed: list[int] = []
    if pending:
        first = pending.pop(0)
        res = run_one(first, batch_specs[first], allow_split=False)
        if res is not None:
            cached[first] = res
            done += 1
        else:
            first_round_failed.append(first)

    if pending:
        max_w = max(1, min(workers, len(pending)))
        with ThreadPoolExecutor(max_workers=max_w, thread_name_prefix="voc-fast-ext") as ex:
            futs = {ex.submit(run_one, i, batch_specs[i], allow_split=False): i for i in pending}
            for fut in as_completed(futs):
                b_idx = futs[fut]
                res = fut.result()
                if res is not None:
                    cached[b_idx] = res
                    done += 1
                    if done % 30 == 0 or done == total_batches:
                        log(f"[VOC极速] 提取打标进度 {done}/{total_batches} 批")
                else:
                    first_round_failed.append(b_idx)

    # Low-concurrency auto-recovery round with split-in-half for any transient failures
    if first_round_failed:
        log(f"[VOC极速] 末尾降并发补跑 {len(first_round_failed)} 个失败批次（含自动对半拆批）...")
        retry_w = max(1, min(4, len(first_round_failed)))
        with ThreadPoolExecutor(max_workers=retry_w, thread_name_prefix="voc-fast-ext-retry") as ex:
            futs = {ex.submit(run_one, i, batch_specs[i], allow_split=True): i for i in first_round_failed}
            for fut in as_completed(futs):
                b_idx = futs[fut]
                res = fut.result()
                if res is not None:
                    cached[b_idx] = res
                else:
                    failed.append(b_idx)

    all_items: list[dict] = []
    for i in range(total_batches):
        all_items.extend(cached.get(i, []))
    if ultra_long_count:
        deduped: list[dict] = []
        seen_seg_keys: set[tuple[str, str, str, str]] = set()
        for it in all_items:
            k = (it["review_key"], it["category"], it["raw_sub"], it["polarity"])
            if k in seen_seg_keys:
                continue
            seen_seg_keys.add(k)
            deduped.append(it)
        all_items = deduped
    return all_items, sorted(failed), long_rev_count


# ================================================================ Step 2: Strict Consolidation (with cache + degradation)
def _consolidate_strict(
    items: list[dict],
    llm_factory,
    out_path: Path,
    *,
    tail_batch: int = DEFAULT_TAIL_BATCH,
    workers: int = DEFAULT_WORKERS,
    log=print,
) -> tuple[dict[str, dict[str, str]], list[str]]:
    by_cat: dict[str, dict[str, dict[str, Any]]] = defaultdict(
        lambda: defaultdict(lambda: {"pos": 0, "neg": 0, "exps": []})
    )
    for it in items:
        st = by_cat[it["category"]][it["raw_sub"]]
        st["pos" if it["polarity"] == "positive" else "neg"] += 1
        if len(st["exps"]) < 2 and it["exp"] and it["exp"] not in st["exps"]:
            st["exps"].append(it["exp"])

    stage_a_cache_path = out_path / "consolidate_stageA_cache.jsonl"
    stage_b_cache_path = out_path / "consolidate_stageB_cache.jsonl"
    stage_a_cache = _load_jsonl_cache(stage_a_cache_path)
    stage_b_cache = _load_jsonl_cache(stage_b_cache_path)
    lock_a = threading.Lock()
    lock_b = threading.Lock()
    degraded: list[str] = []

    def design_cat(cat: str):
        sub_dict = by_cat[cat]
        sorted_subs = sorted(sub_dict.items(), key=lambda x: -(x[1]["pos"] + x[1]["neg"]))
        if len(sorted_subs) <= 5:
            return cat, [k for k, _ in sorted_subs], {}, {k: k for k, _ in sorted_subs}, []
        top_n = sorted_subs[:120]
        tail_n = sorted_subs[120:]
        cache_key = _hash_key([CONSOLIDATE_VERSION, cat, [s for s, _ in top_n]])
        if cache_key in stage_a_cache:
            rec = stage_a_cache[cache_key]
            return cat, rec["canon"], rec["anchors"], rec["map"], tail_n

        if len(sorted_subs) >= 1000:
            tmin, tmax = 18, 25
        elif len(sorted_subs) >= 400:
            tmin, tmax = 12, 18
        else:
            tmin, tmax = 8, 14

        lines = [f"当前大类：{cat}（共 {len(sorted_subs)} 个原始小类，以下为 Top {len(top_n)} 高频项）"]
        for s, st in top_n:
            lines.append(f"- {s} | 好评{st['pos']}/痛点{st['neg']} | {'；'.join(st['exps'])}")
        prompt = DESIGN_TAXONOMY_PROMPT.format(target_min=tmin, target_max=tmax) + "\n" + "\n".join(lines)
        try:
            res = llm_factory().chat_json(prompt, temperature=0.1, max_tokens=4096, purpose=f"fast_design_{cat}")
            canon = [
                str(x).strip()
                for x in (res.get("canonical") or [])
                if str(x).strip() and str(x).strip() != "其他细分体验"
            ]
            canon_set = set(canon)
            mp_raw = res.get("map") or {}
            clean_map: dict[str, str] = {}
            anchors: dict[str, list[str]] = defaultdict(list)
            for s, _ in top_n:
                if s in _GENERIC_EFFECT_SUBS:
                    clean_map[s] = s
                    continue
                v = str(mp_raw.get(s) or "").strip()
                if v in canon_set:
                    clean_map[s] = v
                    if len(anchors[v]) < 4 and s not in anchors[v]:
                        anchors[v].append(s)
                else:
                    clean_map[s] = s
            anchors_dict = dict(anchors)
            _append_jsonl_cache(
                stage_a_cache_path, lock_a,
                {"key": cache_key, "cat": cat, "canon": canon, "anchors": anchors_dict, "map": clean_map},
            )
            return cat, canon, anchors_dict, clean_map, tail_n
        except Exception as exc:  # noqa: BLE001
            log(f"[VOC极速] Stage A 大类 {cat} 归并降级(保留原名): {exc}")
            degraded.append(f"stageA:{cat}")
            return cat, [s for s, _ in top_n], {}, {s: s for s, _ in top_n}, tail_n

    cat_maps: dict[str, dict[str, str]] = {}
    tail_tasks = []
    active_cats = [c for c in CATEGORIES if c in by_cat]
    if active_cats:
        with ThreadPoolExecutor(max_workers=min(10, len(active_cats)), thread_name_prefix="voc-fast-conA") as ex:
            futs = [ex.submit(design_cat, c) for c in active_cats]
            for fut in as_completed(futs):
                c, canon, anchors, mp, tail_n = fut.result()
                cat_maps[c] = mp
                for ci in range(0, len(tail_n), tail_batch):
                    tail_tasks.append((c, canon, anchors, tail_n[ci : ci + tail_batch], ci // tail_batch))

    def map_tail(cat: str, canon: list[str], anchors: dict, chunk: list, ci: int):
        cache_key = _hash_key([CONSOLIDATE_VERSION, cat, canon, [s for s, _ in chunk]])
        if cache_key in stage_b_cache:
            return cat, stage_b_cache[cache_key]["map"]
        canon_set = set(canon)
        canon_lines = []
        for idx, cname in enumerate(canon, 1):
            anc = anchors.get(cname) or []
            anc_str = f"（例：{' / '.join(anc[:3])}）" if anc else ""
            canon_lines.append(f"{idx}. {cname}{anc_str}")
        tail_lines = "\n".join(f"- {s} | {st['exps'][0] if st['exps'] else ''}" for s, st in chunk)
        prompt = MAP_TAIL_PROMPT.format(cat=cat, canon_list="\n".join(canon_lines), tail_lines=tail_lines)
        try:
            res = llm_factory().chat_json(prompt, temperature=0.05, max_tokens=3072, purpose=f"fast_tail_{cat}_{ci}")
            mp_raw = res.get("map") or {}
            out = {
                s: (
                    s
                    if s in _GENERIC_EFFECT_SUBS
                    else (str(mp_raw.get(s) or "").strip() if str(mp_raw.get(s) or "").strip() in canon_set else s)
                )
                for s, _ in chunk
            }
            _append_jsonl_cache(stage_b_cache_path, lock_b, {"key": cache_key, "cat": cat, "map": out})
            return cat, out
        except Exception as exc:  # noqa: BLE001
            log(f"[VOC极速] Stage B 长尾批次 {cat}#{ci} 降级(保留原名): {exc}")
            degraded.append(f"stageB:{cat}#{ci}")
            return cat, {s: s for s, _ in chunk}

    if tail_tasks:
        log(f"[VOC极速] 严格同义归并：长尾 {len(tail_tasks)} 批（{tail_batch}条/批）")
        with ThreadPoolExecutor(max_workers=min(workers, len(tail_tasks)), thread_name_prefix="voc-fast-conB") as ex:
            futs = [ex.submit(map_tail, c, cn, anc, ch, ci) for c, cn, anc, ch, ci in tail_tasks]
            for fut in as_completed(futs):
                c, mp = fut.result()
                cat_maps[c].update(mp)

    return cat_maps, degraded


# ================================================================ Step 3: Dict-level Semantic Judge (with cache + degradation)
def _judge_mapping_dict(
    items: list[dict],
    llm_factory,
    out_path: Path,
    *,
    judge_batch: int = DEFAULT_JUDGE_BATCH,
    workers: int = DEFAULT_WORKERS,
    log=print,
) -> tuple[list[dict], int, int, list[str]]:
    """字典级独立语义裁判：仅审核 `raw_sub != sub` 的唯一映射对，驳回项退回 `raw_sub`。"""
    pair_info: dict[tuple[str, str, str], dict[str, Any]] = defaultdict(lambda: {"cnt": 0, "exps": []})
    for it in items:
        raw = it["raw_sub"]
        canon = it["sub"]
        if raw == canon:
            continue
        info = pair_info[(it["category"], raw, canon)]
        info["cnt"] += 1
        exp = it["exp"]
        if exp and len(info["exps"]) < 2 and exp not in info["exps"]:
            info["exps"].append(exp)

    pairs = sorted(pair_info.items(), key=lambda x: -x[1]["cnt"])
    if not pairs:
        return [], 0, 0, []

    judge_cache_path = out_path / "judge_cache.jsonl"
    judge_cache = _load_jsonl_cache(judge_cache_path)
    lock_j = threading.Lock()
    degraded: list[str] = []

    batches = [pairs[i : i + judge_batch] for i in range(0, len(pairs), judge_batch)]
    log(f"[VOC极速] 字典级独立语义裁判：审核 {len(pairs)} 对映射（{len(batches)} 批）")

    def judge_one(b_idx: int, chunk: list) -> list[dict]:
        cache_key = _hash_key([JUDGE_VERSION, [[c, raw, canon] for (c, raw, canon), _ in chunk]])
        if cache_key in judge_cache:
            return judge_cache[cache_key]["rejected"]
        lines = []
        for idx, ((c, raw, canon), info) in enumerate(chunk):
            lines.append(f"[{idx}] {c} | {raw}（{'；'.join(info['exps'])}） => {canon}")
        prompt = JUDGE_PREFIX + "\n".join(lines)
        try:
            res = llm_factory().chat_json(prompt, temperature=0.05, max_tokens=2048, purpose=f"fast_judge_{b_idx}")
            rejs = res.get("reject", []) if isinstance(res, dict) else []
            out = []
            for entry in rejs:
                if not isinstance(entry, list) or not entry:
                    continue
                try:
                    i_idx = int(entry[0])
                except (TypeError, ValueError):
                    continue
                if 0 <= i_idx < len(chunk):
                    reason = str(entry[1]).strip() if len(entry) > 1 else ""
                    (c, raw, canon), info = chunk[i_idx]
                    out.append({
                        "category": c,
                        "raw_sub": raw,
                        "rejected_canon": canon,
                        "count": info["cnt"],
                        "reason": reason,
                        "sample_exps": info["exps"],
                    })
            _append_jsonl_cache(judge_cache_path, lock_j, {"key": cache_key, "rejected": out})
            return out
        except Exception as exc:  # noqa: BLE001
            log(f"[VOC极速] 裁判批次 #{b_idx} 降级(本批暂放行): {exc}")
            degraded.append(f"judge:#{b_idx}")
            return []

    rejected: list[dict] = []
    rejected.extend(judge_one(0, batches[0]))
    if len(batches) > 1:
        with ThreadPoolExecutor(max_workers=min(workers, len(batches) - 1), thread_name_prefix="voc-fast-judge") as ex:
            futs = [ex.submit(judge_one, i, batches[i]) for i in range(1, len(batches))]
            for fut in as_completed(futs):
                rejected.extend(fut.result())

    rej_keys = {(r["category"], r["raw_sub"], r["rejected_canon"]) for r in rejected}
    reverted = 0
    for it in items:
        if (it["category"], it["raw_sub"], it["sub"]) in rej_keys:
            it["sub"] = it["raw_sub"]
            reverted += 1
    return rejected, len(pairs), reverted, degraded


def _unify_cross_category_subs(items: list[dict], log=print) -> tuple[dict[str, str], int]:
    """将跨大类出现的同名规范小类统一收口到提及最多的主导大类（0 Token 确定性去重）。"""
    cat_rank = {c: i for i, c in enumerate(CATEGORIES)}
    sub_cat_counts: dict[str, Counter] = defaultdict(Counter)
    for it in items:
        sub = str(it.get("sub") or "").strip()
        cat = str(it.get("category") or "").strip()
        if sub and cat:
            sub_cat_counts[sub][cat] += 1

    dominant_map: dict[str, str] = {}
    for sub, cnts in sub_cat_counts.items():
        if len(cnts) > 1:
            best_cat = sorted(cnts.items(), key=lambda x: (-x[1], cat_rank.get(x[0], 999)))[0][0]
            dominant_map[sub] = best_cat

    if not dominant_map:
        return {}, 0

    moved_rows = 0
    for it in items:
        sub = str(it.get("sub") or "").strip()
        target_cat = dominant_map.get(sub)
        if target_cat and it.get("category") != target_cat:
            it["category"] = target_cat
            moved_rows += 1

    samples = "、".join(f"「{s}」→「{c}」" for s, c in list(dominant_map.items())[:5])
    log(f"[VOC极速] 跨大类同名小类收口：统一 {len(dominant_map)} 个小类（归并 {moved_rows} 条），例：{samples}")
    return dominant_map, moved_rows


def _dedup_per_review_after_unify(items: list[dict], log=print) -> tuple[list[dict], int]:
    """归并及跨大类收口后的同评去重：同一条评论内 (review_key, 大类, 规范小类, 极性) 只保留 1 条，防止超长评跨段重复计数。"""
    deduped: list[dict] = []
    seen: set[tuple[str, str, str, str]] = set()
    removed = 0
    for it in items:
        key = (
            str(it.get("review_key") or ""),
            str(it.get("category") or ""),
            str(it.get("sub") or ""),
            str(it.get("polarity") or ""),
        )
        if key in seen:
            removed += 1
            continue
        seen.add(key)
        deduped.append(it)
    if removed:
        log(f"[VOC极速] 归并后同评去重：合并 {removed} 条同评论同小类重复记录")
    return deduped, removed


# ================================================================ Step 4: Lightweight Need / Step18 Check / Open / Proposal Chain
def _load_step18_and_step14_meta(
    cat_dir: str | Path | None,
    cat_name: str,
    traffic_xlsx: str | None = None,
) -> tuple[pd.DataFrame | None, list[str], dict[str, dict], dict[str, str]]:
    """读取步骤 18 标准化属性表与步骤 14 流量拆分表，构建品牌/价格/产品类型/功能属性字典。"""
    df18: pd.DataFrame | None = None
    feature_cols: list[str] = []
    va_meta: dict[str, dict] = {}
    pa_brand: dict[str, str] = {}

    if cat_dir:
        cdir = Path(cat_dir)
        s18_dir = cdir / "18_标准化"
        s18_candidates = [
            s18_dir / f"{cat_name}-属性标注-标准化交付.xlsx",
            *(sorted(s18_dir.glob("*-标准化交付.xlsx")) if s18_dir.is_dir() else []),
        ]
        s18_path = next((p for p in s18_candidates if p.is_file()), None)
        if s18_path is not None:
            try:
                raw18 = pd.read_excel(s18_path, sheet_name="属性标注")
                if "变体ASIN" in raw18.columns:
                    raw18["va"] = raw18["变体ASIN"].astype(str).str.strip().str.upper()
                    raw18["pa"] = raw18.get("父ASIN", pd.Series("", index=raw18.index)).astype(str).str.strip().str.upper()
                    cols = list(raw18.columns)
                    start_idx = cols.index("新老品") + 1 if "新老品" in cols else max(0, len(cols) - 20)
                    feature_cols = [c for c in cols[start_idx:] if c not in ("va", "pa")]
                    df18 = raw18.drop_duplicates(subset=["va"]).copy()
                    for _, r in df18.iterrows():
                        va, pa = r["va"], r["pa"]
                        br = str(r.get("品牌") or "").strip()
                        if br in ("nan", "None"):
                            br = ""
                        pt = str(r.get("产品类型") or "").strip()
                        if pt in ("nan", "None"):
                            pt = ""
                        st = str(r.get("产品细分类型") or r.get("细分产品类型") or "").strip()
                        if st in ("nan", "None"):
                            st = ""
                        if not st:
                            st = pt
                        if va and va not in va_meta:
                            va_meta[va] = {
                                "父ASIN": pa,
                                "品牌": br,
                                "产品类型": pt,
                                "细分产品类型": st,
                                "价格($)": pd.to_numeric(r.get("价格($)"), errors="coerce"),
                                "变体月销额": pd.to_numeric(r.get("变体月销额"), errors="coerce"),
                            }
                        if pa and br and pa not in pa_brand:
                            pa_brand[pa] = br
            except Exception:  # noqa: BLE001
                df18 = None

        # 优先补充读取步骤19关联工作簿中的「唯一ASIN属性汇总」sheet（兼容单行/双行表头）
        from tools.voc.pipeline import UNIQUE_SUMMARY_SHEET, unique_asin_summary_source
        u_path = traffic_xlsx if (traffic_xlsx and Path(traffic_xlsx).is_file()) else unique_asin_summary_source(str(cdir))
        if u_path and Path(u_path).is_file():
            try:
                import openpyxl
                wb = openpyxl.load_workbook(u_path, read_only=True, data_only=True)
                try:
                    if UNIQUE_SUMMARY_SHEET in wb.sheetnames:
                        ws = wb[UNIQUE_SUMMARY_SHEET]
                        it = ws.iter_rows(values_only=True)
                        first = [str(c or "").strip() for c in next(it, ())]
                        hdr = first if ("变体ASIN" in first or "父ASIN" in first) else [str(c or "").strip() for c in next(it, ())]
                        idx = {name: i for i, name in enumerate(hdr)}
                        for row in it:
                            if not row or not any(row):
                                continue
                            va = str(row[idx["变体ASIN"]] if "变体ASIN" in idx and idx["变体ASIN"] < len(row) else "" or "").strip().upper()
                            pa = str(row[idx["父ASIN"]] if "父ASIN" in idx and idx["父ASIN"] < len(row) else "" or "").strip().upper()
                            br = str(row[idx["品牌"]] if "品牌" in idx and idx["品牌"] < len(row) else "" or "").strip()
                            pt = str(row[idx["产品类型"]] if "产品类型" in idx and idx["产品类型"] < len(row) else "" or "").strip()
                            st_col = "产品细分类型" if "产品细分类型" in idx else ("细分产品类型" if "细分产品类型" in idx else "")
                            st = str(row[idx[st_col]] if st_col and idx[st_col] < len(row) else "" or "").strip() or pt
                            if br in ("nan", "None"):
                                br = ""
                            if pt in ("nan", "None"):
                                pt = ""
                            if st in ("nan", "None"):
                                st = ""
                            if va:
                                cur = va_meta.get(va)
                                if cur is None:
                                    va_meta[va] = {
                                        "父ASIN": pa,
                                        "品牌": br,
                                        "产品类型": pt,
                                        "细分产品类型": st,
                                        "价格($)": pd.to_numeric(row[idx["价格($)"]] if "价格($)" in idx and idx["价格($)"] < len(row) else None, errors="coerce"),
                                        "变体月销额": pd.to_numeric(row[idx["变体月销额"]] if "变体月销额" in idx and idx["变体月销额"] < len(row) else None, errors="coerce"),
                                    }
                                else:
                                    if st:
                                        cur["细分产品类型"] = st
                                    if pt and not cur.get("产品类型"):
                                        cur["产品类型"] = pt
                                    if pa and not cur.get("父ASIN"):
                                        cur["父ASIN"] = pa
                                    if br and not cur.get("品牌"):
                                        cur["品牌"] = br
                            if pa and br and pa not in pa_brand:
                                pa_brand[pa] = br
                finally:
                    wb.close()
            except Exception:  # noqa: BLE001
                pass

    return df18, feature_cols, va_meta, pa_brand


def _run_opportunity_chain(
    df_detail: pd.DataFrame,
    sub_rows: list[dict],
    df18: pd.DataFrame | None,
    feature_cols: list[str],
    llm_factory,
    out_path: Path,
    *,
    min_mentions: int = DEFAULT_NEED_MIN_MENTIONS,
    workers: int = DEFAULT_WORKERS,
    log=print,
) -> tuple[list[dict], list[dict], list[str]]:
    """阶段 5：对全部核心小类（>= min_mentions，排除泛评小类）跑步骤 18 实证核查 + Need/Open/创新点/待验证方案链。"""
    cand_rows = [
        r for r in sub_rows
        if r["合计提及数"] >= min_mentions and str(r.get("规范小类") or "").strip() not in _GENERIC_EFFECT_SUBS
    ]
    if not cand_rows:
        return [], [], []

    degraded: list[str] = []
    attr_cache_path = out_path / "chain_attr_map_cache.jsonl"
    synth_cache_path = out_path / "chain_synth_cache.jsonl"
    attr_cache = _load_jsonl_cache(attr_cache_path)
    synth_cache = _load_jsonl_cache(synth_cache_path)
    lock_attr = threading.Lock()
    lock_synth = threading.Lock()

    # Step 5A: Map each core subcategory to 1~3 Step 18 feature columns
    need_attrs: dict[int, list[str]] = {i: [] for i in range(len(cand_rows))}
    if df18 is not None and feature_cols:
        fcol_set = set(feature_cols)
        map_batches = [list(range(i, min(i + 60, len(cand_rows)))) for i in range(0, len(cand_rows), 60)]

        def map_attr_one(bi: int, idxs: list[int]):
            ckey = _hash_key([feature_cols, [(cand_rows[i]["大类"], cand_rows[i]["规范小类"]) for i in idxs]])
            if ckey in attr_cache:
                return {int(k): v for k, v in attr_cache[ckey]["map"].items()}
            lines = [
                f"[{i}] {cand_rows[i]['大类']} / {cand_rows[i]['规范小类']} | "
                f"痛点{cand_rows[i]['痛点提及数']}/好评{cand_rows[i]['好评提及数']} | "
                f"{(cand_rows[i]['代表痛点摘要'] or cand_rows[i]['代表好评摘要'])[:45]}"
                for i in idxs
            ]
            prompt = MAP_ATTR_PROMPT.format(attr_cols="、".join(feature_cols), need_lines="\n".join(lines))
            try:
                res = llm_factory().chat_json(prompt, temperature=0.05, max_tokens=3072, purpose=f"chain_map_attrs_{bi}")
                raw_mp = res.get("map", {}) if isinstance(res, dict) else {}
                mapped = {
                    i: [str(c).strip() for c in (raw_mp.get(str(i)) or []) if str(c).strip() in fcol_set][:3]
                    for i in idxs
                }
                _append_jsonl_cache(attr_cache_path, lock_attr, {"key": ckey, "map": {str(k): v for k, v in mapped.items()}})
                return mapped
            except Exception as exc:  # noqa: BLE001
                log(f"[VOC极速] 步骤18属性映射批次 #{bi} 降级: {exc}")
                degraded.append(f"chain_attr:#{bi}")
                return {i: [] for i in idxs}

        with ThreadPoolExecutor(max_workers=min(len(map_batches), 4), thread_name_prefix="voc-chain-attr") as ex:
            for fut in as_completed([ex.submit(map_attr_one, bi, b) for bi, b in enumerate(map_batches)]):
                need_attrs.update(fut.result())

    # Step 5B: Deterministic empirical solution check against Step 18 (0 tokens)
    merged = None
    if df18 is not None and feature_cols and not df_detail.empty:
        d_tmp = df_detail.copy()
        d_tmp["va"] = d_tmp["子ASIN"].astype(str).str.strip().str.upper()
        merged = d_tmp.merge(df18[["va"] + feature_cols], on="va", how="inner")

    sol_check_rows: list[dict] = []
    need_blocks: dict[int, str] = {}
    for idx, r in enumerate(cand_rows):
        cat, sub = r["大类"], r["规范小类"]
        need_id = f"N{idx + 1:03d}"
        g_all = df_detail[(df_detail["大类"] == cat) & (df_detail["规范小类"] == sub)]
        neg_samples = [x for x, _ in Counter(g_all[g_all["极性"] == "痛点"]["简短中文体验"].dropna().astype(str)).most_common(8)]
        pos_samples = [x for x, _ in Counter(g_all[g_all["极性"] == "好评"]["简短中文体验"].dropna().astype(str)).most_common(5)]

        emp_lines = []
        if merged is not None and need_attrs[idx]:
            g_m = merged[(merged["大类"] == cat) & (merged["规范小类"] == sub)]
            for col in need_attrs[idx]:
                if col not in g_m.columns:
                    continue
                for val, gv in g_m.groupby(col):
                    val_s = str(val).strip()
                    if not val_s or val_s in ("nan", "None"):
                        continue
                    pos_c = int((gv["极性"] == "好评").sum())
                    neg_c = int((gv["极性"] == "痛点").sum())
                    tot_c = pos_c + neg_c
                    if tot_c < 3:
                        continue
                    pr = round(neg_c / tot_c * 100, 1)
                    n_vars = int(gv["va"].nunique())
                    sample_neg = "；".join(
                        list(dict.fromkeys(gv[gv["极性"] == "痛点"]["简短中文体验"].dropna().astype(str).tolist()))[:2]
                    )
                    sol_check_rows.append({
                        "Need编号": need_id,
                        "大类": cat,
                        "规范小类": sub,
                        "关联步骤18属性": col,
                        "属性配置值": val_s,
                        "匹配变体数": n_vars,
                        "好评数": pos_c,
                        "痛点数": neg_c,
                        "合计提及": tot_c,
                        "痛点占比(%)": pr,
                        "代表痛点体验": sample_neg,
                    })
                    emp_lines.append(f"    * {col}={val_s}: 变体{n_vars}个, 好评{pos_c}/痛点{neg_c} (痛点比{pr}%)")

        emp_text = "\n".join(emp_lines[:10]) if emp_lines else "    * （无直接对应步骤18功能属性列，属服务/定价/通用体验维度）"
        need_blocks[idx] = (
            f"[{idx}] {need_id} | {cat} / {sub}\n"
            f"  - 全量指标: 痛点={r['痛点提及数']}, 好评={r['好评提及数']}, 痛点比={r['痛点占比(%)']}%, "
            f"涉及父ASIN={r['涉及父ASIN数']}, 变体={r['涉及子ASIN数']}\n"
            f"  - 高频痛点样本: {'；'.join(neg_samples[:6])}\n"
            f"  - 高频好评样本: {'；'.join(pos_samples[:4])}\n"
            f"  - 步骤18已有配置实证对比:\n{emp_text}"
        )

    # Step 5C: Parallel synthesis (6 Needs/batch, 16 workers, cached)
    batch_sz = 6
    synth_batches = [list(range(i, min(i + batch_sz, len(cand_rows)))) for i in range(0, len(cand_rows), batch_sz)]
    log(f"[VOC极速] 轻量方案链：为 {len(cand_rows)} 个核心小类生成 Need/Open/创新点/待验证方案（{len(synth_batches)} 批）")

    def synth_one(bi: int, idxs: list[int]) -> list[dict]:
        ckey = _hash_key([SYNTH_CHAIN_VERSION] + [need_blocks[i] for i in idxs])
        if ckey in synth_cache:
            return synth_cache[ckey]["items"]
        blocks = "\n\n".join(need_blocks[i] for i in idxs)
        prompt = SYNTH_CHAIN_PROMPT.format(blocks=blocks)
        try:
            res = llm_factory().chat_json(prompt, temperature=0.15, max_tokens=4096, purpose=f"chain_synth_{bi}")
            got = res.get("items", []) if isinstance(res, dict) else []
            _append_jsonl_cache(synth_cache_path, lock_synth, {"key": ckey, "items": got})
            return got
        except Exception as exc:  # noqa: BLE001
            log(f"[VOC极速] 方案链合成批次 #{bi} 降级: {exc}")
            degraded.append(f"chain_synth:#{bi}")
            return []

    synth_by_idx: dict[int, dict] = {}
    with ThreadPoolExecutor(max_workers=min(workers, len(synth_batches)), thread_name_prefix="voc-chain-synth") as ex:
        for fut in as_completed([ex.submit(synth_one, bi, b) for bi, b in enumerate(synth_batches)]):
            for it in fut.result():
                try:
                    synth_by_idx[int(it.get("id"))] = it
                except (TypeError, ValueError):
                    continue

    chain_rows: list[dict] = []
    for idx, r in enumerate(cand_rows):
        need_id = f"N{idx + 1:03d}"
        s = synth_by_idx.get(idx, {})
        chain_rows.append({
            "Need编号": need_id,
            "优先级": s.get("priority", "P2-基础跟进"),
            "大类": r["大类"],
            "规范小类": r["规范小类"],
            "痛点提及数": int(r["痛点提及数"]),
            "好评提及数": int(r["好评提及数"]),
            "痛点占比(%)": float(r["痛点占比(%)"]),
            "涉及父ASIN数": int(r["涉及父ASIN数"]),
            "涉及变体ASIN数": int(r["涉及子ASIN数"]),
            "关联步骤18属性": "、".join(need_attrs[idx]),
            "Need本质需求": s.get("need_statement", ""),
            "解决程度判定": s.get("solution_status", ""),
            "已有解法核查(步骤18实证)": s.get("existing_solutions", ""),
            "Open机会缺口": s.get("open_gap", ""),
            "创新点": s.get("innovation_point", ""),
            "待验证方案": s.get("proposal_to_verify", ""),
        })

    return chain_rows, sol_check_rows, degraded


def _synthesize_needs_only(
    df_detail: pd.DataFrame,
    sub_rows: list[dict],
    llm_factory,
    out_path: Path,
    *,
    min_mentions: int = DEFAULT_NEED_MIN_MENTIONS,
    workers: int = DEFAULT_WORKERS,
    log=print,
) -> tuple[list[dict], list[str]]:
    """精简阶段：仅对高频核心小类（>= min_mentions，排除泛评小类）提炼 Need 本质需求与优先级（不跑步骤18解法核查/Open/方案）。"""
    cand_rows = [
        r for r in sub_rows
        if r["合计提及数"] >= min_mentions and str(r.get("规范小类") or "").strip() not in _GENERIC_EFFECT_SUBS
    ]
    if not cand_rows:
        return [], []

    degraded: list[str] = []
    cache_path = out_path / "need_only_cache.jsonl"
    cache = _load_jsonl_cache(cache_path)
    lock = threading.Lock()

    need_blocks: dict[int, str] = {}
    for idx, r in enumerate(cand_rows):
        cat, sub = r["大类"], r["规范小类"]
        need_id = f"N{idx + 1:03d}"
        g_all = df_detail[(df_detail["大类"] == cat) & (df_detail["规范小类"] == sub)]
        neg_samples = [x for x, _ in Counter(g_all[g_all["极性"] == "痛点"]["简短中文体验"].dropna().astype(str)).most_common(8)]
        pos_samples = [x for x, _ in Counter(g_all[g_all["极性"] == "好评"]["简短中文体验"].dropna().astype(str)).most_common(5)]
        need_blocks[idx] = (
            f"[{idx}] {need_id} | {cat} / {sub}\n"
            f"  - 全量指标: 痛点={r['痛点提及数']}, 好评={r['好评提及数']}, 合计={r['合计提及数']}, 痛点比={r['痛点占比(%)']}%, "
            f"涉及父ASIN={r['涉及父ASIN数']}, 变体={r['涉及子ASIN数']}\n"
            f"  - 高频痛点样本: {'；'.join(neg_samples[:6]) or '无'}\n"
            f"  - 高频好评样本: {'；'.join(pos_samples[:4]) or '无'}"
        )

    batch_sz = 12
    batches = [list(range(i, min(i + batch_sz, len(cand_rows)))) for i in range(0, len(cand_rows), batch_sz)]
    log(f"[VOC极速] 精简 Need 提炼：为 {len(cand_rows)} 个高频小类提炼 Need（{len(batches)} 批，跳过解法核查与 Open/方案）")

    def synth_one(bi: int, idxs: list[int]) -> list[dict]:
        ckey = _hash_key(["need-only-v1"] + [need_blocks[i] for i in idxs])
        if ckey in cache:
            return cache[ckey]["items"]
        blocks = "\n\n".join(need_blocks[i] for i in idxs)
        prompt = SYNTH_NEED_ONLY_PROMPT.format(blocks=blocks)
        try:
            res = llm_factory().chat_json(prompt, temperature=0.1, max_tokens=2048, purpose=f"need_only_synth_{bi}")
            got = res.get("items", []) if isinstance(res, dict) else []
            _append_jsonl_cache(cache_path, lock, {"key": ckey, "items": got})
            return got
        except Exception as exc:  # noqa: BLE001
            log(f"[VOC极速] 精简 Need 批次 #{bi} 降级: {exc}")
            degraded.append(f"need_only:#{bi}")
            return []

    synth_by_idx: dict[int, dict] = {}
    with ThreadPoolExecutor(max_workers=min(workers, len(batches)), thread_name_prefix="voc-need-only") as ex:
        for fut in as_completed([ex.submit(synth_one, bi, b) for bi, b in enumerate(batches)]):
            for it in fut.result():
                try:
                    synth_by_idx[int(it.get("id"))] = it
                except (TypeError, ValueError):
                    continue

    need_rows: list[dict] = []
    for idx, r in enumerate(cand_rows):
        need_id = f"N{idx + 1:03d}"
        s = synth_by_idx.get(idx, {})
        need_rows.append({
            "Need编号": need_id,
            "优先级": s.get("priority", "P2-基础跟进"),
            "大类": r["大类"],
            "规范小类": r["规范小类"],
            "Need本质需求": s.get("need_statement", ""),
            "痛点提及数": int(r["痛点提及数"]),
            "好评提及数": int(r["好评提及数"]),
            "合计提及数": int(r["合计提及数"]),
            "痛点占比(%)": float(r["痛点占比(%)"]),
            "正负双侧对齐": r["正负双侧对齐"],
            "涉及父ASIN数": int(r["涉及父ASIN数"]),
            "涉及变体ASIN数": int(r["涉及子ASIN数"]),
            "代表痛点摘要": r["代表痛点摘要"],
            "代表好评摘要": r["代表好评摘要"],
        })
    return need_rows, degraded


def _build_subtype_views(
    items: list[dict],
    va_meta: dict[str, dict],
    chain_rows: list[dict],
) -> tuple[list[dict], dict[str, dict]]:
    """按步骤 18 的「细分产品类型」聚合痛点、好评点与 Need（0 Token）。"""
    pa_subtypes: dict[str, Counter] = defaultdict(Counter)
    pa_ptypes: dict[str, Counter] = defaultdict(Counter)
    for meta in va_meta.values():
        pa = str(meta.get("父ASIN") or "").strip().upper()
        st = str(meta.get("细分产品类型") or "").strip()
        pt = str(meta.get("产品类型") or "").strip()
        if pa and st:
            pa_subtypes[pa][st] += 1
        if pa and pt:
            pa_ptypes[pa][pt] += 1
    pa_subtype_top = {pa: cnt.most_common(1)[0][0] for pa, cnt in pa_subtypes.items() if cnt}
    pa_ptype_top = {pa: cnt.most_common(1)[0][0] for pa, cnt in pa_ptypes.items() if cnt}

    grouped: dict[str, list[dict]] = defaultdict(list)
    subtype_ptype: dict[str, Counter] = defaultdict(Counter)
    for it in items:
        va = str(it.get("variant_asin") or "").strip().upper()
        pa = str(it.get("parent_asin") or "").strip().upper()
        meta = va_meta.get(va, {})
        st = str(meta.get("细分产品类型") or "").strip() or pa_subtype_top.get(pa, "") or "未匹配细分类型"
        pt = str(meta.get("产品类型") or "").strip() or pa_ptype_top.get(pa, "")
        it["subtype"] = st
        it["product_type"] = pt
        grouped[st].append(it)
        if pt:
            subtype_ptype[st][pt] += 1

    need_by_key = {(str(n.get("大类") or ""), str(n.get("规范小类") or "")): n for n in chain_rows}
    subtype_rows: list[dict] = []
    by_subtype: dict[str, dict] = {}

    for st, sitems in sorted(grouped.items(), key=lambda kv: (kv[0] == "未匹配细分类型", -len(kv[1]), kv[0])):
        cat_stats: dict[str, dict[str, Any]] = defaultdict(
            lambda: {"pos": 0, "neg": 0, "subs": set(), "revs": set(), "parents": set(), "variants": set()}
        )
        sub_stats: dict[tuple[str, str], dict[str, Any]] = defaultdict(
            lambda: {
                "pos": 0, "neg": 0, "pos_revs": set(), "neg_revs": set(),
                "parents": set(), "variants": set(), "raw_subs": set(),
                "pos_exps": [], "neg_exps": [],
            }
        )
        revs_all, parents_all, vars_all = set(), set(), set()
        pos_total = 0
        neg_total = 0
        for it in sitems:
            c, s, pol = it["category"], it["sub"], it["polarity"]
            rk, pa, va = it["review_key"], it["parent_asin"], it["variant_asin"]
            revs_all.add(rk)
            if pa:
                parents_all.add(pa)
            if va:
                vars_all.add(va)
            if pol == "positive":
                pos_total += 1
            else:
                neg_total += 1

            cs = cat_stats[c]
            cs["pos" if pol == "positive" else "neg"] += 1
            cs["subs"].add(s)
            cs["revs"].add(rk)
            if pa:
                cs["parents"].add(pa)
            if va:
                cs["variants"].add(va)

            ss = sub_stats[(c, s)]
            ss["pos" if pol == "positive" else "neg"] += 1
            (ss["pos_revs"] if pol == "positive" else ss["neg_revs"]).add(rk)
            if pa:
                ss["parents"].add(pa)
            if va:
                ss["variants"].add(va)
            ss["raw_subs"].add(it["raw_sub"])
            exp_list = ss["pos_exps"] if pol == "positive" else ss["neg_exps"]
            if len(exp_list) < 3 and it["exp"] and it["exp"] not in exp_list:
                exp_list.append(it["exp"])

        tot_st = max(1, len(sitems))
        st_cat_rows = [
            {
                "大类": c,
                "规范小类数": len(d["subs"]),
                "好评提及数": d["pos"],
                "痛点提及数": d["neg"],
                "合计提及数": d["pos"] + d["neg"],
                "痛点占比(%)": round(d["neg"] / max(1, d["pos"] + d["neg"]) * 100, 1),
                "占总提及(%)": round((d["pos"] + d["neg"]) / tot_st * 100, 1),
                "涉及评论数": len(d["revs"]),
                "涉及父ASIN数": len(d["parents"]),
                "涉及子ASIN数": len(d["variants"]),
            }
            for c, d in sorted(cat_stats.items(), key=lambda x: -(x[1]["pos"] + x[1]["neg"]))
        ]
        st_sub_rows = [
            {
                "大类": c,
                "规范小类": s,
                "好评提及数": d["pos"],
                "痛点提及数": d["neg"],
                "合计提及数": d["pos"] + d["neg"],
                "痛点占比(%)": round(d["neg"] / max(1, d["pos"] + d["neg"]) * 100, 1),
                "正负双侧对齐": "是" if (d["pos"] > 0 and d["neg"] > 0) else "否",
                "好评评论数": len(d["pos_revs"]),
                "痛点评论数": len(d["neg_revs"]),
                "涉及父ASIN数": len(d["parents"]),
                "涉及子ASIN数": len(d["variants"]),
                "代表好评摘要": "；".join(d["pos_exps"]),
                "代表痛点摘要": "；".join(d["neg_exps"]),
                "归并前原始小类数": len(d["raw_subs"]),
            }
            for (c, s), d in sorted(sub_stats.items(), key=lambda x: -(x[1]["pos"] + x[1]["neg"]))
        ]
        st_need_rows = []
        for r in st_sub_rows:
            nd = need_by_key.get((r["大类"], r["规范小类"]))
            if not nd:
                continue
            st_need_rows.append({
                "Need编号": nd.get("Need编号", ""),
                "优先级": nd.get("优先级", ""),
                "大类": r["大类"],
                "规范小类": r["规范小类"],
                "Need本质需求": nd.get("Need本质需求", ""),
                "痛点提及数": r["痛点提及数"],
                "好评提及数": r["好评提及数"],
                "合计提及数": r["合计提及数"],
                "痛点占比(%)": r["痛点占比(%)"],
                "正负双侧对齐": r["正负双侧对齐"],
                "涉及父ASIN数": r["涉及父ASIN数"],
                "涉及变体ASIN数": r["涉及子ASIN数"],
                "代表痛点摘要": r["代表痛点摘要"],
                "代表好评摘要": r["代表好评摘要"],
            })

        top_pain_subs = "、".join(
            f"{r['规范小类']}({r['痛点提及数']})"
            for r in sorted(st_sub_rows, key=lambda x: -x["痛点提及数"])[:3]
            if r["痛点提及数"] > 0
        )
        top_praise_subs = "、".join(
            f"{r['规范小类']}({r['好评提及数']})"
            for r in sorted(st_sub_rows, key=lambda x: -x["好评提及数"])[:3]
            if r["好评提及数"] > 0
        )
        pt_top = subtype_ptype[st].most_common(1)[0][0] if subtype_ptype[st] else ""
        subtype_rows.append({
            "细分产品类型": st,
            "产品类型": pt_top,
            "好评提及数": pos_total,
            "痛点提及数": neg_total,
            "合计提及数": pos_total + neg_total,
            "痛点占比(%)": round(neg_total / max(1, pos_total + neg_total) * 100, 1),
            "规范小类数": len(st_sub_rows),
            "高频Need数": len(st_need_rows),
            "涉及评论数": len(revs_all),
            "涉及父ASIN数": len(parents_all),
            "涉及变体ASIN数": len(vars_all),
            "Top痛点小类": top_pain_subs,
            "Top好评小类": top_praise_subs,
        })
        by_subtype[st] = {
            "product_type": pt_top,
            "reviews": len(revs_all),
            "parents": len(parents_all),
            "variants": len(vars_all),
            "praise_mentions": pos_total,
            "pain_mentions": neg_total,
            "aspects": pos_total + neg_total,
            "categories": st_cat_rows,
            "subcategories": st_sub_rows,
            "needs": st_need_rows,
        }

    return subtype_rows, by_subtype


# ================================================================ Main Entrypoint
def run_fast_aligned(
    reviews: list[dict],
    config,
    out_dir: str | Path,
    site: str,
    *,
    cat: str = "",
    cat_dir: str | Path | None = None,
    traffic_xlsx: str | None = None,
    stage: str | None = None,
    log=print,
    meter=None,
    llm_factory=None,
    substep_tracker=None,
) -> dict:
    """运行极速全链路对齐 VOC 引擎。stage='need_only' 时仅输出痛点/好评对齐与 Need 汇总。"""
    t0 = time.monotonic()
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    cat_name = str(cat or config.get("CAT", "") or "VOC").strip()
    voc_stage = str(stage if stage is not None else (config.get("VOC_STAGE", "need_only") or "need_only")).strip().lower()
    if voc_stage not in ("need_only", "full"):
        voc_stage = "need_only"
    workers = max(1, min(16, int(config.get("VOC_FAST_WORKERS") or max(int(config.get("VOC_LLM_WORKERS", 8) or 8), 8))))
    extract_batch = max(5, int(config.get("VOC_FAST_BATCH", DEFAULT_EXTRACT_BATCH) or DEFAULT_EXTRACT_BATCH))
    short_batch_max_chars = max(0, int(config.get("VOC_FAST_SHORT_BATCH_CHARS", DEFAULT_SHORT_BATCH_MAX_CHARS)))
    long_review_chars = max(0, int(config.get("VOC_FAST_LONG_CHARS", DEFAULT_LONG_REVIEW_CHARS)))
    long_extract_batch = max(1, int(config.get("VOC_FAST_LONG_BATCH", DEFAULT_LONG_EXTRACT_BATCH) or DEFAULT_LONG_EXTRACT_BATCH))
    long_batch_max_chars = max(0, int(config.get("VOC_FAST_LONG_BATCH_CHARS", DEFAULT_LONG_BATCH_MAX_CHARS)))
    long_max_chars = max(MAX_REVIEW_CHARS, int(config.get("VOC_FAST_LONG_MAX_CHARS", LONG_REVIEW_MAX_CHARS) or LONG_REVIEW_MAX_CHARS))
    need_min_mentions = max(1, int(config.get("VOC_FAST_NEED_MIN_MENTIONS", DEFAULT_NEED_MIN_MENTIONS) or DEFAULT_NEED_MIN_MENTIONS))
    enable_chain = bool(config.get("VOC_FAST_CHAIN_ENABLED", True))

    if llm_factory is None:
        def llm_factory():
            return LLMClient(config, **({"meter": meter} if meter is not None else {}))

    # Step 1: Extract + 10-dim tag (with dedicated long-review lane + auto split-in-half recovery)
    if substep_tracker is not None:
        substep_tracker.start("20.3")
    t1 = time.monotonic()
    cache_path = out_path / "extract_batches_cache.jsonl"
    try:
        items, failed_batches, long_reviews_count = _extract_batches(
            reviews, site, llm_factory, cache_path,
            batch_size=extract_batch,
            short_batch_max_chars=short_batch_max_chars,
            long_review_chars=long_review_chars,
            long_batch_size=long_extract_batch,
            long_batch_max_chars=long_batch_max_chars,
            long_max_chars=long_max_chars,
            workers=workers,
            log=log,
        )
    except BaseException as exc:
        if substep_tracker is not None:
            substep_tracker.fail("20.3", str(exc))
        raise
    if substep_tracker is not None:
        substep_tracker.done("20.3")
    dt_ext = time.monotonic() - t1

    # Step 2: Strict per-category synonym consolidation (cached + graceful degradation)
    if substep_tracker is not None:
        substep_tracker.start("20.4")
    t2 = time.monotonic()
    try:
        cat_maps, deg_con = _consolidate_strict(items, llm_factory, out_path, workers=workers, log=log)
        for it in items:
            it["sub"] = cat_maps.get(it["category"], {}).get(it["raw_sub"], it["raw_sub"])
        dt_con = time.monotonic() - t2

        # Step 3: Dictionary-level independent semantic judge (cached + graceful degradation)
        t3 = time.monotonic()
        rejected, audited_pairs, reverted_rows, deg_judge = _judge_mapping_dict(
            items, llm_factory, out_path, workers=workers, log=log
        )
        dt_judge = time.monotonic() - t3

        # Step 3.5: Unify identical canonical subcategories split across different categories (0-token)
        unified_sub_cats, unified_sub_rows_moved = _unify_cross_category_subs(items, log=log)

        # Step 3.6: Deduplicate same (review_key, category, canonical_sub, polarity) after consolidation (0-token)
        items, per_review_deduped = _dedup_per_review_after_unify(items, log=log)
    except BaseException as exc:
        if substep_tracker is not None:
            substep_tracker.fail("20.4", str(exc))
        raise
    if substep_tracker is not None:
        substep_tracker.done("20.4")

    # Build base aggregations
    cat_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"pos": 0, "neg": 0, "subs": set(), "revs": set(), "parents": set(), "variants": set()}
    )
    sub_stats: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {
            "pos": 0, "neg": 0, "pos_revs": set(), "neg_revs": set(),
            "parents": set(), "variants": set(), "raw_subs": set(),
            "pos_exps": [], "neg_exps": [],
        }
    )
    for it in items:
        c, s, pol = it["category"], it["sub"], it["polarity"]
        rk, pa, va = it["review_key"], it["parent_asin"], it["variant_asin"]
        cs = cat_stats[c]
        cs["pos" if pol == "positive" else "neg"] += 1
        cs["subs"].add(s)
        cs["revs"].add(rk)
        if pa:
            cs["parents"].add(pa)
        if va:
            cs["variants"].add(va)

        ss = sub_stats[(c, s)]
        ss["pos" if pol == "positive" else "neg"] += 1
        (ss["pos_revs"] if pol == "positive" else ss["neg_revs"]).add(rk)
        if pa:
            ss["parents"].add(pa)
        if va:
            ss["variants"].add(va)
        ss["raw_subs"].add(it["raw_sub"])
        exp_list = ss["pos_exps"] if pol == "positive" else ss["neg_exps"]
        if len(exp_list) < 3 and it["exp"] and it["exp"] not in exp_list:
            exp_list.append(it["exp"])

    tot_aspects = max(1, len(items))
    cat_rows = [
        {
            "大类": c,
            "规范小类数": len(st["subs"]),
            "好评提及数": st["pos"],
            "痛点提及数": st["neg"],
            "合计提及数": st["pos"] + st["neg"],
            "痛点占比(%)": round(st["neg"] / max(1, st["pos"] + st["neg"]) * 100, 1),
            "占总提及(%)": round((st["pos"] + st["neg"]) / tot_aspects * 100, 1),
            "涉及评论数": len(st["revs"]),
            "涉及父ASIN数": len(st["parents"]),
            "涉及子ASIN数": len(st["variants"]),
        }
        for c, st in sorted(cat_stats.items(), key=lambda x: -(x[1]["pos"] + x[1]["neg"]))
    ]
    sub_rows = [
        {
            "大类": c,
            "规范小类": s,
            "好评提及数": st["pos"],
            "痛点提及数": st["neg"],
            "合计提及数": st["pos"] + st["neg"],
            "痛点占比(%)": round(st["neg"] / max(1, st["pos"] + st["neg"]) * 100, 1),
            "正负双侧对齐": "是" if (st["pos"] > 0 and st["neg"] > 0) else "否",
            "好评评论数": len(st["pos_revs"]),
            "痛点评论数": len(st["neg_revs"]),
            "涉及父ASIN数": len(st["parents"]),
            "涉及子ASIN数": len(st["variants"]),
            "代表好评摘要": "；".join(st["pos_exps"]),
            "代表痛点摘要": "；".join(st["neg_exps"]),
            "归并前原始小类数": len(st["raw_subs"]),
        }
        for (c, s), st in sorted(sub_stats.items(), key=lambda x: -(x[1]["pos"] + x[1]["neg"]))
    ]
    detail_rows = [
        {
            "review_key": it["review_key"],
            "父ASIN": it["parent_asin"],
            "子ASIN": it["variant_asin"],
            "星级": it["star"],
            "大类": it["category"],
            "规范小类": it["sub"],
            "原始小类": it["raw_sub"],
            "极性": "好评" if it["polarity"] == "positive" else "痛点",
            "简短中文体验": it["exp"],
            "评论标题": it["title"],
        }
        for it in items
    ]
    df_detail = pd.DataFrame(detail_rows)

    # Step 4/5: Load Step 18/14 metadata (for 细分产品类型 / 品牌 / 属性列) + Need-Only vs Full Chain
    t4 = time.monotonic()
    df18, feature_cols, va_meta, pa_brand = _load_step18_and_step14_meta(cat_dir, cat_name, traffic_xlsx)
    chain_rows: list[dict] = []
    sol_check_rows: list[dict] = []
    deg_chain: list[str] = []
    unified_xlsx_path = out_path / f"{cat_name}_VOC全量分析与机会方案总表.xlsx"

    if voc_stage == "need_only":
        if substep_tracker is not None:
            substep_tracker.skip("20.5", "精简模式跳过")
            substep_tracker.skip("20.6", "精简模式跳过")
            substep_tracker.skip("20.7", "精简模式跳过")
            substep_tracker.start("20.8")
        try:
            if enable_chain and not df_detail.empty:
                chain_rows, deg_chain = _synthesize_needs_only(
                    df_detail, sub_rows, llm_factory, out_path,
                    min_mentions=need_min_mentions, workers=workers, log=log,
                )
            dt_chain = time.monotonic() - t4
            subtype_rows, by_subtype = _build_subtype_views(items, va_meta, chain_rows)
            if not df_detail.empty:
                df_detail.insert(3, "细分产品类型", [it.get("subtype", "未匹配细分类型") for it in items])
            # Write 5-sheet aligned Excel (按细分产品类型汇总 / 10维大类汇总 / 大类x小类_正负对齐 / 高频Need汇总 / 全量提取明细)
            xlsx_path = out_path / f"{cat_name}_极速痛点好评对齐报告.xlsx"
            with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
                pd.DataFrame(subtype_rows).to_excel(writer, sheet_name="按细分产品类型汇总", index=False)
                pd.DataFrame(cat_rows).to_excel(writer, sheet_name="10维大类汇总", index=False)
                pd.DataFrame(sub_rows).to_excel(writer, sheet_name="大类x小类_正负对齐", index=False)
                pd.DataFrame(chain_rows).to_excel(writer, sheet_name="高频Need汇总", index=False)
                df_detail.to_excel(writer, sheet_name="全量提取明细", index=False)
        except BaseException as exc:
            if substep_tracker is not None:
                substep_tracker.fail("20.8", str(exc))
            raise
    else:
        # Write 3-sheet aligned Excel (backwards-compatible)
        xlsx_path = out_path / f"{cat_name}_极速痛点好评对齐报告.xlsx"
        with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
            pd.DataFrame(cat_rows).to_excel(writer, sheet_name="10维大类汇总", index=False)
            pd.DataFrame(sub_rows).to_excel(writer, sheet_name="大类x小类_正负对齐", index=False)
            df_detail.to_excel(writer, sheet_name="全量提取明细", index=False)

        if enable_chain and not df_detail.empty:
            if substep_tracker is not None:
                substep_tracker.start("20.5")
            try:
                chain_rows, sol_check_rows, deg_chain = _run_opportunity_chain(
                    df_detail, sub_rows, df18, feature_cols, llm_factory, out_path,
                    min_mentions=need_min_mentions, workers=workers, log=log,
                )
            except BaseException as exc:
                if substep_tracker is not None:
                    substep_tracker.fail("20.5", str(exc))
                raise
            if substep_tracker is not None:
                substep_tracker.done("20.5")
                substep_tracker.start("20.6")
        else:
            if substep_tracker is not None:
                substep_tracker.skip("20.5", "未启用机会方案链")
                substep_tracker.skip("20.6", "未启用机会方案链")
        dt_chain = time.monotonic() - t4
        subtype_rows, by_subtype = _build_subtype_views(items, va_meta, chain_rows)

    # Step 6: Build 6-Sheet Unified Master Excel (full stage only)
    if voc_stage == "full" and not df_detail.empty:
        need_by_key = {(n["大类"], n["规范小类"]): n for n in chain_rows}
        brands, ptypes, prices, revs_m, need_ids, prios, sol_stats_l = [], [], [], [], [], [], []
        for _, r in df_detail.iterrows():
            va = str(r.get("子ASIN") or "").strip().upper()
            pa = str(r.get("父ASIN") or "").strip().upper()
            meta = va_meta.get(va, {})
            brands.append(meta.get("品牌") or pa_brand.get(pa, "") or "未匹配品牌")
            ptypes.append(meta.get("产品类型", ""))
            prices.append(meta.get("价格($)"))
            revs_m.append(meta.get("变体月销额"))
            nd = need_by_key.get((str(r["大类"]).strip(), str(r["规范小类"]).strip()))
            need_ids.append(nd["Need编号"] if nd else "")
            prios.append(nd["优先级"] if nd else "")
            sol_stats_l.append(nd["解决程度判定"] if nd else "")

        df_detail_rich = df_detail.copy()
        df_detail_rich.rename(columns={"子ASIN": "变体ASIN"}, inplace=True)
        df_detail_rich.insert(3, "品牌", brands)
        df_detail_rich.insert(4, "产品类型", ptypes)
        df_detail_rich.insert(5, "价格($)", prices)
        df_detail_rich.insert(6, "变体月销额", revs_m)
        df_detail_rich["Need编号"] = need_ids
        df_detail_rich["优先级"] = prios
        df_detail_rich["解决程度判定"] = sol_stats_l

        cat_brand_cnt = df_detail_rich[df_detail_rich["品牌"] != "未匹配品牌"].groupby("大类")["品牌"].nunique().to_dict()
        cat_need_cnt = Counter(n["大类"] for n in chain_rows)
        df_cat_rich = pd.DataFrame(cat_rows)
        df_cat_rich["涉及品牌数"] = df_cat_rich["大类"].map(lambda c: int(cat_brand_cnt.get(c, 0)))
        df_cat_rich["高频Need数"] = df_cat_rich["大类"].map(lambda c: int(cat_need_cnt.get(c, 0)))

        sub_brand_stats = {}
        for (c, s), g in df_detail_rich.groupby(["大类", "规范小类"]):
            valid_b = g[g["品牌"] != "未匹配品牌"]
            neg_top_b = Counter(valid_b[valid_b["极性"] == "痛点"]["品牌"]).most_common(3)
            pos_top_b = Counter(valid_b[valid_b["极性"] == "好评"]["品牌"]).most_common(3)
            top_neg_vars = Counter(g[g["极性"] == "痛点"]["变体ASIN"].dropna().astype(str)).most_common(3)
            sub_brand_stats[(c, s)] = {
                "涉及品牌数": int(valid_b["品牌"].nunique()),
                "Top痛点品牌": "、".join(f"{b}({cnt})" for b, cnt in neg_top_b if b),
                "Top好评品牌": "、".join(f"{b}({cnt})" for b, cnt in pos_top_b if b),
                "Top痛点变体ASIN": "、".join(f"{a}({cnt})" for a, cnt in top_neg_vars if a and a != "NAN"),
            }

        unified_sub_rows = []
        for r in sub_rows:
            key = (r["大类"], r["规范小类"])
            nd = need_by_key.get(key, {})
            bs = sub_brand_stats.get(key, {})
            unified_sub_rows.append({
                "Need编号": nd.get("Need编号", ""),
                "优先级": nd.get("优先级", ""),
                "大类": r["大类"],
                "规范小类": r["规范小类"],
                "好评提及数": r["好评提及数"],
                "痛点提及数": r["痛点提及数"],
                "合计提及数": r["合计提及数"],
                "痛点占比(%)": r["痛点占比(%)"],
                "正负双侧对齐": r["正负双侧对齐"],
                "涉及品牌数": bs.get("涉及品牌数", 0),
                "涉及父ASIN数": r["涉及父ASIN数"],
                "涉及变体ASIN数": r["涉及子ASIN数"],
                "Top痛点品牌": bs.get("Top痛点品牌", ""),
                "Top好评品牌": bs.get("Top好评品牌", ""),
                "Top痛点变体ASIN": bs.get("Top痛点变体ASIN", ""),
                "代表好评摘要": r["代表好评摘要"],
                "代表痛点摘要": r["代表痛点摘要"],
                "归并前原始小类数": r["归并前原始小类数"],
                "关联步骤18属性": nd.get("关联步骤18属性", ""),
                "Need本质需求": nd.get("Need本质需求", ""),
                "解决程度判定": nd.get("解决程度判定", ""),
                "已有解法核查(步骤18实证)": nd.get("已有解法核查(步骤18实证)", ""),
                "Open机会缺口": nd.get("Open机会缺口", ""),
                "创新点": nd.get("创新点", ""),
                "待验证方案": nd.get("待验证方案", ""),
            })

        brand_sub_rows = []
        for (br, c, s), g in df_detail_rich[df_detail_rich["品牌"] != "未匹配品牌"].groupby(["品牌", "大类", "规范小类"]):
            pos_g = g[g["极性"] == "好评"]
            neg_g = g[g["极性"] == "痛点"]
            pos, neg = len(pos_g), len(neg_g)
            nd = need_by_key.get((c, s), {})
            brand_sub_rows.append({
                "品牌": br,
                "Need编号": nd.get("Need编号", ""),
                "优先级": nd.get("优先级", ""),
                "大类": c,
                "规范小类": s,
                "好评数": pos,
                "痛点数": neg,
                "合计提及": pos + neg,
                "痛点占比(%)": round(neg / max(1, pos + neg) * 100, 1),
                "涉及父ASIN数": int(g["父ASIN"].dropna().nunique()),
                "涉及变体ASIN数": int(g["变体ASIN"].dropna().nunique()),
                "代表好评摘要": "；".join(list(dict.fromkeys(pos_g["简短中文体验"].dropna().astype(str).tolist()))[:2]),
                "代表痛点摘要": "；".join(list(dict.fromkeys(neg_g["简短中文体验"].dropna().astype(str).tolist()))[:2]),
            })
        df_brand_sub = pd.DataFrame(brand_sub_rows).sort_values(["合计提及", "痛点数"], ascending=False) if brand_sub_rows else pd.DataFrame()

        asin_sub_rows = []
        for (pa, va, br, pt, c, s), g in df_detail_rich.groupby(["父ASIN", "变体ASIN", "品牌", "产品类型", "大类", "规范小类"], dropna=False):
            pos_g = g[g["极性"] == "好评"]
            neg_g = g[g["极性"] == "痛点"]
            pos, neg = len(pos_g), len(neg_g)
            nd = need_by_key.get((c, s), {})
            pr_val = g["价格($)"].dropna()
            rev_val = g["变体月销额"].dropna()
            asin_sub_rows.append({
                "父ASIN": pa,
                "变体ASIN": va,
                "品牌": br,
                "产品类型": pt,
                "价格($)": round(float(pr_val.iloc[0]), 2) if len(pr_val) else None,
                "变体月销额": round(float(rev_val.iloc[0]), 2) if len(rev_val) else None,
                "Need编号": nd.get("Need编号", ""),
                "优先级": nd.get("优先级", ""),
                "大类": c,
                "规范小类": s,
                "好评数": pos,
                "痛点数": neg,
                "合计提及": pos + neg,
                "痛点占比(%)": round(neg / max(1, pos + neg) * 100, 1),
                "代表好评摘要": "；".join(list(dict.fromkeys(pos_g["简短中文体验"].dropna().astype(str).tolist()))[:2]),
                "代表痛点摘要": "；".join(list(dict.fromkeys(neg_g["简短中文体验"].dropna().astype(str).tolist()))[:2]),
            })
        df_asin_sub = pd.DataFrame(asin_sub_rows).sort_values(["合计提及", "痛点数"], ascending=False) if asin_sub_rows else pd.DataFrame()

        with pd.ExcelWriter(unified_xlsx_path, engine="openpyxl") as writer:
            df_cat_rich.to_excel(writer, sheet_name="1_10维大类汇总", index=False)
            pd.DataFrame(unified_sub_rows).to_excel(writer, sheet_name="2_大小类对齐与Need方案", index=False)
            pd.DataFrame(sol_check_rows).to_excel(writer, sheet_name="3_已有解法核查_步骤18实证", index=False)
            df_brand_sub.to_excel(writer, sheet_name="4_品牌x大小类痛点好评", index=False)
            df_asin_sub.to_excel(writer, sheet_name="5_ASINx大小类痛点好评", index=False)
            df_detail_rich.to_excel(writer, sheet_name="6_全量逐条明细_含品牌Need", index=False)

    # Write compatible 分类结果.json so annotate.derive_labels_from_opportunity works with 0 LLM tokens
    compat_aspects = []
    for it in items:
        meta = ref_metadata(it["category"])
        compat_aspects.append({
            "review_key": it["review_key"],
            "polarity": it["polarity"],
            "category": it["category"],
            "taxonomy_category": it["category"],
            "category_hint": it["category"],
            "canonical_attribute": it["sub"],
            "attribute": it["sub"],
            "feature": it["raw_sub"],
            "concrete_experience": it["exp"],
            "interpretation": it["exp"],
            "quote": it["quote"],
            "evidence_role": "reported_failure" if it["polarity"] == "negative" else "experienced_benefit",
            "scene": "",
            "classified_scene": "",
            **meta,
        })
    save_json(
        str(out_path / "分类结果.json"),
        {
            "summary": {
                "status": "complete",
                "version": VERSION,
                "reference_version": REF_VERSION,
                "classified_aspects": len(compat_aspects),
                "category_count": len(cat_rows),
                "attribute_count": len(sub_rows),
            },
            "aspects": compat_aspects,
        },
    )

    ge_core = [r for r in sub_rows if r["合计提及数"] >= need_min_mentions]
    ge_core_aligned = sum(1 for r in ge_core if r["正负双侧对齐"] == "是")
    praise_mentions = sum(1 for it in items if it.get("polarity") == "positive")
    pain_mentions = sum(1 for it in items if it.get("polarity") == "negative")
    all_degraded = deg_con + deg_judge + deg_chain
    summary = {
        "status": "complete" if not failed_batches else "partial",
        "version": VERSION,
        "voc_stage": voc_stage,
        "reference_version": REF_VERSION,
        "cat": cat_name,
        "reviews": len(reviews),
        "long_reviews": long_reviews_count,
        "aspects": len(items),
        "praise_mentions": praise_mentions,
        "pain_mentions": pain_mentions,
        "categories_count": len(cat_rows),
        "canonical_subs_total": len(sub_rows),
        "core_subs_ge10": len(ge_core),
        "core_subs_ge10_aligned": ge_core_aligned,
        "audited_pairs": audited_pairs,
        "rejected_pairs": len(rejected),
        "reverted_rows": reverted_rows,
        "unified_cross_cat_subs": len(unified_sub_cats),
        "unified_cross_cat_rows": unified_sub_rows_moved,
        "per_review_deduped_rows": per_review_deduped,
        "needs_count": len(chain_rows),
        "step18_solution_checks": len(sol_check_rows),
        "failed_batches": failed_batches,
        "degraded_batches": all_degraded,
        "extract_sec": round(dt_ext, 2),
        "consolidate_sec": round(dt_con, 2),
        "judge_sec": round(dt_judge, 2),
        "chain_sec": round(dt_chain, 2),
        "total_sec": round(time.monotonic() - t0, 2),
        "xlsx_path": str(xlsx_path),
        "unified_xlsx_path": str(unified_xlsx_path) if (voc_stage == "full" and unified_xlsx_path.is_file()) else "",
    }

    save_json(
        str(out_path / "极速痛点好评对齐结果.json"),
        {
            "summary": summary,
            "categories": cat_rows,
            "subcategories": sub_rows,
            "needs": chain_rows,
            "subtypes": subtype_rows,
            "by_subtype": by_subtype,
            "judge_rejected": rejected,
        },
    )
    save_json(
        str(out_path / "需求机会与方案链.json"),
        {
            "summary": summary,
            "needs_chain": chain_rows,
            "step18_solution_checks": sol_check_rows,
        },
    )
    save_json(str(out_path / "极速对齐摘要.json"), summary)
    if substep_tracker is not None and voc_stage == "full" and enable_chain and not df_detail.empty:
        substep_tracker.done("20.6")

    log(
        f"[VOC极速] 完成：评论 {len(reviews)} 条 → 方面 {len(items)} 条 | "
        f"核心小类 {len(ge_core)} 个(对齐 {ge_core_aligned}) | 裁判驳回 {len(rejected)}/{audited_pairs} 对 | "
        f"Need方案 {len(chain_rows)} 个(步骤18实证 {len(sol_check_rows)} 行) | "
        f"降级批 {len(all_degraded)} | 耗时 {summary['total_sec']:.1f}s"
    )
    return summary
