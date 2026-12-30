"""Regression tests for new-product lifecycle thresholds: Step 14/15=180d, Step 14.6=360d."""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd

from core.config import Config
from core.paths import Paths
from core.traffic_fields import NEW_PRODUCT_MAX_DAYS, classify_lifecycle
from steps.base import StepContext
from steps.step14_traffic_split import Step14TrafficSplit
from tools import step15_market_assessment as market


def _make_ctx(tmp_path) -> StepContext:
    cfg = Config({
        "CAT": "TestCat-US-202612",
        "CATEGORY_NAME": "TestCat",
        "DATA_ROOT": str(tmp_path),
        "SITE": "美国",
    })
    return StepContext(cfg, Paths(cfg))


def test_step14_calc_listed_days_180d_boundary(tmp_path):
    today = datetime.now().date()
    rows = [
        {"变体ASIN": "A0", "上架时间": (today - timedelta(days=0)).strftime("%Y-%m-%d")},
        {"变体ASIN": "A180", "上架时间": (today - timedelta(days=180)).strftime("%Y-%m-%d")},
        {"变体ASIN": "A181", "上架时间": (today - timedelta(days=181)).strftime("%Y-%m-%d")},
        {"变体ASIN": "A360", "上架时间": (today - timedelta(days=360)).strftime("%Y-%m-%d")},
        {"变体ASIN": "AMISS", "上架时间": ""},
    ]
    ctx = _make_ctx(tmp_path)
    out = Step14TrafficSplit()._calc_listed_days(ctx, pd.DataFrame(rows)).set_index("变体ASIN")

    assert out.loc["A0", "新老品"] == "新品"
    assert out.loc["A180", "新老品"] == "新品"
    assert out.loc["A181", "新老品"] == "老品"
    assert out.loc["A360", "新老品"] == "老品"
    assert out.loc["AMISS", "新老品"] == "未知"


def test_step15_new_seller_share_uses_180d_threshold(tmp_path):
    split_df = pd.DataFrame([
        {"父ASIN": "P1", "变体ASIN": "V1", "价格": 50.0, "变体月销量": 100, "变体月销额": 1000.0,
         "上架天数": 90, "BuyBox卖家": "SellerA", "品牌": "B1", "配送方式": "FBA", "卖家所属地": "CN", "评分数": 10, "评分": 4.5},
        {"父ASIN": "P2", "变体ASIN": "V2", "价格": 50.0, "变体月销量": 100, "变体月销额": 1500.0,
         "上架天数": 180, "BuyBox卖家": "SellerB", "品牌": "B2", "配送方式": "FBA", "卖家所属地": "CN", "评分数": 20, "评分": 4.5},
        {"父ASIN": "P3", "变体ASIN": "V3", "价格": 50.0, "变体月销量": 100, "变体月销额": 7500.0,
         "上架天数": 181, "BuyBox卖家": "SellerC", "品牌": "B3", "配送方式": "FBA", "卖家所属地": "CN", "评分数": 30, "评分": 4.5},
    ])
    rows = market.assess(split_df, pd.DataFrame(), str(tmp_path), "TestCat", "USD", "美国", market.defaults())
    target = next(r for r in rows if r["指标"] == "新卖家占比")

    assert "上架≤180天" in target["原表备注及口径"]
    # V1 (90d, 1000) + V2 (180d, 1500) = 2500 / 10000 = 25.0%, 2 unique sellers; V3 (181d) excluded
    assert target["实际值"].startswith("2 个卖家；新品销额占比 25")
    assert target["判定"] == "达标"


def test_step14_6_classify_lifecycle_360d_boundary():
    assert NEW_PRODUCT_MAX_DAYS == 360
    ref = date(2026, 12, 29)
    assert classify_lifecycle(ref - timedelta(days=181), ref) == (181, "新品")
    assert classify_lifecycle(ref - timedelta(days=360), ref) == (360, "新品")
    assert classify_lifecycle(ref - timedelta(days=361), ref) == (361, "老品")
    assert classify_lifecycle(None, ref) == (None, "未知")
