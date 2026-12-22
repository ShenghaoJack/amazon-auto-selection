"""SellerSprite account configuration shared by scheduling and login."""
import logging


def _truthy(value) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def backup_accounts(cfg) -> list[dict]:
    """解析 config SS_ACCOUNTS 中的**备用**账号(非 is_main 项) → [{account,password,note,index}]。

    SS_ACCOUNTS 统一账号列表(2026-09): 每项可带 is_main: true 标记主账号(随时可用);
    未标记的项均为备用账号(仅每天窗口起可导出)。无 is_main 项时(旧格式)全部视为备用。
    """
    items = _parse_accounts(cfg)
    return [_strip_main_flag(a) for a in items if not a.get("is_main")]


def account_plan(cfg) -> list[dict]:
    """统一账号计划(步骤11/12 配额换号用): 主账号在前 + 备用账号依次。

    主账号来源: SS_ACCOUNTS 中 is_main:true 的项(取首个);
    无 is_main 主项时回退旧字段 SS_ACCOUNT/SS_PASSWORD(缺省则无主账号)。
    备用账号 = SS_ACCOUNTS 中非主项(独立 Profile, 仅每天窗口起可用)。
    返回 [{kind: main|backup, index(备用序号), account, password, note}]。
    """
    items = _parse_accounts(cfg)
    mains = [a for a in items if a.get("is_main")]
    backups = [a for a in items if not a.get("is_main")]
    plan: list[dict] = []
    if mains:
        m = mains[0]
        legacy = str(cfg.get("SS_ACCOUNT") or "").strip()
        if legacy and legacy.casefold() != m["account"].casefold():
            logging.getLogger("pipeline").warning("卖家精灵主账号配置不一致，已采用 SS_ACCOUNTS 中标记的主账号")
        plan.append(
            {
                "kind": "main",
                "note": m.get("note") or "主账号",
                "account": m["account"],
                "password": m["password"],
            }
        )
    else:
        acc = str(cfg.get("SS_ACCOUNT", "") or "").strip()
        pwd = str(cfg.get("SS_PASSWORD", "") or "").strip()
        if acc:
            plan.append({"kind": "main", "note": "主账号", "account": acc, "password": pwd})
    for bi, b in enumerate(backups, 1):
        plan.append(
            {
                "kind": "backup",
                "index": bi,
                "account": b["account"],
                "password": b["password"],
                "note": b.get("note") or f"备用账号{bi}",
            }
        )
    return _reorder_by_active(cfg, plan)


def _reorder_by_active(cfg, plan: list[dict]) -> list[dict]:
    """SS_ACTIVE_ACCOUNT 手动指定本轮起始账号(优先级提到首位; 配额0仍自动换号兜底)。

    取值: 空/auto=默认(主账号优先); main(或"主账号")=主账号;
    backupN(或"备用N")=第 N 个备用; 也可直接填账号字符串(与 account 匹配, 忽略大小写)。
    手动指定仅调整**使用顺序**, 不绕过规则: 被指定为起点的备用账号仍受 20:00 窗口限制;
    该账号配额耗尽时仍自动换下一账号。
    """
    active = str(cfg.get("SS_ACTIVE_ACCOUNT", "") or "").strip().lower()
    if not active or active in ("auto", "自动", "0"):
        return plan
    idx = None
    for i, a in enumerate(plan):
        if str(a.get("account") or "").strip().lower() == active:
            idx = i
            break
        if a["kind"] == "main" and active in ("main", "主账号", "主"):
            idx = i
            break
        if a["kind"] == "backup" and active in (
            f"backup{a.get('index')}",
            f"备用{a.get('index')}",
            f"备用账号{a.get('index')}",
        ):
            idx = i
            break
    if idx is None:
        return plan
    target = plan.pop(idx)
    return [target] + plan


def _parse_accounts(cfg) -> list[dict]:
    """解析 SS_ACCOUNTS 原始列表 → 项含 account/password/note/is_main/index(原始序号)。"""
    out: list[dict] = []
    raw = cfg.get("SS_ACCOUNTS") or []
    if isinstance(raw, str):  # 容错: 单账号字符串
        raw = [raw]
    for i, item in enumerate(raw, 1):
        if isinstance(item, dict):
            acc = str(item.get("account") or "").strip()
            pwd = str(item.get("password") or "").strip()
            note = str(item.get("note") or "").strip()
            is_main = _truthy(item.get("is_main"))
        elif isinstance(item, str):
            acc, _, pwd = item.partition(":")
            acc, pwd = acc.strip(), pwd.strip()
            note = ""
            is_main = False
        else:
            continue
        if not acc:
            continue
        out.append(
            {
                "index": i,
                "account": acc,
                "password": pwd,
                "note": note or (f"主账号" if is_main else f"备用账号{i}"),
                "is_main": is_main,
            }
        )
    return out


def _strip_main_flag(a: dict) -> dict:
    return {
        "index": a["index"],
        "account": a["account"],
        "password": a["password"],
        "note": a.get("note") or f"备用账号{a['index']}",
    }


def main_credentials(cfg):
    main = next((acct for acct in account_plan(cfg) if acct["kind"] == "main"), {})
    return main.get("account", ""), main.get("password", "")
