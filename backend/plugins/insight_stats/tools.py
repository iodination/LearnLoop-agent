from core.host import Tool, ToolResult, ToolSpec, get_logger, get_setting

from . import errors as _errors  # 登记契约规定的组级错误码
from .stats import DEFAULT_LIMIT, MAX_LIMIT, aggregate


class InsightStatsTool(Tool):
    spec = ToolSpec(
        name="insight_stats",
        description="按 UTC 时间窗口汇总任务状态、失败码和工具执行记录。",
        schema={"type": "object", "properties": {
            "days": {"type": "integer", "minimum": 1, "maximum": 90},
            "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT},
        }},
        error_codes=["INSIGHT_BAD_WINDOW", "INSIGHT_FAILED"],
    )

    def run(self, ctx, **kwargs):
        days = kwargs.get("days", get_setting("insight.window_days", 7))
        limit = kwargs.get("limit", DEFAULT_LIMIT)
        if type(days) is not int or not 1 <= days <= 90 or type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
            return ToolResult.failure("INSIGHT_BAD_WINDOW", f"days 必须为 1–90 的整数，limit 必须为 1–{MAX_LIMIT} 的整数")
        try:
            return ToolResult.success(aggregate(days, limit))
        except Exception:
            get_logger("insight.stats").exception("汇总平台任务失败")
            return ToolResult.failure("INSIGHT_FAILED", "无法读取学习统计，请稍后重试")


TOOLS = [InsightStatsTool()]
