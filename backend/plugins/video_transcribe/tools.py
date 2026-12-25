"""E1 工具：video_transcribe（对外）与 video_chunk（组内分块工具）。

video_transcribe 的关键设计：
- 每次调用只处理一个音频时间窗（按设备/历史速度自适应窗口），远低于平台 10 分钟
  单工具硬超时；未完成时返回 done=false + cursor，由任务的决策源继续调用；
- 段落与进度通过 video_fetch_commit_batch 在同一事务内落库，崩溃/续跑不重不漏；
- 模型目录缺失、依赖缺失、转写失败都会把来源标记为 failed 并返回可读错误码；
- 质量 verdict=failed 时工具失败；verdict=low 时工具成功但显式返回 quality="low"。
"""

import shutil
import time
from pathlib import Path

from core.host import Tool, ToolResult, ToolSpec, create_workdir, file_path, resolve_tool

from .service import audio, chunker, quality, whisper
from .service.errors import TranscribeError

_TRANSCRIBE_ERRORS = [
    "VIDEO_TRANSCRIBE_BAD_INPUT", "VIDEO_TRANSCRIBE_MODEL_MISSING",
    "VIDEO_TRANSCRIBE_DEPENDENCY_MISSING", "VIDEO_TRANSCRIBE_FAILED",
    "VIDEO_TRANSCRIBE_LOW_QUALITY", "VIDEO_TRANSCRIBE_DB_FAILED",
    "VIDEO_FETCH_NOT_FOUND", "NO_SUCH_TOOL",
]


def _call(name: str, **kwargs) -> ToolResult:
    tool = resolve_tool(name)
    if tool is None:
        return ToolResult.failure("NO_SUCH_TOOL", f"内部工具 {name} 未注册（依赖插件未启用）")
    return tool.run(ctx=None, **kwargs)


def _mark_failed(source_id: str, code: str, detail: str) -> None:
    try:
        _call(
            "video_fetch_update_source",
            source_id=source_id,
            state="failed",
            error_code=code,
            warnings=[detail] if detail else [],
        )
    except Exception:  # noqa: BLE001
        pass


def _resolve_source_path(source: dict) -> str:
    file_id = str(source.get("file_id") or "")
    if file_id:
        resolved = file_path(file_id)
        if resolved:
            return str(resolved)
    fallback = str(source.get("local_path") or "")
    if fallback and Path(fallback).is_file():
        return fallback
    return ""


class VideoTranscribeTool(Tool):
    spec = ToolSpec(
        name="video_transcribe",
        description=(
            "本地语音转写：对已抓取的视频来源 source_id 转写一个时间窗，按 time 戳保留段落"
            "并做质量校验。长音频会分批返回 done=false，任务决策源需继续调用直到 done=true。"
            "模型目录缺失时返回 VIDEO_TRANSCRIBE_MODEL_MISSING；质量低时显式返回 quality=low。"
        ),
        schema={
            "type": "object",
            "properties": {
                "source_id": {"type": "string", "description": "video_fetch 返回的来源标识"},
            },
            "required": ["source_id"],
        },
        timeout_ms=540000,
        max_retry=0,
        error_codes=_TRANSCRIBE_ERRORS,
        idempotent=True,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        source_id = str(kwargs.get("source_id") or "").strip()
        if not source_id:
            return ToolResult.failure("VIDEO_TRANSCRIBE_BAD_INPUT", "source_id 不得为空")
        cancel_event = getattr(ctx, "cancel_event", None)

        def _cancelled() -> bool:
            return cancel_event is not None and cancel_event.is_set()

        if _cancelled():
            # 中止不把来源标 failed：保留游标，续跑时可以继续转写。
            return ToolResult.failure("VIDEO_TRANSCRIBE_FAILED", "任务已取消")

        got = _call("video_fetch_get_source", source_id=source_id)
        if not got.ok:
            return ToolResult.failure(got.error_code, got.error)
        source = got.data or {}

        # 已完成的幂等返回：按契约返回已保留段落与最终质量
        if source.get("transcribe_done"):
            stored = _call("video_fetch_segments", source_id=source_id)
            segments = (stored.data or {}).get("items", []) if stored.ok else []
            return ToolResult.success(
                {
                    "segments": segments,
                    "quality": source.get("quality") or "ok",
                    "warnings": list(source.get("warnings") or []),
                    "done": True,
                    "cursor": float(source.get("transcribe_cursor") or 0.0),
                },
                summary=f"转写已完成：{len(segments)} 段（质量 {source.get('quality') or 'ok'}）",
            )

        local_path = _resolve_source_path(source)
        if not local_path:
            detail = "找不到来源对应的本地文件（file_id/local_path 均不可用），请重新抓取"
            _mark_failed(source_id, "VIDEO_TRANSCRIBE_FAILED", detail)
            return ToolResult.failure("VIDEO_TRANSCRIBE_FAILED", detail)

        duration = float(source.get("duration") or 0.0)
        if duration <= 0:
            duration = audio.probe_duration(local_path)
        if duration <= 0:
            detail = "无法探测媒体时长（请确认 ffmpeg/ffprobe 可用且文件包含音轨）"
            _mark_failed(source_id, "VIDEO_TRANSCRIBE_FAILED", detail)
            return ToolResult.failure("VIDEO_TRANSCRIBE_FAILED", detail)

        cursor = max(0.0, float(source.get("transcribe_cursor") or 0.0))
        cfg = whisper.current_config()

        stats_prev = dict(source.get("stats") or {})
        prev_norm = str(stats_prev.pop("last_norm", "") or "")
        rtf = 0.0
        try:
            rtf = float(stats_prev.get("rtf") or 0.0)
        except (TypeError, ValueError):
            rtf = 0.0

        remaining = max(0.0, duration - cursor)
        if remaining <= 0.05:
            window = 0.05
        elif rtf > 0:
            window = max(30.0, min(1200.0, 400.0 / rtf))
            window = max(5.0, min(window, remaining))
        else:
            # 首次窗口保守：CPU 60 秒 / GPU 300 秒音频；之后按实测速度自适应
            window = 60.0 if cfg["device"] == "cpu" else 300.0
            window = max(5.0, min(window, remaining))

        if _cancelled():
            return ToolResult.failure("VIDEO_TRANSCRIBE_FAILED", "任务已取消")
        started = time.monotonic()
        # 转写窗口 WAV 也放平台受控工作目录：不依赖系统 TEMP / mkdtemp，避免受限沙箱拒写。
        try:
            tmpdir = create_workdir("video", prefix="transcribe-")
        except OSError as exc:
            detail = (
                f"视频转写工作目录不可写：{exc}；"
                "请检查平台数据目录权限，或把 MKAP_VIDEO_WORK_DIR 指向可写目录"
            )
            _mark_failed(source_id, "VIDEO_TRANSCRIBE_FAILED", detail)
            return ToolResult.failure("VIDEO_TRANSCRIBE_FAILED", detail)
        wav_path = str(Path(tmpdir) / "window.wav")
        handle = None
        raw = []
        meta = {}
        try:
            try:
                handle = whisper.load_with_fallback()
                audio.extract_window(local_path, cursor, window, wav_path)
                try:
                    raw, meta = whisper.transcribe_audio(
                        wav_path, handle, cursor, cfg["language"], soft_deadline_sec=400.0
                    )
                except TranscribeError as exc:
                    # CUDA 常见坑：模型能加载，第一次推理才缺 cublas/显存不足。降级 CPU 重试一次。
                    if exc.code == "VIDEO_TRANSCRIBE_MODEL_MISSING" and handle.device != "cpu":
                        handle = whisper.load_with_fallback(force_cpu=True)
                        handle.warnings.append("GPU 推理失败，已降级为 CPU/int8 重试")
                        raw, meta = whisper.transcribe_audio(
                            wav_path, handle, cursor, cfg["language"], soft_deadline_sec=400.0
                        )
                    else:
                        raise
            except TranscribeError as exc:
                _mark_failed(source_id, exc.code, exc.detail)
                return ToolResult.failure(exc.code, exc.detail)
            except Exception as exc:  # noqa: BLE001
                detail = f"{type(exc).__name__}: {exc}"
                _mark_failed(source_id, "VIDEO_TRANSCRIBE_FAILED", detail)
                return ToolResult.failure("VIDEO_TRANSCRIBE_FAILED", detail)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

        if _cancelled():
            return ToolResult.failure("VIDEO_TRANSCRIBE_FAILED", "任务已取消")

        if meta.get("ended_early"):
            processed_end = cursor + max(0.0, float(meta.get("last_end") or 0.0))
        else:
            processed_end = min(duration, cursor + window)
        new_cursor = min(duration, max(cursor, processed_end))
        if new_cursor <= cursor:
            detail = "转写未能推进进度（软超时前没有产生任何分段），请检查音频或换用更小模型"
            _mark_failed(source_id, "VIDEO_TRANSCRIBE_FAILED", detail)
            return ToolResult.failure("VIDEO_TRANSCRIBE_FAILED", detail)
        done = new_cursor >= duration - 0.05

        kept, batch_stats, last_norm = quality.process_batch(raw, prev_norm=prev_norm)
        merged = quality.merge_stats(stats_prev, batch_stats)
        elapsed = max(0.001, time.monotonic() - started)
        processed = max(0.001, new_cursor - cursor)
        merged["rtf"] = round(elapsed / processed, 4)
        merged["last_norm"] = last_norm

        warnings = list(handle.warnings if handle is not None else [])
        quality_val = ""
        state = "transcribing"
        error_code = ""
        report = None
        if done:
            report = quality.finalize_report(merged)
            warnings.extend(report["warnings"])
            merged["quality_report"] = report
            if report["verdict"] == quality.VERDICT_FAILED:
                state = "failed"
                error_code = "VIDEO_TRANSCRIBE_FAILED"
            else:
                state = "transcribed"
                quality_val = report["verdict"]

        committed = _call(
            "video_fetch_commit_batch",
            source_id=source_id,
            segments=kept,
            cursor=round(new_cursor, 3),
            done=bool(done),
            stats=merged,
            quality=quality_val,
            warnings=warnings,
            state=state,
            error_code=error_code,
        )
        if not committed.ok:
            return ToolResult.failure(committed.error_code, committed.error)

        if state == "failed":
            detail = "；".join(report["warnings"]) if report and report["warnings"] else "有效文本不足"
            return ToolResult.failure("VIDEO_TRANSCRIBE_FAILED", detail)

        data = {
            "segments": kept,
            "quality": quality_val if done else "unknown",
            "warnings": warnings,
            "done": bool(done),
            "cursor": round(float(new_cursor), 3),
        }
        summary = f"转写批次：{len(kept)} 段，进度 {new_cursor:.1f}/{duration:.1f}s"
        if done:
            summary += f"（完成，质量 {quality_val}）"
        return ToolResult.success(data, summary=summary)


class VideoChunkTool(Tool):
    spec = ToolSpec(
        name="video_chunk",
        description=(
            "【视频组内部】把来源的转写段落按时间戳合并为知识分块，"
            "每块带 provenance=<source_id>#t=<起>-<止>（秒），保存到来源记录。"
        ),
        schema={
            "type": "object",
            "properties": {"source_id": {"type": "string"}},
            "required": ["source_id"],
        },
        timeout_ms=60000,
        max_retry=0,
        error_codes=_TRANSCRIBE_ERRORS,
        idempotent=True,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        source_id = str(kwargs.get("source_id") or "").strip()
        if not source_id:
            return ToolResult.failure("VIDEO_TRANSCRIBE_BAD_INPUT", "source_id 不得为空")
        got = _call("video_fetch_get_source", source_id=source_id)
        if not got.ok:
            return ToolResult.failure(got.error_code, got.error)
        source = got.data or {}
        if source.get("chunks_done"):
            return ToolResult.success(
                {
                    "source_id": source_id,
                    "chunks": int(source.get("chunks_count") or 0),
                    "state": source.get("state") or "chunked",
                },
                summary=f"分块已完成：{int(source.get('chunks_count') or 0)} 块",
            )

        seg_res = _call("video_fetch_segments", source_id=source_id)
        if not seg_res.ok:
            return ToolResult.failure(seg_res.error_code, seg_res.error)
        segments = (seg_res.data or {}).get("items") or []
        if not segments:
            detail = "没有可用的转写段落，无法分块"
            _mark_failed(source_id, "VIDEO_TRANSCRIBE_FAILED", detail)
            return ToolResult.failure("VIDEO_TRANSCRIBE_FAILED", detail)

        chunks = chunker.build_chunks(source_id, segments)
        if not chunks:
            detail = "分块结果为空"
            _mark_failed(source_id, "VIDEO_TRANSCRIBE_FAILED", detail)
            return ToolResult.failure("VIDEO_TRANSCRIBE_FAILED", detail)

        saved = _call("video_fetch_set_chunks", source_id=source_id, chunks=chunks)
        if not saved.ok:
            return ToolResult.failure(saved.error_code, saved.error)
        updated = _call("video_fetch_update_source", source_id=source_id, state="chunked")
        if not updated.ok:
            return ToolResult.failure(updated.error_code, updated.error)
        return ToolResult.success(
            {"source_id": source_id, "chunks": len(chunks), "state": "chunked"},
            summary=f"生成 {len(chunks)} 个时间戳分块",
        )


TOOLS = [VideoTranscribeTool(), VideoChunkTool()]
