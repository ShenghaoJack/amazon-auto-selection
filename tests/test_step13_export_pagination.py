# -*- coding: utf-8 -*-
"""步骤 13「我的导出」分页扫描与跨页批量下载端到端测试（真实 Chromium DOM）。"""
from __future__ import annotations

import base64
import io
import json
import zipfile
from datetime import datetime
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from core.browser import find_chrome_path
from core.config import Config
from core.errors import StepFailedError
from core.paths import Paths
from steps.base import StepContext
from steps.step13_competitor_download import Step13CompetitorDownload


def _zip_b64(file_names: list[str]) -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in file_names:
            zf.writestr(name, b"fake-xlsx-content")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _build_export_log_html(rows_by_page: dict[int, list[dict]], zip_by_page: dict[int, str]) -> str:
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>我的导出</title></head>
<body>
  <button type="button" class="download-selected-all">批量下载</button>
  <table>
    <thead><tr><th>选</th><th>任务名</th><th>来源</th><th>时间</th><th>状态</th></tr></thead>
    <tbody id="tbody"></tbody>
  </table>
  <ul class="pagination" id="pager"></ul>
  <script>
  (() => {{
    const PAGES = {json.dumps(rows_by_page, ensure_ascii=False)};
    const ZIPS = {json.dumps(zip_by_page, ensure_ascii=False)};
    window.__checkedLog = window.__checkedLog || [];
    window.__pageVisits = [];
    let curPage = 1;
    function render(p) {{
      curPage = p;
      window.__pageVisits.push(p);
      const rows = PAGES[String(p)] || [];
      document.getElementById("tbody").innerHTML = rows.map(r => `
        <tr>
          <td><input type="checkbox" data-item-id="${{r.id}}" id="cb_${{r.id}}"></td>
          <td><span data-id="${{r.id}}">${{r.task}}${{r.latest ? ' 最新' : ''}}</span></td>
          <td>${{r.source}}</td>
          <td>${{r.time}}\\n-</td>
          <td>${{r.status}}</td>
        </tr>
      `).join("");
      const total = Object.keys(PAGES).length;
      let html = `<li class="page-item ${{curPage <= 1 ? 'disabled' : ''}}"><a href="javascript:void(0)" data-act="prev">上一页</a></li>`;
      for (let i = 1; i <= total; i++) {{
        html += `<li class="page-item ${{i === curPage ? 'active' : ''}}"><a href="javascript:void(0)" data-page="${{i}}">${{i}}</a></li>`;
      }}
      html += `<li class="page-item next ${{curPage >= total ? 'disabled' : ''}}"><a href="javascript:void(0)" rel="next" data-act="next">下一页</a></li>`;
      document.getElementById("pager").innerHTML = html;
      document.querySelectorAll("#pager a[data-page]").forEach(a => {{
        a.onclick = () => render(Number(a.dataset.page));
      }});
      document.querySelector("#pager a[data-act='next']")?.addEventListener("click", () => {{
        if (curPage < total) render(curPage + 1);
      }});
    }}
    document.querySelector("button.download-selected-all").onclick = () => {{
      const ids = [...document.querySelectorAll("tbody input[type=checkbox]:checked")].map(el => el.getAttribute("data-item-id"));
      window.__checkedLog.push({{ page: curPage, ids }});
      const b64 = ZIPS[String(curPage)];
      if (!b64) return;
      const bin = atob(b64);
      const arr = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
      const blob = new Blob([arr], {{ type: "application/zip" }});
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "export.zip";
      document.body.appendChild(a);
      a.click();
      a.remove();
    }};
    render(1);
  }})();
  </script>
</body></html>"""


class _FakeBrowser:
    is_cdp = False

    def __init__(self, html: str):
        self.html = html

    def goto(self, page, url, timeout=60000):
        page.set_content(self.html)

    def wait_selector(self, page, sel, timeout=60000):
        page.wait_for_selector(sel, timeout=timeout)

    def wait_download(self, page, d, timeout=10):
        return None


def _make_13_tasks():
    # 最新在前：1110248..1110197 在第 1 页（10 条），最早的 3 条 1110190/1110182/1110175 在第 2 页
    nums = [1110175, 1110182, 1110190, 1110197, 1110204, 1110211, 1110218,
            1110225, 1110230, 1110235, 1110240, 1110244, 1110248]
    groups = [
        {"group": i, "task_name": f"Competitor-US-Last-30-days-{n}", "time": f"2026-12-30 06:{41 + i:02d}:04"}
        for i, n in enumerate(nums)
    ]
    newest_first = list(reversed(groups))
    p1 = [
        {"id": f"id_{g['group']}", "task": g["task_name"], "source": "查竞品",
         "time": g["time"][:16], "status": "已完成", "latest": idx == 0}
        for idx, g in enumerate(newest_first[:10])
    ]
    p2 = [
        {"id": f"id_{g['group']}", "task": g["task_name"], "source": "查竞品",
         "time": g["time"][:16], "status": "已完成", "latest": False}
        for g in newest_first[10:]
    ]
    z1 = _zip_b64([f"{r['task']}.xlsx" for r in p1])
    z2 = _zip_b64([f"{r['task']}.xlsx" for r in p2])
    return groups, {1: p1, 2: p2}, {1: z1, 2: z2}


def test_step13_paginates_13_tasks_across_two_pages_and_downloads_all(tmp_path: Path):
    groups, rows_by_page, zip_by_page = _make_13_tasks()
    html = _build_export_log_html(rows_by_page, zip_by_page)
    cfg = Config({"CAT": "DemoCat", "DATA_ROOT": str(tmp_path), "COMPETITOR_MONTH": "recent30", "DOWNLOAD_TIMEOUT": 15})
    ctx = StepContext(config=cfg, paths=Paths(cfg))
    out_dir = tmp_path / "dl"
    out_dir.mkdir()

    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(executable_path=find_chrome_path(), headless=True)
        except Exception as exc:
            pytest.skip(f"Chrome unavailable: {exc}")
        try:
            page = browser.new_page(accept_downloads=True)
            step = Step13CompetitorDownload()
            step.log = lambda *a: None
            saved = step._download_real(
                ctx, _FakeBrowser(html), page, str(out_dir), groups,
                earliest=datetime(2026, 12, 30, 6, 41, 0),
                latest=datetime(2026, 12, 30, 6, 56, 0),
            )
            checked_log = page.evaluate("() => window.__checkedLog")
            assert len(checked_log) == 2
            assert checked_log[0]["page"] == 1 and len(checked_log[0]["ids"]) == 10
            assert checked_log[1]["page"] == 2 and len(checked_log[1]["ids"]) == 3
            all_ids = {i for entry in checked_log for i in entry["ids"]}
            assert all_ids == {f"id_{g['group']}" for g in groups}
            # 两页均下载了独立 zip（不会同名覆盖）
            assert len(saved) == 2
            assert all(Path(p).is_file() and zipfile.is_zipfile(p) for p in saved)
            step._extract_zips(ctx, str(out_dir))
            extracted = {p.name for p in out_dir.glob("*.xlsx")}
            assert extracted == {f"{g['task_name']}.xlsx" for g in groups}
        finally:
            browser.close()


def test_step13_pagination_early_stops_when_all_on_page1_and_reports_missing_names(tmp_path: Path):
    groups, rows_by_page, zip_by_page = _make_13_tasks()
    html = _build_export_log_html(rows_by_page, zip_by_page)
    cfg = Config({"CAT": "DemoCat", "DATA_ROOT": str(tmp_path), "COMPETITOR_MONTH": "recent30", "DOWNLOAD_TIMEOUT": 15})
    ctx = StepContext(config=cfg, paths=Paths(cfg))

    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(executable_path=find_chrome_path(), headless=True)
        except Exception as exc:
            pytest.skip(f"Chrome unavailable: {exc}")
        try:
            page = browser.new_page(accept_downloads=True)
            step = Step13CompetitorDownload()
            step.log = lambda *a: None
            fb = _FakeBrowser(html)

            # 1) 所有目标任务都在第 1 页时，不应翻到第 2 页
            p1_groups = groups[8:]  # 5 个最新任务，全在第 1 页
            out1 = tmp_path / "dl1"
            out1.mkdir()
            step._download_real(
                ctx, fb, page, str(out1), p1_groups,
                earliest=datetime(2026, 12, 30, 6, 41, 0),
                latest=datetime(2026, 12, 30, 6, 56, 0),
            )
            visits = page.evaluate("() => window.__pageVisits")
            assert visits == [1]

            # 2) 真有缺失任务时，扫描全部分页后报错并包含缺失任务名和页数/行数
            missing_groups = list(groups) + [
                {"group": 13, "task_name": "Competitor-US-Last-30-days-9999999", "time": "2026-12-30 06:55:00"}
            ]
            out2 = tmp_path / "dl2"
            out2.mkdir()
            with pytest.raises(StepFailedError) as exc_info:
                step._download_real(
                    ctx, fb, page, str(out2), missing_groups,
                    earliest=datetime(2026, 12, 30, 6, 41, 0),
                    latest=datetime(2026, 12, 30, 6, 56, 0),
                )
            msg = str(exc_info.value)
            assert "Competitor-US-Last-30-days-9999999" in msg
            assert "已扫描 2 页共 13 行" in msg
        finally:
            browser.close()
