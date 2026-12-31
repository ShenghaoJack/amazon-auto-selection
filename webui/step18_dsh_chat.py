"""Step 18 Excel-like grid payload + DeepSeek Harness CLI (`dsh`) conversational standardization."""
from __future__ import annotations

import copy
import json
import os
import re
import signal
import shutil
import subprocess
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from tools.attr_stability.feature_groups import annotation_hint
from tools.attr_stability.hint_schema import validate_value
from tools.attr_stability.rule_pipeline import rule_configs
from tools.attr_stability.spec_io import spec_lock, write_json_atomic
from tools.attr_stability.std_rules import ST_SPLIT, ST_UNIT, apply_rule
from tools.attr_stability.step18_evidence import load_step17_rounds, round_summary
from tools.attr_stability.step18_workspace import Workspace, mapping_allowed, read_json, stamp, value as cell_value
from tools.attr_stability.unknowns import filter_unknown_words, illegal_reason, is_unknown, resolve_unknowns

_MARKET_DOMAINS = {
    "US": "www.amazon.com",
    "UK": "www.amazon.co.uk",
    "DE": "www.amazon.de",
    "JP": "www.amazon.co.jp",
    "CA": "www.amazon.ca",
    "FR": "www.amazon.fr",
    "IT": "www.amazon.it",
    "ES": "www.amazon.es",
    "AU": "www.amazon.com.au",
    "MX": "www.amazon.com.mx",
}

_DSH_CHAT_FILENAME = "dsh_chat.json"
_DSH_EVIDENCE_FILENAME = "dsh_context_evidence.json"
_MAX_CHAT_HISTORY = 40
_MAX_INLINE_EVIDENCE_ROWS = 20
DEFAULT_DSH_CLI_TIMEOUT = 600.0
_DSH_CLI_TIMEOUT_MIN = 30.0
_DSH_CLI_TIMEOUT_MAX = 3600.0

_TEXT_INPUT_KEYS = (
    "标题",
    "商品标题",
    "五点描述",
    "详细参数",
    "亮点",
    "品牌",
    "类目路径",
    "商品尺寸",
    "商品重量",
)


def infer_market(cat: str = "", config_values: dict | None = None) -> str:
    """Infer marketplace code (US/UK/DE/...) from config or category name."""
    cfg = config_values or {}
    for key in ("MARKET", "SITE", "AMAZON_MARKET"):
        raw = str(cfg.get(key) or "").strip().upper()
        if raw in _MARKET_DOMAINS:
            return raw
        for code, domain in _MARKET_DOMAINS.items():
            if raw and (raw == domain.upper() or raw.endswith("." + code)):
                return code
    m = re.search(r"-([A-Z]{2})(?:-|$)", str(cat or "").upper())
    if m and m.group(1) in _MARKET_DOMAINS:
        return m.group(1)
    return "US"


def asin_url(asin: str, market: str = "US") -> str:
    clean = str(asin or "").strip()
    if not clean:
        return ""
    domain = _MARKET_DOMAINS.get(str(market or "US").upper(), "www.amazon.com")
    return f"https://{domain}/dp/{clean}"


def _extract_asin(row_input: dict) -> str:
    for key in ("变体ASIN", "ASIN", "asin", "子ASIN"):
        val = str(row_input.get(key) or "").strip()
        if val:
            return val
    return ""


def _extract_parent_asin(row_input: dict) -> str:
    for key in ("父ASIN", "parent_asin", "Parent ASIN", "PARENT_ASIN"):
        val = str(row_input.get(key) or "").strip()
        if val:
            return val
    return ""


def find_dsh_executable(config_values: dict | None = None) -> str:
    """Locate DeepSeek Harness CLI (`dsh` / `dsh.cmd`)."""
    candidates: list[str] = []
    if config_values and config_values.get("DSH_CLI_PATH"):
        candidates.append(str(config_values["DSH_CLI_PATH"]).strip())
    if os.environ.get("DSH_CLI_PATH"):
        candidates.append(str(os.environ["DSH_CLI_PATH"]).strip())
    for name in ("dsh", "dsh.cmd", "dsh.exe"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    local_app = os.environ.get("LOCALAPPDATA") or ""
    if local_app:
        candidates.append(str(Path(local_app) / "Programs" / "DeepSeek-Harness-CLI" / "dsh.cmd"))
    home = Path.home()
    candidates.append(str(home / "AppData" / "Local" / "Programs" / "DeepSeek-Harness-CLI" / "dsh.cmd"))

    for cand in candidates:
        if cand and Path(cand).is_file():
            return cand
    raise ValueError(
        "未找到 DeepSeek Harness CLI（dsh.cmd）。请确认已安装 DeepSeek-Harness-CLI，或在配置中设置 DSH_CLI_PATH。"
    )


def parse_dsh_ndjson(stdout_text: str) -> dict[str, Any]:
    """Parse newline-delimited JSON output from `dsh --profile headless --json`."""
    session_id = ""
    final_text = ""
    text_chunks: list[str] = []
    usage: dict[str, int] = {}
    errors: list[str] = []
    events: list[dict[str, Any]] = []

    for raw_line in (stdout_text or "").splitlines():
        line = raw_line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        events.append(obj)
        etype = obj.get("type")
        if etype == "session" and obj.get("sessionId"):
            session_id = str(obj["sessionId"])
        elif etype == "text" and isinstance(obj.get("text"), str):
            text_chunks.append(obj["text"])
        elif etype == "status" and obj.get("phase") == "step_end" and isinstance(obj.get("usage"), dict):
            for k, v in obj["usage"].items():
                if isinstance(v, int):
                    usage[k] = usage.get(k, 0) + v
        elif etype == "error":
            errors.append(str(obj.get("message") or obj.get("error") or obj))
        elif etype == "final":
            if obj.get("sessionId"):
                session_id = str(obj["sessionId"])
            if isinstance(obj.get("text"), str):
                final_text = obj["text"]
            reason = obj.get("reason")
            if isinstance(reason, dict) and reason.get("kind") not in (None, "completed"):
                errors.append(f"dsh 结束状态异常：{reason}")

    text = final_text if final_text else "".join(text_chunks)
    return {
        "session_id": session_id,
        "text": text.strip(),
        "usage": usage,
        "errors": errors,
        "event_count": len(events),
    }


def extract_json_object(text: str) -> dict[str, Any] | None:
    """Extract a JSON object from raw text or fenced markdown."""
    s = str(text or "").strip()
    if not s:
        return None
    try:
        parsed = json.loads(s)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    for match in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", s, re.S | re.I):
        try:
            parsed = json.loads(match.group(1))
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(s[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
        # LLM 偶尔在字符串正文里直接写中文双引号对（例如 ③"猫32天、狗11天"保留）
        # 导致严格 JSON 少转义。json_repair 只在严格解析全部失败后兜底，
        # 不会影响正常 JSON；已用 58KB 的 Automatic 建议实测可恢复 46 条建议。
        try:
            from json_repair import loads as repair_loads
            repaired = repair_loads(s[start : end + 1])
            if isinstance(repaired, dict):
                return repaired
        except Exception:
            pass
    return None


def _resolve_dsh_timeout(
    timeout: float | None = None,
    config_values: dict | None = None,
) -> float:
    """Resolve DeepSeek CLI timeout (default 600s; config/env DSH_CLI_TIMEOUT; clamped 30~3600s)."""
    raw: Any = timeout
    if raw is None and isinstance(config_values, dict):
        raw = config_values.get("DSH_CLI_TIMEOUT")
    if raw is None or str(raw).strip() == "":
        raw = os.environ.get("DSH_CLI_TIMEOUT")
    if raw is None or str(raw).strip() == "":
        raw = DEFAULT_DSH_CLI_TIMEOUT
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = DEFAULT_DSH_CLI_TIMEOUT
    if value <= 0:
        value = DEFAULT_DSH_CLI_TIMEOUT
    return max(_DSH_CLI_TIMEOUT_MIN, min(_DSH_CLI_TIMEOUT_MAX, value))


def _kill_process_tree(proc: Any) -> None:
    """Best-effort kill of the CLI wrapper and all child processes (Windows .cmd -> node)."""
    if proc is None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def invoke_dsh(
    prompt: str,
    *,
    session_id: str | None = None,
    cwd: str | Path | None = None,
    timeout: float | None = None,
    config_values: dict | None = None,
) -> dict[str, Any]:
    """Run DeepSeek Harness CLI in headless JSON mode and return parsed result."""
    exe = find_dsh_executable(config_values)
    eff_timeout = _resolve_dsh_timeout(timeout, config_values)
    cmd = [exe, "--profile", "headless", "--json", "--approval-policy", "never"]
    if session_id:
        cmd.extend(["--session-id", str(session_id)])
    cmd.append("-")

    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "cwd": str(cwd) if cwd else None,
        "shell": False,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True
    proc = subprocess.Popen(
        cmd,
        **popen_kwargs,
    )
    try:
        stdout, stderr = proc.communicate(input=prompt, timeout=eff_timeout)
    except subprocess.TimeoutExpired as exc:
        partial = exc.output or exc.stdout or ""
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", "replace")
        _kill_process_tree(proc)
        try:
            tail_out, tail_err = proc.communicate(timeout=5)
        except Exception:
            tail_out, tail_err = "", ""
        tail = str(tail_err or tail_out or partial or "").strip()[-400:]
        msg = (
            f"DeepSeek CLI 执行超时（{eff_timeout:g}秒），已终止本次调用进程。"
            "可重试；若旧会话连续超时，请点「新建会话」后再试；"
            "也可通过 DSH_CLI_TIMEOUT 调大超时时间。"
        )
        if tail:
            msg += f" 输出尾部：{tail}"
        raise RuntimeError(msg) from None
    parsed = parse_dsh_ndjson(stdout or "")
    if proc.returncode != 0 and not parsed["text"]:
        err_detail = (stderr or stdout or "").strip()[-600:]
        raise RuntimeError(f"DeepSeek Harness CLI 执行失败（exit={proc.returncode}）：{err_detail}")
    if parsed["errors"] and not parsed["text"]:
        raise RuntimeError("；".join(parsed["errors"]))
    return parsed


def _unique_value_counts(rows: list[dict], attr_name: str) -> list[dict[str, Any]]:
    counter: Counter[str] = Counter()
    for row in rows:
        raw = cell_value((row.get("attributes") or {}).get(attr_name, {}).get("value")).strip()
        counter[raw] += 1
    items = [{"value": val, "count": cnt} for val, cnt in counter.items()]
    items.sort(key=lambda x: (-x["count"], x["value"] == "", x["value"]))
    return items


_ATOM_SPLIT_RE = re.compile(r"[、；;,]+")
_SIZE_LXWXH_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(?:[xX×*]|by)\s*(\d+(?:\.\d+)?)\s*(?:[xX×*]|by)\s*(\d+(?:\.\d+)?)\s*"
    r"(inches|inch|in\.?|cm|mm|ft|m)?\s*$",
    re.I,
)
_FEED_DURATION_NOISE_RE = re.compile(r"(?:单猫|猫\d+|狗\d+|粮桶|可喂|每日|杯|小型宠物|大型宠物)")


def _extract_atomic_tokens(unique_values: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Split composite multi-value strings into atomic tokens with row-weighted counts."""
    counter: Counter[str] = Counter()
    multi_entries = 0
    for u in unique_values:
        raw = str(u.get("value") or "").strip()
        cnt = int(u.get("count") or 0)
        if not raw or raw in ("未明确", "无", "不适用"):
            continue
        parts = [p.strip() for p in _ATOM_SPLIT_RE.split(raw) if p.strip()]
        if len(parts) > 1:
            multi_entries += 1
        for p in parts:
            counter[p] += cnt
    if multi_entries == 0:
        return []
    items = [{"token": tok, "count": cnt} for tok, cnt in counter.items()]
    items.sort(key=lambda x: (-x["count"], x["token"]))
    return items


def _expand_atom_maps(
    unique_values: list[dict[str, Any]],
    atom_map: dict[str, str],
    *,
    join_sep: str = "、",
    canonical_order: list[str] | None = None,
) -> dict[str, str]:
    """Deterministically expand an atomic-token map into full unique-value mappings."""
    clean_atoms = {
        str(k).strip(): str(v).strip()
        for k, v in (atom_map or {}).items()
        if str(k).strip() and isinstance(v, str)
    }
    if not clean_atoms:
        return {}
    order_idx = {str(v).strip(): i for i, v in enumerate(canonical_order or [])}
    expanded: dict[str, str] = {}
    for u in unique_values:
        raw = str(u.get("value") or "").strip()
        if not raw or raw in ("未明确", "无", "不适用"):
            continue
        parts = [p.strip() for p in _ATOM_SPLIT_RE.split(raw) if p.strip()]
        if not parts:
            continue
        mapped: list[str] = []
        changed = False
        for p in parts:
            if p in clean_atoms:
                nv = clean_atoms[p]
                if nv != p:
                    changed = True
                if nv:
                    for sub in (x.strip() for x in _ATOM_SPLIT_RE.split(nv) if x.strip()):
                        if sub not in mapped:
                            mapped.append(sub)
            else:
                if p not in mapped:
                    mapped.append(p)
        if order_idx and len(mapped) > 1:
            sorted_mapped = sorted(mapped, key=lambda x: (order_idx.get(x, len(order_idx)), mapped.index(x)))
            if sorted_mapped != mapped:
                changed = True
                mapped = sorted_mapped
        new_val = join_sep.join(mapped) if mapped else "未明确"
        if changed and new_val != raw:
            expanded[raw] = new_val
    return expanded


def _deterministic_format_map(attr: dict[str, Any], unique_values: list[dict[str, Any]]) -> dict[str, str]:
    """Generate safe deterministic format/unit mappings for size or numeric attributes."""
    name = str(attr.get("name") or "")
    rule = str(attr.get("rule") or "")
    unit = str(attr.get("unit") or "").strip()
    out: dict[str, str] = {}

    if "尺寸" in name or str((attr.get("params") or {}).get("normalizer") or "") == "size_lxwxh":
        for u in unique_values:
            raw = str(u.get("value") or "").strip()
            if not raw or "缺" in raw:
                continue
            m = _SIZE_LXWXH_RE.match(raw)
            if not m:
                continue
            a, b, c, u_raw = m.groups()
            dimensions = (float(a), float(b), float(c))
            if not u_raw or min(dimensions) <= 0 or dimensions == (1, 1, 1):
                continue
            ul = u_raw.lower().rstrip(".")
            u_norm = "inches" if ul in ("inch", "inches") else ul
            norm_val = f"{a} x {b} x {c} {u_norm}"
            if norm_val != raw:
                out[raw] = norm_val
        return out

    if rule == "numeric" and unit:
        from tools.attr_stability.numeric_values import normalize_numeric
        params = dict(attr.get("params") or {})
        params.setdefault("unit", unit)
        is_fresh_time = "保鲜" in name
        for u in unique_values:
            raw = str(u.get("value") or "").strip()
            if not raw:
                continue
            # 跳过多值列表、千分位逗号、空格拆数字、带分数、上标数字
            if re.search(r"[,，、]|\d[\s\u200b]+\d", raw):
                continue
            if re.search(r"\d\s*[/⁄∕／]\s*\d|\d[⁰¹²³⁴⁵⁶⁷⁸⁹]|[¼½¾⅐-⅞]", raw):
                continue
            if is_fresh_time and _FEED_DURATION_NOISE_RE.search(raw):
                continue
            # 末尾带说明性括号（如 90分钟（3个2.5英寸冰球））仅当括号前主体能按目标量纲直接解析时才剥离；
            # 避免把跨量纲值（如 3英寸（2000ml））误当容量。
            candidate_raw = raw
            if re.search(r"[()（）]", raw):
                lead_only = re.sub(r"\s*[（(][^()（）]*[）)]\s*$", "", raw).strip()
                if not lead_only or lead_only == raw:
                    continue
                candidate_raw = lead_only
            # A tilde can also mark a rough equivalent. Never take the suffix
            # alone when both endpoints cannot be converted as a range.
            val, st = normalize_numeric(candidate_raw.replace("~", "-").replace("～", "-"), params)
            if st != "ok" or val == raw or normalize_numeric(val, params) != (val, "ok"):
                continue
            # Confirm the export rule accepts this number (including zero/range policy).
            if apply_rule({**attr, "params": params}, val, {})[1] == ST_UNIT:
                out[raw] = val
    return out


def _declared_value_map(attr: dict[str, Any], unique_values: list[dict[str, Any]]) -> dict[str, str]:
    """Only suggest exact aliases and combinations of known, declared options."""
    rule = attr.get("rule")
    if rule not in ("enum", "multi"):
        return {}
    params = attr.get("params") or {}
    unknowns = resolve_unknowns(params.get("unknown_values")) | {"待归类", "待人工"}
    allowed, _ = filter_unknown_words(params.get("values") or [], unknowns)
    if not allowed:
        return {}

    # A workspace may contain both reviewed aliases and Step 16 value_aliases.
    # Conflicts, chained renames and deletion markers need a human decision.
    aliases = params.get("aliases") or {}
    declared = params.get("value_aliases") or {}
    if not isinstance(aliases, dict) or not isinstance(declared, dict):
        return {}
    targets = {**declared, **aliases}
    destinations = {v for v in targets.values() if isinstance(v, str)}
    safe_aliases = {
        old: new for old, new in targets.items()
        if isinstance(new, str) and new in allowed and new not in targets
        and old not in destinations and old not in allowed and not is_unknown(old, unknowns) and not illegal_reason(old)
        and declared.get(old, new) == new
    }
    if rule == "enum":
        recheck = params.get("recheck") or {}
        return {item["value"]: safe_aliases[item["value"]] for item in unique_values
                if item["value"] in safe_aliases and item["value"] not in recheck
                and safe_aliases[item["value"]] not in recheck}

    join_sep = params.get("join_sep") or "+"
    if not isinstance(join_sep, str):
        return {}
    schema = {"kind": "multi_enum", "multi_enum": {
        "allowed_values": allowed, "value_aliases": safe_aliases,
        "separator": join_sep, "canonical_order": params.get("canonical_order") or allowed,
    }}
    # Avoid treating e.g. signs, slashes and decimal commas as generic separators.
    seps = params.get("split_seps") or ["、", "，", ",", ";", "；"]
    separators = [s for s in seps if isinstance(s, str) and s]
    split = re.compile("|".join(re.escape(s) for s in [join_sep, *separators]))
    compound_labels = [label for label in [*allowed, *safe_aliases] if split.search(label)]
    special = params.get("special") or {}
    out = {}
    for item in unique_values:
        raw = item["value"]
        if raw in allowed or is_unknown(raw, unknowns) or raw in special:
            continue
        parts = [part.strip() for part in split.split(raw)]
        if not all(parts) or re.search(r"\d[,，]\d", raw) or any(label in raw for label in compound_labels):
            continue
        checked = validate_value(join_sep.join(parts), schema)
        target = checked["value"]
        if not checked["ok"] or target == raw or target in special or is_unknown(target, unknowns):
            continue
        # Export can split an allowed label on additional separators such as "/".
        output, status, _, _ = apply_rule(attr, target, {})
        if status == ST_SPLIT and target in output.values():
            out[raw] = target
    return out


def build_unique_value_diff(
    before_state: dict[str, Any],
    after_state: dict[str, Any],
    affected_attrs: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Compute per-attribute before/after unique value distributions and transitions."""
    all_attrs = [a["name"] for a in before_state.get("attributes") or []]
    before_rows = {r["id"]: r for r in before_state.get("rows") or []}
    after_rows = {r["id"]: r for r in after_state.get("rows") or []}
    attrs = [a for a in all_attrs if affected_attrs is None or a in set(affected_attrs)]

    diffs: list[dict[str, Any]] = []
    for name in attrs:
        before_u = _unique_value_counts(before_state.get("rows") or [], name)
        after_u = _unique_value_counts(after_state.get("rows") or [], name)
        transitions: Counter[tuple[str, str]] = Counter()
        changed_cells = 0
        for rid, brow in before_rows.items():
            if rid not in after_rows:
                continue
            bval = cell_value((brow.get("attributes") or {}).get(name, {}).get("value")).strip()
            aval = cell_value((after_rows[rid].get("attributes") or {}).get(name, {}).get("value")).strip()
            if bval != aval:
                changed_cells += 1
                transitions[(bval, aval)] += 1
        if changed_cells == 0 and before_u == after_u:
            continue
        diffs.append({
            "attribute": name,
            "changed_cells": changed_cells,
            "before_distinct": len(before_u),
            "after_distinct": len(after_u),
            "before_unique": before_u,
            "after_unique": after_u,
            "value_changes": [
                {"before": b, "after": a, "count": cnt}
                for (b, a), cnt in sorted(transitions.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))
            ],
        })
    return diffs


def _heuristic_suggestion(attr: dict[str, Any], unique_values: list[dict[str, Any]]) -> dict[str, Any]:
    """Fallback deterministic standardization suggestion when std_plan is not yet generated."""
    name = attr["name"]
    rule = str(attr.get("rule") or "")
    unit = str(attr.get("unit") or "").strip()
    non_empty = [u for u in unique_values if u["value"] and u["value"] != "未明确"]
    blanks = sum(u["count"] for u in unique_values if not u["value"])
    notes: list[str] = []
    actions: list[str] = []

    if blanks > 0:
        notes.append(f"存在 {blanks} 条空值")
        actions.append("将空值统一改为「未明确」")

    if rule == "numeric":
        if unit:
            unit_mismatch = [
                u["value"] for u in non_empty
                if unit.lower() not in u["value"].lower() and not re.fullmatch(r"\d+(?:\.\d+)?", u["value"])
            ]
            pure_num = [u["value"] for u in non_empty if re.fullmatch(r"\d+(?:\.\d+)?", u["value"])]
            if unit_mismatch or pure_num:
                notes.append(f"存在单位不统一或缺少目标单位「{unit}」的取值（共 {len(unit_mismatch) + len(pure_num)} 种）")
                actions.append(f"统一换算并规范为「{unit}」单位格式")
        if any("-" in u["value"] or "~" in u["value"] or "～" in u["value"] for u in non_empty):
            notes.append("包含区间值")
            actions.append("核查区间值口径（保留区间或按统一口径归整）")
    else:
        # Check duplicate whitespace / separator styles / case duplicates
        lower_groups: dict[str, list[str]] = {}
        for u in non_empty:
            key = re.sub(r"[\s/、,，;；+]+", "", u["value"]).lower()
            lower_groups.setdefault(key, []).append(u["value"])
        dup_groups = [vals for vals in lower_groups.values() if len(vals) > 1]
        if dup_groups:
            sample = " / ".join(dup_groups[0][:3])
            notes.append(f"存在格式/分隔符/大小写近似重复值（如 {sample}）")
            actions.append("合并同义或仅分隔符/大小写不同的取值，并统一多选分隔符与顺序")

    needs_fix = bool(notes)
    diagnosis = "；".join(notes) if notes else "当前取值整体较规范，可按需微调。"
    plan = "；".join(actions) if actions else f"保持「{name}」现有规范口径，如有近义词再按需归并。"
    return {
        "needs_fix": needs_fix,
        "diagnosis": diagnosis,
        "recommended_plan": plan,
        "std_values": [],
        "source": "heuristic",
    }


def _build_copy_prompt(
    name: str,
    suggestion: dict[str, Any],
    unique_values: list[dict[str, Any]],
) -> str:
    top_vals = "、".join(
        f"{u['value'] or '(空)'}({u['count']})" for u in unique_values[:12]
    )
    extra = f" 等共{len(unique_values)}种" if len(unique_values) > 12 else ""
    parts = [f"【{name}】{suggestion['recommended_plan']}"]
    if suggestion.get("std_values"):
        parts.append(f"目标标准值：{'、'.join(suggestion['std_values'])}")
    parts.append(f"当前取值：{top_vals}{extra}")
    return "；".join(parts)


def load_dsh_chat_state(workspace: Workspace) -> dict[str, Any]:
    path = workspace.store / _DSH_CHAT_FILENAME
    if not path.exists():
        return {"generation": 0, "session_id": "", "messages": [], "pending_proposal_id": "", "updated_at": ""}
    try:
        data = read_json(path)
        if isinstance(data, dict):
            return {
                "generation": int(data.get("generation") or 0),
                "session_id": str(data.get("session_id") or ""),
                "messages": list(data.get("messages") or [])[-_MAX_CHAT_HISTORY:],
                "pending_proposal_id": str(data.get("pending_proposal_id") or ""),
                "_has_pending_key": "pending_proposal_id" in data,
                "updated_at": str(data.get("updated_at") or ""),
            }
    except (OSError, ValueError, TypeError):
        pass
    return {"generation": 0, "session_id": "", "messages": [], "pending_proposal_id": "", "_has_pending_key": True, "updated_at": ""}


def save_dsh_chat_state(workspace: Workspace, chat_state: dict[str, Any]) -> None:
    path = workspace.store / _DSH_CHAT_FILENAME
    payload = {
        "generation": int(chat_state.get("generation") or 0),
        "session_id": str(chat_state.get("session_id") or ""),
        "messages": list(chat_state.get("messages") or [])[-_MAX_CHAT_HISTORY:],
        "pending_proposal_id": str(chat_state.get("pending_proposal_id") or ""),
        "updated_at": stamp(),
    }
    with spec_lock(workspace.store):
        write_json_atomic(path, payload)


def reset_dsh_chat(workspace: Workspace) -> dict[str, Any]:
    """Reset chat session and increment generation so in-flight background turns cannot resurrect old state."""
    path = workspace.store / _DSH_CHAT_FILENAME
    with spec_lock(workspace.store):
        cur = load_dsh_chat_state(workspace)
        next_gen = int(cur.get("generation") or 0) + 1
        payload = {
            "generation": next_gen,
            "session_id": "",
            "messages": [],
            "pending_proposal_id": "",
            "updated_at": stamp(),
        }
        write_json_atomic(path, payload)
    return {"ok": True, "generation": next_gen, "session_id": "", "messages": [], "pending_proposal": None}


def discard_dsh_pending(workspace: Workspace) -> dict[str, Any]:
    """Clear pending_proposal_id without wiping chat history."""
    path = workspace.store / _DSH_CHAT_FILENAME
    with spec_lock(workspace.store):
        cur = load_dsh_chat_state(workspace)
        cur["pending_proposal_id"] = ""
        cur["updated_at"] = stamp()
        write_json_atomic(path, cur)
    return {"ok": True, "pending_proposal": None}


def append_product_type_chat_message(workspace: Workspace, job_id: str, result: dict[str, Any]) -> dict[str, Any]:
    """把二级产品类型归纳结果作为一条可持久化的对话消息写入 dsh_chat.

    该消息不参与 DSH 会话上下文（session_id 不变），只是把产品大类/细分类型
    体系表展示在对话流里，并保留 proposal_id，供界面判断是否已经应用。
    """
    taxonomy = result.get("taxonomy") if isinstance(result.get("taxonomy"), dict) else {}
    types = taxonomy.get("types") if isinstance(taxonomy.get("types"), list) else []
    if not types:
        return {}
    keys = [str(k).strip() for k in (taxonomy.get("key_attributes") or []) if str(k).strip()]
    parents = {str(t.get("parent_type") or t.get("name") or "").strip() for t in types}
    parents.discard("")
    key_text = "、".join(keys) if keys else "自动识别"
    unchanged = result.get("patches") == [] and not result.get("warnings")
    origin = "分类依据未变，沿用上次完整结果" if result.get("classification_reused") else "已根据全表属性归纳分类"
    text = f"{origin}，共 {len(parents)} 个大类、{len(types)} 个细分类型。主要判别属性为{key_text}。"
    if not unchanged:
        text += "请核对分类和判定条件，确认后才写入表格。"
    message = {
        "role": "assistant",
        "mode": "redefine_product_type",
        "ts": stamp(),
        "text": text,
        "proposal_id": str(result.get("id") or ""),
        "taxonomy_job_id": str(job_id or ""),
        "unchanged": unchanged,
        "taxonomy": taxonomy,
        "correction_report": result.get("correction_report") if isinstance(result.get("correction_report"), dict) else {},
        "changed_columns": int(result.get("changed_columns") or 0),
        "reviewed_rows": int(result.get("reviewed_rows") or 0),
    }
    with spec_lock(workspace.store):
        cur = load_dsh_chat_state(workspace)
        messages = list(cur.get("messages") or [])
        if any(str(m.get("taxonomy_job_id") or "") == str(job_id) for m in messages if isinstance(m, dict)):
            return {}
        # A newer taxonomy supersedes older table messages; keep them in history
        # but do not fall back to a stale preview if the new one is cancelled.
        for old in messages:
            if isinstance(old, dict) and old.get("taxonomy") and old.get("taxonomy_job_id") != str(job_id):
                old["dismissed"] = True
        messages.append(message)
        payload = {
            "generation": int(cur.get("generation") or 0),
            "session_id": str(cur.get("session_id") or ""),
            "messages": messages[-_MAX_CHAT_HISTORY:],
            "pending_proposal_id": str(cur.get("pending_proposal_id") or ""),
            "updated_at": stamp(),
        }
        write_json_atomic(workspace.store / _DSH_CHAT_FILENAME, payload)
    return message


def dismiss_product_type_chat_message(workspace: Workspace, job_id: str) -> dict[str, Any]:
    """Mark a taxonomy chat message as cancelled (used by the chat '取消预览' button)."""
    cur = load_dsh_chat_state(workspace)
    messages = list(cur.get("messages") or [])
    changed = False
    for m in messages:
        if isinstance(m, dict) and str(m.get("taxonomy_job_id") or "") == str(job_id):
            m["dismissed"] = True
            changed = True
    if changed:
        cur["messages"] = messages
        save_dsh_chat_state(workspace, cur)
    return {"ok": True, "dismissed": changed}


def _resolve_chat_with_pending(workspace: Workspace, state: dict[str, Any]) -> dict[str, Any]:
    """Return chat state enriched with per-message `applied` flag and recoverable `pending_proposal`."""
    chat = load_dsh_chat_state(workspace)
    applied_pids = {
        str((v.get("operation") or {}).get("proposal_id") or "")
        for v in workspace.chain(state)
        if isinstance(v, dict)
    }
    applied_pids.discard("")

    enriched_msgs: list[dict[str, Any]] = []
    for m in chat.get("messages") or []:
        if not isinstance(m, dict):
            continue
        item = dict(m)
        pid = str(item.get("proposal_id") or "")
        if pid:
            item["applied"] = pid in applied_pids
        enriched_msgs.append(item)

    pending_id = str(chat.get("pending_proposal_id") or "")
    # Backward compatibility: only infer from last assistant message for legacy files missing the pending_proposal_id key
    if not pending_id and not chat.get("_has_pending_key", True) and enriched_msgs:
        last_a = next((m for m in reversed(enriched_msgs) if m.get("role") == "assistant" and m.get("proposal_id")), None)
        if last_a and not last_a.get("applied") and last_a.get("changed_cells", 0) + last_a.get("changed_rows", 0) > 0:
            pending_id = str(last_a["proposal_id"])

    pending_proposal = None
    if pending_id:
        if pending_id in applied_pids:
            # Proposal has already been applied; clear pending pointer
            if chat.get("pending_proposal_id"):
                discard_dsh_pending(workspace)
        else:
            try:
                prop_path = workspace._path("proposals", pending_id, "P")
                if prop_path.is_file():
                    matched_msg = next(
                        (m for m in reversed(enriched_msgs) if str(m.get("proposal_id") or "") == pending_id),
                        None,
                    )
                    if matched_msg:
                        pending_proposal = {
                            "id": pending_id,
                            "reply": matched_msg.get("text") or "",
                            "unique_value_diff": matched_msg.get("unique_value_diff") or [],
                            "cell_preview": matched_msg.get("cell_preview") or [],
                            "deleted_rows": matched_msg.get("deleted_rows") or [],
                            "changed_cells": matched_msg.get("changed_cells") or 0,
                            "changed_rows": matched_msg.get("changed_rows") or 0,
                        }
            except ValueError:
                pass

    return {
        "generation": chat["generation"],
        "session_id": chat["session_id"],
        "messages": enriched_msgs,
        "pending_proposal": pending_proposal,
        "updated_at": chat["updated_at"],
    }


def build_grid_payload(
    workspace: Workspace,
    *,
    config_values: dict | None = None,
    std_plan: dict | None = None,
) -> dict[str, Any]:
    """Return compact Excel-like table payload: ONLY ASIN, 父ASIN, ASIN链接, and all attribute columns."""
    state = workspace.open()
    market = infer_market(workspace.cat, config_values)
    attrs = state.get("attributes") or []
    attr_names = [a["name"] for a in attrs]
    rows = state.get("rows") or []

    plan_by_attr: dict[str, dict] = {}
    if isinstance(std_plan, dict) and not std_plan.get("stale"):
        for item in std_plan.get("items") or []:
            if isinstance(item, dict) and item.get("attribute"):
                plan_by_attr[str(item["attribute"])] = item

    grid_rows: list[dict[str, Any]] = []
    for row in rows:
        inp = row.get("input") or {}
        asin = _extract_asin(inp)
        parent_asin = _extract_parent_asin(inp)
        row_attrs = row.get("attributes") or {}
        grid_rows.append({
            "row_id": row["id"],
            "asin": asin,
            "parent_asin": parent_asin,
            "url": asin_url(asin, market),
            "values": {
                name: cell_value((row_attrs.get(name) or {}).get("value"))
                for name in attr_names
            },
        })

    chain = workspace.chain(state)
    baseline = chain[-1] if chain else state
    baseline_rows = baseline.get("rows") or []
    is_baseline = baseline.get("version") == state.get("version")

    # The spec holds the column labels. Use the same effective rules as export,
    # falling back to the original grid for historical or incomplete workspaces.
    try:
        rules = {cfg["name"]: cfg for cfg in rule_configs(state.get("definitions") or {})}
    except (ValueError, TypeError, AttributeError):
        rules = {}
    suggestions: dict[str, dict[str, Any]] = {}
    for attr in attrs:
        name = attr["name"]
        if name in rules:
            cfg = rules[name]
            attr = {**attr, "rule": cfg["rule"], "params": cfg["params"], "unit": cfg["params"].get("unit", "")}
        unique_values = _unique_value_counts(rows, name)
        baseline_values = unique_values if is_baseline else _unique_value_counts(baseline_rows, name)
        det_map = _deterministic_format_map(attr, unique_values)
        if not det_map:
            det_map = _declared_value_map(attr, unique_values)
        quick_map = {
            old: new for old, new in det_map.items()
            if new not in det_map and len(new) <= 200 and mapping_allowed(old, new)
        }
        plan_item = plan_by_attr.get(name)
        if plan_item:
            sug = {
                "needs_fix": bool(plan_item.get("needs_fix")),
                "diagnosis": str(plan_item.get("diagnosis") or ""),
                "recommended_plan": str(plan_item.get("recommended_plan") or ""),
                "std_values": list(plan_item.get("std_values") or []),
                "action": str(plan_item.get("action") or ""),
                "source": "std_plan",
            }
        else:
            sug = _heuristic_suggestion(attr, unique_values)
        if quick_map and not sug["needs_fix"]:
            sug.update(needs_fix=True, diagnosis=f"有 {len(quick_map)} 种写法可按现有规则统一",
                       recommended_plan="查看原值和标准值，勾选后预览变更")
        sug["attribute"] = name
        sug["rule"] = str(attr.get("rule") or "")
        sug["unit"] = str(attr.get("unit") or "")
        sug["hint"] = annotation_hint(attr)
        sug["unique_count"] = len(unique_values)
        sug["unique_values"] = [
            {**item, "requires_evidence": not mapping_allowed(item["value"], "是")}
            for item in unique_values
        ]
        sug["baseline_unique_count"] = len(baseline_values)
        sug["baseline_unique_values"] = baseline_values
        sug["changed_from_baseline"] = (not is_baseline) and (baseline_values != unique_values)
        sug["deterministic_map_count"] = len(quick_map)
        sug["quick_map"] = quick_map
        sug["copy_prompt"] = _build_copy_prompt(name, sug, unique_values)
        suggestions[name] = sug

    dsh_available = True
    dsh_path = ""
    try:
        dsh_path = find_dsh_executable(config_values)
    except ValueError:
        dsh_available = False

    chat = _resolve_chat_with_pending(workspace, state)
    return {
        "ok": True,
        "version": state["version"],
        "cat": workspace.cat,
        "market": market,
        "row_count": len(grid_rows),
        "columns": attr_names,
        "rows": grid_rows,
        "suggestions": suggestions,
        "chat": chat,
        "dsh_available": dsh_available,
        "dsh_path": dsh_path,
    }


def apply_cell_edit(
    workspace: Workspace,
    row_id: str,
    attribute: str,
    new_value: str,
    expected_version: str,
) -> dict[str, Any]:
    """Directly edit a single cell in Step 18 Excel grid as an undoable workspace version."""
    rid = str(row_id or "").strip()
    attr = str(attribute or "").strip()
    if not rid or not attr:
        raise ValueError("缺少行号或属性名称")
    if not isinstance(new_value, str) or len(new_value) > 500:
        raise ValueError("单元格取值无效（最长500字）")
    cleaned = new_value.strip()

    with spec_lock(workspace.store):
        current = workspace._current()
        workspace._fresh(current, expected_version)
        if attr not in {a["name"] for a in current["attributes"]}:
            raise ValueError(f"属性不存在：{attr}")
        row = next((r for r in current["rows"] if r["id"] == rid), None)
        if row is None:
            raise ValueError(f"商品行不存在：{rid}")
        old_val = cell_value((row["attributes"].get(attr) or {}).get("value")).strip()
        if old_val == cleaned:
            return {
                "ok": True,
                "changed": False,
                "version": current["version"],
                "row_id": rid,
                "attribute": attr,
                "before": old_val,
                "after": cleaned,
                "unique_value_diff": [],
            }
        after = copy.deepcopy(current)
        target_row = next(r for r in after["rows"] if r["id"] == rid)
        target_row["attributes"][attr] = {
            "value": cleaned,
            "source": "表格手改",
            "basis": f"用户在步骤18表格中将「{old_val or '(空)'}」改为「{cleaned or '(空)'}」",
        }
        workspace._update_vocabulary(after, {attr: {old_val: cleaned}} if old_val else None, {attr})
        op = {
            "kind": "manual_edit",
            "requirement": f"表格手改 {attr}（行 {rid}）：{old_val or '(空)'} → {cleaned or '(空)'}",
            "selection": {"attributes": [attr], "row_ids": [rid]},
            "patches": workspace.diff(current, after),
        }
        after["confirmed"] = False
        published = workspace._publish(after, op, current["version"])
        return {
            "ok": True,
            "changed": True,
            "version": published["version"],
            "row_id": rid,
            "attribute": attr,
            "before": old_val,
            "after": cleaned,
            "unique_value_diff": build_unique_value_diff(current, published, [attr]),
            "summary": workspace.summary(state=published, attribute_names={attr}),
        }


def _split_image_urls(raw: Any) -> list[str]:
    """Split gallery URLs from 图片链接 using the same rule as Step 17 (preserving commas inside Amazon URLs)."""
    text = str(raw or "").strip().strip("\\\"'")
    if not text:
        return []
    out: list[str] = []
    for part in re.split(r"[|;；\r\n]+|,\s*(?=https?://)", text, flags=re.I):
        u = part.strip().strip("\\\"'")
        if u and u.lower().startswith(("http://", "https://")) and u not in out:
            out.append(u)
    return out


def _extract_row_text_and_images(row_input: dict[str, Any]) -> tuple[dict[str, str], dict[str, Any]]:
    text_data: dict[str, str] = {}
    for key in _TEXT_INPUT_KEYS:
        val = str(row_input.get(key) or "").strip()
        if val:
            text_data[key] = val

    # 统一以「图片链接」列为准（该列已包含主图及全部附图），仅在缺失时兜底「主图」
    gallery_urls = _split_image_urls(row_input.get("图片链接"))
    if not gallery_urls:
        gallery_urls = _split_image_urls(row_input.get("主图")) or _split_image_urls(row_input.get("商品主图"))
    images_data = {
        "main_image": gallery_urls[0] if gallery_urls else "",
        "image_urls": gallery_urls,
    }
    return text_data, images_data


def _load_step17_vision(workspace: Workspace) -> tuple[dict[str, str], dict[str, str]]:
    """Load Step 17 vision-filled values and visual bases from 视觉补充.json."""
    vpath = workspace.root / "17_属性标注" / "视觉补充.json"
    if not vpath.is_file():
        return {}, {}
    try:
        vdata = read_json(vpath)
        if isinstance(vdata, dict):
            filled = {str(k): cell_value(v).strip() for k, v in (vdata.get("filled") or {}).items()}
            sources = {str(k): cell_value(v).strip() for k, v in (vdata.get("sources") or {}).items()}
            return filled, sources
    except (OSError, ValueError):
        pass
    return {}, {}


def _evidence_rows(workspace, state, market):
    """Return only requested rows/attributes when the user explicitly picked values."""
    rounds_map = load_step17_rounds(workspace, state)
    vision_filled, vision_sources = _load_step17_vision(workspace)
    attrs = state.get("attributes") or []
    attr_names = [a["name"] for a in attrs]
    rows = state.get("rows") or []

    attr_round_stats: dict[str, dict[str, int]] = {
        name: {"disagree_count": 0, "round3_count": 0, "vision_filled_count": 0}
        for name in attr_names
    }
    evidence_rows: list[dict[str, Any]] = []

    for row in rows:
        rid = str(row["id"])
        inp = row.get("input") or {}
        asin = _extract_asin(inp)
        parent_asin = _extract_parent_asin(inp)
        text_data, images_data = _extract_row_text_and_images(inp)
        row_attrs = row.get("attributes") or {}
        ev_attrs: dict[str, dict[str, Any]] = {}
        for name in attr_names:
            cell = row_attrs.get(name) or {}
            rmeta = rounds_map.get((rid, name)) or {}
            vkey = f"{rid}|{name}"
            v_val = vision_filled.get(vkey, "")
            v_basis = vision_sources.get(vkey, "")
            if rmeta.get("agree") is False:
                attr_round_stats[name]["disagree_count"] += 1
            if rmeta.get("round3"):
                attr_round_stats[name]["round3_count"] += 1
            if v_val:
                attr_round_stats[name]["vision_filled_count"] += 1

            item: dict[str, Any] = {
                "value": cell_value(cell.get("value")).strip(),
                "source": cell_value(cell.get("source")).strip(),
                "basis": cell_value(cell.get("basis")).strip(),
                "round1": "", "round2": "", "round3": "", "agree": None,
                **rmeta,
                "vision_value": v_val,
                "vision_basis": v_basis,
            }
            ev_attrs[name] = item

        evidence_rows.append({
            "row_id": rid,
            "asin": asin,
            "parent_asin": parent_asin,
            "url": asin_url(asin, market),
            "text": text_data,
            "images": images_data,
            "attributes": ev_attrs,
        })

    return {"rows": evidence_rows, "attr_round_stats": attr_round_stats}


def write_dsh_evidence_snapshot(
    workspace: Workspace,
    state: dict[str, Any],
    *,
    std_plan: dict | None = None,
    config_values: dict | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Persist the complete evidence snapshot for free-form CLI requests."""
    attrs, rows = state["attributes"], state["rows"]
    market = infer_market(workspace.cat, config_values)
    bundle = _evidence_rows(workspace, state, market)
    evidence_rows, attr_round_stats = bundle["rows"], bundle["attr_round_stats"]
    plan_by_attr = {
        str(it["attribute"]): it
        for it in ((std_plan or {}).get("items") or [])
        if isinstance(it, dict) and it.get("attribute")
    }
    attr_catalog: list[dict[str, Any]] = []
    for attr in attrs:
        name = attr["name"]
        uvals = _unique_value_counts(rows, name)
        plan = plan_by_attr.get(name)
        sug = (
            {
                "needs_fix": bool(plan.get("needs_fix")),
                "diagnosis": str(plan.get("diagnosis") or ""),
                "recommended_plan": str(plan.get("recommended_plan") or ""),
                "std_values": list(plan.get("std_values") or []),
            }
            if plan
            else _heuristic_suggestion(attr, uvals)
        )
        attr_catalog.append({
            "name": name,
            "shape": str(attr.get("shape") or ""),
            "rule": str(attr.get("rule") or ""),
            "unit": str(attr.get("unit") or ""),
            "hint": annotation_hint(attr),
            "unique_values": uvals,
            "suggestion": sug,
            **attr_round_stats[name],
        })

    snapshot_obj = {
        "version": state["version"],
        "cat": workspace.cat,
        "market": market,
        "row_count": len(evidence_rows),
        "attribute_count": len(attr_catalog),
        "attributes": attr_catalog,
        "rows": evidence_rows,
    }
    path = workspace.store / _DSH_EVIDENCE_FILENAME
    with spec_lock(workspace.store):
        write_json_atomic(path, snapshot_obj)
    return path, bundle


def _build_dsh_prompt(
    state: dict[str, Any],
    user_message: str,
    *,
    selected_attrs: list[str] | None = None,
    std_plan: dict | None = None,
    is_followup: bool = False,
    evidence_path: Path | None = None,
    evidence_bundle: dict[str, Any] | None = None,
) -> str:
    """Build a rich prompt for DeepSeek Harness CLI with full attribute metadata, Step 17 rounds 1/2/3, text & images."""
    rows = state.get("rows") or []
    attrs = state.get("attributes") or []
    plan_by_attr = {
        str(it["attribute"]): it
        for it in ((std_plan or {}).get("items") or [])
        if isinstance(it, dict) and it.get("attribute")
    }
    ev_rows = (evidence_bundle or {}).get("rows") or []
    ev_attr_stats = (evidence_bundle or {}).get("attr_round_stats") or {}

    attr_summaries: list[dict[str, Any]] = []
    for attr in attrs:
        name = attr["name"]
        uvals = _unique_value_counts(rows, name)
        plan = plan_by_attr.get(name)
        sug = (
            {
                "needs_fix": bool(plan.get("needs_fix")),
                "diagnosis": str(plan.get("diagnosis") or "")[:140],
                "recommended_plan": str(plan.get("recommended_plan") or "")[:180],
                "std_values": list(plan.get("std_values") or [])[:20],
            }
            if plan
            else {
                k: v
                for k, v in _heuristic_suggestion(attr, uvals).items()
                if k in ("needs_fix", "diagnosis", "recommended_plan")
            }
        )
        rstat = ev_attr_stats.get(name) or {}
        entry: dict[str, Any] = {
            "name": name,
            "hint": annotation_hint(attr),
            "shape": str(attr.get("shape") or ""),
            "rule": str(attr.get("rule") or ""),
            "unit": str(attr.get("unit") or ""),
            "unique_count": len(uvals),
            # 全量列出该属性的所有唯一值（只按出现次数排序，绝不截断）。
            "values": [f"{u['value'] or '(空)'}×{u['count']}" for u in uvals],
            "values_complete": True,
            "suggestion": sug,
        }
        if len(uvals) >= 15:
            atoms = _extract_atomic_tokens(uvals)
            if atoms:
                entry["atomic_tokens"] = [f"{t['token']}×{t['count']}" for t in atoms[:80]]
        det_map = _deterministic_format_map(attr, uvals)
        if det_map:
            entry["deterministic_format_count"] = len(det_map)
        if rstat.get("disagree_count"):
            entry["round_disagree_count"] = rstat["disagree_count"]
        if rstat.get("round3_count"):
            entry["round3_adjudicated_count"] = rstat["round3_count"]
        if rstat.get("vision_filled_count"):
            entry["vision_filled_count"] = rstat["vision_filled_count"]
        attr_summaries.append(entry)

    # Inline compact row-level evidence (rounds 1/2/3 + text + images + vision) for:
    # 1) any ASINs explicitly mentioned in user_message, and
    # 2) rows with Step 17 round disagreements in selected/mentioned attributes.
    mentioned_asins = set(re.findall(r"\bB0[A-Z0-9]{8}\b", user_message.upper()))
    mentioned_attrs = [
        a["name"] for a in attrs
        if a["name"] in user_message or (selected_attrs and a["name"] in selected_attrs)
    ]
    focus_attrs = mentioned_attrs[:8] if mentioned_attrs else [a["name"] for a in attrs[:6]]
    inline_rows: list[dict[str, Any]] = []
    seen_rids: set[str] = set()
    # 与步骤 16 V2 同口径：按当前类目全部商品行的实际最大长度 + 200 动态设置字段截断上限（带异常脏数据硬顶保护）
    dyn_limits = _compute_dynamic_text_limits(ev_rows, pad=200, hard_cap=8000)

    def _compact_ev_row(erow: dict[str, Any]) -> dict[str, Any]:
        txt = erow.get("text") or {}
        imgs = erow.get("images") or {}
        attr_ev = {}
        for aname in focus_attrs:
            cell = (erow.get("attributes") or {}).get(aname)
            if not cell:
                continue
            item = {"cur": cell.get("value", "")}
            for key, vote in cell.items():
                if vote and re.fullmatch(r"round\d+", key):
                    item[key.replace("round", "r")] = vote
            if cell.get("vision_value") or cell.get("vision_basis"):
                item["vision"] = cell.get("vision_value", "")
                if cell.get("vision_basis"):
                    item["vision_basis"] = str(cell["vision_basis"])[:120]
            attr_ev[aname] = item
        return {
            "row_id": erow.get("row_id"),
            "asin": erow.get("asin"),
            "title": str(txt.get("标题") or txt.get("商品标题") or "")[:dyn_limits["title"]],
            "highlights": str(txt.get("亮点") or "")[:dyn_limits["highlights"]],
            "bullets": str(txt.get("五点描述") or "")[:dyn_limits["bullets"]],
            "specs": str(txt.get("详细参数") or "")[:dyn_limits["specs"]],
            "image_urls": imgs.get("image_urls") or [],
            "attrs": attr_ev,
        }

    for erow in ev_rows:
        if len(inline_rows) >= _MAX_INLINE_EVIDENCE_ROWS:
            break
        asin = str(erow.get("asin") or "").upper()
        if asin and asin in mentioned_asins and erow["row_id"] not in seen_rids:
            seen_rids.add(erow["row_id"])
            inline_rows.append(_compact_ev_row(erow))

    if len(inline_rows) < _MAX_INLINE_EVIDENCE_ROWS:
        for erow in ev_rows:
            if len(inline_rows) >= _MAX_INLINE_EVIDENCE_ROWS:
                break
            if erow["row_id"] in seen_rids:
                continue
            row_attrs = erow.get("attributes") or {}
            has_disagree = any(
                (row_attrs.get(an) or {}).get("agree") is False
                or bool((row_attrs.get(an) or {}).get("round3"))
                for an in focus_attrs
            )
            if has_disagree:
                seen_rids.add(erow["row_id"])
                inline_rows.append(_compact_ev_row(erow))

    context_obj: dict[str, Any] = {
        "row_count": len(rows),
        "attribute_count": len(attrs),
        "selected_attrs_hint": selected_attrs or [],
        "evidence_file": str(evidence_path) if evidence_path else "",
        "evidence_schema": (
            "evidence_file 为完整只读 JSON，包含全部商品行的 text(标题/五点描述/详细参数/亮点/品牌/尺寸/重量)、"
            "images(main_image/image_urls，含主图与附图，不含A+图) 以及每个属性的步骤17三次标注值"
            "(round1/round2/round3/agree/vision_value/vision_basis/source/basis)。"
        ),
        "attributes": attr_summaries,
    }
    if inline_rows:
        context_obj["inline_row_evidence_sample"] = inline_rows

    context_block = json.dumps(context_obj, ensure_ascii=False)

    instructions = (
        "你是亚马逊商品属性标准化助手（步骤18）。\n"
        "重要约束：\n"
        "1. 禁止修改磁盘上的任何文件；所有修改方案必须通过最终 JSON 返回给后端生成预览并由用户确认。\n"
        "2. 如仅需按已有唯一值做批量归并/单位统一，直接基于下方 attributes 摘要输出 JSON，无需读文件。\n"
        "3. 如需核查具体商品的文本（标题/五点/详细参数）、图片链接与视觉补充依据，或步骤17第1/2/3次标注值（round1/round2/round3），"
        "可优先参考下方 inline_row_evidence_sample，或**只读**检索 evidence_file 指向的 JSON 文件。\n"
        "4. 你可以同时修改任意多个或全部属性；只输出需要变更的属性和映射，未变化的不要列出。\n"
        "5. `value_maps` 的 key 必须是下方 `attributes[].name` 中的精确属性名，内层 key 必须是该属性当前存在的精确取值（空值用空字符串 \"\" 表示）。\n"
        "6. **逐行核查 / 解决分歧 / 重新判定规则（非常重要）**：当用户要求逐行核查、解决步骤17第1/2/3次分歧、补全未明确或重新判定具体商品时，**必须**输出 `rejudge_requests` 交由后端多模态视觉通道把「标题 + 五点描述 + 拆分后的全部图片链接 + 步骤17三次标注值」一起看后重新判定，不要仅凭文本猜测。\n"
        "7. **两阶段原则（先建议，确认后再改表）**：\n"
        "   - 当用户是在提问、诊断、查看哪些属性/取值需要标准化、征求意见、要求先给建议（例如「看看有什么问题」「先给一轮建议」「怎么统一比较好」），"
        "或要求不够明确时，`mode` 必须为 `\"advise\"`：在 `reply` 给出总体诊断，并把具体建议按「一个属性一条」写入 `suggestions` 数组"
        "（每条包含该属性的建议文本、旧值→建议新值映射、可选逐行修正/多模态核查范围），并提示用户确认后执行；"
        "此时顶层 **禁止输出** `value_maps` / `cell_edits` / `rejudge_requests` / `delete_rows`（保持空对象/空数组或省略）。\n"
        "   - 仅当用户明确下达执行/修改指令（例如「按上面执行」「按建议执行」「直接改表」「确认执行」「把 A 统一为 B」），"
        "或明确要求逐行核查/解决分歧并修改时，`mode` 才为 `\"apply\"`，并把修改写入对应字段。\n"
        "   - 如果用户要求逐行核查/解决步骤17第1/2/3次分歧，属于明确执行请求：`mode=\"apply\"` 并输出 `rejudge_requests`。\n"
        "8. `suggestions` 的约束（advise 轮必须使用）：一个属性只能出现一条建议；`attribute` 必须是下方 `attributes[].name` 的精确属性名；"
        "`text` 写该属性的诊断、归并/边界规则和需要人工确认的点（可包含多个旧值→新值说明）；"
        "`value_maps` 写该属性的建议映射；需要按具体商品行修正的放 `cell_edits`；需要逐行多模态核查的放 `rejudge_requests`。\n"
        "9. **全量唯一值覆盖（强制）与高质量护栏**：下方 `attributes[].values` 已列出每个属性的**全部唯一值**，没有截断（`values_complete=true`）；\n"
        "   - **高基数复合多选列优先用 `atom_maps`（原子词级归并）**：若某属性带 `atomic_tokens`（如安全防护设计、控制方式、告警提醒、密封防潮设计），可输出 `atom_maps: {\"旧原子词\": \"标准原子词\"}`（空串表示移除噪声项），系统会自动将 `atom_maps` 确定性展开覆盖全部组合唯一值并去重排序，避免漏掉长句或同词在不同组合里映射不一致！\n"
        "   - **禁止无依据升级具体结构/产品形态**：泛称绝不能脑补成具体结构或产品形态（例如 `防卡粮/Anti-Jam` 不得硬改 `宽出粮口`，`多宠家庭适用/多宠共用/多宠同时进食` 不得硬改 `多宠独立喂食器`）；拿不准的请写入 `rejudge_requests` 走原文/图片核查，或保留原值并在 `text` 标明待人工确认。\n"
        "   - **禁止跨语义强塞闭集**：语义不同的词（例如 `漏餐提醒 ≠ 缺粮告警`、`24小时离家提醒 ≠ 运动检测提醒`）不得强塞进近似闭集词；应在 `text` 明确提示「建议扩展词表或人工确认」。\n"
        "   - **禁止跨物理概念硬换算**：同一数值列若混入不同物理概念（例如 `保鲜时长` 混入「单猫满桶可喂 15 天 / 32 天」这类储粮续航而非湿粮保鲜），**禁止**按 24 小时硬换算，必须转 `rejudge_requests` 或标 `未明确` 并提示人工复核。\n"
        "   - **同批映射 100% 自洽**：同一个子词在同一属性的所有组合值里必须映射一致（禁止一边把 `低电量告警` 改 `低电量提醒`，另一边又把 `低粮告警、低电量告警` 原样保留）。\n"
        "   - 禁止只在 `text` 里用「英文和格式变体归并」等概括代替具体映射，必须把映射写进 `atom_maps` 或 `value_maps`。\n"
        "10. 最终回复必须且只能输出一个合法 JSON 对象（不要包含多余解释文字），格式如下：\n"
        '{\n'
        '  "mode": "advise | apply",\n'
        '  "reply": "给用户的简洁中文说明（概括改了哪些属性及规则）",\n'
        '  "suggestions": [\n'
        '    {\n'
        '      "attribute": "属性名（精确）",\n'
        '      "text": "该属性的建议文本/边界/人工确认点",\n'
        '      "atom_maps": {"可选·旧原子词": "标准原子词（高基数复合多选优先用）"},\n'
        '      "value_maps": {"旧取值": "建议新取值"},\n'
        '      "cell_edits": [\n'
        '        {"asin": "B0XXXX", "row_id": "可选", "attribute": "属性名", "value": "建议新值", "reason": "简短说明"}\n'
        '      ],\n'
        '      "rejudge_requests": []\n'
        '    }\n'
        '  ],\n'
        '  "atom_maps": {\n'
        '    "可选·复合多选属性名": {"旧原子词": "标准原子词"}\n'
        '  },\n'
        '  "value_maps": {\n'
        '    "属性名": {"旧取值": "标准新取值"}\n'
        '  },\n'
        '  "cell_edits": [\n'
        '    {"asin": "B0XXXX", "row_id": "可选", "attribute": "属性名", "value": "新值", "reason": "简短说明"}\n'
        '  ],\n'
        '  "rejudge_requests": [\n'
        '    {\n'
        '      "attributes": ["属性名1"],\n'
        '      "scope": "disagreements | unknowns | explicit（严禁轻易用 all 全表重判，默认仅对分歧/未知/具体异常行提重判）",\n'
        '      "row_ids": ["仅 scope=explicit 时可选填写"],\n'
        '      "asins": ["仅 scope=explicit 时可选填写"],\n'
        '      "requirement": "结合标题、五点描述和图片链接（主图+全部附图）重新判定的具体要求"\n'
        '    }\n'
        '  ],\n'
        '  "delete_rows": ["仅在用户明确要求删行时填ASIN或row_id"]\n'
        '}\n'
    )
    prefix = "【本轮最新属性状态与证据摘要】\n" if is_followup else "【当前步骤18全量属性状态与证据摘要】\n"
    return f"{instructions}\n{prefix}{context_block}\n\n【用户指令】\n{user_message.strip()}\n"


def _compute_dynamic_text_limits(
    ev_rows: list[dict[str, Any]],
    *,
    pad: int = 200,
    hard_cap: int = 8000,
) -> dict[str, int]:
    """按当前工作区商品行动态计算标题/亮点/五点/详细参数截断上限：实际最大长度 + pad。"""
    limits = {"title": 300, "highlights": 1000, "bullets": 2500, "specs": 1500}
    max_lens = {"title": 0, "highlights": 0, "bullets": 0, "specs": 0}
    for erow in ev_rows or []:
        txt = erow.get("text") or {}
        vals = {
            "title": str(txt.get("标题") or txt.get("商品标题") or "").strip(),
            "highlights": str(txt.get("亮点") or "").strip(),
            "bullets": str(txt.get("五点描述") or "").strip(),
            "specs": str(txt.get("详细参数") or "").strip(),
        }
        for k, v in vals.items():
            if len(v) > max_lens[k]:
                max_lens[k] = len(v)
    for k, m in max_lens.items():
        if m > 0:
            limits[k] = min(int(hard_cap), m + int(pad))
    return limits


def _build_multimodal_rejudge_prompt(
    erow: dict[str, Any],
    attr_metas: list[dict[str, Any]],
    requirement: str,
    n_images: int,
    text_limits: dict[str, int] | None = None,
) -> str:
    """Build a per-row prompt combining 标题 + 亮点 + 五点描述 + 详细参数 + 全部图片链接 + 步骤17三次标注值."""
    txt = erow.get("text") or {}
    lim = text_limits or {"title": 8000, "highlights": 8000, "bullets": 8000, "specs": 8000}
    title = str(txt.get("标题") or txt.get("商品标题") or "")[:lim["title"]]
    highlights = str(txt.get("亮点") or "")[:lim["highlights"]]
    bullets = str(txt.get("五点描述") or "")[:lim["bullets"]]
    specs = str(txt.get("详细参数") or "")[:lim["specs"]]
    row_attrs = erow.get("attributes") or {}

    attr_lines: list[str] = []
    for meta in attr_metas:
        name = meta["name"]
        cell = row_attrs.get(name) or {}
        rounds = round_summary(cell)
        unit = f"，目标单位={meta.get('unit')}" if meta.get("unit") else ""
        hint = "，属性填写说明（hint）=" + (annotation_hint(meta) or "未提供")
        attr_lines.append(
            f"- {name}（形态={meta.get('shape') or meta.get('rule') or ''}{unit}{hint}）\n"
            f"  当前值：{cell.get('value') or '(空)'}；步骤17标注：{rounds}"
            + (f"；历史视觉依据：{cell.get('vision_basis')}" if cell.get("vision_basis") else "")
        )

    img_note = (
        f"随附本商品全部 {n_images} 张图片（来自「图片链接」列，主图在前、附图在后）。请务必把标题、亮点、五点描述、详细参数与所有随附图片一起核对后再判定。"
        if n_images > 0
        else "本商品暂无可用图片链接，请严格依据标题、亮点、五点描述与详细参数判定，证据不足填「未明确」。"
    )

    return (
        "你是亚马逊商品属性逐行核查与分歧仲裁专家（步骤18）。\n"
        f"商品 ASIN：{erow.get('asin') or '-'}（行 {erow.get('row_id')}）\n"
        f"标题：{title}\n"
        + (f"亮点：{highlights}\n" if highlights else "")
        + f"五点描述：{bullets}\n"
        + (f"详细参数：{specs}\n" if specs else "")
        + f"图片说明：{img_note}\n\n"
        f"本次核查要求：{requirement}\n\n"
        "待核查属性及步骤17历史标注：\n"
        + "\n".join(attr_lines)
        + "\n\n严格约束：\n"
        "1. 必须综合「标题 + 亮点 + 五点描述 + 详细参数 + 全部随附图片」进行判断；若文本未提及但图片清晰可见，可直接以图片为依据；若图文均无明确证据，填「未明确」，禁止猜测。\n"
        "2. 逐属性按各自填写说明核对。当前值和历史各轮只用于定位分歧，不按多数票决定，不跨行或跨属性使用。未记录表示缺少该轮，不能当作否定证据。\n"
        "3. 只输出一个合法 JSON 对象：\n"
        '{"attributes": {"属性名": {"value": "最终标准值", "source": "标题+五点+图片", "basis": "具体原文摘录及图中可见依据"}}}\n'
    )


_REJUDGE_ATTR_CHUNK_SIZE = 10
_REJUDGE_NET_RETRY_DELAYS = (2.0, 5.0)
_REJUDGE_TRANSIENT_MARKERS = (
    "timeout",
    "timed out",
    "readtimeout",
    "connecttimeout",
    "超时",
    "connection",
    "connecterror",
    "ssl",
    "eof",
    "reset by peer",
    "broken pipe",
    "remoteprotocol",
    "server disconnected",
    "temporarily unavailable",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
    "502",
    "503",
    "504",
    "429",
    "rate limit",
    "too many requests",
)


def _is_transient_rejudge_error(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    msg = f"{type(exc).__name__} {exc}".lower()
    if any(code in msg for code in ("401", "403", "invalid_api_key", "unauthorized", "forbidden")):
        return False
    return any(marker in msg for marker in _REJUDGE_TRANSIENT_MARKERS)


def _call_vision_with_fallback(client: Any, prompt: str, urls: list[str]) -> Any:
    """Invoke LLMClient.vision with all split image URLs, reducing image count on 400 and retrying transient network errors."""
    def _invoke_once() -> Any:
        if not urls:
            return client.chat_json(prompt, temperature=0.1, max_tokens=4000)
        try:
            return client.vision(prompt, urls, temperature=0.1, max_tokens=4000, detail="low", max_images=None)
        except Exception as first_exc:
            if len(urls) <= 1 or "400" not in str(first_exc):
                raise
            for cap in (6, 4, 2, 1):
                if cap >= len(urls):
                    continue
                try:
                    return client.vision(prompt, urls[:cap], temperature=0.1, max_tokens=4000, detail="low", max_images=cap)
                except Exception:
                    continue
            raise first_exc

    last_exc: Exception | None = None
    attempts = len(_REJUDGE_NET_RETRY_DELAYS) + 1
    for attempt in range(attempts):
        try:
            return _invoke_once()
        except Exception as exc:
            last_exc = exc
            if attempt >= len(_REJUDGE_NET_RETRY_DELAYS) or not _is_transient_rejudge_error(exc):
                raise
            delay = _REJUDGE_NET_RETRY_DELAYS[attempt]
            if delay > 0:
                time.sleep(delay)
    assert last_exc is not None
    raise last_exc


def _execute_multimodal_rejudge(
    current: dict[str, Any],
    rejudge_requests: list[dict[str, Any]],
    *,
    evidence_bundle: dict[str, Any] | None,
    config_values: dict | None,
    progress: Callable[[str], None] | None = None,
    vision_client: Any = None,
    skip_mapped_values: dict[str, set[str]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Execute row-by-row multimodal (标题 + 五点 + 拆分后的全部图片链接) rejudge for dsh_chat."""
    valid_attrs = {a["name"]: a for a in (current.get("attributes") or [])}
    ev_rows = (evidence_bundle or {}).get("rows") or []
    ev_by_id = {str(r["row_id"]): r for r in ev_rows}
    ev_by_asin: dict[str, list[dict[str, Any]]] = {}
    for r in ev_rows:
        asin = str(r.get("asin") or "").strip().upper()
        if asin:
            ev_by_asin.setdefault(asin, []).append(r)

    # Merge requests into per-row tasks: row_id -> (set of attr names, list of requirements)
    tasks: dict[str, tuple[list[str], list[str]]] = {}
    warnings: list[dict[str, str]] = []

    for req in rejudge_requests:
        if not isinstance(req, dict):
            continue
        req_attrs = [a for a in (req.get("attributes") or []) if isinstance(a, str) and a in valid_attrs]
        if not req_attrs:
            warnings.append({"attribute": "-", "reason": "忽略无效的多模态核查请求（未指定有效属性）"})
            continue
        requirement = str(req.get("requirement") or "结合标题、五点描述与图片链接重新核查并解决分歧").strip()
        scope = str(req.get("scope") or "").strip().lower()
        explicit_rids = [str(x).strip() for x in (req.get("row_ids") or []) if str(x).strip()]
        explicit_asins = [str(x).strip().upper() for x in (req.get("asins") or []) if str(x).strip()]

        target_rows: list[dict[str, Any]] = []
        if explicit_rids or explicit_asins or scope == "explicit":
            seen: set[str] = set()
            for rid in explicit_rids:
                if rid in ev_by_id and rid not in seen:
                    seen.add(rid)
                    target_rows.append(ev_by_id[rid])
            for asin in explicit_asins:
                for er in ev_by_asin.get(asin, []):
                    if er["row_id"] not in seen:
                        seen.add(er["row_id"])
                        target_rows.append(er)
        elif scope == "all":
            target_rows = list(ev_rows)
        elif scope == "unknowns":
            for er in ev_rows:
                rattrs = er.get("attributes") or {}
                if any((rattrs.get(a) or {}).get("value") in ("", "未明确") for a in req_attrs):
                    target_rows.append(er)
        else:
            # Default: disagreements (round1/round2 disagree or round3 adjudicated)
            for er in ev_rows:
                rattrs = er.get("attributes") or {}
                if any(
                    (rattrs.get(a) or {}).get("agree") is False
                    or bool((rattrs.get(a) or {}).get("round3"))
                    for a in req_attrs
                ):
                    target_rows.append(er)

        for er in target_rows:
            rid = str(er["row_id"])
            rattrs = er.get("attributes") or {}
            # 方案A：若本轮同时带 value_maps，自动跳过已被用户明确映射的旧值（仅对非 explicit 范围生效）
            effective_attrs = []
            for a in req_attrs:
                if scope != "explicit" and skip_mapped_values and a in skip_mapped_values:
                    cur_val = str((rattrs.get(a) or {}).get("value") or "").strip()
                    if cur_val in skip_mapped_values[a]:
                        continue
                effective_attrs.append(a)
            if not effective_attrs:
                continue
            attr_list, req_list = tasks.setdefault(rid, ([], []))
            for a in effective_attrs:
                if a not in attr_list:
                    attr_list.append(a)
            scoped = f"【{'、'.join(effective_attrs)}】{requirement}"
            if scoped not in req_list:
                req_list.append(scoped)

    if not tasks:
        return [], warnings

    client = vision_client
    if client is None:
        from webui.step18_api import new_client
        client = new_client(config_values or {})

    total = len(tasks)
    if progress:
        progress(f"正在调用多模态模型（标题+五点+图片链接）逐行核查 {total} 个商品…")

    generated_edits: list[dict[str, Any]] = []
    done_count = 0

    dyn_limits = _compute_dynamic_text_limits(ev_rows, pad=200, hard_cap=8000)

    def _run_one(rid: str, attr_names: list[str], reqs: list[str]) -> tuple[str, list[dict[str, Any]], str]:
        erow = ev_by_id[rid]
        urls = list((erow.get("images") or {}).get("image_urls") or [])
        chunks = [
            attr_names[i:i + _REJUDGE_ATTR_CHUNK_SIZE]
            for i in range(0, len(attr_names), _REJUDGE_ATTR_CHUNK_SIZE)
        ]
        edits: list[dict[str, Any]] = []
        chunk_errs: list[str] = []
        for chunk_attrs in chunks:
            chunk_set = set(chunk_attrs)
            chunk_reqs = [r for r in reqs if any(a in r for a in chunk_set)] or reqs
            metas = [valid_attrs[a] for a in chunk_attrs]
            prompt = _build_multimodal_rejudge_prompt(
                erow, metas, "；".join(chunk_reqs), len(urls), text_limits=dyn_limits,
            )
            try:
                out = _call_vision_with_fallback(client, prompt, urls)
            except Exception as exc:
                chunk_errs.append(f"分片({chunk_attrs[0]}等{len(chunk_attrs)}项)调用失败: {exc}")
                continue
            if isinstance(out, str):
                out = extract_json_object(out) or {}
            if not isinstance(out, dict):
                chunk_errs.append(f"分片({chunk_attrs[0]}等{len(chunk_attrs)}项)返回非JSON")
                continue
            attrs_out = out.get("attributes") if isinstance(out.get("attributes"), dict) else out
            for aname in chunk_attrs:
                val_obj = attrs_out.get(aname)
                if isinstance(val_obj, dict):
                    new_val = cell_value(val_obj.get("value")).strip()
                    src = str(val_obj.get("source") or "标题+五点+图片").strip()
                    basis = str(val_obj.get("basis") or "标题+五点+图片综合核查").strip()
                elif isinstance(val_obj, str):
                    new_val = val_obj.strip()
                    src = "标题+五点+图片"
                    basis = "标题+五点+图片综合核查"
                else:
                    continue
                if new_val:
                    edits.append({
                        "row_id": rid,
                        "asin": erow.get("asin") or "",
                        "attribute": aname,
                        "value": new_val,
                        "source": src,
                        "reason": basis,
                        "_origin": "multimodal_rejudge",
                    })
        return rid, edits, "；".join(chunk_errs)

    with ThreadPoolExecutor(max_workers=min(6, max(1, total))) as pool:
        futs = {
            pool.submit(_run_one, rid, attr_names, reqs): rid
            for rid, (attr_names, reqs) in tasks.items()
        }
        for fut in as_completed(futs):
            rid = futs[fut]
            done_count += 1
            try:
                _, edits, err = fut.result()
                if err:
                    warnings.append({"attribute": "-", "reason": f"行 {rid} 多模态核查异常：{err}"})
                if edits:
                    generated_edits.extend(edits)
            except Exception as exc:
                warnings.append({"attribute": "-", "reason": f"行 {rid} 多模态核查失败：{exc}"})
            if progress and (done_count == total or done_count % 5 == 0):
                progress(f"多模态逐行核查进度：{done_count}/{total} 行（标题+五点+图片链接）…")

    return generated_edits, warnings


_ADVISE_BATCH_MAX_ATTRS = 10
_ADVISE_BATCH_MAX_UNIQUE = 180
_ADVISE_REQ_RE = re.compile(r"先给.*建议|不要改表|不改表|不生成修改预览|诊断建议|结构化建议|先帮我看看")
_APPLY_REQ_RE = re.compile(r"mode\s*必须为\s*apply|采纳以下建议|按上面执行|确认应用|执行逐行")


def _is_advise_only_request(msg: str) -> bool:
    s = str(msg or "").strip()
    if not s or _APPLY_REQ_RE.search(s):
        return False
    return bool(_ADVISE_REQ_RE.search(s))


def _partition_advise_attr_batches(
    attrs: list[dict[str, Any]],
    uvals_by_attr: dict[str, list[dict[str, Any]]],
    *,
    max_attrs: int = _ADVISE_BATCH_MAX_ATTRS,
    max_unique: int = _ADVISE_BATCH_MAX_UNIQUE,
) -> list[list[dict[str, Any]]]:
    batches: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    cur_u = 0
    for a in attrs:
        u_cnt = len(uvals_by_attr.get(a["name"]) or [])
        if cur and (len(cur) >= max_attrs or (cur_u + u_cnt > max_unique)):
            batches.append(cur)
            cur = []
            cur_u = 0
        cur.append(a)
        cur_u += u_cnt
    if cur:
        batches.append(cur)
    return batches


def _attach_suggestion_coverage(
    suggestions: list[dict[str, Any]],
    uvals_by_attr: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Compute exact unique-value coverage for each advise suggestion."""
    split_re = re.compile(r"[、，,/／+＋]+")
    for s in suggestions:
        attr = s.get("attribute") or ""
        uvals = uvals_by_attr.get(attr) or []
        vmaps = s.get("value_maps") if isinstance(s.get("value_maps"), dict) else {}
        froms = {str(k).strip() for k in vmaps.keys() if str(k).strip()}
        atoms: set[str] = {"未明确"}
        for tv in vmaps.values():
            ts = str(tv or "").strip()
            if not ts:
                continue
            atoms.add(ts)
            for part in split_re.split(ts):
                ps = part.strip()
                if ps:
                    atoms.add(ps)
        total = 0
        covered = 0
        uncovered: list[str] = []
        for u in uvals:
            val = str(u.get("value") or "").strip()
            if not val or val == "未明确":
                continue
            total += 1
            if not vmaps:
                uncovered.append(val)
                continue
            if val in froms or val in atoms:
                covered += 1
                continue
            parts = [p.strip() for p in split_re.split(val) if p.strip()]
            if parts and all(p in atoms for p in parts):
                covered += 1
            else:
                uncovered.append(val)
        s["coverage"] = {
            "covered": covered,
            "total": total,
            "uncovered_count": len(uncovered),
            "uncovered_sample": uncovered[:12],
        }
    return suggestions


def _normalize_dsh_suggestions(
    raw: Any,
    valid_attrs: set[str],
    *,
    uvals_by_attr: dict[str, list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Normalize advise-mode per-attribute suggestions; enforce one suggestion per attribute."""
    if not isinstance(raw, list):
        return []
    by_attr: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        attr = str(item.get("attribute") or item.get("name") or "").strip()
        if not attr or attr not in valid_attrs:
            continue
        text_parts: list[str] = []
        for key in ("text", "issue", "requirement", "reason", "action", "suggestion"):
            val = item.get(key)
            if isinstance(val, str) and val.strip() and val.strip() not in text_parts:
                text_parts.append(val.strip())
        text = "；".join(text_parts)
        maps: dict[str, str] = {}
        raw_atom_maps = item.get("atom_maps")
        if isinstance(raw_atom_maps, dict) and raw_atom_maps and uvals_by_attr and attr in uvals_by_attr:
            maps.update(_expand_atom_maps(uvals_by_attr[attr], raw_atom_maps))
        raw_maps = item.get("value_maps") if isinstance(item.get("value_maps"), dict) else (
            item.get("mappings") if isinstance(item.get("mappings"), dict) else {}
        )
        for old, new in raw_maps.items():
            if not isinstance(new, str):
                continue
            old_s = "" if str(old) == "(空)" else str(old).strip()
            new_s = new.strip()
            if old_s != new_s:
                maps[old_s] = new_s
        cell_edits: list[dict[str, str]] = []
        raw_edits = item.get("cell_edits")
        if isinstance(raw_edits, list):
            for ce in raw_edits:
                if not isinstance(ce, dict) or ce.get("value") is None:
                    continue
                ce_attr = str(ce.get("attribute") or attr).strip() or attr
                cell_edits.append({
                    "asin": str(ce.get("asin") or "").strip().upper(),
                    "row_id": str(ce.get("row_id") or "").strip(),
                    "attribute": ce_attr,
                    "value": str(ce.get("value") or "").strip(),
                    "reason": str(ce.get("reason") or "").strip()[:300],
                })
        rejudge = [
            dict(r) for r in (item.get("rejudge_requests") or [])
            if isinstance(r, dict)
        ] if isinstance(item.get("rejudge_requests"), list) else []
        if attr in by_attr:
            cur = by_attr[attr]
            if text and text not in cur["text"]:
                cur["text"] = (cur["text"] + "；" + text).strip("；")
            cur["value_maps"].update(maps)
            cur["cell_edits"].extend(cell_edits)
            cur["rejudge_requests"].extend(rejudge)
            continue
        by_attr[attr] = {
            "attribute": attr,
            "text": text or "建议按标准化规则调整该属性取值。",
            "value_maps": maps,
            "cell_edits": cell_edits,
            "rejudge_requests": rejudge,
        }
        order.append(attr)
    return [by_attr[a] for a in order]


def compile_dsh_proposal(
    workspace: Workspace,
    current: dict[str, Any],
    user_message: str,
    parsed_response: dict[str, Any],
    *,
    job_id: str | None = None,
) -> dict[str, Any]:
    """Compile structured multi-attribute JSON from `dsh` into a Workspace proposal with before/after unique diff."""
    reply = str(parsed_response.get("reply") or "").strip()
    raw_atom_maps = parsed_response.get("atom_maps")
    raw_value_maps = parsed_response.get("value_maps")
    raw_cell_edits = parsed_response.get("cell_edits")
    raw_delete_rows = parsed_response.get("delete_rows")

    valid_attrs = {a["name"] for a in current.get("attributes") or []}
    rows = current.get("rows") or []
    # 先将 atom_maps 确定性展开并合入 value_maps（显式 value_maps 优先覆盖）
    if isinstance(raw_atom_maps, dict) and raw_atom_maps:
        merged_vmaps: dict[str, dict[str, str]] = {}
        for aname, amap in raw_atom_maps.items():
            if aname in valid_attrs and isinstance(amap, dict) and amap:
                expanded = _expand_atom_maps(_unique_value_counts(rows, aname), amap)
                if expanded:
                    merged_vmaps[aname] = expanded
        if isinstance(raw_value_maps, dict):
            for aname, vmap in raw_value_maps.items():
                if isinstance(vmap, dict):
                    merged_vmaps.setdefault(aname, {}).update(vmap)
        raw_value_maps = merged_vmaps
    row_by_id = {r["id"]: r for r in rows}
    rows_by_asin: dict[str, list[dict]] = {}
    for r in rows:
        asin = _extract_asin(r.get("input") or {})
        if asin:
            rows_by_asin.setdefault(asin.upper(), []).append(r)

    after = copy.deepcopy(current)
    after_by_id = {r["id"]: r for r in after["rows"]}
    warnings: list[dict[str, str]] = []
    affected_attrs: list[str] = []
    applied_value_maps: dict[str, dict[str, str]] = {}
    cell_preview: list[dict[str, str]] = []

    def _mark_attr(name: str) -> None:
        if name not in affected_attrs:
            affected_attrs.append(name)

    # 1. Batch value_maps across multiple or all attributes
    if isinstance(raw_value_maps, dict):
        for attr_name, mapping in raw_value_maps.items():
            if attr_name not in valid_attrs:
                warnings.append({"attribute": str(attr_name), "reason": f"忽略未知属性：{attr_name}"})
                continue
            if not isinstance(mapping, dict) or not mapping:
                continue
            clean_map: dict[str, str] = {}
            for old_k, new_v in mapping.items():
                if not isinstance(new_v, str):
                    continue
                old_s = "" if str(old_k) == "(空)" else str(old_k).strip()
                new_s = new_v.strip()
                if old_s == new_s:
                    continue
                clean_map[old_s] = new_s
            if not clean_map:
                continue
            matched_any = False
            for r in after["rows"]:
                cur_val = cell_value((r["attributes"].get(attr_name) or {}).get("value")).strip()
                if cur_val in clean_map:
                    target_val = clean_map[cur_val]
                    if target_val != cur_val:
                        r["attributes"][attr_name] = {
                            "value": target_val,
                            "source": "DeepSeek CLI对话",
                            "basis": f"对话标准化：{cur_val or '(空)'} → {target_val or '(空)'}",
                        }
                        matched_any = True
            if matched_any:
                _mark_attr(attr_name)
                applied_value_maps[attr_name] = clean_map
            else:
                warnings.append({"attribute": attr_name, "reason": "映射中的旧取值未命中当前数据"})

    # 2. Targeted cell_edits (by row_id or ASIN)
    if isinstance(raw_cell_edits, list):
        for item in raw_cell_edits:
            if not isinstance(item, dict):
                continue
            attr_name = str(item.get("attribute") or "").strip()
            if attr_name not in valid_attrs:
                warnings.append({"attribute": attr_name or "-", "reason": f"忽略未知属性单元格修改：{attr_name}"})
                continue
            new_val = str(item.get("value") if item.get("value") is not None else "").strip()
            reason = str(item.get("reason") or "对话定向修改").strip()
            targets: list[dict] = []
            rid = str(item.get("row_id") or "").strip()
            asin = str(item.get("asin") or "").strip().upper()
            if rid and rid in after_by_id:
                targets = [after_by_id[rid]]
            elif asin and asin in rows_by_asin:
                targets = [after_by_id[r["id"]] for r in rows_by_asin[asin] if r["id"] in after_by_id]
            else:
                warnings.append({"attribute": attr_name, "reason": f"未找到对应商品行：{rid or asin}"})
                continue
            for trow in targets:
                cur_val = cell_value((trow["attributes"].get(attr_name) or {}).get("value")).strip()
                if cur_val != new_val:
                    # 用户口径（2026-12-25）：某个旧值已被 value_maps 明确指定目标时，
                    # 多模态重判不得覆盖它。重判独立成轮后通常不会同时出现两个字段；
                    # 这里再留一道确定性防线，防手工/旧接口把两者拼在同一轮。
                    # 这里 trow 可能刚被 value_maps 改过；冲突判断要用映射前
                    # 的原始值，才能找到“旧值→映射目标”这条明确映射。
                    before_row = row_by_id.get(trow["id"]) or {}
                    before_val = cell_value(
                        (before_row.get("attributes") or {}).get(attr_name, {}).get("value")
                    ).strip()
                    mapped_target = (applied_value_maps.get(attr_name) or {}).get(before_val)
                    if (str(item.get("_origin") or "") == "multimodal_rejudge"
                            and mapped_target is not None and mapped_target != new_val):
                        warnings.append({
                            "attribute": attr_name,
                            "reason": (
                                f"重判结果「{new_val}」与已采纳的 value_maps "
                                f"「{cur_val}→{mapped_target}」冲突，已保留映射目标"
                            ),
                        })
                        continue
                    trow["attributes"][attr_name] = {
                        "value": new_val,
                        "source": str(item.get("source") or "DeepSeek CLI对话").strip(),
                        "basis": reason,
                    }
                    _mark_attr(attr_name)

    # 3. Optional delete_rows (by row_id or ASIN)
    deleted_ids: set[str] = set()
    if isinstance(raw_delete_rows, list) and raw_delete_rows:
        for ref in raw_delete_rows:
            key = str(ref or "").strip()
            if not key:
                continue
            if key in row_by_id:
                deleted_ids.add(key)
            elif key.upper() in rows_by_asin:
                for r in rows_by_asin[key.upper()]:
                    deleted_ids.add(r["id"])
            else:
                warnings.append({"attribute": "-", "reason": f"未找到待删除商品：{key}"})
        if deleted_ids:
            if len(deleted_ids) >= len(after["rows"]):
                raise ValueError("不能删除全部商品行，至少需保留 1 行")
            after["rows"] = [r for r in after["rows"] if r["id"] not in deleted_ids]

    # Build cell preview list for Excel grid inline diff highlighting
    after_row_map = {r["id"]: r for r in after["rows"]}
    for brow in current["rows"]:
        rid = brow["id"]
        if rid not in after_row_map:
            continue
        arow = after_row_map[rid]
        asin = _extract_asin(brow.get("input") or {})
        for attr_name in affected_attrs:
            bval = cell_value((brow["attributes"].get(attr_name) or {}).get("value")).strip()
            aval = cell_value((arow["attributes"].get(attr_name) or {}).get("value")).strip()
            if bval != aval:
                cell_preview.append({
                    "row_id": rid,
                    "asin": asin,
                    "attribute": attr_name,
                    "before": bval,
                    "after": aval,
                })

    deleted_rows_info = [
        {"row_id": rid, "asin": _extract_asin((row_by_id[rid].get("input") or {}))}
        for rid in sorted(deleted_ids)
    ]

    if not cell_preview and not deleted_ids:
        return {
            "reply": reply or "本轮未产生需要修改的单元格。",
            "proposal": None,
            "unique_value_diff": [],
            "cell_preview": [],
            "deleted_rows": [],
            "warnings": warnings,
            "changed_cells": 0,
            "changed_rows": 0,
        }

    if affected_attrs:
        workspace._update_vocabulary(after, applied_value_maps or None, set(affected_attrs))

    unique_value_diff = build_unique_value_diff(
        current,
        after,
        affected_attrs if not deleted_ids else None,
    )
    op: dict[str, Any] = {
        "kind": "dsh_chat",
        "requirement": user_message.strip()[:2000],
        "selection": {"attributes": affected_attrs},
        "plan": (
            [{"type": "归类", "attributes": list(applied_value_maps), "mappings": applied_value_maps}]
            if applied_value_maps else []
        ),
        "warnings": warnings,
        "reply": reply,
    }
    if job_id:
        op["job_id"] = job_id

    scope = None if deleted_ids else ({r["id"] for r in current["rows"]}, set(affected_attrs))
    proposal_summary = workspace._save_proposal(current, after, op, scope=scope)
    proposal_summary["reply"] = reply
    proposal_summary["unique_value_diff"] = unique_value_diff
    proposal_summary["cell_preview"] = cell_preview
    proposal_summary["deleted_rows"] = deleted_rows_info
    proposal_summary["affected_attributes"] = affected_attrs

    return {
        "reply": reply or f"已生成预览：涉及 {len(affected_attrs)} 个属性，共 {len(cell_preview)} 格变更。",
        "proposal": proposal_summary,
        "unique_value_diff": unique_value_diff,
        "cell_preview": cell_preview,
        "deleted_rows": deleted_rows_info,
        "warnings": warnings,
        "changed_cells": len(cell_preview),
        "changed_rows": len(deleted_ids),
    }


def _mark_s18_suggestions_adopted(
    messages: list[dict[str, Any]],
    marks: list[Any],
    ts: str,
    *,
    adoption_stage: str | None = None,
) -> list[dict[str, Any]]:
    """Persist adopted flags (and edited text/mappings) on previous advise-mode suggestions."""
    marks_by_key: dict[tuple[int, int], dict[str, Any]] = {}
    for mk in marks or []:
        if not isinstance(mk, dict):
            continue
        try:
            ti = int(mk.get("turn"))
            si = int(mk.get("suggestion"))
        except (TypeError, ValueError):
            continue
        marks_by_key[(ti, si)] = mk
    if not marks_by_key:
        return [dict(m) if isinstance(m, dict) else m for m in messages]
    out: list[dict[str, Any]] = []
    for ti, m in enumerate(messages):
        if not isinstance(m, dict):
            out.append(m)
            continue
        mm = dict(m)
        sugs = mm.get("suggestions")
        if m.get("role") == "assistant" and isinstance(sugs, list):
            new_sugs = []
            changed = False
            for si, s in enumerate(sugs):
                mk = marks_by_key.get((ti, si))
                if mk is None or not isinstance(s, dict):
                    new_sugs.append(s)
                    continue
                sn = dict(s)
                sn["adopted"] = True
                sn["adopted_at"] = ts
                if adoption_stage:
                    sn["adoption_stage"] = adoption_stage
                if isinstance(mk.get("text"), str):
                    sn["text"] = mk["text"].strip()
                raw_maps = mk.get("value_maps")
                if isinstance(raw_maps, dict):
                    maps: dict[str, str] = {}
                    for k, v in raw_maps.items():
                        if isinstance(v, str):
                            maps["" if str(k) == "(空)" else str(k).strip()] = v.strip()
                    sn["value_maps"] = maps
                raw_ce = mk.get("cell_edits")
                if isinstance(raw_ce, list):
                    ce_out = []
                    for ce in raw_ce:
                        if not isinstance(ce, dict) or ce.get("value") is None:
                            continue
                        ce_out.append({
                            "asin": str(ce.get("asin") or "").strip().upper(),
                            "row_id": str(ce.get("row_id") or "").strip(),
                            "attribute": str(ce.get("attribute") or sn.get("attribute") or "").strip(),
                            "value": str(ce.get("value") or "").strip(),
                            "reason": str(ce.get("reason") or "").strip()[:300],
                        })
                    sn["cell_edits"] = ce_out
                if isinstance(mk.get("rejudge_requests"), list):
                    sn["rejudge_requests"] = [dict(r) for r in mk["rejudge_requests"] if isinstance(r, dict)]
                new_sugs.append(sn)
                changed = True
            if changed:
                mm["suggestions"] = new_sugs
        out.append(mm)
    return out


def select_rejudge_rows(workspace, current, selected_attrs, rejudge_values, adopt_marks):
    if (not isinstance(selected_attrs, list) or len(selected_attrs) != 1
            or not isinstance(selected_attrs[0], str) or not rejudge_values or adopt_marks):
        raise ValueError("请指定一个属性及待复核的原值")
    name = selected_attrs[0]
    _, rows = workspace.select(current, {"attributes": selected_attrs, "values": {name: rejudge_values}})
    if {r["attributes"][name]["value"] for r in rows} != set(rejudge_values):
        raise ValueError("部分待复核原值已变化，请刷新表格重新选择")
    return name, rows


def run_dsh_chat_turn(
    workspace: Workspace,
    user_message: str,
    *,
    expected_version: str,
    selected_attrs: list[str] | None = None,
    rejudge_values: list[str] | None = None,
    std_plan: dict | None = None,
    adopt_marks: list[dict[str, Any]] | None = None,
    config_values: dict | None = None,
    job_id: str | None = None,
    progress: Callable[[str], None] | None = None,
    runner: Callable[..., dict[str, Any]] | None = None,
    vision_client: Any = None,
) -> dict[str, Any]:
    """Execute one conversational standardization turn via DeepSeek Harness CLI."""
    msg = str(user_message or "").strip()
    if not msg:
        raise ValueError("请输入标准化对话指令")
    # 批量采纳建议时可携带多条结构化建议（见 start_dsh_chat 注释）。
    if len(msg) > 200000:
        raise ValueError("对话内容过长（最多 200000 字）")

    current = workspace.open()
    workspace._fresh(current, expected_version)
    chat_state = load_dsh_chat_state(workspace)
    start_generation = int(chat_state.get("generation") or 0)
    session_id = chat_state.get("session_id") or None

    if rejudge_values is not None:
        # The panel has already specified an exact selection. No CLI planning
        # or full evidence dump is needed, and a model cannot widen the scope.
        name, selected_rows = select_rejudge_rows(workspace, current, selected_attrs, rejudge_values, adopt_marks)
        if progress:
            progress(f"正在整理「{name}」的填写说明、步骤17各轮标注和商品资料")
        scoped = {**current, "rows": selected_rows,
                  "attributes": [a for a in current["attributes"] if a["name"] == name]}
        evidence_bundle = _evidence_rows(workspace, scoped, infer_market(workspace.cat, config_values))
        cli_res = {}
        parsed = {"mode": "apply", "rejudge_requests": [{
            "attributes": selected_attrs, "row_ids": [r["id"] for r in selected_rows],
            "scope": "explicit", "requirement": "按本属性填写说明核对各轮分歧，以本商品原文和图片为准",
        }]}
    else:
        if progress:
            progress("正在整理全量属性、步骤17各轮标注及图文证据，准备调用 DeepSeek Harness CLI…")
        evidence_path, evidence_bundle = write_dsh_evidence_snapshot(
            workspace, current, std_plan=std_plan, config_values=config_values,
        )
        invoke_fn = runner or invoke_dsh
        all_attrs = list(current.get("attributes") or [])
        uvals_for_batch = {a["name"]: _unique_value_counts(current.get("rows") or [], a["name"]) for a in all_attrs}
        total_uvals = sum(len(v) for v in uvals_for_batch.values())
        use_batched_advise = (
            _is_advise_only_request(msg)
            and (len(all_attrs) > _ADVISE_BATCH_MAX_ATTRS or total_uvals > _ADVISE_BATCH_MAX_UNIQUE)
        )
        if use_batched_advise:
            attr_batches = _partition_advise_attr_batches(all_attrs, uvals_for_batch)
            merged_sugs: list[dict[str, Any]] = []
            batch_replies: list[str] = []
            last_sid = session_id or ""
            for bi, b_attrs in enumerate(attr_batches, 1):
                if int(load_dsh_chat_state(workspace).get("generation") or 0) != start_generation:
                    break
                b_names = [a["name"] for a in b_attrs]
                if progress:
                    preview_names = "、".join(b_names[:3]) + (f"等{len(b_names)}个属性" if len(b_names) > 3 else "")
                    progress(f"正在分批生成标准化建议：第 {bi}/{len(attr_batches)} 批（{preview_names}）…")
                batch_state = {**current, "attributes": b_attrs}
                batch_msg = (
                    f"{msg}\n\n【本批仅聚焦以下 {len(b_names)} 个属性，必须逐个覆盖其全部唯一值，禁止跳过长尾值】："
                    + "、".join(b_names)
                )
                b_prompt = _build_dsh_prompt(
                    batch_state, batch_msg, selected_attrs=b_names, std_plan=std_plan, is_followup=False,
                    evidence_path=evidence_path, evidence_bundle=evidence_bundle,
                )
                b_res = invoke_fn(b_prompt, session_id=None, cwd=workspace.root, config_values=config_values)
                if b_res.get("session_id"):
                    last_sid = str(b_res.get("session_id"))
                b_parsed = extract_json_object(str(b_res.get("text") or "").strip())
                if isinstance(b_parsed, dict):
                    b_sugs = b_parsed.get("suggestions")
                    if isinstance(b_sugs, list):
                        merged_sugs.extend(b_sugs)
                    rtxt = str(b_parsed.get("reply") or "").strip()
                    if rtxt:
                        batch_replies.append(rtxt)
            cli_res = {"session_id": last_sid, "text": ""}
            parsed = {
                "mode": "advise",
                "reply": (
                    f"已按 {len(attr_batches)} 批完成全表 {len(all_attrs)} 个属性的标准化诊断建议（共 {len(merged_sugs)} 条属性建议）。"
                    + (f"\n摘要：{'；'.join(batch_replies[:3])}" if batch_replies else "")
                ),
                "suggestions": merged_sugs,
            }
        else:
            prompt = _build_dsh_prompt(
                current, msg, selected_attrs=selected_attrs, std_plan=std_plan, is_followup=bool(session_id),
                evidence_path=evidence_path, evidence_bundle=evidence_bundle,
            )
            cli_res = invoke_fn(prompt, session_id=session_id, cwd=workspace.root, config_values=config_values)
            parsed = extract_json_object(str(cli_res.get("text") or "").strip())
    new_session_id = str(cli_res.get("session_id") or session_id or "")
    raw_text = str(cli_res.get("text") or "").strip()

    def _reset_response() -> dict[str, Any]:
        latest = load_dsh_chat_state(workspace)
        return {
            "discarded_by_reset": True,
            "reply": "会话已重置，本次后台任务结果已丢弃。",
            "proposal": None,
            "unique_value_diff": [],
            "cell_preview": [],
            "deleted_rows": [],
            "warnings": [],
            "changed_cells": 0,
            "changed_rows": 0,
            "session_id": latest.get("session_id") or "",
            "messages": latest.get("messages") or [],
        }

    # O2: 在进入多模态重判与写入 proposal 之前先校验 generation，避免白跑视觉调用和产生孤立 proposal
    if int(load_dsh_chat_state(workspace).get("generation") or 0) != start_generation:
        return _reset_response()

    if progress and rejudge_values is None:
        progress("正在解析 DeepSeek Harness CLI 返回并计算改动前后唯一值…")

    mode = "advise"
    rejudge_only = False
    valid_attrs = {a["name"] for a in current.get("attributes") or []}
    if parsed is None:
        compiled = {
            "reply": raw_text or "DeepSeek Harness CLI 未返回可解析的 JSON，请重试或补充要求。",
            "proposal": None,
            "unique_value_diff": [],
            "cell_preview": [],
            "deleted_rows": [],
            "warnings": [{"attribute": "-", "reason": "返回文本非 JSON，未生成修改预览"}],
            "changed_cells": 0,
            "changed_rows": 0,
            "suggestions": [],
        }
    else:
        raw_mode = str(parsed.get("mode") or "").strip().lower()
        has_changes_payload = any(
            parsed.get(k) for k in ("atom_maps", "value_maps", "cell_edits", "rejudge_requests", "delete_rows")
        )
        if raw_mode in ("advise", "apply"):
            mode = raw_mode
        elif raw_mode:
            # 未知 mode 按安全方向处理：只给建议、不生成修改预览。
            mode = "advise"
        else:
            # 向后兼容旧版模型/脚本返回：未带 mode 但带有修改字段时视为 apply。
            mode = "apply" if has_changes_payload else "advise"

        if mode == "advise":
            # 两阶段第一轮：只输出建议，强制忽略模型误带的修改字段，不生成 proposal。
            uvals_by_attr = {a["name"]: _unique_value_counts(current.get("rows") or [], a["name"]) for a in current.get("attributes") or []}
            suggestions = _normalize_dsh_suggestions(parsed.get("suggestions"), valid_attrs, uvals_by_attr=uvals_by_attr)
            suggestions = _attach_suggestion_coverage(suggestions, uvals_by_attr)
            compiled = {
                "reply": str(parsed.get("reply") or raw_text or "当前先给出建议，未修改表格；如需执行请回复确认。").strip(),
                "proposal": None,
                "unique_value_diff": [],
                "cell_preview": [],
                "deleted_rows": [],
                "warnings": [],
                "changed_cells": 0,
                "changed_rows": 0,
                "suggestions": suggestions,
            }
        else:
            extra_warnings: list[dict[str, str]] = []
            rejudge_edits: list[dict[str, Any]] = []
            rejudge_reqs = parsed.get("rejudge_requests")
            has_user_maps = bool(
                parsed.get("atom_maps")
                or parsed.get("value_maps")
                or parsed.get("cell_edits")
                or parsed.get("delete_rows")
            )
            if isinstance(rejudge_reqs, list) and rejudge_reqs:
                # 收集用户本轮已明确指定映射的旧值，重判自动跳过这些行，避免浪费多模态调用或与映射打架
                skip_mapped: dict[str, set[str]] = {}
                raw_vm = parsed.get("value_maps")
                if isinstance(raw_vm, dict):
                    for aname, mp in raw_vm.items():
                        if isinstance(mp, dict):
                            keys = {str(k or "").strip() for k, v in mp.items() if str(k or "").strip() != str(v or "").strip()}
                            if keys:
                                skip_mapped[str(aname)] = keys
                rejudge_edits, extra_warnings = _execute_multimodal_rejudge(
                    current,
                    rejudge_reqs,
                    evidence_bundle=evidence_bundle,
                    config_values=config_values,
                    progress=progress,
                    vision_client=vision_client,
                    skip_mapped_values=skip_mapped or None,
                )
                if int(load_dsh_chat_state(workspace).get("generation") or 0) != start_generation:
                    return _reset_response()
                if not has_user_maps:
                    # 仅勾了逐行多模态复核（可跨多个属性批量先重判）：生成纯重判预览，不锁定后续映射采纳
                    rejudge_only = True
                    if rejudge_values is not None:
                        if not rejudge_edits:
                            raise ValueError("所选商品均未返回有效判定，已保留原值。请检查模型设置和服务状态。")
                        reply = f"「{name}」共复核 {len(selected_rows)} 行，已返回 {len(rejudge_edits)} 行判定。"
                        if len(rejudge_edits) < len(selected_rows):
                            reply += "未返回判定的行保留原值。"
                    else:
                        reply = f"已完成 {len(rejudge_edits)} 项逐行多模态复核（未修改映射）。请先核对本次复核结果，确认后再应用映射。"
                    parsed = {
                        "mode": "apply",
                        "reply": reply,
                        "value_maps": {},
                        "cell_edits": rejudge_edits,
                        "delete_rows": [],
                        "rejudge_requests": [],
                    }
                else:
                    # 方案A：同轮同时采纳了映射与逐行复核 → 保留用户的全部 value_maps/cell_edits，
                    # 并把非冲突的逐行复核结果合并到同一份预览中（compile_dsh_proposal 内置冲突保护）。
                    merged_edits = list(parsed.get("cell_edits") or []) + list(rejudge_edits)
                    parsed = {
                        **parsed,
                        "mode": "apply",
                        "cell_edits": merged_edits,
                        "rejudge_requests": [],
                    }
            compiled = compile_dsh_proposal(workspace, current, msg, parsed, job_id=job_id)
            if rejudge_edits:
                by_row = {r["row_id"]: r["attributes"] for r in (evidence_bundle or {}).get("rows") or []}
                reasons = {(e["row_id"], e["attribute"]): e["reason"] for e in rejudge_edits}
                for change in compiled["cell_preview"]:
                    rid, attr = change["row_id"], change["attribute"]
                    if (rid, attr) in reasons:
                        if rid in by_row and attr in by_row[rid]:
                            change["step17_rounds"] = round_summary(by_row[rid][attr])
                        change["rejudge_basis"] = reasons[rid, attr]
            compiled.setdefault("suggestions", [])
            if extra_warnings:
                compiled["warnings"] = [*(compiled.get("warnings") or []), *extra_warnings]

    now = stamp()
    new_pid = (compiled["proposal"] or {}).get("id") or ""
    path = workspace.store / _DSH_CHAT_FILENAME
    with spec_lock(workspace.store):
        latest_chat = load_dsh_chat_state(workspace)
        if int(latest_chat.get("generation") or 0) != start_generation:
            return _reset_response()
        messages = list(latest_chat.get("messages") or [])
        if mode == "apply" and isinstance(adopt_marks, list) and adopt_marks:
            messages = _mark_s18_suggestions_adopted(
                messages,
                adopt_marks,
                now,
                adoption_stage="rejudge_only" if rejudge_only else None,
            )
        messages.append({"role": "user", "text": msg, "ts": now})
        messages.append({
            "role": "assistant",
            "mode": mode,
            "text": compiled["reply"],
            "suggestions": compiled.get("suggestions") or [],
            "ts": now,
            "proposal_id": new_pid,
            "changed_cells": compiled["changed_cells"],
            "changed_rows": compiled["changed_rows"],
            "affected_attributes": [d["attribute"] for d in compiled["unique_value_diff"]],
            "unique_value_diff": compiled["unique_value_diff"],
            "cell_preview": compiled["cell_preview"][:120],
            "deleted_rows": compiled["deleted_rows"][:50],
        })
        payload = {
            "generation": start_generation,
            "session_id": new_session_id,
            "messages": messages[-_MAX_CHAT_HISTORY:],
            "pending_proposal_id": new_pid,
            "updated_at": stamp(),
        }
        write_json_atomic(path, payload)

    result = dict(compiled)
    result["session_id"] = new_session_id
    result["mode"] = mode
    result["usage"] = cli_res.get("usage") or {}
    result["messages"] = messages[-_MAX_CHAT_HISTORY:]
    if compiled["proposal"]:
        # Expose top-level proposal fields so existing job_status / preview UI works seamlessly
        result["id"] = compiled["proposal"]["id"]
        result["base_version"] = compiled["proposal"]["base_version"]
        result["patches"] = compiled["proposal"]["patches"]
        result["selection"] = compiled["proposal"].get("selection")
    return result
