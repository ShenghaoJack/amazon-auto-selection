"""步骤 15 确认后的正式扩搜批次，独立于离线 CLI 的断点续跑。"""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
from pathlib import Path
from zipfile import is_zipfile

from core.errors import StepDataError
from tools.brand_monthly_split.config import (
    OUTPUT_DIR_NAME, SPLIT_FILENAME, SUBTASK_IDS, SubtaskStateStore, TaskConfig,
    file_sha256, monthly_path, read_json, sales_window,
)
from tools.brand_monthly_split.s14_1_brands import open_brand_rows

# 仅列出子任务生成的文件。原始下载、手工输入、属性工作区和 18 的交付均不在此列。
_PRODUCTS = {
    "14.1": ("brand_whitelist.json", "selected_asins.csv", "cum_share_detail.csv", "unknown_lifecycle.csv"),
    "14.2": ("candidates_normalized.csv", "raw_candidates.jsonl", "duplicates.csv", "batch_log.json",
             "failed_batches.json"),
    "14.3": ("verified_asins.csv", "parent_child_map.json", "excluded_asins.csv", "review_queue.csv",
             "verify_checkpoint.jsonl"),
    "14.4": ("monthly_valid_variants.json", "monthly_audit_status.csv"),
    "14.5": ("monthly_valid_variants_with_traffic.json", "monthly_traffic.csv"),
    "14.6": (SPLIT_FILENAME, "月度拆分审计记录.xlsx", "estimate_summary.json"),
}


def _store(root: Path) -> SubtaskStateStore:
    work = root / OUTPUT_DIR_NAME
    store = SubtaskStateStore(work)
    if work.resolve() != root.resolve() / OUTPUT_DIR_NAME or store.path.is_symlink():
        raise StepDataError("扩搜工作区或状态文件指向类目目录之外")
    return store


def _workbook_name(saved, default: str) -> str | None:
    # 仅允许原名及 Excel 占用时的另存名。绝不直接使用状态中的绝对路径。
    name = Path(saved).name if isinstance(saved, str) else ""
    if name == default or re.fullmatch(re.escape(Path(default).stem) + r"-(?:\d{8}-\d{6}|另存)\.xlsx", name):
        return name
    return None


def _registered_names(data: dict, sid: str) -> list[str]:
    products = _PRODUCTS[sid]
    outputs = data["subtasks"][sid].get("outputs") or {}
    registered = {Path(v).name for v in outputs.values() if isinstance(v, str)}
    if sid == "14.6":
        monthly, audit, summary = products
        products = (_workbook_name(outputs.get("monthly_workbook"), monthly),
                    _workbook_name(outputs.get("audit_workbook"), audit), summary)
    return [name for name in products if name in registered]


def branch_files(root: Path, sid: str) -> list[Path]:
    """只列出该子任务已登记的现存产物，兼容无批次记录的历史月表。"""
    if sid not in SUBTASK_IDS:
        raise ValueError(f"未知扩搜子任务 {sid}")
    try:
        store = _store(Path(root))
    except StepDataError:
        return []
    data = store.load()
    if "branch" in data and data["subtasks"][sid].get("status") != "DONE":
        return []
    names = _registered_names(data, sid)
    if sid == "14.6" and "branch" not in data:
        old = _workbook_name(monthly_path(root).name, SPLIT_FILENAME)
        if old and old not in names:
            names.insert(0, old)
    work = store.out_dir
    paths = (work / name for name in names)
    return [p for p in paths if p.is_file() and not p.is_symlink() and p.resolve().parent == work.resolve()]


def _output_paths(store, data, sid):
    # 月表有旧版固定文件名回退，必须同时处理固定文件和实际另存的成品。
    names = set(_PRODUCTS["14.6"][:2])
    for step in SUBTASK_IDS[SUBTASK_IDS.index(sid):]:
        names.update(_registered_names(data, step))
    paths = []
    for name in sorted(names):
        path = store.out_dir / name
        if path.is_symlink() or path.is_dir() or path.resolve().parent != store.out_dir.resolve():
            raise StepDataError(f"扩搜产物路径异常，未重置：{name}")
        if path.is_file():
            paths.append(path)
    return paths


def _reset(store, data, sid, branch, before_run=None):
    files = _output_paths(store, data, sid)
    # 先在同一卷暂存。Excel 锁定任一文件时原地恢复，避免留下只删了一半的分支。
    staging = Path(tempfile.mkdtemp(prefix=".reset-", dir=store.out_dir)) if files else None
    try:
        for path in files:
            path.rename(staging / path.name)
        if before_run is not None:
            before_run()
        store.reset_from(sid, branch=branch)
    except BaseException as exc:
        if staging:
            for saved in staging.iterdir():
                saved.rename(store.out_dir / saved.name)
            staging.rmdir()
        if isinstance(exc, PermissionError):
            raise StepDataError(f"扩搜文件可能被占用，请关闭后再试：{exc}") from exc
        raise
    if staging:
        for path in files:
            (staging / path.name).unlink()
        staging.rmdir()
    return [str(p) for p in files]


def reset_branch(ctx, sid: str) -> list[str]:
    """重置指定子任务及其后继。主步骤 14/15 重置时无需再读取已移除的主表。"""
    if sid not in SUBTASK_IDS:
        raise ValueError(f"未知扩搜子任务 {sid}")
    store = _store(Path(ctx.paths.cat_root))
    if not store.out_dir.is_dir():
        return []
    data = store.load()
    branch = {} if sid == SUBTASK_IDS[0] else dict(data.get("branch") or {})
    return _reset(store, data, sid, {**branch, "pending": True})


# 仅影响 14.2 网页扩搜抓取规模的调优参数：默认值升级不应作废已完成的历史 14.1–14.6 月表；
# 如需按新抓取规模重跑，显式运行/重置 14.2 即可。
_EXPANSION_TUNING_KEYS = frozenset({"web_expand_enabled", "web_expand_keywords_limit", "web_expand_pages"})


def _strip_ignored_params(params: dict) -> dict:
    return {k: v for k, v in (params or {}).items() if k != "cat_root" and k not in _EXPANSION_TUNING_KEYS}


class BranchRun:
    """同一份输入只复用从 14.1 开始连续完成且关键产物可用的前缀。"""

    def __init__(self, ctx):
        root = Path(ctx.paths.cat_root)
        self.store = _store(root)
        self.data = self.store.load()
        months, end = sales_window(ctx.config.get("COMPETITOR_MONTH") or ctx.config.get("TRAFFIC_MONTH"))
        self.cfg = TaskConfig.build(ctx.config.cat, root, months=months, reference_date=end)
        self.source = file_sha256(self.cfg.step14_xlsx)
        if not self.source:
            raise StepDataError("请先完成步骤 14，缺少流量拆分主表")
        self.params = _strip_ignored_params(self.cfg.snapshot())
        inputs = dict(self.params, source_sha256=self.source,
                      site=ctx.config.get("SITE"), market=ctx.config.get("MARKET"),
                      monthly_sales_min=ctx.config.get("MONTHLY_SALES_MIN"))
        self.digest = hashlib.sha256(json.dumps(inputs, sort_keys=True, default=str).encode()).hexdigest()
        self.previous = self.data.get("branch") or {}

    def _ready(self, sid):
        sub = self.data["subtasks"][sid]
        if sub.get("status") != "DONE":
            return False
        params = _strip_ignored_params(sub.get("params_snapshot") or {})
        if any(params[k] != v for k, v in self.params.items() if k in params):
            return False
        # 14.4 同时使用核验清单、父子关系及排除清单。
        required = _PRODUCTS[sid][:3 if sid == "14.3" else 1]
        if sid == "14.6":
            outputs = sub.get("outputs") or {}
            name = _workbook_name(outputs.get("monthly_workbook"), SPLIT_FILENAME)
            if not name:
                return False
            required = (name,)
        for name in required:
            path = self.store.out_dir / name
            if path.is_symlink() or not path.is_file() or not path.stat().st_size:
                return False
            if path.suffix == ".xlsx" and not is_zipfile(path):
                return False
            if path.suffix == ".json":
                doc = read_json(path)
                if not isinstance(doc, dict):
                    return False
                if sid == "14.1" and doc.get("source_sha256") not in (None, "", self.source):
                    return False
        return True

    def first_incomplete(self, *, before=None):
        candidates = SUBTASK_IDS if before is None else SUBTASK_IDS[:SUBTASK_IDS.index(before)]
        if not candidates:
            return None
        missing = next((s for s in candidates if not self._ready(s)), None)
        if self.previous.get("input_sha256") not in (self.digest, None):
            # 兼容旧版将 web_expand_* 纳入指纹的已完成分支：若主表哈希与非调优参数全部一致且全链路就绪，直接复用。
            whitelist = read_json(self.store.out_dir / "brand_whitelist.json") or {}
            if (before is None and not self.previous.get("pending")
                    and missing is None and whitelist.get("source_sha256") == self.source):
                return None
            return SUBTASK_IDS[0]
        if before is None and not self.previous:
            # 旧服务的中断现场没有批次指纹。只有主表哈希及所有上游参数均匹配时接续。
            subs = self.data["subtasks"]
            if missing is None:
                # 全部子任务都 DONE 且产物校验通过 → 直接复用月表，不再兜底重跑 14.1。
                return None
            if missing == SUBTASK_IDS[0] or subs[missing].get("status") not in (
                    "RUNNING", "INTERRUPTED", "FAILED"):
                return SUBTASK_IDS[0]
            whitelist = read_json(self.store.out_dir / "brand_whitelist.json") or {}
            if whitelist.get("source_sha256") != self.source:
                return SUBTASK_IDS[0]
            for sid in SUBTASK_IDS[:SUBTASK_IDS.index(missing)]:
                params = _strip_ignored_params(subs[sid].get("params_snapshot") or {})
                if params != self.params:
                    return SUBTASK_IDS[0]
        return missing

    def begin(self, sid, *, explicit=False, before_run=None):
        marker = {"input_sha256": self.digest, "pending": True}
        if explicit:
            missing = self.first_incomplete(before=sid)
            if missing:
                raise StepDataError(f"步骤 {sid} 的上游 {missing} 未完成、输入已变更或产物缺失，请先运行 {missing}")
            if sid == "14.1":
                try:
                    # read_only 模式按需解析，读完数据行才能发现中途损坏的工作表。
                    with open_brand_rows(self.cfg.step14_xlsx) as (_, _, rows):
                        for _ in rows:
                            pass
                except Exception as exc:
                    raise StepDataError(f"步骤 14 主表无效，未重置扩搜：{exc}") from exc
            _reset(self.store, self.data, sid, marker, before_run)
        else:
            # 正常在线运行会覆写产物，保留 Excel 被占用时另存的行为。
            self.store.reset_from(sid, branch=marker)

    def delivered(self):
        data = self.store.load()
        data["branch"] = {"input_sha256": self.digest, "pending": False}
        self.store.save(data)
