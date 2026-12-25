"""任务状态迁移：全系统唯一的状态改写入口。

任何模块（含插件）**不得直接改写 task.state**，必须经由 transition()，
它同时完成三件事：
  1. 校验源状态（CAS 语义，防止并发覆盖）
  2. 校验目标状态是否在合法迁移表内
  3. 落库并维护时间戳

把守卫写在迁移入口而不是调用方：守卫散落必然漏。
"""

import threading

from config import constants
from infra.models import Task, db, utcnow

# 单进程内串行化状态迁移。并发量极低（单任务执行），一把锁足够且最不易错。
_lock = threading.RLock()


def _as_set(expect) -> set:
    if expect is None:
        return set()
    if isinstance(expect, str):
        return {expect}
    return set(expect)


def transition(
    task_id: str,
    to: str,
    expect=None,
    *,
    error_code: str | None = None,
    commit: bool = True,
) -> tuple[bool, str]:
    """尝试把任务从当前状态迁移到 to。

    expect：期望的源状态（单个或集合）。为 None 时只校验"目标是否合法"。
    返回 (是否成功, 失败原因)。
    """
    with _lock:
        task = db.session.get(Task, task_id)
        if task is None:
            return False, "任务不存在"

        current = task.state
        if expect is not None and current not in _as_set(expect):
            return False, f"状态不是 {expect}（当前 {current}）"

        allowed = constants.TASK_TRANSITIONS.get(current, set())
        if to not in allowed:
            return False, f"非法迁移 {current} -> {to}"

        task.state = to
        if error_code is not None:
            task.error_code = error_code
        if to == constants.TASK_QUEUED:
            # 续跑或重试：清空上一轮的时间戳，避免保留陈旧的结束时间
            task.started_at = None
            task.finished_at = None
        if to == constants.TASK_RUNNING and task.started_at is None:
            task.started_at = utcnow()
        if constants.TASK_STATE_META.get(to, {}).get("terminal"):
            task.finished_at = utcnow()

        if commit:
            try:
                db.session.commit()
            except Exception as exc:  # noqa: BLE001
                db.session.rollback()
                return False, f"落库失败：{exc}"
        return True, ""


def rollback_interrupted() -> list[str]:
    """启动时孤儿任务恢复扫描。

    启动时还处于 RUNNING 的任务已没有执行者（单进程 runner 尚未启动），是孤儿任务：
    先标记为 FAILED/ORPHAN_RUNNING 并写入 finished_at，之后可由用户通过 `/resume`
    显式续跑。不能只改回 QUEUED：队列在重启后为空，QUEUED 任务不会再自动执行，
    且 `/resume` 对 QUEUED 只做幂等返回，会永久卡住。WAITING 是等待人工输入的
    稳定状态，保持不变。返回本次标记失败的任务标识列表，供启动日志使用。
    """
    rolled: list[str] = []
    try:
        rows = db.session.query(Task).filter(
            Task.state.in_([constants.TASK_RUNNING, constants.TASK_WAITING])
        ).all()
        for task in rows:
            target = constants.CRASH_ROLLBACK.get(task.state)
            if not target or target == task.state:
                continue
            task.state = target
            if target == constants.TASK_FAILED:
                task.error_code = "ORPHAN_RUNNING"
                task.finished_at = utcnow()
            rolled.append(task.id)
        if rolled:
            db.session.commit()
    except Exception:  # noqa: BLE001
        db.session.rollback()
        return []
    return rolled


def get_state(task_id: str) -> str | None:
    task = db.session.get(Task, task_id)
    return task.state if task else None
