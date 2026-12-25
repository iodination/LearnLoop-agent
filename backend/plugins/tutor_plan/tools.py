"""E1 工具：作业规划对外工具 + 组内内部工具（读步骤表）。"""

from core.host import Tool, ToolResult, ToolSpec

from .service import planner
from .service import store as store_service
from .service.errors import TutorPlanError

_PLAN_ERRORS = [
    "TUTOR_PLAN_ASSIGNMENT_NOT_FOUND",
    "TUTOR_PLAN_STEP_NOT_FOUND",
    "TUTOR_PLAN_REPARSE_REQUIRED",
    "TUTOR_PLAN_KB_UNAVAILABLE",
    "TUTOR_PLAN_WEB_SEARCH_FAILED",
    "TUTOR_PLAN_KB_EXPAND_FAILED",
    "TUTOR_PLAN_DB_FAILED",
    "INTERNAL",
]


def _failure(exc: Exception) -> ToolResult:
    if isinstance(exc, TutorPlanError):
        return ToolResult.failure(exc.code, exc.detail)
    return ToolResult.failure("INTERNAL", f"{type(exc).__name__}: {exc}")


class PlanStepsTool(Tool):
    spec = ToolSpec(
        name="tutor_plan_steps",
        description=(
            "把已解析的作业要求拆成步骤，并逐步调用 kb_search 关联知识点与出处，返回步骤清单与覆盖自检。"
            "作业开启联网搜索/知识库扩充开关时，空命中步骤会调用平台联网搜索并按需写入知识库（不编造出处）。"
        ),
        schema={
            "type": "object",
            "properties": {
                "assignment_id": {"type": "string", "description": "作业 id"},
            },
            "required": ["assignment_id"],
        },
        timeout_ms=180000,
        max_retry=0,
        error_codes=_PLAN_ERRORS,
        idempotent=True,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        try:
            data = planner.plan_steps(kwargs.get("assignment_id"))
            coverage = data["coverage"]
            completeness = data.get("requirement_coverage") or {}
            return ToolResult.success(
                data,
                summary=(
                    f"已拆 {coverage['total']} 步；核心要求承接 "
                    f"{completeness.get('covered', 0)}/{completeness.get('total', 0)}，"
                    f"知识点出处覆盖 {coverage['covered']}/{coverage['total']}"
                    + (
                        f"，缺口步骤 {coverage['missing']}"
                        if coverage["missing"]
                        else ""
                    )
                ),
            )
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)


class GetStepsTool(Tool):
    spec = ToolSpec(
        name="tutor_plan_get_steps",
        description="【作业辅导组内】读取某作业的全部步骤（含知识点、覆盖状态与联网来源）。",
        schema={
            "type": "object",
            "properties": {"assignment_id": {"type": "string", "description": "作业 id"}},
            "required": ["assignment_id"],
        },
        timeout_ms=10000,
        max_retry=0,
        error_codes=["TUTOR_PLAN_DB_FAILED", "INTERNAL"],
        idempotent=True,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        try:
            steps = store_service.list_steps(kwargs.get("assignment_id"))
            try:
                assignment = planner._load_assignment(kwargs.get("assignment_id"))
                completeness = planner.requirement_coverage(assignment, steps)
            except Exception:  # noqa: BLE001
                # 读取步骤本身不依赖作业详情；状态计算失败不隐瞒已有步骤。
                completeness = {
                    "complete": False, "stale": True, "covered": 0, "total": 0,
                    "missing": [], "items": [], "unexpected_steps": [], "truncated": False,
                }
            return ToolResult.success(
                {"steps": steps, "requirement_coverage": completeness},
                summary=f"共 {len(steps)} 个步骤",
            )
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)


class GetStepTool(Tool):
    spec = ToolSpec(
        name="tutor_plan_get_step",
        description="【作业辅导组内】按 assignment_id 与 seq 读取单个步骤。",
        schema={
            "type": "object",
            "properties": {
                "assignment_id": {"type": "string", "description": "作业 id"},
                "seq": {"type": "integer", "description": "步骤序号"},
            },
            "required": ["assignment_id", "seq"],
        },
        timeout_ms=10000,
        max_retry=0,
        error_codes=["TUTOR_PLAN_STEP_NOT_FOUND", "TUTOR_PLAN_DB_FAILED", "INTERNAL"],
        idempotent=True,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        try:
            step = store_service.get_step(kwargs.get("assignment_id"), kwargs.get("seq"))
            return ToolResult.success(step, summary=f"步骤 {step['seq']}：{step['action'][:40]}")
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)


class UncoveredStepsTool(Tool):
    spec = ToolSpec(
        name="tutor_plan_uncovered_steps",
        description="【作业辅导组内】列出所有未覆盖知识点（covered=false）的步骤，供弱项汇总使用。",
        schema={"type": "object", "properties": {}},
        timeout_ms=10000,
        max_retry=0,
        error_codes=["TUTOR_PLAN_DB_FAILED", "INTERNAL"],
        idempotent=True,
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        try:
            raw_steps = store_service.list_uncovered_steps()
            # 只有“当前解析结果的全部核心要求 == 库中步骤动作（按序）”才认为计划有效。
            # 旧版解析器留下的目录/表头/规则噪声步骤、被截断的计划都不进入薄弱点。
            validity: dict = {}
            steps = []
            for step in raw_steps:
                aid = str(step.get("assignment_id") or "")
                if aid not in validity:
                    try:
                        assignment = planner._load_assignment(aid)
                        parsed = assignment.get("parsed") or {}
                        expected = planner.select_actions(assignment)
                        actual = [
                            str(s.get("action") or "")
                            for s in store_service.list_steps(aid)
                        ]
                        validity[aid] = bool(
                            parsed.get("is_current")
                            and parsed.get("needs_confirmation") is not True
                            and expected
                            and actual == expected
                        )
                    except Exception:  # noqa: BLE001
                        validity[aid] = False
                if validity[aid]:
                    steps.append(step)
            return ToolResult.success(
                {"steps": steps}, summary=f"有效计划中未覆盖知识点的步骤 {len(steps)} 个"
            )
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)


TOOLS = [PlanStepsTool(), GetStepsTool(), GetStepTool(), UncoveredStepsTool()]
