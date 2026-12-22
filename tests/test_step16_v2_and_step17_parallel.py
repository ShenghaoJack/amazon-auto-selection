# -*- coding: utf-8 -*-
"""Regression tests for Step 16 V2 pipeline and Step 17 parallel annotation."""
from __future__ import annotations

from collections import Counter
import threading
import time
from types import SimpleNamespace

import pandas as pd

from tools.attr_stability.spec import innovative_after_band_review

from tools.attr_stability.attr_runner import CallableProducer, run_round
from tools.attr_stability.conflict_adjudication import adjudicate
from tools.attr_stability.v2_pipeline import (
    dedupe_parents_df,
    v2_lex_fold_map,
    v2_lex_norm,
    v2_merge_pipeline,
)


def test_innovation_review_requires_a_strict_majority_of_known_bands():
    assert innovative_after_band_review(True, ["A", "B", "C"], ["A", "B", "C", "D"]) is False
    assert innovative_after_band_review(True, ["A", "B", "unknown"], ["A", "B", "C", "D"]) is True
    assert innovative_after_band_review(True, [], []) is True
    assert innovative_after_band_review(False, ["A"], ["A"]) is False


def test_v2_dedupe_parents_keeps_top_revenue():
    df = pd.DataFrame({
        "父ASIN": ["P1", "P1", "P2"],
        "月销售额($)": [100, 900, 300],
        "标题": ["Low", "High", "Other"],
    })
    out = dedupe_parents_df(df)
    assert len(out) == 2
    assert set(out["标题"]) == {"High", "Other"}


def test_v2_lex_norm_and_fold_map():
    assert v2_lex_norm("单次充电续航时长（天）") == "单次充电续航时长"
    assert v2_lex_norm("是否带有童锁") == "是否带童锁"

    items = {
        "商品高度": {"runs": 3},
        "产品高度": {"runs": 2},
        "单支高度": {"runs": 1},
        "套装数量": {"runs": 2},
        "套装件数": {"runs": 1},
        "粗细调节档位": {"runs": 2},
        "粗细调节档位数": {"runs": 3},
    }
    mp = v2_lex_fold_map(items)
    assert mp["产品高度"] == "商品高度"
    assert mp["单支高度"] == "商品高度"
    assert mp["套装件数"] == "套装数量"
    assert mp["粗细调节档位"] == "粗细调节档位数"


def test_v2_merge_pipeline_end_to_end_with_rename_and_hint_polish():
    class _MockLLM:
        def chat_json(self, prompt: str, **kwargs):
            purpose = kwargs.get("purpose", "")
            if purpose.startswith("s16v2_dim_"):
                return {"map": {"是否带摄像头": "摄像头配置", "摄像头分辨率": "摄像头配置"}}
            if purpose == "s16v2_cross_cluster":
                return {"clusters": [{"canonical": "产品类型", "members": ["产品形态", "产品类型"]}]}
            if purpose == "s16v2_judge":
                return {"reject": []}
            if purpose == "s16v2_final_polish":
                return {
                    "clusters": [],
                    "renames": {"可重复使用": "吸湿剂是否可重复使用"},
                }
            if purpose.startswith("s16v2_hint_polish"):
                return {
                    "hints": {
                        "摄像头配置": "形态：单选；取值：无/1080P单摄/2K单摄/未明确；按标注分辨率判定。",
                        "吸湿剂是否可重复使用": "形态：布尔；取值：是/否/未明确；明确支持烘干再生判是。",
                        "产品类型": "形态：单选；取值：定时电动/重力式/未明确。",
                        "颜色": "形态：单选；优先从SKU/标题提取中文主色。",
                        "云台追踪": "形态：布尔；取值：是/否/未明确；支持云台旋转追踪判是。",
                    }
                }
            return {}

    agg = {
        "是否带摄像头": {"runs": 2, "bands": {"$50-100"}, "dims": Counter({"技术方案": 2}), "innov": False, "hints": ["是/否/未明确"]},
        "摄像头分辨率": {"runs": 2, "bands": {"$100+"}, "dims": Counter({"技术方案": 2}), "innov": False, "hints": ["1080P/2K"]},
        "产品形态": {"runs": 3, "bands": {"$50-100"}, "dims": Counter({"结构形态": 3}), "innov": False, "hints": ["定时电动/重力式"]},
        "可重复使用": {"runs": 2, "bands": {"$10-30"}, "dims": Counter({"核心功能": 2}), "innov": False, "hints": ["干燥剂烘干后可复用"]},
        "云台追踪": {"runs": 1, "bands": set(), "dims": Counter({"技术方案": 1}), "innov": True, "hints": ["360度追踪"]},
    }
    agg["产品类型"] = agg["产品细分类型"] = agg["产品形态"]
    core, innov, mapping, stats = v2_merge_pipeline(_MockLLM(), agg, cat_name="CatFeeder", old_names={"产品类型"})
    core_by = {a["name"]: a for a in core}
    assert not {"产品类型", "产品形态", "产品细分类型"} & core_by.keys()
    assert "产品形态" not in mapping
    assert "颜色" in core_by
    assert "摄像头配置" in core_by
    assert "形态：单选；取值：无/1080P单摄/2K单摄/未明确" in core_by["摄像头配置"]["hint"]
    assert "吸湿剂是否可重复使用" in core_by
    assert "可重复使用" not in core_by
    assert [a["name"] for a in innov] == ["云台追踪"]
    assert stats["core"] == len(core)


def test_step17_parallel_run_round_and_semaphore(tmp_path):
    """run_round should run a1 & a2 in parallel while respecting producer.workers semaphore."""
    lock = threading.Lock()
    active = 0
    max_active = 0

    def fake_fn(prompt: str):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        # Extract xl_row ids from prompt
        import re
        ids = [int(x) for x in re.findall(r'"xl_row"\s*:\s*(\d+)', prompt)]
        return {
            "rows": [
                {
                    "xl_row": rid,
                    "attributes": {
                        "材质": "不锈钢",
                        "材质_来源": "标题",
                        "材质_依据": "不锈钢机身",
                    },
                }
                for rid in ids
            ]
        }

    rows = [{"xl_row": i, "标题": f"不锈钢机身 商品{i}", "五点描述": "不锈钢机身"} for i in range(1, 5)]
    prod = CallableProducer(
        fn=fake_fn,
        rows=rows,
        out_dir=str(tmp_path / "runs"),
        prefix="a",
        prompt_text="标注材质",
        chunk=2,
        workers=4,
    )
    assert prod.workers == 4

    # Run produce in parallel directly via ThreadPoolExecutor (verify concurrent execution + cap)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        res_list = list(pool.map(lambda tag: prod.produce(tag), ["a1", "a2"]))
    assert len(res_list) == 2
    assert set(res_list[0].keys()) == {1, 2, 3, 4}
    assert set(res_list[1].keys()) == {1, 2, 3, 4}
    assert max_active >= 2
    assert max_active <= 4


def test_step17_fill_missing_parallel(tmp_path):
    lock = threading.Lock()
    active = 0
    max_active = 0

    def fake_fn(prompt: str):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.04)
        with lock:
            active -= 1
        import re
        ids = [int(x) for x in re.findall(r'"xl_row"\s*:\s*(\d+)', prompt)]
        return {
            "rows": [
                {
                    "xl_row": rid,
                    "attributes": {
                        "材质": "不锈钢",
                        "材质_来源": "标题",
                        "材质_依据": "不锈钢机身",
                    },
                }
                for rid in ids
            ]
        }

    input_rows = [{"xl_row": i, "标题": f"不锈钢机身 商品{i}", "五点描述": ""} for i in range(1, 5)]
    prod = CallableProducer(
        fn=fake_fn, rows=input_rows, out_dir=str(tmp_path), prefix="a",
        prompt_text="补漏", chunk=12, workers=4, save_raw=False,
    )
    existing = {i: {"xl_row": i, "attributes": {}} for i in range(1, 5)}
    missing_map = {1: ["材质"], 2: ["材质", "颜色"], 3: ["材质", "容量"], 4: ["材质", "功率"]}
    out = prod.fill_missing(existing, missing_map, run_tag="a1")
    assert all(out[i]["attributes"].get("材质") == "不锈钢" for i in range(1, 5))
    assert max_active >= 2


def test_step17_conflict_adjudication_parallel(tmp_path):
    lock = threading.Lock()
    active = 0
    max_active = 0

    def fake_fn(prompt: str):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        import re
        ids = [int(x) for x in re.findall(r'"xl_row"\s*:\s*(\d+)', prompt)]
        return {
            "rows": [
                {
                    "xl_row": rid,
                    "attributes": {
                        "材质": {"value": "不锈钢", "source": "标题", "basis": "标题：不锈钢机身"}
                    },
                }
                for rid in ids
            ]
        }

    input_rows = [{"xl_row": i, "标题": f"不锈钢机身 商品{i}", "亮点": "", "五点描述": "", "详细参数": "", "SKU": ""} for i in range(1, 9)]
    prod = CallableProducer(
        fn=fake_fn, rows=input_rows, out_dir=str(tmp_path), prefix="a",
        prompt_text="复核", chunk=4, workers=4, save_raw=False,
    )
    cells = {}
    for i in range(1, 9):
        cells[f"{i}|attr.材质"] = {
            "kind": "value",
            "agree": False,
            "values": [{"value": "不锈钢", "by": ["a1"]}, {"value": "塑料", "by": ["a2"]}],
            "mode": "",
        }
        cells[f"{i}|attr.材质_来源"] = {"kind": "source", "mode": ""}
        cells[f"{i}|attr.材质_依据"] = {"kind": "basis", "mode": ""}

    rules = SimpleNamespace(attrs={"材质": SimpleNamespace(values=["不锈钢", "塑料"])})
    summary = adjudicate(cells, {}, prod, rules, log=lambda _m: None)
    assert summary["resolved_cells"] == 8
    assert summary["model_calls"] == 2
    assert max_active == 2
    assert all(cells[f"{i}|attr.材质"]["mode"] == "不锈钢" for i in range(1, 9))


def test_step16_modes_follow_data_period_and_next_button_is_step17():
    from pathlib import Path
    from steps.step16_attribute_annotation import step16_mode_for_period

    assert step16_mode_for_period({"CAT": "Cat-US-202612", "TRAFFIC_MONTH": "2026-12", "STEP16_RUN_MODE": "cold"}) == "rolling"
    assert step16_mode_for_period({"CAT": "Cat-US-20261217-RECENT30", "TRAFFIC_MONTH": "2026-12", "STEP16_RUN_MODE": "rolling"}) == "cold"
    for value in ("最近30天", "最近 30 天", "recent30", "last30", "近30天"):
        assert step16_mode_for_period({"CAT": "Cat", "TRAFFIC_MONTH": value}) == "cold"
    assert step16_mode_for_period({"CAT": "Cat", "COMPETITOR_MONTH": "last30"}) == "cold"
    assert step16_mode_for_period({"CAT": "Cat", "TRAFFIC_MONTH": "2026-12", "COMPETITOR_MONTH": "最近30天"}) == "rolling"
    assert step16_mode_for_period({}) == "rolling"

    html = Path("webui/index.html").read_text(encoding="utf-8")
    assert 'id="step16RunMode"' not in html
    assert 'id="step16ModeInfo"' in html
    assert 'id="btnStep16RunMode"' in html
    start = html.index("async function runStep17FromAttr()")
    end = html.index("function updateAttrStatus()", start)
    action = html[start:end]
    assert 'step: 17' in action and 'step: 16' not in action
    assert '__attrDirty' in action and 'status !== "confirmed"' in action


def test_cross_category_multi_value_guidance_is_in_extraction_and_annotation_prompts():
    from tools.attr_stability.feature_groups import MULTI_VALUE_GUIDANCE
    from tools.attr_stability.v2_pipeline import EXTRACT_STATIC_PREFIX, HINT_POLISH_PROMPT
    from steps.step17_attr_annotation import compact_annotation_prompt
    assert "顿号" in MULTI_VALUE_GUIDANCE and "复合材质" in MULTI_VALUE_GUIDANCE
    assert MULTI_VALUE_GUIDANCE in EXTRACT_STATIC_PREFIX
    assert MULTI_VALUE_GUIDANCE in HINT_POLISH_PROMPT
    assert MULTI_VALUE_GUIDANCE in compact_annotation_prompt("自定义模板", "", "")
    builtin = ("# 步骤17通用属性标注核心规则\\n## 4. 输出格式（**逐字符遵守，不得增删键**）\\n"
               "省略\\n## 5. 强制自检（提交前逐条走）\\n" + MULTI_VALUE_GUIDANCE)
    assert MULTI_VALUE_GUIDANCE in compact_annotation_prompt(builtin, "", "")
