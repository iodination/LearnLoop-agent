from flask import Blueprint, jsonify, request

from core.host import resolve_tool

bp = Blueprint("insight_entry_api", __name__, url_prefix="/api/plugins/insight")


@bp.get("/stats")
def stats():
    params = {}
    for key in ("days", "limit"):
        if key in request.args:
            try:
                params[key] = int(request.args[key])
            except ValueError:
                return jsonify(success=False, code="INSIGHT_BAD_WINDOW", error=f"{key} 必须是整数"), 400
    tool = resolve_tool("insight_stats")
    if tool is None:
        return jsonify(success=False, code="INSIGHT_FAILED", error="学习统计工具未就绪"), 503
    result = tool.run(None, **params)
    if not result.ok:
        status = 400 if result.error_code == "INSIGHT_BAD_WINDOW" else 500
        return jsonify(success=False, code=result.error_code, error=result.error), status
    return jsonify(success=True, data=result.data)
