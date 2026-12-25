"""转写质量校验（移植并简化自旧项目 domains/und/quality.py）。

设计口径（W3 契约冻结）：
- 低置信度段**不丢弃**，保留并标记 `low_confidence`，供界面高亮与 warnings 说明；
- 空段/语气词、模型自报高压缩比、段内连续复读、相邻段近似重复 → 丢弃；
- 完成时按累计统计给出 verdict：
  - `failed`：有效文本 < 50 字（无可用内容）；
  - `low`：重复/丢弃字符占比 > 50%，或低置信度段占比 > 30%；
  - `ok`：其余情况。
- 低质量不静默通过：tool 返回 `quality="low"`，任务在入库前终止并标记来源。
"""

import re
from dataclasses import dataclass

VERDICT_OK = "ok"
VERDICT_LOW = "low"
VERDICT_FAILED = "failed"

MIN_CONTENT_CHARS = 50
COMPRESSION_FLOOR = 2.4
LOGPROB_FLOOR = -1.0
PROBABILITY_FLOOR = 0.4
DUPLICATE_RATIO_LOW = 0.5
LOW_CONFIDENCE_RATIO_LOW = 0.3

_NO_CONTENT = re.compile(r"^[\s\W_]+$", re.UNICODE)
_NORMALIZE = re.compile(r"[\s\W_]+", re.UNICODE)
_REPEAT_UNIT = re.compile(r"(.{2,12}?)\1{2,}")
_MEANINGLESS = re.compile(r"^[嗯啊哦呃呀哈啦吧呢嘛]{1,4}$", re.UNICODE)


@dataclass
class RawSegment:
    """一次模型分段的原始结果（含质量相关概率字段）。"""

    index: int
    start: float
    end: float
    text: str
    probability: float = 0.0
    avg_logprob: float = 0.0
    no_speech_prob: float = 0.0
    compression_ratio: float = 0.0


def empty_stats() -> dict:
    return {
        "total_segments": 0,
        "kept_segments": 0,
        "empty_dropped": 0,
        "duplicate_dropped": 0,
        "low_confidence": 0,
        "total_chars": 0,
        "dropped_chars": 0,
        "kept_chars": 0,
    }


def merge_stats(base: dict, batch: dict) -> dict:
    merged = empty_stats()
    base = base or {}
    batch = batch or {}
    # 统计计数之外，来源记录还可能在 stats 中保存重试元数据（尝试号、失败历史等）；
    # 转写批次合并时只累加已知计数，其余键原样透传，避免重试信息被第一批转写抹掉。
    for key, value in base.items():
        if key not in merged:
            merged[key] = value
    for key in merged:
        if key in empty_stats():
            merged[key] = int(base.get(key) or 0) + int(batch.get(key) or 0)
    return merged


def _normalize(text: str) -> str:
    return _NORMALIZE.sub("", text)


def _is_empty(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if _NO_CONTENT.match(stripped):
        return True
    return bool(_MEANINGLESS.match(stripped))


def _has_internal_repeat(text: str) -> bool:
    normalized = _normalize(text)
    return bool(normalized) and bool(_REPEAT_UNIT.search(normalized))


def _is_near_duplicate(prev_norm: str, norm: str) -> bool:
    if not prev_norm or not norm:
        return False
    if prev_norm == norm:
        return True
    short, long_ = sorted((prev_norm, norm), key=len)
    return len(short) >= 6 and len(short) / len(long_) >= 0.7 and short in long_


def process_batch(raw_segments, prev_norm: str = "") -> tuple[list[dict], dict, str]:
    """过滤一批原始分段，返回 (保留段列表, 本批统计, 最后的归一化文本)。

    保留段形如 {text, start_sec, end_sec, confidence, low_confidence, ...}，
    可以直接交给 video_fetch_commit_batch 落库。
    """
    stats = empty_stats()
    kept: list[dict] = []
    prev = prev_norm or ""

    for seg in raw_segments or []:
        text = str(getattr(seg, "text", "") or "").strip()
        chars = len(text)
        stats["total_segments"] += 1
        stats["total_chars"] += chars

        if _is_empty(text):
            stats["empty_dropped"] += 1
            stats["dropped_chars"] += chars
            continue

        norm = _normalize(text)
        compression = float(getattr(seg, "compression_ratio", 0.0) or 0.0)
        if compression and compression > COMPRESSION_FLOOR:
            stats["duplicate_dropped"] += 1
            stats["dropped_chars"] += chars
            continue
        if _has_internal_repeat(text):
            stats["duplicate_dropped"] += 1
            stats["dropped_chars"] += chars
            continue
        if _is_near_duplicate(prev, norm):
            stats["duplicate_dropped"] += 1
            stats["dropped_chars"] += chars
            continue

        probability = float(getattr(seg, "probability", 0.0) or 0.0)
        avg_logprob = float(getattr(seg, "avg_logprob", 0.0) or 0.0)
        low = bool(
            (avg_logprob and avg_logprob < LOGPROB_FLOOR)
            or (probability and probability < PROBABILITY_FLOOR)
        )
        if low:
            stats["low_confidence"] += 1
        start = float(getattr(seg, "start", 0.0) or 0.0)
        end = float(getattr(seg, "end", 0.0) or 0.0)
        if end < start:
            end = start
        kept.append({
            "text": text,
            "start_sec": round(start, 3),
            "end_sec": round(end, 3),
            "confidence": round(probability, 4),
            "low_confidence": low,
            "avg_logprob": round(avg_logprob, 4),
            "compression_ratio": round(compression, 2),
        })
        stats["kept_segments"] += 1
        stats["kept_chars"] += chars
        prev = norm

    return kept, stats, prev


def finalize_report(stats: dict) -> dict:
    """按累计统计给出最终质量结论与可读 warnings。"""
    stats = stats or {}
    total_segments = int(stats.get("total_segments") or 0)
    total_chars = int(stats.get("total_chars") or 0)
    dropped_chars = int(stats.get("dropped_chars") or 0)
    kept_chars = int(stats.get("kept_chars") or 0)
    low_conf = int(stats.get("low_confidence") or 0)
    duplicate_ratio = (dropped_chars / total_chars) if total_chars else 0.0
    low_conf_ratio = (low_conf / max(1, total_segments)) if total_segments else 0.0

    verdict = VERDICT_OK
    warnings: list[str] = []
    if kept_chars < MIN_CONTENT_CHARS:
        verdict = VERDICT_FAILED
        warnings.append(
            f"有效文本仅 {kept_chars} 字，低于 {MIN_CONTENT_CHARS} 字下限，判定内容不足"
        )
    elif duplicate_ratio > DUPLICATE_RATIO_LOW:
        verdict = VERDICT_LOW
        warnings.append(
            f"重复/被过滤内容占 {duplicate_ratio:.0%}，超过 {DUPLICATE_RATIO_LOW:.0%}，转写质量可疑"
        )
    elif low_conf_ratio > LOW_CONFIDENCE_RATIO_LOW:
        verdict = VERDICT_LOW
        warnings.append(
            f"低置信度段占 {low_conf_ratio:.0%}，超过 {LOW_CONFIDENCE_RATIO_LOW:.0%}"
        )

    if int(stats.get("empty_dropped") or 0):
        warnings.append(f"过滤空段/语气词 {int(stats['empty_dropped'])} 段")
    if int(stats.get("duplicate_dropped") or 0):
        warnings.append(f"过滤重复/幻听段 {int(stats['duplicate_dropped'])} 段")

    return {
        "verdict": verdict,
        "warnings": warnings,
        "duplicate_ratio": round(duplicate_ratio, 3),
        "low_confidence_ratio": round(low_conf_ratio, 3),
        "kept_segments": int(stats.get("kept_segments") or 0),
        "kept_chars": kept_chars,
        "low_confidence": low_conf,
    }
