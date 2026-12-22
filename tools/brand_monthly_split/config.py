"""14.x 子流程公共配置、上游只读解析与子任务状态存储。"""
from __future__ import annotations

import csv
import calendar
import hashlib
import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

OUTPUT_DIR_NAME = "14_品牌扩搜月度拆分"
SPLIT_FILENAME = "品牌扩搜-12个月变体销量拆分.xlsx"
STANDARDIZED_FILENAME = "品牌扩搜-12个月变体销量拆分-属性标准化交付.xlsx"
STATE_FILE_NAME = "subtasks_state.json"
ALGORITHM_VERSION = "plan_e_v1"
SUBTASK_IDS = ("14.1", "14.2", "14.3", "14.4", "14.5", "14.6")
STEP14_XLSX_REL = "14_流量拆分/流量拆分数据-需人工补充.xlsx"
STEP14_SHEET = "AI已补充"
UNIQUE_REL = f"{OUTPUT_DIR_NAME}/属性标注工作区/唯一变体.xlsx"
UNION_REL = f"{OUTPUT_DIR_NAME}/属性标注工作区/属性提取并集.xlsx"
SCOPE_LIST_KEYS = ("hard_exclude", "related_title", "related_bullets", "accessories", "consumables")


def uses_monthly_samples(ctx) -> bool:
    """正式 14 产出月表后，16–18 统一使用该样本。旧类目未跑过扩搜时沿用主表。"""
    return not ctx.dry_run and monthly_path(ctx.paths.cat_root).is_file()


def annotation_source(snapshot: dict) -> str:
    """从步骤 17 输入记录判断工作区来源，重放时仍以当前类目根路径查找。"""
    original = str((snapshot.get("source") or {}).get("path") or "").replace("\\", "/")
    return UNIQUE_REL if original.endswith(UNIQUE_REL) else STEP14_XLSX_REL


def monthly_path(cat_root) -> Path:
    """Excel 锁定文件时 14.6 会另存，状态中保存了实际文件名。"""
    work = Path(cat_root) / OUTPUT_DIR_NAME
    saved = SubtaskStateStore(work).get("14.6").get("outputs", {}).get("monthly_workbook")
    if saved and (work / Path(saved).name).is_file():
        return work / Path(saved).name
    return work / SPLIT_FILENAME


def sales_window(period: str = "") -> tuple[list[str], str]:
    """按指定销售月取近 12 个自然月。「最近30天」等非月度选项取上个完整月。"""
    match = re.fullmatch(r"(20\d{2})[-/]?(0[1-9]|1[0-2])", str(period or "").strip())
    if match:
        year, month = map(int, match.groups())
        end = date(year, month, calendar.monthrange(year, month)[1])
    else:
        end = date.today().replace(day=1) - timedelta(days=1)
    first = end.year * 12 + end.month - 12
    months = [f"{i // 12:04}-{i % 12 + 1:02}" for i in range(first, first + 12)]
    return months, end.isoformat()


DEFAULT_MONTHS = sales_window()[0]


# ---------------------------------------------------------------- 通用工具
def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class SubtaskLogger:
    """将 14.1–14.6 每步执行细节实时追加写入 `<out_dir>/run.log` 并回显终端。"""

    def __init__(self, log_path, *, echo: bool = True):
        self.path = Path(log_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.echo = echo

    def log(self, tag: str, msg: str, level: str = "INFO") -> None:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"{ts} [{level}] [{tag}] {msg}"
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
        if self.echo:
            print(line, flush=True)

    def info(self, tag: str, msg: str) -> None:
        self.log(tag, msg, "INFO")

    def warn(self, tag: str, msg: str) -> None:
        self.log(tag, msg, "WARN")

    def error(self, tag: str, msg: str) -> None:
        self.log(tag, msg, "ERROR")

    def bound(self, tag: str):
        return lambda msg: self.info(tag, msg)


def file_sha256(path) -> str:
    p = Path(path)
    if not p.is_file():
        return ""
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json_atomic(path, data) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, default=str)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def read_json(path, default=None):
    p = Path(path)
    if not p.is_file():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def write_csv(path, rows: list[dict], columns: list[str] | None = None) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if columns is None:
        columns = []
        for r in rows:
            for k in r:
                if k not in columns:
                    columns.append(k)
    with p.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: _csv_cell(r.get(k)) for k in columns})


def _csv_cell(v):
    if isinstance(v, (list, tuple, set)):
        return ";".join(str(x) for x in v)
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False)
    return "" if v is None else v


def to_float(v) -> float | None:
    """数值解析：缺失返回 None（不能当成 0）。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        return None if f != f else f
    s = str(v).strip().replace(",", "").replace("$", "").replace("￥", "")
    if not s or s.lower() in ("nan", "none", "null", "na", "n/a", "-", "--"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def norm_asin(v) -> str:
    return str(v or "").strip().upper()


def parse_reference_date(v) -> date:
    if isinstance(v, date):
        return v
    return datetime.strptime(str(v).strip()[:10], "%Y-%m-%d").date()


# ---------------------------------------------------------------- 任务配置
@dataclass
class TaskConfig:
    cat: str
    cat_root: str
    reference_date: str
    months: list[str] = field(default_factory=lambda: list(DEFAULT_MONTHS))
    keywords: list[str] = field(default_factory=list)
    keywords_source: str = ""
    product_scope: dict = field(default_factory=dict)
    product_scope_source: str = ""
    brand_cum_threshold: float = 0.60
    ss_batch_limit: int = 20
    web_expand_enabled: bool = True
    web_expand_keywords_limit: int = 0  # 0/None 表示使用全部核心词
    web_expand_pages: int = 5
    traffic_weight: float = 0.30
    tier_weight: float = 0.70
    tier_mapping: dict[str, float] | None = None

    @property
    def out_dir(self) -> Path:
        return Path(self.cat_root) / OUTPUT_DIR_NAME

    @property
    def step14_xlsx(self) -> Path:
        return Path(self.cat_root) / STEP14_XLSX_REL

    def snapshot(self) -> dict:
        d = asdict(self)
        d["algorithm_version"] = ALGORITHM_VERSION
        return d

    @classmethod
    def build(
        cls,
        cat: str,
        cat_root,
        *,
        reference_date: str | None = None,
        months: list[str] | None = None,
        keywords: list[str] | None = None,
        product_scope: dict | None = None,
        **kwargs,
    ) -> "TaskConfig":
        """组装任务配置：搜索词/相关性范围默认读取步骤08/02产物，允许手工覆盖。"""
        root = str(cat_root)
        if keywords:
            kws, kws_src = [k.strip() for k in keywords if str(k).strip()], "manual_override"
        else:
            kws, kws_src = resolve_default_keywords(root, cat)
        if product_scope:
            scope, scope_src = normalize_product_scope(product_scope), "manual_override"
        else:
            scope, scope_src = resolve_default_product_scope(root, cat)
        # 独立命令默认按类目月份回放，也允许显式指定基准日或月序列。
        period = max(months) if months else (str(reference_date)[:7] if reference_date else cat.rsplit("-", 1)[-1])
        window, end = sales_window(period)
        return cls(
            cat=cat,
            cat_root=root,
            reference_date=reference_date or end,
            months=list(months or window),
            keywords=kws,
            keywords_source=kws_src,
            product_scope=scope,
            product_scope_source=scope_src,
            **kwargs,
        )


# ---------------------------------------------------------------- 上游只读解析
def _parse_used_keywords_txt(path: Path) -> list[str]:
    """解析步骤09写的 `<CAT>-used-keywords.txt` 的 [核心大词] 分区。"""
    out: list[str] = []
    section = ""
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("[") and s.endswith("]"):
            section = s[1:-1]
            continue
        if "核心" in section and s not in out:
            out.append(s)
    return out


def resolve_default_keywords(cat_root, cat: str) -> tuple[list[str], str]:
    """默认核心词：统一从关键词清单面板/步骤09单一来源读取（filter-<CAT>-core-words.txt 优先，其次 <CAT>-used-keywords.txt）。"""
    from core.keyword_lists import core_manual_name, read_core_sections, used_name

    root = Path(cat_root)
    p_manual = root / core_manual_name(cat)
    if p_manual.is_file():
        core_words, _inject = read_core_sections(p_manual)
        if core_words:
            return core_words, p_manual.name

    p_used = root / used_name(cat)
    if p_used.is_file():
        kws = _parse_used_keywords_txt(p_used)
        if kws:
            return kws, p_used.name
    return [], ""


def normalize_product_scope(raw: dict | None) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    scope = {
        "product_scope": str(raw.get("product_scope") or raw.get("产品") or "").strip(),
    }
    for opt_k in ("category", "requirement"):
        val = str(raw.get(opt_k) or "").strip()
        if val:
            scope[opt_k] = val
    for k in SCOPE_LIST_KEYS:
        scope[k] = [str(x).strip().lower() for x in (raw.get(k) or []) if str(x).strip()]
    return scope


def resolve_default_product_scope(cat_root, cat: str) -> tuple[dict, str]:
    """默认相关性范围：步骤02的 `filter-<CAT>-prompt.json`（product_scope/产品 + 五类过滤词）。"""
    p = Path(cat_root) / f"filter-{cat}-prompt.json"
    data = read_json(p, default=None)
    if isinstance(data, dict):
        return normalize_product_scope(data), p.name
    return normalize_product_scope({}), ""


# ---------------------------------------------------------------- 子任务状态
class SubtaskStateStore:
    """`subtasks_state.json`：独立于步骤14重置范围的子任务状态与断点。"""

    def __init__(self, out_dir):
        self.out_dir = Path(out_dir)
        self.path = self.out_dir / STATE_FILE_NAME

    def load(self) -> dict:
        data = read_json(self.path, default=None)
        if not isinstance(data, dict):
            data = {}
        data.setdefault("version", 1)
        subs = data.setdefault("subtasks", {})
        for sid in SUBTASK_IDS:
            subs.setdefault(sid, {"status": "PENDING", "checkpoints": {}})
        return data

    def save(self, data: dict) -> None:
        data["updated_at"] = now_iso()
        write_json_atomic(self.path, data)

    def get(self, sid: str) -> dict:
        return self.load()["subtasks"].get(sid, {"status": "PENDING", "checkpoints": {}})

    def is_done(self, sid: str) -> bool:
        return self.get(sid).get("status") == "DONE"

    def mark(self, sid: str, status: str, *, params: dict | None = None,
             outputs: dict | None = None, error: str = "", duration_sec: float | None = None) -> None:
        data = self.load()
        sub = data["subtasks"].setdefault(sid, {"checkpoints": {}})
        sub["status"] = status
        sub["updated_at"] = now_iso()
        if status == "RUNNING":
            sub["started_at"] = sub["updated_at"]
            for key in ("duration_sec", "finished_at", "outputs"):
                sub.pop(key, None)
        elif duration_sec is not None:
            sub["finished_at"] = sub["updated_at"]
            sub["duration_sec"] = round(duration_sec, 3)
        if params is not None:
            sub["params_snapshot"] = params
        if outputs is not None:
            sub["outputs"] = outputs
        sub["error"] = error
        self.save(data)

    def set_checkpoint(self, sid: str, key: str, value: Any) -> None:
        data = self.load()
        sub = data["subtasks"].setdefault(sid, {"status": "PENDING", "checkpoints": {}})
        sub.setdefault("checkpoints", {})[key] = value
        self.save(data)

    def get_checkpoint(self, sid: str, key: str, default=None):
        return (self.get(sid).get("checkpoints") or {}).get(key, default)

    def reset_from(self, sid: str, *, branch: dict | None = None) -> None:
        """从某子任务起重置（含其后所有子任务），不触碰其他文件。"""
        if sid not in SUBTASK_IDS:
            raise ValueError(f"未知扩搜子任务 {sid}")
        data = self.load()
        for s in SUBTASK_IDS[SUBTASK_IDS.index(sid):]:
            data["subtasks"][s] = {"status": "PENDING", "checkpoints": {}}
        if branch is not None:
            data["branch"] = branch
        self.save(data)
