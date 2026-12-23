"""正式扩搜必须发起新请求。页面与接口均为内存替身，使用真实的 Excel 读写和合并。"""
import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import openpyxl
import pytest

from core.config import Config
from steps import _ss_accounts, step12_competitor_submit
from steps.step10_variants import Step10Variants
from steps.step11_traffic_source import Step11TrafficSource
from tools.brand_monthly_split import live_adapters as live


MONTH = "2026-10"


def _xlsx(path, header, values):
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    wb.active.append(header)
    wb.active.append(values)
    wb.save(path)
    wb.close()


@pytest.fixture
def ctx():
    config = Config(dict(CAT="demo", SITE="美国", COMPETITOR_MONTH=MONTH,
                         TRAFFIC_MONTH=MONTH, SS_CDP_URL="test"))
    return SimpleNamespace(config=config, dry_run=False, log=Mock(), http=Mock(), mcp=Mock())


@pytest.fixture
def seller(monkeypatch):
    monkeypatch.setattr(_ss_accounts, "account_plan", lambda cfg: [{"kind": "main", "account": "test"}])
    monkeypatch.setattr(_ss_accounts, "login_as_account", lambda b, page, acct: page)
    monkeypatch.setattr(live, "_open_ss_browser", lambda *a: nullcontext(Mock()))
    submit = Mock(_RENDER_WAIT=0)
    submit._wait_export_task_created.return_value = "task"
    submit._submit_group_real.return_value = "task"
    monkeypatch.setattr(step12_competitor_submit, "Step12CompetitorSubmit", lambda: submit)
    monkeypatch.setattr(live, "_wait_lookup_ready", lambda *a, **kw: True)
    monkeypatch.setattr(live, "_fill_lookup_tags", lambda page, field, tags, *a: len(tags))

    def download(ctx, step13, browser, page, folder, tasks, **kwargs):
        assert folder.is_absolute() and not list(folder.iterdir())
        _xlsx(folder / "task.xlsx", ["ASIN", "月销量"], ["C1", 87])

    monkeypatch.setattr(live, "_download_and_extract_with_retry", download)
    return submit


def test_expand_reexports_same_batch_without_touching_old_files(tmp_path, ctx, seller):
    old = tmp_path / "14_2_raw_exports" / "B001.xlsx"
    _xlsx(old, ["ASIN"], ["OLD"])
    sources = [live.run_live_sellersprite_expand(ctx, ["kw"], ["brand"], tmp_path, fresh=True)[0]
               for _ in range(2)]
    assert seller._click_export.call_count == 2
    assert len({s["path"] for s in sources}) == 2
    assert all(live._read_excel_rows(Path(s["path"]))[0]["ASIN"] == "C1" for s in sources)
    assert live._read_excel_rows(old) == [{"ASIN": "OLD"}]


def test_verify_fetches_page_even_when_step10_succeeded(tmp_path, ctx, monkeypatch):
    cached = {"ok": True, "asin": "C1", "title": "old"}
    (tmp_path / "demo-results.jsonl").write_text(json.dumps(cached), encoding="utf-8")
    request = Mock(return_value=dict(cached, title="new"))
    monkeypatch.setattr(Step10Variants, "_fetch_one", request)
    result = live.make_step10_page_fetcher(ctx, tmp_path, "demo", fresh=True)("C1")
    request.assert_called_once()
    assert result["title"] == "new" and result["relation_source"] == "step10_live_http"


def test_history_ignores_step13_month_json_and_existing_download(tmp_path, ctx, seller):
    out = tmp_path / "expand"
    for path in (tmp_path / "13_查竞品下载/合并-13_查竞品下载.xlsx", out / "14_4_raw_exports/task.xlsx"):
        _xlsx(path, ["ASIN", "月销量"], ["C1", 9])
    cache = out / "14_4_monthly_ss" / f"{MONTH}.json"
    cache.parent.mkdir()
    cache.write_text('[{"asin":"C1","monthly_sales":8}]', encoding="utf-8")
    for _ in range(2):
        result = live.fetch_live_monthly_ss_records(ctx, ["C1"], [MONTH], out, cat_root=tmp_path, fresh=True)
        assert result[0]["monthly_sales"] == 87
    assert seller._submit_group_real.call_count == 2
    ctx.mcp.assert_not_called()
    assert json.loads(cache.read_text(encoding="utf-8"))[0]["monthly_sales"] == 87


def test_history_missing_variant_skips_mcp_and_does_not_reuse_old_month(tmp_path, ctx, seller):
    cache = tmp_path / "14_4_monthly_ss" / f"{MONTH}.json"
    cache.parent.mkdir()
    cache.write_text('[{"asin":"C2","monthly_sales":8}]', encoding="utf-8")
    rows = live.fetch_live_monthly_ss_records(ctx, ["C1", "C2"], [MONTH], tmp_path, fresh=True)
    ctx.mcp.assert_not_called()
    assert {r["asin"]: r["monthly_sales"] for r in rows} == {"C1": 87}


def test_history_resume_exports_newly_added_asin_and_fails_loudly_on_error(tmp_path, ctx, seller):
    from core.errors import StepFailedError
    cache = tmp_path / "14_4_monthly_ss" / f"{MONTH}.json"
    cache.parent.mkdir()
    cache.write_text('[{"asin":"C_OLD","monthly_sales":12}]', encoding="utf-8")
    # resume 模式发现 C1 不在旧缓存中 → 自动补导 C1 并与旧缓存合并
    rows = live.fetch_live_monthly_ss_records(ctx, ["C_OLD", "C1"], [MONTH], tmp_path, fresh=False)
    assert {r["asin"]: r["monthly_sales"] for r in rows} == {"C_OLD": 12, "C1": 87}
    assert seller._submit_group_real.call_count == 1
    # 再次 resume（含未查到记录的 C_MISS 在 queried_asins 中）：全量命中缓存，不重复导出
    rows2 = live.fetch_live_monthly_ss_records(ctx, ["C_OLD", "C1"], [MONTH], tmp_path, fresh=False)
    assert len(rows2) == 2 and seller._submit_group_real.call_count == 1
    # 提交异常时必须显式抛错，禁止静默标 DONE
    seller._submit_group_real.side_effect = RuntimeError("网页提交失败测试")
    with pytest.raises(StepFailedError, match="14.4 网页导出存在失败月份"):
        live.fetch_live_monthly_ss_records(ctx, ["C_OLD", "C1", "C_NEW"], [MONTH], tmp_path, fresh=False)


def test_history_batch_size_defaults_to_1000_matching_step12(tmp_path, ctx, seller):
    # <= 1000 个 ASIN 只提交 1 批（消耗 1 次导出配额）
    asins_1000 = [f"B0{i:08d}" for i in range(1000)]
    live.fetch_live_monthly_ss_records(ctx, asins_1000, [MONTH], tmp_path / "b1000", fresh=True)
    assert seller._submit_group_real.call_count == 1
    assert len(seller._submit_group_real.call_args_list[0].args[4]) == 1000

    # 1001 个 ASIN 自动拆成 2 批（1000 + 1）
    seller._submit_group_real.reset_mock()
    asins_1001 = [f"B0{i:08d}" for i in range(1001)]
    live.fetch_live_monthly_ss_records(ctx, asins_1001, [MONTH], tmp_path / "b1001", fresh=True)
    assert seller._submit_group_real.call_count == 2
    assert [len(c.args[4]) for c in seller._submit_group_real.call_args_list] == [1000, 1]


def test_history_persists_completed_months_before_raising_so_resume_skips_them(tmp_path, ctx, seller):
    from core.errors import StepFailedError
    m1, m2 = "2026-02", "2026-03"
    calls = []

    def submit_m1_ok_m2_fail(_ctx, *a, **k):
        m = _ctx.config.get("COMPETITOR_MONTH")
        calls.append(m)
        if m == m2:
            raise RuntimeError("我的导出 0 行")
        return "task"

    seller._submit_group_real.side_effect = submit_m1_ok_m2_fail
    with pytest.raises(StepFailedError, match=m2):
        live.fetch_live_monthly_ss_records(ctx, ["C1"], [m1, m2], tmp_path, fresh=True)
    # 即使 m2 失败，已完成月份 m1 必须已落盘月度缓存
    assert (tmp_path / "14_4_monthly_ss" / f"{m1}.json").is_file()
    assert (tmp_path / "14_4_monthly_ss" / f"{m1}.queried.json").is_file()
    assert not (tmp_path / "14_4_monthly_ss" / f"{m2}.json").is_file()

    # 恢复后 resume(fresh=False)：只补导 m2，不再重复导出 m1
    import shutil
    shutil.rmtree(tmp_path / "14_4_raw_exports", ignore_errors=True)
    calls.clear()
    seller._submit_group_real.side_effect = lambda _ctx, *a, **k: (calls.append(_ctx.config.get("COMPETITOR_MONTH")) or "task")
    rows = live.fetch_live_monthly_ss_records(ctx, ["C1"], [m1, m2], tmp_path, fresh=False)
    assert calls == [m2]
    assert {r["month"] for r in rows} == {m1, m2}


def test_history_partial_batch_persists_batch1_and_zero_record_month_hits_cache(tmp_path, ctx, seller):
    import shutil
    from core.errors import StepFailedError

    # 1) 单月多批（1001 ASIN = 1000 + 1）：第1批成功、第2批失败 → 续跑只补第2批（1个ASIN），不重导第1批
    asins = [f"B0{i:08d}" for i in range(1001)]
    submitted_lens = []
    def fail_on_second_batch(_ctx, _b, _p, _site, chunk, is_first_group=False):
        submitted_lens.append(len(chunk))
        if len(submitted_lens) == 2:
            raise RuntimeError("第2批提交失败")
        return "task"
    seller._submit_group_real.side_effect = fail_on_second_batch
    with pytest.raises(StepFailedError, match=MONTH):
        live.fetch_live_monthly_ss_records(ctx, asins, [MONTH], tmp_path / "p1", fresh=True)
    assert submitted_lens == [1000, 1]
    q_meta = json.loads((tmp_path / "p1" / "14_4_monthly_ss" / f"{MONTH}.queried.json").read_text(encoding="utf-8"))
    assert len(q_meta["queried_asins"]) == 1000

    shutil.rmtree(tmp_path / "p1" / "14_4_raw_exports", ignore_errors=True)
    submitted_lens.clear()
    seller._submit_group_real.side_effect = lambda _ctx, _b, _p, _site, chunk, is_first_group=False: (
        submitted_lens.append(len(chunk)) or "task"
    )
    live.fetch_live_monthly_ss_records(ctx, asins, [MONTH], tmp_path / "p1", fresh=False)
    assert submitted_lens == [1]

    # 2) 某月成功但 0 条记录（[] + .queried.json）：续跑应直接命中缓存，不再重复导出
    zero_dir = tmp_path / "p_zero"
    cache_dir = zero_dir / "14_4_monthly_ss"
    cache_dir.mkdir(parents=True)
    (cache_dir / f"{MONTH}.json").write_text("[]", encoding="utf-8")
    (cache_dir / f"{MONTH}.queried.json").write_text(
        json.dumps({"month": MONTH, "queried_asins": ["B000000001"]}), encoding="utf-8"
    )
    submitted_lens.clear()
    rows = live.fetch_live_monthly_ss_records(ctx, ["B000000001"], [MONTH], zero_dir, fresh=False)
    assert rows == [] and submitted_lens == []


def test_traffic_ignores_step11_month_json_and_completed_groups(tmp_path, ctx, monkeypatch):
    out = tmp_path / "expand"
    cache = out / "14_5_monthly_traffic" / f"{MONTH}.json"
    header = ["父ASIN", "变体ASIN", "全部流量词"]
    _xlsx(tmp_path / "11_查流量来源/合并-11_查流量来源.xlsx", header, ["P1", "C1", 10])
    _xlsx(cache.parent / MONTH / "P1.xlsx", header, ["P1", "C1", 11])
    cache.write_text('{"items":[{"asin":"C1","traffic_count":12}]}', encoding="utf-8")
    calls = []

    def export(self, ctx, groups, site, month, timeout, screenshot_every, folder):
        dest = Path(folder)
        assert dest.is_absolute() and not list(dest.iterdir())
        calls.append(groups)
        _xlsx(dest / "P1.xlsx", header, ["P1", "C1", 73])
        self._completed_names = {"P1.xlsx"}

    monkeypatch.setattr(Step11TrafficSource, "_run_real", export)
    for _ in range(2):
        result = live.fetch_live_monthly_traffic_records(
            ctx, {MONTH: ["P1"]}, [MONTH], out, cat_root=tmp_path, fresh=True)
        assert len(result) == 1 and result[0]["traffic_count"] == 73
    assert calls == [[["P1"]], [["P1"]]]


def test_lookup_tag_dialog_retries_and_logs_when_open_fails(monkeypatch):
    """关键词上传弹窗首次未弹出时应重试并留下明确日志（而非静默返回 0）。"""
    from tools.brand_monthly_split import live_adapters as live
    from steps import _browser_ux

    logs = []
    icon_clicks = []

    class Icon:
        def count(self):
            return 1

        def scroll_into_view_if_needed(self, timeout=0):
            return None

        def is_visible(self):
            return True

        def click(self, timeout=0):
            icon_clicks.append(timeout)
            raise RuntimeError("icon covered")

    class Inp:
        def locator(self, selector):
            return SimpleNamespace(first=Icon())

        def scroll_into_view_if_needed(self, timeout=0):
            return None

        def bounding_box(self):
            return None

    class DialogList:
        def count(self):
            return 0

        @property
        def first(self):
            class Missing:
                def wait_for(self, **kwargs):
                    raise TimeoutError("dialog never appeared")
            return Missing()

    class FakePage:
        def locator(self, selector):
            return DialogList()

        def wait_for_timeout(self, ms):
            return None

    monkeypatch.setattr(_browser_ux, "dismiss_sellersprite_promotions", lambda *a, **k: False)
    monkeypatch.setattr(_browser_ux, "first_visible", lambda *a, **k: Inp())

    dlg, inp = live._open_lookup_tag_dialog(FakePage(), "关键词", log=logs.append, attempts=2)
    assert dlg is None and inp is None
    assert len(icon_clicks) == 2
    assert any("第1/2次" in line and "上传图标点击异常" in line for line in logs)
    assert any("2次尝试后仍未打开弹窗" in line for line in logs)

    # `_fill_lookup_tags` 也不得静默失败：必须写明多值录入弹窗未打开。
    monkeypatch.setattr(live, "_open_lookup_tag_dialog", lambda *a, **k: (None, None))
    fill_logs = []
    assert live._fill_lookup_tags(FakePage(), "关键词", ["cat feeder"], "关键词", fill_logs.append) == 0
    assert any("多值输入弹窗未打开" in line or "多值录入弹窗未打开" in line for line in fill_logs)


@pytest.fixture(scope="module")
def promo_browser():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        executable = pw.chromium.executable_path
        if not Path(executable).is_file():
            pytest.skip("Local Chromium is required for promotion modal tests")
        browser = pw.chromium.launch(executable_path=executable)
        yield browser
        browser.close()


def test_dismiss_sellersprite_marketing_modal_and_keep_tag_dialog(promo_browser):
    """二维码/试用/推荐码营销弹窗要能关闭；带输入框的多值录入弹窗绝不能被误关。"""
    from steps._browser_ux import dismiss_sellersprite_promotions

    page = promo_browser.new_page()
    try:
        page.set_content("""
            <div id="qrPromo" class="el-dialog" style="position:fixed;inset:0;z-index:99">
              <div>没能拥有你，一定是我魅力不够，再给我一次机会试试看！</div>
              <div>7天免费试用直接送你！推荐码 扫码添加客服小姐姐</div>
              <button class="el-dialog__headerbtn" onclick="document.getElementById('qrPromo').remove()">×</button>
            </div>
        """)
        logs = []
        assert dismiss_sellersprite_promotions(page, logs.append) is True
        assert page.locator("#qrPromo").count() == 0
        assert any("营销推广弹窗" in line for line in logs)

        page.set_content("""
            <div id="tagDialog" class="el-dialog" style="position:fixed;inset:0;z-index:99">
              <div>推荐码 最多输入20个关键词，回车提交单个关键词</div>
              <input class="el-input__inner">
              <button class="el-dialog__headerbtn" onclick="document.getElementById('tagDialog').remove()">×</button>
              <button>清除</button><button>确定</button>
            </div>
        """)
        assert dismiss_sellersprite_promotions(page, lambda _: None) is False
        assert page.locator("#tagDialog").count() == 1
    finally:
        page.close()
