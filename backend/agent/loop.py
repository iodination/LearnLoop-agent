"""编排循环：平台内核里唯一"会思考"的地方。

一个回合 = 观察上下文 → 决策 → 执行工具 → 结果回灌。
循环直到下列任一终止条件成立：

  - 决策给出最终结论          -> SUCCEEDED
  - 决策请求用户输入          -> WAITING_INPUT（人工介入点）
  - 用户中止                  -> ABORTED
  - 达到回合/时长/token 上限  -> PARTIAL（保留成果，可续跑）
  - 工具或决策不可恢复地出错  -> FAILED

关键取舍：**工具失败不终止任务**。失败信息回灌上下文，
由决策源决定重试、换路还是放弃——这正是"有 Agent"与"固定流水线"的分水岭。

与早期演示版本的差别只有一处、但决定了整个平台的形态：
决策脚本不再硬编码在平台里，而是由**任务类型**（插件注册）提供。
平台不认识"解析文档""转写音频"，它只认识 TaskType.build_decider。
"""

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout

from sqlalchemy import func

from agent.budget import Budget
from agent.context import TaskContext
from agent.deciders import (
    KIND_FINAL,
    KIND_HUMAN,
    KIND_TOOL,
    ScriptedDecider,
)
from config import constants
from core.contracts.tool import ToolResult
from core.registry import tasks as task_reg
from core.registry import tools as tool_reg
from infra import state as state_mod
from infra.bus import bus
from infra.models import AgentTurn, Task, db

log = logging.getLogger(__name__)


def _next_turn_seq(task_id: str) -> int:
    """下一个持久化回合序号：始终取该任务历史最大 seq + 1。

    续跑会创建新的 TaskContext（observations 从 0 开始），但 agent_turn 是只追加的
    全任务轨迹，序号必须在多次尝试之间连续，不能再用本轮 len(observations)+1。
    """
    current = (
        db.session.query(func.max(AgentTurn.seq))
        .filter(AgentTurn.task_id == task_id)
        .scalar()
    )
    return int(current or 0) + 1


def _turn_count(task_id: str) -> int:
    return int(
        db.session.query(func.count(AgentTurn.id))
        .filter(AgentTurn.task_id == task_id)
        .scalar()
        or 0
    )


def _decider_for(task_type, params: dict, registry):
    """按任务类型构造决策源。类型没提供脚本时，给一个"立即完成"的空脚本。"""
    if task_type is None:
        return None
    if task_type.build_decider is not None:
        try:
            return task_type.build_decider(params, registry)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"任务类型 {task_type.code} 的决策源构造失败：{exc}") from exc
    return ScriptedDecider([], final_text=f"任务类型 {task_type.code} 未提供决策脚本，已直接完成")


def _invoke_tool(tool, ctx, args: dict) -> ToolResult:
    """执行工具，带超时与有限重试。

    Python 无法真正杀死超时线程，因此这里只做"结果层面"的超时判定：
    超时即视为该次执行失败并返回结构化错误，由决策源决定后续动作。

    **app context 必须显式带进工作线程**：Flask 的上下文是按线程隔离的，
    而工具跑在 ThreadPoolExecutor 拉起的子线程里。解决方式是在调用线程里
    取到真实的 app 对象，再在子线程内 push 一个新的上下文。
    """
    from flask import current_app, has_app_context

    flask_app = current_app._get_current_object() if has_app_context() else None

    def _call() -> ToolResult:
        if flask_app is None:
            return tool.run(ctx, **args)
        with flask_app.app_context():
            return tool.run(ctx, **args)

    attempts = 1 + max(0, tool.spec.max_retry or 0)
    last = ToolResult(ok=False, error_code="INTERNAL", error="未执行")

    for _ in range(attempts):
        executor = ThreadPoolExecutor(max_workers=1)
        try:
            future = executor.submit(_call)
            return future.result(timeout=tool.spec.timeout_ms / 1000.0)
        except FuturesTimeout:
            last = ToolResult(
                ok=False,
                error_code="TIMEOUT",
                error=f"执行超时（>{tool.spec.timeout_ms}ms）",
            )
            # INT-03：Python 线程无法被强制杀死。超时的工作线程仍可能继续产生副作用，
            # 这里把它登记为“残留线程”，线程真正结束前禁止该任务重新入队执行（resume）。
            if not future.done():
                try:
                    from infra.runner import runner

                    runner.register_orphan(getattr(ctx, "task_id", ""), future)
                except Exception:  # noqa: BLE001
                    log.exception("登记超时工具线程失败")
        except TypeError as exc:
            # 参数不匹配属于调用错误，重试没有意义，直接返回
            return ToolResult(ok=False, error_code="BAD_ARGS", error=f"参数不匹配：{exc}")
        except Exception as exc:  # noqa: BLE001
            last = ToolResult(ok=False, error_code="INTERNAL", error=str(exc))
        finally:
            executor.shutdown(wait=False)

    return last


def _save_turn(task_id: str, seq: int, decision, result: ToolResult, duration_ms: int) -> None:
    turn = AgentTurn(
        task_id=task_id,
        seq=seq,
        decision=(decision.reason or f"选择工具 {decision.tool}")[:500],
        tool_name=decision.tool or None,
        input=json.dumps(decision.args, ensure_ascii=False)[:2000],
        output=result.brief(),
        duration_ms=duration_ms,
        outcome=constants.OUTCOME_OK if result.ok else constants.OUTCOME_FAILED,
    )
    try:
        db.session.add(turn)
        db.session.commit()
    except Exception:
        # 失败回合未落库时立即清理失效事务，让上层（runner）能够可靠地回退任务状态。
        db.session.rollback()
        raise


def _finish(task_id: str, final_state: str, *, error_code: str | None = None,
            result: dict | None = None) -> None:
    """统一收尾：写结果 -> 迁移状态 -> 发 done 事件。"""
    current = state_mod.get_state(task_id)
    if current == constants.TASK_ABORTED:
        bus.publish(task_id, "done", {"state": constants.TASK_ABORTED})
        return

    if result is not None:
        task = db.session.get(Task, task_id)
        if task is not None:
            if "steps" in result:
                # 跨尝试的累计回合数（不是本轮上下文长度），续跑后看板/详情保持一致。
                try:
                    result["steps"] = _turn_count(task_id)
                except Exception:  # noqa: BLE001
                    log.exception("统计任务累计回合失败 task=%s", task_id)
                    db.session.rollback()
            task.result = json.dumps(result, ensure_ascii=False)
            if "steps" in result:
                task.step_count = int(result.get("steps") or 0)
            if "tokens" in result:
                task.token_used = int(result.get("tokens") or 0)
            db.session.commit()

    # 续跑成功时清空上一轮的业务错误码；否则会出现 SUCCEEDED 任务仍挂着旧 DECIDE_ERROR。
    finish_error = "" if final_state == constants.TASK_SUCCEEDED and error_code is None else error_code
    ok, msg = state_mod.transition(
        task_id, final_state, expect=constants.TASK_RUNNING, error_code=finish_error
    )
    if not ok:
        log.warning("收尾迁移失败 task=%s -> %s: %s", task_id, final_state, msg)

    payload = {"state": final_state}
    if error_code:
        payload["error"] = error_code
    if result and result.get("summary"):
        payload["summary"] = result["summary"]
    bus.publish(task_id, "done", payload)


def run_task(
    task_id: str, *, decider=None, registry=None, budget: Budget | None = None,
    cancel_event=None,
) -> dict:
    """执行一个任务。调用方需已把任务置为 RUNNING 并提供 app context。

    decider / registry / budget 均可注入——测试可以塞入预设序列、假工具与极小预算，
    而不必启动真模型。
    """
    task = db.session.get(Task, task_id)
    if task is None:
        return {"ok": False, "error": "task not found"}

    params = json.loads(task.params) if task.params else {}
    ctx = TaskContext(task_id=task.id, task_type=task.type, params=params, cancel_event=cancel_event)

    registry = registry or tool_reg.registry()
    task_type = task_reg.registry().get(task.type)

    if decider is None:
        try:
            decider = _decider_for(task_type, params, registry)
        except Exception as exc:  # noqa: BLE001
            log.exception("构造决策源失败")
            _finish(task_id, constants.TASK_FAILED, error_code="DECIDE_ERROR",
                    result={"summary": f"无法为任务类型 {task.type} 构造决策源：{exc}"})
            return {"ok": False, "state": constants.TASK_FAILED, "error": str(exc)}

    if decider is None:
        # 任务类型未注册：这是配置/插件问题，不是程序异常，必须给出可读原因
        _finish(task_id, constants.TASK_FAILED, error_code="NO_TASK_TYPE",
                result={"summary": f"任务类型 {task.type} 未注册，请检查提供该类型的插件是否已启用"})
        return {"ok": False, "state": constants.TASK_FAILED, "error": "NO_TASK_TYPE"}

    budget = budget or Budget.from_settings()
    budget.start()

    bus.publish(task_id, "planning", {
        "decider": type(decider).__name__,
        "tools": registry.names(),
        "task_type": task.type,
        "budget": budget.snapshot(),
    })

    while True:
        # 1) 用户中止优先于一切
        if (
            state_mod.get_state(task_id) == constants.TASK_ABORTED
            or (cancel_event is not None and cancel_event.is_set())
        ):
            bus.publish(task_id, "done", {"state": constants.TASK_ABORTED})
            return {"ok": True, "state": constants.TASK_ABORTED}

        # 2) 预算检查（超限是正常终止路径，不是异常）
        exceeded, why = budget.exceeded()
        if exceeded:
            _finish(task_id, constants.TASK_PARTIAL, error_code="BUDGET",
                    result={"summary": why, "steps": len(ctx.observations),
                            "tokens": budget.tokens_used})
            return {"ok": True, "state": constants.TASK_PARTIAL, "reason": why}

        budget.tick()

        # 3) 决策
        try:
            decision = decider.decide(ctx)
        except Exception as exc:  # noqa: BLE001
            log.exception("decide failed")
            _finish(task_id, constants.TASK_FAILED, error_code="DECIDE_ERROR",
                    result={"summary": f"决策失败：{exc}", "steps": _turn_count(task_id),
                            "tokens": budget.tokens_used})
            return {"ok": False, "state": constants.TASK_FAILED, "error": str(exc)}

        ctx.token_used += decision.tokens
        budget.add_tokens(decision.tokens)

        # 中止信号可能在决策期间到达：不要再用这个决策去调用工具或写结果。
        if cancel_event is not None and cancel_event.is_set():
            bus.publish(task_id, "done", {"state": constants.TASK_ABORTED})
            return {"ok": True, "state": constants.TASK_ABORTED}

        # 4) 终止类决策
        if decision.kind == KIND_FINAL:
            _finish(task_id, constants.TASK_SUCCEEDED,
                    result={"summary": decision.content, "steps": len(ctx.observations),
                            "tokens": budget.tokens_used})
            return {"ok": True, "state": constants.TASK_SUCCEEDED}

        if decision.kind == KIND_HUMAN:
            ok, _ = state_mod.transition(task_id, constants.TASK_WAITING,
                                         expect=constants.TASK_RUNNING)
            if ok:
                bus.publish(task_id, "need_human", {"question": decision.question})
            return {"ok": True, "state": constants.TASK_WAITING}

        if decision.kind != KIND_TOOL:
            ctx.add_observation("(unknown)", False, f"未知决策类型：{decision.kind}")
            continue

        # 5) 工具执行
        tool = registry.get(decision.tool)
        if tool is None:
            seq = _next_turn_seq(task_id)
            err = ToolResult(
                ok=False,
                error_code="NO_SUCH_TOOL",
                error=f"工具不存在，可用工具：{', '.join(registry.names())}",
            )
            ctx.add_observation(decision.tool, False, err.brief())
            _save_turn(task_id, seq, decision, err, 0)
            bus.publish(task_id, "turn", {
                "seq": seq, "tool": decision.tool, "decision": decision.reason,
                "outcome": constants.OUTCOME_FAILED, "error": err.error, "duration_ms": 0,
            })
            continue

        seq = _next_turn_seq(task_id)
        bus.publish(task_id, "tool_start", {
            "seq": seq,
            "tool": tool.spec.name,
            "args": decision.args,
            "reason": decision.reason,
        })

        started = time.time()
        result = _invoke_tool(tool, ctx, decision.args)
        duration_ms = int((time.time() - started) * 1000)

        ctx.add_observation(tool.spec.name, result.ok, result.brief())
        _save_turn(task_id, seq, decision, result, duration_ms)

        bus.publish(task_id, "turn", {
            "seq": seq,
            "tool": tool.spec.name,
            "decision": decision.reason,
            "outcome": constants.OUTCOME_OK if result.ok else constants.OUTCOME_FAILED,
            "error": result.error_code,
            "result": result.brief(200),
            "duration_ms": duration_ms,
            "progress": budget.snapshot(),
        })
        # 失败不 break：结果已回灌 ctx，下一回合由决策源决定如何处置

        # 工具执行期间收到中止信号：保存轨迹后立即退出，不再进入下一回合。
        if cancel_event is not None and cancel_event.is_set():
            bus.publish(task_id, "done", {"state": constants.TASK_ABORTED})
            return {"ok": True, "state": constants.TASK_ABORTED}


__all__ = ["run_task"]
