"""E4 任务类型：video_ingest（抓取 → 转写 → 分块 → kb_ingest_chunks）。

自定义决策源 `VideoIngestDecider` 的关键设计：
- **无内存状态**：每一步都通过 video_fetch 的内部工具读取来源记录里的进度/断点，
  平台因预算进入 PARTIAL 后 `/resume` 可以安全续跑；
- **分批**：转写工具单次只处理一个时间窗（由工具按速度自适应）；入库每批最多
  INGEST_BATCH 个分块，避免撞上 W1 `kb_ingest_chunks` 的 120 秒工具超时；
- **显式失败**：平台“工具失败不终止任务”，因此下一步决策时检查上一步 observation：
  失败则把来源标记 failed 并抛出带具体错误码的异常，让任务终态为 FAILED；
- **低质量不静默通过**：转写完成后若 quality=low，将来源标记 low_quality 并在入库前终止。
"""

import re

from core.host import (
    DomainError, TaskType, final_decision, resolve_tool, tool_decision, validate_outbound_url,
)

INGEST_BATCH = 30
_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]+$")


def _split_brief(brief: str) -> tuple[str, str]:
    text = str(brief or "").strip()
    if ":" in text:
        head, tail = text.split(":", 1)
        head = head.strip()
        if _CODE_RE.match(head):
            return head, tail.strip()
    return "VIDEO_ENTRY_BAD_PARAMS", text or "视频知识化任务失败"


def _parse_counts(brief: str, submitted: int) -> tuple[int, int]:
    """从 W1 工具摘要（入库 X 条，跳过 Y 条）解析计数；解析失败按整批入库计。"""
    text = str(brief or "")
    match = re.search(r"入库\s*(\d+)\s*条[，,]\s*跳过\s*(\d+)\s*条", text)
    if match:
        return int(match.group(1)), int(match.group(2))
    match = re.search(r"入库\s*(\d+)", text)
    if match:
        indexed = int(match.group(1))
        return indexed, max(0, int(submitted) - indexed)
    return int(submitted), 0


class VideoIngestDecider:
    """无状态决策源：每次 decide 从来源记录重建当前阶段。"""

    def __init__(self, params: dict):
        self.params = dict(params or {})

    @staticmethod
    def _try_tool(name: str, **kwargs):
        tool = resolve_tool(name)
        if tool is None:
            from core.host import ToolResult

            return ToolResult.failure("NO_SUCH_TOOL", f"工具 {name} 未注册（依赖插件未启用）")
        return tool.run(ctx=None, **kwargs)

    def _must_tool(self, name: str, **kwargs):
        result = self._try_tool(name, **kwargs)
        if not result.ok:
            raise RuntimeError(f"{result.error_code}: {result.error}")
        return result.data

    def _mark_failed(self, source_id: str, code: str, detail: str) -> None:
        try:
            self._try_tool(
                "video_fetch_update_source",
                source_id=source_id,
                state="failed",
                error_code=str(code or "VIDEO_ENTRY_BAD_PARAMS"),
                warnings=[str(detail or code or "视频知识化失败")],
            )
        except Exception:  # noqa: BLE001
            pass

    def _ensure_source(self, ctx) -> dict:
        source_id = str(self.params.get("source_id") or "").strip()
        if source_id:
            return self._must_tool("video_fetch_get_source", source_id=source_id)

        task_id = str(getattr(ctx, "task_id", "") or "")
        if task_id:
            found = self._try_tool("video_fetch_find_source_by_task", task_id=task_id)
            if found.ok:
                return found.data or {}
            if found.error_code != "VIDEO_FETCH_NOT_FOUND":
                raise RuntimeError(f"{found.error_code}: {found.error}")

        url = str(self.params.get("url") or "").strip()
        file_id = str(self.params.get("file_id") or "").strip()
        if bool(url) == bool(file_id):
            raise RuntimeError(
                "VIDEO_ENTRY_BAD_PARAMS: 任务参数需提供 source_id，或 url/file_id 二选一"
            )
        if url:
            # SEC-03：任务入口（/api/tasks 的 params.url）与 HTTP 入口使用同一校验。
            try:
                validate_outbound_url(url)
            except DomainError as exc:
                raise RuntimeError(f"VIDEO_ENTRY_BAD_PARAMS: {exc.message}") from exc
        return self._must_tool(
            "video_fetch_create_source",
            url=url or None,
            file_id=file_id or None,
            task_id=task_id,
        )

    def _mark_low_quality(self, source: dict) -> None:
        try:
            self._try_tool(
                "video_fetch_update_source",
                source_id=source["id"],
                state="low_quality",
                error_code="VIDEO_TRANSCRIBE_LOW_QUALITY",
            )
        except Exception:  # noqa: BLE001
            pass

    def _advance_ingest(self, source: dict, brief: str) -> dict:
        source_id = source["id"]
        cursor = int(source.get("ingest_cursor") or 0)
        batch = self._try_tool(
            "video_fetch_chunks_batch", source_id=source_id, cursor=cursor, limit=INGEST_BATCH
        )
        if not batch.ok:
            self._mark_failed(source_id, batch.error_code, batch.error)
            raise RuntimeError(f"{batch.error_code}: {batch.error}")
        chunks = (batch.data or {}).get("chunks") or []
        total = int((batch.data or {}).get("total") or 0)
        submitted = len(chunks)
        new_cursor = cursor + submitted
        done = new_cursor >= total
        indexed, skipped = _parse_counts(brief, submitted)
        updated = self._try_tool(
            "video_fetch_update_source",
            source_id=source_id,
            ingest_cursor=new_cursor,
            ingest_done=bool(done),
            indexed_count=int(source.get("indexed_count") or 0) + indexed,
            skipped_count=int(source.get("skipped_count") or 0) + skipped,
            state="succeeded" if done else "ingesting",
        )
        if not updated.ok:
            self._mark_failed(source_id, updated.error_code, updated.error)
            raise RuntimeError(f"{updated.error_code}: {updated.error}")
        return updated.data or source

    def decide(self, ctx):
        source = self._ensure_source(ctx)
        source_id = source["id"]
        last = ctx.observations[-1] if ctx.observations else None

        # 0) 显式续跑一个 failed 任务：本轮是新的尝试，先归档旧错误并只回退失败阶段。
        #    同一轮执行内上一次工具失败时 observations 非空，仍走下面的快速失败分支，
        #    不会自动循环重试；只有 /resume 重新入队后的全新上下文才会走到这里。
        if last is None and source.get("state") == "failed":
            source = self._must_tool("video_fetch_prepare_retry", source_id=source_id)

        # 1) 上一步工具失败：工具失败不会终止平台任务，由决策源显式判定失败
        if last is not None and not last.ok:
            code, detail = _split_brief(last.brief)
            if source.get("state") != "failed" or source.get("error_code") != code:
                self._mark_failed(source_id, code, detail)
            raise RuntimeError(f"{code}: {detail}")

        # 2) 上一回合 kb_ingest_chunks 成功：推进入库游标与计数
        if last is not None and last.ok and last.tool == "kb_ingest_chunks":
            source = self._advance_ingest(source, last.brief)

        # 3) 来源终态检查
        if source.get("state") == "failed":
            detail = "；".join(source.get("warnings") or []) or "视频知识化失败"
            raise RuntimeError(f"{source.get('error_code') or 'VIDEO_ENTRY_BAD_PARAMS'}: {detail}")
        if source.get("state") == "low_quality":
            detail = "；".join(source.get("warnings") or []) or "转写质量偏低，已停止入库"
            raise RuntimeError(f"VIDEO_TRANSCRIBE_LOW_QUALITY: {detail}")

        # 4) ① 抓取
        if not source.get("local_path") or source.get("state") in {"queued", "fetching"}:
            args = {}
            if source.get("url"):
                args["url"] = source["url"]
            elif source.get("file_id"):
                args["file_id"] = source["file_id"]
            elif self.params.get("url"):
                args["url"] = self.params["url"]
            elif self.params.get("file_id"):
                args["file_id"] = self.params["file_id"]
            else:
                raise RuntimeError("VIDEO_FETCH_BAD_INPUT: 来源缺少 url/file_id，无法抓取")
            return tool_decision("video_fetch", args, "① 抓取视频/音频并登记来源")

        # 5) ② 转写（可能多回合，直到 transcribe_done）
        if not source.get("transcribe_done"):
            return tool_decision(
                "video_transcribe", {"source_id": source_id},
                "② 本地语音转写（按时间窗分批，续跑直到完成）",
            )

        # 6) 低质量：显式标记并终止（不入库）
        if source.get("quality") == "low":
            self._mark_low_quality(source)
            detail = "；".join(source.get("warnings") or []) or "转写质量偏低，已停止入库"
            raise RuntimeError(f"VIDEO_TRANSCRIBE_LOW_QUALITY: {detail}")

        # 7) ③ 分块
        if not source.get("chunks_done"):
            return tool_decision(
                "video_chunk", {"source_id": source_id},
                "③ 按时间戳分块并生成 #t=<起>-<止> provenance",
            )

        # 8) ④ 分批入库 kb_ingest_chunks
        if not source.get("ingest_done"):
            cursor = int(source.get("ingest_cursor") or 0)
            batch = self._try_tool(
                "video_fetch_chunks_batch", source_id=source_id, cursor=cursor, limit=INGEST_BATCH
            )
            if not batch.ok:
                self._mark_failed(source_id, batch.error_code, batch.error)
                raise RuntimeError(f"{batch.error_code}: {batch.error}")
            chunks = (batch.data or {}).get("chunks") or []
            total = int((batch.data or {}).get("total") or 0)
            if not chunks:
                updated = self._try_tool(
                    "video_fetch_update_source",
                    source_id=source_id,
                    ingest_cursor=total,
                    ingest_done=True,
                    state="succeeded",
                )
                if not updated.ok:
                    self._mark_failed(source_id, updated.error_code, updated.error)
                    raise RuntimeError(f"{updated.error_code}: {updated.error}")
                return final_decision(f"视频知识化完成：{source.get('title') or source_id}（无可入库分块）")
            return tool_decision(
                "kb_ingest_chunks",
                {
                    "material_ref": source_id,
                    "source_type": "video",
                    "chunks": [
                        {"text": str(c.get("text") or ""), "provenance": str(c.get("provenance") or "")}
                        for c in chunks
                    ],
                },
                f"④ 写入知识库：第 {cursor + 1}–{cursor + len(chunks)} 块（共 {total} 块）",
            )

        # 9) 全部完成
        return final_decision(
            f"视频知识化完成：{source.get('title') or source_id}，"
            f"{int(source.get('chunks_count') or 0)} 个分块，"
            f"入库 {int(source.get('indexed_count') or 0)} 条"
        )


def _build_decider(params: dict, registry):
    return VideoIngestDecider(params)


TASKS = [
    TaskType(
        code="video_ingest",
        title="视频知识化",
        description="抓取视频 → 本地转写 → 时间戳分块 → 写入知识库（支持分批断点续跑）",
        params_schema={
            "type": "object",
            "properties": {
                "source_id": {
                    "type": "string",
                    "description": "POST /api/plugins/video.entry/sources 预创建的来源标识（推荐）",
                },
                "url": {"type": "string", "description": "视频链接（与 source_id 二选一）"},
                "file_id": {"type": "string", "description": "平台已上传文件 id（与 url 二选一）"},
            },
        },
        build_decider=_build_decider,
    )
]
