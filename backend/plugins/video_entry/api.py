"""E2 接口：视频知识化 HTTP 接口（前缀 /api/plugins/video.entry）。

统一响应结构与 W1 一致：
    成功 {"success": true, "data": ...}
    失败 {"success": false, "error": "...", "code": "VIDEO_*"}（details 可选）

接口只做参数校验 → 调用工具/任务能力 → 包装结果；业务逻辑在插件的工具与任务里。
"""

from flask import Blueprint, jsonify, request

from core.host import (
    DomainError, create_task, file_path, get_task, resolve_tool, validate_outbound_url,
)

bp = Blueprint("video_entry_api", __name__, url_prefix="/api/plugins/video.entry")

_NOT_FOUND_CODES = {"VIDEO_ENTRY_NOT_FOUND", "VIDEO_FETCH_NOT_FOUND"}
_INPUT_CODES = {
    "VIDEO_ENTRY_BAD_PARAMS", "VIDEO_FETCH_BAD_INPUT", "VIDEO_FETCH_TOO_LONG",
    "BAD_PARAMS", "FILE_NOT_FOUND", "FILE_TOO_LARGE", "EMPTY_FILE",
}
_CAPABILITY_CODES = {
    "VIDEO_FETCH_FAILED", "VIDEO_FETCH_DEPENDENCY_MISSING",
    "VIDEO_TRANSCRIBE_MODEL_MISSING", "VIDEO_TRANSCRIBE_DEPENDENCY_MISSING",
    "VIDEO_TRANSCRIBE_LOW_QUALITY", "VIDEO_TRANSCRIBE_FAILED",
    "NO_SUCH_TOOL",
}
_RUNNING_TASK_STATES = {"QUEUED", "RUNNING", "WAITING_INPUT"}


def _status_for(code: str) -> int:
    if code in _NOT_FOUND_CODES:
        return 404
    if code == "VIDEO_ENTRY_STATE_CONFLICT":
        return 409
    if code in _INPUT_CODES:
        return 400
    if code in _CAPABILITY_CODES:
        return 503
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


def _not_found(code: str, error: str):
    """把上游工具“来源不存在”统一映射为 entry 的 404 错误码。"""
    if code == "VIDEO_FETCH_NOT_FOUND":
        return _fail("VIDEO_ENTRY_NOT_FOUND", error or "视频来源不存在或已被删除")
    return _fail(code, error)


@bp.post("/sources")
def create_source():
    """提交链接或本地文件：创建来源记录 + video_ingest 任务，立即返回（不阻塞下载/转写）。"""
    payload = _payload()
    url = payload.get("url")
    file_id = payload.get("file_id")
    if url is not None and not isinstance(url, str):
        return _fail("VIDEO_ENTRY_BAD_PARAMS", "url 必须为字符串")
    if file_id is not None and not isinstance(file_id, str):
        return _fail("VIDEO_ENTRY_BAD_PARAMS", "file_id 必须为字符串")
    url = (url or "").strip()
    file_id = (file_id or "").strip()
    if bool(url) == bool(file_id):
        return _fail("VIDEO_ENTRY_BAD_PARAMS", "url 与 file_id 必须二选一（不能同时为空或同时提供）")
    if url and not url.startswith(("http://", "https://")):
        return _fail("VIDEO_ENTRY_BAD_PARAMS", "url 必须以 http:// 或 https:// 开头")
    if url:
        try:
            validate_outbound_url(url)
        except DomainError as exc:
            return _fail("VIDEO_ENTRY_BAD_PARAMS", exc.message)
    if file_id and file_path(file_id) is None:
        return _fail("VIDEO_ENTRY_BAD_PARAMS", f"file_id {file_id} 不存在或对应文件已失效")

    created, err = _invoke(
        "video_fetch_create_source", url=url or None, file_id=file_id or None
    )
    if err:
        return _fail(*err)
    if not created.ok:
        return _not_found(created.error_code, created.error)
    source_id = (created.data or {}).get("id")
    if not source_id:
        return _fail("INTERNAL", "创建来源记录失败：未返回 source_id")

    params = {"source_id": source_id}
    if url:
        params["url"] = url
    else:
        params["file_id"] = file_id
    try:
        task_id = create_task("video_ingest", params)
    except Exception as exc:  # noqa: BLE001
        _invoke("video_fetch_delete_source", source_id=source_id)
        return _fail("INTERNAL", f"创建 video_ingest 任务失败：{type(exc).__name__}: {exc}")

    updated, err = _invoke(
        "video_fetch_update_source", source_id=source_id, task_id=task_id
    )
    if err or (updated is not None and not updated.ok):
        code, message = err if err else (updated.error_code, updated.error)
        return _fail(code or "INTERNAL", message or "任务已创建但来源关联任务失败")

    return _ok({"source_id": source_id, "task_id": task_id, "state": "queued"}, 202)


@bp.get("/sources")
def list_sources():
    limit = _int_arg("limit", 20)
    offset = _int_arg("offset", 0)
    if limit is None or offset is None:
        return _fail("VIDEO_ENTRY_BAD_PARAMS", "limit / offset 必须为整数")
    if limit < 1 or limit > 100 or offset < 0:
        return _fail("VIDEO_ENTRY_BAD_PARAMS", "limit 须在 1–100，offset 须 ≥ 0")
    result, err = _invoke("video_fetch_list_sources", limit=limit, offset=offset)
    if err:
        return _fail(*err)
    if not result.ok:
        return _fail(result.error_code, result.error)
    return _ok(result.data)


@bp.get("/sources/<source_id>")
def get_source(source_id: str):
    result, err = _invoke("video_fetch_get_source", source_id=source_id)
    if err:
        return _fail(*err)
    if not result.ok:
        return _not_found(result.error_code, result.error)
    data = dict(result.data or {})
    seg_result, seg_err = _invoke("video_fetch_segments", source_id=source_id)
    segments = []
    if not seg_err and seg_result is not None and seg_result.ok:
        segments = (seg_result.data or {}).get("items") or []
    data["segments"] = segments
    task_id = str(data.get("task_id") or "")
    data["task"] = get_task(task_id) if task_id else None
    return _ok(data)


@bp.delete("/sources/<source_id>")
def delete_source(source_id: str):
    result, err = _invoke("video_fetch_get_source", source_id=source_id)
    if err:
        return _fail(*err)
    if not result.ok:
        return _not_found(result.error_code, result.error)
    source = result.data or {}
    task_id = str(source.get("task_id") or "")
    if task_id:
        task = get_task(task_id)
        if task and task.get("state") in _RUNNING_TASK_STATES:
            return _fail(
                "VIDEO_ENTRY_STATE_CONFLICT",
                "该来源的任务仍在排队或执行中，请等待结束或先中止任务后再删除",
            )
    deleted, del_err = _invoke("video_fetch_delete_source", source_id=source_id)
    if del_err:
        return _fail(*del_err)
    if not deleted.ok:
        return _not_found(deleted.error_code, deleted.error)
    return _ok(deleted.data)
