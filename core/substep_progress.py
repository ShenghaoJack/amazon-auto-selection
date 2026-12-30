# -*- coding: utf-8 -*-
"""步骤 19（新老品四维分析）与步骤 20（VOC 评论分析）子步骤实时进度落盘与产物归属单一真源。

设计原则：
- 仅跟踪 19.1–19.7 与 20.1–20.8（14.1–14.6 沿用既有独立扩搜分支状态 SubtaskStateStore）；
- 状态文件原子落盘于各主步骤目录内的 `substep_state.json`（不进入前端用户产物列表）；
- 子步骤的产物匹配规则集中定义于此，供 WebUI 卡片产物计数徽标与点击展开明细共用，确保口径一致；
- 对没有 `substep_state.json` 的历史已完成类目，根据主步骤状态与已落盘文件安全推导展示状态。
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import time
from typing import Any, Iterator

from tools.attr_stability.spec_io import write_json_atomic

STATE_FILENAME = "substep_state.json"
VALID_STATUSES = ("PENDING", "RUNNING", "DONE", "SKIP", "FAILED", "INTERRUPTED")

STEP_DIRS: dict[int, str] = {
    19: "19_新老品四维分析",
    20: "19_VOC报告",
}

_BOOK19 = ("新老品四维分析.xlsx", "innovation.json")
_RAW = "1_采集原始数据/"
_FAST = "极速对齐分析/"
_CHAIN = "2_需求机会链/"
_ALIGNED = _FAST + "*_极速痛点好评对齐报告.xlsx"
_OPPORTUNITY = _FAST + "*_VOC全量分析与机会方案总表.xlsx"

# 单一真源：每个子步骤的 ID、标题、产物匹配模式（相对于步骤目录，支持文件名段内 `*` 通配）。
SUBSTEP_SPECS: dict[int, tuple[dict[str, Any], ...]] = {
    19: (
        {
            "id": "19.1",
            "title": "读取月表与分龄",
            "patterns": _BOOK19,
        },
        {
            "id": "19.2",
            "title": "匹配历史 BSR",
            "patterns": ("innovation.json", "summary.json"),
        },
        {
            "id": "19.3",
            "title": "评估新品成长",
            "patterns": _BOOK19,
        },
        {
            "id": "19.4",
            "title": "分析四维差异",
            "patterns": _BOOK19,
        },
        {
            "id": "19.5",
            "title": "分析品牌演进",
            "patterns": _BOOK19,
        },
        {
            "id": "19.6",
            "title": "AI 定向核验",
            "patterns": (*_BOOK19, "summary.json", "ai_peer_verify_cache.json"),
            "optional": True,
        },
        {
            "id": "19.7",
            "title": "导出分析与候选",
            "patterns": (*_BOOK19, "summary.json", "voc_candidates.json"),
        },
    ),
    20: (
        {
            "id": "20.1",
            "title": "采集父体评论",
            "patterns": (
                "采集审计.csv",
                _RAW + "pangolinfo_raw.jsonl",
                _RAW + "pangolinfo_reviews.jsonl",
                _RAW + "sellersprite_raw.jsonl",
                _RAW + "sellersprite_reviews.jsonl",
                _RAW + "ASIN重定向记录.json",
                _RAW + "采集补试队列.json",
                _RAW + "采集来源阶段.json",
                _RAW + "MCP完整调用回执.jsonl",
            ),
        },
        {
            "id": "20.2",
            "title": "去重与变体准入",
            "patterns": (
                "去重审计.csv",
                "ASIN缺失评论明细.csv",
                "ASIN跨源补抓任务.json",
                "ASIN跨源补抓结果.json",
                _RAW + "评论准入.json",
                _RAW + "评论准入排除记录.csv",
                _RAW + "排除评论原文.json",
                _RAW + "归属补采记录.json",
                _CHAIN + "评论准入.json",
                _CHAIN + "评论准入排除记录.csv",
                _CHAIN + "排除评论原文.json",
                _CHAIN + "归属待核记录.csv",
            ),
        },
        {
            "id": "20.3",
            "title": "提取痛点与好评",
            "patterns": (
                _ALIGNED,
                _FAST + "extract_batches_cache.jsonl",
                _CHAIN + "方面证据.csv",
                _CHAIN + "变体提取分组.json",
                _CHAIN + "实体与变体关联明细.csv",
            ),
        },
        {
            "id": "20.4",
            "title": "同义归并与分类",
            "patterns": (
                _ALIGNED,
                _FAST + "极速痛点好评对齐结果.json",
                _FAST + "分类结果.json",
                _CHAIN + "分类结果.json",
                _CHAIN + "逐条评论分类.csv",
                _CHAIN + "属性分类汇总.csv",
                _CHAIN + "功能大类.csv",
                _FAST + "consolidate_stageA_cache.jsonl",
                _FAST + "consolidate_stageB_cache.jsonl",
                _FAST + "judge_cache.jsonl",
            ),
        },
        {
            "id": "20.5",
            "title": "核查需求与解法",
            "patterns": (
                _OPPORTUNITY,
                _FAST + "chain_attr_map_cache.jsonl",
                _CHAIN + "候选Need.csv",
                _CHAIN + "已有解法与解决程度.csv",
                _CHAIN + "步骤18功能属性证据.csv",
                _CHAIN + "已查商品.csv",
                _CHAIN + "步骤18关联来源.json",
                _CHAIN + "Need跨变体归并组.csv",
            ),
            "optional": True,
        },
        {
            "id": "20.6",
            "title": "生成机会与方案",
            "patterns": (
                _OPPORTUNITY,
                _FAST + "需求机会与方案链.json",
                _FAST + "极速对齐摘要.json",
                _CHAIN + "chain.json",
                _CHAIN + "需求机会链摘要.json",
                _CHAIN + "Open与待验证方案.csv",
                _CHAIN + "待验证方案.csv",
                _CHAIN + "Open需求准入.csv",
                _CHAIN + "变体Need完整机会链.csv",
                _FAST + "chain_synth_cache.jsonl",
            ),
            "optional": True,
        },
        {
            "id": "20.7",
            "title": "生成兼容主标签",
            "patterns": ("分析明细.jsonl", "规范化标签.json"),
            "optional": True,
        },
        {
            "id": "20.8",
            "title": "汇总报告与校验",
            "patterns": (
                "*-VOC报告.xlsx",
                _ALIGNED,
                _FAST + "极速痛点好评对齐结果.json",
                _FAST + "极速对齐摘要.json",
                _FAST + "外部接口推送记录.json",
                "评分汇总.csv",
                "VOC流水线摘要.json",
                "校验结果.json",
            ),
        },
    ),
}

_SPEC_BY_ID: dict[str, tuple[int, dict[str, Any]]] = {
    spec["id"]: (step_num, spec)
    for step_num, specs in SUBSTEP_SPECS.items()
    for spec in specs
}

_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}


def _lock_for(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[key] = lock
        return lock


def _now_ts() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def is_tracked_substep_id(raw: str) -> bool:
    return str(raw or "").strip() in _SPEC_BY_ID


def substep_parent(substep_id: str) -> int | None:
    item = _SPEC_BY_ID.get(str(substep_id or "").strip())
    return item[0] if item else None


def substep_patterns(substep_id: str) -> tuple[str, ...]:
    item = _SPEC_BY_ID.get(str(substep_id or "").strip())
    return tuple(item[1]["patterns"]) if item else ()


def _match_pattern(relative_in_step: str, pattern: str) -> bool:
    if "*" not in pattern:
        return relative_in_step == pattern
    prefix, suffix = pattern.split("*", 1)
    if not (relative_in_step.startswith(prefix) and relative_in_step.endswith(suffix)):
        return False
    middle = relative_in_step[len(prefix): len(relative_in_step) - len(suffix) if suffix else None]
    return "/" not in middle


def filter_substep_files(files: list[dict[str, Any]], substep_id: str) -> list[dict[str, Any]]:
    """按子步骤产物模式从主步骤文件清单中筛选出属于该子步骤的文件项。"""
    patterns = substep_patterns(substep_id)
    if not patterns:
        return []
    matched: list[dict[str, Any]] = []
    for row in files or []:
        name = str((row or {}).get("name") or "").replace("\\", "/")
        if not name or name.endswith("/" + STATE_FILENAME) or name == STATE_FILENAME:
            continue
        parts = name.split("/", 1)
        rel = parts[1] if len(parts) == 2 else name
        if any(_match_pattern(rel, pat) for pat in patterns):
            matched.append(row)
    return matched


class SubstepTracker:
    """主步骤内部各子步骤实时进度记录器（线程安全、原子落盘、失败不阻断业务）。"""

    def __init__(self, step_dir: str | Path, step_num: int) -> None:
        self.step_dir = Path(step_dir)
        self.step_num = int(step_num)
        self.path = self.step_dir / STATE_FILENAME
        self._specs = SUBSTEP_SPECS.get(self.step_num, ())
        self._lock = _lock_for(self.path)
        self._mono_starts: dict[str, float] = {}
        self._state: dict[str, Any] = {
            "step": self.step_num,
            "run_started_at": "",
            "updated_at": "",
            "substeps": {},
        }

    def _flush(self) -> None:
        try:
            self.step_dir.mkdir(parents=True, exist_ok=True)
            write_json_atomic(self.path, self._state)
        except OSError:
            # 进度状态属于辅助展示，落盘异常不阻断主流程执行
            pass

    def reset(self) -> None:
        now = _now_ts()
        with self._lock:
            self._mono_starts.clear()
            self._state = {
                "step": self.step_num,
                "run_started_at": now,
                "updated_at": now,
                "substeps": {
                    spec["id"]: {
                        "status": "PENDING",
                        "started_at": "",
                        "updated_at": "",
                        "duration_sec": None,
                        "error": "",
                    }
                    for spec in self._specs
                },
            }
            self._flush()

    def start(self, sid: str) -> None:
        now = _now_ts()
        with self._lock:
            self._mono_starts[sid] = time.monotonic()
            self._state.setdefault("substeps", {})[sid] = {
                "status": "RUNNING",
                "started_at": now,
                "updated_at": now,
                "duration_sec": None,
                "error": "",
            }
            self._state["updated_at"] = now
            self._flush()

    def done(self, sid: str) -> None:
        now = _now_ts()
        with self._lock:
            cur = self._state.setdefault("substeps", {}).get(sid) or {}
            t0 = self._mono_starts.pop(sid, None)
            dur = round(max(0.0, time.monotonic() - t0), 1) if t0 is not None else cur.get("duration_sec")
            self._state["substeps"][sid] = {
                "status": "DONE",
                "started_at": cur.get("started_at") or now,
                "updated_at": now,
                "duration_sec": dur,
                "error": "",
            }
            self._state["updated_at"] = now
            self._flush()

    def skip(self, sid: str, reason: str = "") -> None:
        now = _now_ts()
        with self._lock:
            self._mono_starts.pop(sid, None)
            self._state.setdefault("substeps", {})[sid] = {
                "status": "SKIP",
                "started_at": "",
                "updated_at": now,
                "duration_sec": None,
                "error": str(reason or "")[:200],
            }
            self._state["updated_at"] = now
            self._flush()

    def fail(self, sid: str, error: str = "") -> None:
        now = _now_ts()
        with self._lock:
            cur = self._state.setdefault("substeps", {}).get(sid) or {}
            t0 = self._mono_starts.pop(sid, None)
            dur = round(max(0.0, time.monotonic() - t0), 1) if t0 is not None else cur.get("duration_sec")
            self._state["substeps"][sid] = {
                "status": "FAILED",
                "started_at": cur.get("started_at") or now,
                "updated_at": now,
                "duration_sec": dur,
                "error": str(error or "")[:500],
            }
            self._state["updated_at"] = now
            self._flush()

    @contextmanager
    def stage(self, sid: str) -> Iterator[None]:
        self.start(sid)
        try:
            yield
        except BaseException as exc:
            self.fail(sid, str(exc))
            raise
        else:
            self.done(sid)


def _derive_legacy_substeps(
    step_num: int,
    main_status: str,
    matched_counts: dict[str, int],
    cat_root: Path,
) -> dict[str, dict[str, Any]]:
    """无 substep_state.json 的历史类目回退推断（不会产生假 RUNNING）。"""
    specs = SUBSTEP_SPECS.get(step_num, ())
    out: dict[str, dict[str, Any]] = {}
    for spec in specs:
        sid = spec["id"]
        cnt = matched_counts.get(sid, 0)
        if main_status == "DONE":
            if step_num == 19 and sid == "19.6":
                # 19.6 仅在有 AI 核验缓存或 summary 含已核验记录时标 DONE，否则 SKIP
                vcache = cat_root / STEP_DIRS[19] / "ai_peer_verify_cache.json"
                st = "DONE" if vcache.is_file() else "SKIP"
            elif spec.get("optional"):
                st = "DONE" if cnt > 0 else "SKIP"
            else:
                st = "DONE"
        else:
            st = "PENDING"
        out[sid] = {
            "status": st,
            "started_at": "",
            "updated_at": "",
            "duration_sec": None,
            "error": "",
            "file_count": cnt,
        }
    return out


def read_step_substeps_snapshot(
    cat_root: str | Path,
    step_num: int,
    *,
    main_status: str,
    active: bool,
    run_started: str | None,
    files: list[dict[str, Any]] | None = None,
    file_source: str = "archive",
) -> dict[str, Any]:
    """供 /api/status 返回某主步骤（19 或 20）的子步骤可见性、实时状态与每个子步骤的文件计数。"""
    step_num = int(step_num)
    root = Path(cat_root)
    specs = SUBSTEP_SPECS.get(step_num, ())
    norm_main = str(main_status or "PENDING").upper()
    visible = norm_main in ("RUNNING", "DONE", "FAILED", "INTERRUPTED")

    file_list = list(files or [])
    matched_counts = {spec["id"]: len(filter_substep_files(file_list, spec["id"])) for spec in specs}

    state_path = root / STEP_DIRS[step_num] / STATE_FILENAME
    raw_substeps: dict[str, Any] = {}
    if state_path.is_file():
        try:
            doc = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("substeps"), dict):
                raw_substeps = doc["substeps"]
        except (OSError, json.JSONDecodeError):
            raw_substeps = {}

    if not raw_substeps:
        substeps = _derive_legacy_substeps(step_num, norm_main, matched_counts, root)
        return {
            "visible": visible,
            "source": file_source,
            "total_files": len(file_list),
            "substeps": substeps,
        }

    run_started_s = str(run_started or "").replace("T", " ")[:19]
    substeps_out: dict[str, dict[str, Any]] = {}
    running_ids: list[tuple[str, str]] = []
    for spec in specs:
        sid = spec["id"]
        rec = raw_substeps.get(sid) if isinstance(raw_substeps.get(sid), dict) else {}
        st = str(rec.get("status") or "PENDING").upper()
        if st not in VALID_STATUSES:
            st = "PENDING"
        started = str(rec.get("started_at") or "").replace("T", " ")[:19]
        updated = str(rec.get("updated_at") or "").replace("T", " ")[:19]
        dur = rec.get("duration_sec")
        dur_val = round(float(dur), 1) if isinstance(dur, (int, float)) and 0 <= float(dur) < float("inf") else None
        err = str(rec.get("error") or "")[:500]

        if st == "RUNNING":
            stamp = started or updated
            is_residual = (
                not active
                or norm_main != "RUNNING"
                or not stamp
                or (bool(run_started_s) and stamp < run_started_s)
            )
            if is_residual:
                st = "DONE" if norm_main == "DONE" else "INTERRUPTED"
            else:
                running_ids.append((stamp, sid))

        substeps_out[sid] = {
            "status": st,
            "started_at": started,
            "updated_at": updated,
            "duration_sec": dur_val,
            "error": err,
            "file_count": matched_counts.get(sid, 0),
        }

    # 仅保留最新一个 RUNNING，防止异常强杀遗留多节点同亮
    for _, old_sid in sorted(running_ids)[:-1]:
        substeps_out[old_sid]["status"] = "INTERRUPTED"

    return {
        "visible": visible,
        "source": file_source,
        "total_files": len(file_list),
        "substeps": substeps_out,
    }
