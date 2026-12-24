"""插件清单：**唯一**描述一个插件"提供什么"的数据结构。

manifest.py 里只写声明，不写逻辑。加载器读它，校验它，按它装配扩展点。
新增一个插件 = 新增一个目录 + 一份 manifest + 若干实现文件，
**不改平台任何文件**——这正是 NFR-M1 的落地判据。
"""

import re
from dataclasses import dataclass, field

from config import constants

# 扩展点白名单。键名即公约里的章节编号，新增扩展点属于平台变更（走 core 分支）。
EXTENSION_POINTS = (
    "errors",    # E6 错误码：模块级 dict[str, ErrorInfo]
    "models",    # E5 数据表：ORM 模型模块（必须在建表前导入）
    "tools",     # E1 工具：list[Tool]
    "settings",  # E3 设置：SettingsContribution
    "tasks",     # E4 任务类型：list[TaskType]
    "api",       # E2 接口：Blueprint 或 list[Blueprint]
    "health",    # E9 健康项：list[HealthItem]
)

# 仅前端使用的声明，后端只记录不加载
FRONTEND_FIELD = "frontend"


@dataclass
class PluginManifest:
    """插件清单。

    entries 的值是 "相对插件目录的模块路径:属性名"，例如 `"tools.py:TOOLS"`。
    加载器按此导入，不猜约定、不做魔法。
    """

    id: str
    version: str = "0.1.0"
    title: str = ""
    owner: str = ""
    description: str = ""
    domain: str = ""
    requires: tuple = field(default_factory=tuple)
    overrides: tuple = field(default_factory=tuple)
    entries: dict = field(default_factory=dict)
    order: int = 100
    # 插件组：同一 group 的插件共同构成一个功能单元，组内至多一个前端入口。
    # 未声明时视为独立组（group = 自身 id）。
    group: str = ""
    # 是否提供本组的前端功能界面（导航入口）。一组至多一个，由加载器校验。
    frontend_entry: bool = False

    # -- 校验 ---------------------------------------------------------------
    def validate(self) -> list[str]:
        problems: list[str] = []

        if not re.match(constants.PLUGIN_ID_PATTERN, self.id or ""):
            problems.append(
                "id 必须形如 team.module（小写、至少两段、每段 1-24 字符）"
            )
        elif self.id.split(".")[0] in constants.RESERVED_PLUGIN_IDS:
            problems.append(f"id 首段不得使用保留字 {constants.RESERVED_PLUGIN_IDS}")

        if not re.match(constants.SEMVER_PATTERN, self.version or ""):
            problems.append("version 必须是语义化版本，例如 1.0.0")

        if not self.entries:
            problems.append("entries 不得为空：至少声明一个扩展点")
        for name, target in self.entries.items():
            if name not in EXTENSION_POINTS:
                problems.append(
                    f"未知扩展点 {name!r}；可用：{', '.join(EXTENSION_POINTS)}"
                )
                continue
            if not isinstance(target, str) or ":" not in target:
                problems.append(f"扩展点 {name} 的值必须形如 'module.py:ATTR'")
            elif not target.split(":", 1)[0].endswith(".py"):
                problems.append(f"扩展点 {name} 的模块必须是 .py 文件")

        for dep in tuple(self.requires) + tuple(self.overrides):
            if not re.match(constants.PLUGIN_ID_PATTERN, dep or ""):
                problems.append(f"依赖项 {dep!r} 不是合法插件 id")
        if self.id in tuple(self.requires):
            problems.append("requires 不得包含自身（循环依赖）")
        if self.id in tuple(self.overrides):
            problems.append("overrides 不得包含自身")

        if self.order is None or not isinstance(self.order, int):
            problems.append("order 必须是整数")

        if self.group and not re.match(constants.SETTINGS_GROUP_PATTERN, self.group):
            problems.append("group 必须是单段小写标识符（如 course_chain）")

        if not isinstance(self.frontend_entry, bool):
            problems.append("frontend_entry 必须是布尔值 true/false")

        return problems

    # -- 便捷访问 -----------------------------------------------------------
    def entry(self, name: str) -> str:
        return self.entries.get(name, "")

    def has(self, name: str) -> bool:
        return name in self.entries

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "version": self.version,
            "title": self.title or self.id,
            "owner": self.owner,
            "description": self.description,
            "domain": self.domain,
            "group": self.group,
            "frontend_entry": self.frontend_entry,
            "requires": list(self.requires),
            "overrides": list(self.overrides),
            "entries": dict(self.entries),
            "order": self.order,
        }


def from_module(namespace: dict) -> PluginManifest:
    """从 manifest.py 的模块命名空间构造清单。

    约定：模块里必须有一个名为 `MANIFEST` 的 dict。
    用 dict 而不是构造对象，是为了让清单文件保持"纯声明"、可被脚本静态读取
    （scripts/check_boundaries.py 与 CI 都不需要真的 import 你的代码）。
    """
    raw = namespace.get("MANIFEST")
    if not isinstance(raw, dict):
        raise ValueError("manifest.py 必须定义 MANIFEST = {...} 字典")

    known = {
        "id", "version", "title", "owner", "description", "domain",
        "requires", "overrides", "entries", "order",
        "group", "frontend_entry", FRONTEND_FIELD,
    }
    unknown = set(raw) - known
    if unknown:
        # 拼错键名（例如写了 "tool" 而不是 "tools"）会静默失效，必须当场报出来
        raise ValueError(f"manifest.py 含未知键：{', '.join(sorted(unknown))}")

    return PluginManifest(
        id=str(raw.get("id", "")),
        version=str(raw.get("version", "0.1.0")),
        title=str(raw.get("title", "")),
        owner=str(raw.get("owner", "")),
        description=str(raw.get("description", "")),
        domain=str(raw.get("domain", "")),
        requires=tuple(raw.get("requires") or ()),
        overrides=tuple(raw.get("overrides") or ()),
        entries=dict(raw.get("entries") or {}),
        order=int(raw.get("order", 100) or 100),
        group=str(raw.get("group", "") or ""),
        frontend_entry=raw.get("frontend_entry", False),
    )
    if unknown:
        # 拼错键名（例如写了 "tool" 而不是 "tools"）会静默失效，必须报出来
        built.entries.setdefault("__unknown__", ",".join(sorted(unknown)))
    return built
