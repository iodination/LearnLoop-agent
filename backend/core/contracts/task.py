"""任务类型扩展点契约（E4）。

平台只认识"任务"这一抽象：排队、执行、轨迹、SSE 都是平台能力。
**任务类型由插件注册**——插件说"我有这种任务、它的参数长什么样、
它的决策源怎么构造"，平台负责调度。

插件里的写法：

    from core.contracts.task import TaskType

    TASKS = [
        TaskType(
            code="sample_run",
            title="示例任务",
            description="跑一遍示例工具链",
            params_schema={"type": "object", "properties": {"text": {"type": "string"}}},
            build_decider=build_script,     # (params, registry) -> Decider
        )
    ]
"""

from dataclasses import dataclass, field
from typing import Callable


@dataclass
class TaskType:
    code: str
    title: str
    description: str = ""
    params_schema: dict = field(default_factory=dict)
    # (params: dict, registry) -> agent.deciders.BaseDecider
    # 为 None 时平台使用 ScriptedDecider（空脚本 -> 直接宣布完成），供最小插件起步
    build_decider: Callable | None = None
    owner: str = ""

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "title": self.title,
            "description": self.description,
            "params_schema": self.params_schema,
            "owner": self.owner,
        }
