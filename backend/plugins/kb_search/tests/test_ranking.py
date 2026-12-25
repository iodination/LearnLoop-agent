"""kb.search 纯逻辑单测：点积打分、阈值过滤、排序与条数上限。"""

import base64
import struct
import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from plugins.kb_search.service.search import (  # noqa: E402
    _decode_vectors,
    cosine_scores,
    lexical_scores,
    normalize_lexical_query,
    rank_hits,
    rank_hybrid,
)


def test_cosine_scores_skip_dimension_mismatch():
    entries = [
        {"item_id": "a", "vector": (1.0, 0.0)},
        {"item_id": "b", "vector": (0.0, 1.0)},
        {"item_id": "c", "vector": (1.0,)},
    ]
    scored = cosine_scores([0.6, 0.8], entries)
    scores = {entry["item_id"]: score for entry, score in scored}
    assert set(scores) == {"a", "b"}
    assert scores["a"] == pytest.approx(0.6)
    assert scores["b"] == pytest.approx(0.8)


def test_rank_hits_filters_by_min_score():
    scored = [
        ({"item_id": "a"}, 0.45),
        ({"item_id": "b"}, 0.44),
        ({"item_id": "c"}, 0.9),
    ]
    ranked = rank_hits(scored, 5, 0.45)
    assert [entry["item_id"] for entry, _ in ranked] == ["c", "a"]


def test_rank_hits_desc_and_top_k():
    scored = [
        ({"item_id": "a"}, 0.5),
        ({"item_id": "b"}, 0.9),
        ({"item_id": "c"}, 0.7),
    ]
    ranked = rank_hits(scored, 2, 0.0)
    assert [entry["item_id"] for entry, _ in ranked] == ["b", "c"]


def test_rank_hits_zero_top_k():
    scored = [({"item_id": "a"}, 0.9)]
    assert rank_hits(scored, 0, 0.0) == []


def test_decode_vectors_skips_invalid_dim():
    blob = base64.b64encode(struct.pack("<2f", 0.5, 0.5)).decode("ascii")
    items = [
        {
            "item_id": "a", "text": "t", "provenance": "m#page=1",
            "source_ref": "m", "source_type": "document",
            "vector_b64": blob, "dim": 2,
        },
        {
            "item_id": "b", "text": "t", "provenance": "m#page=2",
            "source_ref": "m", "source_type": "document",
            "vector_b64": blob, "dim": 3,
        },
    ]
    entries = _decode_vectors(items)
    assert len(entries) == 1
    assert entries[0]["item_id"] == "a"
    assert entries[0]["vector"] == pytest.approx((0.5, 0.5))


def test_question_fillers_removed_but_domain_terms_kept():
    assert normalize_lexical_query("五值法取哪五个值") == "五值法"
    assert normalize_lexical_query("判定表由哪些部分构成") == "判定表"
    assert normalize_lexical_query("什么是等价类？") == "等价类"


def _entry(item_id, text, vector=None):
    return {
        "item_id": item_id, "text": text, "provenance": f"m#{item_id}",
        "source_ref": "m", "source_type": "document", "vector": vector,
    }


def test_lexical_channel_rescues_domain_term_missed_by_dense():
    entries = [
        _entry("p9", "五值法：取最小值、最大值、典型值、边界值、异常值五个值。"),
        _entry("p10", "判定表由条件桩、动作桩、条件项、动作项构成。"),
        _entry("noise", "软件质量保证与软件测试课程介绍，包含等价类和边界值分析。"),
    ]
    lex = lexical_scores("五值法取哪五个值", entries)
    assert lex[0] > 0.6 and lex[0] >= 2 * max(lex[1], lex[2])
    # 稠密排序把 p9 压到阈值以下（0.1），词法通道仍把它召回并排到最前。
    scored = [(entries[0], 0.1), (entries[1], 0.9), (entries[2], 0.8)]
    ranked = rank_hybrid(scored, entries, "五值法取哪五个值", 10, 0.45)
    assert ranked[0][0]["item_id"] == "p9"
    assert ranked[0][1] >= 0.45
    assert [s for _, s in ranked] == sorted([s for _, s in ranked], reverse=True)


def test_hybrid_no_forced_hit_and_dense_only_semantic_still_works():
    entries = [_entry("p9", "五值法取最小值等五个值"), _entry("other", "完全无关的内容")]
    assert lexical_scores("火星", entries) == [0.0, 0.0]
    assert rank_hybrid([(entries[0], 0.2), (entries[1], 0.1)], entries, "火星", 10, 0.45) == []
    # 没有字面重叠时，达到余弦门槛的语义命中不被丢弃。
    ranked = rank_hybrid([(entries[1], 0.66)], entries, "火星", 10, 0.45)
    assert [(e["item_id"], s) for e, s in ranked] == [("other", 0.66)]
    top1 = rank_hybrid(
        [(e, 0.8 if e["item_id"] == "p9" else 0.9) for e in entries],
        entries, "五值法", 1, 0.45,
    )
    assert len(top1) == 1
