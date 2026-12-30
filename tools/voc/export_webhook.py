# -*- coding: utf-8 -*-
"""步骤20 VOC 细分产品类型 Top10 痛点/好评 固定 JSON 打包与外部接口推送。

单一真源：
- 固定 JSON 契约版本：`voc.subtype_top_points.v1`
- 全局外部接口配置：`workbench-settings/20_VOC外部接口设置.json`（所有类目共用，含脱敏与原子落盘）
- 类目推送审计记录：`<cat_root>/19_VOC报告/极速对齐分析/外部接口推送记录.json`（不落盘密钥）
"""
from __future__ import annotations

from datetime import datetime, timezone
import hmac
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

from tools.attr_stability.spec_io import write_json_atomic

SCHEMA_VERSION = "voc.subtype_top_points.v1"
DEFAULT_TOP_N = 10
MIN_TOP_N = 1
MAX_TOP_N = 50
DEFAULT_TIMEOUT_SEC = 15
MIN_TIMEOUT_SEC = 3
MAX_TIMEOUT_SEC = 120
AUTH_TYPES = ("none", "bearer", "header")

SETTINGS_DIR = Path(__file__).resolve().parents[2] / "workbench-settings"
SETTINGS_FILENAME = "20_VOC外部接口设置.json"
PUSH_HISTORY_REL = Path("19_VOC报告") / "极速对齐分析" / "外部接口推送记录.json"
ALIGNED_JSON_REL = Path("19_VOC报告") / "极速对齐分析" / "极速痛点好评对齐结果.json"
PIPELINE_SUMMARY_REL = Path("19_VOC报告") / "VOC流水线摘要.json"
MAX_PUSH_HISTORY = 30

_SETTINGS_LOCK = threading.Lock()
_HISTORY_LOCK = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def default_settings() -> dict[str, Any]:
    return {
        "enabled": False,
        "target_url": "",
        "auth_type": "none",
        "auth_header_name": "X-API-Key",
        "auth_token": "",
        "pull_api_key": "",
        "extra_headers": {},
        "timeout_sec": DEFAULT_TIMEOUT_SEC,
        "top_n": DEFAULT_TOP_N,
        "auto_push_on_step20": False,
        "updated_at": "",
        "updated_by": "",
    }


def settings_path(settings_dir: Path | None = None) -> Path:
    base = Path(settings_dir) if settings_dir is not None else SETTINGS_DIR
    return base / SETTINGS_FILENAME


def _mask_secret(secret: str) -> str:
    s = str(secret or "").strip()
    if not s:
        return ""
    if len(s) <= 6:
        return "*" * len(s)
    return f"{s[:3]}***{s[-3:]}"


def _clean_header_name(raw: Any, default: str = "X-API-Key") -> str:
    name = str(raw or "").strip() or default
    if any(ch in name for ch in "\r\n: ") or not name.isascii():
        raise ValueError(f"自定义鉴权 Header 名称非法：{name!r}")
    return name


def _validate_url(url: str, *, required: bool = False) -> str:
    u = str(url or "").strip()
    if not u:
        if required:
            raise ValueError("请先配置目标系统接口 URL")
        return ""
    parsed = urlparse(u)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("目标接口 URL 必须以 http:// 或 https:// 开头且包含有效主机地址")
    return u


def _clean_extra_headers(raw: Any) -> dict[str, str]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"额外请求头不是合法 JSON：{exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("额外请求头须为 JSON 对象（键值均为字符串）")
    cleaned: dict[str, str] = {}
    for k, v in raw.items():
        ks = str(k or "").strip()
        vs = str(v or "").strip()
        if not ks:
            continue
        if any(ch in ks for ch in "\r\n:") or not ks.isascii():
            raise ValueError(f"额外请求头名称非法：{ks!r}")
        if any(ch in vs for ch in "\r\n"):
            raise ValueError(f"额外请求头 {ks} 的值不能包含换行符")
        if ks.lower() in ("content-type", "content-length", "host", "authorization"):
            continue
        cleaned[ks] = vs
    return cleaned


def _clamp_int(raw: Any, default: int, lo: int, hi: int, label: str) -> int:
    if raw is None or raw == "":
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 须为整数") from exc
    if val < lo or val > hi:
        raise ValueError(f"{label} 须在 {lo}–{hi} 之间")
    return val


def load_settings(*, settings_dir: Path | None = None) -> dict[str, Any]:
    path = settings_path(settings_dir)
    cfg = default_settings()
    with _SETTINGS_LOCK:
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cfg.update(raw)
            except (OSError, json.JSONDecodeError):
                pass
    if cfg.get("auth_type") not in AUTH_TYPES:
        cfg["auth_type"] = "none"
    cfg["enabled"] = bool(cfg.get("enabled", False))
    cfg["auto_push_on_step20"] = bool(cfg.get("auto_push_on_step20", False))
    cfg["target_url"] = str(cfg.get("target_url") or "").strip()
    cfg["auth_header_name"] = str(cfg.get("auth_header_name") or "X-API-Key").strip() or "X-API-Key"
    cfg["auth_token"] = str(cfg.get("auth_token") or "").strip()
    cfg["pull_api_key"] = str(cfg.get("pull_api_key") or "").strip()
    cfg["extra_headers"] = cfg.get("extra_headers") if isinstance(cfg.get("extra_headers"), dict) else {}
    try:
        cfg["timeout_sec"] = max(MIN_TIMEOUT_SEC, min(MAX_TIMEOUT_SEC, int(cfg.get("timeout_sec") or DEFAULT_TIMEOUT_SEC)))
    except (TypeError, ValueError):
        cfg["timeout_sec"] = DEFAULT_TIMEOUT_SEC
    try:
        cfg["top_n"] = max(MIN_TOP_N, min(MAX_TOP_N, int(cfg.get("top_n") or DEFAULT_TOP_N)))
    except (TypeError, ValueError):
        cfg["top_n"] = DEFAULT_TOP_N
    return cfg


def public_settings(cfg: dict[str, Any] | None = None, *, settings_dir: Path | None = None) -> dict[str, Any]:
    """返回脱敏后的接口配置，绝不把明文密钥吐给前端。"""
    src = dict(cfg) if cfg is not None else load_settings(settings_dir=settings_dir)
    auth_token = str(src.pop("auth_token", "") or "")
    pull_key = str(src.pop("pull_api_key", "") or "")
    src["has_auth_token"] = bool(auth_token)
    src["auth_token_masked"] = _mask_secret(auth_token)
    src["has_pull_api_key"] = bool(pull_key)
    src["pull_api_key_masked"] = _mask_secret(pull_key)
    src["schema_version"] = SCHEMA_VERSION
    return src


def save_settings(
    patch: dict[str, Any],
    *,
    actor: str = "",
    settings_dir: Path | None = None,
) -> dict[str, Any]:
    """校验并原子保存全局 VOC 外部接口配置（留空密钥保持原值，显式 clear_* 才清空）。"""
    if not isinstance(patch, dict):
        raise ValueError("设置内容须为 JSON 对象")
    cur = load_settings(settings_dir=settings_dir)
    enabled = bool(patch["enabled"]) if "enabled" in patch else cur["enabled"]
    auto_push = bool(patch["auto_push_on_step20"]) if "auto_push_on_step20" in patch else cur["auto_push_on_step20"]
    target_url = _validate_url(
        patch["target_url"] if "target_url" in patch else cur["target_url"],
        required=bool(enabled or auto_push),
    )
    auth_type = str(patch.get("auth_type", cur["auth_type"]) or "none").strip().lower()
    if auth_type not in AUTH_TYPES:
        raise ValueError(f"不支持的鉴权方式：{auth_type}")
    auth_header_name = _clean_header_name(
        patch.get("auth_header_name", cur["auth_header_name"]),
        default="X-API-Key",
    )

    if patch.get("clear_auth_token"):
        auth_token = ""
    elif "auth_token" in patch and str(patch.get("auth_token") or "").strip():
        auth_token = str(patch["auth_token"]).strip()
        if any(ch in auth_token for ch in "\r\n"):
            raise ValueError("鉴权 Token 不能包含换行符")
    else:
        auth_token = cur["auth_token"]

    if patch.get("clear_pull_api_key"):
        pull_api_key = ""
    elif "pull_api_key" in patch and str(patch.get("pull_api_key") or "").strip():
        pull_api_key = str(patch["pull_api_key"]).strip()
        if any(ch in pull_api_key for ch in "\r\n"):
            raise ValueError("拉取接口密钥不能包含换行符")
    else:
        pull_api_key = cur["pull_api_key"]

    extra_headers = (
        _clean_extra_headers(patch["extra_headers"])
        if "extra_headers" in patch
        else cur["extra_headers"]
    )
    timeout_sec = _clamp_int(patch.get("timeout_sec", cur["timeout_sec"]), DEFAULT_TIMEOUT_SEC, MIN_TIMEOUT_SEC, MAX_TIMEOUT_SEC, "超时秒数")
    top_n = _clamp_int(patch.get("top_n", cur["top_n"]), DEFAULT_TOP_N, MIN_TOP_N, MAX_TOP_N, "Top N")

    updated = {
        "enabled": enabled,
        "target_url": target_url,
        "auth_type": auth_type,
        "auth_header_name": auth_header_name,
        "auth_token": auth_token,
        "pull_api_key": pull_api_key,
        "extra_headers": extra_headers,
        "timeout_sec": timeout_sec,
        "top_n": top_n,
        "auto_push_on_step20": auto_push,
        "updated_at": _now_iso(),
        "updated_by": str(actor or "").strip(),
    }
    path = settings_path(settings_dir)
    with _SETTINGS_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(path, updated)
    return public_settings(updated)


def verify_pull_api_key(provided: str, *, settings_dir: Path | None = None) -> bool:
    """校验外部系统拉取 /api/step20-voc/export 时提供的静态密钥（常量时间比对）。"""
    cand = str(provided or "").strip()
    if not cand or not cand.isascii() or len(cand) > 256:
        return False
    expected = load_settings(settings_dir=settings_dir).get("pull_api_key") or ""
    if not expected:
        return False
    return hmac.compare_digest(cand, expected)


def _to_int(val: Any) -> int:
    try:
        return int(round(float(val or 0)))
    except (TypeError, ValueError):
        return 0


def _to_float(val: Any) -> float:
    try:
        return round(float(val or 0), 1)
    except (TypeError, ValueError):
        return 0.0


def _build_top_points(
    subcategories: list[dict[str, Any]],
    *,
    polarity: str,
    total_side_mentions: int,
    top_n: int,
) -> list[dict[str, Any]]:
    is_pain = polarity == "pain"
    cnt_key = "痛点提及数" if is_pain else "好评提及数"
    opp_key = "好评提及数" if is_pain else "痛点提及数"
    rev_key = "痛点评论数" if is_pain else "好评评论数"
    sum_key = "代表痛点摘要" if is_pain else "代表好评摘要"

    valid = [r for r in (subcategories or []) if isinstance(r, dict) and _to_int(r.get(cnt_key)) > 0]
    valid.sort(
        key=lambda r: (
            -_to_int(r.get(cnt_key)),
            -_to_int(r.get(rev_key)),
            -_to_float(r.get("痛点占比(%)")) if is_pain else _to_float(r.get("痛点占比(%)")),
            str(r.get("大类") or ""),
            str(r.get("规范小类") or ""),
        )
    )

    denom = max(1, int(total_side_mentions))
    items: list[dict[str, Any]] = []
    for rank, r in enumerate(valid[:top_n], 1):
        mentions = _to_int(r.get(cnt_key))
        opposite = _to_int(r.get(opp_key))
        both = max(1, mentions + opposite)
        ratio = round(mentions / both * 100.0, 1)
        share_of_side = round(mentions / denom * 100.0, 1)
        entry: dict[str, Any] = {
            "rank": rank,
            "dimension": str(r.get("大类") or "").strip(),
            "point": str(r.get("规范小类") or "").strip(),
            "mentions": mentions,
            "reviews": _to_int(r.get(rev_key)),
            "share_of_pain_pct" if is_pain else "share_of_praise_pct": share_of_side,
            "pain_ratio_pct" if is_pain else "praise_ratio_pct": ratio,
            "opposite_mentions": opposite,
            "parents": _to_int(r.get("涉及父ASIN数")),
            "variants": _to_int(r.get("涉及子ASIN数") if r.get("涉及子ASIN数") is not None else r.get("涉及变体ASIN数")),
            "summary": str(r.get(sum_key) or "").strip(),
        }
        items.append(entry)
    return items


def build_voc_subtype_top_payload_from_data(
    cat: str,
    aligned: dict[str, Any],
    *,
    pipeline_summary: dict[str, Any] | None = None,
    top_n: int = DEFAULT_TOP_N,
) -> dict[str, Any]:
    """从已解析的 VOC 极速对齐结果组装固定 JSON（纯函数，便于单测与接口复用）。"""
    top_n = max(MIN_TOP_N, min(MAX_TOP_N, int(top_n or DEFAULT_TOP_N)))
    ps = pipeline_summary or {}
    fast_summary = aligned.get("summary") or {}
    by_subtype = aligned.get("by_subtype") or {}
    subtype_order = [
        str(row.get("细分产品类型") or "").strip()
        for row in (aligned.get("subtypes") or [])
        if isinstance(row, dict) and str(row.get("细分产品类型") or "").strip() in by_subtype
    ]
    for name in sorted(by_subtype.keys()):
        if name not in subtype_order:
            subtype_order.append(name)

    subtypes_out: list[dict[str, Any]] = []
    for name in subtype_order:
        s = by_subtype.get(name) or {}
        subcats = s.get("subcategories") or []
        praise = _to_int(s.get("praise_mentions"))
        pain = _to_int(s.get("pain_mentions"))
        total = _to_int(s.get("aspects")) or (praise + pain)
        subtypes_out.append({
            "subtype": name,
            "product_type": str(s.get("product_type") or "").strip(),
            "reviews": _to_int(s.get("reviews")),
            "parents": _to_int(s.get("parents")),
            "variants": _to_int(s.get("variants")),
            "praise_mentions": praise,
            "pain_mentions": pain,
            "total_mentions": total,
            "pain_ratio_pct": round(pain / max(1, praise + pain) * 100.0, 1),
            "top_pain_points": _build_top_points(subcats, polarity="pain", total_side_mentions=pain, top_n=top_n),
            "top_praise_points": _build_top_points(subcats, polarity="praise", total_side_mentions=praise, top_n=top_n),
        })

    # 兼容老批次缺少按细分聚合时的降级输出，确保外部系统始终拿到一致结构
    if not subtypes_out and (aligned.get("subcategories") or []):
        subcats = aligned.get("subcategories") or []
        praise = _to_int(fast_summary.get("praise_mentions")) or sum(_to_int(r.get("好评提及数")) for r in subcats)
        pain = _to_int(fast_summary.get("pain_mentions")) or sum(_to_int(r.get("痛点提及数")) for r in subcats)
        subtypes_out.append({
            "subtype": "全部商品",
            "product_type": "",
            "reviews": _to_int(ps.get("unique_reviews") or fast_summary.get("reviews")),
            "parents": _to_int(ps.get("parents")),
            "variants": 0,
            "praise_mentions": praise,
            "pain_mentions": pain,
            "total_mentions": praise + pain,
            "pain_ratio_pct": round(pain / max(1, praise + pain) * 100.0, 1),
            "top_pain_points": _build_top_points(subcats, polarity="pain", total_side_mentions=pain, top_n=top_n),
            "top_praise_points": _build_top_points(subcats, polarity="praise", total_side_mentions=praise, top_n=top_n),
        })

    total_praise = _to_int(fast_summary.get("praise_mentions")) or sum(s["praise_mentions"] for s in subtypes_out)
    total_pain = _to_int(fast_summary.get("pain_mentions")) or sum(s["pain_mentions"] for s in subtypes_out)
    total_reviews = _to_int(ps.get("unique_reviews") or fast_summary.get("reviews"))

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": _now_iso(),
        "source_generated_at": str(ps.get("generated_at") or fast_summary.get("generated_at") or ""),
        "category": str(cat or "").strip(),
        "voc_stage": str(ps.get("voc_stage") or fast_summary.get("voc_stage") or "need_only"),
        "top_n": top_n,
        "summary": {
            "subtype_count": len(subtypes_out),
            "total_reviews": total_reviews,
            "total_praise_mentions": total_praise,
            "total_pain_mentions": total_pain,
        },
        "subtypes": subtypes_out,
    }


def build_voc_subtype_top_payload(
    cat_root: str | Path,
    cat: str,
    *,
    top_n: int | None = None,
    settings_dir: Path | None = None,
) -> dict[str, Any]:
    """从类目目录读取步骤 20 VOC 产物并构建固定 JSON。"""
    root = Path(cat_root)
    aligned_path = root / ALIGNED_JSON_REL
    if not aligned_path.is_file():
        raise FileNotFoundError(f"类目「{cat}」尚未生成步骤 20 VOC 对齐结果（缺少 {aligned_path.name}）")
    try:
        aligned = json.loads(aligned_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"VOC 对齐结果读取失败：{exc}") from exc
    ps: dict[str, Any] = {}
    sum_path = root / PIPELINE_SUMMARY_REL
    if sum_path.is_file():
        try:
            ps = json.loads(sum_path.read_text(encoding="utf-8")) or {}
        except (OSError, json.JSONDecodeError):
            ps = {}
    use_top_n = top_n if top_n is not None else load_settings(settings_dir=settings_dir).get("top_n", DEFAULT_TOP_N)
    return build_voc_subtype_top_payload_from_data(cat, aligned, pipeline_summary=ps, top_n=use_top_n)


def read_push_history(cat_root: str | Path, *, limit: int = 10) -> list[dict[str, Any]]:
    path = Path(cat_root) / PUSH_HISTORY_REL
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        items = data.get("records") if isinstance(data, dict) else []
        if not isinstance(items, list):
            return []
        return items[: max(1, int(limit))]
    except (OSError, json.JSONDecodeError):
        return []


def _append_push_history(cat_root: str | Path, record: dict[str, Any]) -> None:
    path = Path(cat_root) / PUSH_HISTORY_REL
    with _HISTORY_LOCK:
        existing = read_push_history(cat_root, limit=MAX_PUSH_HISTORY)
        records = [record, *existing][:MAX_PUSH_HISTORY]
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(path, {"schema_version": SCHEMA_VERSION, "records": records})


def _default_http_post(url: str, headers: dict[str, str], body_bytes: bytes, timeout_sec: int) -> tuple[int, str]:
    req = Request(url, data=body_bytes, headers=headers, method="POST")
    try:
        with urlopen(req, timeout=timeout_sec) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            raw = resp.read(2048).decode("utf-8", errors="replace")
            return status, raw
    except HTTPError as exc:
        raw = ""
        try:
            raw = exc.read(2048).decode("utf-8", errors="replace")
        except Exception:
            pass
        return int(exc.code), raw


def push_voc_payload(
    cat_root: str | Path,
    cat: str,
    *,
    settings_dir: Path | None = None,
    config_override: dict[str, Any] | None = None,
    top_n: int | None = None,
    trigger: str = "manual",
    actor: str = "",
    http_post: Callable[[str, dict[str, str], bytes, int], tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """将当前类目的细分 Top10 痛点/好评固定 JSON 通过 HTTP POST 推送到目标外部系统。"""
    cfg = load_settings(settings_dir=settings_dir)
    if config_override:
        cfg.update({k: v for k, v in config_override.items() if v is not None})
    url = _validate_url(cfg.get("target_url", ""), required=True)
    timeout_sec = _clamp_int(cfg.get("timeout_sec"), DEFAULT_TIMEOUT_SEC, MIN_TIMEOUT_SEC, MAX_TIMEOUT_SEC, "超时秒数")
    use_top_n = _clamp_int(
        top_n if top_n is not None else cfg.get("top_n"),
        DEFAULT_TOP_N, MIN_TOP_N, MAX_TOP_N, "Top N",
    )
    payload = build_voc_subtype_top_payload(cat_root, cat, top_n=use_top_n, settings_dir=settings_dir)
    body_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    headers: dict[str, str] = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "auto-workflow-voc-webhook/1.0",
        "X-VOC-Schema-Version": SCHEMA_VERSION,
        "X-VOC-Category": quote(str(cat or ""), safe=""),
    }
    for k, v in (cfg.get("extra_headers") or {}).items():
        headers[str(k)] = str(v)
    auth_type = str(cfg.get("auth_type") or "none").lower()
    auth_token = str(cfg.get("auth_token") or "").strip()
    if auth_type == "bearer" and auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    elif auth_type == "header" and auth_token:
        hdr_name = _clean_header_name(cfg.get("auth_header_name"), default="X-API-Key")
        headers[hdr_name] = auth_token

    sender = http_post or _default_http_post
    t0 = time.monotonic()
    status_code = 0
    response_text = ""
    error_msg = ""
    ok = False
    try:
        status_code, response_text = sender(url, headers, body_bytes, timeout_sec)
        ok = 200 <= int(status_code) < 300
        if not ok:
            error_msg = f"目标接口返回 HTTP {status_code}"
    except URLError as exc:
        error_msg = f"网络请求失败：{exc.reason}"
    except TimeoutError:
        error_msg = f"请求超时（>{timeout_sec}s）"
    except Exception as exc:  # noqa: BLE001
        error_msg = f"推送异常：{exc}"
    elapsed_ms = int(round((time.monotonic() - t0) * 1000))

    record = {
        "pushed_at": _now_iso(),
        "ok": ok,
        "trigger": str(trigger or "manual"),
        "actor": str(actor or ""),
        "target_url": url,
        "status_code": status_code,
        "elapsed_ms": elapsed_ms,
        "payload_bytes": len(body_bytes),
        "subtype_count": payload["summary"]["subtype_count"],
        "top_n": use_top_n,
        "response_preview": str(response_text or "").strip()[:500],
        "error": error_msg,
    }
    _append_push_history(cat_root, record)
    return {
        "ok": ok,
        "record": record,
        "summary": payload["summary"],
        "error": error_msg,
    }


def maybe_auto_push_voc(
    cat_root: str | Path,
    cat: str,
    *,
    log: Callable[[str], None] | None = None,
    settings_dir: Path | None = None,
    http_post: Callable[[str, dict[str, str], bytes, int], tuple[int, str]] | None = None,
) -> dict[str, Any] | None:
    """步骤 20 完成后的可选自动推送：仅在全局启用且勾选自动推送时触发，失败仅告警不阻断步骤完成。"""
    cfg = load_settings(settings_dir=settings_dir)
    if not (cfg.get("enabled") and cfg.get("auto_push_on_step20") and cfg.get("target_url")):
        return None
    try:
        res = push_voc_payload(
            cat_root, cat,
            settings_dir=settings_dir,
            trigger="step20_auto",
            actor="pipeline",
            http_post=http_post,
        )
        rec = res["record"]
        if log:
            if res["ok"]:
                log(f"外部接口自动推送成功: HTTP {rec['status_code']} ({rec['elapsed_ms']}ms, "
                    f"{rec['subtype_count']} 个细分 Top{rec['top_n']}) → {rec['target_url']}")
            else:
                log(f"⚠ 外部接口自动推送失败(不阻断步骤20完成): {res['error']} → {rec['target_url']}")
        return res
    except Exception as exc:  # noqa: BLE001
        if log:
            log(f"⚠ 外部接口自动推送异常(不阻断步骤20完成): {exc}")
        return {"ok": False, "error": str(exc)}
