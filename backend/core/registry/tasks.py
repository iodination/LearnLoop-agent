"""任务类型注册表（E4 落地）。

平台只调度"任务"，不认识任何具体业务。任务类型由插件注册，
`POST /api/tasks` 的类型校验从"常量白名单"变成"注册表查询"。
"""

import re

from config import constants
from core.contracts.task import TaskType


class TaskTypeRegistry:
    def __init__(self) -> None:
        self._types: dict[str, TaskType] = {}

    def register(self, task_type: TaskType, *, owner: str = "") -> None:
        problems = validate(task_type)
        if problems:
            raise ValueError(
                f"任务类型 {task_type.code!r} 契约不完整，拒绝注册：{'; '.join(problems)}"
            )
        if task_type.code in self._types:
            raise ValueError(f"任务类型重复：{task_type.code}")
        if not task_type.owner:
            task_type.owner = owner
        self._types[task_type.code] = task_type

    def get(self, code: str) -> TaskType | None:
        return self._types.get(code)

    def codes(self) -> list[str]:
        return sorted(self._types)

    def all(self) -> list[TaskType]:
        return [self._types[c] for c in self.codes()]

    def catalog(self) -> list[dict]:
        return [t.to_dict() for t in self.all()]

    def reset(self) -> None:
        self._types.clear()


def validate(task_type: TaskType) -> list[str]:
    problems: list[str] = []
    if not isinstance(task_type, TaskType):
        return ["必须是 core.contracts.task.TaskType 实例"]
    if not re.match(constants.TASK_TYPE_PATTERN, task_type.code or ""):
        problems.append("code 必须是小写下划线风格（如 ingest_document）")
    if not task_type.title:
        problems.append("title 不得为空（前端要显示）")
    if task_type.params_schema is not None and not isinstance(task_type.params_schema, dict):
        problems.append("params_schema 必须是 JSON Schema 对象")
    if task_type.build_decider is not None and not callable(task_type.build_decider):
        problems.append("build_decider 必须可调用")
    return problems


_REGISTRY = TaskTypeRegistry()


def registry() -> TaskTypeRegistry:
    return _REGISTRY


def reset() -> None:
    _REGISTRY.reset()
