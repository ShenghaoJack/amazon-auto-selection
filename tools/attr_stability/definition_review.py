"""Conservative, category-neutral review of attribute definitions; never edits them."""
from __future__ import annotations

import json
import re

from tools.attr_stability.enum_purify import REVIEW_VALUE_LIMIT, inspect_enum_vocab

_SHAPE = re.compile(r"形态\s*[:：]\s*(是否|布尔|单选|多选|数值|尺寸原样)")
_GENERIC = re.compile(r"2\s*[-‐–]?\s*in\s*[-‐–]?\s*1|二合一|多合一|多功能|一体式|组合式", re.I)
_DIRECT_YES = re.compile(r"(?:出现|看到|见到|包含|含有|命中|任一|任意|等词|关键词)[^。；;\n]{0,180}(?:即|就|直接|便)?\s*(?:写|记|标|判定|判断|判为|视为|算作)[^。；;\n]{0,12}(?:是|成立)", re.I)
_BARE_GENERIC_NAMES = frozenset({
    "核心", "功能", "特性", "特点", "设计", "其他", "其它", "综合",
    "性能", "配置", "参数", "结构", "规格", "类型", "方式", "模式", "附加",
})
_NEG_BOOL_NAME = re.compile(
    r"^是否(?:带|有|支持|具备|为|可)?(?:无|不含|不带|免|非|缺|防)"
    r"|(?:-|\s)?free$"
    r"|\bno[\s_-]?[a-z]+"
    r"|[a-z]{3,18}less$",
    re.I,
)
_PAREN_SCOPE_EXCLUSION = re.compile(r"[（(]\s*(?:不含|不带|不包含|不包括|除|非|仅限)[^()（）]{0,60}[）)]")
_NEG_CUE_TO_YES = re.compile(
    r"(?:"
    r"no\s+[a-z]{2,20}"
    r"|\b(?!(?:hands|hassle|tangle|worry|trouble|maintenance|stress|mess|spill|leak|drip|fog|glare|jam|snag|streak)-free\b)[a-z]{2,20}-free\b"
    r"|\b(?!(?:stainless|seamless|effortless|endless|timeless|flawless|cordless|wireless|brushless)\b)[a-z]{3,18}less\b"
    r"|不含|不带|无需更换|未配备"
    r"|无(?![噪声音味毒害菌漏损痕忧线刷级极缝])[\u4e00-\u9fff]{1,4}"
    r")[^。；;\n]{0,40}(?:即|就|直接)?(?:判|标|写|记|视为)\s*[「『\"'“]?是[」』\"'”]?",
    re.I,
)
_ABSENT_TO_NO = re.compile(
    r"(?:否则\s*(?:判|为|写|记|填)?\s*[「『\"'“]?否[」』\"'”]?|未提及(?:即|就|则|直接)?(?:判|填|写|记|为)\s*[「『\"'“]?否[」』\"'”]?|未标注(?:即|就|则|直接)?(?:判|填|写|记|为)\s*[「『\"'“]?否[」』\"'”]?)",
    re.I,
)


def definition_findings(attrs):
    findings = []
    attr_list = [a for a in (attrs or []) if isinstance(a, dict)]
    for attr in attr_list:
        name, hint = str(attr.get('name') or '').strip(), str(attr.get('hint') or '').strip()
        if not name or not hint:
            continue
        shape = _SHAPE.search(hint)
        issues = []
        if name in _BARE_GENERIC_NAMES:
            issues.append({
                '类型': '属性名过于空泛',
                '原因': '属性名「%s」缺少具体业务对象，易与其他属性重叠；建议按实际判定对象改名或合并。' % name,
            })
        if name.startswith('是否') and shape and shape.group(1) not in ('是否', '布尔'):
            issues.append({'类型': '名称与取值形态冲突', '原因': '名称是是否题，但说明要求%s；需要确认保留三态、改为类别属性或拆分。' % shape.group(1)})
        elif name.startswith('是否'):
            examples = re.search(r'典型取值\s*[:：]?\s*([^；;。\n]+)', hint)
            values = [re.split(r'[（(]', v.strip())[0].strip() for v in examples.group(1).split('/')] if examples else []
            if len(values) >= 2 and any(v and v not in ('是', '否', '未明确', '不适用') for v in values):
                issues.append({'类型': '名称与典型取值冲突', '原因': '名称是是否题，但典型取值包含类别；需要确认三态、类别或拆分口径。'})
            _hint_for_neg = _PAREN_SCOPE_EXCLUSION.sub('', hint)
            if not _NEG_BOOL_NAME.search(name) and _NEG_CUE_TO_YES.search(_hint_for_neg):
                issues.append({
                    '类型': '布尔极性反转',
                    '原因': '正向布尔属性将否定表述（如 No X / X-Free / Xless / 无X）映射为「是」，语义反转；否定证据应判「否」，正向证据才判「是」。',
                })
            if _ABSENT_TO_NO.search(hint):
                issues.append({
                    '类型': '布尔未提及口径过严',
                    '原因': '说明中存在「否则判否 / 未提及判否」表述，与缺失判「未明确」原则冲突；无明确否定证据时应填「未明确」。',
                })
        if _GENERIC.search(hint) and _DIRECT_YES.search(hint):
            issues.append({'类型': '笼统词可能直接触发肯定', '原因': '说明可能把笼统营销或结构词直接作为肯定依据；应核对具体对象及关系，未说明时保留未明确。'})

        if not name.startswith('是否'):
            vocab_info = inspect_enum_vocab(attr, attr_list, bloat_threshold=REVIEW_VALUE_LIMIT)
            if vocab_info['flagged']:
                issues.append({
                    '类型': '取值词表冗余或维度混杂',
                    '原因': '；'.join(vocab_info['reasons']) + '；建议合并同义词、收窄单一维度或拆分为独立属性。',
                })
        if issues:
            findings.append({'属性': name, '原说明': hint, '问题': issues, '建议': [], '建议状态': '待人工确认'})
    return findings


def review_definitions(attrs, llm=None):
    """Suggestions are untrusted display-only text; failures retain all findings."""
    findings = definition_findings(attrs)
    if not findings or llm is None:
        return findings
    candidates = findings[:30]
    prompt = (
        '你是跨类目属性定义审校员。仅针对列出的现有属性提出供人工确认的建议，不修改属性集。'
        '名称为是否而取值形态为多选、单选、数值时，判断保留三态、改为描述具体维度的属性或拆分；'
        '拆分须保留独立信息和未知状态，不得因为示例相似就合并。'
        '笼统词如多功能、二合一或组合本身不证明具体对象或关系；给出明确正反证据边界，'
        '对象或关系不明时为未明确，不得把未提及当否。不要推断商品事实。'
        '返回JSON：{"reviews":[{"属性":"原名","建议名称":"可为空","建议说明":"可为空",'
        '"处理建议":"供人选择的具体方案及原因"}]}；属性名必须来自输入。\n'
        + json.dumps(candidates, ensure_ascii=False))
    try:
        response = llm.chat_json(prompt, temperature=0, max_tokens=3500)
        rows = response.get('reviews') if isinstance(response, dict) else None
        if not isinstance(rows, list):
            return findings
        by_name = {x['属性']: x for x in candidates}
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get('属性') or '').strip()
            if name not in by_name or name in seen:
                continue
            seen.add(name)
            suggestion = {k: str(row.get(k) or '').strip()[:1000] for k in ('建议名称', '建议说明', '处理建议')}
            if any(suggestion.values()):
                by_name[name]['建议'] = [suggestion]
                by_name[name]['建议状态'] = '模型建议，待人工确认'
    except Exception:
        # A failed review must not change or remove any attribute.
        pass
    return findings
