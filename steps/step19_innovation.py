"""步骤19：按产品细分类型比较老品架构与成长新品。"""
from steps.base import BaseStep, StepContext
from core.errors import StepDataError

STEP_DIR = "19_新老品四维分析"


class Step19Innovation(BaseStep):
    number = 19
    title = "新老品四维分析"
    description = "在线获取新品历史 BSR，结合月度变体销量与标准化属性，按产品细分类型识别成熟配置和成长新品的四维机会"
    artifacts = [
        "19_新老品四维分析/新老品四维分析.xlsx",
        "19_新老品四维分析/summary.json",
        "19_新老品四维分析/innovation.json",
        "19_新老品四维分析/voc_candidates.json",
    ]
    archive_dirs = [STEP_DIR]

    def skip_when(self, ctx: StepContext) -> bool:
        from tools.brand_monthly_split.config import OUTPUT_DIR_NAME, STANDARDIZED_FILENAME, uses_monthly_samples
        return not uses_monthly_samples(ctx) and not (
            ctx.paths.cat_root / OUTPUT_DIR_NAME / STANDARDIZED_FILENAME
        ).is_file()

    def run(self, ctx: StepContext) -> None:
        from tools.brand_monthly_split.attributes import resolve_standardized
        from tools.product_innovation import run_analysis

        llm = None
        if not ctx.dry_run and str(ctx.config.get("LLM_API_KEY") or "").strip():
            try:
                llm = ctx.llm()
            except Exception as exc:  # noqa: BLE001 — 无可用 LLM 时退回纯本地分析
                self.log(ctx, f"步骤19 LLM初始化失败（将跳过在线AI归类与定向核验）：{exc}")
        src = resolve_standardized(
            ctx.paths.cat_root,
            llm=llm,
            log=lambda message: self.log(ctx, message),
        )
        if not src:
            raise StepDataError("步骤19缺少扩搜月度数据或标准化交付，请先完成14.6和18。")
        ai_verify_on = str(ctx.config.get("STEP19_AI_VERIFY", "true")).strip().lower() not in ("0", "false", "no", "off")
        summary = run_analysis(
            src, ctx.paths.cat_root / STEP_DIR, market=ctx.config.get("SITE") or ctx.config.market,
            provider=None if ctx.dry_run else ctx.mcp().call_raw,
            llm=llm if ai_verify_on else None,
            log=lambda message: self.log(ctx, message),
        )
        self.log(ctx, "老品 {old}，新品 {new}，细分类型 {subtypes}，成长证据充分 {confirmed}，待核 {pending}".format(**summary))
