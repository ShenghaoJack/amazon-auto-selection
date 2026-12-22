"""全流程临时目录加固(2026-12-13)。

背景(多次实测故障):
    步骤 10 跑了 6 小时 31 分, 最后写 Excel 时报
    `[Errno 2] No such file or directory: 'C:\\Users\\ADMINI~1\\AppData\\Local\\Temp\\6\\openpyxl.xxxx'`。
    `Temp\\6` 是远程桌面会话专属临时目录: RDP **注销**、存储感知/磁盘清理都会把它整个删掉,
    而 Python 进程里 `tempfile.tempdir` 早已缓存了这个路径 —— 之后任何隐式用系统临时目录的库
    (openpyxl/pandas 写 xlsx、TemporaryDirectory 浏览器检测 profile、步骤 7 筛选数据文件、
    卖家精灵 Cookie 拷贝 ...)都会在长任务末尾突然失败。

方案(单一真源, 入口统一调用):
    1. `install_tempdir()`: 把本进程 Python 临时目录切到项目内 `.runtime/tmp`
       (系统清理/会话注销不会动它; 可用环境变量 `AW_TMP_DIR` 覆盖), 不可写则回落系统临时目录;
    2. 自愈: 包装 `tempfile.gettempdir/gettempdirb`, 每次取临时目录时目录若已被删就当场重建 ——
       标准库 NamedTemporaryFile/mkstemp/mkdtemp/TemporaryDirectory 都经由它取目录,
       所以第三方库(openpyxl 等)也被覆盖;
    3. `ensure_tempdirs()`: 每个步骤开始前调用, 同时重建被删的系统 TEMP/TMP 目录
       (之后启动的浏览器/子进程仍按系统 TEMP 工作, **不改子进程环境变量**, 避免影响 Chrome);
    4. 启动时尽力清理 `.runtime/tmp` 里超过 N 天的残留(正在使用/删不掉的忽略)。

全部操作 best-effort: 加固本身任何异常都不得让流水线失败。
"""
from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

ENV_OVERRIDE = "AW_TMP_DIR"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DIR = PROJECT_ROOT / ".runtime" / "tmp"
SYSTEM_ENV_KEYS = ("TEMP", "TMP", "TMPDIR")
DEFAULT_CLEANUP_DAYS = 3.0

_lock = threading.Lock()
_state: dict = {"dir": None, "own_dir": False}


def _mkdir(path) -> bool:
    try:
        os.makedirs(path, exist_ok=True)
        return True
    except OSError:
        return False


def _writable(path: str) -> bool:
    """真正落一个文件验证可写(只读盘/权限不足时回落系统目录)。"""
    if not _mkdir(path):
        return False
    probe = os.path.join(path, f".probe-{os.getpid()}-{time.time_ns()}")
    try:
        with open(probe, "wb") as fh:
            fh.write(b"ok")
        os.remove(probe)
        return True
    except OSError:
        return False


def _wrap(orig):
    if getattr(orig, "_aw_self_healing", False):
        return orig

    def healing():
        d = orig()
        try:
            if not os.path.isdir(d):
                os.makedirs(d, exist_ok=True)
        except OSError:
            pass
        return d

    healing.__name__ = getattr(orig, "__name__", "gettempdir")
    healing.__doc__ = getattr(orig, "__doc__", None)
    healing.__wrapped__ = orig
    healing._aw_self_healing = True
    return healing


def _patch_tempfile() -> None:
    """标准库 `_sanitize_params` 按模块全局名查找 gettempdir/gettempdirb, 替换模块属性即生效。"""
    tempfile.gettempdir = _wrap(tempfile.gettempdir)
    tempfile.gettempdirb = _wrap(tempfile.gettempdirb)


def ensure_system_temp_dirs() -> None:
    """重建被删除的系统 TEMP/TMP/TMPDIR 目录(供之后启动的子进程/浏览器使用)。"""
    for key in SYSTEM_ENV_KEYS:
        value = os.environ.get(key)
        if value:
            _mkdir(value)


def cleanup_stale(directory, days: float = DEFAULT_CLEANUP_DAYS) -> int:
    """删除目录下最后修改超过 days 天的条目; 返回删除数。删不掉(占用中)的跳过。"""
    if days <= 0 or not directory or not os.path.isdir(directory):
        return 0
    cutoff = time.time() - days * 86400
    removed = 0
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return 0
    for entry in entries:
        try:
            if entry.stat(follow_symlinks=False).st_mtime >= cutoff:
                continue
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path)
            else:
                os.remove(entry.path)
            removed += 1
        except OSError:
            continue
    return removed


def install_tempdir(path: str | os.PathLike | None = None,
                    cleanup_days: float = DEFAULT_CLEANUP_DAYS) -> str:
    """进程入口调用(幂等): 切换 Python 临时目录到项目内并打上自愈补丁; 返回最终临时目录。"""
    with _lock:
        try:
            _patch_tempfile()
            candidate = str(path or os.environ.get(ENV_OVERRIDE) or DEFAULT_DIR)
            if _writable(candidate):
                tempfile.tempdir = os.path.abspath(candidate)
                _state.update(dir=tempfile.tempdir, own_dir=True)
            else:
                tempfile.tempdir = None          # 回落系统临时目录(仍有自愈)
                _state.update(dir=tempfile.gettempdir(), own_dir=False)
            ensure_system_temp_dirs()
            if _state["own_dir"]:
                cleanup_stale(_state["dir"], cleanup_days)
        except Exception:                        # noqa: BLE001 — 加固失败不得阻断流程
            pass
        return _state["dir"] or tempfile.gettempdir()


def ensure_tempdirs() -> str:
    """长任务中途调用(每步开始前): 重建 Python 临时目录与系统 TEMP 目录。"""
    try:
        _patch_tempfile()
        d = tempfile.gettempdir()                # 自愈包装会重建
        ensure_system_temp_dirs()
        return d
    except Exception:                            # noqa: BLE001
        return ""


def current_tempdir() -> str | None:
    return _state["dir"]
