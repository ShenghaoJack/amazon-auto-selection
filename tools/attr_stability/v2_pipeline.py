"""Step 16 V2 属性发现与收敛流水线（5 维并行归并 + 主题聚类 + 裁判 + 终审去重修正 + Hint 标准化）。"""
from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import re
import time
from typing import Any, Callable, Mapping

import pandas as pd

V2_SAMPLE_COLS: list[tuple[str, tuple[str, ...]]] = [
    ("标题", ("标题", "商品标题", "产品标题", "title")),
    ("亮点", ("亮点", "核心亮点", "产品亮点", "highlights")),
    ("五点", ("五点描述", "五点", "卖点", "bullets")),
    ("详细参数", ("详细参数", "产品参数", "参数", "规格参数", "specs")),
    ("SKU", ("SKU", "sku", "变体SKU", "卖家SKU")),
]

V2_EXTRACT_LIMITS: dict[str, int] = {"标题": 300, "亮点": 1000, "五点": 2500, "详细参数": 1500, "SKU": 300}

from tools.attr_stability.feature_groups import MULTI_VALUE_GUIDANCE, is_product_type

STEP16_POLICY = (
    "【强制排除】禁止输出产品类型、产品细分类型及整品分类同义列（如产品形态、机身结构形态、产品形态类型）。"
    "不得通过改名、归并、历史锚定或补列恢复。整品分类由步骤18在标准化后归纳。"
    "具体部件、技术、联网方式类型等独立属性保留，不生成包含多个独立子项的功能组。\n"
)

MERGE_IRON_RULES = (
    "【合并铁律·优先于其它规则】\n"
    "1. 判定对象不同的属性一律禁止合并：判定对象指被测量/被判断的同一事实、同一部件、同一指标口径。\n"
    "2. 形态不同一律禁止合并：布尔（是/否/未明确）与枚举/数值/文本互不合并；数值与枚举互不合并；"
    "数值列单位不同且不可换算的禁止合并。\n"
    "3. 合并后名称以「是否」开头 ⇒ 形态必须是布尔、取值只能是 是 / 否 / 未明确；"
    "非布尔属性的取值不得出现 是 / 否（「无 / 不适用 / 未明确」除外）。\n"
    "4. 一个合并簇的成员必须同判定对象、同形态；成员超过 4 个必须逐个复核，不得把「相关」当「同义」。\n"
    "5. 禁止使用 核心 / 功能 / 附加 / 其他 / 综合 / 配置 / 结构 / 类型 / 方式 这类「无对象」的泛化词作规范名；"
    "规范名必须自带业务对象，不得把带对象的原名缩短成泛化词。\n\n"
)

EXTRACT_STATIC_PREFIX = STEP16_POLICY + MULTI_VALUE_GUIDANCE + "\n" + """你是资深亚马逊类目产品属性分析专家。请结合商品样本，按以下 **5 大维度** 逐一扫描提取该类目用于选品差异化分析的属性维度：
1. 核心功能（核心使用 / 安全 / 附加功能）
2. 结构形态（一体 / 分体、可拆洗、锁扣、防护、底座、便携等结构）
3. 材料材质（主体材质、接触部件 / 关键部件材质，支持复合材质，复合写法用「+」）
4. 技术方案（驱动 / 电机原理、温控、传感、联网 / 识别 / 供电等技术）
5. 规格适配（容量、功率、噪音、尺寸、适用对象 / 面积等）

硬性规则：
0. 禁止提取商品元数据（品牌 / 卖家 / 价格 / 排名 / 评分 / 评论数 / 上架时间 / 配送 / ASIN / 销量 / 销额 / 产地）。
0.5 **固定必出列**：每轮必须包含 **`颜色`**（归入「规格适配」，优先从 SKU / 标题提取中文主色）。
1. **严禁把「单个属性值」当成属性名单独开列！**
   - ❌ 错误：把某个具体材质 / 具体功能 / 具体技术名单独开成一列；
   - ✅ 正确：收进对应的主属性（材质类 / 功能类 / 技术类）的典型取值里。
   - 只有无法归入任何主属性的**独立新功能 / 新结构**才单独开列并标 `"innovative": true`。
2. **高差异化 / 前沿新技术标记**：仅对真正属于**少数高价 / 新品的前沿技术或创新功能**标 `"innovative": true`；常规基础属性一律标 `"innovative": false` 且必须完整保留！
3. **合理保留 `是否*` 布尔列（控制比例约 15%~30%）**：
   - 纯二元是非题直接用直白的 **`是否*`** 布尔列（hint 写 `是 / 否 / 未明确`）；
   - 仅当某个数值 / 类型主属性已能无损表达「有无」时（如已有 `X容量` / `X配置` / `X方式`），不再重复抽冗余的 `是否带X`。
4. **属性名必须自带明确业务对象（2~10 中文字），严禁光杆名或指代不明！**
   - ❌ 禁止：`容量`、`持续时长`、`是否可重复使用`、`驱动方式`、`续航` 这类缺少对象的名字；
   - ✅ 必须写清对象：`<对象>容量`、`<对象>有效时长`、`<对象>是否可替换`、`<对象>驱动方式`、`<对象>续航时长`。
   - 禁止用 核心 / 功能 / 附加 / 其他 / 综合 这类无对象的泛化词当属性名。
5. **单一原生高频主单位（严禁混用双单位，也不要把单位放进属性名括号里！）**：
   - 数值型属性在 hint 开头必须锁死 **1 个唯一主单位**（优先采用当前类目样本里出现频率最高的原生主单位）；时长、温度、长度等一律统一为单一单位，禁止「A 或 B」双口径。
   - **禁止提取缺乏统一参照基线的相对营销宣称指标**（如「XX效率提升（%）」/「快X倍」），应提取客观绝对物理指标（如单批时长、日产量、功率）。
   - 数值型 hint 必须约束：仅输出「数字+目标单位」或「lo-hi+目标单位」（不带约/少于/最长/英文单位/括号备注）；与目标单位不同物理量纲的描述或营销短语一律填 `未明确`。
   - 例外：`商品尺寸`（外形三围）原样抄录含原单位不换算。
6. 每个属性只描述**一个判定对象**：不得把多个独立控制 / 结构 / 供电 / 材质维度合并成一个多选大属性。
7. 单轮提取 **15~25 个**最具区分度的属性。
8. 严格输出 JSON：
{"attrs": [{"name": "属性名", "dim": "核心功能|结构形态|材料材质|技术方案|规格适配", "innovative": false, "hint": "判定依据与典型取值"}, ...]}

"""

DIM_MERGE_PROMPT = STEP16_POLICY + MERGE_IRON_RULES + """你是电商产品属性体系归并专家。下面是同一类目在【{dim}】维度下从多个价格段抽取出的候选属性列表。
请将**严格同义、同判定对象**的候选词，合并到一个清晰的规范属性名下。

严格规则：
1. **只做合并（map），严禁删除任何常规基础维度**（数值 / 材质 / 容量 / 尺寸 / 数量等基础维度必须保留）。
2. 若某候选名实际上只是另一个已存在属性的一个**取值或子项**，且两者判定对象一致 → 合并回那个主属性。
   仅当该主属性本身已存在时才可归并；**不得凭空造出无对象的泛化主属性名**（如「核心 / 功能 / 附加」）；找不到就保持独立。
3. **同义新技术务必互相合并**（不要因为标了新技术就不敢合并同义词）。
4. **不同物理部件 / 不同指标保持独立**。
5. 仅输出需要改名合并的项（保留原名的省略），严格输出 JSON：
{{"map": {{"旧属性名": "规范属性名", ...}}}}
"""

CROSS_DIM_MERGE_PROMPT = STEP16_POLICY + MERGE_IRON_RULES + """你是电商产品属性体系终审归并专家。下面是同一类目按 5 个维度分别归并后的属性清单。
请按**语义主题聚类**，把所有存在**严格同义重复、前后缀变体**的属性归入同一个簇，并为每个簇选出 1 个最简洁规范的属性名（`canonical`）。

必须清查的高频重叠模式：
1. **同指标前后缀变体与近义词**：同一指标的简称 / 全称、单复数、前后缀变体、同义改写 → 归并为一个规范名。
2. **整体与重复尺寸 / 数量列**：同一对象的整体尺寸与重复尺寸列不得同时并存；**不同部位 / 不同对象**的独立尺寸保留。
3. **同一对象的容量类 / 显示类 / 净化类重叠**：判定对象一致才可归并；不同对象 / 不同指标保持独立。
4. **布尔列与枚举 / 配置列**：即使语义相关也**不得互相合并**：
   - 名称是 `是否*` 的，只能与同义的 `是否*` 合并，并保持 是 / 否 / 未明确 三态；
   - 枚举 / 配置列承载信息时保留该列；布尔列单独存在，两者不合并。
5. **严禁误并**：不同物理部件 / 不同指标保持独立；必须保留 `颜色`。

只输出包含 ≥2 个属性的重复簇（无重复的属性不要输出），严格输出 JSON：
{"clusters": [{"canonical": "规范属性名", "members": ["旧属性名1", "旧属性名2"]}, ...]}
"""

JUDGE_MERGE_PROMPT = STEP16_POLICY + """你是属性归并裁判。下面是【旧属性名 => 规范属性名】的归并映射。
**只有**把严格同义、同判定对象、同形态的属性并在一起才合理；以下映射必须驳回：
- 布尔与非布尔混并（`是否*` 与 枚举 / 数值 / 文本）；
- 数值与枚举混并，或数值单位不同且不可换算；
- 一个规范名同时吸收了多个不同判定对象（把结构 / 供电 / 噪音 / 材质 / 高度 / 控制方式等混进同一列）；
- 合并后取值跨概念混排；
- 把带对象的原名缩短成无对象的泛化名（核心 / 功能 / 附加 / 其他 / 综合 / 配置 / 结构 / 类型 / 方式）。
输出真正违反上述任一情况的序号，严格输出 JSON：{"reject": [[序号整数, "简短理由"], ...]}，全部合理输出 {"reject": []}。

待审核映射：
"""

FINAL_POLISH_PROMPT = STEP16_POLICY + MERGE_IRON_RULES + """你是电商产品属性体系终审质检专家。下面是某个类目已筛选出的最终属性清单（含核心属性与新技术候选），每行附带其判定依据（hint）。
请克制、精准地完成以下 **两项终审质检**：

### 任务 A：消除残留同义/近义重复簇（`clusters`）
仅合并**严格同义、同判定对象、同形态**的属性；选出 1 个最简洁规范且自带对象的属性名（`canonical`）。
- **严禁误并不同功能或不同物理部件、不同指标、不同形态**；必须保留 `颜色`。

### 任务 B：仅修正真正「光杆/指代不明」的少数属性名（`renames`，通常仅 0~5 个！）
只修改**脱离上下文完全看不出「是什么部件/什么指标」**的极少数模糊名，按 hint 补全关键对象词：
- ✅ 必须改（光杆泛化名，严禁原样保留）：`核心` / `附加` / `功能` / `特性` / `设计` / `配置` / `其他` / `综合` / `容量` / `持续时长` / `驱动方式` / `续航` → 必须按 hint 补全具体业务对象（如 `核心<对象>` / `<对象>容量` / `<对象>有效时长` / `<对象>驱动方式` / `<对象>续航时长`），若语义与已有属性完全重叠则直接并入 `clusters`；
- ❌ 严禁乱改（不要画蛇添足！）：
  - 严禁给已经清晰的属性名机械加类目名前缀；
  - 严禁把多值属性改名成单个取值；
  - 严禁在属性名后追加括号补充说明；
  - 不要输出 key 与 value 相同的项。

严格输出 JSON（无须修改的项不要输出，宁缺毋滥）：
{
  "clusters": [{"canonical": "规范属性名", "members": ["旧属性名1", "旧属性名2"]}],
  "renames": {"模糊旧属性名": "补全对象后的清晰属性名"}
}
"""

HINT_POLISH_PROMPT = STEP16_POLICY + MULTI_VALUE_GUIDANCE + "\n" + """你是亚马逊商品属性标注规范专家。下面是一份已完成终审归并的类目属性清单（附带归并前所有子项的原始提示）。
请为**每一个属性**重写 1 条精炼、可直接交给下游标注器执行的 `hint`（每条 25~65 中文字），严格遵守：

1. **名实严格一致（最关键！）**：
   - 凡是 `是否*` 布尔列 → 必须以 `形态：布尔；取值：是 / 否 / 未明确；` 开头，明确写清三段口径：① 哪些正向证据判「是」；② 哪些明确否定表述（如 `No X` / `X-Free` / `无X` / `不含X`）判「否」；③ 全文未提及或表述模糊时判「未明确」。**严禁把否定词写成判「是」（极性反转），严禁写「否则判否」或把未提及直接判「否」**；
   - 凡是非 `是否*` 的类型 / 方式 / 配置 / 结构列 → **如果是多态 / 配置列，严禁只写 `是/否`**，必须给出清晰的中文典型枚举值（含 `无` / `未明确`）；若本质是二元有无功能但列名不带「是否」，用 `形态：单选；取值：支持 / 不支持 / 未明确；` 写清判定依据；
   - 数值型列 → 必须以 `形态：数值；单一单位：XXX；` 开头（全类目该指标锁死 1 个唯一单位，严禁双单位），给出典型取值示例与 `未明确填未明确`；
   - `商品尺寸`（外形三围）→ 写 `形态：文本；原样抄录含原单位不换算，未明确填未明确`；
   - `颜色` → 固定统一中文主色：`形态：单选；优先从 SKU / 标题提取中文主色（如黑色 / 白色 / 灰色 / 银色），多色用、分隔，未明确填未明确`。
2. **剔除抽取期废话**：彻底删除点评/宣传语句，只留给标注器用的**形态 + 单位 / 枚举 + 判定边界**。
3. **禁止漏项或改名**：输出的 key 必须与输入属性名完全一致。
4. **输出前硬性自查**：
   - 名称以「是否」开头 ⇒ 形态必须是布尔且取值只能是 是 / 否 / 未明确；名称不以「是否」开头 ⇒ 不得写「形态：布尔」，取值不得出现 是 / 否（「无 / 不适用 / 未明确」可用）；
   - 取值必须全部与当前属性是同一判定对象、同一维度：严禁把物理形态、控制方式、模式/档位数量（如 `1种/2种/单模式/双模式/多模式`）混在同一列；原提示里属于其它属性的取值一律丢弃，不得并入；
   - 同义后缀必须合并（如 `X模式`/`X流`/`X`、`持续X`/`连续X` 只保留 1 个规范词）；取值最多写 8 个（布尔 3 个），只挑代表性与边界值，不穷举；被合并子项的全部取值不得直接堆入；
   - 数值型取值必须统一为给定单位，禁止无单位数字、其他单位、定性描述；
   - 不写入「本类目样本均为…」这类样本统计话术；hint 保持精炼。

严格输出 JSON：
{"hints": {"属性名1": "规范后的hint", ...}}
"""


def chat_json_retry(llm: Any, prompt: str, *, retries: int = 3, **kwargs) -> Any:
    """带瞬时网络/SSL 退避重试的 chat_json 封装。"""
    last_exc: Exception | None = None
    for attempt in range(1, max(1, retries) + 1):
        try:
            return llm.chat_json(prompt, **kwargs)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < retries:
                time.sleep(1.5 * attempt)
    assert last_exc is not None
    raise last_exc


def dedupe_parents_df(df: pd.DataFrame) -> pd.DataFrame:
    """按父体 ASIN 去重（每父体保留月销额/价格最高的代表行），避免变体刷屏。"""
    if df is None or df.empty:
        return df
    parent_col = next((c for c in ("父ASIN", "父体ASIN", "parent_asin", "Parent ASIN", "ASIN", "asin") if c in df.columns), None)
    if not parent_col:
        return df.copy()
    rev_col = next((c for c in ("月销售额($)", "月销额($)", "近30天销售额($)", "销售额", "月销量", "价格($)") if c in df.columns), None)
    work = df.copy()
    work["__v2_pa"] = work[parent_col].astype(str).str.strip()
    if rev_col:
        work["__v2_rev"] = pd.to_numeric(work[rev_col], errors="coerce").fillna(-1.0)
        work = work.sort_values("__v2_rev", ascending=False)
    deduped = work.drop_duplicates(subset=["__v2_pa"], keep="first")
    return deduped.drop(columns=[c for c in ("__v2_pa", "__v2_rev") if c in deduped.columns])


def compute_dynamic_field_limits(
    df: pd.DataFrame | None,
    *,
    pad: int = 200,
    hard_cap: int = 8000,
) -> dict[str, int]:
    """按当前类目数据动态计算各字段截断上限：实际最大长度 + pad（带异常脏数据硬顶保护）。"""
    limits = dict(V2_EXTRACT_LIMITS)
    if df is None or df.empty:
        return limits
    for label, cands in V2_SAMPLE_COLS:
        col = next((c for c in cands if c in df.columns), None)
        if col is None:
            continue
        max_len = 0
        for raw in df[col]:
            val = str(raw if raw is not None else "").strip()
            if not val or val.lower() in ("nan", "none"):
                continue
            if len(val) > max_len:
                max_len = len(val)
        if max_len > 0:
            limits[label] = min(int(hard_cap), max_len + int(pad))
    return limits


def build_v2_sample(
    df: pd.DataFrame,
    field_limits: Mapping[str, int] | None = None,
    *,
    max_chars: int = 80000,
) -> str:
    """构造标题 + 亮点 + 五点 + 详细参数 + SKU 样本串（支持动态字段上限，按整行截断）。"""
    limits = dict(field_limits or V2_EXTRACT_LIMITS)
    col_map: list[tuple[str, str]] = []
    for label, cands in V2_SAMPLE_COLS:
        for col in cands:
            if col in df.columns:
                col_map.append((label, col))
                break
    price_col = next((c for c in ("价格($)", "价格", "售价", "price", "current_price") if c in df.columns), None)
    lines: list[str] = []
    total = 0
    for idx, (_, row) in enumerate(df.iterrows(), 1):
        parts = [f"#{idx}"]
        if price_col is not None:
            pr = pd.to_numeric(row.get(price_col), errors="coerce")
            if pd.notna(pr):
                parts.append(f"价格:${float(pr):.1f}")
        for label, col in col_map:
            val = str(row.get(col) or "").strip()
            if not val or val.lower() in ("nan", "none"):
                continue
            lim = limits.get(label, 500)
            if len(val) > lim:
                val = val[:lim] + "…"
            parts.append(f"{label}:{val}")
        line = " | ".join(parts)
        if total + len(line) > max_chars and lines:
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)


def v2_lex_norm(name: str) -> str:
    """轻量词形清洗：剥离尾部括号单位、统一是否带前缀。"""
    s = str(name or "").strip()
    s = re.sub(r"[（(][^()（）]{1,8}[）)]$", "", s).strip()
    s = re.sub(r"^是否(?:带有|具有|含|有|具备)", "是否带", s)
    return s


def v2_lex_fold_map(items: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """轻量级确定性词形预折叠：只折叠严格同构的前后缀变体（仅当 ≥2 变体并存时触发）。"""
    groups: dict[str, list[str]] = defaultdict(list)
    for nm in items:
        key = nm
        m = re.match(r"^(?:商品|产品|单支|单只|机身|整体)(高度|重量|尺寸|长度|宽度|厚度|净重)$", nm)
        if m:
            key = f"__spec__{m.group(1)}"
        elif nm in ("套装数量", "套装件数", "套装个数", "包装数量"):
            key = "__set_count__"
        else:
            m2 = re.match(r"^(.+?)(?:档位数量|档位数|档位)$", nm)
            if m2 and len(m2.group(1)) >= 2:
                key = f"__gear__{m2.group(1)}"
        groups[key].append(nm)

    mp: dict[str, str] = {}
    for key, names in groups.items():
        if len(names) < 2:
            continue
        if key == "__set_count__":
            canon = "套装数量" if "套装数量" in names else max(names, key=lambda n: (int(items[n].get("runs", 0)), n))
        elif key.startswith("__spec__"):
            pref = "商品" + key[len("__spec__"):]
            canon = pref if pref in names else max(names, key=lambda n: (int(items[n].get("runs", 0)), n))
        elif key.startswith("__gear__"):
            stem = key[len("__gear__"):]
            if f"{stem}档位数" in names:
                canon = f"{stem}档位数"
            elif f"{stem}档位数量" in names:
                canon = f"{stem}档位数量"
            else:
                canon = max(names, key=lambda n: (int(items[n].get("runs", 0)), n))
        else:
            continue
        for n in names:
            if n != canon:
                mp[n] = canon
    return mp


def parse_clusters_to_map(res: Any, valid_keys: set[str]) -> dict[str, str]:
    """将 {"clusters": [{"canonical": ..., "members": [...]}]} 或 {"map": {...}} 统一解成 {old: canon}。"""
    mp: dict[str, str] = {}
    if not isinstance(res, dict):
        return mp
    clusters = res.get("clusters")
    if isinstance(clusters, list):
        for cl in clusters:
            if not isinstance(cl, dict):
                continue
            canon = v2_lex_norm(str(cl.get("canonical") or ""))
            members = cl.get("members") or []
            if not canon or is_product_type(canon) or not isinstance(members, list):
                continue
            valid_members = [str(m).strip() for m in members if str(m).strip() in valid_keys]
            if len(valid_members) < 2 and not (len(valid_members) == 1 and valid_members[0] != canon):
                continue
            for m in valid_members:
                if m != canon:
                    mp[m] = canon
    raw_map = res.get("map")
    if isinstance(raw_map, dict):
        for k, v in raw_map.items():
            ks, vs = str(k).strip(), v2_lex_norm(str(v or ""))
            if ks in valid_keys and vs and not is_product_type(vs) and vs != ks and ks not in mp:
                mp[ks] = vs
    return mp


def _primary_dim(dims: Counter) -> str:
    if not dims:
        return "核心功能"
    return sorted(dims.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


def _empty_state() -> dict[str, Any]:
    return {"runs": 0, "bands": set(), "dims": Counter(), "innov": False, "hints": [], "aliases": set()}


def _merge_state(dst: dict[str, Any], src: Mapping[str, Any], alias_name: str | None = None) -> None:
    dst["runs"] += int(src.get("runs") or 0)
    dst["bands"].update(src.get("bands") or ())
    dst["dims"].update(src.get("dims") or {})
    dst["innov"] = bool(dst["innov"] or src.get("innov"))
    if alias_name:
        dst["aliases"].add(alias_name)
    dst["aliases"].update(src.get("aliases") or ())
    for h in src.get("hints") or ():
        hs = str(h or "").strip()
        if hs and len(dst["hints"]) < 4 and hs not in dst["hints"]:
            dst["hints"].append(hs)


def v2_merge_pipeline(
    llm: Any,
    agg: Mapping[str, Mapping[str, Any]],
    *,
    cat_name: str,
    old_names: set[str] | None = None,
    log: Callable[[str], None] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str], dict[str, int]]:
    """执行 Step 16 V2 全链路收敛（5 维并行归并 → 词形预折叠 → 跨维主题聚类 → 裁判 → 暖启动锚定 → 终审复核 → Hint 重写）。

    返回 `(core_attrs, innov_candidates, raw_to_final_map, stats)`。
    """
    _emit = log or (lambda _m: None)
    agg = {k: v for k, v in agg.items() if not is_product_type(k)}
    old_set = {str(x).strip() for x in (old_names or set()) if str(x).strip() and not is_product_type(x)}

    # Step 2A: Parallel 5-dimension merge (deterministic ordering, temperature=0.0)
    by_dim: dict[str, list[tuple[str, Mapping[str, Any]]]] = defaultdict(list)
    for nm, st in sorted(agg.items(), key=lambda x: (-int(x[1].get("runs", 0)), x[0])):
        by_dim[_primary_dim(st["dims"])].append((nm, st))

    def _merge_one_dim(dim_items):
        dim, items = dim_items
        if len(items) < 2:
            return {}
        lines = [
            f"- {nm} | {st['runs']}轮 | {st['hints'][0][:60] if st['hints'] else ''}"
            for nm, st in items
        ]
        prompt = DIM_MERGE_PROMPT.format(dim=dim) + "\n候选属性列表：\n" + "\n".join(lines)
        res = chat_json_retry(llm, prompt, temperature=0.0, max_tokens=2048, purpose=f"s16v2_dim_{dim}")
        mp = res.get("map", {}) if isinstance(res, dict) else {}
        return {
            str(k).strip(): v2_lex_norm(str(v or ""))
            for k, v in mp.items()
            if str(k).strip() in agg and not is_product_type(v) and v2_lex_norm(str(v or "")) and v2_lex_norm(str(v or "")) != str(k).strip()
        }

    dim_map: dict[str, str] = {}
    ordered_dims = sorted(by_dim.items(), key=lambda kv: kv[0])
    if len(ordered_dims) > 1:
        with ThreadPoolExecutor(max_workers=min(5, len(ordered_dims))) as ex:
            for part in ex.map(_merge_one_dim, ordered_dims):
                dim_map.update(part)
    elif ordered_dims:
        dim_map.update(_merge_one_dim(ordered_dims[0]))

    mid_raw: dict[str, dict[str, Any]] = defaultdict(_empty_state)
    for nm, st in agg.items():
        tgt = dim_map.get(nm, nm)
        _merge_state(mid_raw[tgt], st, alias_name=nm if nm != tgt else None)

    lex_mp = v2_lex_fold_map(mid_raw)
    mid: dict[str, dict[str, Any]] = defaultdict(_empty_state)
    for nm, st in mid_raw.items():
        tgt = lex_mp.get(nm, nm)
        _merge_state(mid[tgt], st, alias_name=nm if nm != tgt else None)

    # Step 2B: Cluster-first cross-dimension merge + restrained judge
    cross_map: dict[str, str] = {}
    if len(mid) >= 2:
        mid_lines = [
            f"[{i}] {nm} | {_primary_dim(st['dims'])} | {st['runs']}轮 | {st['hints'][0][:55] if st['hints'] else ''}"
            for i, (nm, st) in enumerate(sorted(mid.items(), key=lambda x: (-x[1]["runs"], x[0])), 1)
        ]
        c_res = chat_json_retry(
            llm,
            CROSS_DIM_MERGE_PROMPT + "\n全部属性清单：\n" + "\n".join(mid_lines),
            temperature=0.0, max_tokens=2048, purpose="s16v2_cross_cluster",
        )
        cross_map = parse_clusters_to_map(c_res, set(mid.keys()))

    full_changed: list[tuple[str, str]] = []
    for raw_nm in sorted(agg.keys()):
        t1 = dim_map.get(raw_nm, raw_nm)
        t1b = lex_mp.get(t1, t1)
        t2 = cross_map.get(t1b, t1b)
        if t2 != raw_nm:
            full_changed.append((raw_nm, t2))

    rej_keys: set[str] = set()
    if full_changed:
        j_lines = [
            f"[{i}] {k}（{agg[k]['hints'][0][:36] if agg[k].get('hints') else ''}） => {v}"
            for i, (k, v) in enumerate(full_changed)
        ]
        try:
            j_res = chat_json_retry(
                llm, JUDGE_MERGE_PROMPT + "\n".join(j_lines),
                temperature=0.0, max_tokens=1024, purpose="s16v2_judge",
            )
            for it in (j_res.get("reject") or []) if isinstance(j_res, dict) else []:
                if isinstance(it, list) and it:
                    try:
                        idx = int(it[0])
                        if 0 <= idx < len(full_changed):
                            rej_keys.add(full_changed[idx][0])
                    except (TypeError, ValueError):
                        pass
        except Exception as exc:  # noqa: BLE001
            _emit(f"⚠ V2 裁判审核失败(跳过驳回): {exc}")

    raw_to_mid: dict[str, str] = {}
    for raw_nm in agg:
        if raw_nm in rej_keys:
            raw_to_mid[raw_nm] = raw_nm
        else:
            t1 = dim_map.get(raw_nm, raw_nm)
            t1b = lex_mp.get(t1, t1)
            raw_to_mid[raw_nm] = cross_map.get(t1b, t1b)

    # Warm-start anchoring: if a cluster contains a previous spec name, keep the previous canonical name
    anchored = 0
    if old_set:
        grp: dict[str, set[str]] = defaultdict(set)
        for raw_nm, c in raw_to_mid.items():
            grp[c].add(raw_nm)
        for c, members in grp.items():
            hits = members & old_set
            if hits and c not in old_set:
                anchor = max(hits, key=len)
                for raw_nm in members:
                    raw_to_mid[raw_nm] = anchor
                anchored += 1

    merged: dict[str, dict[str, Any]] = defaultdict(_empty_state)
    for raw_nm, st in agg.items():
        tgt = raw_to_mid[raw_nm]
        _merge_state(merged[tgt], st, alias_name=raw_nm if raw_nm != tgt else None)

    # Step 2C: Final focused polish on surviving core (runs>=2) + innov_candidates (runs==1 & innov)
    active_dict: dict[str, dict[str, Any]] = {
        nm: st for nm, st in merged.items()
        if st["runs"] >= 2 or (st["runs"] == 1 and st["innov"])
    }
    polish_map: dict[str, str] = {}
    if active_dict:
        polish_lex = v2_lex_fold_map(active_dict)
        polish_lines = [
            f"[{i}] {nm} | {'核心' if st['runs'] >= 2 else '新技术候选'} | {_primary_dim(st['dims'])} | {st['hints'][0][:75] if st['hints'] else ''}"
            for i, (nm, st) in enumerate(sorted(active_dict.items(), key=lambda x: (-x[1]["runs"], x[0])), 1)
        ]
        try:
            p_res = chat_json_retry(
                llm,
                FINAL_POLISH_PROMPT + f"\n类目：{cat_name}\n待终审属性清单：\n" + "\n".join(polish_lines),
                temperature=0.0, max_tokens=2048, purpose="s16v2_final_polish",
            )
            p_clusters = parse_clusters_to_map(p_res, set(active_dict.keys()))
            raw_renames = (p_res.get("renames") or {}) if isinstance(p_res, dict) else {}
            p_renames = {
                str(k).strip(): v2_lex_norm(str(v or ""))
                for k, v in raw_renames.items()
                if str(k).strip() in active_dict and not is_product_type(v)
                and v2_lex_norm(str(v or ""))
                and v2_lex_norm(str(v or "")) != str(k).strip()
            }
            base_p = {**polish_lex, **p_clusters}
            for nm in active_dict:
                p1 = base_p.get(nm, nm)
                p2 = p_renames.get(p1, p1)
                if p2 != nm:
                    polish_map[nm] = p2
        except Exception as exc:  # noqa: BLE001
            _emit(f"⚠ V2 终审复核失败(保留当前结果): {exc}")
            polish_map = dict(polish_lex)

    if polish_map:
        polished: dict[str, dict[str, Any]] = defaultdict(_empty_state)
        for nm, st in active_dict.items():
            tgt = polish_map.get(nm, nm)
            _merge_state(polished[tgt], st, alias_name=nm if nm != tgt else None)
        active_dict = dict(polished)

    # Guarantee mandatory 颜色 always exist in core_attrs
    mandatory_defs = (
        ("颜色", "规格适配", "形态：单选；优先从SKU/标题提取中文主色（如黑色/白色/灰色/银色/原木色），多色用、分隔，未明确填未明确"),
    )
    for req_nm, req_dim, req_hint in mandatory_defs:
        if req_nm not in active_dict:
            st = _empty_state()
            st["runs"] = 99
            st["dims"][req_dim] = 1
            st["hints"].append(req_hint)
            active_dict[req_nm] = st
        elif active_dict[req_nm]["runs"] < 2:
            active_dict[req_nm]["runs"] = 2

    # Step 2D: Chunked parallel Hint Standardization (≤30 attrs/batch to prevent max_tokens truncation)
    if active_dict:
        ordered_active = sorted(active_dict.items(), key=lambda x: (-x[1]["runs"], x[0]))
        hint_batches = [ordered_active[i:i + 30] for i in range(0, len(ordered_active), 30)]

        def _polish_hint_batch(b_idx_items):
            b_idx, b_items = b_idx_items
            h_lines = [
                f"[{i}] {nm} | {_primary_dim(st['dims'])} | 原hint: {' || '.join(st['hints'][:3])}"
                for i, (nm, st) in enumerate(b_items, 1)
            ]
            try:
                h_res = chat_json_retry(
                    llm,
                    HINT_POLISH_PROMPT + f"\n类目：{cat_name}\n待规范属性（共{len(b_items)}个）：\n" + "\n".join(h_lines),
                    temperature=0.0, max_tokens=4096, purpose=f"s16v2_hint_polish_{b_idx}",
                )
                return (h_res.get("hints") or {}) if isinstance(h_res, dict) else {}
            except Exception as exc:  # noqa: BLE001
                _emit(f"⚠ V2 hint 统一重写批次 {b_idx + 1} 失败(沿用原 hint): {exc}")
                return {}

        std_hints: dict[str, Any] = {}
        if len(hint_batches) > 1:
            with ThreadPoolExecutor(max_workers=min(4, len(hint_batches))) as ex:
                for part in ex.map(_polish_hint_batch, enumerate(hint_batches)):
                    std_hints.update(part)
        else:
            std_hints.update(_polish_hint_batch((0, hint_batches[0])))
        for nm, st in active_dict.items():
            new_h = str(std_hints.get(nm) or "").strip()
            if new_h:
                st["hints"] = [new_h]

    # Build final outputs
    def _to_item(nm: str, st: Mapping[str, Any], *, is_innov_cand: bool = False) -> dict[str, Any]:
        aliases = sorted(a for a in (st.get("aliases") or set()) if a and a != nm)
        return {
            "name": nm,
            "dim": _primary_dim(st["dims"]),
            "hint": st["hints"][0] if st.get("hints") else "",
            "source": "llm",
            "modified": False,
            "runs": int(st["runs"]),
            "innovative": True if is_innov_cand else bool(st.get("innov")),
            "aliases": aliases,
        }

    core_attrs = [
        _to_item(nm, st)
        for nm, st in sorted(active_dict.items(), key=lambda x: (-x[1]["runs"], x[0]))
        if st["runs"] >= 2
    ]
    innov_candidates = [
        _to_item(nm, st, is_innov_cand=True)
        for nm, st in sorted(active_dict.items(), key=lambda x: (-x[1]["runs"], x[0]))
        if st["runs"] == 1 and st["innov"]
    ]

    raw_to_final = {
        raw_nm: polish_map.get(mid_nm, mid_nm)
        for raw_nm, mid_nm in raw_to_mid.items()
    }
    stats = {
        "raw": len(agg),
        "dim_m": len(dim_map),
        "lex_m": len(lex_mp),
        "cross_m": len(cross_map),
        "judge_rej": len(rej_keys),
        "anchored": anchored,
        "polish_m": len(polish_map),
        "core": len(core_attrs),
        "innov_cand": len(innov_candidates),
    }
    return core_attrs, innov_candidates, raw_to_final, stats


# ---------------------------------------------------------------- 高价差异化漏项补查（模块 1 + 模块 2）

HIGH_PRICE_DIFF_GAPFILL_PROMPT = STEP16_POLICY + """你是资深亚马逊类目高价差异化属性审计专家。
下面给出：① 当前已收敛的【现有属性清单】（名称与定义）；② 类目【高价段独立父体样本】（带 ASIN、价格与完整文案）；③ 【中低价对照样本】。

你的唯一任务：找出高价样本的文案/参数中**明确宣称**、可能支撑溢价、且**现有属性清单无法独立表达或无法比较**的差异化属性候选（通常仅 0~8 个，宁缺毋滥）。

重点扫描以下 4 类最容易漏的高价值差异（跨类目通用）：
1. **量化性能上限 / 持久度**：现有清单只有“方式/配置”列，但缺少能定量比较的时长、精度、承重、温度/速度/续航上限等数值指标；
2. **高阶规格细分**：现有清单只有布尔“是否带X”或大杂烩多选，但高价款实际靠细分规格（如清晰度/分辨率、档位数、独立分区/容量等级）拉开价差；
3. **专有技术 / 材料升级 / 安全认证**：仅在部分高价款出现的明确技术方案、材质工艺升级或权威认证；
4. **高端体验 / 智能识别 / 安全防护能力**：高价款独有且可客观判定的具体功能或防护能力。

严格约束：
1. **禁止重复已有属性**：若现有属性的定义和取值已经能完整记录该能力（例如某多选/枚举列已含该值），严禁重复提出！
2. **禁止空泛宣传词**：严禁提出“高端设计 / 专业级 / 品质优良 / 豪华款”等无法客观标注的形容词。
3. **强制原文证据**：每条候选必须给出至少 1 条来自上方【高价段独立父体样本】的真实 `asin` 与英文/中文原文摘录 `quote`，不得编造 ASIN 或原文。
4. **属性名自带业务对象（2~10 中文字）**，`hint` 必须以 `形态：数值/单选/多选/布尔；` 开头并写明判定口径与单一单位（数值型）。
5. 严格输出 JSON：
{"candidates": [{"name": "属性名", "dim": "核心功能|结构形态|材料材质|技术方案|规格适配", "kind": "number|enum|multi_enum|bool|text", "hint": "形态：...；判定口径与单位", "question": "标注时要回答的具体问题", "closest_existing": "最接近的现有属性名（无则空）", "gap_reason": "为什么现有属性无法独立记录或比较", "evidence": [{"asin": "B0XXXX", "quote": "原文摘录"}]}]}
"""

_GENERIC_FLUFF_RE = re.compile(r"^(?:高端|专业级|优质|豪华|精致|高品质|顶级|旗舰|耐用|美观|时尚|实用)")
_ASIN_COLS = ("变体ASIN", "父ASIN", "父体ASIN", "ASIN", "asin", "parent_asin", "Parent ASIN")
_PARENT_ASIN_COLS = ("父ASIN", "父体ASIN", "parent_asin", "Parent ASIN")
_BOOL_STRIP_RE = re.compile(r"是否(?:带|有|支持|具备|可|含)?")
_UNIVERSAL_MEASURE_SUFFIXES = (
    "时长", "温度", "重量", "功率", "容量", "尺寸", "厚度", "长度", "宽度", "高度",
    "精度", "噪音", "分贝", "转速", "压力", "电压", "电流", "频率", "寿命", "距离", "角度",
)


def _extract_row_asin(row: Any) -> str:
    for c in _ASIN_COLS:
        if c in row and row.get(c) not in (None, ""):
            val = str(row.get(c) or "").strip().upper()
            if val and val.lower() not in ("nan", "none"):
                return val
    return ""


def _extract_row_parent_asin(row: Any) -> str:
    for c in _PARENT_ASIN_COLS:
        if c in row and row.get(c) not in (None, ""):
            val = str(row.get(c) or "").strip().upper()
            if val and val.lower() not in ("nan", "none"):
                return val
    return _extract_row_asin(row)


def _count_unique_parents(evidence: Any) -> int:
    if not isinstance(evidence, list):
        return 0
    parents: set[str] = set()
    for e in evidence:
        if not isinstance(e, Mapping):
            continue
        pid = str(e.get("parent_asin") or e.get("asin") or "").strip().upper()
        if pid:
            parents.add(pid)
    return len(parents)


def normalize_hp_candidate(cand: Mapping[str, Any]) -> dict[str, Any]:
    """统一归一化高价候选的证据状态与独立父体计数（供写盘与 WebUI 读取共用，兼容旧 JSON）。"""
    out = dict(cand)
    evs = [e for e in (out.get("evidence") or []) if isinstance(e, Mapping) and str(e.get("asin") or "").strip() and str(e.get("quote") or "").strip()]
    high_evs = [e for e in evs if not e.get("is_control")]
    out["evidence"] = high_evs
    out["high_parent_count"] = _count_unique_parents(high_evs)
    if high_evs:
        out["status"] = "高价段有原文"
    elif out.get("source_type") == "lossy_bool_merge":
        out["status"] = "归并降维待复核"
    else:
        out["status"] = "高价低频待核实"
    if not str(out.get("kind") or "").strip():
        from tools.attr_stability.hint_schema import infer_kind_and_shape
        out["kind"] = infer_kind_and_shape(str(out.get("name") or ""), str(out.get("hint") or ""))[0]
    return out


def collect_retained_high_price_candidates(
    agg: Mapping[str, Mapping[str, Any]],
    raw_to_final: Mapping[str, str],
    final_attrs: list[dict[str, Any]],
    high_bands: set[str],
    *,
    exclude: set[str] | None = None,
) -> list[dict[str, Any]]:
    """模块 1（0 LLM 成本）：保留两类易被常规流程静默淘汰的高价候选。

    1) `high_band_low_freq`：出现在最高价格段、但因 `runs == 1` 未进入核心集的候选；
    2) `lossy_bool_merge`：原非布尔细分候选，在归并中被折叠进含「是否」的布尔列（丢失可比较性）。
    """
    from tools.attr_stability.hint_schema import infer_kind_and_shape

    excl = exclude or set()
    final_by_name = {str(a.get("name") or "").strip(): a for a in (final_attrs or []) if isinstance(a, dict)}
    final_names = set(final_by_name.keys())
    final_base_names = {_BOOL_STRIP_RE.sub("", n) for n in final_names if n}
    all_aliases: set[str] = set()
    for a in final_attrs or []:
        for al in (a.get("aliases") or []):
            s = str(al or "").strip()
            if s:
                all_aliases.add(s)

    def _is_bool_attr(a: Mapping[str, Any] | None) -> bool:
        if not isinstance(a, Mapping):
            return False
        nm = str(a.get("name") or "").strip()
        hs = a.get("hint_schema") if isinstance(a.get("hint_schema"), Mapping) else {}
        if hs.get("kind") == "bool":
            return True
        if "是否" in nm:
            return True
        return bool(re.search(r"形态\s*[：:]\s*布尔", str(a.get("hint") or "")))

    out_by_name: dict[str, dict[str, Any]] = {}
    for raw_nm, st in (agg or {}).items():
        nm = v2_lex_norm(raw_nm)
        if not nm or nm in final_names or nm in excl or is_product_type(nm) or _GENERIC_FLUFF_RE.search(nm):
            continue
        nm_base = _BOOL_STRIP_RE.sub("", nm)
        if nm_base and nm_base in final_base_names:
            continue
        runs = int(st.get("runs") or 0)
        bands = sorted(str(b) for b in (st.get("bands") or ()) if str(b).strip())
        in_high = bool(set(bands) & high_bands) if high_bands else False
        tgt = str(raw_to_final.get(raw_nm) or raw_nm).strip()
        hint = (st.get("hints") or [""])[0] if st.get("hints") else ""
        dim = _primary_dim(st.get("dims") or Counter())
        kind = infer_kind_and_shape(nm, hint)[0]
        is_raw_bool = ("是否" in nm) or kind == "bool"

        # 路径 A：非布尔细分被有损归并进布尔列
        if (not is_raw_bool) and tgt in final_by_name and _is_bool_attr(final_by_name[tgt]) and tgt != nm:
            prev = out_by_name.get(nm)
            if prev is None or runs > prev.get("runs", 0):
                out_by_name[nm] = {
                    "name": nm,
                    "dim": dim,
                    "kind": kind,
                    "hint": hint,
                    "runs": runs,
                    "bands": bands,
                    "innovative": bool(st.get("innov")),
                    "source_type": "lossy_bool_merge",
                    "status": "归并降维待复核",
                    "closest_existing": tgt,
                    "gap_reason": f"原独立指标「{nm}」在归并中被折叠进布尔列「{tgt}」，合并后无法独立比较具体规格/能力",
                    "question": f"商品在「{nm}」上的具体规格或能力是什么？",
                    "evidence": [],
                    "high_parent_count": 0,
                    "price_range": " / ".join(bands[-2:]) if bands else "",
                }
            continue

        # 路径 B：高价段低频未入围（runs == 1 且未被已有属性及其别名覆盖）
        if runs == 1 and in_high and tgt not in final_names and nm not in all_aliases:
            out_by_name.setdefault(nm, {
                "name": nm,
                "dim": dim,
                "kind": kind,
                "hint": hint,
                "runs": runs,
                "bands": bands,
                "innovative": bool(st.get("innov")),
                "source_type": "high_band_low_freq",
                "status": "高价低频待核实",
                "closest_existing": "",
                "gap_reason": f"在高价段（{'、'.join(bands)}）出现但仅 1 轮被票数门槛筛除，建议核查是否为高价差异化指标",
                "question": f"高价商品在「{nm}」上是否具备可比较的差异化能力？",
                "evidence": [],
                "high_parent_count": 0,
                "price_range": " / ".join(bands[-2:]) if bands else "",
            })

    return sorted(
        out_by_name.values(),
        key=lambda x: (0 if x["source_type"] == "lossy_bool_merge" else 1, -int(x.get("runs") or 0), x["name"]),
    )


def select_high_price_gapfill_samples(
    groups_parents: list[tuple[str, str, pd.DataFrame]],
    *,
    seen_asins: set[str] | None = None,
    top_bands_n: int = 3,
    high_limit: int = 28,
    control_limit: int = 6,
) -> tuple[list[tuple[str, dict[str, Any]]], list[tuple[str, dict[str, Any]]], set[str]]:
    """选取最高 `top_bands_n`（默认 3）个价格段的 20–30 个独立父体（优先常规轮未抽到的）+ 5–8 个中低价对照父体。"""
    if not groups_parents:
        return [], [], set()
    seen = {a.upper() for a in (seen_asins or set()) if a}
    k = max(1, min(int(top_bands_n), len(groups_parents)))
    high_groups = groups_parents[-k:]
    ctrl_groups = groups_parents[:-k]
    high_band_labels = {str(lbl) for _bid, lbl, _g in high_groups}

    def _rows_from_group(lbl: str, g_df: pd.DataFrame) -> list[tuple[str, dict[str, Any]]]:
        if g_df is None or g_df.empty:
            return []
        price_col = next((c for c in ("价格($)", "价格", "售价", "price", "current_price") if c in g_df.columns), None)
        work = g_df.copy()
        if price_col:
            work["__hp_p"] = pd.to_numeric(work[price_col], errors="coerce").fillna(-1.0)
            work = work.sort_values("__hp_p", ascending=False)
        unseen_rows: list[tuple[str, dict[str, Any]]] = []
        seen_rows: list[tuple[str, dict[str, Any]]] = []
        for _, row in work.iterrows():
            rd = row.to_dict()
            rd.pop("__hp_p", None)
            asin = _extract_row_asin(rd)
            if asin and asin in seen:
                seen_rows.append((lbl, rd))
            else:
                unseen_rows.append((lbl, rd))
        return unseen_rows + seen_rows

    # 分层轮询从最高 3 个价格段均衡抽取，总计最多 high_limit（20~30）个独立父体
    per_band_lists = [_rows_from_group(str(lbl), g_df) for _bid, lbl, g_df in reversed(high_groups)]
    high_picked: list[tuple[str, dict[str, Any]]] = []
    used_asins: set[str] = set()
    pos = [0] * len(per_band_lists)
    while len(high_picked) < high_limit:
        progressed = False
        for bi, blist in enumerate(per_band_lists):
            while pos[bi] < len(blist):
                lbl, rd = blist[pos[bi]]
                pos[bi] += 1
                asin = _extract_row_asin(rd)
                if asin and asin in used_asins:
                    continue
                if asin:
                    used_asins.add(asin)
                high_picked.append((lbl, rd))
                progressed = True
                break
            if len(high_picked) >= high_limit:
                break
        if not progressed:
            break

    # 从中低价段取 control_limit（5~8）个代表对照父体（优先中价段）
    ctrl_picked: list[tuple[str, dict[str, Any]]] = []
    if ctrl_groups:
        ctrl_lists = [_rows_from_group(str(lbl), g_df) for _bid, lbl, g_df in reversed(ctrl_groups)]
        cpos = [0] * len(ctrl_lists)
        while len(ctrl_picked) < control_limit:
            progressed = False
            for bi, blist in enumerate(ctrl_lists):
                while cpos[bi] < len(blist):
                    lbl, rd = blist[cpos[bi]]
                    cpos[bi] += 1
                    asin = _extract_row_asin(rd)
                    if asin and asin in used_asins:
                        continue
                    if asin:
                        used_asins.add(asin)
                    ctrl_picked.append((lbl, rd))
                    progressed = True
                    break
                if len(ctrl_picked) >= control_limit:
                    break
            if not progressed:
                break

    return high_picked, ctrl_picked, high_band_labels


def _format_gapfill_rows(
    rows: list[tuple[str, dict[str, Any]]],
    field_limits: Mapping[str, int],
    *,
    max_chars: int = 50000,
) -> tuple[str, dict[str, dict[str, Any]]]:
    """将父体样本格式化为带 ASIN/价格段/价格 的紧凑行，并返回 ASIN→元信息映射用于证据核验。"""
    lines: list[str] = []
    meta_by_asin: dict[str, dict[str, Any]] = {}
    total = 0
    for idx, (lbl, rd) in enumerate(rows, 1):
        asin = _extract_row_asin(rd)
        price_val = None
        for pc in ("价格($)", "价格", "售价", "price", "current_price"):
            if pc in rd and rd.get(pc) not in (None, ""):
                try:
                    price_val = float(rd.get(pc))
                    break
                except (TypeError, ValueError):
                    pass
        parts = [f"#{idx}", f"ASIN:{asin or 'UNKNOWN'}", f"价格段:{lbl}"]
        if price_val is not None:
            parts.append(f"价格:${price_val:.2f}")
        full_text_pieces: list[str] = []
        for label, cands in V2_SAMPLE_COLS:
            col = next((c for c in cands if c in rd), None)
            if col is None:
                continue
            val = str(rd.get(col) if rd.get(col) is not None else "").strip()
            if not val or val.lower() in ("nan", "none"):
                continue
            lim = int(field_limits.get(label, 800))
            if len(val) > lim:
                val = val[:lim] + "…"
            parts.append(f"{label}:{val}")
            full_text_pieces.append(val)
        line = " | ".join(parts)
        if total + len(line) > max_chars and lines:
            break
        lines.append(line)
        total += len(line) + 1
        if asin:
            meta_by_asin[asin] = {
                "asin": asin,
                "parent_asin": _extract_row_parent_asin(rd) or asin,
                "band": lbl,
                "price": price_val,
                "text": " ".join(full_text_pieces),
            }
    return "\n".join(lines), meta_by_asin


def run_high_price_diff_gapfill(
    llm: Any,
    groups_parents: list[tuple[str, str, pd.DataFrame]],
    final_attrs: list[dict[str, Any]],
    *,
    cat_name: str,
    field_limits: Mapping[str, int] | None = None,
    seen_asins: set[str] | None = None,
    retained_candidates: list[dict[str, Any]] | None = None,
    exclude: set[str] | None = None,
    top_bands_n: int = 3,
    high_limit: int = 28,
    control_limit: int = 6,
    log: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    """模块 2：对最高 `top_bands_n`（默认 3）个价格段的 20–30 个独立父体执行增量找漏，并与模块 1 合并去重。"""
    _emit = log or (lambda _m: None)
    limits = dict(field_limits or V2_EXTRACT_LIMITS)
    excl = exclude or set()
    final_names = {str(a.get("name") or "").strip() for a in (final_attrs or []) if isinstance(a, dict)}
    final_base_names = {_BOOL_STRIP_RE.sub("", n) for n in final_names if n}
    all_aliases: set[str] = set()
    for a in final_attrs or []:
        if isinstance(a, dict):
            for al in (a.get("aliases") or []):
                s = str(al or "").strip()
                if s:
                    all_aliases.add(s)

    def _skip_hp_name(name: str, *, check_aliases: bool = True) -> bool:
        if not name or name in final_names or name in excl or is_product_type(name) or _GENERIC_FLUFF_RE.search(name):
            return True
        if check_aliases and name in all_aliases:
            return True
        return bool(_BOOL_STRIP_RE.sub("", name) in final_base_names)

    high_rows, ctrl_rows, _high_bands = select_high_price_gapfill_samples(
        groups_parents,
        seen_asins=seen_asins,
        top_bands_n=top_bands_n,
        high_limit=high_limit,
        control_limit=control_limit,
    )
    existing_lines = [
        f"- {a.get('name')} ({a.get('dim') or ''})：{str(a.get('hint_short') or a.get('hint') or '')[:120]}"
        for a in (final_attrs or [])
        if isinstance(a, dict) and a.get("name")
    ]
    ctrl_text, ctrl_meta = _format_gapfill_rows(ctrl_rows, limits, max_chars=16000)

    # 每批 ≤15 个高价父体（20~30 父体 = 2 次调用，避免单次上下文过长）
    batch_size = 15
    high_batches = [high_rows[i:i + batch_size] for i in range(0, len(high_rows), batch_size)] if high_rows else []

    merged: dict[str, dict[str, Any]] = {}
    for b_idx, batch in enumerate(high_batches):
        high_text, asin_meta = _format_gapfill_rows(batch, limits, max_chars=52000)
        if not high_text:
            continue
        prompt = (
            HIGH_PRICE_DIFF_GAPFILL_PROMPT
            + f"\n类目：{cat_name}\n"
            + f"【现有属性清单（共 {len(existing_lines)} 个，严禁重复提出）】\n"
            + "\n".join(existing_lines)
            + f"\n\n【高价段独立父体样本（最高 {top_bands_n} 个价格段，第 {b_idx + 1}/{len(high_batches)} 批，共 {len(batch)} 个父体）】\n"
            + high_text
            + ("\n\n【中低价对照样本】\n" + ctrl_text if ctrl_text else "")
        )
        try:
            res = chat_json_retry(
                llm, prompt, temperature=0.0, max_tokens=3072, purpose=f"s16v2_high_price_gapfill_{b_idx}"
            )
        except Exception as exc:  # noqa: BLE001
            _emit(f"⚠ 高价差异化补查批次 {b_idx + 1} 失败(跳过): {str(exc)[:120]}")
            continue
        raw_cands = (res.get("candidates") or []) if isinstance(res, dict) else []
        if not isinstance(raw_cands, list):
            continue
        for item in raw_cands:
            if not isinstance(item, Mapping):
                continue
            nm = v2_lex_norm(str(item.get("name") or ""))
            if _skip_hp_name(nm, check_aliases=True):
                continue
            raw_ev = item.get("evidence") if isinstance(item.get("evidence"), list) else []
            verified_ev: list[dict[str, Any]] = []
            control_ev: list[dict[str, Any]] = []
            seen_ev_asin: set[str] = set()
            prices: list[float] = []
            bands_set: set[str] = set()
            for ev in raw_ev:
                if not isinstance(ev, Mapping):
                    continue
                ea = str(ev.get("asin") or "").strip().upper()
                quote = str(ev.get("quote") or "").strip()
                if not (ea and quote) or ea in seen_ev_asin:
                    continue
                if ea in asin_meta:
                    seen_ev_asin.add(ea)
                    meta = asin_meta[ea]
                    if meta.get("price") is not None:
                        prices.append(float(meta["price"]))
                    if meta.get("band"):
                        bands_set.add(str(meta["band"]))
                    verified_ev.append({
                        "asin": ea,
                        "parent_asin": str(meta.get("parent_asin") or ea),
                        "price": f"${meta['price']:.2f}" if meta.get("price") is not None else "",
                        "band": str(meta.get("band") or ""),
                        "quote": quote[:260],
                    })
                elif ea in ctrl_meta:
                    seen_ev_asin.add(ea)
                    cmeta = ctrl_meta[ea]
                    control_ev.append({
                        "asin": ea,
                        "parent_asin": str(cmeta.get("parent_asin") or ea),
                        "price": f"${cmeta['price']:.2f}" if cmeta.get("price") is not None else "",
                        "band": str(cmeta.get("band") or ""),
                        "quote": quote[:260],
                        "is_control": True,
                    })
            if not verified_ev:
                continue
            existing = merged.get(nm)
            if existing is None:
                p_range = (
                    f"${min(prices):.2f}" if len(prices) == 1
                    else (f"${min(prices):.2f}–${max(prices):.2f}" if prices else "")
                )
                merged[nm] = {
                    "name": nm,
                    "dim": str(item.get("dim") or "核心功能").strip(),
                    "kind": str(item.get("kind") or "").strip(),
                    "hint": str(item.get("hint") or "").strip(),
                    "question": str(item.get("question") or "").strip(),
                    "closest_existing": str(item.get("closest_existing") or "").strip(),
                    "gap_reason": str(item.get("gap_reason") or "").strip(),
                    "evidence": verified_ev,
                    "control_evidence": control_ev,
                    "high_parent_count": _count_unique_parents(verified_ev),
                    "bands": sorted(bands_set),
                    "price_range": p_range,
                    "runs": 1,
                    "innovative": True,
                    "source_type": "high_price_gapfill",
                    "status": "高价段有原文",
                }
            else:
                have_asins = {e["asin"] for e in existing["evidence"]}
                for ve in verified_ev:
                    if ve["asin"] not in have_asins:
                        existing["evidence"].append(ve)
                        have_asins.add(ve["asin"])
                have_ctrl = {e["asin"] for e in (existing.get("control_evidence") or [])}
                for ce in control_ev:
                    if ce["asin"] not in have_ctrl:
                        existing.setdefault("control_evidence", []).append(ce)
                        have_ctrl.add(ce["asin"])
                existing["high_parent_count"] = _count_unique_parents(existing["evidence"])
                existing["bands"] = sorted(set(existing.get("bands") or []) | bands_set)
                all_p = [
                    float(e["price"].lstrip("$"))
                    for e in existing["evidence"]
                    if str(e.get("price") or "").startswith("$")
                ]
                if all_p:
                    existing["price_range"] = (
                        f"${min(all_p):.2f}" if len(all_p) == 1 else f"${min(all_p):.2f}–${max(all_p):.2f}"
                    )

    # 并入模块 1（高价段低频 + 有损归并候选）；模块 2 有实证原文优先
    for rc in (retained_candidates or []):
        nm = v2_lex_norm(str(rc.get("name") or ""))
        if _skip_hp_name(nm, check_aliases=False):
            continue
        if nm in merged:
            merged[nm]["runs"] = max(int(merged[nm].get("runs") or 0), int(rc.get("runs") or 0))
            if rc.get("source_type") == "lossy_bool_merge" and not merged[nm].get("closest_existing"):
                merged[nm]["closest_existing"] = rc.get("closest_existing") or ""
        else:
            merged[nm] = normalize_hp_candidate(rc)

    # 跨批近义合并：① 同 kind 且共享 ≥4 字后缀；② 同 kind 同 dim 且共享通用 2 字量纲后缀且前缀有共字/同近邻属性
    def _can_consolidate(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
        anm, bnm = str(a.get("name") or ""), str(b.get("name") or "")
        ak, bk = str(a.get("kind") or ""), str(b.get("kind") or "")
        if not (anm and bnm and ak and ak == bk):
            return False
        if len(anm) >= 5 and len(bnm) >= 5 and anm[-4:] == bnm[-4:]:
            return True
        if str(a.get("dim") or "") == str(b.get("dim") or "") and len(anm) >= 4 and len(bnm) >= 4:
            if anm[-2:] == bnm[-2:] and anm[-2:] in _UNIVERSAL_MEASURE_SUFFIXES:
                if (set(anm[:-2]) & set(bnm[:-2])) or (
                    a.get("closest_existing") and a.get("closest_existing") == b.get("closest_existing")
                ):
                    return True
        return False

    consolidated: list[dict[str, Any]] = []
    for item in merged.values():
        item = normalize_hp_candidate(item)
        hit = next((prev for prev in consolidated if _can_consolidate(prev, item)), None)
        if hit is None:
            consolidated.append(item)
        else:
            have_asins = {e["asin"] for e in (hit.get("evidence") or []) if isinstance(e, Mapping)}
            for ve in (item.get("evidence") or []):
                if isinstance(ve, Mapping) and ve.get("asin") not in have_asins:
                    hit.setdefault("evidence", []).append(ve)
                    have_asins.add(ve["asin"])
            hit["high_parent_count"] = _count_unique_parents(hit.get("evidence"))
            hit["bands"] = sorted(set(hit.get("bands") or []) | set(item.get("bands") or []))
            hit["runs"] = max(int(hit.get("runs") or 0), int(item.get("runs") or 0))
            all_p = [
                float(str(e["price"]).lstrip("$"))
                for e in (hit.get("evidence") or [])
                if isinstance(e, Mapping) and str(e.get("price") or "").startswith("$")
            ]
            if all_p:
                hit["price_range"] = (
                    f"${min(all_p):.2f}" if len(all_p) == 1 else f"${min(all_p):.2f}–${max(all_p):.2f}"
                )
            hit.update(normalize_hp_candidate(hit))

    ranked = sorted(
        consolidated,
        key=lambda x: (
            0 if x.get("evidence") else (1 if x.get("source_type") == "lossy_bool_merge" else 2),
            -int(x.get("high_parent_count") or 0),
            -int(x.get("runs") or 0),
            str(x.get("name") or ""),
        ),
    )
    return ranked
