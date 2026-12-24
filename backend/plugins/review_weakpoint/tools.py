from core.host import Tool, ToolResult, ToolSpec, db, get_logger, new_id, resolve_tool

from .models import Weakpoint


class WeakpointsTool(Tool):
    spec = ToolSpec(
        name="review_list_weakpoints", description="从作业辅导读取薄弱点及来源，更新复习薄弱点列表。",
        schema={"type": "object", "properties": {}},
        error_codes=["REVIEW_WEAKPOINT_FAILED"], idempotent=True,
    )

    def run(self, ctx, **kwargs):
        upstream = resolve_tool("tutor_expose_weakpoints")
        if upstream is None:
            return ToolResult.success({"available": False, "items": [], "reason": "作业辅导依赖未就绪"})
        try:
            result = upstream.run(None)
            if not result.ok:
                return ToolResult.failure("REVIEW_WEAKPOINT_FAILED", result.error or "读取作业辅导薄弱点失败")
            items = sorted(result.data["weakpoints"],
                           key=lambda item: (item["severity"], item["updated_at"]), reverse=True)
            # 薄弱点表是 W4 只读结果的快照。整次替换在同一事务提交。
            Weakpoint.query.delete(synchronize_session=False)
            for item in items:
                db.session.add(Weakpoint(id=new_id(), **{
                    key: item[key] for key in ("topic", "severity", "source", "ref", "updated_at")
                }))
            db.session.commit()
            return ToolResult.success({"available": True, "items": items})
        except Exception:
            db.session.rollback()
            get_logger("review.weakpoint").exception("更新薄弱点失败")
            return ToolResult.failure("REVIEW_WEAKPOINT_FAILED")


TOOLS = [WeakpointsTool()]
