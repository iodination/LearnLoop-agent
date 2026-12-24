from core.host import CAT_INPUT, CAT_INTERNAL, ErrorInfo, register_catalog

register_catalog({
    "INSIGHT_BAD_WINDOW": ErrorInfo(CAT_INPUT, "统计天数或任务上限超出范围"),
    "INSIGHT_FAILED": ErrorInfo(CAT_INTERNAL, "无法读取学习统计，请稍后重试"),
}, source="insight")
