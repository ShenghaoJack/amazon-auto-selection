# -*- coding: utf-8 -*-
"""S7 大模型复核（预留入口）。

设计原则
--------
1. **默认关闭**：`llm_review_enabled=False` 时不发起任何网络请求，输出列留空。
2. **只提异议、不改结论**：复核结果写入 `AI复核 / AI意见 / AI建议` 三列，
   规则结论（`结论` 列）永远以 S1–S6 的计算为准，便于复现与审计。
3. **失败不阻塞**：LLM 不可用、超时、超额度时静默跳过，主流程照常输出。
4. **证据包可追溯**：喂给模型的只有本地已有指标（月度序列/事件/滚动指标），
   不额外引入外部数据，避免"模型编数据"。

接入方式
--------
```python
from tools.newproduct_analysis.review import review_families
annotations = review_families(results, monthly_by_family, cfg, client=None)
# client=None 时会在 cfg.llm_review_enabled 为 True 的情况下尝试自动创建
```
"""
from __future__ import annotations

from typing import Any, Callable

from .config import AnalysisConfig

Record = dict[str, Any]

REVIEW_COLUMNS = ("AI复核", "AI意见", "AI建议")

PROMPT_TEMPLATE = """你是亚马逊选品分析师。下面给出若干"新品家族"的月度数据与一个规则引擎给出的结论。
请逐条判断规则结论是否合理，并给出你的意见。

判定背景（规则口径）：
- roll3 = 最近 3 个月销量均值；回撤 = 1 - 末期roll3/峰值roll3
- 显著衰退 = 回撤≥40% 且 连续下降≥2 期；回落走弱 = 回撤 20%~40% 且 连续下降≥2 期
- 稳定成长 = 末期roll3 ≥ 首期×1.2 且 回撤≤10%

数据：
{payload}

只输出 JSON 数组，每个元素形如：
{{"family_id": "...", "agree": true/false, "confident": true/false,
  "reason": "50 字以内的中文理由", "suggest": "如果你认为结论不对，给出建议结论；否则为空字符串"}}
"""


def build_evidence(result: Record, monthly: Record[str, Record] | None) -> Record:
    """把一个家族的指标压成给模型看的证据包（只含本地已有数据）。"""
    months = sorted(monthly) if monthly else []
    series = [{"month": m, "sales": monthly[m].get("sales"), "n": monthly[m].get("n"),
               "bsr": monthly[m].get("bsr"), "reviews": monthly[m].get("reviews"),
               "rating": monthly[m].get("rating")} for m in months]
    return {
        "family_id": result.get("家族ID"),
        "brand": result.get("品牌"),
        "chain_len": result.get("父ASIN个数"),
        "series": series,
        "events": result.get("事件明细"),
        "metrics": {
            "roll3_first": result.get("roll3首期"),
            "roll3_peak": result.get("roll3峰值"),
            "roll3_last": result.get("末期roll3"),
            "drawdown": result.get("回撤幅度"),
            "streak_down": result.get("连续下降期数"),
            "tier": result.get("规模档位"),
            "merge_share": result.get("增长中合并占比"),
            "onsale": result.get("在售状态"),
            "has_old_parent": result.get("含老品父体"),
        },
        "rule_verdict": result.get("结论"),
        "rule_diagnosis": result.get("问题类型"),
    }


def _default_client(cfg: AnalysisConfig):
    """按需创建 LLM 客户端；失败返回 None（不抛异常）。"""
    try:  # 延迟导入，未配置 LLM 时不增加依赖
        from core.config import Config  # type: ignore
        from core.llm import LLMClient  # type: ignore

        base = Config.load_default() if hasattr(Config, "load_default") else Config()  # type: ignore
        return LLMClient(base)
    except Exception:  # noqa: BLE001
        return None


def review_families(
    results: list[Record],
    monthly_by_family: dict[str, Record[str, Record]] | None = None,
    cfg: AnalysisConfig | None = None,
    client: Any | None = None,
    ask: Callable[[str], Record | None] | None = None,
) -> dict[str, Record]:
    """对大模型复核入口。

    返回 {family_id: {"AI复核": 同意/分歧/无法判断, "AI意见": str, "AI建议": str}}；
    未启用 / 无客户端 / 调用失败时返回空 dict。
    """
    cfg = cfg or AnalysisConfig()
    if not cfg.llm_review_enabled:
        return {}

    targets = [r for r in results if r.get("结论") in cfg.llm_review_labels]
    if not targets:
        return {}

    client = client or _default_client(cfg)
    if client is None and ask is None:
        return {}

    annotations: dict[str, Record] = {}
    batch = max(1, cfg.llm_review_batch)
    for start in range(0, len(targets), batch):
        chunk = targets[start:start + batch]
        payload = "\n".join(
            str(build_evidence(r, (monthly_by_family or {}).get(r.get("家族ID")))) for r in chunk
        )
        prompt = PROMPT_TEMPLATE.format(payload=payload)
        try:
            if ask is not None:
                parsed = ask(prompt)
            elif hasattr(client, "chat_json"):
                parsed = client.chat_json(prompt)
            else:  # 兜底：普通 chat + 解析
                from core.llm import extract_json  # type: ignore

                parsed = extract_json(client.chat(prompt))
        except Exception:  # noqa: BLE001 —— 复核失败不影响主流程
            continue

        items = parsed if isinstance(parsed, list) else (parsed or {}).get("items") or []
        for item in items:
            fid = str((item or {}).get("family_id") or "").strip()
            if not fid:
                continue
            agree = (item or {}).get("agree")
            annotations[fid] = {
                "AI复核": "同意" if agree is True else ("分歧" if agree is False else "无法判断"),
                "AI意见": str((item or {}).get("reason") or "")[:200],
                "AI建议": str((item or {}).get("suggest") or "")[:100],
            }
    return annotations


def annotate(results: list[Record], annotations: dict[str, Record]) -> None:
    """把复核结果写回结果行（原地修改）；未复核的行留空字符串。"""
    for r in results:
        ann = annotations.get(str(r.get("家族ID")))
        r["AI复核"] = (ann or {}).get("AI复核", "")
        r["AI意见"] = (ann or {}).get("AI意见", "")
        r["AI建议"] = (ann or {}).get("AI建议", "")
