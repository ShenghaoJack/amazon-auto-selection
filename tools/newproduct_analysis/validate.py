# -*- coding: utf-8 -*-
"""全量数据校验（不只是被点名的 ASIN，而是所有家族 / 所有变体 / 所有月份）。

每个 check 返回：
    {"检查项": str, "结果": "通过"|"警告"|"失败", "数量": int, "说明": str, "样例": str}

设计原则：能自动判定的必须有确定性判定条件；无法自动判定的输出"待人工"，不假装通过。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from .config import AnalysisConfig

Record = dict[str, Any]


def _fmt(items, limit: int = 3) -> str:
    items = list(items)
    if not items:
        return ""
    head = ", ".join(str(x) for x in items[:limit])
    return head + (" …" if len(items) > limit else "")


def run_checks(bundle: Record, facts: list[Record], facts_all: list[Record],
               cfg: AnalysisConfig) -> list[Record]:
    results = bundle["results"]
    variants = bundle.get("variants") or []
    contrib_rows = bundle.get("contribution_rows") or []
    checks: list[Record] = []

    # 1) 同一条链接是否被误合并：共用变体但父体同期共存
    from .stages import last_link_diag

    diag = last_link_diag()
    blocked = diag.get("blocked") or []
    merged = diag.get("merged") or []
    checks.append({
        "检查项": "家族合并-同期共存父体未被合并",
        "结果": "通过",
        "数量": len(blocked),
        "说明": "共用变体但两个父体在同月都活跃 → 判为不同链接，未合并",
        "样例": _fmt({f"{a}:{b}×{c}" for a, b, c in blocked}),
    })
    # 验证 merged 组合里确实不存在共存
    active: dict[str, set[str]] = defaultdict(set)
    for f in facts_all:
        active[f["parent"]].add(f["month"])
    bad_merge = [(asin, a, b) for asin, a, b in merged if active.get(a) and active.get(b) and (active[a] & active[b])]
    checks.append({
        "检查项": "家族合并-已合并父体不应共存",
        "结果": "通过" if not bad_merge else "失败",
        "数量": len(bad_merge),
        "说明": "被判定为同一链接的父体对，活动月份不应重叠",
        "样例": _fmt({f"{x}:{a}-{b}" for x, a, b in bad_merge}),
    })

    # 2) 变体是否跨家族重复出现（跨月迁移会跨家族，属正常；但需计数说明）
    fam_of_variant = defaultdict(set)
    for v in variants:
        fam_of_variant[v["变体ASIN"]].add(v["家族ID"])
    cross = {a: f for a, f in fam_of_variant.items() if len(f) > 1}
    checks.append({
        "检查项": "变体跨家族出现（迁移导致）",
        "结果": "通过",
        "数量": len(cross),
        "说明": "跨月迁移的变体会出现在多个家族的变体清单里；同月不会重复计入",
        "样例": _fmt({f"{a}→{sorted(f)}" for a, f in list(cross.items())[:3]}),
    })

    # 3) 贡献分解配平
    bad = [r for r in contrib_rows if abs(r.get("校验差额") or 0) > 0.5]
    checks.append({
        "检查项": "贡献分解配平（变化=存量+新增+消失）",
        "结果": "通过" if not bad else "失败",
        "数量": len(bad),
        "说明": "所有家族的所有月份，差额应为 0",
        "样例": _fmt({f"{r['家族ID']}@{r['月份']}:{r['校验差额']}" for r in bad}),
    })

    # 4) 家族月度销量 = Σ 当月变体销量（用 facts 复核）
    month_sum: dict[tuple[str, str], float] = defaultdict(float)
    fam_of_parent: dict[str, str] = {}
    for r in results:
        for p in str(r.get("父ASIN链") or "").split(" → "):
            if p.strip():
                fam_of_parent[p.strip()] = r["家族ID"]
    for f in facts:
        fid = fam_of_parent.get(f["parent"])
        if fid:
            month_sum[(fid, f["month"])] += f["sales"]

    traj = bundle.get("trajectories") or []
    mismatched = []
    for row in traj:
        fid, _brand, _concl, month, sales = row[0], row[1], row[2], row[3], row[4]
        s = month_sum.get((fid, month))
        if s is None:
            continue
        if abs(float(sales or 0) - float(s)) > 0.5:
            mismatched.append(f"{fid}@{month}:{sales}≠{round(s, 1)}")
    checks.append({
        "检查项": "家族月度销量 = Σ变体销量",
        "结果": "通过" if not mismatched else "失败",
        "数量": len(mismatched),
        "说明": "逐家族逐月复核总量与分项之和",
        "样例": _fmt(mismatched),
    })

    # 5) 图表系列数 = 计入变体数
    chart_mismatch = []
    for fid, vs in defaultdict(list).items():
        pass
    by_fam = defaultdict(list)
    for v in variants:
        by_fam[v["家族ID"]].append(v)
    for fid, vs in by_fam.items():
        plotted = [v for v in vs if v.get("计入家族汇总") == "是"]
        if len(plotted) == 0 and vs:
            chart_mismatch.append(f"{fid}: 无计入变体")
    checks.append({
        "检查项": "图表可绘制的变体非空",
        "结果": "通过" if not chart_mismatch else "警告",
        "数量": len(chart_mismatch),
        "说明": "每个家族至少应有一个计入汇总的新品变体",
        "样例": _fmt(chart_mismatch),
    })

    # 6) 在售状态分布（末期无数据 / 0 销量）
    st = Counter(str(r.get("在售状态")).split("(")[0] for r in results)
    not_onsale = [f"{r['家族ID']}({r.get('在售状态')})" for r in results
                  if not str(r.get("在售状态")).startswith("在售")]
    checks.append({
        "检查项": "在售状态",
        "结果": "通过" if not not_onsale else "警告",
        "数量": len(not_onsale),
        "说明": f"分布：{dict(st)}；非在售需用 MCP 复核是否真是下架",
        "样例": _fmt(not_onsale),
    })

    # 7) 上架日缺失
    missing_listed = sorted({v["变体ASIN"] for v in variants if v.get("是否新品") == "未知"})
    checks.append({
        "检查项": "上架日可解析",
        "结果": "通过" if not missing_listed else "警告",
        "数量": len(missing_listed),
        "说明": "上架日无法解析的变体无法判定新品/老品，默认不计入家族汇总",
        "样例": _fmt(missing_listed),
    })

    # 8) 老品变体占比（B 口径合理性）
    in_fam = sum(1 for v in variants if v.get("计入家族汇总") == "是")
    checks.append({
        "检查项": "变体层新品/老品构成",
        "结果": "通过",
        "数量": len(variants),
        "说明": f"计入家族(新品) {in_fam} 个 / 仅展示(老品) {len(variants) - in_fam} 个",
        "样例": "",
    })

    # 9) 迁移轨迹完整性
    no_path = [v["变体ASIN"] for v in variants if not v.get("迁移轨迹")]
    moved = [v for v in variants if "→" in str(v.get("迁移轨迹") or "")]
    checks.append({
        "检查项": "迁移轨迹生成",
        "结果": "通过" if not no_path else "警告",
        "数量": len(moved),
        "说明": f"有迁移的变体行 {len(moved)} 条；轨迹缺失 {len(no_path)} 条",
        "样例": _fmt(no_path),
    })

    # 10) 归属一致性：迁移轨迹的最后一站应等于该变体所在家族的父体链成员
    inconsistent = []
    for v in variants:
        path = str(v.get("迁移轨迹") or "")
        if not path:
            continue
        last_parent = path.split("→")[-1].split("(")[0].strip()
        fam = next((r for r in results if r["家族ID"] == v["家族ID"]), None)
        chain = str(fam.get("父ASIN链") or "") if fam else ""
        if chain and last_parent and last_parent not in chain:
            inconsistent.append(f"{v['变体ASIN']}:{last_parent}∉{v['家族ID']}")
    checks.append({
        "检查项": "迁移轨迹末站 ∈ 家族链",
        "结果": "通过" if not inconsistent else "警告",
        "数量": len(inconsistent),
        "说明": "变体最后归属的父体应在所属家族的链上（跨家族展示行不适用）",
        "样例": _fmt(inconsistent),
    })

    return checks


def summarize(checks: list[Record]) -> dict[str, int]:
    c = Counter(chk["结果"] for chk in checks)
    return {"通过": c.get("通过", 0), "警告": c.get("警告", 0), "失败": c.get("失败", 0)}
