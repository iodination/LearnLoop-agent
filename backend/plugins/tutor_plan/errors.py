"""E6 错误码：前缀 TUTOR_PLAN_。"""

from core.host import CAT_CAPABILITY, CAT_INPUT, CAT_INTERNAL, ErrorInfo

ERRORS = {
    "TUTOR_PLAN_ASSIGNMENT_NOT_FOUND": ErrorInfo(CAT_INPUT, "作业不存在或已被删除"),
    "TUTOR_PLAN_STEP_NOT_FOUND": ErrorInfo(CAT_INPUT, "作业步骤不存在，请先重新规划"),
    "TUTOR_PLAN_REPARSE_REQUIRED": ErrorInfo(
        CAT_INPUT, "作业旧版解析结果缺少可重放原文，请重新提交作业要求"
    ),
    "TUTOR_PLAN_KB_UNAVAILABLE": ErrorInfo(
        CAT_CAPABILITY, "知识库检索不可用（kb_search 未启用或索引/向量模型不可用）"
    ),
    "TUTOR_PLAN_WEB_SEARCH_FAILED": ErrorInfo(
        CAT_CAPABILITY, "联网搜索不可用或调用失败（检查 search.provider 与模型密钥）"
    ),
    "TUTOR_PLAN_KB_EXPAND_FAILED": ErrorInfo(
        CAT_CAPABILITY, "知识库扩充失败（检查向量模型配置与 kb_ingest_chunks）"
    ),
    "TUTOR_PLAN_DB_FAILED": ErrorInfo(CAT_INTERNAL, "步骤存储读写失败，请稍后重试"),
}
