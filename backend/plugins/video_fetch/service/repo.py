"""视频来源与段落的仓储（video.fetch 专用）。

所有跨插件读写都必须经过这里的内部工具；业务错误统一抛 StoreError(code, detail)。
"""

import json

from core.host import db, new_id, utcnow
from sqlalchemy import func

from ..models import VideoSegment, VideoSource


class StoreError(Exception):
    """仓储错误：携带已登记错误码与可读细节。"""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(detail or code)


def _iso(dt):
    return dt.isoformat(timespec="seconds") if dt else None


def _load_json(value, default):
    try:
        parsed = json.loads(value) if value else default
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _dump_json(value, default):
    if value is None:
        return json.dumps(default, ensure_ascii=False)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            parsed = default
        return json.dumps(parsed if isinstance(parsed, type(default)) else default,
                          ensure_ascii=False)
    return json.dumps(value, ensure_ascii=False)


def _source_dict(row: VideoSource) -> dict:
    chunks = _load_json(row.chunks_json, [])
    return {
        "id": row.id,
        "url": row.url or "",
        "file_id": row.file_id or "",
        "local_path": row.local_path or "",
        "title": row.title or "",
        "duration": float(row.duration or 0.0),
        "state": row.state or "queued",
        "error_code": row.error_code or "",
        "quality": row.quality or "",
        "warnings": _load_json(row.warnings_json, []),
        "stats": _load_json(row.stats_json, {}),
        "task_id": row.task_id or "",
        "transcribe_cursor": float(row.transcribe_cursor or 0.0),
        "transcribe_done": bool(row.transcribe_done),
        "chunks_done": bool(row.chunks_done),
        "chunks_count": int(row.chunks_count or len(chunks)),
        "ingest_cursor": int(row.ingest_cursor or 0),
        "ingest_done": bool(row.ingest_done),
        "indexed_count": int(row.indexed_count or 0),
        "skipped_count": int(row.skipped_count or 0),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _segment_dict(row: VideoSegment) -> dict:
    return {
        "id": row.id,
        "source_id": row.source_id,
        "seq": int(row.seq or 0),
        "text": row.text or "",
        "start_sec": round(float(row.start_sec or 0.0), 3),
        "end_sec": round(float(row.end_sec or 0.0), 3),
        "confidence": round(float(row.confidence or 0.0), 4),
        "low_confidence": bool(row.low_confidence),
    }


def _get_or_raise(source_id: str) -> VideoSource:
    row = db.session.get(VideoSource, str(source_id or ""))
    if row is None:
        raise StoreError("VIDEO_FETCH_NOT_FOUND", f"来源 {source_id or '(空)'} 不存在")
    return row


def create_source(url=None, file_id=None, task_id: str = "") -> dict:
    try:
        row = VideoSource(
            id=new_id(),
            url=(str(url).strip() if url else None),
            file_id=(str(file_id).strip() if file_id else None),
            task_id=str(task_id or ""),
            title="",
            duration=0.0,
            state="queued",
            created_at=utcnow(),
            updated_at=utcnow(),
            warnings_json="[]",
            stats_json="{}",
            chunks_json="[]",
        )
        db.session.add(row)
        db.session.commit()
        return _source_dict(row)
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        raise StoreError("VIDEO_FETCH_DB_FAILED", f"{type(exc).__name__}: {exc}") from exc


def get_source(source_id: str) -> dict:
    try:
        return _source_dict(_get_or_raise(source_id))
    except StoreError:
        raise
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        raise StoreError("VIDEO_FETCH_DB_FAILED", f"{type(exc).__name__}: {exc}") from exc


def find_source_by_task(task_id: str):
    try:
        row = (
            db.session.query(VideoSource)
            .filter(VideoSource.task_id == str(task_id or ""))
            .order_by(VideoSource.created_at.desc(), VideoSource.id.desc())
            .first()
        )
        return _source_dict(row) if row is not None else None
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        raise StoreError("VIDEO_FETCH_DB_FAILED", f"{type(exc).__name__}: {exc}") from exc


def list_sources(limit: int = 20, offset: int = 0) -> dict:
    try:
        total = int(db.session.query(func.count(VideoSource.id)).scalar() or 0)
        rows = (
            db.session.query(VideoSource)
            .order_by(VideoSource.created_at.desc(), VideoSource.id.desc())
            .offset(int(offset))
            .limit(int(limit))
            .all()
        )
        return {
            "items": [_source_dict(row) for row in rows],
            "total": total,
            "limit": int(limit),
            "offset": int(offset),
        }
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        raise StoreError("VIDEO_FETCH_DB_FAILED", f"{type(exc).__name__}: {exc}") from exc


_UPDATABLE = {
    "url", "file_id", "local_path", "title", "duration", "state", "error_code",
    "quality", "warnings", "stats", "task_id", "transcribe_cursor",
    "transcribe_done", "chunks_done", "ingest_cursor", "ingest_done",
    "indexed_count", "skipped_count",
}


def update_source(source_id: str, **fields) -> dict:
    try:
        row = _get_or_raise(source_id)
        for key, value in fields.items():
            if key not in _UPDATABLE or value is None:
                continue
            if key == "warnings":
                row.warnings_json = _dump_json(value, [])
            elif key == "stats":
                row.stats_json = _dump_json(value, {})
            elif key == "duration":
                row.duration = float(value)
            elif key == "transcribe_cursor":
                row.transcribe_cursor = float(value)
            elif key in {
                "transcribe_done", "chunks_done", "ingest_done",
            }:
                setattr(row, key, bool(value))
            elif key in {"ingest_cursor", "indexed_count", "skipped_count"}:
                setattr(row, key, int(value))
            else:
                setattr(row, key, str(value))
        row.updated_at = utcnow()
        db.session.commit()
        return _source_dict(row)
    except StoreError:
        db.session.rollback()
        raise
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        raise StoreError("VIDEO_FETCH_DB_FAILED", f"{type(exc).__name__}: {exc}") from exc


def _retry_phase(row: VideoSource) -> str:
    """根据失败时留下的进度判断从哪个阶段重新开始，避免一律重头或一律跳过。"""
    code = str(row.error_code or "")
    if code.startswith("VIDEO_FETCH_") or not row.local_path:
        return "fetch"
    if row.chunks_done or row.ingest_done:
        return "ingest"
    if row.transcribe_done:
        # 转写已到末尾但质量判定失败时没有 quality 值；需清除旧段落重新转写。
        if not str(row.quality or "").strip() and code == "VIDEO_TRANSCRIBE_FAILED":
            return "transcribe_full"
        return "chunk"
    return "transcribe"


def prepare_retry(source_id: str) -> dict:
    """为一次显式重试做原子准备：归档旧错误、递增尝试号、只回退失败阶段。

    由 `/api/tasks/<id>/resume` 触发的下一次决策调用；不会自动重试。
    - 抓取失败：清掉下载产物/旧临时进度，重新抓取（上传的原始 file_id 保留）；
    - 转写中途失败：保留游标与已转写段落，从断点继续；
    - 转写终局质量失败：清空旧段落与游标，重新转写；
    - 分块失败：保留转写段落，重新分块；
    - 入库失败：保留游标与计数，从入库断点继续（依赖 kb_ingest_chunks 幂等）。
    """
    try:
        row = _get_or_raise(source_id)
        if row.state != "failed":
            return _source_dict(row)
        phase = _retry_phase(row)
        stats = _load_json(row.stats_json, {})
        warnings = _load_json(row.warnings_json, [])
        history = stats.get("failure_history")
        history = list(history) if isinstance(history, list) else []
        try:
            previous_attempt = max(1, int(stats.get("attempt") or 1))
        except (TypeError, ValueError):
            previous_attempt = 1
        history.append({
            "attempt": previous_attempt,
            "phase": phase,
            "error_code": str(row.error_code or ""),
            "detail": "；".join(str(w) for w in warnings)[:500],
            "failed_at": _iso(row.updated_at),
        })
        stats["failure_history"] = history[-20:]
        stats["attempt"] = previous_attempt + 1
        try:
            stats["retry_count"] = int(stats.get("retry_count") or 0) + 1
        except (TypeError, ValueError):
            stats["retry_count"] = 1
        stats["last_retry_phase"] = phase
        stats["last_retry_at"] = _iso(utcnow())

        def reset_ingest() -> None:
            row.ingest_cursor = 0
            row.ingest_done = False
            row.indexed_count = 0
            row.skipped_count = 0

        if phase == "fetch":
            row.state = "queued"
            row.local_path = None
            if row.url:
                # URL 来源的 file_id 是上一次下载持久化后的产物，重抓时一并作废。
                row.file_id = None
            row.transcribe_cursor = 0.0
            row.transcribe_done = False
            row.quality = ""
            row.chunks_done = False
            row.chunks_json = "[]"
            row.chunks_count = 0
            reset_ingest()
            db.session.query(VideoSegment).filter(
                VideoSegment.source_id == row.id
            ).delete(synchronize_session=False)
            for key in ("rtf", "last_norm", "quality_report"):
                stats.pop(key, None)
        elif phase == "transcribe":
            row.state = "fetched"
            for key in ("rtf", "last_norm"):
                stats.pop(key, None)
        elif phase == "transcribe_full":
            row.state = "fetched"
            row.transcribe_cursor = 0.0
            row.transcribe_done = False
            row.quality = ""
            row.chunks_done = False
            row.chunks_json = "[]"
            row.chunks_count = 0
            reset_ingest()
            db.session.query(VideoSegment).filter(
                VideoSegment.source_id == row.id
            ).delete(synchronize_session=False)
            for key in ("rtf", "last_norm", "quality_report"):
                stats.pop(key, None)
        elif phase == "chunk":
            row.state = "transcribed"
            row.chunks_done = False
            row.chunks_json = "[]"
            row.chunks_count = 0
            reset_ingest()
            stats.pop("quality_report", None)
        else:  # ingest
            row.state = "ingesting"
            # 入库失败不动已确认的 transcribe/chunks/cursor 进度，继续从游标提交。
        row.error_code = ""
        row.warnings_json = "[]"
        row.stats_json = _dump_json(stats, {})
        row.updated_at = utcnow()
        db.session.commit()
        return _source_dict(row)
    except StoreError:
        db.session.rollback()
        raise
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        raise StoreError("VIDEO_FETCH_DB_FAILED", f"{type(exc).__name__}: {exc}") from exc


def delete_source(source_id: str) -> dict:
    try:
        row = _get_or_raise(source_id)
        db.session.query(VideoSegment).filter(
            VideoSegment.source_id == str(source_id)
        ).delete(synchronize_session=False)
        db.session.delete(row)
        db.session.commit()
        return {"deleted": True, "source_id": str(source_id)}
    except StoreError:
        db.session.rollback()
        raise
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        raise StoreError("VIDEO_FETCH_DB_FAILED", f"{type(exc).__name__}: {exc}") from exc


def segments(source_id: str) -> dict:
    try:
        _get_or_raise(source_id)
        rows = (
            db.session.query(VideoSegment)
            .filter(VideoSegment.source_id == str(source_id))
            .order_by(VideoSegment.seq.asc())
            .all()
        )
        return {"items": [_segment_dict(row) for row in rows]}
    except StoreError:
        raise
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        raise StoreError("VIDEO_FETCH_DB_FAILED", f"{type(exc).__name__}: {exc}") from exc


def commit_batch(
    source_id: str,
    segments_list,
    *,
    cursor=None,
    done=None,
    stats=None,
    quality=None,
    warnings=None,
    state=None,
    error_code=None,
) -> dict:
    """在同一事务内追加转写段落并更新来源进度（批次结果原子落库）。"""
    items = list(segments_list or [])
    if len(items) > 500:
        raise StoreError("VIDEO_FETCH_TOO_MANY", f"单批段落数 {len(items)} 超过 500")
    try:
        row = _get_or_raise(source_id)
        max_seq = (
            db.session.query(func.max(VideoSegment.seq))
            .filter(VideoSegment.source_id == str(source_id))
            .scalar()
        )
        next_seq = int(max_seq or 0) + 1
        now = utcnow()
        for item in items:
            if not isinstance(item, dict):
                raise StoreError("VIDEO_FETCH_BAD_INPUT", "段落必须是对象")
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            start = item.get("start_sec", item.get("start", 0.0))
            end = item.get("end_sec", item.get("end", 0.0))
            db.session.add(VideoSegment(
                id=new_id(),
                source_id=str(source_id),
                seq=next_seq,
                text=text,
                start_sec=float(start or 0.0),
                end_sec=float(end or 0.0),
                confidence=float(item.get("confidence") or 0.0),
                low_confidence=bool(item.get("low_confidence")),
                created_at=now,
            ))
            next_seq += 1
        if cursor is not None:
            row.transcribe_cursor = float(cursor)
        if done is not None:
            row.transcribe_done = bool(done)
        if stats is not None:
            row.stats_json = _dump_json(stats, {})
        if quality is not None:
            row.quality = str(quality)
        if warnings is not None:
            row.warnings_json = _dump_json(warnings, [])
        if state is not None:
            row.state = str(state)
        if error_code is not None:
            row.error_code = str(error_code)
        row.updated_at = now
        db.session.commit()
        return _source_dict(row)
    except StoreError:
        db.session.rollback()
        raise
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        raise StoreError("VIDEO_FETCH_DB_FAILED", f"{type(exc).__name__}: {exc}") from exc


def set_chunks(source_id: str, chunks) -> dict:
    """保存该来源的时间戳分块清单（幂等覆盖）。"""
    items = list(chunks or [])
    if len(items) > 5000:
        raise StoreError("VIDEO_FETCH_TOO_MANY", f"分块数 {len(items)} 超过 5000")
    try:
        row = _get_or_raise(source_id)
        row.chunks_json = json.dumps(items, ensure_ascii=False)
        row.chunks_count = len(items)
        row.chunks_done = True
        row.updated_at = utcnow()
        db.session.commit()
        return {"chunks": len(items), "source": _source_dict(row)}
    except StoreError:
        db.session.rollback()
        raise
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        raise StoreError("VIDEO_FETCH_DB_FAILED", f"{type(exc).__name__}: {exc}") from exc


def chunks_batch(source_id: str, cursor: int = 0, limit: int = 30) -> dict:
    try:
        row = _get_or_raise(source_id)
        chunks = _load_json(row.chunks_json, [])
        total = len(chunks)
        start = max(0, min(int(cursor or 0), total))
        size = max(1, min(int(limit or 30), 200))
        batch = chunks[start:start + size]
        next_cursor = start + len(batch)
        return {
            "chunks": batch,
            "total": total,
            "cursor": start,
            "next_cursor": next_cursor,
            "done": next_cursor >= total,
        }
    except StoreError:
        raise
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        raise StoreError("VIDEO_FETCH_DB_FAILED", f"{type(exc).__name__}: {exc}") from exc
