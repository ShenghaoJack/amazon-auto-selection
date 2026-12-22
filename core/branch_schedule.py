"""扩搜的调度位置和展示信息。保留步骤模块、子任务编号和历史产物路径。"""

BRAND_EXPANSION_BEFORE = 16


def workflow_description(step) -> str:
    if step.number == 14:
        return "FR-14: 关联变体、流量和竞品数据，生成销量拆分主表，供步骤 15 评估。"
    if step.number == 15:
        return "FR-15: 查看选品指标和 AI 市场建议，确认继续深挖后才启动在线扩搜。"
    if step.number == BRAND_EXPANSION_BEFORE:
        return "FR-16: 扩搜月表就绪后，提取功能、结构、材料、技术四维属性并确认。"
    return str(getattr(step, "description", "") or "")


def scheduled_branch_log(record) -> bool:
    """旧步骤 14 的开始和完成提示只对应预约入口。真实采集由编排器记录。"""
    if not isinstance(record.msg, str):
        return True
    if record.msg.startswith("[Step14TrafficSplit] 开始品牌扩搜 14.1"):
        record.msg = "品牌扩搜 14.1–14.6 将在步骤 15 确认继续深挖后、步骤 16 提取属性前执行"
    return not record.msg.startswith("[Step14TrafficSplit] 品牌扩搜 14.1–14.6 完成")
