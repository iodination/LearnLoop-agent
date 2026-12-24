from flask import Blueprint, jsonify, request

from core.host import resolve_tool

bp = Blueprint("review_entry_api", __name__, url_prefix="/api/plugins/review")


def _ok(data):
    return jsonify(success=True, data=data)


def _fail(code, error, status=400):
    return jsonify(success=False, code=code, error=error), status


def _error(result):
    statuses = {"REVIEW_ITEM_NOT_FOUND": 404, "REVIEW_DB_FAILED": 500, "REVIEW_WEAKPOINT_FAILED": 503}
    return _fail(result.error_code, result.error, statuses.get(result.error_code, 400))


def _call(name, **kwargs):
    return resolve_tool(name).run(None, **kwargs)


@bp.get("/items")
def items():
    try:
        limit = int(request.args.get("limit", 20))
        offset = int(request.args.get("offset", 0))
    except ValueError:
        return _fail("BAD_PARAMS", "limit 和 offset 必须是整数")
    result = _call("review_list_items", view=request.args.get("view", "due"), limit=limit, offset=offset)
    if not result.ok:
        return _error(result)
    for row in result.data["items"]:
        item = _call("kb_store_get_item", item_id=row["item_id"])
        if not item.ok and item.error_code != "KB_STORE_NOT_FOUND":
            return _fail("REVIEW_DB_FAILED", "无法读取知识条目", 503)
        row["item"] = item.data if item.ok else None
    return _ok(result.data)


@bp.post("/items")
def add_item():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _fail("BAD_PARAMS", "请提交知识条目 ID")
    result = _call("review_add_item", item_id=body.get("item_id"))
    return _ok(result.data) if result.ok else _error(result)


@bp.post("/items/<review_item_id>/mark")
def mark_item(review_item_id):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _fail("BAD_PARAMS", "请提交复习结果")
    result = _call("review_mark", review_item_id=review_item_id, remembered=body.get("remembered"))
    return _ok(result.data) if result.ok else _error(result)


@bp.get("/weakpoints")
def weakpoints():
    result = _call("review_list_weakpoints")
    return _ok(result.data) if result.ok else _error(result)
