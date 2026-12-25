"""官方 DeepSeek 接入回归：密钥兼容名、默认配置迁移、思考模型请求参数。

不访问真实网络；真实连通性由验证脚本/第三轮测试使用临时密钥单独取证。
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))


def test_official_deepseek_key_name_is_supported(monkeypatch, tmp_path):
    from config import secrets
    from config import settings as cfg

    monkeypatch.setenv("MKAP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-unit-official-env")
    monkeypatch.delenv("MKAP_LLM_API_KEY", raising=False)
    assert secrets.llm_api_key() == "sk-unit-official-env"
    assert secrets.configured()["llm_api_key"] is True
    # embedding 留空时复用同一个官方密钥；仍不把值回传前端。
    assert secrets.embedding_api_key() == "sk-unit-official-env"
    assert "sk-unit" not in str(secrets.configured())

    # 平台既有变量名优先，保持老部署兼容。
    monkeypatch.setenv("MKAP_LLM_API_KEY", "sk-unit-platform-env")
    assert secrets.llm_api_key() == "sk-unit-platform-env"

    # 新数据目录的默认模型配置与官方示例一致。
    values = cfg.load_settings()["model"]
    assert values["llm_base_url"] == "https://api.deepseek.com"
    assert values["llm_model"] == "deepseek-flash"


def test_legacy_official_model_settings_are_migrated_but_custom_gateway_preserved():
    from config import settings as cfg

    for base, model in (
        ("https://api.deepseek.com/v1", "deepseek-chat"),
        ("https://api.deepseek.com/v1/", "deepseek-v4.1-flash"),
        ("https://api.deepseek.com", "deepseek-chat"),
    ):
        migrated = cfg._migrate_legacy_model({
            "model": {"llm_base_url": base, "llm_model": model}
        })
        assert migrated["model"]["llm_base_url"] == "https://api.deepseek.com"
        assert migrated["model"]["llm_model"] == "deepseek-flash"

    custom = cfg._migrate_legacy_model({
        "model": {"llm_base_url": "https://gateway.example.com/v1", "llm_model": "deepseek-chat"}
    })
    assert custom["model"]["llm_base_url"] == "https://gateway.example.com/v1"
    assert custom["model"]["llm_model"] == "deepseek-chat"


def _fake_openai_response(content="通了", tool_calls=None, finish_reason="stop",
                          reasoning_tokens=12, total_tokens=50):
    message = SimpleNamespace(
        content=content, tool_calls=tool_calls, reasoning_content="思考过程"
    )
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish_reason)],
        usage=SimpleNamespace(
            prompt_tokens=30, completion_tokens=20, total_tokens=total_tokens,
            completion_tokens_details=SimpleNamespace(reasoning_tokens=reasoning_tokens),
        ),
    )


def test_gateway_sends_official_thinking_parameters_for_deepseek_flash(app, monkeypatch):
    from infra.llm import LLMGateway

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-unit-official")
    monkeypatch.delenv("MKAP_LLM_API_KEY", raising=False)
    gw = LLMGateway()
    assert gw.base_url == "https://api.deepseek.com"
    assert gw.model == "deepseek-flash" and gw.api_key == "sk-unit-official"
    captured = {}

    class FakeCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return _fake_openai_response()

    gw._client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    result = gw.chat([{"role": "user", "content": "只回复两个字：通了"}], max_tokens=512)
    # 与官方演示逐项对齐：无 /v1 的 base_url 由 SDK 拼 /chat/completions；
    # 模型 deepseek-flash；reasoning_effort=high；extra_body.thinking.type=enabled。
    assert captured["model"] == "deepseek-flash"
    assert captured["reasoning_effort"] == "high"
    assert captured["extra_body"] == {"thinking": {"type": "enabled"}}
    assert captured["max_tokens"] == 512
    assert captured["messages"][0]["role"] == "user"
    assert result["message"].content == "通了"
    assert result["finish_reason"] == "stop"
    assert result["reasoning_tokens"] == 12
    assert "reasoning_content" not in result  # 不把内部思考文本当最终答案回传


def test_gateway_keeps_custom_model_wire_format_unchanged(app, monkeypatch):
    from infra.llm import LLMGateway

    monkeypatch.setenv("MKAP_LLM_API_KEY", "sk-unit-custom")
    gw = LLMGateway()
    gw.model = "my-custom-chat"
    captured = {}

    class FakeCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return _fake_openai_response(content="自定义模型回复")

    gw._client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    gw.chat([{"role": "user", "content": "hi"}])
    assert captured["model"] == "my-custom-chat"
    assert "reasoning_effort" not in captured and "extra_body" not in captured


def test_gateway_forwards_tools_with_official_thinking_model(app, monkeypatch):
    from infra.llm import LLMGateway

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-unit-official")
    monkeypatch.delenv("MKAP_LLM_API_KEY", raising=False)
    gw = LLMGateway()
    captured = {}
    tool_call = SimpleNamespace(function=SimpleNamespace(name="get_weather", arguments='{"city":"Paris"}'))

    class FakeCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return _fake_openai_response(content=None, tool_calls=[tool_call])

    gw._client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    tools = [{"type": "function", "function": {"name": "get_weather", "parameters": {}}}]
    result = gw.chat([{"role": "user", "content": "Paris weather?"}], tools=tools)
    assert captured["tools"] == tools and captured["tool_choice"] == "auto"
    assert captured["reasoning_effort"] == "high"
    assert captured["extra_body"] == {"thinking": {"type": "enabled"}}
    assert result["message"].tool_calls[0].function.name == "get_weather"


def test_gateway_allows_per_call_reasoning_and_json_response_format(app, monkeypatch):
    from infra.llm import LLMGateway

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-unit-official")
    monkeypatch.delenv("MKAP_LLM_API_KEY", raising=False)
    gw = LLMGateway()
    captured = {}

    class FakeCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return _fake_openai_response(content='{"ok": true}')

    gw._client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    gw.chat(
        [{"role": "user", "content": "return json"}],
        max_tokens=4096,
        reasoning_effort="medium",
        response_format={"type": "json_object"},
    )
    assert captured["reasoning_effort"] == "medium"
    assert captured["extra_body"] == {"thinking": {"type": "enabled"}}
    assert captured["response_format"] == {"type": "json_object"}
    assert captured["max_tokens"] == 4096
