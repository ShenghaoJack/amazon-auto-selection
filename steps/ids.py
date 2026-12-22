"""Dependency-free execution range shared by CLI, state and the step registry."""

INNOVATION_STEP = 19
VOC_STEP = 20
MONITOR_STEP = 21
STEP_LAYOUT = "19-innovation,20-voc,21-monitor"
PIPELINE_STEP_NUMBERS = tuple(range(MONITOR_STEP + 1))


def legacy_step_number(number: int, timestamp: str = "") -> int:
    """旧部署的步骤 19 是 VOC，2026-10-09 引入 VOC 之前的 19 是体检。"""
    if number == 19 and not (len(timestamp) >= 10 and timestamp[:10] < "2026-10-09"):
        return VOC_STEP
    return MONITOR_STEP if number in (19, 20) else number


def require_step(number: int) -> int:
    if not isinstance(number, int) or isinstance(number, bool) or number not in PIPELINE_STEP_NUMBERS:
        raise ValueError(f"步骤号必须是 0–{MONITOR_STEP} 的整数")
    return number
