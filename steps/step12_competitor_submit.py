"""FR-12 查竞品(第三方数据平台): 提交导出任务。

输入: 全部变体清单(<CAT>-variants.txt, 2026-09-09 起步骤10 只写**过滤后**的
      变体=保留的子体 ∪ 保留的单变体产品自身; 缺失时从 <CAT>-results.jsonl 推导)
      + 卖家精灵平台登录态(浏览器 Profile)
输出: 提交记录 <CAT>/12_查竞品/<CAT>-submitted.json

逻辑: 变体分批(默认1000=BATCH_VARIANT) -> 逐组处理
      -> 三重去重(下载目录组文件/本地提交记录/平台含首ASIN任务)
      -> 清单指纹校验(变化强制清空记录重提)
      -> 浏览器逐组提交: 选站点->填ASIN->立即查询->等待表格
         ->取消勾选"展示所有变体"->真实点击导出->弹窗处理
      -> 记录提交(组号/时间/导出任务名)

容错: 本地记录+平台任务名双重去重; 指纹变化强制重提; 配额=组数;
      提交失败重试该组; 无变体清单时写出空提交记录保证 DONE 校验
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from datetime import datetime, timedelta

from core import (
    BrowserError,
    StepFailedError,
    read_json,
    read_jsonl,
    read_txt_lines,
    warn_missing,
    write_json,
)
from core.errors import WaitingForHuman
from steps._month_fallback import (  # noqa: E402
    MonthFallbackNeedsConfirm,
    MonthUnavailableError,
    confirm_or_auto,
    is_recent30,
    list_options,
    select_recent30,
)
from steps._ss_accounts import (
    QuotaExhausted,
    account_id,
    account_plan,
    login_as_account,
    notify_need_new_account,
    read_export_quota,
    wait_until_window,
)
from steps._browser_ux import click_by_text, click_verified, dismiss_sellersprite_promotions, first_visible, park_mouse
from steps.base import BaseStep, StepContext


class Step12CompetitorSubmit(BaseStep):
    number = 12
    title = "查竞品提交"
    description = "FR-12: 变体分批提交查竞品导出任务并记录提交记录"

    archive_dirs = ["12_查竞品"]

    LOOKUP_URL = "https://www.sellersprite.com/v3/competitor-lookup"
    EXPORT_LOG_URL = "https://www.sellersprite.com/v2/export-log"

    # 每次点击/导航后等待页面渲染的秒数(2026-09-24 用户要求):
    # 连续提交时, goto 后页面/站点下拉/月份下拉可能尚未渲染完成就去点, 导致
    # "月份下拉找不到 → 误判 2026-08 不存在 → 触发最近30天回退" 的偶发失败。
    # 在每个关键点击后留出渲染时间, 避免控件还没出来就操作下一步。
    _RENDER_WAIT = 1.5
    _DEFAULT_QUERY_TIMEOUT = 120
    _EXCLUDED_EXPORT_TEXTS = ("我的导出", "导出明细", "批量下载", "批量删除")

    @property
    def artifacts(self) -> list[str]:
        return [f"12_查竞品/{self._cat}-submitted.json"]

    def validate_upstream(self, ctx: StepContext) -> None:
        self._cat = ctx.config.cat
        if not self._cat:
            raise ValueError("配置缺少 CAT")

    def run(self, ctx: StepContext) -> None:
        cat = ctx.config.cat
        site = str(ctx.config.get("SITE", "美国") or "美国")
        batch_size = int(ctx.config.get("BATCH_VARIANT", 1000) or 1000)
        if batch_size <= 0:
            batch_size = 1000
        self.log(ctx, f"开始查竞品提交: CAT={cat} SITE={site} 每批={batch_size}")

        asins = self._load_variants(ctx, cat)
        # 过滤非标准商品 ASIN(2026-09-04 方案B): 纯数字 ISBN 型(如 0593334469=书名ASIN)
        # 非亚马逊商品, 卖家精灵无法查询(提交会导致整组查询失败)。标准商品 ASIN = 10位
        # 字母数字混合且以字母开头(B0/B00... 或字母开头旧ASIN); 纯数字/异常格式剔除。
        raw_n = len(asins)
        asins = [a for a in asins if self._is_product_asin(a)]
        if len(asins) != raw_n:
            self.log(ctx, f"过滤非标准 ASIN {raw_n - len(asins)} 个(纯数字ISBN型/格式异常, "
                          f"卖家精灵无法查询; 原 {raw_n} → {len(asins)})")
        fp = self._fingerprint(asins)
        self._submission_context = {"site": site, "period": str(ctx.config.get("COMPETITOR_MONTH", "") or "").strip()}
        self.log(ctx, f"变体清单: {len(asins)} 个, 指纹={fp}")

        submitted_path = ctx.resolve_artifact(self.artifacts[0])
        old = read_json(submitted_path, default=None)
        if old and old.get("submission_context") and old["submission_context"] != self._submission_context:
            raise StepFailedError("竞品站点或数据周期与现有提交记录不同；请核对后使用独立类目或重置对应步骤，避免复用旧周期任务")
        if old and old.get("groups") and not old.get("submission_context"):
            self.log(ctx, "⚠ 历史提交记录未记录站点与周期，无法自动核验其口径；请人工确认")
            self._submission_context = {}  # 不把未经验证的历史记录伪装成当前周期
        force = old is None or old.get("fingerprint") != fp
        groups: list[dict] = []
        if old is not None and old.get("fingerprint") == fp:
            groups = list(old.get("groups") or [])
            self.log(ctx, f"指纹一致, 沿用本地提交记录 {len(groups)} 组")
        elif old is not None:
            if old.get('groups'):
                raise WaitingForHuman('竞品清单已变化，但旧提交记录仍存在，不能自动覆盖或重复提交', hint='请核对旧任务后按流程重置对应步骤')
            self.log(ctx, "清单指纹变化，旧记录没有已提交任务")
        else:
            self.log(ctx, "无历史提交记录, 全新提交")

        batches = self._batch(asins, batch_size)
        if groups:
            for old_group in groups:
                index = old_group.get('group')
                if not isinstance(index, int) or index < 0 or index >= len(batches) or old_group.get('asins') != batches[index]:
                    raise StepFailedError('现有竞品提交记录与当前分组输入不一致或缺少完整输入，请核对后再续跑，避免混组或重复扣费')
                if old_group.get('status') == 'submitting':
                    raise WaitingForHuman(f"步骤12组{index}上次提交状态不确定", hint='请核对平台导出记录后再继续，避免重复扣费')
        self.log(ctx, f"变体共 {len(batches)} 组, 本次配额=组数={len(batches)}")

        if not batches:
            self.log(ctx, "无变体清单, 写出空提交记录(仅保证 DONE 校验)")
            self._save_submitted(submitted_path, fp, [])
            return

        # 账号计划: SS_ACCOUNTS 统一账号列表(is_main 主账号随时可用; 备用仅窗口后可导出);
        # 某组提交时提示配额耗尽 → 自动换下一账号继续未完成组; 全部耗尽 → 提醒供号后阻断
        accounts = account_plan(ctx.config)
        if len(accounts) > 1:
            self.log(
                ctx,
                "账号计划: " + "; ".join(
                    f"{a['note']}({'随时可用' if a['kind'] == 'main' else '20:00后可导出'})"
                    for a in accounts
                ),
            )
        todo: list[tuple[int, list[str]]] = list(enumerate(batches))
        self.log(ctx, f"待提交组 {len(todo)}; 账号计划 {len(accounts)} 个")
        for acct in accounts:
            if not todo:
                break
            if acct["kind"] == "backup":
                wait_until_window(ctx, lambda m: self.log(ctx, m))
            todo = self._run_account_batches(
                ctx, acct, todo, site, groups, fp, submitted_path, force
            )
        self._save_submitted(submitted_path, fp, groups)

        if todo:
            notify_need_new_account(
                ctx,
                f"步骤12 查竞品提交剩余 {len(todo)} 组; 主账号+备用账号配额均已耗尽",
            )
            raise StepFailedError(
                "卖家精灵查竞品提交配额耗尽: 主账号+备用账号均无剩余次数"
                f"(剩余 {len(todo)} 组)。请提供新账号加入 config.yaml SS_ACCOUNTS 后重跑续跑。"
            )
        self.log(ctx, f"提交记录已写入: {submitted_path}")

    def _save_submitted(self, path: str, fingerprint: str, groups: list[dict]) -> None:
        write_json(path, {"fingerprint": fingerprint, "groups": groups,
                          "submission_context": getattr(self, "_submission_context", {})})

    def _run_account_batches(
        self,
        ctx: StepContext,
        acct: dict,
        todo: list,
        site: str,
        groups: list[dict],
        fp: str,
        submitted_path: str,
        force: bool,
    ) -> list:
        """用指定账号提交一批组(含三重去重); 配额耗尽中断返回剩余组(换下一账号)。"""
        # 备用账号: 独立 Profile + 有头自动登录(use_cdp=False); 主账号走 CDP 直连默认值。
        # 2026-09-16: 必须 `with ... as` 绑定真浏览器 —— ctx.browser 返回的是租约
        # (SsBrowserLease), 直接赋值再用会报没有 new_page。
        backup = acct["kind"] != "main"
        shared_profile = bool(str(os.environ.get('PIPELINE_WORKBENCH_USER') or '').strip())
        from core.ss_lock import acquire, DEFAULT_WAIT_SECONDS
        account = str(acct.get("account") or "").strip().lower()
        if not account:
            raise StepFailedError("卖家精灵账号为空，无法安全区分导出任务")
        resource = "export-account:" + hashlib.sha256(account.encode("utf-8")).hexdigest()
        wait = float(ctx.config.get("SS_BROWSER_LOCK_WAIT", DEFAULT_WAIT_SECONDS) or 0)
        # 同一账号的导出记录是共享的，即使浏览器端口不同也必须串行创建任务。
        account_lease = acquire(wait_seconds=wait, label=f"{ctx.config.cat}·竞品导出", resource=resource,
                                log=lambda msg: self.log(ctx, msg))
        if account_lease.degraded:
            account_lease.release()
            raise StepFailedError("无法获取卖家精灵账号导出锁，停止提交以避免不同任务混淆")
        with account_lease, ctx.browser(
            "sellersprite",
            profile_dir=(ctx.paths.profile_ss_backup(acct["index"]) if backup and not shared_profile else None),
            use_cdp=(False if backup and not shared_profile else None),
        ) as b:
            page = None
            if not ctx.dry_run:
                page = b.new_page()
                page = self._ensure_login_for(ctx, b, page, acct) or page
            self.log(ctx, f"账号[{acct['note']}] 开始提交, 剩余待处理组 {len(todo)}")
            first_submitted = True
            for i, batch_asins in todo:
                first_asin = batch_asins[0]
                old_group = self._find_group(groups, i)
                old_task = (old_group or {}).get("task_name")
                if not force:
                    if old_group is not None:
                        self.log(ctx, f"组{i}: 本地提交记录已存在, 跳过提交")
                        continue
                    # 仅凭首个 ASIN 无法证明任务的周期、站点和完整商品组一致。
                    # 本地记录才可作为续跑依据，避免跨类目或跨周期复用平台旧任务。
                record = self._make_record(i, '', first_asin, batch_asins)
                record['status'] = 'submitting'
                if not ctx.dry_run:
                    record['account_id'] = account_id(acct['account'])
                groups.append(record)
                self._save_submitted(submitted_path, fp, groups)
                try:
                    task_name = self._submit_group(
                        ctx, b, page, site, batch_asins, first_asin, first_submitted
                    )
                except QuotaExhausted as exc:
                    groups.remove(record)
                    self.log(ctx, f"组{i}: [{acct['note']}] 导出配额耗尽({exc}) → 切换账号")
                    self._save_submitted(submitted_path, fp, groups)
                    return [(g, ba) for (g, ba) in todo if g >= i]
                except Exception as exc:
                    if '[MONTH_FALLBACK_CONFIRM]' in str(exc):
                        groups.remove(record)
                        self._save_submitted(submitted_path, fp, groups)
                        raise
                    if isinstance(exc, StepFailedError) and str(exc).startswith('查竞品提交最终失败'):
                        # _submit_group_real only emits this after failures before
                        # the export click; no remote submission needs recovery.
                        groups.remove(record)
                        self._save_submitted(submitted_path, fp, groups)
                        raise
                    self._save_submitted(submitted_path, fp, groups)
                    raise StepFailedError(f'步骤12组{i}提交未能确认，请核对平台导出记录后再继续，避免重复扣费：{exc}') from exc
                first_submitted = False
                record['task_name'] = task_name
                record['time'] = self.now()
                record['status'] = 'submitted'
                self._save_submitted(submitted_path, fp, groups)
                self.log(ctx, f"组{i}: 提交成功, 任务名={task_name}")
            return []

    def _ensure_login_for(self, ctx: StepContext, b, page, acct: dict) -> None:
        """每次显式建立指定账号的会话，不能仅凭 Profile 已登录推测身份。"""
        return login_as_account(b, page, acct)

    def _load_variants(self, ctx: StepContext, cat: str) -> list[str]:
        """读取变体清单; 缺失时从 results.jsonl 推导(多变体取子体, 单变体取自身)。"""
        vpath = ctx.paths.cat_file(f"{cat}-variants.txt")
        if os.path.exists(vpath):
            return read_txt_lines(vpath)
        rpath = ctx.paths.cat_file(f"{cat}-results.jsonl")
        if os.path.exists(rpath):
            asins: list[str] = []
            seen: set[str] = set()
            for rec in read_jsonl(rpath):
                vas = rec.get("variant_asins") or []
                if vas:
                    for a in vas:
                        if a and a not in seen:
                            seen.add(a)
                            asins.append(a)
                else:
                    req = rec.get("request_asin")
                    if req and req not in seen:
                        seen.add(req)
                        asins.append(req)
            self.log(ctx, f"从 {cat}-results.jsonl 推导变体清单 {len(asins)} 个")
            return asins
        warn_missing(vpath, f"{cat}-variants.txt")
        warn_missing(rpath, f"{cat}-results.jsonl")
        return []

    def _fingerprint(self, asins: list[str]) -> str:
        content = f"数量:{len(asins)}\n" + "\n".join(asins)
        return hashlib.md5(content.encode("utf-8")).hexdigest()

    @staticmethod
    def _is_product_asin(a: str) -> bool:
        """标准亚马逊商品 ASIN 判定(2026-09-04 方案B): 10 位字母数字且以字母开头。
        纯数字 10 位 = ISBN 型(书籍 ASIN, 如 0593334469), 卖家精灵无法查询 → 剔除。
        """
        s = str(a or "").strip()
        if len(s) != 10 or not s.isalnum():
            return False
        return s[0].isalpha()

    def _batch(self, asins: list[str], size: int) -> list[list[str]]:
        return [asins[i:i + size] for i in range(0, len(asins), size)]

    def _find_group(self, groups: list[dict], group_num: int) -> dict | None:
        for g in groups:
            if g.get("group") == group_num:
                return g
        return None

    def _make_record(self, group: int, task_name: str, first_asin: str, asins: list[str]) -> dict:
        return {
            "group": group,
            "time": self.now(),
            "task_name": task_name,
            "first_asin": first_asin,
            "asins": list(asins),
        }

    def _group_downloaded(self, ctx: StepContext, group_num: int, task_name: str | None) -> bool:
        """检查 ①: 下载目录(13_查竞品下载)是否已有该组文件。"""
        d13 = ctx.paths.step_dir(13)
        if os.path.exists(os.path.join(d13, f"组{group_num}.xlsx")):
            return True
        if task_name:
            prefix = self._safe_filename(task_name)
            for name in os.listdir(d13):
                if name.startswith(prefix) and name.endswith((".xlsx", ".zip")):
                    return True
        return False

    def _platform_task_name(self, ctx: StepContext, b, page, first_asin: str) -> str | None:
        """检查 ③: 平台"我的导出"是否已有含首 ASIN 的任务, 命中返回任务名。"""
        if ctx.dry_run:
            mock = b.mock_sellersprite(ctx)
            try:
                tasks = mock.export_log_ready()
            except Exception:
                return None
            for t in tasks or []:
                name = str(t.get("task") or t.get("task_name") or "")
                if name and (first_asin in name or first_asin[:8] in name):
                    return name
            return None
        return self._platform_task_name_real(b, page, first_asin)

    def _platform_task_name_real(self, b, page, first_asin: str) -> str | None:
        try:
            b.goto(page, self.EXPORT_LOG_URL, timeout=60000)
            b.wait_selector(page, "table", timeout=30000)
            trs = page.locator("table tbody tr, table tr").all()
            for tr in trs:
                cells = [c.inner_text().strip() for c in tr.locator("td").all()]
                for c in cells:
                    if first_asin in c:
                        return c
            for tr in trs:
                cells = [c.inner_text().strip() for c in tr.locator("td").all()]
                for c in cells:
                    if first_asin[:8] in c:
                        return c
        except Exception:
            pass
        return None

    @staticmethod
    def _parse_export_time(value: str) -> datetime | None:
        """解析平台导出时间(分钟精度, 如 '2026-08-25 15:15'); 解析失败返回 None。"""
        s = str(value or "").strip()
        if not s:
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M", "%Y.%m.%d %H:%M"):
            try:
                return datetime.strptime(s, fmt)
            except ValueError:
                continue
        return None

    def _export_task_snapshot(self, b, page) -> set[str]:
        """读取导出前的任务名，作为识别本次新任务的基线。"""
        b.goto(page, self.EXPORT_LOG_URL, timeout=60000)
        b.wait_selector(page, "table", timeout=30000)
        try:
            page.wait_for_selector("table tbody tr td", timeout=5000)
        except Exception:
            pass
        names = set()
        for tr in page.locator("table tbody tr, table tr").all():
            cells = [c.inner_text().strip() for c in tr.locator("td").all()]
            if len(cells) >= 5 and cells[1].strip():
                names.add(cells[1].replace("最新", "").strip())
        return names

    def _wait_export_task_created(self, ctx: StepContext, b, page, month: str,
                                  submitted_at: datetime,
                                  wait_sec: int = 120, interval: int = 10,
                                  previous_names: set[str] | None = None) -> str | None:
        """点击导出后, 在"我的导出"确认本次提交的任务**已创建**, 返回真实任务名(未创建→None)。

        口径与步骤13 的候选过滤一致(列位 2026-09 实测: tds[1]=任务名/t[2]=来源/t[3]=时间/t[4]=状态):
        来源含"查竞品" + 任务名含目标月(兼容 2026-08 / 2026.08) + 时间 >= 本次提交-90s。
        **存在即算创建成功**(状态可为 创建/导出中/已完成; 是否完成交给步骤13 轮询),
        因为本步只需确认"提交生效", 不必等导出完成。
        """
        grace = timedelta(seconds=90)
        # ★ 2026-10-26 修: `COMPETITOR_MONTH` 允许填「最近30天」这类**周期选项**（不是月份）。
        #   实测 Dehumidifiers 填了「最近30天」→ `month_key="最近30天"` 被拿去匹**任务名**，
        #   而平台导出任务名里根本没有这个词 → 10 行导出记录全部被跳过 → 误判"提交未生效"，
        #   实际上任务已经创建（配额已扣）。这种情况**只按时间过滤**：
        #   本次提交的新任务，其导出台账时间一定 ≥ submitted_at - 90s。
        if is_recent30(month):
            month_key = ""
        else:
            month_key = str(month or "").replace("-", ".")
        deadline = time.monotonic() + max(10, int(wait_sec))
        while True:
            seen = 0
            try:
                b.goto(page, self.EXPORT_LOG_URL, timeout=60000)
                b.wait_selector(page, "table", timeout=30000)
                try:
                    page.wait_for_selector("table tbody tr td", timeout=5000)
                except Exception:
                    pass
                trs = page.locator("table tbody tr, table tr").all()
                matched: list[tuple[str, str, str]] = []
                for tr in trs:
                    cells = [c.inner_text().strip() for c in tr.locator("td").all()]
                    if len(cells) < 5:
                        continue
                    name = cells[1].replace("最新", "").strip()
                    source = cells[2] or ""
                    time_raw = (cells[3] or "").split("\n")[0].strip()
                    if not name or not source:
                        continue
                    if previous_names is not None and name in previous_names:
                        continue
                    seen += 1
                    if "查竞品" not in source:
                        continue
                    if month_key and month_key not in name.replace("-", "."):
                        continue
                    t = self._parse_export_time(time_raw)
                    if t is not None and t < submitted_at - grace:
                        continue
                    matched.append((name, source, time_raw))
                if len(matched) > 1:
                    raise StepFailedError("导出后出现多个新竞品任务，无法确认本次任务，请核对平台记录")
                if matched:
                    name, source, time_raw = matched[0]
                    self.log(ctx, f"导出任务已创建: {name}(来源={source}, 时间={time_raw}; "
                                  f"我的导出共 {seen} 行)")
                    return name
                self.log(ctx, f"等待导出任务出现... 我的导出 {seen} 行, 暂未匹配到本次提交的查竞品任务")
            except StepFailedError:
                raise
            except Exception as exc:  # noqa: BLE001 - 页面异常不致命, 轮询重试
                self.log(ctx, f"查询'我的导出'异常(将重试): {exc}")
            if time.monotonic() >= deadline:
                return None
            time.sleep(max(3, int(interval)))

    def _submit_group(
        self,
        ctx: StepContext,
        b,
        page,
        site: str,
        batch_asins: list[str],
        first_asin: str,
        is_first_group: bool,
    ) -> str:
        if ctx.dry_run:
            mock = b.mock_sellersprite(ctx)
            result = mock.competitor_submit(batch_asins, site)
            return result.get("task_name") or self._fallback_task_name(site, first_asin)
        return self._submit_group_real(ctx, b, page, site, batch_asins, is_first_group)

    def _submit_group_real(
        self,
        ctx: StepContext,
        b,
        page,
        site: str,
        batch_asins: list[str],
        is_first_group: bool,
    ) -> str:
        first_asin = batch_asins[0]
        month = str(ctx.config.get("COMPETITOR_MONTH", "") or "")
        force = str(ctx.config.get("SS_FORCE_RESUBMIT", "") or "").strip().lower() in (
            "1", "true", "yes", "on",
        )
        last_err = ""
        for attempt in range(3):
            submission_may_exist = False
            try:
                if force:
                    self.log(ctx, "SS_FORCE_RESUBMIT=true, 跳过平台任务复用, 强制重新提交")
                try:
                    previous_names = self._export_task_snapshot(b, page)
                except Exception as exc:
                    raise StepFailedError(f"无法读取导出前的任务清单，未提交以避免混淆周期: {exc}") from exc
                b.goto(page, self.LOOKUP_URL, timeout=60000)
                time.sleep(self._RENDER_WAIT)                 # 页面导航后等渲染
                dismiss_sellersprite_promotions(page, lambda m: self.log(ctx, m))
                self._select_site(ctx, page, site)
                time.sleep(self._RENDER_WAIT)                 # 选站点后等下拉/页面刷新
                self._select_month(ctx, page, month)
                time.sleep(self._RENDER_WAIT)                 # 选月份后等下拉/页面刷新
                self._fill_asins(ctx, page, batch_asins)
                time.sleep(self._RENDER_WAIT)                 # 填 ASIN 后等输入框/联动控件渲染
                dismiss_sellersprite_promotions(page, lambda m: self.log(ctx, m))
                self._click_by_text(ctx, page, "立即查询", required=True)
                time.sleep(self._RENDER_WAIT)                 # 点查询后等结果表格/遮罩加载
                query_timeout = self._query_wait_timeout(ctx)
                self._wait_query_results(
                    ctx, b, page, first_asin=first_asin, attempt=attempt + 1,
                    timeout_sec=query_timeout,
                )
                self._uncheck_show_all_variants(ctx, page)
                time.sleep(self._RENDER_WAIT)                 # 取消勾选后等列表刷新
                self._check_quota(ctx, page)  # 配额提示"当天剩余0次"→ 抛 QuotaExhausted 换号
                submission_may_exist = True  # 导出点击可能立即生效；失败后不可盲目重试
                export_click_at = datetime.now()
                try:
                    self._click_export(ctx, page)
                    time.sleep(self._RENDER_WAIT)                 # 点导出后等弹窗渲染
                    self._handle_export_dialog(ctx, page, first_group=is_first_group)
                except Exception as click_exc:
                    # 点击或弹窗处理超时时，先自动核对一次「我的导出」：若任务已真实创建则直接认领，避免无谓卡死人工
                    try:
                        recovered = self._wait_export_task_created(
                            ctx, b, page, month, export_click_at, previous_names=previous_names
                        )
                    except Exception:
                        recovered = None
                    if recovered:
                        self.log(
                            ctx,
                            f"导出点击/弹窗出现异常({click_exc})，但已在'我的导出'确认任务已生成: {recovered}，自动认领继续",
                        )
                        return recovered
                    raise
                # 2026-09-10: 点击导出后必须确认任务**真实创建**在"我的导出"里, 否则视为提交未生效;
                # 不再用兜底任务名当成功(会掩盖"导出没生效" → 下游 step13 拿到空数据)。
                # 校验口径与步骤13 完全一致(来源=查竞品 + 任务名含目标月 + 时间>=本次提交-90s),
                # **不按 ASIN 匹配**——平台任务名常不含 ASIN(实测如 Competitor-US-2026.08-293265),
                # 按 ASIN 匹配会把"已创建"误判成"未生成"(2026-09-10 实战踩坑)。
                submitted_at = datetime.now()
                real = self._wait_export_task_created(ctx, b, page, month, submitted_at, previous_names=previous_names)
                if not real:
                    raise StepFailedError(
                        f"导出任务未在'我的导出'生成(首ASIN={first_asin}, "
                        f"提交时间={submitted_at.strftime('%H:%M:%S')}), 提交未生效"
                    )
                return real
            except QuotaExhausted:
                raise  # 配额耗尽不重试(重试无意义), 直接冒泡由外层换号
            except Exception as exc:
                # 待弹窗确认(目标月缺失): 立即失败让弹窗出现, 不重试(2026-09-30)
                if "[MONTH_FALLBACK_CONFIRM]" in str(exc):
                    raise
                if submission_may_exist:
                    raise StepFailedError(f"导出可能已提交，但未能唯一确认任务；请先核对平台导出记录，避免重复扣费: {exc}") from exc
                if "导出任务未在'我的导出'生成" in str(exc):
                    last_err = str(exc)
                    if attempt < 2:
                        self.log(ctx, f"组{first_asin} 第{attempt + 1}次导出未确认生成，"
                                      "重新检查平台任务后再次导出；可能重复消耗配额")
                        continue
                    break
                last_err = str(exc)
                self.log(ctx, f"组{first_asin} 第{attempt + 1}次提交失败: {last_err}")
        raise StepFailedError(f"查竞品提交最终失败({first_asin}): {last_err}")

    def _check_quota(self, ctx: StepContext, page) -> None:
        """点击导出前悬停读取配额 tooltip; '当天剩余0次' → 抛 QuotaExhausted 触发换号。

        检测不到 tooltip(页面结构变化)不拦截, 保持原行为(点击导出由后续结果判定)。
        """
        try:
            remaining, hint = read_export_quota(
                page,
                "button:has-text('导出'):not([disabled]), [class*=export-btn]:not([disabled]), [class*=export]:not([disabled])",
            )
            if remaining == 0:
                raise QuotaExhausted(hint or "当天剩余0次(快速导出2000条已用尽)")
            if remaining is not None:
                self.log(ctx, f"导出配额: 当前账号当天剩余 {remaining} 次")
        except QuotaExhausted:
            raise
        except Exception as exc:
            self.log(ctx, f"配额检测异常(忽略, 继续导出): {exc}")

    def _ensure_login_real(self, ctx: StepContext, b, page) -> None:
        from core.browser import BrowserAutomation
        if BrowserAutomation.login_verified(b.profile_dir):
            self.log(ctx, "卖家精灵已登录(本轮已确认)")
            return
        b.goto(page, "https://www.sellersprite.com/")
        if b.check_sellersprite_login(page):
            self.log(ctx, "卖家精灵已登录")
            return
        main_acct = next((a for a in account_plan(ctx.config) if a.get("kind") == "main"), {})
        account = str(main_acct.get("account", "") or "")
        password = str(main_acct.get("password", "") or "")
        if account and password and b.login_sellersprite(page, account, password):
            self.log(ctx, "卖家精灵自动登录成功")
            return
        raise BrowserError("卖家精灵未登录, 请检查卖家精灵主账号配置(SS_ACCOUNTS/SS_ACCOUNT)或手动登录 Profile")

    def _select_site(self, ctx: StepContext, page, site: str) -> None:
        """选站点(需求文档技术路线: 下拉选择 mousedown+click 展开 -> 文本模糊匹配)。

        查竞品页站点为 el-select.market-select(2026-09 实测): 点击展开下拉,
        点选可见的精确文本选项。
        """
        if not site:
            return
        try:
            # 2026-09-16: 只点可见候选 + 点前退遮挡(原 .first.click 会盲取第一个匹配,
            # 可能点到视野外元素 → 页面被滚动 + 鼠标悬停顶栏 → 顶栏菜单盖住页面)
            if not click_verified(page, "[class*=market-select] input", what="站点下拉",
                                  timeout=8000, log=lambda m: self.log(ctx, m)):
                raise BrowserError("未找到可见的站点下拉")
            # 页面有多个下拉(排序/筛选等), 必须等**目标文本对应的可见选项**
            option = page.locator(".el-select-dropdown__item:visible").filter(
                has_text=site
            ).first
            option.wait_for(state="visible", timeout=5000)
            option.click(timeout=5000)
            park_mouse(page)
            selected = first_visible(page, '[class*=market-select] input')
            if selected is None or site not in str(selected.input_value() or ''):
                raise BrowserError(f'所选站点无法验证为 {site}')
            self.log(ctx, f"已选择站点: {site}")
        except Exception as exc:
            raise BrowserError(f'站点选择或核验失败，停止以避免使用错误站点: {site}') from exc

    def _select_month(self, ctx: StepContext, page, month: str) -> None:
        """选月份(需求文档技术路线: 下拉选择; 查竞品页日期为 el-select.date-select)。

        选项如 最近30天/2026-07/2026-06..., 按文本精确匹配 COMPETITOR_MONTH,
        点击后校验输入框值(防静默用错日期)。
        2026-09: 配置值 = recent30 时直接选「最近30天」; 目标月份在下拉中不存在时
        询问用户是否改用「最近30天」替代并写回 config(webui 子进程自动替代)。
        """
        if not month:
            self.log(ctx, "告警: COMPETITOR_MONTH 未配置, 使用页面默认日期")
            return
        if is_recent30(month):
            try:
                select_recent30(page, "[class*=date-select] input",
                                log=lambda m: self.log(ctx, m))
            except Exception as exc:
                raise BrowserError(f"查竞品日期(最近30天)选择失败: {exc}") from exc
            return
        try:
            if not click_verified(page, "[class*=date-select] input", what="月份下拉",
                                  timeout=8000, log=lambda m: self.log(ctx, m)):
                raise BrowserError("未找到可见的日期输入框")
            option = page.locator(".el-select-dropdown__item:visible").filter(
                has_text=month
            ).first
            option.wait_for(state="visible", timeout=5000)
            option.click(timeout=5000)
            _inp = first_visible(page, "[class*=date-select] input") or \
                page.locator("[class*=date-select] input").first
            val = _inp.input_value()
            if month not in val:
                raise BrowserError(f"日期选择后输入框值异常: {val!r}")
            park_mouse(page)
            self.log(ctx, f"已选择月份: {month}")
        except MonthUnavailableError as exc:
            raise BrowserError(str(exc)) from exc
        except Exception as exc:
            if getattr(self, '_strict_retry_context', False):
                raise BrowserError(f'重导时无法确认原周期 {month}，不允许自动切换周期') from exc
            # 目标月可能尚未被平台提供: 列出可用选项, 再询问是否用最近30天替代
            opts: list[str] = []
            try:
                click_verified(page, "[class*=date-select] input", what="月份下拉(列选项)",
                               timeout=8000, log=lambda m: self.log(ctx, m))
                opts = list_options(page, "[class*=date-select] input")
            except Exception:  # noqa: BLE001
                pass
            if opts:
                self.log(ctx, "卖家精灵查竞品日期下拉可用选项: " + " / ".join(opts[:40]))
            try:
                confirm_or_auto(ctx, "COMPETITOR_MONTH", month, opts,
                                log=lambda m: self.log(ctx, m))
            except MonthFallbackNeedsConfirm as need:
                raise BrowserError(
                    f"[MONTH_FALLBACK_CONFIRM] COMPETITOR_MONTH 目标月 {need.month} 在下拉中不存在; "
                    f"请在网页弹窗确认是否改写为「最近30天」(不同意则保持原值, 自行处理配置)"
                ) from need
            except MonthUnavailableError:
                raise BrowserError(
                    f"查竞品日期选择失败: {month}(下拉中不存在, 且未采用最近30天替代; "
                    f"请修改配置 COMPETITOR_MONTH 后重跑), {exc}"
                ) from exc
            # CLI 用户确认: 配置 COMPETITOR_MONTH 已写为「最近30天」(改动已记日志, 不备份) →
            # **停止本步骤**, 由用户重新运行(再次运行将直接选最近30天)
            raise BrowserError(
                f"目标月份 {month} 在下拉中不存在: 配置 COMPETITOR_MONTH 已改为「最近30天」(见上方日志), "
                f"本次运行停止——请重新运行本步骤(步骤12)"
            ) from exc

    def _fill_asins(self, ctx: StepContext, page, batch_asins: list[str]) -> None:
        """填入变体ASIN(**空格分隔**, 单行输入框, 2026-09-04 实测修正)。

        查竞品页 ASIN 输入框为**单行 input**(非 textarea), 多个 ASIN 必须用
        **空格**隔开——换行/逗号分隔在该输入框只识别第一个 ASIN(曾用 "\n".join,
        结果只填入首个 0593334469, 其余连成一个串 → 平台识别成一个 ASIN → 报错)。
        输入框默认为 disabled(2026-09 实测), 需 JS 解除后填入。
        2026-09-04 修复(完整写入, 不依赖重填): Playwright `fill()` 对
        Element-UI 受控输入框是高层模拟, 偶发**吞首字符**(首个 ASIN 丢 "B0"),
        且不抛异常静默成功。改为 **原生 value setter + input 事件**一次性写入
        (Vue 受控组件能识别、内容一次完整), 写后**读回校验**——按空白拆出的
        ASIN 数必须等于提交数且首 ASIN 完整, 否则即报错(不重填不静默)。
        """
        first = str(batch_asins[0]).strip()
        text = " ".join(batch_asins)   # 空格分隔(单行输入框要求)
        sel = "input[placeholder*='ASIN'], textarea[placeholder*='ASIN']"
        # 2026-09-16: 只取**可见且不在顶栏内**的候选(原 .first 可能盲取到隐藏/顶栏里的同名元素)
        inp = first_visible(page, sel) or page.locator(sel).first
        try:
            if not inp.is_editable():
                page.evaluate(
                    """(sel) => {
                        const el = document.querySelector(sel);
                        if (el) el.removeAttribute('disabled');
                    }""",
                    sel,
                )
        except Exception:
            pass
        # 原生写入(在已定位元素上直接执行): 受控组件(Vue)需触发 input/change 更新 model,
        # 一次写入完整不吞首字符; 不做 fill→fill2→keyboard 重试链(根因在写入方式)
        inp.evaluate(
            """(el, text) => {
                const tag = el.tagName;
                if (tag === "TEXTAREA") {
                    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set.call(el, text);
                } else {
                    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(el, text);
                }
                el.dispatchEvent(new Event("input", {bubbles: true}));
                el.dispatchEvent(new Event("change", {bubbles: true}));
                return "ok";
            }""",
            text,
        )
        # 读回校验: 按空白拆出 ASIN 数必须等于提交数 且 首 ASIN 完整存在
        # (防吞前缀/换行未被识别/截断等静默错误), 不完整立即报错不重填
        cur = ""
        try:
            cur = inp.input_value()
        except Exception:
            pass
        got = [p for p in cur.replace("\n", " ").split(" ") if p.strip()]
        self.log(ctx, f"填入校验: 提交 {len(batch_asins)} 个, 输入框识别 {len(got)} 个, 首={got[0] if got else '(空)'!r}")
        if [x.strip().upper() for x in got] == [str(x).strip().upper() for x in batch_asins]:
            self.log(ctx, f"已填入变体ASIN {len(batch_asins)} 个(空格分隔, 原生写入+读回校验通过)")
            park_mouse(page)     # 填完把鼠标挪回内容区(避免顶栏 hover 菜单盖住按钮)
            return
        raise StepFailedError(
            f"填 ASIN 不完整或列表不一致: 提交 {len(batch_asins)} 个, 输入框识别 {len(got)} 个"
            f"(首 ASIN {first!r} 完整={first in got}); 实际值前120字符: {cur[:120]!r}, "
            f"疑似输入框类型/分隔符不符, 请人工检查后重跑"
        )

    def _click_by_text(self, ctx: StepContext, page, text: str, required: bool = False) -> bool:
        """按文本点击(2026-09-16: 走 `_browser_ux.click_by_text` —— 可见候选 + 命中判定 + 短超时)。

        2026-12-16: 对「立即查询」优先匹配可见且未禁用的按钮元素, 避免误点到含同名文案的非按钮节点。
        """
        if text == "立即查询" and hasattr(page, "locator"):
            if click_verified(
                page,
                "button:has-text('立即查询'):not([disabled]):not(.is-disabled), "
                "[role='button']:has-text('立即查询'):not([disabled]):not(.is-disabled), "
                "[class*=search-btn]:has-text('查询'):not([disabled]):not(.is-disabled)",
                what="按钮「立即查询」",
                timeout=8000,
                log=lambda m: self.log(ctx, m),
            ):
                return True
        if click_by_text(page, text, what=f"文本「{text}」", timeout=8000,
                         log=lambda m: self.log(ctx, m)):
            return True
        if required:
            raise StepFailedError(f"未找到可点击元素: {text}")
        return False

    def _query_wait_timeout(self, ctx: StepContext) -> int:
        """查询结果等待超时(秒): 优先读取 `QUERY_WAIT_TIMEOUT`, 其次 `DOWNLOAD_TIMEOUT`, 默认 120s。"""
        cfg = getattr(ctx, "config", None) or {}
        for key in ("QUERY_WAIT_TIMEOUT", "DOWNLOAD_TIMEOUT"):
            try:
                val = int(cfg.get(key, 0) or 0)
            except (TypeError, ValueError):
                val = 0
            if val > 0:
                return max(10, val)
        return self._DEFAULT_QUERY_TIMEOUT

    def _save_debug_screenshot(self, ctx: StepContext, page, tag: str) -> str:
        """失败/超时时落盘现场截图到 20_备份与监控/screenshots/, 失败不阻断主流程。"""
        paths = getattr(ctx, "paths", None)
        if paths is None or not hasattr(page, "screenshot"):
            return ""
        try:
            shot_dir = os.path.join(paths.step_dir(20), "screenshots")
            os.makedirs(shot_dir, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            safe_tag = re.sub(r"[^A-Za-z0-9_.-]+", "_", tag).strip("_") or "debug"
            out = os.path.join(shot_dir, f"step12-{safe_tag}-{ts}.png")
            page.screenshot(path=out, full_page=False, timeout=8000)
            return out
        except Exception:
            return ""

    def _visible_texts(self, page, selector: str, limit: int = 4) -> list[str]:
        texts: list[str] = []
        try:
            loc = page.locator(selector)
            cnt = min(int(loc.count() or 0), limit)
            for i in range(cnt):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    txt = re.sub(r"\s+", " ", str(el.inner_text(timeout=1000) or "")).strip()
                    if txt and txt not in texts:
                        texts.append(txt[:160])
                except Exception:
                    continue
        except Exception:
            pass
        return texts

    def _has_ready_export_button(self, page) -> bool:
        """检查页面是否已出现可见且可用的数据「导出」按钮(排除顶栏'我的导出'等)。"""
        try:
            nodes = page.locator(
                "//*[self::button or self::a or self::span][contains(., '导出')]"
            ).all()
        except Exception:
            return False
        for node in nodes:
            try:
                if not node.is_visible():
                    continue
                text = re.sub(r"\s+", " ", str(node.inner_text(timeout=1000) or "")).strip()
                if not text or any(w in text for w in self._EXCLUDED_EXPORT_TEXTS):
                    continue
                cls = str(node.get_attribute("class") or "")
                disabled = node.get_attribute("disabled")
                if disabled is not None or "is-disabled" in cls:
                    continue
                return True
            except Exception:
                continue
        return False

    def _collect_page_diagnostics(self, page) -> str:
        """收集查竞品页诊断摘要(URL/加载遮罩/提示/弹窗/表格/导出按钮), 便于排障。"""
        parts: list[str] = []
        try:
            url = str(getattr(page, "url", "") or "")
            if url:
                parts.append(f"url={url}")
        except Exception:
            pass
        try:
            mask_loc = page.locator(".el-loading-mask, [class*=loading-mask]")
            if mask_loc.count() > 0 and mask_loc.first.is_visible():
                parts.append("loading=可见")
        except Exception:
            pass
        errs = self._visible_texts(
            page,
            ".el-message--error, .el-message--warning, .el-message, .el-notification, "
            "[class*=error-msg], [class*=error-message]",
        )
        if errs:
            parts.append("提示=" + " | ".join(errs))
        dlgs = self._visible_texts(page, ".el-dialog, .el-message-box")
        if dlgs:
            parts.append("弹窗=" + " | ".join(dlgs))
        try:
            tbl = page.locator("table")
            tbl_total = int(tbl.count() or 0)
            tbl_vis = sum(
                1 for i in range(min(tbl_total, 8))
                if tbl.nth(i).is_visible()
            )
            parts.append(f"table={tbl_vis}/{tbl_total}")
        except Exception:
            pass
        parts.append(f"导出按钮={'可用' if self._has_ready_export_button(page) else '未就绪'}")
        return "; ".join(parts)

    def _query_ready_signal(self, page) -> str | None:
        """判断查竞品查询结果是否已就绪; 就绪返回命中信号名, 否则 None。

        兼容传统 <table> 表格与新版 div/vxe 虚拟表格:
        1) 数据行可见 (.el-table__row / table tbody tr / .vxe-body--row)
        2) 可见 <table> (保留既有兼容口径)
        3) 可见且未禁用的数据「导出」按钮(排除'我的导出'等顶栏项)
        """
        for label, sel in (
            ("row", ".el-table__row, table tbody tr, .vxe-table--body-wrapper .vxe-body--row"),
            ("table", "table"),
        ):
            try:
                loc = page.locator(sel)
                cnt = min(int(loc.count() or 0), 6)
                for i in range(cnt):
                    if loc.nth(i).is_visible():
                        return label
            except Exception:
                continue
        if self._has_ready_export_button(page):
            return "export_btn"
        return None

    def _ensure_list_view(self, ctx: StepContext, page, *, timeout_sec: float = 10.0) -> bool:
        """若查竞品结果页处于「大图」卡片视图(无可见 table), 自动点击「列表」切回列表视图。"""
        if not hasattr(page, "locator"):
            return False
        for sel in (".el-table__row, table tbody tr, .vxe-table--body-wrapper .vxe-body--row", "table"):
            try:
                loc = page.locator(sel)
                cnt = min(int(loc.count() or 0), 6)
                if any(loc.nth(i).is_visible() for i in range(cnt)):
                    return False
            except Exception:
                continue
        clicked = False
        try:
            loc = page.get_by_text("列表", exact=True)
            cnt = min(int(loc.count() or 0), 10)
            p1_el = None
            p2_el = None
            fallback_el = None
            for i in range(cnt):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    if fallback_el is None:
                        fallback_el = el
                    rank = el.evaluate(
                        """node => {
                            const p1 = node.parentElement;
                            if (p1 && p1.tagName !== 'BODY' && p1.tagName !== 'HTML' && (p1.innerText || '').includes('大图')) return 1;
                            const p2 = p1 && p1.parentElement;
                            if (p2 && p2.tagName !== 'BODY' && p2.tagName !== 'HTML' && (p2.innerText || '').includes('大图') && (p2.innerText || '').length <= 80) return 2;
                            return 0;
                        }"""
                    )
                    if rank == 1 and p1_el is None:
                        p1_el = el
                        break
                    if rank == 2 and p2_el is None:
                        p2_el = el
                except Exception:
                    continue
            target = p1_el or p2_el or fallback_el
            if target is not None:
                target.click(timeout=3000)
                clicked = True
        except Exception:
            pass
        if not clicked:
            return False
        self.log(ctx, "检测到查竞品结果页处于「大图」视图，已点击切换为「列表」视图")
        deadline = time.monotonic() + max(2.0, float(timeout_sec))
        while time.monotonic() < deadline:
            for sel in (".el-table__row, table tbody tr, .vxe-table--body-wrapper .vxe-body--row", "table"):
                try:
                    loc = page.locator(sel)
                    cnt = min(int(loc.count() or 0), 6)
                    if any(loc.nth(i).is_visible() for i in range(cnt)):
                        return True
                except Exception:
                    continue
            time.sleep(0.3)
        return True

    def _empty_result_visible(self, page) -> bool:
        """检测查竞品结果区是否出现明确的空结果提示。"""
        for sel in (".el-table__empty-text", ".el-table__empty-block", ".el-empty"):
            try:
                loc = page.locator(sel)
                if loc.count() > 0 and loc.first.is_visible():
                    return True
            except Exception:
                continue
        try:
            body_text = page.locator("main, [class*=content], [class*=result], body").first.inner_text(timeout=1000)
            if any(k in body_text for k in ("暂无数据", "未查询到相关数据", "没有找到相关数据", "暂无查询结果")):
                return True
        except Exception:
            pass
        return False

    def _wait_query_results(
        self,
        ctx: StepContext,
        b,
        page,
        *,
        first_asin: str,
        attempt: int,
        timeout_sec: int,
    ) -> str:
        """轮询等待查竞品查询结果, 同时识别错误提示/弹窗/空态/登录失效并在失败时截图留证。"""
        if not hasattr(page, "locator"):
            b.wait_selector(page, "table", timeout=max(10, int(timeout_sec)) * 1000)
            return "table"

        deadline = time.monotonic() + max(10, int(timeout_sec))
        empty_seen = 0
        while True:
            # 1. 登录态跳转检测
            try:
                cur_url = str(getattr(page, "url", "") or "").lower()
                if "/login" in cur_url or "/w/user/login" in cur_url:
                    shot = self._save_debug_screenshot(ctx, page, f"{first_asin}-try{attempt}-login")
                    raise BrowserError(
                        f"查竞品查询过程中页面跳转登录页({cur_url})"
                        + (f"; 截图={shot}" if shot else "")
                    )
            except BrowserError:
                raise
            except Exception:
                pass

            # 2. 页面显式错误 toast 检测(不再傻等到超时)
            errs = self._visible_texts(
                page, ".el-message--error, [class*=error-msg], [class*=error-message]"
            )
            if errs:
                shot = self._save_debug_screenshot(ctx, page, f"{first_asin}-try{attempt}-error")
                diag = self._collect_page_diagnostics(page)
                raise BrowserError(
                    f"查竞品查询页面报错: {' | '.join(errs)} ({diag})"
                    + (f"; 截图={shot}" if shot else "")
                )

            # 3. 拦截弹窗检测(如人机验证/验证码/权限或上限提示)
            dlgs = self._visible_texts(page, ".el-dialog, .el-message-box")
            for dlg_txt in dlgs:
                if any(k in dlg_txt for k in ("验证", "滑块", "频繁", "上限", "超限", "权限", "升级", "会员", "登录")):
                    shot = self._save_debug_screenshot(ctx, page, f"{first_asin}-try{attempt}-dialog")
                    raise BrowserError(
                        f"查竞品查询出现拦截弹窗: {dlg_txt}"
                        + (f"; 截图={shot}" if shot else "")
                    )

            # 4. loading 遮罩仍在时继续等待
            loading = False
            try:
                mask_loc = page.locator(".el-loading-mask, [class*=loading-mask]")
                if mask_loc.count() > 0 and mask_loc.first.is_visible():
                    loading = True
            except Exception:
                pass

            if not loading:
                # 5. 先查真实数据行(有行绝不误判空态), 再查空态(连续 5 次确认防初始空态/加载间隙误判)
                ready = self._query_ready_signal(page)
                if ready == "row":
                    self.log(ctx, "查竞品结果已就绪(命中=row)")
                    return ready
                if self._empty_result_visible(page):
                    empty_seen += 1
                    if empty_seen >= 5:
                        shot = self._save_debug_screenshot(ctx, page, f"{first_asin}-try{attempt}-empty")
                        diag = self._collect_page_diagnostics(page)
                        raise BrowserError(
                            f"查竞品查询结果为空(暂无数据) ({diag})"
                            + (f"; 截图={shot}" if shot else "")
                        )
                else:
                    empty_seen = 0
                    if ready:
                        if ready == "export_btn":
                            if self._ensure_list_view(ctx, page):
                                return "table"
                        if ready != "table":
                            self.log(ctx, f"查竞品结果已就绪(命中={ready})")
                        return ready

            if time.monotonic() >= deadline:
                shot = self._save_debug_screenshot(ctx, page, f"{first_asin}-try{attempt}-timeout")
                diag = self._collect_page_diagnostics(page)
                raise BrowserError(
                    f"查竞品等待查询结果超时({timeout_sec}s): {diag}"
                    + (f"; 截图={shot}" if shot else "")
                )
            time.sleep(1.0)

    def _uncheck_show_all_variants(self, ctx: StepContext, page) -> None:
        """取消勾选'展示所有变体'(FR-12: 只导出单变体数据)。

        2026-09 实测: 该控件为 Element UI 勾选框, 原生 input 隐藏,
        文本在 span.el-checkbox__label 内, 状态由 label.el-checkbox 的
        is-checked 类标识——点击 label 切换(不能直接操作隐藏 input)。
        2026-09-16: 点击改走命中判定版(被弹层/顶栏菜单遮住时先退遮挡再点)。
        2026-12-08: 加开关 `SS_KEEP_SHOW_ALL_VARIANTS` —— 14.4「按月回填历史」需要
        **每个变体 ASIN 各一行**(否则只有畅销变体, 子变体当月无数据), 那边会把它设成 true,
        此时本函数改为**确保勾选**; 默认(未设置)行为与原来完全一致(取消勾选)。
        """
        keep = str(ctx.config.get("SS_KEEP_SHOW_ALL_VARIANTS", "") or "").strip().lower() in (
            "1", "true", "yes", "on",
        )
        selector = "label.el-checkbox:visible:has-text('展示所有变体')"
        label = page.locator(selector).first
        state_selector = ".is-checked" if keep else ":not(.is-checked)"
        desired = "勾选" if keep else "取消勾选"
        try:
            # 2026-12-23 实测: 1000-ASIN 大查询时 _wait_query_results 可能先命中仍有
            # export_btn(结果行/勾选框还没渲染出来)，8s 仍会 Timeout；放宽到 30s。
            # （本地热修；上游 ca6dfef 未包含，升级时需保留这一段。）
            label.wait_for(state="visible", timeout=30000)
            classes = label.get_attribute("class", timeout=5000) or ""
            if ("is-checked" in classes.split()) != keep:
                click_verified(page, selector, what="'展示所有变体'勾选框", timeout=5000,
                               log=lambda m: self.log(ctx, m))
            # 等待 Element UI 更新同一选项的状态；控件消失也不能算取消成功。
            page.locator(selector + state_selector).first.wait_for(state="visible", timeout=5000)
        except Exception as exc:
            raise StepFailedError(f"无法确认'展示所有变体'已{desired}，本次未点击导出: {exc}") from exc
        self.log(ctx, f"已确认'展示所有变体'已{desired}")

    def _click_export(self, ctx: StepContext, page) -> None:
        excluded = self._EXCLUDED_EXPORT_TEXTS
        try:
            nodes = page.locator(
                "//*[self::button or self::a or self::span][contains(., '导出')]"
            ).all()
            for node in nodes:
                text = (node.inner_text() or "").strip()
                if not text:
                    continue
                if any(w in text for w in excluded):
                    continue
                # 2026-09-16: 先退遮挡(被顶栏菜单/弹层盖住时原来会白等 10 秒), 再命中判定点击
                # 2026-11-26: 卖家精灵前端/tooltip 偶发主线程卡顿超过 6 秒，超时放宽至 15000ms
                park_mouse(page)
                node.click(timeout=15000)
                self.log(ctx, f"已点击导出: {text}")
                park_mouse(page)
                return
        except Exception as exc:
            raise StepFailedError(f"点击导出失败: {exc}") from exc
        raise StepFailedError("未找到符合条件的导出按钮")

    def _handle_export_dialog(self, ctx: StepContext, page, first_group: bool) -> None:
        try:
            dlg = page.locator(".el-dialog:visible, .el-message-box:visible").first
            if dlg.count() > 0:
                dlg_text = re.sub(r"\s+", " ", str(dlg.inner_text(timeout=2000) or "")).strip()
                if dlg_text:
                    self.log(ctx, f"导出弹窗内容: {dlg_text[:160]}")
        except Exception:
            pass
        primary = "前往查看" if first_group else "等会儿看"
        for text in (primary, "等会儿看", "稍后查看", "关闭", "知道了", "确定"):
            try:
                btn = page.get_by_text(text, exact=True).first
                if btn.count() > 0 and click_by_text(page, text, what=f"弹窗按钮「{text}」",
                                                     timeout=4000, log=lambda m: self.log(ctx, m)):
                    self.log(ctx, f"导出弹窗已处理: {text}")
                    return
            except Exception:
                continue
        if click_verified(page, ".el-dialog__close", what="弹窗关闭", timeout=3000,
                          log=lambda m: self.log(ctx, m)):
            self.log(ctx, "导出弹窗已关闭")
        else:
            self.log(ctx, "未检测到导出弹窗(导出可能已直接完成)")

    def _extract_task_name(self, ctx: StepContext, page, site: str, first_asin: str) -> str:
        try:
            content = page.content()
            m = re.search(r"(?:导出任务|任务名|任务名称)[:：]?\s*([A-Za-z0-9_\-\.]{3,})", content)
            if m:
                name = m.group(1).strip()
                if name:
                    return name
        except Exception:
            pass
        fallback = self._fallback_task_name(site, first_asin)
        self.log(ctx, f"未能从页面提取任务名, 使用兜底: {fallback}")
        return fallback

    def _fallback_task_name(self, site: str, first_asin: str) -> str:
        ts = datetime.now().strftime("%Y%m%d%H%M%S")
        return f"{site}-competitor-{first_asin}-{ts}"

    def _safe_filename(self, name: str) -> str:
        cleaned = re.sub(r'[\\/:*?"<>|]', "_", str(name))
        return cleaned.strip() or "export"
