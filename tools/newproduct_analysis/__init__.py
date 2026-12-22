# -*- coding: utf-8 -*-
"""新品成长分析（结构化数据操作）。

用法：
    python -m tools.newproduct_analysis --cat "Automatic Cat Feeders-US-202610"
    python -m tools.newproduct_analysis --cat ... --prod <成品xlsx> --keepa <keepa缓存json> --out <目录>

输出：
    <out>/新品成长分析.xlsx      （口径说明 / 家族评估 / 变体事件 / 换父体事件 / 家族月度轨迹）
    <out>/新品成长分析_summary.json（配置 + 结论分布 + 稳定成长清单）
"""
from .config import AnalysisConfig
from .pipeline import read_keepa_cache, read_prod_workbook, run, write_report, write_summary

__all__ = [
    "AnalysisConfig",
    "read_prod_workbook",
    "read_keepa_cache",
    "run",
    "write_report",
    "write_summary",
]
