"""任务上下文：编排循环的观察记忆。

刻意保持为纯数据结构，不含 IO——这样它可以被单元测试构造，
也可以被"假决策源"读取，而不会牵扯数据库或网络（NFR-T1 的前提）。
"""

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Observation:
    step: int
    tool: str
    ok: bool
    brief: str


@dataclass
class TaskContext:
    task_id: str
    task_type: str
    params: dict[str, Any] = field(default_factory=dict)

    observations: list[Observation] = field(default_factory=list)
    turn_no: int = 0
    token_used: int = 0
    # INT-03：当前运行的中止信号（由执行器注入；HTTP 直调工具时可为 None）。
    cancel_event: Any = None

    def cancelled(self) -> bool:
        return bool(self.cancel_event is not None and self.cancel_event.is_set())

    def add_observation(self, tool: str, ok: bool, brief: str) -> None:
        self.observations.append(
            Observation(step=len(self.observations) + 1, tool=tool, ok=ok, brief=brief)
        )

    def last_error(self) -> str:
        for obs in reversed(self.observations):
            if not obs.ok:
                return obs.brief
        return ""

    def history_text(self, limit: int = 20) -> str:
        """给决策提示用的已执行步骤摘要。"""
        if not self.observations:
            return "（尚无已执行步骤）"
        rows = []
        for obs in self.observations[-limit:]:
            mark = "✓" if obs.ok else "✗"
            rows.append(f"{obs.step}. {mark} {obs.tool} -> {obs.brief}")
        return "\n".join(rows)

    def done_tools(self) -> set[str]:
        return {o.tool for o in self.observations if o.ok}
