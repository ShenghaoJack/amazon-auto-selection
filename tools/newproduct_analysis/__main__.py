# -*- coding: utf-8 -*-
"""CLI 入口：python -m tools.newproduct_analysis --cat <类目名> [--prod ...] [--keepa ...] [--out ...]"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import AnalysisConfig
from .overrides import load_overrides
from .pipeline import read_keepa_cache, read_prod_workbook, run, write_report, write_summary

DEFAULT_DATA_ROOT = Path("data")
SUBDIR = "14_品牌扩搜月度拆分"
PROD_NAME = "品牌扩搜-12个月变体销量拆分.xlsx"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tools.newproduct_analysis", description="新品成长分析（结构化数据操作）")
    ap.add_argument("--cat", required=True, help="类目目录名，如 Automatic Cat Feeders-US-202610")
    ap.add_argument("--data-root", default=str(DEFAULT_DATA_ROOT), help="数据根目录（默认 ./data）")
    ap.add_argument("--prod", default=None, help="成品工作簿路径（默认 <data-root>/<cat>/14_品牌扩搜月度拆分/品牌扩搜-12个月变体销量拆分.xlsx）")
    ap.add_argument("--keepa", default=None, help="keepa 月均缓存 json（默认 <data-root>/<cat>/14_品牌扩搜月度拆分/keepa_monthly_cache.json）")
    ap.add_argument("--llm-review", action="store_true", help="启用大模型复核（默认关闭）")
    ap.add_argument("--out", default=None, help="输出目录（默认 <data-root>/<cat>/14_品牌扩搜月度拆分/analysis）")
    args = ap.parse_args(argv)

    from dataclasses import replace as _replace

    cfg = AnalysisConfig()
    if args.llm_review:
        cfg = _replace(cfg, llm_review_enabled=True)
    base = Path(args.data_root) / args.cat / SUBDIR
    prod = Path(args.prod) if args.prod else base / PROD_NAME
    keepa = Path(args.keepa) if args.keepa else base / "keepa_monthly_cache.json"
    out_dir = Path(args.out) if args.out else base / "analysis"

    if not prod.is_file():
        print(f"[ERROR] 成品工作簿不存在: {prod}", file=sys.stderr)
        return 2

    print(f"成品: {prod}")
    print(f"keepa: {keepa} ({'有' if keepa.is_file() else '缺失，BSR 将为空'})")
    rows = read_prod_workbook(prod, cfg)
    print(f"S1 事实表来源行数: {len(rows)}")
    override_path = base / cfg.overrides_name
    overrides = load_overrides(override_path)
    print(f"MCP 覆盖层: {override_path} ({'有' if overrides else '无'} {len(overrides)} 条)")
    bundle = run(rows, read_keepa_cache(keepa), cfg, overrides)
    print(f"S1 事实条数={bundle['facts_all']} → S0 新品过滤+老品父体隔离后={bundle['facts_count']}（老品父体 {bundle['old_parents']} 个） | S2 家族数={bundle['families_count']} | 参与评估={len(bundle['results'])}")

    xlsx = write_report(bundle, cfg, out_dir / "新品成长分析.xlsx")
    js = write_summary(bundle, cfg, out_dir / "新品成长分析_summary.json")

    from collections import Counter
    print("\nS6 结论分布:")
    for k, v in Counter(r["结论"] for r in bundle["results"]).most_common():
        print(f"  {k}: {v}")
    from . import validate as _v

    _checks = _v.run_checks(bundle, bundle.get("facts_rows") or [], bundle.get("facts_all_rows") or [], cfg)
    print("\n全量校验:")
    for chk in _checks:
        flag = chk["结果"]
        if flag != "通过":
            print(f"  [{flag}] {chk['检查项']}: {chk['数量']} | {chk['说明']}")
    print("  " + str(_v.summarize(_checks)))
    print(f"\n已输出:\n  {xlsx}\n  {js}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
