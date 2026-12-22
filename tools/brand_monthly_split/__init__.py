"""品牌扩搜与月度变体销量拆分（步骤 15 确认后、16 提取前执行 14.1–14.6）。

隔离原则：
- 只读步骤02/08/14 产物，产物写入 `<cat_root>/14_品牌扩搜月度拆分/`；
- 不覆写步骤14主表，主线样本默认保持原样；
- 独立 `subtasks_state.json` 记录子任务状态，正式重跑步骤 16 时重新在线采集。
"""
from tools.brand_monthly_split.config import (  # noqa: F401
    ALGORITHM_VERSION,
    DEFAULT_MONTHS,
    OUTPUT_DIR_NAME,
    SUBTASK_IDS,
    SubtaskStateStore,
    TaskConfig,
)
