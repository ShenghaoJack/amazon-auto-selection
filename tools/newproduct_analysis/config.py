# -*- coding: utf-8 -*-
"""新品成长分析（结构化数据操作）— 全部可调阈值集中在此。

整体流程见 docs/newproduct_analysis.md：
  S1 抽取 → S2 家族链 → S3 事件识别 → S4 在售校验 → S5 滚动评估 → S6 分类 → S7 输出
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class AnalysisConfig:
    """一次分析的阈值与窗口配置。"""

    # ---- 时间窗口 ----
    months: tuple[str, ...] = (
        "2025-11", "2025-12", "2026-01", "2026-02", "2026-03", "2026-04",
        "2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10",
    )
    reference_month: str = "2026-10"      # 判定"是否仍在售"的基准月
    new_product_max_days: int = 360       # 新品定义：上架 <= 360 天

    # ---- 起量 / 认可度分档（件/月）----
    strong_monthly: int = 300             # 前2月月均 >= 此值 = 强开
    medium_monthly: int = 100             # 100~299 = 中开；<100 = 弱开
    min_scale_roll3: float = 100.0        # 末期 roll3 >= 此值才算"起量"（≈新品榜 P65~P70）
    # 规模档位（依据 2026-12-11 MCP 实测榜单分位数：新品榜 P50=27、P75=154、总榜 P25=396、P50=836）
    tier_scaled: float = 100.0            # 已起量
    tier_qualified: float = 300.0         # 合格（接近总榜 P25）
    tier_major: float = 800.0             # 主力（总榜中位以上）

    # ---- 滚动窗口 ----
    roll_window: int = 3                  # 滚动均值窗口
    ramp_consecutive: int = 2             # 连续 N 期 roll3 >= min_scale 才算起量月
    r2_min: float = 0.40                  # 趋势清晰度阈值

    # ---- 趋势判定模式（"rolling" = 只看滚动窗口变化；"regression" = 回归斜率+R²）----
    trend_mode: str = "rolling"
    rise_ratio: float = 1.20        # 末期 roll3 >= 首期 roll3 × 该倍数 = 上升
    decline_drop: float = 0.40      # 回撤 >= 40% 且连续下降 = 显著衰退
    weak_drop: float = 0.20         # 回撤 20%~40% = 回落走弱（不判定为衰退）
    decline_streak: int = 2         # 且需连续 N 期下降
    pullback_tolerance: float = 0.90  # 末期 >= 峰值 × 该值 → 视为"回撤可控"

    # ---- 变体事件 ----
    jump_ratio: float = 1.30              # 合并/拆分当月销量或评论跳升倍数
    merge_share_dominant: float = 0.50    # 合并增量占增长比 >= 此值 = 增长主要来自合并

    # ---- 样本门槛 ----
    # B 口径（默认）：父体保留，只保留父体中"新品变体"的行；老品父体仅作标注
    # A 口径（更严格）：exclude_old_parents=True 时，含老变体的父体整条剔除
    exclude_old_parents: bool = False
    flag_old_parents: bool = True
    min_months: int = 6                   # 至少 N 个月数据才纳入评估
    variant_min_months: int = 3           # 变体层：至少 N 个月数据才出结论
    variant_major_share: float = 0.40     # 变体层：末月销量占家族 >= 该比例 = 主力
    variant_charts_limit: int = 0         # 变体级趋势图：0=全部（≥2 变体的家族）；N>0=按末月销量取前 N；-1=不生成
    overrides_name: str = "mcp_asin_overrides.json"   # MCP 核查结果覆盖层（补齐上架日/在售状态）
    min_total_sales: float = 1.0          # 累计销量 > 此值

    # ---- S7 大模型复核（预留入口，默认关闭）----
    llm_review_enabled: bool = False
    llm_review_batch: int = 5
    llm_review_labels: tuple = ()          # 为空则复核全部结论；可填 (labels["grow_clean"], ...)

    # ---- MCP 在售校验 ----
    mcp_batch_size: int = 20
    mcp_fields: tuple[str, ...] = ("asin", "title", "brand", "price", "rating",
                                   "reviewCount", "bsr", "monthlySales", "availableDate")

    # ---- 结论标签（统一在此，避免各处硬编码字符串）----
    labels: dict = field(default_factory=lambda: {
        "grow_clean": "稳定成长（滚动窗口）",
        "grow_volatile": "成长但波动大",
        "flat_scaled": "已起量但走平",
        "decline": "衰退（滚动窗口）",
        "weakening": "回落走弱（滚动窗口）",
        "not_scaled": "未起量",
        "merge_driven": "增长主要来自合并",
        "delisted": "停售/末期无数据（结论不可用）",
        "tier_none": "未起量(<100)", "tier_scaled": "已起量(100-299)",
        "tier_qualified": "合格(300-799)", "tier_major": "主力(≥800)",
    })

    def month_index(self, month: str) -> int:
        return self.months.index(month) if month in self.months else -1
