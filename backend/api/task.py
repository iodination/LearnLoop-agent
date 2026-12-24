"""任务接口：创建、列表、详情、中止、恢复、轨迹回看。

接入层职责边界：只做参数校验与转发，不含业务判断。
状态改写一律委托给 infra.state.transition，禁止在此直接赋值 task.state。

**任务类型来自注册表**，不是常量白名单——哪个插件注册了哪种任务，
前端就能提交哪种任务。
"""

import json

from flask import Blueprint, request

from api._common import fail, ok
from config import constants
from core.registry import tasks as task_reg
from core.schema_check import validate_json_schema
from infra import state as state_mod
from infra.bus import bus
from infra.models import AgentTurn, Task, db
from infra.runner import runner
from utils.ids import is_valid_id, new_id

bp = Blueprint("task", __name__, url_prefix="/api")


def _iso(dt):
    return dt.isoformat(timespec="seconds") if dt else None


def _task_dict(task: Task) -> dict:
    return {
        "id": task.id,
        "type": task.type,
        "type_title": (task_reg.registry().get(task.type).title
                       if task_reg.registry().get(task.type) else task.type),
        "state": task.state,
        "state_meta": constants.TASK_STATE_META.get(task.state, {}),
        "step_count": task.step_count or 0,
        "token_used": task.token_used or 0,
        "error_code": task.error_code,
        "params": json.loads(task.params) if task.params else {},
        "result": json.loads(task.result) if task.result else None,
        "created_at": _iso(task.created_at),
        "started_at": _iso(task.started_at),
        "finished_at": _iso(task.finished_at),
    }


def _get_task(task_id: str):
    """统一的任务取用与标识校验，顺带防路径穿越。"""
    if not is_valid_id(task_id):
        return None, fail("任务标识格式非法", "BAD_ID")
    task = db.session.get(Task, task_id)
    if task is None:
        return None, fail("任务不存在", "NOT_FOUND", 404)
    return task, None


@bp.post("/tasks")
def create_task():
    """创建任务后立即返回标识，不等执行完成。"""
    data = request.get_json(silent=True) or {}
    ttype = (data.get("type") or "").strip()
    registry = task_reg.registry()
    task_type = registry.get(ttype)
    if task_type is None:
        available = registry.codes()
        return fail(
            f"不支持的任务类型：{ttype or '(空)'}；已注册类型 {', '.join(available) or '(无，请先启用插件)'}",
            "BAD_TYPE",
        )

    params = data.get("params") or {}
    if not isinstance(params, dict):
        return fail("params 必须是对象", "BAD_PARAMS")
    # INT-01：在创建任务前执行插件声明的 params_schema，而不是等到运行期才报错。
    problems = validate_json_schema(params, task_type.params_schema or {})
    if problems:
        return fail(
            "任务参数不符合参数定义：" + "；".join(problems[:6]),
            "BAD_PARAMS",
            details=problems,
        )

    task = Task(
        id=new_id(),
        type=ttype,
        state=constants.TASK_QUEUED,
        params=json.dumps(params, ensure_ascii=False),
    )
    db.session.add(task)
    db.session.commit()

    # 先发创建事件再入队，保证 SSE 订阅者能看到完整序列
    bus.publish(task.id, "task_created", {"task_id": task.id, "type": ttype})
    runner.submit(task.id)

    return ok(_task_dict(task), 201)


@bp.get("/tasks")
def list_tasks():
    try:
        limit = min(int(request.args.get("limit", 50)), 200)
    except (TypeError, ValueError):
        limit = 50
    rows = (
        db.session.query(Task)
        .order_by(Task.created_at.desc())
        .limit(limit)
        .all()
    )
    return ok({
        "items": [_task_dict(t) for t in rows],
        "runner_busy": runner.current_task,
        "queue_size": runner.queue_size(),
    })


@bp.get("/tasks/<task_id>")
def get_task(task_id: str):
    task, err = _get_task(task_id)
    if err:
        return err
    return ok(_task_dict(task))


@bp.get("/tasks/<task_id>/turns")
def list_turns(task_id: str):
    """执行轨迹回看。

    事件总线是**进程内**的环形缓冲，服务一重启，已完成任务的事件就没了；
    而轨迹是落库的（agent_turn 只追加不修改），所以"回看历史任务"必须从库里读。
    """
    task, err = _get_task(task_id)
    if err:
        return err

    rows = (
        db.session.query(AgentTurn)
        .filter(AgentTurn.task_id == task_id)
        .order_by(AgentTurn.seq)
        .all()
    )
    items = [
        {
            "seq": turn.seq,
            "tool": turn.tool_name,
            "decision": turn.decision,
            "input": turn.input,
            "output": turn.output,
            "duration_ms": turn.duration_ms or 0,
            "outcome": turn.outcome,
            "created_at": _iso(turn.created_at),
        }
        for turn in rows
    ]
    return ok({
        "task_id": task_id,
        "count": len(items),
        "items": items,
        "consistent": [item["seq"] for item in items] == list(range(1, len(items) + 1)),
    })


@bp.post("/tasks/<task_id>/abort")
def abort_task(task_id: str):
    """学生主动中止。成果保留，状态置中止。"""
    task, err = _get_task(task_id)
    if err:
        return err

    if constants.TASK_STATE_META.get(task.state, {}).get("terminal"):
        return ok(_task_dict(task), note="任务已处于终态")

    succeeded, msg = state_mod.transition(task_id, constants.TASK_ABORTED)
    if not succeeded:
        return fail(msg, "BAD_STATE", 409)

    # INT-03：给正在运行的工具发协作式取消信号（下载/转写等长任务会尽快退出）。
    runner.request_cancel(task_id)
    bus.publish(task_id, "done", {"state": constants.TASK_ABORTED})
    db.session.refresh(task)
    return ok(_task_dict(task))


@bp.post("/tasks/<task_id>/resume")
def resume_task(task_id: str):
    """续跑 / 重试。幂等：已排队或执行中时直接返回当前状态，不重复入队。"""
    task, err = _get_task(task_id)
    if err:
        return err

    resumable = {constants.TASK_PARTIAL, constants.TASK_FAILED, constants.TASK_ABORTED}
    if task.state in resumable:
        # INT-03：旧执行者（或超时后仍存活的工具线程）没有收尾前，重新入队会导致同一任务
        # 被两个执行流同时处理/重复产生副作用；必须等它真正退出后再允许续跑。
        if runner.is_task_busy(task_id):
            return fail("任务仍有执行线程未结束，请稍候再续跑", "BAD_STATE", 409)
        succeeded, msg = state_mod.transition(
            task_id, constants.TASK_QUEUED, expect=resumable
        )
        if not succeeded:
            return fail(msg, "BAD_STATE", 409)
        bus.publish(task_id, "resumed", {"state": constants.TASK_QUEUED})
        runner.submit(task_id)
        db.session.refresh(task)
        return ok(_task_dict(task))

    if task.state in {constants.TASK_QUEUED, constants.TASK_RUNNING}:
        # 幂等返回，不重复入队
        return ok(_task_dict(task), note="任务已在队列中或执行中")

    return fail(f"当前状态 {task.state} 不允许续跑", "BAD_STATE", 409)
