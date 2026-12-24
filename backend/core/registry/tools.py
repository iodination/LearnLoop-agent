"""工具注册表（E1 落地）。

与早期演示版本的差别只有一处、但很关键：**注册权从"中心文件"下放到"插件清单"**。
`tools/__init__.py` 里那份硬编码的工具列表被删掉了，现在谁注册什么由 manifest 决定。

冲突策略：工具名全局唯一，重名即拒绝后来者（不静默覆盖）。
覆盖必须显式——用 manifest 的 `overrides` 声明要替换哪个插件。
"""

import logging

from core.contracts.tool import Tool, ToolResult

log = logging.getLogger(__name__)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self._owners: dict[str, str] = {}

    def register(self, tool: Tool, *, owner: str = "") -> None:
        problems = tool.spec.validate()
        if problems:
            raise ValueError(
                f"工具 {tool.spec.name!r} 契约不完整，拒绝注册：{'; '.join(problems)}"
            )
        if tool.spec.name in self._tools:
            raise ValueError(
                f"工具名重复：{tool.spec.name}（已被 {self._owners[tool.spec.name]} 注册）"
            )
        self._tools[tool.spec.name] = tool
        self._owners[tool.spec.name] = owner or "(platform)"

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def all(self) -> list[Tool]:
        return [self._tools[n] for n in self.names()]

    def owner_of(self, name: str) -> str:
        return self._owners.get(name, "")

    def schemas(self) -> list[dict]:
        """转为模型可直接消费的工具声明（OpenAI function calling 形状）。"""
        return [
            {
                "type": "function",
                "function": {
                    "name": t.spec.name,
                    "description": t.spec.description,
                    "parameters": t.spec.schema,
                },
            }
            for t in self.all()
        ]

    def describe(self) -> str:
        """给决策提示用的纯文本清单。"""
        return "\n".join(f"- {t.spec.name}: {t.spec.description}" for t in self.all())

    def catalog(self) -> list[dict]:
        """工具清单快照（诊断接口与 /api/meta 用）。"""
        return [
            {
                "name": t.spec.name,
                "description": t.spec.description,
                "timeout_ms": t.spec.timeout_ms,
                "max_retry": t.spec.max_retry,
                "idempotent": t.spec.idempotent,
                "owner": self._owners.get(t.spec.name, ""),
            }
            for t in self.all()
        ]

    def reset(self) -> None:
        self._tools.clear()
        self._owners.clear()


_REGISTRY = ToolRegistry()


def registry() -> ToolRegistry:
    return _REGISTRY


def reset() -> None:
    _REGISTRY.reset()


def resolve_tool(name: str) -> Tool | None:
    return _REGISTRY.get(name)


__all__ = ["ToolRegistry", "registry", "reset", "resolve_tool", "ToolResult"]
