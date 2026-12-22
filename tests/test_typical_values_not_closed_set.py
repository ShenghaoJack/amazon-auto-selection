# -*- coding: utf-8 -*-
"""「典型取值」是**示例**，不是闭集（用户口径 2026-10-09，只做 ①）。

问题是怎么产生的
===============================================================================
`产品类型` 的 hint 里写着「典型取值 竹制砧板 / 实木砧板 / 不锈钢砧板 / …」，
而提示词渲染成：

    逐条照此取值
    凡标出受控值的属性，输出必须逐字符取自该列表

→ 模型把「典型取值」当成**闭集**。实测证据：

    产品类型 的聚类输入（步骤17 产出的原值）= 7 个，**恰好等于** hint 的典型取值，
                                               完全没有「钛金属砧板」
    主体材质 的聚类输入 = 12 个，**有**「钛金属」还有 4 个含钛金属的组合

26 个纯钛砧板全被塞进「不锈钢砧板」→ **缺的那个类从未被产出** →
**聚类永远聚不出它**（聚类只能聚"已经产出过的值"）→ 冲突永久存在。

修法（**通用、不绑类目**）
===============================================================================
不去假设"某属性必须按某维度命名"（有的类目产品类型按材质命名，有的按功能命名）——
而是**把闭集语义解开**：说清「典型取值（示例）」与「受控值（强制值域）」的区别，
并明确「证据指向示例之外就照实写，走新词候选通路」。

本文件锁三件事：
  ① 提示词有 §1b.9 这一节，且写明「不是闭集」；
  ② 属性块渲染里不再出现「逐条照此取值」，且带上了「判据永远是原文证据」；
  ③ §1b 既有编号与交叉引用**没有被破坏**（我插入时撞过号，导致 10 处引用指错）。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROMPT = ROOT / "prompts" / "23_llm_only_pipeline.md"
STEP17 = ROOT / "steps" / "step17_attr_annotation.py"


def test_prompt_has_section_1b9():
    txt = PROMPT.read_text(encoding="utf-8")
    assert "### 1b.9" in txt
    assert "不是闭集" in txt
    assert "判据永远是原文证据" in txt
    # 必须区分两个概念
    assert "典型取值" in txt and "受控值" in txt
    # 必须给出新词候选通路，否则模型只能"硬塞"
    assert "新词候选" in txt


def test_1b_numbering_and_crossrefs_intact():
    """★ 我插入新节时撞过号 → §1b.2/1b.3/1b.4/1b.5 共 10 处引用全部指错。

    所以锁：编号连续无重复，且每条 `§1b.N` 引用都指向**真实存在**的小节。
    """
    txt = PROMPT.read_text(encoding="utf-8")
    nums = re.findall(r"^### (1b\.\d+)", txt, flags=re.M)
    assert nums == ["1b.%d" % i for i in range(1, len(nums) + 1)], \
        "§1b 编号必须从 1b.1 连续递增且不重复，实际: %s" % nums
    have = set(nums)
    for m in re.finditer(r"§(1b\.\d+)", txt):
        assert m.group(1) in have, "交叉引用指向不存在的小节: §%s" % m.group(1)


def test_hint_block_lifts_closed_set_semantics():
    from steps.step17_attr_annotation import Step17AttrAnnotation
    step = Step17AttrAnnotation()
    step._spec_attributes = [{"name": "测试属性", "hint": "按原文判断"}]
    block = step._build_attr_hint_block(None)
    assert "典型取值只是示例" in block
    assert "按原文证据和属性规则判断" in block
    assert "保留真实值及依据" in block and "候选机制" in block
    assert "逐条照此取值" not in block


def test_hint_block_does_not_hardcode_category_terms():
    from steps.step17_attr_annotation import Step17AttrAnnotation
    step = Step17AttrAnnotation()
    step._spec_attributes = [{"name": "测试属性"}]
    block = step._build_attr_hint_block(None)
    for term in ("砧板", "材质大类", "钛金属", "竹制", "不锈钢砧板"):
        assert term not in block


def test_hint_block_requires_value_basis_self_consistency():
    from steps.step17_attr_annotation import Step17AttrAnnotation
    step = Step17AttrAnnotation()
    step._spec_attributes = [{"name": "测试属性"}]
    assert "取值必须与依据自洽" in step._build_attr_hint_block(None)


def test_hint_block_requires_isomorphic_naming():
    from steps.step17_attr_annotation import Step17AttrAnnotation
    step = Step17AttrAnnotation()
    step._spec_attributes = [{"name": "测试属性"}]
    block = step._build_attr_hint_block(None)
    assert "区分维度和命名结构" in block
    assert "证据支持但示例未覆盖的类别" in block
    assert "区分维度由具体定义决定" in block


def test_prompt_has_both_strengthened_rules():
    txt = PROMPT.read_text(encoding="utf-8")
    assert "你填的值必须与你写的" in txt
    assert "嵌着" in txt
    assert "数据决定的" in txt

