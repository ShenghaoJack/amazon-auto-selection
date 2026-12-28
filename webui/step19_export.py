"""Step 19 standalone interactive HTML report exporter.

Reuses the live Step 19 panel markup, CSS, and JS directly from ``webui/index.html``,
``webui/step19-summary.css``, and ``webui/step19-summary.js`` so the exported offline
HTML report stays 100% synchronized with the WebUI panel.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from html import escape as html_escape
from pathlib import Path
from typing import Any

WEBUI_DIR = Path(__file__).resolve().parent

_STYLE_RE = re.compile(r"<style>(.*?)</style>", re.S)
_SEC19_RE = re.compile(
    r'(<section class="card fade-up" id="secStep19">.*?</section>)',
    re.S,
)
_JS19_START = "/* ============ 步骤19 新老品四维分析面板"
_JS19_END = "async function loadStdVocab(force)"


def safe_export_filename(cat: str) -> str:
    """Return a clean download filename for the Step 19 HTML report."""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "_", str(cat or "Step19").strip()).strip(" ._")
    if not cleaned:
        cleaned = "Step19"
    return f"{cleaned}-步骤19新老品四维分析报告.html"


def _safe_json_for_script(payload: Any) -> str:
    """Serialize JSON safely for inline <script> blocks without breaking out of </script>."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("</", "<\\/")
        .replace("<!--", "<\\!--")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _extract_panel_assets(webui_dir: Path) -> tuple[str, str, str, str, str]:
    index_html = (webui_dir / "index.html").read_text(encoding="utf-8")

    styles = _STYLE_RE.findall(index_html)
    base_css = "\n".join(styles)

    m_sec = _SEC19_RE.search(index_html)
    if not m_sec:
        raise RuntimeError("未能在 webui/index.html 中定位步骤19面板区块 (#secStep19)")
    sec_html = m_sec.group(1)

    start_idx = index_html.find(_JS19_START)
    end_idx = index_html.find(_JS19_END, start_idx if start_idx >= 0 else 0)
    if start_idx < 0 or end_idx < 0 or end_idx <= start_idx:
        raise RuntimeError("未能在 webui/index.html 中定位步骤19面板脚本区块")
    panel_js = index_html[start_idx:end_idx].rstrip()

    summary_css_path = webui_dir / "step19-summary.css"
    summary_css = summary_css_path.read_text(encoding="utf-8") if summary_css_path.is_file() else ""

    summary_js_path = webui_dir / "step19-summary.js"
    summary_js = summary_js_path.read_text(encoding="utf-8") if summary_js_path.is_file() else ""

    return base_css, summary_css, sec_html, panel_js, summary_js


def build_step19_panel_html(
    innovation_data: dict[str, Any],
    summary_data: dict[str, Any] | None = None,
    *,
    initial_sub: str = "",
    initial_tab: str = "",
    webui_dir: Path | None = None,
) -> str:
    """Build a self-contained offline interactive HTML report matching the live Step 19 panel."""
    if not isinstance(innovation_data, dict) or not innovation_data.get("ready"):
        raise ValueError("步骤 19 尚未生成可导出的分析数据。")

    src_dir = Path(webui_dir) if webui_dir else WEBUI_DIR
    base_css, summary_css, sec_html, panel_js, summary_js = _extract_panel_assets(src_dir)

    cat = str(innovation_data.get("cat") or "步骤19报告").strip()
    exported_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    offline_summary: dict[str, Any] | None = None
    if isinstance(summary_data, dict):
        offline_summary = dict(summary_data)
        offline_summary["can_generate"] = False
        if isinstance(offline_summary.get("progress"), dict) and offline_summary["progress"].get("state") == "running":
            offline_summary["progress"] = {
                **offline_summary["progress"],
                "state": "interrupted",
                "message": "导出时总结仍在后台生成，当前为离线静态快照。",
            }

    offline_css = """
body.s19-offline-export {
  margin: 0;
  padding: 20px 18px 48px;
  min-height: 100vh;
}
.s19-export-shell {
  max-width: 1440px;
  margin: 0 auto;
}
.s19-export-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 16px;
  margin-bottom: 14px;
  padding: 10px 14px;
  border-radius: 12px;
  background: var(--glass);
  border: 1px solid var(--line);
  font-size: 12.5px;
  color: var(--txt-2);
}
.s19-export-banner strong {
  color: var(--txt);
}
body.s19-offline-export #secStep19 {
  display: block;
  opacity: 1;
  transform: none;
  margin: 0;
}
body.s19-offline-export #s19Reload,
body.s19-offline-export #s19ExportHtml {
  display: none !important;
}
body.s19-offline-export .s19-tbl-wrap {
  max-height: 620px;
}
"""

    init_state = {
        "sub": str(initial_sub or "").strip(),
        "tab": str(initial_tab or "").strip(),
    }

    bootstrap_js = f"""
const $ = id => document.getElementById(id);
let selFile = "";
function toast() {{}}
function openWorkbenchPanel() {{}}
window.__S19_OFFLINE_DATA__ = {_safe_json_for_script(innovation_data)};
window.__S19_OFFLINE_SUMMARY__ = {_safe_json_for_script(offline_summary)};
window.__S19_OFFLINE_INIT__ = {_safe_json_for_script(init_state)};
const __origFetch = window.fetch ? window.fetch.bind(window) : null;
window.fetch = async function(input, init) {{
  const url = typeof input === "string" ? input : String(input && input.url || "");
  if (url.startsWith("/api/step19-innovation")) {{
    return {{
      ok: true,
      status: 200,
      async json() {{ return window.__S19_OFFLINE_DATA__; }},
      async text() {{ return JSON.stringify(window.__S19_OFFLINE_DATA__); }},
    }};
  }}
  if (url.startsWith("/api/step19-summary")) {{
    const payload = window.__S19_OFFLINE_SUMMARY__ || {{
      ok: true,
      pack: null,
      report: null,
      can_generate: false,
    }};
    return {{
      ok: true,
      status: 200,
      async json() {{ return payload; }},
      async text() {{ return JSON.stringify(payload); }},
    }};
  }}
  if (__origFetch) return __origFetch(input, init);
  throw new Error("离线报告不支持网络请求：" + url);
}};
async function api(url) {{
  if (String(url || "").startsWith("/api/step19-summary")) {{
    if (window.__S19_OFFLINE_SUMMARY__) return window.__S19_OFFLINE_SUMMARY__;
    throw new Error("本离线报告导出时尚未生成 AI 创新总结。");
  }}
  throw new Error("离线报告仅支持只读查看。");
}}
"""

    start_js = """
function __bootStep19Export() {
  const init = window.__S19_OFFLINE_INIT__ || {};
  if (init.sub) s19SelectedSub = init.sub;
  if (["arch", "cov", "newperf"].includes(init.tab)) s19ActiveTab = init.tab;
  loadStep19(true);
}
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", __bootStep19Export);
} else {
  __bootStep19Export();
}
"""

    safe_title = html_escape(f"{cat} · 步骤19 新老品四维分析报告")
    safe_cat = html_escape(cat)
    safe_exported = html_escape(exported_at)

    return (
        "<!doctype html>\n"
        '<html lang="zh-CN">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
        f"<title>{safe_title}</title>\n"
        f"<style>\n{base_css}\n{summary_css}\n{offline_css}\n</style>\n"
        "</head>\n"
        '<body class="s19-offline-export">\n'
        '<main class="s19-export-shell">\n'
        '  <div class="s19-export-banner">\n'
        f'    <span><strong>{safe_cat}</strong> · 步骤19 新老品四维分析离线交互报告（与面板内容实时同源）</span>\n'
        f'    <span>导出时间：{safe_exported} · 离线双击即可切换全部细分、品牌阶梯与 AI 创新总结</span>\n'
        "  </div>\n"
        f"  {sec_html}\n"
        "</main>\n"
        f"<script>\n{bootstrap_js}\n{panel_js}\n{summary_js}\n{start_js}\n</script>\n"
        "</body>\n"
        "</html>\n"
    )
