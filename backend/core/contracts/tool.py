"""工具契约（E1）与工具结果。

需求 7.4 节：每个可被 Agent 调度的工具必须满足统一契约，缺项不得注册。
契约完整性校验放在注册时而不是调用时——**让错误的工具根本进不来**，
比在运行时反复判空可靠得多。

插件里的写法：

    from core.contracts.tool import Tool, ToolResult, ToolSpec

    class EchoTool(Tool):
        spec = ToolSpec(
            name="sample_echo",
            description="把输入原样返回，用于验证工具通路",
            schema={"type": "object", "properties": {"text": {"type": "string"}}},
            error_codes=["SAMPLE_EMPTY"],
        )
        def run(self, ctx, **kwargs):
            ...
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

# 工具名规则：小写字母开头的蛇形，全局唯一（跨插件）
TOOL_NAME_PATTERN_MIN = 3
TOOL_NAME_PATTERN_MAX = 64
MAX_TIMEOUT_MS = 10 * 60 * 1000      # 单个工具最长 10 分钟，防止插件写死一小时


@dataclass
class ToolResult:
    """工具输出。成功与失败可区分，且失败带错误码供 Agent 决策。

    summary 是给事件流与轨迹用的一句话摘要。没有它的时候，前端工具卡片
    只能显示 JSON 截断串——切在半句、关键信息往往正好被截掉。
    """

    ok: bool
    data: Any = None
    error_code: str = ""
    error: str = ""
    summary: str = ""

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "data": self.data,
            "error_code": self.error_code,
            "error": self.error,
            "summary": self.summary,
        }

    def brief(self, limit: int = 300) -> str:
        """给事件流与轨迹用的短摘要。"""
        import json

        if self.summary:
            return self.summary[:limit]
        if self.ok:
            text = json.dumps(self.data, ensure_ascii=False) if self.data is not None else "ok"
        else:
            text = f"{self.error_code}: {self.error}"
        return text[:limit]

    @classmethod
    def success(cls, data=None, summary: str = "") -> "ToolResult":
        return cls(ok=True, data=data, summary=summary)

    @classmethod
    def failure(cls, error_code: str, error: str, summary: str = "") -> "ToolResult":
        return cls(ok=False, error_code=error_code, error=error, summary=summary)


@dataclass
class ToolSpec:
    """工具契约。所有字段缺一不可（error_codes 至少要有兜底码）。"""

    name: str
    description: str          # 面向模型书写：说明"什么情况下该用"
    schema: dict              # 入参 JSON Schema
    timeout_ms: int = 60000
    max_retry: int = 0
    error_codes: list = field(default_factory=list)
    idempotent: bool = True   # 重复执行是否安全

    def validate(self) -> list[str]:
        problems: list[str] = []

        name = self.name or ""
        if not name:
            problems.append("name 不得为空")
        elif not name.replace("_", "").isalnum() or not name[0].islower():
            problems.append("name 必须是下划线风格的小写标识（如 sample_echo）")
        elif not (TOOL_NAME_PATTERN_MIN <= len(name) <= TOOL_NAME_PATTERN_MAX):
            problems.append(f"name 长度必须在 {TOOL_NAME_PATTERN_MIN}~{TOOL_NAME_PATTERN_MAX} 之间")

        if not self.description:
            problems.append("description 不得为空（模型靠它判断何时调用）")
        if not isinstance(self.schema, dict):
            problems.append("schema 必须是 JSON Schema 对象")
        if self.timeout_ms is None or self.timeout_ms <= 0:
            problems.append("timeout_ms 必填且必须为正（不允许无限等待）")
        elif self.timeout_ms > MAX_TIMEOUT_MS:
            problems.append(f"timeout_ms 不得超过 {MAX_TIMEOUT_MS}（10 分钟）")
        if self.max_retry is None or self.max_retry < 0:
            problems.append("max_retry 不得为负")
        if not self.error_codes:
            problems.append("error_codes 不得为空（至少要有兜底码）")
        return problems


class Tool(ABC):
    """工具基类。子类只需声明 spec 并在 run 中实现行为。"""

    spec: ToolSpec

    @abstractmethod
    def run(self, ctx, **kwargs) -> ToolResult:
        """执行。ctx 由编排层注入，不通过 schema 暴露给模型。"""
