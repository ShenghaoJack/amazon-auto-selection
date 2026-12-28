"""步骤 19 面板按需生成总结。结果和断点按同批数据、模型与格式版本隔离。"""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import threading
import time
from uuid import uuid4

from core.errors import LLMError
from core.run_lock import _try_lock, _unlock
from tools.brand_monthly_split.config import write_json_atomic
from tools.product_innovation.summary_evidence import build_evidence
from tools.product_innovation.summary_model import FORMAT_VERSION, check_notes, note_batches, write_notes, write_overview


_IO_LOCK = threading.RLock()


def _read(path, default=None):
    for attempt in range(6):
        try:
            with _IO_LOCK:
                return json.loads(path.read_bytes().decode("utf-8-sig"))
        except FileNotFoundError:
            return default
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.02 * (attempt + 1))
    return default


def _write(path, data):
    for attempt in range(6):
        try:
            with _IO_LOCK:
                write_json_atomic(path, data)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.02 * (attempt + 1))


def _client(config, category_root):
    from core.llm import LLMClient
    from core.paths import STEP_DIR_NAMES
    from core.usage import build_meter
    from steps.ids import INNOVATION_STEP, MONITOR_STEP
    run_id = "web-step19-" + uuid4().hex
    meter = build_meter(config, run_id=run_id)
    if config.get("LLM_USAGE_LOG", True):
        meter.jsonl_path = str(category_root / STEP_DIR_NAMES[MONITOR_STEP] / f"llm-usage-{run_id}.jsonl")
    meter.begin_step(INNOVATION_STEP)
    return LLMClient(config, meter=meter)


def _model_error(exc):
    error = str(exc).lower()
    if any(s in error for s in ("401", "403", "unauthorized", "authentication")):
        return "模型服务拒绝认证，请检查本类目的模型密钥。"
    if any(s in error for s in ("429", "限流", "insufficient", "402")):
        return "模型服务限流或额度不足，可在恢复后继续生成。"
    if any(s in error for s in ("404", "model_not_found")):
        return "模型服务未找到配置的模型，请检查模型名称和服务地址。"
    return "模型请求未完成，请检查模型服务或网络后重试。"


class SummarySession:
    def __init__(self, source: Path, cat: str, config, category_root: Path, expected_source: str):
        self.source = source
        self.raw = source.read_bytes()
        self.source_id = sha256(self.raw).hexdigest()
        if expected_source != self.source_id:
            raise ValueError("步骤 19 的数据已更新，请刷新面板后查看总结。")
        self.cat = cat
        self.config = config
        self.category_root = category_root
        self.model = str(config.get("LLM_MODEL") or "")
        signature = [cat, self.source_id, self.model, config.get("LLM_BASE_URL"), FORMAT_VERSION]
        self.revision = sha256(json.dumps(signature, ensure_ascii=False).encode()).hexdigest()
        # Windows MAX_PATH 兼容：目录名取 24 位哈希（96 bit 熵），结果文件名同样保持简短。
        self.folder = source.parent / "ai_summaries" / self.revision[:24]

    def _latest(self):
        files = sorted(
            [*self.folder.glob("r-*.json"), *self.folder.glob("result-*.json")],
            key=lambda p: p.name.split("-", 1)[1],
        )
        return _read(files[-1]) if files else None

    def _interrupted(self):
        # 服务退出时 OS 自动释放锁，保留已通过校验的分批结果供续跑。
        try:
            with (self.folder / "worker.lock").open("r+b") as handle:
                if _try_lock(handle) is True:
                    _unlock(handle)
                    return True
        except FileNotFoundError:
            return True
        except PermissionError:
            return False
        return False

    def view(self, with_evidence=True):
        progress = _read(self.folder / "progress.json", {}) or {}
        report = self._latest()
        if progress.get("state") == "running" and self._interrupted():
            progress = _read(self.folder / "progress.json", {}) or {}
            report = self._latest()
            if progress.get("state") == "running":
                progress = {**progress, "state": "interrupted", "message": "服务已中断，可从已校验的批次继续。"}
        result = dict(ok=True, cat=self.cat, revision=self.revision, model=self.model, report=report,
                      format_version=FORMAT_VERSION, progress=progress)
        if with_evidence:
            result["pack"] = build_evidence(json.loads(self.raw.decode("utf-8-sig")))
        return result

    def start(self, revision, previous):
        if revision != self.revision:
            raise ValueError("数据或模型配置已更新，请刷新总结后重试。")
        self.folder.mkdir(parents=True, exist_ok=True)
        handle = (self.folder / "worker.lock").open("a+b")
        acquired = _try_lock(handle)
        if acquired is not True:
            handle.close()
            if acquired is False:
                return dict(ok=True, revision=self.revision, progress={"state": "running"})
            raise ValueError("无法锁定总结目录，请检查目录的写入权限。")
        handed_off = False
        try:
            report = self._latest()
            # 重复点击或重发已完成的 POST 只返回现有结果。
            if report and previous != report["id"]:
                return dict(ok=True, revision=self.revision, report=report, progress={"state": "ready"})
            if not self.model or not self.config.get("LLM_API_KEY") or self.config.dry_run:
                raise ValueError("请配置本类目的文本模型与密钥，并在正式运行模式下生成。")
            pack = build_evidence(json.loads(self.raw.decode("utf-8-sig")))
            if not pack["segments"]:
                raise ValueError("当前结果缺少已分型商品，请先完成产品细分。")
            self.raw = b""
            progress = dict(state="running", done=0, total=len(pack["evidence"]), message="正在准备批次")
            _write(self.folder / "progress.json", progress)
            worker = threading.Thread(target=self._generate, args=(pack, report, handle),
                                      name="step19-summary", daemon=True)
            worker.start()
            handed_off = True
            return dict(ok=True, revision=self.revision, progress=progress)
        finally:
            if not handed_off:
                _unlock(handle)
                handle.close()

    def _generate(self, pack, previous, handle):
        progress_path = self.folder / "progress.json"
        checkpoint = self.folder / "partial.json"
        base_id = previous["id"] if previous else ""
        notes = {}
        total = len(pack["evidence"])

        def progress(state, message):
            _write(progress_path, dict(state=state, done=len(notes), total=total, message=message))

        def check_source():
            if not self.source.is_file() or sha256(self.source.read_bytes()).hexdigest() != self.source_id:
                raise ValueError("生成期间步骤 19 数据已变化，请刷新面板并使用新批次生成。")

        try:
            partial = _read(checkpoint, {}) or {}
            saved = partial.get("notes", {}) if partial.get("base_id") == base_id else {}
            client = _client(self.config, self.category_root)
            for batch in note_batches(pack):
                check_source()
                progress("running", "正在分析各细分的属性差异")
                ids = [r["id"] for r in batch]
                if all(eid in saved for eid in ids):
                    restored = {"findings": [dict(saved[eid], id=eid) for eid in ids]}
                    try:
                        notes.update(check_notes(restored, batch))
                        continue
                    except ValueError:
                        pass
                notes.update(write_notes(client, batch))
                _write(checkpoint, dict(base_id=base_id, notes=notes))
            check_source()
            progress("running", "正在归纳跨细分结论和四维变化")
            overview = write_overview(client, pack, notes)
            check_source()
            result = dict(id=uuid4().hex, source_id=self.source_id, revision=self.revision, model=self.model,
                          cat=self.cat, format_version=FORMAT_VERSION,
                          created=datetime.now().astimezone().isoformat(timespec="seconds"), notes=notes, **overview)
            _write(self.folder / f"r-{time.time_ns()}-{result['id'][:8]}.json", result)
            progress("ready", "总结已生成")
        except ValueError as exc:
            progress("failed", str(exc))
        except LLMError as exc:
            progress("failed", _model_error(exc))
        except Exception:
            progress("failed", "生成中断，请检查本批明细及总结目录后重试。")
        finally:
            _unlock(handle)
            handle.close()
