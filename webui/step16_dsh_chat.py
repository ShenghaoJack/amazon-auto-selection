"""Step 16 Attribute Set conversational assistant powered by DeepSeek Harness CLI (`dsh`)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from tools.attr_stability.spec_io import spec_lock, write_json_atomic
from tools.attr_stability.step18_workspace import read_json, stamp
from webui.step18_dsh_chat import extract_json_object, find_dsh_executable, invoke_dsh

_STEP16_DSH_CHAT_FILENAME = "dsh_chat.json"
_MAX_CHAT_HISTORY = 40
_VALID_OPS = frozenset({"merge", "dedupe_hint", "split", "add", "delete"})
_VALID_DIMS = ("核心功能", "技术方案", "材料材质", "结构与规格")


def _chat_path(cat_root: Path) -> Path:
    return Path(cat_root) / "16_产品属性标注" / _STEP16_DSH_CHAT_FILENAME


def _dsh_available(config_values: dict | None = None) -> bool:
    try:
        find_dsh_executable(config_values)
        return True
    except ValueError:
        return False


def _read_chat_state(cat_root: Path) -> dict[str, Any]:
    path = _chat_path(cat_root)
    data = read_json(path) if path.is_file() else None
    if not isinstance(data, dict):
        return {"session_id": "", "messages": [], "updated_at": ""}
    msgs = data.get("messages")
    return {
        "session_id": str(data.get("session_id") or ""),
        "messages": msgs if isinstance(msgs, list) else [],
        "updated_at": str(data.get("updated_at") or ""),
    }


def _save_chat_state(cat_root: Path, state: dict[str, Any]) -> dict[str, Any]:
    path = _chat_path(cat_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    trimmed = {
        "session_id": str(state.get("session_id") or ""),
        "messages": list(state.get("messages") or [])[-_MAX_CHAT_HISTORY:],
        "updated_at": stamp(),
    }
    with spec_lock(path.parent):
        write_json_atomic(path, trimmed)
    return trimmed


def load_step16_dsh_chat(cat_root: Path, config_values: dict | None = None) -> dict[str, Any]:
    """Load persisted Step 16 DSH chat history and CLI availability."""
    state = _read_chat_state(cat_root)
    return {
        "ok": True,
        "dsh_available": _dsh_available(config_values),
        "session_id": state["session_id"],
        "messages": state["messages"],
        "updated_at": state["updated_at"],
    }


def reset_step16_dsh_chat(cat_root: Path, config_values: dict | None = None) -> dict[str, Any]:
    """Reset Step 16 DSH chat session and history."""
    saved = _save_chat_state(cat_root, {"session_id": "", "messages": []})
    return {
        "ok": True,
        "dsh_available": _dsh_available(config_values),
        "session_id": saved["session_id"],
        "messages": saved["messages"],
        "updated_at": saved["updated_at"],
    }


def _normalize_operations(raw_ops: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_ops, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_ops:
        if not isinstance(item, dict):
            continue
        op = str(item.get("op") or "").strip().lower()
        if op not in _VALID_OPS:
            continue
        sources = [str(x).strip() for x in (item.get("sources") or []) if str(x).strip()]
        targets_raw = item.get("targets") or []
        targets: list[dict[str, str]] = []
        if isinstance(targets_raw, list):
            for t in targets_raw:
                if not isinstance(t, dict):
                    continue
                t_name = str(t.get("name") or "").strip()
                if not t_name:
                    continue
                t_dim = str(t.get("dim") or "").strip()
                if t_dim not in _VALID_DIMS:
                    t_dim = "核心功能"
                t_hint = str(t.get("hint") or "").strip()
                targets.append({"name": t_name, "dim": t_dim, "hint": t_hint})
        if op in ("merge", "split") and (not sources or not targets):
            continue
        if op == "dedupe_hint" and not targets:
            continue
        if op == "add" and not targets:
            continue
        if op == "delete" and not sources:
            continue
        out.append({
            "op": op,
            "title": str(item.get("title") or "").strip() or op,
            "reason": str(item.get("reason") or "").strip(),
            "sources": sources,
            "targets": targets,
        })
    return out


def _load_step16_disk_context(cat_root: Path) -> dict[str, Any]:
    """Load Step 16 review & hint_schema acceptance artifacts from disk (best-effort)."""
    s16_dir = Path(cat_root) / "16_产品属性标注"
    review = read_json(s16_dir / "属性合并与删除审查.json") if (s16_dir / "属性合并与删除审查.json").is_file() else None
    acc = read_json(s16_dir / "hint_schema验收报告.json") if (s16_dir / "hint_schema验收报告.json").is_file() else None
    return {
        "review": review if isinstance(review, dict) else {},
        "acceptance_summary": acc.get("summary") if isinstance(acc, dict) and isinstance(acc.get("summary"), dict) else {},
    }


def _build_step16_prompt(
    cat: str,
    message: str,
    attributes: list[dict[str, Any]],
    high_price_candidates: list[dict[str, Any]] | None = None,
    *,
    excluded_attrs: list[Any] | None = None,
    review: dict[str, Any] | None = None,
    acceptance_summary: dict[str, Any] | None = None,
) -> str:
    attr_lines = []
    for i, a in enumerate(attributes or [], 1):
        name = str(a.get("name") or "").strip()
        if not name:
            continue
        dim = str(a.get("dim") or "待归类").strip()
        hint = str(a.get("hint") or "").strip()
        tag = "新增" if a.get("is_new") is True else "老属性"
        attr_lines.append(f"{i}. [{dim}][{tag}] {name} | hint: {hint}")
    attr_block = "\n".join(attr_lines) if attr_lines else "（当前属性表为空）"

    extra_blocks: list[str] = []

    # 1) 高价差异化补漏候选（含最接近现有属性与原文 ASIN/quote 证据）
    hp_lines = []
    for c in (high_price_candidates or [])[:25]:
        if not isinstance(c, dict):
            continue
        cname = str(c.get("name") or "").strip()
        if not cname:
            continue
        cdim = str(c.get("dim") or "").strip()
        chint = str(c.get("hint") or "").strip()
        closest = str(c.get("closest_existing") or "").strip()
        gap = str(c.get("gap_reason") or "").strip()
        meta = [f"建议hint: {chint}" if chint else ""]
        if closest:
            meta.append(f"最接近现有属性: {closest}")
        if gap:
            meta.append(f"差异: {gap[:80]}")
        line = f"- [{cdim}] {cname}" + (" | " + "；".join(x for x in meta if x) if any(meta) else "")
        evs = [e for e in (c.get("evidence") or []) if isinstance(e, dict)][:2]
        if evs:
            ev_txt = " / ".join(
                f"{e.get('asin', '')}" + (f"({e.get('price')})" if e.get("price") else "") + f": {str(e.get('quote') or '')[:90]}"
                for e in evs
            )
            line += f"\n  原文证据: {ev_txt}"
        hp_lines.append(line)
    if hp_lines:
        extra_blocks.append("当前高价差异化补漏候选（未正式入表，含原文证据）：\n" + "\n".join(hp_lines))

    # 2) 已排除属性（不要清单）
    ex_names: list[str] = []
    for item in (excluded_attrs or [])[:60]:
        if isinstance(item, dict):
            nm = str(item.get("属性") or item.get("name") or "").strip()
        else:
            nm = str(item or "").strip()
        if nm and nm not in ex_names:
            ex_names.append(nm)
    if ex_names:
        extra_blocks.append("已排除属性（不要清单，除非用户明确要求，请勿建议加回）：\n" + "、".join(ex_names))

    # 3) 属性审查结论（待人工复核合并建议 + 属性定义待核问题）
    rev = review if isinstance(review, dict) else {}
    rev_lines: list[str] = []
    for m in (rev.get("待人工复核合并建议") or [])[:25]:
        if not isinstance(m, dict):
            continue
        tgt = str(m.get("规范名") or m.get("keep") or "").strip()
        raw_in = m.get("建议并入") or m.get("drop") or m.get("并入") or ""
        merged = "、".join(str(x) for x in raw_in) if isinstance(raw_in, list) else str(raw_in)
        rsn = str(m.get("理由") or m.get("reason") or m.get("依据") or "").strip()
        if tgt or merged:
            rev_lines.append(f"- [合并建议] {tgt} ↔ {merged}" + (f"（{rsn[:100]}）" if rsn else ""))
    for d in (rev.get("定义问题") or [])[:20]:
        if not isinstance(d, dict):
            continue
        aname = str(d.get("属性") or "").strip()
        probs = "；".join(str(x.get("原因") or "") for x in (d.get("问题") or []) if isinstance(x, dict) and x.get("原因"))
        if aname:
            rev_lines.append(f"- [定义待核] {aname}：{probs[:120]}")
    if rev_lines:
        extra_blocks.append("系统已有属性审查提示（供参考）：\n" + "\n".join(rev_lines))

    # 4) hint_schema 契约验收异常
    acc = acceptance_summary if isinstance(acceptance_summary, dict) else {}
    if acc:
        acc_parts = [
            f"阻断 {acc.get('blocking_total', 0)} 项",
            f"rules差异 {acc.get('rules_diff_count', 0)} 项",
        ]
        r_attrs = [str(x) for x in (acc.get("range_review_needed_attrs") or []) if str(x).strip()]
        z_attrs = [str(x) for x in (acc.get("zero_candidate_number_attrs") or []) if str(x).strip()]
        if r_attrs:
            acc_parts.append("区间口径待核：" + "、".join(r_attrs[:15]))
        if z_attrs:
            acc_parts.append("零覆盖数值属性：" + "、".join(z_attrs[:15]))
        if acc.get("invalid_cross_check_count"):
            acc_parts.append(f"悬空跨属性规则 {acc['invalid_cross_check_count']} 条")
        extra_blocks.append("hint_schema 契约验收摘要：\n- " + "\n- ".join(acc_parts))

    extra_text = ("\n\n" + "\n\n".join(extra_blocks)) if extra_blocks else ""

    return (
        f"你是亚马逊选品流水线「步骤16 属性集提取与确认」的专业属性架构助手。当前类目：{cat or '未命名类目'}。\n"
        "请基于下方当前属性表及已有审查/验收/高价候选/不要清单上下文，严格按用户意图输出**严格 JSON**（不要输出 JSON 以外的多余文字）。\n\n"
        f"当前属性表（共 {len(attr_lines)} 个）：\n{attr_block}{extra_text}\n\n"
        f"用户要求：\n{message.strip()}\n\n"
        "输出规范（必须返回一个合法 JSON 对象）：\n"
        "{\n"
        '  "mode": "advise | apply",\n'
        '  "reply": "简洁清晰的中文业务分析与操作说明（可用换行分点）",\n'
        '  "operations": [\n'
        "    {\n"
        '      "op": "merge | dedupe_hint | split | add | delete",\n'
        '      "title": "简短标题，如：拆分「出水模式」为「出水模式」与「出水口形态」",\n'
        '      "reason": "简明理由（重叠点/取值重复点/维度混杂点）",\n'
        '      "sources": ["涉及的原属性名1", "原属性名2"],\n'
        '      "targets": [\n'
        '        {"name": "目标属性名", "dim": "核心功能|技术方案|材料材质|结构与规格", "hint": "完整可直接入表的规范 hint"}\n'
        "      ]\n"
        "    }\n"
        "  ]\n"
        "}\n\n"
        "重要约束（两阶段原则：先建议，确认后再改表）：\n"
        "1. `mode` 判定规则：\n"
        "   - 默认使用 `\"advise\"`：当用户在询问、诊断、排查重复/合并/拆分思路、征求意见时，必须设为 `\"advise\"`。此时在 `reply` 和 `operations` 中给出清晰的建议方案供人工审阅，前端**不会**改动属性表；并在 `reply` 结尾提示用户「如需执行（或只执行其中某几项），请直接回复确认」。\n"
        "   - 仅当用户明确下达修改/执行指令（如「按上面改」「执行全部/第1、2项」「把 A 和 B 合并」「把出水模式拆成……」「帮我直接修改/去重」）时，才设为 `\"apply\"`，前端将直接把 `operations` 写入属性表。\n"
        "2. `dim` 必须是四选一：核心功能、技术方案、材料材质、结构与规格。\n"
        "3. `hint` 必须规范完整，便于后续步骤16契约推导与步骤17/18标准化：\n"
        "   - 多选：形态：多选（闭集或开放，、分隔：选项1/选项2/...；缺失填未明确）。附边界排除说明。\n"
        "   - 单选：形态：单选（闭集或开放：选项1/选项2/...；缺失填未明确）。\n"
        "   - 数值：形态：数值；单一单位：<单位>（或纯数字）；缺失填未明确。\n"
        "   - 布尔：形态：布尔；取值：是 / 否 / 未明确；明确判定条件。\n"
        "4. `op` 语义：\n"
        "   - `merge`：把 `sources` 中多个重复/近义属性合并为 `targets` 中的 1 个规范属性并生成合并后的完整 hint；\n"
        "   - `dedupe_hint`：保留属性名，对 `sources`/`targets` 对应属性的 hint 取值去重、移除跨属性重复选项并补清边界；\n"
        "   - `split`：把 `sources` 中 1 个维度混杂的属性拆成 `targets` 中的多个独立属性，每个都要给出独立完整的 name/dim/hint；\n"
        "   - `add`：新增属性；`delete`：删除冗余属性。\n"
    )


def _mark_step16_adopted(messages: list[dict[str, Any]], marks: list[Any], ts: str) -> list[dict[str, Any]]:
    """Persist adopted flags (and edited targets) on previously returned suggestion operations."""
    marks_by_key: dict[tuple[int, int], dict[str, Any]] = {}
    for mk in marks or []:
        if not isinstance(mk, dict):
            continue
        try:
            ti = int(mk.get("turn"))
            oi = int(mk.get("op"))
        except (TypeError, ValueError):
            continue
        marks_by_key[(ti, oi)] = mk
    if not marks_by_key:
        return [dict(m) if isinstance(m, dict) else m for m in messages]
    out: list[dict[str, Any]] = []
    for ti, m in enumerate(messages):
        if not isinstance(m, dict):
            out.append(m)
            continue
        mm = dict(m)
        ops = mm.get("operations")
        if m.get("role") == "assistant" and isinstance(ops, list):
            new_ops = []
            changed = False
            for oi, op in enumerate(ops):
                mk = marks_by_key.get((ti, oi))
                if mk is None or not isinstance(op, dict):
                    new_ops.append(op)
                    continue
                opn = dict(op)
                opn["adopted"] = True
                opn["adopted_at"] = ts
                raw_targets = mk.get("targets")
                if isinstance(raw_targets, list):
                    targets = []
                    for t in raw_targets:
                        if not isinstance(t, dict):
                            continue
                        name = str(t.get("name") or "").strip()
                        if not name:
                            continue
                        targets.append({
                            "name": name,
                            "dim": str(t.get("dim") or "核心功能").strip() or "核心功能",
                            "hint": str(t.get("hint") or "").strip(),
                        })
                    if targets:
                        opn["targets"] = targets
                new_ops.append(opn)
                changed = True
            if changed:
                mm["operations"] = new_ops
        out.append(mm)
    return out


def run_step16_dsh_chat(
    cat_root: Path,
    cat: str,
    message: str,
    attributes: list[dict[str, Any]],
    *,
    high_price_candidates: list[dict[str, Any]] | None = None,
    excluded_attrs: list[Any] | None = None,
    adopted_marks: list[Any] | None = None,
    config_values: dict | None = None,
    invoker: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Send a turn to DeepSeek Harness CLI for Step 16 attribute merge/dedupe/split."""
    msg = str(message or "").strip()
    if not msg:
        raise ValueError("请输入给 DeepSeek CLI 的指令或问题")

    state = _read_chat_state(cat_root)
    disk_ctx = _load_step16_disk_context(cat_root)
    prompt = _build_step16_prompt(
        cat,
        msg,
        attributes,
        high_price_candidates,
        excluded_attrs=excluded_attrs,
        review=disk_ctx["review"],
        acceptance_summary=disk_ctx["acceptance_summary"],
    )
    call_dsh = invoker or invoke_dsh
    raw_res = call_dsh(
        prompt,
        session_id=state["session_id"] or None,
        cwd=cat_root,
        config_values=config_values,
    )
    new_sid = str(raw_res.get("session_id") or state["session_id"] or "")
    raw_text = str(raw_res.get("text") or "").strip()
    parsed = extract_json_object(raw_text)
    if parsed and isinstance(parsed, dict):
        raw_mode = str(parsed.get("mode") or "").strip().lower()
        mode = "apply" if raw_mode == "apply" else "advise"
        reply_text = str(parsed.get("reply") or "").strip() or raw_text
        operations = _normalize_operations(parsed.get("operations"))
    else:
        mode = "advise"
        reply_text = raw_text or "DeepSeek CLI 未返回有效内容，请重试。"
        operations = []

    ts = stamp()
    user_turn = {"role": "user", "text": msg, "created_at": ts}
    asst_turn = {
        "role": "assistant",
        "mode": mode,
        "text": reply_text,
        "operations": operations,
        "usage": raw_res.get("usage") or {},
        "created_at": ts,
    }
    messages = list(state["messages"])
    if mode == "apply" and isinstance(adopted_marks, list) and adopted_marks:
        messages = _mark_step16_adopted(messages, adopted_marks, ts)
    messages = messages + [user_turn, asst_turn]
    saved = _save_chat_state(cat_root, {"session_id": new_sid, "messages": messages})
    return {
        "ok": True,
        "dsh_available": True,
        "session_id": saved["session_id"],
        "turn": asst_turn,
        "messages": saved["messages"],
        "updated_at": saved["updated_at"],
    }
