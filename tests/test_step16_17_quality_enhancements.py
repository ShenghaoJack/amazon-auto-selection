# -*- coding: utf-8 -*-
"""步骤 16/17 五项系统性增强回归测试（P0-1 ~ P1-5）。"""
from __future__ import annotations

import threading
import time

import pandas as pd

from tools.attr_stability.attr_runner import CallableProducer
from tools.attr_stability.definition_review import definition_findings
from tools.attr_stability.feature_groups import annotation_hint
from tools.attr_stability.hint_schema import build_acceptance_report, ensure_attr_hint_schema
from tools.attr_stability.v2_pipeline import HINT_POLISH_PROMPT


def test_p0_1_annotation_hint_prefers_full_hint_over_hint_short():
    """P0-1: 步骤17应默认使用步骤16面板确认的完整 hint，而非被截断的 hint_short。"""
    entry = {
        "name": "出水模式",
        "hint": "形态：多选；提取具体出水形态（如水龙头式/涌泉式/瀑布式），不含控制方式与模式数量。",
        "hint_short": "多选(闭集：水龙头式/涌泉式等)",
    }
    got = annotation_hint(entry)
    assert "不含控制方式与模式数量" in got
    assert got == entry["hint"]

    # 仅在完整 hint 为空时退回 hint_short
    assert annotation_hint({"name": "材质", "hint": "", "hint_short": "单选(不锈钢/塑料)"}) == "单选(不锈钢/塑料)"


def test_p0_2_and_p0_3_definition_findings_and_acceptance_report_catch_real_defects():
    """P0-2 & P0-3: 捕获布尔极性反转、否则判否、空泛属性名、同义词堆砌与维度混杂。"""
    bad_bool = {
        "name": "是否带过滤系统",
        "hint": "形态：布尔；取值：是 / 否 / 未明确；标题或五点明确标注 No Filter、Filter-Free 或无需更换滤芯判「是」，否则「否」或「未明确」。",
    }
    bad_generic = {
        "name": "核心",
        "hint": "形态：多选；取值：持续流动水 / 双饮水模式；未明确填未明确",
    }
    bad_bloated = {
        "name": "出水模式",
        "hint": (
            "形态：多选；取值：水龙头模式 / 涌泉模式 / 瀑布模式 / 水龙头流 / 涌泉流 / 瀑布流 / "
            "双水流模式 / 双水流 / 感应出水模式 / 感应出水 / 定时出水模式 / 定时出水 / "
            "连续流 / 间歇流 / 气泡流 / 花洒流 / 喷泉模式 / 1种 / 2种 / 3种 / 多模式；未明确填未明确"
        ),
    }
    clean_bool = {
        "name": "是否带夜视",
        "hint": "形态：布尔；取值：是 / 否 / 未明确；明确支持红外夜视/Night Vision判「是」，明确无夜视判「否」，未提及判「未明确」。",
    }

    findings = definition_findings([bad_bool, bad_generic, bad_bloated, clean_bool])
    by_attr = {f["属性"]: {iss["类型"] for iss in f["问题"]} for f in findings}

    assert "布尔极性反转" in by_attr["是否带过滤系统"]
    assert "布尔未提及口径过严" in by_attr["是否带过滤系统"]
    assert "属性名过于空泛" in by_attr["核心"]
    assert "取值词表冗余或维度混杂" in by_attr["出水模式"]
    assert "是否带夜视" not in by_attr

    # 同步检查 build_acceptance_report 汇总 quality_warnings
    spec = {
        "cat": "Cat Fountains-US-20261216-RECENT30",
        "attributes": [
            ensure_attr_hint_schema(dict(bad_bool), render=False),
            ensure_attr_hint_schema(dict(bad_generic), render=False),
            ensure_attr_hint_schema(dict(bad_bloated), render=False),
            ensure_attr_hint_schema(dict(clean_bool), render=False),
        ],
    }
    rep = build_acceptance_report(spec)
    assert rep["summary"]["quality_warning_count"] == 3
    assert set(rep["summary"]["quality_warning_attrs"]) == {"是否带过滤系统", "核心", "出水模式"}
    assert "严禁把否定词写成判「是」" in HINT_POLISH_PROMPT
    assert "严禁写「否则判否」" in HINT_POLISH_PROMPT


def test_p1_4_step16_verify_limits_aligned_and_dynamic(tmp_path):
    """P1-4: 步骤16验证阶段对齐提取上限，并按实际数据动态放宽，不再按 250/500 字硬截断。"""
    from core.config import Config
    from core.paths import Paths
    from steps.base import StepContext
    from steps.step16_attribute_annotation import Step16AttributeAnnotation

    seen_prompts: list[str] = []

    class _FakeLLM:
        def chat_json(self, prompt, **kw):
            seen_prompts.append(prompt)
            return {"present": ["测试属性"]}

    cfg = Config({"CAT": "Test-US-202612", "DATA_ROOT": str(tmp_path), "DRY_RUN": False})
    ctx = StepContext(cfg, Paths(cfg))
    ctx._llm = _FakeLLM()

    long_hl = "H" * 600 + " HL_END_MARK"
    long_bl = "B" * 1600 + " BL_END_MARK"
    df = pd.DataFrame([{"标题": "Feeder", "亮点": long_hl, "五点描述": long_bl, "详细参数": "k:v", "SKU": "S1"}])
    st = Step16AttributeAnnotation()
    found = st._backfill_band_data(
        ctx,
        [("band1", "$10-$20", df)],
        [{"name": "测试属性", "hint": "形态：单选；测试说明"}],
        per_round=10,
    )
    assert found == {"测试属性": ["$10-$20"]}
    assert seen_prompts and "HL_END_MARK" in seen_prompts[0] and "BL_END_MARK" in seen_prompts[0]


def test_p1_5_step17_dimension_groups_run_concurrently_within_semaphore(tmp_path):
    """P1-5: 步骤17按维度拆组后，同一 chunk 内多个属性组应并发调用且遵守 workers 信号量。"""
    lock = threading.Lock()
    active = [0]
    peak = [0]

    def fake_fn(prompt: str):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.08)
        with lock:
            active[0] -= 1
        # 返回当前组的属性编码
        import re
        codes = re.findall(r'"(p\d+)":', prompt)
        return {
            "rows": [
                {
                    "xl_row": 2,
                    "category_check": {"判定": "属于本类目", "信号": []},
                    "attributes": {c: ["测试值", "标题", "Feeder"] for c in codes},
                }
            ]
        }

    groups = [
        {"label": f"维度{i}", "attributes": [f"属性{i}"], "prompt_text": "P", "compact_prompt_text": "CP"}
        for i in range(1, 5)
    ]
    prod = CallableProducer(
        fn=fake_fn,
        rows=[{"xl_row": 2, "标题": "Feeder"}],
        out_dir=str(tmp_path),
        prefix="a",
        prompt_text="P",
        chunk=10,
        workers=4,
        save_raw=False,
        attr_groups=groups,
    )
    out = prod._produce_chunk([{"xl_row": 2, "标题": "Feeder"}], "a1", None)
    assert peak[0] >= 2, f"期望 4 个维度组并发执行，实际峰值并发仅 {peak[0]}"
    assert peak[0] <= 4
    assert set(out[2]["attributes"].keys()) >= {"属性1", "属性2", "属性3", "属性4"}
