"""设置扩展点契约（E3）：插件把自己的配置项**声明**出来，
由平台合并成一份白名单，交给设置页渲染与校验。

关键约束（写进公约，违反即拒绝加载）：

  1. 设置键必须形如 `<group>.<field>`，`group` 由插件声明且全局唯一；
     **不得占用保留组**（server / ui / plugins / model / budget / log / storage / search）。
  2. 插件只能声明自己的字段，不能读取或修改别人的字段。
  3. 密钥不走这里——密钥只在 `.env`，设置接口只回传"是否已配置"。
  4. 写入前必须校验：字段级（类型/范围/枚举）+ 插件级 validate 钩子 + 连通性 check 钩子。

插件里的写法：

    from core.contracts.plugin_settings import SettingsContribution, SettingsGroup

    SETTINGS = SettingsContribution(
        group=SettingsGroup(key="sample", label="示例插件", order=90),
        defaults={"echo_text": "你好"},
        fields={
            "sample.echo_text": {"type": str, "min_len": 1, "label": "回显文本"},
        },
        check=my_connectivity_fn,
    )
"""

from dataclasses import dataclass, field
from typing import Any, Callable

# 平台保留组：插件不得占用（否则设置页分组会撞车）
RESERVED_GROUPS = ("server", "ui", "plugins", "model", "budget", "log", "storage", "search")


@dataclass
class SettingsGroup:
    """设置页上的一个分组。前端按 order 升序渲染，不硬编码任何分组名。"""

    key: str
    label: str
    note: str = ""
    order: int = 100
    owner: str = ""      # 由加载器回填插件 id，便于"这组设置属于谁"

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "note": self.note,
            "order": self.order,
            "owner": self.owner,
        }


@dataclass
class SettingsContribution:
    """一个插件对设置页的贡献。

    fields 的每条规则沿用平台既有语法：
        {"type": str|int|float|bool, "label": str, "choices": [...] | callable,
         "empty_choice_label": str,
         "min": num, "max": num, "min_len": int, "pattern": regex,
         "path": "dir"|"file", "allow_empty": bool, "create": bool}

    validate(patch, merged) -> list[{"key","message"}]：跨字段一致性校验。
    check() -> list[{"name","ok","detail"}]：连通性/可用性的**真实**校验。
    on_change(changed) -> list[str]：配置变更后需要重建的运行时状态，返回给人读的提示。
    """

    group: SettingsGroup
    fields: dict = field(default_factory=dict)
    defaults: dict = field(default_factory=dict)
    validate: Callable | None = None
    check: Callable | None = None
    on_change: Callable | None = None
    owner: str = ""
