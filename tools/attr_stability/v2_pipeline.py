"""Step 16 V2 属性发现与收敛流水线（5 维并行归并 + 主题聚类 + 裁判 + 终审去重修正 + Hint 标准化）。"""
from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import re
import time
from typing import Any, Callable, Mapping

import pandas as pd

V2_SAMPLE_COLS: list[tuple[str, tuple[str, ...]]] = [
    ("标题", ("标题", "title")),
    ("五点", ("五点描述", "五点", "卖点", "bullets")),
    ("SKU", ("SKU", "sku", "变体SKU", "卖家SKU")),
]

V2_EXTRACT_LIMITS: dict[str, int] = {"标题": 260, "五点": 800, "SKU": 200}
V2_VERIFY_LIMITS: dict[str, int] = {"标题": 200, "五点": 500, "SKU": 160}

EXTRACT_STATIC_PREFIX = """你是资深亚马逊类目产品属性分析专家。请结合商品样本，按以下 **5 大维度** 逐一扫描提取该类目用于选品差异化分析的属性维度：
1. 核心功能（核心使用/安全/附加功能）
2. 结构形态（如一体/分体、可拆洗、锁扣/汁槽/防滑/底座/便携结构等）
3. 材料材质（主体材质、接触食物/关键部件材质，支持复合材质如“不锈钢+ABS塑料”）
4. 技术方案（驱动/电机原理、温控/制冷/除湿/传感/联网/识别/供电技术等）
5. 规格适配（容量、功率、风速、噪音、厚度/长宽、适用对象/面积等）

硬性规则：
0. 禁止提取商品元数据（品牌/卖家/价格/BSR/评分/评论数/上架时间/配送/ASIN/销量/销额/产地）。
0.5 **固定必出列**：每轮必须包含 **`产品类型`**（归入“结构形态”，不要改名成“产品形态/机身结构形态”）和 **`颜色`**（归入“规格适配”，优先从 SKU/标题提取中文主色）。
1. **严禁把“单个属性值”当成属性名单独开列！**
   - ❌ 错误：`纯钛砧板`、`316医用级不锈钢`、`钛合金接触面` → ✅ 全部收进 **`砧板主体材质`** 的典型取值！
   - ❌ 错误：`RFID项圈`、`AI视觉` 单独开成两列 → ✅ 收进 **`宠物识别方式`** 的典型取值！
   - 只有无法归入任何主属性的**独立新功能/新结构**（如 `快速解冻功能`、`内置磨刀器`、`UV皮肤病检测`、`云台追踪能力`、`负离子护毛功能`）才单独开列并标 `"innovative": true`。
2. **高差异化/前沿新技术标记**：仅对真正属于**少数高价/新品的前沿技术或创新功能**标 `"innovative": true`；常规基础属性一律标 `"innovative": false` 且必须完整保留！
3. **合理保留 `是否*` 布尔列（控制比例约 15%~30%）**：
   - 纯二元是非题（如 `是否可洗碗机清洗`、`是否带童锁`、`是否带自动除霜`、`是否可折叠`）直接用直白的 **`是否*`** 布尔列（hint 写 `是 / 否 / 未明确`）；
   - 仅当某个数值/类型主属性已能无损表达“有无”时（如已有 `水箱容量`/`摄像头配置`/`供电方式`），不再重复抽冗余的 `是否带水箱`/`是否带摄像头`。
4. **属性名必须自带明确业务对象（2~10中文字），严禁光杆名或指代不明！**
   - ❌ 禁止：`容量`、`持续时长`、`可重复使用`、`是否可补充替换`、`驱动方式`、`调节位置`、`续航`
   - ✅ 必须写清对象：`料仓容量`/`水箱容量`、`吸湿有效时长`、`吸湿剂是否可重复使用`、`吸湿剂是否可替换`、`研磨驱动方式`、`粗细调节位置`、`单次充电续航时长`
   - 原则：脱离表格单独看这个列名，业务人员也能一眼知道“是什么的指标/是什么部件可做什么”。
5. **单一原生高频主单位（严禁混用双单位，也不要把单位放进属性名括号里！）**：
   - 数值型属性在 hint 开头必须锁死 **1 个唯一主单位**（优先采用当前类目样本里出现频率最高的原生主单位，如美国站长度大多写 **inch** 就统一用 **inch**，大多写 **cm** 就统一用 **cm**；时长二选一如统一用 **小时** 或 **天**，严禁写“小时或天”；温度统一单一单位）。
   - 例外：`商品尺寸`（外形三围）原样抄录含原单位不换算。
6. 单轮提取 **12~22 个**最具区分度的属性。
7. 严格输出 JSON：
{"attrs": [{"name": "属性名", "dim": "核心功能|结构形态|材料材质|技术方案|规格适配", "innovative": false, "hint": "判定依据与典型取值"}, ...]}

"""

DIM_MERGE_PROMPT = """你是电商产品属性体系归并专家。下面是同一类目在【{dim}】维度下从多个价格段抽取出的候选属性列表。
请将**语义等价、同维重叠、或把单个取值当成属性名**的候选词，合并到一个清晰的规范属性名下。

严格规则：
1. **只做合并（map），严禁删除任何常规基础维度**（功率、风速、噪音、材质、容量、尺寸、喷嘴数等必须保留）。
2. **把“单个取值属性”合并回对应主属性**：如 `纯钛砧板` / `钛合金材质` / `316不锈钢` → 全部映射到 `砧板主体材质`；`外部粗细调节` / `外部调节粗细` / `外部调节结构` → 全部映射到 `粗细调节位置`；`除湿技术方案` / `除湿方式` / `除湿技术` → 全部映射到 `除湿方式`。
3. **同义新技术务必互相合并**（不要因为标了新技术就不敢合并同义词！）。
4. **不同物理部件保持独立**（如 `主体材质` 与 `磨芯材质` 分开）。
5. 仅输出需要改名合并的项（保留原名的省略），严格输出 JSON：
{{"map": {{"旧属性名": "规范属性名", ...}}}}
"""

CROSS_DIM_MERGE_PROMPT = """你是电商产品属性体系终审归并专家。下面是同一类目按 5 个维度分别归并后的属性清单。
请按**语义主题聚类**，把所有存在**同义重复、近义重叠、前后缀变体、或布尔列与同功能配置列重复**的属性归入同一个簇，并为每个簇选出 1 个最简洁规范的属性名（`canonical`）。

必须彻底清查的 6 类高频重叠模式：
1. **主类型统一**：`产品形态` / `机身结构形态` / `产品形态类型` → 统一归为 **`产品类型`**。
2. **同指标前后缀变体与近义词**：
   - 如 `商品高度` / `产品高度` / `单支高度` → **`商品高度`**；
   - `套装数量` / `套装件数` / `套装组成` → **`套装数量`**；
   - `粗细调节档位` / `粗细档位数` / `粗细调节档位数` / `调节档位数` / `研磨档位数量` → **`粗细调节档位数`**；
   - `粗细调节位置` / `调节位置` → **`粗细调节位置`**；
   - `接触食物面材质` / `接触面材质` → **`接触面材质`**；
   - `电机功率` / `额定功率` → **`额定功率`**；`电机类型` / `电机配置` → **`电机类型`**；
   - `温控方式` / `温度调节方式` → **`温控方式`**；`单次续航时长` / `充电续航时长` → **`续航时长`**。
3. **总尺寸与重复尺寸列**：`商品尺寸` / `砧板尺寸` / `砧板长宽尺寸` / `砧板长边尺寸` 绝不同时并存，统一合并为 **`商品尺寸`**（`砧板厚度` 独立保留；若已有 `砧板长度`+`砧板宽度`，可将笼统的 `砧板尺寸`/`砧板长宽尺寸`/`砧板长边尺寸` 并入 `商品尺寸`）。
4. **容量/显示/净化重叠**：`料仓容量` 与 `单只容量` → **`料仓容量`**；`集水容量` 与 `水箱容量` → **`水箱容量`**；`是否可视集水` 与 `水箱是否透明可视` → **`是否可视集水`**；`湿度显示功能` 与 `湿度指示方式` → **`湿度指示方式`**；`空气净化功能` 与 `过滤净化配置` → **`过滤净化配置`**。
5. **布尔列与同类功能/配置列重复（只留 1 个！）**：
   - 纯二元是非题保留 `是否*`（如 `是否带童锁`+`童锁功能` → `是否带童锁`；`是否食品级认证`+`食品级认证` → `是否食品级认证`）；
   - 若同类属性已有多种形态/结构分化，则保留信息量更大的类型/方式列，把多余的 `是否*` 和近义列一起并入（如 `是否免手持`+`免手持结构`+`免手持佩戴方式` → **`免手持方式`**；`是否带充电底座`+`充电底座类型`+`充电底座配置` → **`充电底座配置`**；`加热功能`+`加热方式` → **`加热方式`**）。
6. **严禁误并**：不同物理部件保持独立（如 `主体材质` vs `磨芯材质`、`风速档位数` vs `温度档位数`、`商品尺寸` vs `砧板厚度`），且必须保留 `产品类型` 与 `颜色`。

只输出包含 ≥2 个属性的重复簇（无重复的属性不要输出），严格输出 JSON：
{"clusters": [{"canonical": "规范属性名", "members": ["旧属性名1", "旧属性名2"]}, ...]}
"""

JUDGE_MERGE_PROMPT = """你是极度克制的属性归并裁判。下面是【旧属性名 => 规范属性名】的归并映射。
**只有**当一条映射把**完全不同的物理部件或完全不同的指标**硬并在一起（例如：`主体材质 => 磨芯材质`、`水箱容量 => 料仓容量`、`风速档位数 => 温度档位数`、`商品尺寸 => 砧板厚度`）时，才予以驳回！
以下归并**全部合理，严禁驳回**：
- 具体取值型列名合并回主属性（如 纯钛砧板 => 砧板主体材质）；
- 同义词、前后缀变体合并（如 产品高度/单支高度 => 商品高度、储粮桶容量 => 料仓容量、食盆数量 => 喂食碗数量）；
- 同一功能模块下的细项收敛或布尔+配置合并（如 是否带摄像头/摄像头数量 => 摄像头配置、是否带充电底座/充电底座类型 => 充电底座配置、是否免手持/免手持结构 => 免手持方式、干燥剂仓 => 保鲜方式）。
宁可少驳回，绝不误驳回合理归并！只输出真正跨部件/跨指标错并的序号，严格输出 JSON：{"reject": [[序号整数, "简短理由"], ...]}，全部合理输出 {"reject": []}。

待审核映射：
"""

FINAL_POLISH_PROMPT = """你是电商产品属性体系终审质检专家。下面是某个类目已筛选出的最终属性清单（含核心属性与新技术候选），每行附带其判定依据（hint）。
请克制、精准地完成以下 **两项终审质检**：

### 任务 A：消除残留同义/近义重复簇（`clusters`）
仅合并**语义等价或高度重叠**的属性（如同义词、前后缀变体、重复尺寸列、冗余布尔+配置列），选出 1 个最简洁规范且自带对象的属性名（`canonical`）。
- **严禁误并不同功能或不同物理部件**（如 `香薰/氛围灯` ≠ `App控制`、`主体材质` ≠ `磨芯材质`、`商品尺寸` ≠ `砧板厚度`）；必须保留 `产品类型` 与 `颜色`。

### 任务 B：仅修正真正“光杆/指代不明”的少数属性名（`renames`，通常仅 0~5 个！）
只修改**脱离上下文完全看不出“是什么部件/什么指标”**的极少数模糊名，按 hint 补全关键对象词：
- ✅ **需要改（真正模糊的光杆名）**：
  - `可重复使用` → `吸湿剂是否可重复使用`
  - `持续时长` → `吸湿有效时长`
  - `是否可补充替换` → `吸湿剂是否可替换`
  - `容量` → `料仓容量`
  - `驱动方式` → `研磨驱动方式`
  - `续航` / `单次充电续航` → `单次充电续航时长`
- ❌ **严禁乱改（不要画蛇添足！）**：
  - 严禁给已经清晰的属性名机械加类目名前缀（如不要把 `噪音水平` 改成 `除湿噪音水平`、不要把 `是否双面可用` 改成 `砧板是否双面可用`）；
  - 严禁把多值属性改名成单个取值（如不要把 `启动方式` 改成 `重力感应启动`）；
  - 严禁在属性名后追加括号补充说明（如不要把 `包装数量` 改成 `包装数量（容量/重量）`）；
  - 不要输出 key 与 value 相同的项。

严格输出 JSON（无须修改的项不要输出，宁缺毋滥）：
{
  "clusters": [{"canonical": "规范属性名", "members": ["旧属性名1", "旧属性名2"]}],
  "renames": {"模糊旧属性名": "补全对象后的清晰属性名"}
}
"""

HINT_POLISH_PROMPT = """你是亚马逊商品属性标注规范专家。下面是一份已完成终审归并的类目属性清单（附带归并前所有子项的原始提示）。
请为**每一个属性**重写 1 条精炼、可直接交给下游标注器执行的 `hint`（每条 25~65 中文字），严格遵守：

1. **名实严格一致（最关键！）**：
   - 凡是 `是否*` 布尔列 → 必须以 `形态：布尔；取值：是/否/未明确；` 开头，补一句判“是”的明确依据；
   - 凡是非 `是否*` 的类型/方式/配置/结构列（如 `摄像头配置`、`保鲜方式`、`启动方式`、`产品类型` 等）→ **如果是多态/配置列，严禁只写 `是/否`**，必须综合归并前所有子项提示给出清晰的中文典型枚举值（含 `无` / `未明确`）；若本质是二元有无功能但列名不带“是否”，用 `形态：单选；取值：支持/不支持/未明确；` 写清判定依据；
   - 数值型列 → 必须以 `形态：数值；单一单位：XXX；` 开头（全类目该指标锁死 1 个唯一单位，严禁双单位），给出典型取值示例与 `未明确填未明确`；
   - `商品尺寸`（外形三围）→ 写 `形态：文本；原样抄录含原单位不换算，未明确填未明确`；
   - `颜色` → 固定统一中文主色：`形态：单选；优先从SKU/标题提取中文主色（如黑色/白色/灰色/银色/原木色），多色用、分隔，未明确填未明确`。
2. **剔除抽取期废话**：彻底删除“仅少数新品具备”“属前沿差异化”“核心差异点”等点评语句，只留给标注器用的**形态 + 单位/枚举 + 判定边界**。
3. **禁止漏项或改名**：输出的 key 必须与输入属性名完全一致。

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


def build_v2_sample(
    df: pd.DataFrame,
    field_limits: Mapping[str, int] | None = None,
    *,
    max_chars: int = 34000,
) -> str:
    """构造标题 + 五点(截断) + SKU 紧凑样本串。"""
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
            if not canon or not isinstance(members, list):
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
            if ks in valid_keys and vs and vs != ks and ks not in mp:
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
    old_set = {str(x).strip() for x in (old_names or set()) if str(x).strip()}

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
            if str(k).strip() in agg and v2_lex_norm(str(v or "")) and v2_lex_norm(str(v or "")) != str(k).strip()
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
                if str(k).strip() in active_dict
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

    # Guarantee mandatory 产品类型 and 颜色 always exist in core_attrs
    mandatory_defs = (
        ("产品类型", "结构形态", "形态：单选；依据标题/五点判断该类目下的具体细分产品形态类型，未明确填未明确"),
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
