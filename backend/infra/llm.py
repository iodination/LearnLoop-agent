"""模型网关：云端调用的统一出口。

集中承担四件事，避免散落在各业务模块：
  1. 超时与重试
  2. token 记账（供预算控制，需求 NFR-C1）
  3. 服务商可切换（只改 base_url 与 model，需求 7.3 节）
  4. 密钥只在此处使用，不外泄到调用方

D3 只实现对话；向量化与多模态在用到时补充。
"""

import logging

from config import secrets
from config.settings import load_settings
from core import net_guard

log = logging.getLogger(__name__)

# 官方演示示例（deepseek-flash）通过思考模式调用：high + thinking enabled。
# 其他自定义兼容模型不自动附加这些参数，避免破坏第三方网关。
_THINKING_MODELS = frozenset({"deepseek-flash"})
_THINKING_REASONING_EFFORT = "high"


class LLMNotConfigured(RuntimeError):
    pass


class LLMGateway:
    def __init__(self) -> None:
        self._client = None
        self.reload()

    def reload(self) -> None:
        s = load_settings()["model"]
        self.base_url = s["llm_base_url"]
        self.model = s["llm_model"]
        self.api_key = secrets.llm_api_key()
        self._client = None

    @property
    def available(self) -> bool:
        return bool(self.api_key and self.model and self.base_url)

    def _ensure(self):
        if not self.available:
            raise LLMNotConfigured(
                "模型服务未配置：请在 backend/.env 中设置 DEEPSEEK_API_KEY（或 MKAP_LLM_API_KEY），"
                "并在设置中确认 llm_base_url 与 llm_model"
            )
        # SEC-02：每次真正发请求前再校验一次（防止绕过设置接口直接改 settings.json）。
        problem = net_guard.provider_base_url_problem(self.base_url)
        if problem:
            raise LLMNotConfigured(f"模型服务地址不被允许：{problem}")
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI(
                base_url=self.base_url,
                api_key=self.api_key,
                timeout=60.0,
                max_retries=0,      # 重试策略由调用方掌握，避免双重重试
            )
        return self._client

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float = 0.2,
        max_tokens: int = 2000,
        model: str | None = None,
        reasoning_effort: str | None = None,
        response_format: dict | None = None,
    ) -> dict:
        """一次对话调用。返回 message 对象与 token 用量。

        `model` 用于**临时换模型**：多模态识别要一个支持图像的模型，
        与正文提炼用的对话模型往往不是同一个（settings 里分别配置）。
        不带这个参数，多模态配置就是形同虚设——请求仍打到默认对话模型上。
        """
        client = self._ensure()
        effective_model = model or self.model
        kwargs = {
            "model": effective_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if str(effective_model or "").strip().lower() in _THINKING_MODELS:
            # 对齐官方演示：reasoning_effort="high"；
            # SDK 的 extra_body 会把 thinking 合并为请求体顶层字段。
            # 调用方可按需降低思考强度；不传时保持官方示例的 high。
            effort = str(reasoning_effort or _THINKING_REASONING_EFFORT).strip().lower()
            kwargs["reasoning_effort"] = effort or _THINKING_REASONING_EFFORT
            kwargs["extra_body"] = {"thinking": {"type": "enabled"}}
        if response_format is not None:
            # 例如 {"type": "json_object"}；仍由调用方对返回 JSON 做严格 Schema 校验。
            kwargs["response_format"] = response_format

        resp = client.chat.completions.create(**kwargs)
        usage = getattr(resp, "usage", None)
        prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
        completion_tokens = getattr(usage, "completion_tokens", 0) or 0
        details = getattr(usage, "completion_tokens_details", None)
        reasoning_tokens = getattr(details, "reasoning_tokens", 0) or 0
        return {
            "message": resp.choices[0].message,
            "finish_reason": getattr(resp.choices[0], "finish_reason", None),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "reasoning_tokens": reasoning_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        }


_gateway: LLMGateway | None = None


def gateway() -> LLMGateway:
    global _gateway
    if _gateway is None:
        _gateway = LLMGateway()
    return _gateway
