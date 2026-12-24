from core.host import CAT_INPUT, CAT_INTERNAL, ErrorInfo, register_catalog

register_catalog({
    "REVIEW_DB_FAILED": ErrorInfo(CAT_INTERNAL, "复习记录读写失败，请稍后重试"),
    "REVIEW_ITEM_NOT_FOUND": ErrorInfo(CAT_INPUT, "复习项或对应知识条目不存在"),
    "REVIEW_WEAKPOINT_FAILED": ErrorInfo(CAT_INTERNAL, "薄弱点汇总失败，请稍后重试"),
}, source="review")
