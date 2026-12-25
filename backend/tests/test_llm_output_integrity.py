"""DEF-06 / DEF-08 回归：思考模型截断、非法 JSON、误判覆盖与悬空引用。"""

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))


@pytest.fixture(autouse=True)
def _loaded_plugin_app(app):
    """通过真实 loader 加载插件，避免测试再以 `plugins.*` 重复导入模型表。"""
    return app


def _plugin_service(tool_name, suffix):
    from core.registry import tools as tool_reg

    tool = tool_reg.resolve_tool(tool_name)
    assert tool is not None, f"工具 {tool_name} 未注册"
    package = sys.modules[tool.__class__.__module__].__package__
    return importlib.import_module(f"{package}.{suffix}")


def _response(content, finish_reason="stop", reasoning_tokens=0, total_tokens=100):
    return {
        "message": SimpleNamespace(content=content),
        "finish_reason": finish_reason,
        "reasoning_tokens": reasoning_tokens,
        "total_tokens": total_tokens,
        "prompt_tokens": 30,
        "completion_tokens": 70,
    }


# ---------------------------------------------------------------------------
# DEF-06：tutor.guide 输出完整性
# ---------------------------------------------------------------------------
def _guide_module():
    return _plugin_service("tutor_guide", "service.guide")


def test_guide_length_truncation_is_not_success_and_retries_with_double_budget(monkeypatch):
    guide = _guide_module()
    calls = []
    replies = iter([
        _response("这是被截断的半截指导：把儿童/老人也当成身份维", "length", 4090),
        _response("这是完整指导正文。", "stop", 120),
    ])

    def fake_chat(messages, **kwargs):
        calls.append(dict(kwargs))
        return next(replies)

    monkeypatch.setattr(guide, "llm_available", lambda: True)
    monkeypatch.setattr(guide, "llm_chat", fake_chat)
    content = guide._call_llm([{"role": "user", "content": "L2 指导"}])
    assert content == "这是完整指导正文。"
    assert "半截" not in content
    assert [call["max_tokens"] for call in calls] == [4096, 8192]


def test_guide_truncation_twice_raises_readable_error_never_returns_partial(monkeypatch):
    guide = _guide_module()
    calls = []

    def fake_chat(messages, **kwargs):
        calls.append(dict(kwargs))
        return _response("仍然不完整的半截内容", "length", int(kwargs["max_tokens"]) - 2)

    monkeypatch.setattr(guide, "llm_available", lambda: True)
    monkeypatch.setattr(guide, "llm_chat", fake_chat)
    with pytest.raises(guide.TutorGuideError) as exc:
        guide._call_llm([{"role": "user", "content": "L3 指导"}])
    assert exc.value.code == "TUTOR_GUIDE_LLM_FAILED"
    assert "截断" in exc.value.detail and "重试" in exc.value.detail
    assert "仍然不完整" not in exc.value.detail
    assert [call["max_tokens"] for call in calls] == [4096, 8192]


def test_guide_empty_content_retries_then_fails_clearly(monkeypatch):
    guide = _guide_module()
    calls = []
    replies = iter([
        _response("", "length", 4096),   # 推理耗尽，思考模型返回空正文
        _response("完整 L4 示范正文", "stop", 200),
    ])

    def fake_chat(messages, **kwargs):
        calls.append(dict(kwargs))
        return next(replies)

    monkeypatch.setattr(guide, "llm_available", lambda: True)
    monkeypatch.setattr(guide, "llm_chat", fake_chat)
    assert guide._call_llm([{"role": "user", "content": "x"}]) == "完整 L4 示范正文"
    assert [c["max_tokens"] for c in calls] == [4096, 8192]

    calls.clear()

    def always_empty(messages, **kwargs):
        calls.append(dict(kwargs))
        return _response("", "length", int(kwargs["max_tokens"]))

    monkeypatch.setattr(guide, "llm_chat", always_empty)
    with pytest.raises(guide.TutorGuideError) as exc:
        guide._call_llm([{"role": "user", "content": "x"}])
    assert exc.value.code == "TUTOR_GUIDE_LLM_FAILED"
    assert "空内容" in exc.value.detail and "4096→8192" in exc.value.detail
    assert len(calls) == 2


def test_guide_normal_stop_uses_initial_budget_without_retry(monkeypatch):
    guide = _guide_module()
    calls = []

    def fake_chat(messages, **kwargs):
        calls.append(dict(kwargs))
        return _response("正常完整的指导。", "stop")

    monkeypatch.setattr(guide, "llm_available", lambda: True)
    monkeypatch.setattr(guide, "llm_chat", fake_chat)
    assert guide._call_llm([{"role": "user", "content": "x"}]) == "正常完整的指导。"
    assert len(calls) == 1 and calls[0]["max_tokens"] == 4096


def test_guide_budgets_follow_user_settings_and_are_clamped(monkeypatch):
    guide = _guide_module()
    configured = {
        "model.generation_max_tokens": 2048,
        "model.generation_retry_max_tokens": 6144,
    }
    monkeypatch.setattr(
        guide, "get_setting", lambda name, default=None: configured.get(name, default)
    )
    calls = []
    replies = iter([
        _response("半截", "length", 2040),
        _response("用户自定义预算后的完整正文", "stop", 80),
    ])

    def fake_chat(messages, **kwargs):
        calls.append(dict(kwargs))
        return next(replies)

    monkeypatch.setattr(guide, "llm_available", lambda: True)
    monkeypatch.setattr(guide, "llm_chat", fake_chat)
    assert guide._call_llm([{"role": "user", "content": "x"}]) == "用户自定义预算后的完整正文"
    assert [c["max_tokens"] for c in calls] == [2048, 6144]

    # 手工改坏 settings.json 也不能突破平台安全范围或让重试预算小于初始预算。
    configured.update({
        "model.generation_max_tokens": 10,
        "model.generation_retry_max_tokens": 0,
    })
    assert guide._guide_token_budgets() == (256, 512)
    configured.update({
        "model.generation_max_tokens": 9000,
        "model.generation_retry_max_tokens": 3000,
    })
    assert guide._guide_token_budgets() == (9000, 9000)


# ---------------------------------------------------------------------------
# DEF-08：RAG 严格 Schema、sufficient 与正文引用一致性
# ---------------------------------------------------------------------------
def _hits(n=3):
    return [
        {
            "item_id": f"k{i}", "provenance": f"mat-1#page={i}",
            "source_ref": "mat-1", "source_type": "document",
            "score": 0.9, "text": f"资料片段{i}：景区门票规则。",
        }
        for i in range(1, n + 1)
    ]


def _prepare_qa(monkeypatch, replies):
    qa = _plugin_service("kb_ask", "service.qa")

    calls = []
    replies = iter(replies)

    monkeypatch.setattr(qa, "_search", lambda question: _hits(3))
    monkeypatch.setattr(qa, "llm_available", lambda: True)

    def fake_chat(messages, **kwargs):
        calls.append(dict(kwargs))
        return next(replies)

    monkeypatch.setattr(qa, "llm_chat", fake_chat)
    return qa, calls


def _payload(answer, citations, sufficient=True):
    return json.dumps(
        {"answer": answer, "citations": citations, "sufficient": sufficient},
        ensure_ascii=False,
    )


def test_qa_invalid_json_with_sufficient_false_never_leaks_raw_json_or_true(monkeypatch):
    # 未转义内部引号 -> 非法 JSON；原文里模型其实写了 sufficient:false。
    raw_invalid = '{"answer":"资料里写着"儿童免票"[1]，知识库暂无覆盖","citations":[1,2,3],"sufficient":false}'
    qa, calls = _prepare_qa(monkeypatch, [_response(raw_invalid), _response(raw_invalid)])
    result = qa.answer("量子纠缠能不能用来给公园门票定价？")
    assert result["covered"] is False and result["citations"] == []
    assert result["answer"] == qa.NO_COVERAGE_ANSWER
    assert '"sufficient"' not in result["answer"] and "儿童免票" not in result["answer"]
    assert result["reason"]
    # 失败后按更大预算重试一次，两次都要求 JSON 模式。
    assert [c["max_tokens"] for c in calls] == [4096, 8192]
    assert all(c["response_format"] == {"type": "json_object"} for c in calls)


def test_qa_valid_sufficient_false_is_no_coverage_even_with_citations(monkeypatch):
    content = _payload("知识库暂无覆盖：资料未涉及量子纠缠与门票定价[1][2][3]。", [1, 2, 3], False)
    qa, calls = _prepare_qa(monkeypatch, [_response(content)])
    result = qa.answer("量子纠缠能不能用来给公园门票定价？")
    assert result["covered"] is False and result["citations"] == []
    assert "量子纠缠" in result["answer"] and "[1]" not in result["answer"]
    assert len(calls) == 1  # 合法的 sufficient:false 是正常结论，不重试、不升级为覆盖。


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"answer": "苹果[1]。", "citations": [1]},  # 缺 sufficient
        {"answer": "苹果[1]。", "citations": [1], "sufficient": "true"},  # 非布尔
        {"answer": "", "citations": [1], "sufficient": True},
        {"answer": "苹果[1]。", "citations": ["1"], "sufficient": True},
        {"answer": '{"sufficient": false, "answer": "原始协议JSON"}', "citations": [1], "sufficient": True},
    ],
)
def test_qa_schema_violations_fail_closed(monkeypatch, bad_payload):
    content = json.dumps(bad_payload, ensure_ascii=False)
    qa, calls = _prepare_qa(
        monkeypatch, [_response(content), _response(content)]
    )
    result = qa.answer("苹果是什么？")
    assert result["covered"] is False and result["citations"] == []
    assert result["answer"] == qa.NO_COVERAGE_ANSWER
    assert len(calls) == 2


def test_qa_dangling_marker_with_only_three_hits_is_never_returned(monkeypatch):
    content = _payload("儿童免票[1][2][5]。", [1, 2, 5], True)
    qa, calls = _prepare_qa(monkeypatch, [_response(content), _response(content)])
    result = qa.answer("公园门票儿童怎么收费？")
    assert result["covered"] is False and result["citations"] == []
    assert "[5]" not in result["answer"]
    assert result["answer"] == qa.NO_COVERAGE_ANSWER
    assert len(calls) == 2 and "5" in result["reason"]


def test_qa_citations_are_authoritative_from_answer_marks(monkeypatch):
    # 模型 citations 漏报 [2]，同时多报未在正文出现的合法编号 3：最终以正文为准。
    content = _payload("规则A[1]。规则B[2]。", [1, 3], True)
    qa, calls = _prepare_qa(monkeypatch, [_response(content)])
    result = qa.answer("门票规则是什么？")
    assert result["covered"] is True
    assert [c["item_id"] for c in result["citations"]] == ["k1", "k2"]
    assert len(calls) == 1


def test_qa_true_without_any_body_mark_is_no_coverage(monkeypatch):
    content = _payload("苹果是一种水果。", [1], True)
    qa, calls = _prepare_qa(monkeypatch, [_response(content), _response(content)])
    result = qa.answer("苹果是什么？")
    assert result["covered"] is False and result["citations"] == []
    assert len(calls) == 2


def test_qa_truncated_json_retries_with_larger_budget_then_succeeds(monkeypatch):
    good = _payload("苹果是一种水果[1]。", [1], True)
    qa, calls = _prepare_qa(
        monkeypatch,
        [
            _response('{"answer":"苹果是一种水果[1]', "length", 4090),
            _response(good, "stop", 100),
        ],
    )
    result = qa.answer("苹果是什么？")
    assert result["covered"] is True
    assert [c["max_tokens"] for c in calls] == [4096, 8192]
    assert result["answer"] == "苹果是一种水果[1]。"
    assert [c["item_id"] for c in result["citations"]] == ["k1"]


def test_qa_truncated_twice_or_empty_is_conservative_no_coverage(monkeypatch):
    qa, calls = _prepare_qa(
        monkeypatch,
        [
            _response('{"answer":"半截', "length", 4090),
            _response("", "length", 8192),
        ],
    )
    result = qa.answer("苹果是什么？")
    assert result["covered"] is False and result["citations"] == []
    assert result["answer"] == qa.NO_COVERAGE_ANSWER
    assert "4096" in result["reason"] or "预算" in result["reason"]
    assert len(calls) == 2


def test_qa_invalid_json_once_then_valid_retry_succeeds_without_leaking_first(monkeypatch):
    good = _payload("苹果是水果[1]。", [1], True)
    qa, calls = _prepare_qa(
        monkeypatch,
        [_response('{"answer":"坏 JSON "引号" [1]","sufficient":true}'), _response(good)],
    )
    result = qa.answer("苹果是什么？")
    assert result["covered"] is True and result["answer"] == "苹果是水果[1]。"
    assert len(calls) == 2


def test_qa_budgets_follow_user_settings(monkeypatch):
    qa_module = _plugin_service("kb_ask", "service.qa")

    configured = {
        "model.generation_max_tokens": 1536,
        "model.generation_retry_max_tokens": 5120,
    }
    monkeypatch.setattr(
        qa_module, "get_setting", lambda name, default=None: configured.get(name, default)
    )
    good = _payload("苹果是水果[1]。", [1], True)
    qa, calls = _prepare_qa(
        monkeypatch,
        [_response('{"answer":"被截断', "length", 1500), _response(good, "stop", 80)],
    )
    result = qa.answer("苹果是什么？")
    assert result["covered"] is True
    assert [c["max_tokens"] for c in calls] == [1536, 5120]

    configured.update({"model.generation_max_tokens": 999999, "model.generation_retry_max_tokens": 1})
    assert qa._qa_token_budgets() == (32768, 32768)
