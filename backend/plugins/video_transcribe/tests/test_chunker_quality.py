"""video.transcribe 纯逻辑单测：时间戳分块与质量校验。"""

import math
import re
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[3]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from plugins.video_transcribe.service import chunker, quality  # noqa: E402

_PROV = re.compile(r"^vid-1#t=\d+(?:\.\d+)?-\d+(?:\.\d+)?$")


def _segs():
    return [
        {"text": "第一段内容比较短。", "start_sec": 0.2, "end_sec": 1.1},
        {"text": "第二段内容也不长。", "start_sec": 1.1, "end_sec": 2.4},
        {"text": "第三段继续补充一些细节。", "start_sec": 2.4, "end_sec": 3.9},
    ]


def test_chunks_merge_and_provenance_format():
    chunks = chunker.build_chunks("vid-1", _segs(), target=40, max_chars=60)
    assert chunks
    provs = [c["provenance"] for c in chunks]
    assert all(_PROV.match(p) for p in provs)
    assert len(set(provs)) == len(provs)
    assert [c["seq"] for c in chunks] == list(range(1, len(chunks) + 1))
    joined = "\n".join(c["text"] for c in chunks)
    assert all(s["text"] in joined for s in _segs())
    assert all(len(c["text"]) <= 60 for c in chunks)
    assert chunks[0]["start_sec"] <= chunks[-1]["end_sec"]


def test_tiny_segments_with_same_integer_seconds_get_unique_provenance():
    segs = [
        {"text": "短句一", "start_sec": 1.0, "end_sec": 1.1},
        {"text": "短句二", "start_sec": 1.0, "end_sec": 1.2},
        {"text": "短句三", "start_sec": 1.0, "end_sec": 1.3},
    ]
    chunks = chunker.build_chunks("vid-1", segs, target=1, max_chars=2)
    assert len(chunks) >= 3
    provs = [c["provenance"] for c in chunks]
    assert len(set(provs)) == len(provs)
    for c in chunks:
        s = int(c["provenance"].split("#t=")[1].split("-")[0])
        e = int(c["provenance"].split("#t=")[1].split("-")[1])
        assert e > s


def test_long_single_segment_is_split_and_each_chunk_bounded():
    long_text = "。".join(f"这是第{i}句用于测试超长分块的内容" for i in range(1, 21)) + "。"
    chunks = chunker.build_chunks(
        "vid-1", [{"text": long_text, "start_sec": 0.0, "end_sec": 200.0}],
        target=80, max_chars=100,
    )
    assert len(chunks) > 1
    assert all(len(c["text"]) <= 100 for c in chunks)
    provs = [c["provenance"] for c in chunks]
    assert len(set(provs)) == len(provs)


def test_quality_ok_and_low_confidence_marked():
    raw = [
        quality.RawSegment(1, 0, 5, "苹果是一种常见的水果，富含维生素和膳食纤维。",
                           0.95, -0.2, 0.01, 1.1),
        quality.RawSegment(2, 5, 10, "香蕉是黄色的水果，热量较高但营养丰富。",
                           0.92, -0.3, 0.01, 1.2),
        quality.RawSegment(3, 10, 15, "量子力学研究微观粒子的运动规律。",
                           0.90, -0.25, 0.01, 1.15),
    ]
    kept, stats, _ = quality.process_batch(raw)
    report = quality.finalize_report(stats)
    assert report["verdict"] == quality.VERDICT_OK
    assert len(kept) == 3
    assert all(not k["low_confidence"] for k in kept)
    assert report["kept_chars"] >= 50

    low_raw = [
        quality.RawSegment(1, 0, 5, "这一段识别置信度比较低，需要高亮提示用户注意。",
                           0.2, -0.2, 0.01, 1.1),
        quality.RawSegment(2, 5, 10, "另一段同样置信度偏低，仍然保留原文而不是丢弃。",
                           0.2, -0.2, 0.01, 1.1),
        quality.RawSegment(3, 10, 15, "第三段也偏低，这样低置信度段占比会超过阈值。",
                           0.2, -0.2, 0.01, 1.1),
    ]
    kept_low, stats_low, _ = quality.process_batch(low_raw)
    report_low = quality.finalize_report(stats_low)
    assert report_low["verdict"] == quality.VERDICT_LOW
    assert all(k["low_confidence"] for k in kept_low)
    assert any("低置信度段占" in w for w in report_low["warnings"])


def test_quality_filters_empty_and_repeated_segments():
    raw = [
        quality.RawSegment(1, 0, 1, "。", 0.9, -0.1, 0.01, 1.0),
        quality.RawSegment(2, 1, 6, "苹果是一种常见的水果，富含维生素和膳食纤维。",
                           0.95, -0.2, 0.01, 1.1),
        quality.RawSegment(3, 6, 11, "苹果是一种常见的水果，富含维生素和膳食纤维。",
                           0.95, -0.2, 0.01, 1.1),
        quality.RawSegment(4, 11, 14, "谢谢大家谢谢大家谢谢大家", 0.95, -0.2, 0.01, 1.1),
    ]
    kept, stats, _ = quality.process_batch(raw)
    assert stats["empty_dropped"] >= 1
    assert stats["duplicate_dropped"] >= 2
    assert len(kept) == 1


def test_quality_failed_when_content_too_short():
    raw = [quality.RawSegment(1, 0, 2, "太短。", 0.9, -0.2, 0.01, 1.0)]
    kept, stats, _ = quality.process_batch(raw)
    report = quality.finalize_report(stats)
    assert len(kept) == 1
    assert report["verdict"] == quality.VERDICT_FAILED
    assert any("低于" in w for w in report["warnings"])


def test_merge_stats_and_ratios():
    base = quality.empty_stats()
    batch1 = quality.empty_stats()
    batch1.update({"total_segments": 2, "kept_segments": 2, "total_chars": 30,
                   "kept_chars": 30, "low_confidence": 1})
    batch2 = quality.empty_stats()
    batch2.update({"total_segments": 2, "kept_segments": 1, "total_chars": 30,
                   "kept_chars": 15, "dropped_chars": 15, "duplicate_dropped": 1,
                   "low_confidence": 1})
    merged = quality.merge_stats(quality.merge_stats(base, batch1), batch2)
    assert merged["total_segments"] == 4 and merged["kept_chars"] == 45
    report = quality.finalize_report(merged)
    assert report["verdict"] == quality.VERDICT_FAILED
    assert math.isclose(report["duplicate_ratio"], 0.25)


def test_merge_stats_preserves_retry_metadata():
    base = quality.empty_stats()
    base.update({"attempt": 2, "retry_count": 1, "failure_history": [{"attempt": 1}]})
    batch = quality.empty_stats()
    batch.update({"total_segments": 1, "kept_segments": 1})
    merged = quality.merge_stats(base, batch)
    assert merged["attempt"] == 2 and merged["retry_count"] == 1
    assert merged["failure_history"] == [{"attempt": 1}]
    assert merged["total_segments"] == 1
