"""E1 工具：video_fetch（对外）与组内数据工具（内部）。

对外契约：`video_fetch`（W3 契约 1.1）。
内部工具：来源/段落的读写、转写批次原子落库、分块清单存取，仅组内通过 resolve_tool 使用。
所有工具不抛异常穿透，统一返回 ToolResult。
"""

from core.host import DomainError, Tool, ToolResult, ToolSpec, get_setting, validate_outbound_url

from .service import fetcher, repo
from .service.fetcher import FetchError
from .service.repo import StoreError

_INTERNAL_ERRORS = [
    "VIDEO_FETCH_BAD_INPUT", "VIDEO_FETCH_NOT_FOUND",
    "VIDEO_FETCH_TOO_MANY", "VIDEO_FETCH_DB_FAILED",
]


def _failure(exc: Exception) -> ToolResult:
    if isinstance(exc, (StoreError, FetchError)):
        return ToolResult.failure(exc.code, exc.detail)
    return ToolResult.failure("VIDEO_FETCH_FAILED", f"{type(exc).__name__}: {exc}")


def _max_minutes() -> int:
    try:
        value = int(get_setting("video.max_duration_minutes", 180))
    except (TypeError, ValueError):
        value = 180
    return max(1, value)


class VideoFetchTool(Tool):
    spec = ToolSpec(
        name="video_fetch",
        description=(
            "抓取并登记一条视频来源：解析视频链接下载音频，或登记已上传的本地文件，"
            "返回 source_id / title / duration / local_path。url 与 file_id 必须二选一。"
            "任务流程中重复调用是幂等的；视频超过 video.max_duration_minutes 会被拒绝。"
        ),
        schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "视频链接（http/https）"},
                "file_id": {"type": "string", "description": "平台已上传文件的 file_id"},
            },
            "oneOf": [{"required": ["url"]}, {"required": ["file_id"]}],
        },
        timeout_ms=540000,
        max_retry=0,
        error_codes=[
            "VIDEO_FETCH_BAD_INPUT", "VIDEO_FETCH_FAILED", "VIDEO_FETCH_TOO_LONG",
            "VIDEO_FETCH_DEPENDENCY_MISSING", "VIDEO_FETCH_DB_FAILED",
        ],
        idempotent=True,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        url = str(kwargs.get("url") or "").strip()
        file_id = str(kwargs.get("file_id") or "").strip()
        if bool(url) == bool(file_id):
            return ToolResult.failure(
                "VIDEO_FETCH_BAD_INPUT", "url 与 file_id 必须二选一（不能同时为空或同时提供）"
            )
        if url and not url.startswith(("http://", "https://")):
            return ToolResult.failure("VIDEO_FETCH_BAD_INPUT", "url 必须以 http:// 或 https:// 开头")
        if url:
            # SEC-03：拒绝本机/内网/保留地址与异常 URL（任务入口、HTTP 入口和工具入口共用）。
            try:
                validate_outbound_url(url)
            except DomainError as exc:
                return ToolResult.failure("VIDEO_FETCH_BAD_INPUT", exc.message)

        task_id = str(getattr(ctx, "task_id", "") or "") if ctx is not None else ""
        params = getattr(ctx, "params", None) if ctx is not None else None
        requested_source = ""
        if isinstance(params, dict):
            requested_source = str(params.get("source_id") or "").strip()

        source = None
        if requested_source:
            try:
                source = repo.get_source(requested_source)
            except StoreError as exc:
                if exc.code == "VIDEO_FETCH_NOT_FOUND":
                    return ToolResult.failure("VIDEO_FETCH_NOT_FOUND", exc.detail)
                return _failure(exc)
        if source is None and task_id:
            source = repo.find_source_by_task(task_id)
        if source is None:
            try:
                source = repo.create_source(url=url or None, file_id=file_id or None, task_id=task_id)
            except Exception as exc:  # noqa: BLE001
                return _failure(exc)

        source_id = source["id"]
        already_fetched = (
            source["state"] not in ("queued", "fetching", "failed")
            and bool(fetcher.resolve_local_path(source.get("file_id", ""), source.get("local_path", "")))
        )
        if already_fetched:
            local = fetcher.resolve_local_path(source.get("file_id", ""), source.get("local_path", ""))
            return ToolResult.success(
                {
                    "source_id": source_id,
                    "title": source.get("title", ""),
                    "duration": float(source.get("duration") or 0.0),
                    "local_path": local,
                },
                summary=f"来源 {source_id} 已抓取：{source.get('title') or '(未命名)'}",
            )

        repo.update_source(
            source_id, state="fetching", error_code="", warnings=[], local_path=""
        )

        cancel_event = getattr(ctx, "cancel_event", None)
        try:
            if url:
                if cancel_event is not None and cancel_event.is_set():
                    raise FetchError("VIDEO_FETCH_FAILED", "任务已取消")
                with fetcher.fetch_context(cancel_event):
                    downloaded = fetcher.download_url(url)
                persisted = fetcher.persist_download(downloaded)
                local_path = persisted["local_path"]
                title = persisted["title"]
                duration = float(persisted["duration"] or 0.0)
                if duration <= 0:
                    duration = fetcher.probe_duration(local_path)
                max_seconds = _max_minutes() * 60
                if duration > max_seconds:
                    raise FetchError(
                        "VIDEO_FETCH_TOO_LONG",
                        f"视频时长 {duration:.0f} 秒超过上限 {max_seconds} 秒"
                        f"（video.max_duration_minutes={_max_minutes()}）",
                    )
                saved_file_id = persisted["file_id"]
                repo.update_source(
                    source_id,
                    url=url,
                    file_id=saved_file_id,
                    local_path=local_path,
                    title=title,
                    duration=duration,
                    state="fetched",
                    error_code="",
                )
            else:
                local_path = fetcher.resolve_local_path(file_id)
                if not local_path:
                    raise FetchError("VIDEO_FETCH_BAD_INPUT", f"file_id {file_id} 不存在或对应文件已被删除")
                duration = fetcher.probe_duration(local_path)
                max_seconds = _max_minutes() * 60
                if duration > max_seconds:
                    raise FetchError(
                        "VIDEO_FETCH_TOO_LONG",
                        f"视频时长 {duration:.0f} 秒超过上限 {max_seconds} 秒"
                        f"（video.max_duration_minutes={_max_minutes()}）",
                    )
                title = local_path.replace("\\", "/").split("/")[-1]
                repo.update_source(
                    source_id,
                    file_id=file_id,
                    local_path=local_path,
                    title=title,
                    duration=duration,
                    state="fetched",
                    error_code="",
                )

            return ToolResult.success(
                {
                    "source_id": source_id,
                    "title": title,
                    "duration": float(duration or 0.0),
                    "local_path": local_path,
                },
                summary=f"抓取完成：{title}（{float(duration or 0.0):.1f} 秒）",
            )
        except FetchError as exc:
            # 中止导致的失败不写 failed：保留来源进度，续跑时可以从抓取阶段重新开始。
            if cancel_event is None or not cancel_event.is_set():
                repo.update_source(source_id, state="failed", error_code=exc.code, warnings=[exc.detail])
            return ToolResult.failure(exc.code, exc.detail)
        except Exception as exc:  # noqa: BLE001
            detail = f"{type(exc).__name__}: {exc}"
            if cancel_event is None or not cancel_event.is_set():
                repo.update_source(source_id, state="failed", error_code="VIDEO_FETCH_FAILED", warnings=[detail])
            return ToolResult.failure("VIDEO_FETCH_FAILED", detail)


class CreateSourceTool(Tool):
    spec = ToolSpec(
        name="video_fetch_create_source",
        description="【视频组内部】创建一条来源记录（url/file_id 二选一，可绑定 task_id），不执行下载。",
        schema={
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "file_id": {"type": "string"},
                "task_id": {"type": "string"},
            },
        },
        timeout_ms=10000,
        error_codes=_INTERNAL_ERRORS,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        url = str(kwargs.get("url") or "").strip()
        file_id = str(kwargs.get("file_id") or "").strip()
        if bool(url) == bool(file_id):
            return ToolResult.failure("VIDEO_FETCH_BAD_INPUT", "url 与 file_id 必须二选一")
        if url:
            try:
                validate_outbound_url(url)
            except DomainError as exc:
                return ToolResult.failure("VIDEO_FETCH_BAD_INPUT", exc.message)
        try:
            data = repo.create_source(url=url or None, file_id=file_id or None,
                                      task_id=str(kwargs.get("task_id") or ""))
            return ToolResult.success(data, summary=f"已创建来源 {data['id']}")
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)


class GetSourceTool(Tool):
    spec = ToolSpec(
        name="video_fetch_get_source",
        description="【视频组内部】按 source_id 取来源记录（状态、质量、进度、任务关联）。",
        schema={
            "type": "object",
            "properties": {"source_id": {"type": "string"}},
            "required": ["source_id"],
        },
        timeout_ms=10000,
        error_codes=_INTERNAL_ERRORS,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        try:
            data = repo.get_source(str(kwargs.get("source_id") or ""))
            return ToolResult.success(data, summary=f"来源 {data['id']}：{data['state']}")
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)


class FindSourceByTaskTool(Tool):
    spec = ToolSpec(
        name="video_fetch_find_source_by_task",
        description="【视频组内部】按任务 id 查关联的来源记录。",
        schema={
            "type": "object",
            "properties": {"task_id": {"type": "string"}},
            "required": ["task_id"],
        },
        timeout_ms=10000,
        error_codes=_INTERNAL_ERRORS,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        try:
            data = repo.find_source_by_task(str(kwargs.get("task_id") or ""))
            if data is None:
                return ToolResult.failure("VIDEO_FETCH_NOT_FOUND", "该任务没有关联的视频来源")
            return ToolResult.success(data, summary=f"来源 {data['id']}：{data['state']}")
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)


class ListSourcesTool(Tool):
    spec = ToolSpec(
        name="video_fetch_list_sources",
        description="【视频组内部】分页列出来源记录（按创建时间倒序）。",
        schema={
            "type": "object",
            "properties": {
                "limit": {"type": "integer"},
                "offset": {"type": "integer"},
            },
        },
        timeout_ms=10000,
        error_codes=_INTERNAL_ERRORS,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        try:
            limit = int(kwargs.get("limit", 20))
            offset = int(kwargs.get("offset", 0))
        except (TypeError, ValueError):
            return ToolResult.failure("VIDEO_FETCH_BAD_INPUT", "limit / offset 必须为整数")
        if limit < 1 or limit > 100 or offset < 0:
            return ToolResult.failure("VIDEO_FETCH_BAD_INPUT", "limit 须在 1–100，offset 须 ≥ 0")
        try:
            data = repo.list_sources(limit=limit, offset=offset)
            return ToolResult.success(data, summary=f"共 {data['total']} 条来源")
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)


class UpdateSourceTool(Tool):
    spec = ToolSpec(
        name="video_fetch_update_source",
        description="【视频组内部】更新来源记录的状态/进度/质量/元信息等字段。",
        schema={
            "type": "object",
            "properties": {
                "source_id": {"type": "string"},
                "url": {"type": "string"},
                "file_id": {"type": "string"},
                "local_path": {"type": "string"},
                "title": {"type": "string"},
                "duration": {"type": "number"},
                "state": {"type": "string"},
                "error_code": {"type": "string"},
                "quality": {"type": "string"},
                "warnings": {"type": "array"},
                "stats": {"type": "object"},
                "task_id": {"type": "string"},
                "transcribe_cursor": {"type": "number"},
                "transcribe_done": {"type": "boolean"},
                "chunks_done": {"type": "boolean"},
                "ingest_cursor": {"type": "integer"},
                "ingest_done": {"type": "boolean"},
                "indexed_count": {"type": "integer"},
                "skipped_count": {"type": "integer"},
            },
            "required": ["source_id"],
        },
        timeout_ms=10000,
        error_codes=_INTERNAL_ERRORS,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        source_id = str(kwargs.get("source_id") or "")
        fields = {key: value for key, value in kwargs.items() if key != "source_id"}
        try:
            data = repo.update_source(source_id, **fields)
            return ToolResult.success(data, summary=f"已更新来源 {source_id}（{data['state']}）")
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)


class PrepareRetryTool(Tool):
    spec = ToolSpec(
        name="video_fetch_prepare_retry",
        description=(
            "【视频组内部】为失败来源的显式续跑做原子准备：归档旧错误并只回退失败阶段，"
            "使下一次决策真正重新抓取/转写/分块/入库，而不是再次抛出旧错误。"
        ),
        schema={
            "type": "object",
            "properties": {"source_id": {"type": "string"}},
            "required": ["source_id"],
        },
        timeout_ms=10000,
        error_codes=_INTERNAL_ERRORS,
        idempotent=True,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        try:
            data = repo.prepare_retry(str(kwargs.get("source_id") or ""))
            stats = data.get("stats") or {}
            return ToolResult.success(
                data,
                summary=(
                    f"来源 {data['id']} 第 {stats.get('attempt', 1)} 次尝试："
                    f"从 {stats.get('last_retry_phase', '当前')} 阶段重试"
                ),
            )
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)


class DeleteSourceTool(Tool):
    spec = ToolSpec(
        name="video_fetch_delete_source",
        description="【视频组内部】删除来源记录及其段落（不删除平台上传文件与知识库条目）。",
        schema={
            "type": "object",
            "properties": {"source_id": {"type": "string"}},
            "required": ["source_id"],
        },
        timeout_ms=10000,
        error_codes=_INTERNAL_ERRORS,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        try:
            data = repo.delete_source(str(kwargs.get("source_id") or ""))
            return ToolResult.success(data, summary=f"已删除来源 {data['source_id']}")
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)


class SegmentsTool(Tool):
    spec = ToolSpec(
        name="video_fetch_segments",
        description="【视频组内部】按 seq 升序返回来源的全部转写段落。",
        schema={
            "type": "object",
            "properties": {"source_id": {"type": "string"}},
            "required": ["source_id"],
        },
        timeout_ms=10000,
        error_codes=_INTERNAL_ERRORS,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        try:
            data = repo.segments(str(kwargs.get("source_id") or ""))
            return ToolResult.success(data, summary=f"共 {len(data['items'])} 段")
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)


class CommitBatchTool(Tool):
    spec = ToolSpec(
        name="video_fetch_commit_batch",
        description="【视频组内部】在一个事务内追加转写批次段落并更新来源进度/质量字段。",
        schema={
            "type": "object",
            "properties": {
                "source_id": {"type": "string"},
                "segments": {"type": "array"},
                "cursor": {"type": "number"},
                "done": {"type": "boolean"},
                "stats": {"type": "object"},
                "quality": {"type": "string"},
                "warnings": {"type": "array"},
                "state": {"type": "string"},
                "error_code": {"type": "string"},
            },
            "required": ["source_id"],
        },
        timeout_ms=30000,
        error_codes=_INTERNAL_ERRORS,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        try:
            data = repo.commit_batch(
                str(kwargs.get("source_id") or ""),
                kwargs.get("segments") or [],
                cursor=kwargs.get("cursor"),
                done=kwargs.get("done"),
                stats=kwargs.get("stats"),
                quality=kwargs.get("quality"),
                warnings=kwargs.get("warnings"),
                state=kwargs.get("state"),
                error_code=kwargs.get("error_code"),
            )
            return ToolResult.success(data, summary=f"已提交来源 {data['id']} 的转写批次")
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)


class SetChunksTool(Tool):
    spec = ToolSpec(
        name="video_fetch_set_chunks",
        description="【视频组内部】保存来源的时间戳分块清单（覆盖写，标记 chunks_done）。",
        schema={
            "type": "object",
            "properties": {
                "source_id": {"type": "string"},
                "chunks": {"type": "array"},
            },
            "required": ["source_id", "chunks"],
        },
        timeout_ms=30000,
        error_codes=_INTERNAL_ERRORS,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        try:
            data = repo.set_chunks(str(kwargs.get("source_id") or ""), kwargs.get("chunks") or [])
            return ToolResult.success(data, summary=f"已保存 {data['chunks']} 个时间戳分块")
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)


class ChunksBatchTool(Tool):
    spec = ToolSpec(
        name="video_fetch_chunks_batch",
        description="【视频组内部】按游标取一段待入库的时间戳分块（分批入库用）。",
        schema={
            "type": "object",
            "properties": {
                "source_id": {"type": "string"},
                "cursor": {"type": "integer"},
                "limit": {"type": "integer"},
            },
            "required": ["source_id"],
        },
        timeout_ms=10000,
        error_codes=_INTERNAL_ERRORS,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        try:
            cursor = int(kwargs.get("cursor", 0) or 0)
            limit = int(kwargs.get("limit", 30) or 30)
        except (TypeError, ValueError):
            return ToolResult.failure("VIDEO_FETCH_BAD_INPUT", "cursor / limit 必须为整数")
        try:
            data = repo.chunks_batch(str(kwargs.get("source_id") or ""), cursor=cursor, limit=limit)
            return ToolResult.success(
                data, summary=f"取回 {len(data['chunks'])} 块（共 {data['total']} 块）"
            )
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)


TOOLS = [
    VideoFetchTool(),
    CreateSourceTool(),
    GetSourceTool(),
    FindSourceByTaskTool(),
    ListSourcesTool(),
    UpdateSourceTool(),
    PrepareRetryTool(),
    DeleteSourceTool(),
    SegmentsTool(),
    CommitBatchTool(),
    SetChunksTool(),
    ChunksBatchTool(),
]
