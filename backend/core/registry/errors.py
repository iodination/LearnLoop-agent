"""插件错误码登记（E6 落地）。

为什么要有这条硬规则：错误码是**跨模块的公共词汇**。两个插件都用 `NOT_FOUND`
表示不同含义时，前端与 Agent 的处置就会互相矛盾——而这类缺陷只在
"两个插件同时启用"时才出现，最难查。

所以插件错误码必须带前缀：`kb.search` 只能登记 `KB_SEARCH_*`。
"""

from core.errors import ErrorInfo, code_prefix, register_catalog


def register_plugin_errors(plugin_id: str, catalog: dict) -> None:
    if not isinstance(catalog, dict):
        raise ValueError("errors 扩展点必须返回 dict[str, ErrorInfo]")

    prefix = code_prefix(plugin_id)
    wrong: list[str] = []
    for code, info in catalog.items():
        if not isinstance(info, ErrorInfo):
            raise ValueError(f"错误码 {code} 的值必须是 core.errors.ErrorInfo")
        if not str(code).startswith(prefix):
            wrong.append(str(code))

    if wrong:
        raise ValueError(
            f"错误码必须带前缀 {prefix}，以下不合规：{', '.join(sorted(wrong))}"
        )

    register_catalog(catalog, source=plugin_id)


def prefix_for(plugin_id: str) -> str:
    return code_prefix(plugin_id)
