# -*- coding: utf-8 -*-
"""14.2 亚马逊前台网页「白名单品牌 + 前2词 × 5页」扩搜与卖家精灵并集去重单测。"""
from __future__ import annotations

import json

from tools.brand_monthly_split.config import TaskConfig
from tools.brand_monthly_split.live_adapters import (
    build_amazon_brand_search_tasks,
    load_local_expand_dir,
)
from tools.brand_monthly_split.s14_2_expand import ingest_expand_exports


def test_build_amazon_brand_search_tasks_defaults_2_keywords_5_pages():
    cfg = TaskConfig(cat="TestCat-US-202612", cat_root="data/TestCat-US-202612", reference_date="2026-12-17")
    assert cfg.web_expand_enabled is True
    assert cfg.web_expand_keywords_limit == 2
    assert cfg.web_expand_pages == 5

    tasks = build_amazon_brand_search_tasks(
        ["automatic cat feeder", "cat food dispenser", "pet feeder wifi"],
        ["PETLIBRO", "oneisall", "PETLIBRO"],
        kw_limit=cfg.web_expand_keywords_limit,
        pages=cfg.web_expand_pages,
    )
    assert len(tasks) == 4  # 2 去重品牌 × 前 2 个词
    assert all(t["pages"] == 5 for t in tasks)
    assert [t["query"] for t in tasks] == [
        "PETLIBRO automatic cat feeder",
        "PETLIBRO cat food dispenser",
        "oneisall automatic cat feeder",
        "oneisall cat food dispenser",
    ]


def test_step14_2_union_merges_sellersprite_and_amazon_web_search(tmp_path):
    raw_dir = tmp_path / "14_2_raw_exports"
    raw_dir.mkdir(parents=True)
    web_dir = raw_dir / "amazon_web_search"
    web_dir.mkdir(parents=True)

    # 1) 卖家精灵导出(含 B0OVERLAP1 + B0SSONLY01)
    (raw_dir / "B001.json").write_text(
        json.dumps([
            {"asin": "B0OVERLAP1", "parent_asin": "B0PARENT01", "title": "PETLIBRO Feeder 5L",
             "page_brand": "PETLIBRO", "monthly_sales": 500, "price": 79.99,
             "keyword": "automatic cat feeder", "brand_query": "PETLIBRO"},
            {"asin": "B0SSONLY01", "parent_asin": "B0PARENT02", "title": "oneisall Feeder 4L",
             "page_brand": "oneisall", "monthly_sales": 300, "price": 49.99,
             "keyword": "automatic cat feeder", "brand_query": "oneisall"},
        ], ensure_ascii=False),
        encoding="utf-8",
    )
    # 2) 亚马逊网页搜索(含重合 B0OVERLAP1 + 网页独有新品 B0WEBNEW01)
    (web_dir / "AMZ_B001_K1.json").write_text(
        json.dumps([
            {"asin": "B0OVERLAP1", "title": "PETLIBRO Feeder 5L",
             "keyword": "automatic cat feeder", "brand_query": "PETLIBRO",
             "source": "amazon_web_brand_search"},
            {"asin": "B0WEBNEW01", "title": "PETLIBRO New 2026 Smart Feeder",
             "keyword": "automatic cat feeder", "brand_query": "PETLIBRO",
             "source": "amazon_web_brand_search"},
        ], ensure_ascii=False),
        encoding="utf-8",
    )

    srcs = load_local_expand_dir(raw_dir)
    assert [s["source"] for s in srcs] == ["sellersprite_competitor", "amazon_web_brand_search"]

    res = ingest_expand_exports(srcs, tmp_path)
    assert res["raw_count"] == 4
    assert res["unique_count"] == 3
    by_asin = {c["asin"]: c for c in res["candidates"]}
    assert set(by_asin.keys()) == {"B0OVERLAP1", "B0SSONLY01", "B0WEBNEW01"}
    # 重合 ASIN 同时保留双路来源，且保留卖家精灵的销量/价格
    assert set(by_asin["B0OVERLAP1"]["sources"]) == {"sellersprite_competitor", "amazon_web_brand_search"}
    assert by_asin["B0OVERLAP1"]["monthly_sales"] == 500.0
    # 网页独有新品顺利进入候选池
    assert by_asin["B0WEBNEW01"]["sources"] == ["amazon_web_brand_search"]
