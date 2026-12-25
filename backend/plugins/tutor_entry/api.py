"""E2 接口：作业/规划/草稿 HTTP 接口（前缀 /api/plugins/tutor.entry）。

统一响应结构与 W1 一致：
    成功 {"success": true, "data": ...}
    失败 {"success": false, "error": "...", "code": "TUTOR_*"}（details 可选）
"""

from flask import Blueprint, jsonify, request

from core.host import resolve_tool

bp = Blueprint("tutor_entry_api", __name__, url_prefix="/api/plugins/tutor.entry")

_CAPABILITY_CODES = {
    "TUTOR_PARSE_MULTIMODAL_MISSING",
    "TUTOR_PARSE_LLM_FAILED",
    "TUTOR_PLAN_KB_UNAVAILABLE",
    "TUTOR_PLAN_WEB_SEARCH_FAILED",
    "TUTOR_PLAN_KB_EXPAND_FAILED",
    "TUTOR_GUIDE_LLM_FAILED",
    "NO_SUCH_TOOL",
}
_INPUT_CODES = {
    "TUTOR_PARSE_EMPTY_INPUT",
    "TUTOR_PARSE_BAD_INPUT",
    "TUTOR_PARSE_FAILED",
    "TUTOR_DRAFT_LEVEL_TOO_LOW",
    "TUTOR_DRAFT_EMPTY_BODY",
    "TUTOR_ENTRY_BAD_PARAMS",
    "TUTOR_PLAN_REPARSE_REQUIRED",
    "BAD_PARAMS",
}


def _status_for(code: str) -> int:
    if code.endswith("_NOT_FOUND") or code.endswith("_STEP_NOT_FOUND"):
        return 404
    if code in _CAPABILITY_CODES:
        return 503
    if code in _INPUT_CODES:
        return 400
    return 500


def _ok(data, status: int = 200):
    return jsonify({"success": True, "data": data}), status


def _fail(code: str, error: str, status: int | None = None):
    return (
        jsonify({
            "success": False,
            "error": error or code or "处理失败",
            "code": code or "INTERNAL",
        }),
        status if status is not None else _status_for(code or "INTERNAL"),
    )


def _invoke(tool_name: str, **kwargs):
    tool = resolve_tool(tool_name)
    if tool is None:
        return None, ("NO_SUCH_TOOL", f"工具 {tool_name} 未注册（依赖插件未启用）")
    try:
        return tool.run(ctx=None, **kwargs), None
    except Exception as exc:  # noqa: BLE001
        return None, ("INTERNAL", f"{type(exc).__name__}: {exc}")


def _payload() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _int_arg(name: str, default: int):
    raw = request.args.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


@bp.post("/assignments")
def create_assignment():
    payload = _payload()
    raw_input = payload.get("raw_input", "")
    raw_kind = payload.get("raw_kind", "text")
    file_id = payload.get("file_id")
    if raw_input is not None and not isinstance(raw_input, str):
        return _fail("TUTOR_ENTRY_BAD_PARAMS", "raw_input 必须为字符串")
    if raw_kind is not None and not isinstance(raw_kind, str):
        return _fail("TUTOR_ENTRY_BAD_PARAMS", "raw_kind 必须为字符串")
    if file_id is not None and not isinstance(file_id, str):
        return _fail("TUTOR_ENTRY_BAD_PARAMS", "file_id 必须为字符串")
    result, err = _invoke(
        "tutor_parse_assignment",
        raw_input=raw_input or "",
        raw_kind=(raw_kind or "text"),
        file_id=file_id,
    )
    if err:
        return _fail(*err)
    if not result.ok:
        return _fail(result.error_code, result.error)
    return _ok(result.data, 201)


@bp.get("/assignments")
def list_assignments():
    limit = _int_arg("limit", 20)
    offset = _int_arg("offset", 0)
    if limit is None or offset is None:
        return _fail("TUTOR_ENTRY_BAD_PARAMS", "limit / offset 必须为整数")
    if limit < 1 or limit > 100 or offset < 0:
        return _fail("TUTOR_ENTRY_BAD_PARAMS", "limit 须在 1–100，offset 须 ≥ 0")
    result, err = _invoke("tutor_parse_list_assignments", limit=limit, offset=offset)
    if err:
        return _fail(*err)
    if not result.ok:
        return _fail(result.error_code, result.error)
    return _ok(result.data)


@bp.get("/assignments/<assignment_id>")
def get_assignment(assignment_id):
    result, err = _invoke("tutor_parse_get_assignment", assignment_id=assignment_id)
    if err:
        return _fail(*err)
    if not result.ok:
        return _fail(result.error_code, result.error)
    return _ok(result.data)


@bp.post("/assignments/<assignment_id>/options")
def set_options(assignment_id):
    payload = _payload()
    if "web_search_enabled" not in payload or "kb_expand_enabled" not in payload:
        return _fail(
            "TUTOR_ENTRY_BAD_PARAMS",
            "必须同时提供 web_search_enabled 与 kb_expand_enabled（布尔值）",
        )
    web_search_enabled = payload.get("web_search_enabled")
    kb_expand_enabled = payload.get("kb_expand_enabled")
    if not isinstance(web_search_enabled, bool) or not isinstance(kb_expand_enabled, bool):
        return _fail(
            "TUTOR_ENTRY_BAD_PARAMS",
            "web_search_enabled 与 kb_expand_enabled 必须为布尔值",
        )
    result, err = _invoke(
        "tutor_parse_set_options",
        assignment_id=assignment_id,
        web_search_enabled=web_search_enabled,
        kb_expand_enabled=kb_expand_enabled,
    )
    if err:
        return _fail(*err)
    if not result.ok:
        return _fail(result.error_code, result.error)
    return _ok(result.data)


@bp.post("/assignments/<assignment_id>/plan")
def plan_steps(assignment_id):
    result, err = _invoke("tutor_plan_steps", assignment_id=assignment_id)
    if err:
        return _fail(*err)
    if not result.ok:
        return _fail(result.error_code, result.error)
    return _ok(result.data)


@bp.get("/assignments/<assignment_id>/steps")
def get_steps(assignment_id):
    check, err = _invoke("tutor_parse_get_assignment", assignment_id=assignment_id)
    if err:
        return _fail(*err)
    if not check.ok:
        return _fail(check.error_code, check.error)
    result, err = _invoke("tutor_plan_get_steps", assignment_id=assignment_id)
    if err:
        return _fail(*err)
    if not result.ok:
        return _fail(result.error_code, result.error)
    raw_steps = (result.data or {}).get("steps") or []
    steps = [
        {
            "seq": s.get("seq"),
            "action": s.get("action"),
            "deliverable": s.get("deliverable"),
            "knowledge_points": s.get("knowledge_points") or [],
            "covered": bool(s.get("covered")),
            "web_sources": s.get("web_sources") or [],
        }
        for s in raw_steps
        if isinstance(s, dict)
    ]
    missing = [s["seq"] for s in steps if not s.get("covered")]
    return _ok({
        "steps": steps,
        "coverage": {
            "covered": len(steps) - len(missing),
            "total": len(steps),
            "missing": missing,
        },
        "requirement_coverage": (result.data or {}).get("requirement_coverage") or {
            "complete": False, "stale": True, "covered": 0, "total": 0,
            "missing": [], "items": [], "unexpected_steps": [], "truncated": False,
        },
    })


@bp.post("/assignments/<assignment_id>/steps/<seq>/draft")
def review_draft(assignment_id, seq):
    try:
        step_seq = int(str(seq).strip())
    except (TypeError, ValueError):
        return _fail("TUTOR_ENTRY_BAD_PARAMS", "步骤序号必须为整数")
    payload = _payload()
    body = payload.get("body")
    if body is not None and not isinstance(body, str):
        return _fail("TUTOR_ENTRY_BAD_PARAMS", "body 必须为字符串")
    result, err = _invoke(
        "tutor_review_draft",
        assignment_id=assignment_id,
        step_seq=step_seq,
        body=body if isinstance(body, str) else "",
    )
    if err:
        return _fail(*err)
    if not result.ok:
        return _fail(result.error_code, result.error)
    return _ok(result.data)
