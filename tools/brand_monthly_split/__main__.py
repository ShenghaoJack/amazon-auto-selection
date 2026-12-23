"""CLI 入口：python -m tools.brand_monthly_split --cat <CAT> [--live] [--only 14.1]"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from tools.brand_monthly_split.config import TaskConfig
from tools.brand_monthly_split.runner import run_isolated_pipeline


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="14.1-14.6 品牌扩搜与月度变体销量拆分（隔离运行）")
    ap.add_argument("--cat", required=True, help="类目目录名，如 Automatic Cat Feeders-US-202608")
    ap.add_argument("--data-root", default="data", help="数据根目录（默认 data）")
    ap.add_argument("--reference-date", default=None, help="固定分析基准日 YYYY-MM-DD")
    ap.add_argument("--months", default=None, help="逗号分隔月份列表（调试可用如 2026-08,2026-09）")
    ap.add_argument("--only", default=None, help="仅运行单个子任务: 14.1~14.6")
    ap.add_argument("--from-subtask", default=None, help="从指定子任务起运行: 14.1~14.6")
    ap.add_argument("--no-resume", action="store_true", help="忽略已完成状态从头重跑")
    ap.add_argument("--retry-review", action="store_true", help="14.3 保留已核验/已排除断点，仅重新抓取并复核 review 队列")
    ap.add_argument("--live", action="store_true", help="全量启用在线适配器（14.2浏览器扩搜 + 14.3步骤10抓页 + 14.4按月查竞品 + 14.5按月查流量来源）")
    ap.add_argument("--live-expand", action="store_true", help="仅14.2启用卖家精灵浏览器在线扩搜")
    ap.add_argument("--live-verify", action="store_true", help="仅14.3启用步骤10缓存+代理抓页核验")
    ap.add_argument("--live-history", action="store_true", help="仅14.4启用网页查竞品+MCP按月拉数")
    ap.add_argument("--live-traffic", action="store_true", help="仅14.5启用按月按父ASIN网页查流量来源（自动剪枝单变体及无销量父体）")
    ap.add_argument("--expand-dir", default=None, help="14.2本地扩搜导出目录（替代在线提交）")
    ap.add_argument("--monthly-ss-dir", default=None, help="14.4本地卖家精灵按月导出目录（替代在线拉数）")
    ap.add_argument("--monthly-traffic-dir", default=None, help="14.5本地流量来源按月导出目录（替代在线抓取）")
    args = ap.parse_args(argv)

    months = [m.strip() for m in args.months.split(",") if m.strip()] if args.months else None
    cat_root = Path(args.data_root) / args.cat
    cfg = TaskConfig.build(args.cat, cat_root, reference_date=args.reference_date, months=months)
    res = run_isolated_pipeline(
        cfg,
        only=args.only,
        from_subtask=args.from_subtask,
        resume=not args.no_resume,
        retry_review=args.retry_review,
        live=args.live,
        live_expand=args.live_expand,
        live_verify=args.live_verify,
        live_history=args.live_history,
        live_traffic=args.live_traffic,
        expand_dir=args.expand_dir,
        monthly_ss_dir=args.monthly_ss_dir,
        monthly_traffic_dir=args.monthly_traffic_dir,
    )
    print(json.dumps({k: v.get("files") for k, v in res.items()}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
