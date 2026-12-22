"""Build a read-only UI prototype from the deployment repository's real artifacts."""
from __future__ import annotations

import csv
import json
import math
import re
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.category_config import cat_region_token
from core.branch_schedule import workflow_description
from core.manual_gates import _export_confirmed, pending_gates
from core.paths import STEP_DIR_NAMES
from steps.ids import INNOVATION_STEP, MONITOR_STEP, PIPELINE_STEP_NUMBERS, VOC_STEP
from steps.registry import get_steps
from webui.auth import DB_PATH
from webui.server import (_cat_cumulative_sec, _hist_status_snapshot, _lock_live_started, _residual_running,
                          cat_usage, integrated_download_path, integrated_report_status, keyword_lists_panel,
                          load_yaml_file, pick_snapshot, read_health)

SOURCE = Path(r"C:\Users\Jack_New\.gemini\antigravity\brain\93fc9f2c-0f4c-4a87-84bb-4bb96c44314d\scratch\pipeline-ui-prototype.html")
OUTPUT = ROOT / "tmp" / "pipeline-ui-real-snapshot.html"
CLIENT_TZ = timezone(timedelta(hours=8), "Asia/Shanghai")


def category_identity(cat: str) -> dict:
    """Match the category center's CAT suffix convention, displaying months only."""
    base = cat.strip()
    recent = base.upper().endswith("-RECENT30")
    if recent:
        base = base[:-len("-RECENT30")]
    date_suffix = re.search(r"-(20\d{4}(?:\d{2})?)$", base)
    date = date_suffix.group(1) if date_suffix else ""
    if date_suffix:
        base = base[:date_suffix.start()]
    site = cat_region_token(base)
    if site and base.lower().endswith(f"-{site}"):
        base = base[:-(len(site) + 1)]
    else:
        site = ""
    return {"name": base or cat, "month": f"{date[:4]}-{date[4:6]}" if date else "",
            "site_code": site.upper(), "task_type": "recent" if recent else "long"}


def category_owners(db_path: Path) -> dict:
    """Read the category center's ownership store without initializing or updating it."""
    try:
        uri = db_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db:
            owners = db.execute("SELECT cat, owner, created_at FROM category_owner").fetchall()
    except sqlite3.Error:
        return {}
    return {cat: {"creator": owner or "", "created_at": (
        datetime.fromtimestamp(created_at, CLIENT_TZ).strftime("%Y-%m-%d %H:%M:%S") if created_at else ""
    )} for cat, owner, created_at in owners}


def category_shares(db_path: Path) -> dict:
    """Read only the fields shown in the class-sharing dialog."""
    try:
        uri = db_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db:
            rows = db.execute("SELECT cat, username, level FROM category_share ORDER BY username").fetchall()
    except sqlite3.Error:
        return {}
    result = {}
    for cat, username, level in rows:
        result.setdefault(cat, []).append({"name": username, "level": level})
    return result


def category_cost(usage: dict) -> dict | None:
    """Keep only the cumulative LLM cost fields used by the snapshot."""
    calls = usage.get("calls") or 0
    amount = usage.get("cost_cny")
    if not calls or not isinstance(amount, (int, float)) or not math.isfinite(amount):
        return None
    unpriced = usage.get("unpriced_calls") or 0
    no_usage = usage.get("no_usage_calls") or 0
    return {"amount": None if amount == 0 and unpriced + no_usage >= calls else amount,
            "unpriced_calls": unpriced, "no_usage_calls": no_usage}


def gate_overview(cat_root: Path, statuses: dict, pending: list) -> dict:
    """Project the four review states for the snapshot without changing the runner's gate order."""
    from core import keyword_confirmation, step15_review
    from tools.attr_stability.catalog import resolve_spec_path

    result = {key: "not_ready" for key in ("keywords", "market_report", "attributes", "standardization")}
    if statuses.get(8) == "DONE":
        try:
            keyword = keyword_confirmation.read(cat_root)
            if keyword and keyword.get("status") == "confirmed":
                current = not keyword.get("confirmed_words") or (
                    keyword_confirmation.revision(keyword_confirmation.current(cat_root.name, cat_root.parent))
                    == keyword.get("confirmed_revision")
                )
                result["keywords"] = "confirmed" if current else "pending"
            elif not keyword and statuses.get(9) == "DONE":
                result["keywords"] = "passed"
            else:
                result["keywords"] = "pending"
        except (OSError, ValueError, TypeError, KeyError):
            result["keywords"] = "unverified"
    if statuses.get(15) == "DONE":
        result["market_report"] = step15_review.decision_status(cat_root)
    if statuses.get(16) == "DONE" or statuses.get(17) == "DONE":
        spec_path = resolve_spec_path(cat_root.parent, cat_root.name)
        if statuses.get(16) == "DONE":
            try:
                spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
                result["attributes"] = "confirmed" if spec.get("status") == "confirmed" else "pending"
            except (OSError, ValueError, AttributeError):
                result["attributes"] = "unverified"
        if statuses.get(17) == "DONE":
            result["standardization"] = "confirmed" if _export_confirmed(cat_root, spec_path) else "pending"
    for item in pending:
        if item.get("kind") in result:
            result[item["kind"]] = "pending"
    return result


def keyword_workspace(cat_root: Path) -> dict:
    panel = keyword_lists_panel(cat_root.name, str(cat_root.parent))
    if not panel.get("ok"):
        return {}

    def words(group, keys):
        return {key: (group.get(key) or [])[:60] for key in keys}

    tail = panel["longtail"]
    dimensions = {name: entries[:30] for name, entries in tail["dimensions"].items()}
    return {"mode": panel["mode"], "mode_label": panel["mode_label"], "stopped": panel["stopped"],
            "gate": panel["gate"], "plan": panel["search_plan"]["text"],
            "core": words(panel["core"], ("manual", "effective")),
            "longtail": {**words(tail, ("manual", "crawl")), "dimensions": dimensions},
            "inject_only": words(panel["inject_only"], ("words", "excluded", "effective_inject")),
            "candidates": [{key: row.get(key) for key in ("word", "verdict", "volume", "cpc")}
                           for row in panel["candidates"][:100]]}


def standard_workspace(cat_root: Path, spec_path: Path) -> dict:
    from tools.attr_stability.step18_workspace import Workspace

    workspace = Workspace(cat_root, spec_path=spec_path)
    if not workspace.pointer.is_file():
        return {}
    # Opening an uninitialized workspace would publish the baseline. Read the
    # version already on disk and pass it explicitly to the summary instead.
    state = workspace._current()
    summary = workspace.summary(state=state)
    return {"version": summary["version"], "stale": summary["stale"], "row_count": summary["row_count"],
            "attributes": [{**row, "values": row["values"][:24]} for row in summary["attributes"][:60]],
            "history": [{key: row.get(key) for key in ("version", "created_at", "kind", "requirement")}
                        for row in summary["history"][:12]],
            "export": {key: summary["export"].get(key) for key in ("exists", "stale", "filename")}}


def integrated_workspace(cat_root: Path) -> dict:
    data_root = str(cat_root.parent)
    status = integrated_report_status(cat_root.name, data_root)
    sources = {}
    for kind in ("keyword", "product", "voc", "integrated"):
        path = integrated_download_path(cat_root.name, data_root, kind)
        if path is not None and path.is_file():
            sources[kind] = path.resolve().as_uri()
    html = status["html"] or {}
    return {"inputs_ok": status["inputs_ok"], "missing": [row["step"] for row in status["missing"]],
            "updated": html.get("mtime", ""), "size": html.get("size"), "sources": sources}


def legacy_market_report(cat_root: Path) -> dict:
    from core.step15_review import report_path
    from openpyxl import load_workbook
    from zipfile import BadZipFile

    path = report_path(cat_root)
    if not path.is_file():
        return {}
    sheets = {}
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            for name, limit, columns in (("综合分析", 75, 20), ("关键词与季节性", 32, 16), ("口径说明", 25, 2)):
                if name not in workbook:
                    continue
                rows = workbook[name].iter_rows(max_row=limit, max_col=columns, values_only=True)
                header = next(rows, ())
                width = max((i for i, value in enumerate(header, 1) if value is not None), default=0)
                if width:
                    sheets[name] = [list(header[:width])] + [
                        [str(value) if value is not None else "" for value in row[:width]]
                        for row in rows if any(value is not None for value in row[:width])
                    ]
        finally:
            workbook.close()
    except (OSError, ValueError, BadZipFile, KeyError):
        return {}
    return {"report_outdated": True, "legacy": sheets} if sheets else {}


def workspace_metadata(cat_root: Path, cfg: dict, has_report: bool, monitor: Path) -> dict:
    from core.step15_review import view as report_view
    from tools.attr_stability.catalog import catalog_meta, parse_cat, parse_name_list, resolve_spec_path

    # The standalone page contains a display projection, never API credentials.
    public_keys = ("CAT", "SITE", "MARKET", "TRAFFIC_MONTH", "COMPETITOR_MONTH", "TREND_MONTH", "DRY_RUN",
                   "GATE_MIN_QUALIFIED", "GATE_NEW_SELLERS", "MONTHLY_SALES_MIN", "LONGTAIL_PER_DIM",
                   "CORE_SEARCH_PAGES", "LONGTAIL_SEARCH_PAGES", "FETCH_WORKERS", "VOC_ENABLED")
    config = {key: cfg[key] for key in public_keys if key in cfg and isinstance(cfg[key], (str, bool, int))}
    keywords = {}
    for key in ("used", "injected"):
        item = cat_root / f"{cat_root.name}-{key}-keywords.txt"
        try:
            with item.open(encoding="utf-8-sig", errors="replace") as stream:
                keywords[key] = [word.strip() for _, word in zip(range(50), stream) if word.strip()]
        except OSError:
            pass
    attributes, attribute_details = [], {}
    spec = resolve_spec_path(cat_root.parent, cat_root.name)
    try:
        document = json.loads(spec.read_text(encoding="utf-8-sig"))
        rows = document.get("attributes", [])
        attributes = [[str(row["name"]), str(row.get("hint") or "")] for row in rows
                      if isinstance(row, dict) and row.get("name")][:60]
        attribute_details = {"status": document.get("status"), "confirmed_at": document.get("confirmed_at")}
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    if attributes:
        try:
            band_file = spec.parent / "16_产品属性标注" / "属性-价格段.json"
            bands = json.loads(band_file.read_text(encoding="utf-8-sig"))
            attribute_details.update({"bands": bands.get("属性价格段") or {}, "order": bands.get("价格段顺序") or [],
                                      "coverage": bands.get("覆盖率") or {}})
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    local_exclusions = parse_name_list(cfg.get("ATTR_EXCLUDE"))
    attribute_details["local_exclusions"] = local_exclusions
    try:
        catalog = catalog_meta(cat_root.parent, parse_cat(cat_root.name)["类目"])
        attribute_details["catalog_exclusions"] = [
            name for entry in catalog.get("排除属性") or []
            if (name := str((entry.get("属性") if isinstance(entry, dict) else entry) or "").strip())
            and name not in local_exclusions
        ]
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    report = {}
    if has_report:
        try:
            view = report_view(cat_root)
            report = {key: view.get(key) for key in ("decision", "decided_at", "decided_by", "settings_stale",
                                                    "report_outdated", "四维度拆解", "趋势明细", "季节Google趋势")}
            report.update({"indicators": [[str(row.get(key)) if row.get(key) is not None else "—"
                                      for key in ("板块", "指标", "判定", "实际值", "原表标准", "单位",
                                                  "业务定义", "证据与限制")]
                                     for row in view.get("指标", [])][:40],
                      "advice": [[str(row.get("项目") or row.get("维度") or "建议"), str(row.get("内容") or "—")]
                                 for row in view.get("建议", [])][:15]})
        except (OSError, ValueError, KeyError, TypeError):
            report = legacy_market_report(cat_root)
    result = {"config": config, "keyword_lists": keywords, "attribute_spec": attributes,
              "attribute_details": attribute_details, "report": report, "health": read_health(monitor)}
    for key, reader, args in (("keyword_review", keyword_workspace, (cat_root,)),
                              ("standard_review", standard_workspace, (cat_root, spec)),
                              ("integrated", integrated_workspace, (cat_root,))):
        try:
            result[key] = reader(*args)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
            result[key] = {}
    return result


def preview(path: Path):
    """Return a small, bounded preview of supported textual artifacts."""
    ext = path.suffix.lower()
    if ext not in {".jsonl", ".csv", ".json", ".txt"}:
        return None
    try:
        if ext == ".jsonl":
            records = []
            with path.open("rb") as fh:
                for _ in range(5):
                    raw = fh.readline(32769)
                    if not raw:
                        break
                    if len(raw) > 32768 and not raw.endswith(b"\n"):
                        records.append({"提示": "记录超过预览限制，请查看原文件"})
                        break
                    line = raw.decode("utf-8-sig", errors="replace").strip()
                    try:
                        records.append(json.loads(line))
                    except ValueError:
                        records.append({"无法解析的原始行": line})
            return {"kind": "jsonl", "records": records}
        if path.stat().st_size > 262144:
            return None
        if ext == ".csv":
            with path.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
                reader = csv.reader(fh)
                return {"kind": "table", "rows": [row for _, row in zip(range(9), reader)]}
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        if ext == ".json":
            return {"kind": "json", "text": text[:12000]}
        return {"kind": "text", "text": text[:12000]}
    except (OSError, ValueError, RecursionError):
        return None


def snapshot_step_files(step_dir: Path, step: int):
    paths = step_dir.rglob("*")
    if step == VOC_STEP:
        # Keep VOC deliverables visible before the capped list fills with
        # deep per-review checkpoints and request traces.
        def order(path):
            return (path.suffix.lower() != ".xlsx", len(path.relative_to(step_dir).parts), path)
        paths = sorted(paths, key=order)
    else:
        paths = sorted(paths)
    return (path for path in paths if path.is_file())


def build(temporary_root: Path | None = None):
    from core.step15_settings import describe

    definitions = {s.number: {"name": s.title, "description": workflow_description(s)} for s in get_steps()}
    categories = []
    errors = []
    sources = [(ROOT, DB_PATH, False)]
    if temporary_root is not None:
        sources.append((temporary_root, temporary_root / ".webui" / "auth.sqlite3", True))
    folders = []
    for repo_root, owner_db, from_reference in sources:
        data_dir = repo_root / "data"
        if not data_dir.is_dir():
            if from_reference:
                errors.append(f"未找到副本的数据目录：{data_dir}")
            continue
        owners, shares = category_owners(owner_db), category_shares(owner_db)
        for directory in sorted(data_dir.iterdir(), key=lambda p: p.name.casefold()):
            if from_reference and category_identity(directory.name)["task_type"] != "recent":
                continue
            if (directory / "config.yaml").is_file():
                folders.append((directory, repo_root, owners, shares, from_reference))
    seen_cats = set()
    for directory, repo_root, owners, shares, from_reference in folders:
        config_path = directory / "config.yaml"
        try:
            cfg = load_yaml_file(config_path)
            cat = str(cfg.get("CAT") or "").strip()
            if not cat or cat != directory.name:
                errors.append(directory.name + ": 类目名称与目录不一致")
                continue
            if cat in seen_cats:
                continue
            data_root = Path(str(cfg.get("DATA_ROOT") or "data"))
            if not data_root.is_absolute():
                data_root = repo_root / data_root
            cat_root = data_root / cat
            monitor = cat_root / STEP_DIR_NAMES[MONITOR_STEP]
            run_time, parsed = _hist_status_snapshot(monitor)
            alive, started, unknown = _lock_live_started(cat, str(data_root))
            steps = []
            snapshot = pick_snapshot(cat, str(data_root), "")
            for n in PIPELINE_STEP_NUMBERS:
                # The reference repository uses step 19 for its final check;
                # the shared status parser already moved legacy 19 to VOC_STEP.
                if from_reference and n in (INNOVATION_STEP, VOC_STEP):
                    steps.append({**definitions[n], "number": n, "status": "NOT_APPLICABLE",
                                  "reason": "D 盘副本的流程不包含新老品四维分析和 VOC。", "files": []})
                    continue
                source_step = VOC_STEP if from_reference and n == MONITOR_STEP else n
                entry = parsed.get(source_step, {})
                status = entry.get("status", "PENDING")
                if status == "RUNNING" and _residual_running(alive, str(started or ""), str(entry.get("start") or "")):
                    status = "INTERRUPTED" if not unknown else "UNKNOWN"
                start, end = entry.get("start", ""), entry.get("end", "")
                duration = entry.get("acc") or None
                if start and end:
                    try:
                        elapsed = datetime.fromisoformat(end) - datetime.fromisoformat(start)
                        duration = max(0, int(elapsed.total_seconds())) + (duration or 0)
                    except ValueError:
                        pass
                files = []
                step_dir = snapshot / STEP_DIR_NAMES[n] if snapshot else None
                if step_dir and step_dir.is_dir():
                    for p in snapshot_step_files(step_dir, n):
                        row = {"name": str(p.relative_to(snapshot)).replace("\\", "/"), "size": p.stat().st_size}
                        pv = preview(p)
                        if pv is not None:
                            row["preview"] = pv
                        files.append(row)
                        if len(files) >= 40:
                            break
                steps.append({**definitions[n], "number": n, "status": status,
                              "start": start, "end": end, "duration": duration,
                              "reason": entry.get("reason", ""), "files": files})
            statuses = {s["number"]: s["status"] for s in steps}
            try:
                gates = pending_gates(cat_root, statuses)
            except Exception as exc:
                gates = [{"kind": "error", "message": "无法核验人工确认状态：" + str(exc)}]
            try:
                reviews = gate_overview(cat_root, statuses, gates)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                reviews = {}
            try:
                seconds = _cat_cumulative_sec(monitor, cat, live_started=str(started or "") if alive else "")
            except Exception:
                seconds = None
            def count_lines(path):
                if not path.is_file():
                    return None
                with path.open(encoding="utf-8-sig", errors="replace") as f:
                    return sum(bool(line.strip()) for line in f)
            categories.append({"id": cat, **category_identity(cat),
                               **workspace_metadata(cat_root, cfg, statuses[15] == "DONE", monitor),
                               **owners.get(cat, {"creator": "", "created_at": ""}),
                               "shares": shares.get(cat, []),
                               "source": "reference" if from_reference else "deployment",
                               "market": str(cfg.get("MARKET") or ""),
                               "site": str(cfg.get("SITE") or ""), "trend": str(cfg.get("TREND_MONTH") or ""),
                               "dry": bool(cfg.get("DRY_RUN", False)), "active": bool(alive),
                               "uncertain": bool(unknown), "duration": seconds,
                               "run_time": run_time, "cost": category_cost(cat_usage(monitor)),
                               "snapshot": snapshot.name if snapshot else "", "gates": gates, "reviews": reviews,
                               "keywords": count_lines(cat_root / f"{cat}-used-keywords.txt"),
                               "variants": count_lines(cat_root / f"{cat}-variants.txt"), "steps": steps})
            seen_cats.add(cat)
        except Exception as exc:
            errors.append(directory.name + ": " + str(exc))
    try:
        standards = describe(ROOT)["rules"]
    except (OSError, ValueError, KeyError, TypeError):
        standards = []
    return {"generated": datetime.now(CLIENT_TZ).strftime("%Y-%m-%d %H:%M:%S"), "categories": categories,
            "standards": standards, "errors": errors}


def static_category_rows(categories: list[dict], *, task_details: bool = False) -> str:
    rows = []
    for category in categories:
        steps = [step for step in category["steps"] if step["status"] != "NOT_APPLICABLE"]
        done = sum(step["status"] in {"DONE", "SKIP"} for step in steps)
        if category["active"]:
            state = "运行中"
        elif category["gates"]:
            state = "待人工处理"
        elif any(step["status"] in {"FAILED", "INTERRUPTED", "UNKNOWN"} for step in steps):
            state = "有待处理步骤"
        elif done == len(steps):
            state = "已完成"
        else:
            state = "待续跑"
        site = category["market"] or category["site"] or "—"
        if task_details:
            name = " · ".join(part for part in (category["name"], category["month"]) if part)
            task_type = "临时任务" if category["task_type"] == "recent" else "长期任务"
            source = "D 盘副本" if category.get("source") == "reference" else "部署仓"
            cost = category.get("cost") or {}
            amount = cost.get("amount")
            cost_text = f"{amount:.4f} 元" if amount is not None else "—"
            if amount is not None and (cost.get("unpriced_calls") or cost.get("no_usage_calls")):
                cost_text += "（部分）"
            cells = (name, site, task_type, category["creator"] or "未记录", category["created_at"] or "—",
                     category.get("run_time") or "—", cost_text, source, state, f"{done}/{len(steps)}")
        else:
            cells = (category["id"], site, state, f"{done}/{len(steps)}", category["snapshot"] or "暂无归档")
        rows.append("<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in cells) + "</tr>")
    return "\n".join(rows) or f'<tr><td colspan="{10 if task_details else 5}">没有可显示的类目</td></tr>'


def render_page(source: str, shell: str, data: dict) -> str:
    styles = re.findall(r"<style\b[^>]*>(.*?)</style\s*>", source, flags=re.IGNORECASE | re.DOTALL)
    if not styles:
        raise ValueError("原型缺少内嵌样式，无法生成快照页面")
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return (shell.replace("/*__PROTOTYPE_CSS__*/", "\n".join(styles), 1)
            .replace("<!--__GENERATED__-->", escape(data["generated"]), 1)
            .replace("<!--__CATEGORY_COUNT__-->", str(len(data["categories"])), 1)
            .replace("<!--__CATEGORY_ROWS__-->", static_category_rows(data["categories"]), 1)
            .replace("/*__SNAPSHOT__*/", "const DATA=" + encoded + ";", 1))


def main():
    source = SOURCE.read_text(encoding="utf-8")
    shell = (ROOT / "tools" / "prototype_snapshot_shell.html").read_text(encoding="utf-8")
    data = build()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(render_page(source, shell, data), encoding="utf-8")
    print(json.dumps({"output": str(OUTPUT), "categories": len(data["categories"]),
                      "errors": data["errors"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
