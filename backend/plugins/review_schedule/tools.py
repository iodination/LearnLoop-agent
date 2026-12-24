from core.host import DomainError, Tool, ToolResult, ToolSpec, db, get_logger

from . import schedule
from . import errors as _errors  # 注册复习组共享错误码


def _run(action, **kwargs):
    try:
        return ToolResult.success(action(**kwargs))
    except DomainError as exc:
        return ToolResult.failure(exc.code, exc.message)
    except Exception:
        db.session.rollback()
        get_logger("review.schedule").exception("复习记录操作失败")
        return ToolResult.failure("REVIEW_DB_FAILED", "复习记录读写失败，请稍后重试")


class DueTool(Tool):
    spec = ToolSpec(
        name="review_due", description="列出到期复习项，受每日复习上限约束。",
        schema={"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 200}}},
        error_codes=["BAD_PARAMS", "REVIEW_DB_FAILED"], idempotent=True,
    )

    def run(self, ctx, **kwargs):
        result = _run(schedule.list_items, limit=kwargs.get("limit", 200))
        if not result.ok:
            return result
        fields = ("id", "item_id", "due_at", "interval_days", "ease")
        return ToolResult.success({"items": [
            {key: row[key] for key in fields} for row in result.data["items"]
        ]})


class MarkTool(Tool):
    spec = ToolSpec(
        name="review_mark", description="记录到期复习项的记忆结果并计算下次日期。",
        schema={"type": "object", "properties": {
            "review_item_id": {"type": "string"}, "remembered": {"type": "boolean"},
        }, "required": ["review_item_id", "remembered"]},
        error_codes=["BAD_PARAMS", "REVIEW_ITEM_NOT_FOUND", "REVIEW_DB_FAILED"],
    )

    def run(self, ctx, **kwargs):
        result = _run(schedule.mark, review_item_id=kwargs.get("review_item_id"),
                      remembered=kwargs.get("remembered"))
        if not result.ok:
            return result
        fields = ("id", "interval_days", "ease", "due_at")
        return ToolResult.success({key: result.data[key] for key in fields})


class ListTool(Tool):
    spec = ToolSpec(
        name="review_list_items", description="分页读取复习项或近期复习记录。",
        schema={"type": "object", "properties": {
            "view": {"type": "string", "enum": ["due", "all", "history"]},
            "limit": {"type": "integer"}, "offset": {"type": "integer"},
        }}, error_codes=["BAD_PARAMS", "REVIEW_DB_FAILED"], idempotent=True,
    )

    def run(self, ctx, **kwargs):
        return _run(schedule.list_items, **kwargs)


class AddTool(Tool):
    spec = ToolSpec(
        name="review_add_item", description="将一个已有知识条目加入复习，重复加入返回原记录。",
        schema={"type": "object", "properties": {"item_id": {"type": "string"}}, "required": ["item_id"]},
        error_codes=["BAD_PARAMS", "REVIEW_ITEM_NOT_FOUND", "REVIEW_DB_FAILED"], idempotent=True,
    )

    def run(self, ctx, **kwargs):
        return _run(schedule.add, **kwargs)


TOOLS = [DueTool(), MarkTool(), ListTool(), AddTool()]
