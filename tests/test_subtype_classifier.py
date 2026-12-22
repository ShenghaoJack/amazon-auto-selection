"""全类目通用「产品细分类型」后置全自动归类测试。"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import openpyxl

from tools.brand_monthly_split.attributes import publish_standardized, resolve_standardized
from tools.brand_monthly_split.config import OUTPUT_DIR_NAME, SPLIT_FILENAME, UNIQUE_REL
from tools.brand_monthly_split.subtype_classifier import (
    CACHE_FILENAME,
    classify_subtypes,
    compute_fingerprint,
)


def _book(path: Path, sheets: dict[str, list[list]]):
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    wb.save(path)


def test_universal_two_stage_classify_and_cache_reuse(tmp_path):
    """任意非喂食器类目（如砧板）应全自动完成两阶段归纳+归类，并支持指纹缓存复用与失效重算。"""
    rows = {
        "B000000001": {"材质": "钛金属", "是否双面可用": "是", "是否带导流槽": "是"},
        "B000000002": {"材质": "实木(相思木)", "是否双面可用": "是", "是否带导流槽": "是"},
        "B000000003": {"材质": "塑料(PP)", "是否双面可用": "否", "是否带导流槽": "否"},
    }
    dims = {"材质": "材料材质", "是否双面可用": "核心功能", "是否带导流槽": "结构与规格"}
    meta = {
        "B000000001": {"标题": "Pure Titanium Cutting Board for Kitchen"},
        "B000000002": {"标题": "Acacia Wood End Grain Butcher Block"},
        "B000000003": {"标题": "Flexible Plastic Cutting Mat Set"},
    }
    llm = MagicMock()
    llm.chat_json.side_effect = [
        {
            "taxonomy": [
                {"priority": 1, "name": "金属抗菌砧板", "parent_type": "金属砧板", "criteria": "材质为钛/不锈钢"},
                {"priority": 2, "name": "实木厚砧板", "parent_type": "木质砧板", "criteria": "材质为相思木/核桃木/枫木"},
                {"priority": 3, "name": "塑料切菜垫/板", "parent_type": "塑料砧板", "criteria": "材质为PP/塑料"},
            ]
        },
        {
            "B000000001": "金属抗菌砧板",
            "B000000002": "实木厚砧板",
            "B000000003": "非法自造类目",  # 触发降批重试
        },
        {
            "B000000003": "塑料切菜垫/板",
        },
    ]

    cache = tmp_path / CACHE_FILENAME
    res1 = classify_subtypes(
        "Cutting Boards", rows, dims, unique_meta=meta, llm=llm, cache_path=cache, workers=1
    )
    assert res1["B000000001"] == {"产品类型": "金属砧板", "产品细分类型": "金属抗菌砧板"}
    assert res1["B000000002"] == {"产品类型": "木质砧板", "产品细分类型": "实木厚砧板"}
    assert res1["B000000003"] == {"产品类型": "塑料砧板", "产品细分类型": "塑料切菜垫/板"}
    assert llm.chat_json.call_count == 3
    assert cache.is_file()

    # 第二次输入未变化：必须命中缓存，不再调用 LLM
    res2 = classify_subtypes(
        "Cutting Boards", rows, dims, unique_meta=meta, llm=llm, cache_path=cache, workers=1
    )
    assert res2 == res1
    assert llm.chat_json.call_count == 3

    # 修改任意一条标准化属性：指纹变化，触发重新归类
    rows["B000000003"]["材质"] = "钛金属"
    fp_new = compute_fingerprint("Cutting Boards", rows, dims)
    assert fp_new != json.loads(cache.read_text(encoding="utf-8"))["input_fingerprint"]
    llm.chat_json.side_effect = [
        {
            "taxonomy": [
                {"priority": 1, "name": "金属抗菌砧板", "parent_type": "金属砧板", "criteria": "材质为钛/不锈钢"},
                {"priority": 2, "name": "实木厚砧板", "parent_type": "木质砧板", "criteria": "材质为木质"},
            ]
        },
        {
            "B000000001": "金属抗菌砧板",
            "B000000002": "实木厚砧板",
            "B000000003": "金属抗菌砧板",
        },
    ]
    res3 = classify_subtypes(
        "Cutting Boards", rows, dims, unique_meta=meta, llm=llm, cache_path=cache, workers=1
    )
    assert res3["B000000003"]["产品细分类型"] == "金属抗菌砧板"
    assert llm.chat_json.call_count == 5


def test_publish_and_resolve_standardized_applies_universal_subtypes(tmp_path):
    """步骤 18 发布与步骤 19 解析时应自动调用通用归类并写入标准化月表（不依赖旧喂食器硬编码）。"""
    root = tmp_path / "CatCat"
    header = ["父ASIN", "变体ASIN", "变体月销量", "上架时间", "标题", "品牌", "价格($)"]
    _book(
        root / OUTPUT_DIR_NAME / SPLIT_FILENAME,
        {
            "2026-10": [
                header,
                ["P1", "B0FGXLCDN2", 100, "2024-01-01", "Smart WiFi App Feeder", "IMIPAW", 69.9],
                ["P2", "B0F7QCKXM4", 80, "2024-02-01", "Button Feeder", "IMIPAW", 49.9],
            ]
        },
    )
    (root / "17_属性标注").mkdir(parents=True, exist_ok=True)
    (root / "17_属性标注/input.json").write_text(
        json.dumps({"source": {"path": UNIQUE_REL}}, ensure_ascii=False), encoding="utf-8"
    )
    spec = {
        "attributes": [
            {"name": "控制方式", "dim": "技术方案"},
            {"name": "联网方式", "dim": "技术方案"},
        ]
    }
    (root / "CatCat-attribute-spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    step18 = root / "18_标准化/CatCat-属性标注-标准化交付.xlsx"
    # 刻意不提供「产品细分类型」列，验证全自动通用归类补齐
    _book(
        step18,
        {
            "属性标注": [
                ["变体ASIN", "控制方式", "联网方式"],
                ["B0FGXLCDN2", "手机APP", "未明确"],
                ["B0F7QCKXM4", "按键面板", "无联网"],
            ]
        },
    )

    llm = MagicMock()
    llm.chat_json.side_effect = [
        {
            "taxonomy": [
                {"priority": 1, "name": "智能APP干粮喂食器", "parent_type": "智能喂食器", "criteria": "控制方式含手机APP或支持联网"},
                {"priority": 2, "name": "按键定时干粮喂食器", "parent_type": "基础喂食器", "criteria": "仅按键面板且无联网"},
            ]
        },
        {
            "B0FGXLCDN2": "智能APP干粮喂食器",
            "B0F7QCKXM4": "按键定时干粮喂食器",
        },
    ]

    out = resolve_standardized(root, llm=llm)
    assert out is not None and out.is_file()
    assert (root / "18_标准化" / CACHE_FILENAME).is_file()

    wb = openpyxl.load_workbook(out, data_only=True)
    ws = wb["唯一ASIN属性汇总"]
    hdr = [ws.cell(2, c).value for c in range(1, ws.max_column + 1)]
    asin_col = hdr.index("变体ASIN") + 1
    sub_col = hdr.index("产品细分类型") + 1
    got = {ws.cell(r, asin_col).value: ws.cell(r, sub_col).value for r in range(3, ws.max_row + 1)}
    wb.close()
    assert got == {
        "B0FGXLCDN2": "智能APP干粮喂食器",
        "B0F7QCKXM4": "按键定时干粮喂食器",
    }

    # 无 llm 再次发布（例如 WebUI 导出或离线测试）：自动命中缓存，不丢细分类型
    out2 = publish_standardized(root, step18, llm=None)
    wb2 = openpyxl.load_workbook(out2, data_only=True)
    ws2 = wb2["唯一ASIN属性汇总"]
    got2 = {ws2.cell(r, asin_col).value: ws2.cell(r, sub_col).value for r in range(3, ws2.max_row + 1)}
    wb2.close()
    assert got2 == got
