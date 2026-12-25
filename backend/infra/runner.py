"""单线程任务执行器。

为什么单线程：同一时刻只允许一个任务处于执行状态。单机场景下多 worker
只带来锁竞争与资源争抢，不带来收益。

为什么与控制面分离：长任务跑在请求线程里，界面必然卡死。
职责边界：执行器只负责"取任务 + 置 RUNNING + 交给编排循环 + 兜底异常"，
真正的决策与执行全部在 agent/loop.py——换编排实现不需要动执行器。
"""

import logging
import queue
import threading

from config import constants
from infra import state as state_mod
from infra.bus import bus
from infra.models import db

log = logging.getLogger(__name__)


class TaskRunner:
    def __init__(self) -> None:
        self._queue: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._app = None
        self._current: str | None = None
        self._cancel_event: threading.Event | None = None
        self._orphan_lock = threading.Lock()
        self._orphans: dict[str, int] = {}

    # -- 生命周期 ---------------------------------------------------------
    def start(self, app) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._app = app
        self._thread = threading.Thread(
            target=self._loop, name="mkapp-task-runner", daemon=True
        )
        self._thread.start()
        log.info("task runner started")

    def submit(self, task_id: str) -> None:
        self._queue.put(task_id)

    @property
    def current_task(self) -> str | None:
        return self._current

    def queue_size(self) -> int:
        return self._queue.qsize()

    def request_cancel(self, task_id: str) -> bool:
        """请求中止当前任务的执行（协作式取消信号；状态迁移由 API 先完成）。"""
        if self._current != task_id:
            return False
        event = self._cancel_event
        if event is None:
            return False
        event.set()
        return True

    def has_orphans(self, task_id: str) -> bool:
        """是否有超时后仍存活、尚未退出的工具线程（INT-03）。"""
        with self._orphan_lock:
            return self._orphans.get(task_id, 0) > 0

    def is_task_busy(self, task_id: str) -> bool:
        """任务是否仍有执行者/残留线程未收尾；未收尾前禁止重新入队执行。"""
        return self._current == task_id or self.has_orphans(task_id)

    def register_orphan(self, task_id: str, future) -> None:
        """登记一个超时却无法强制终止的工具线程，线程真正结束后自动释放。"""
        if not task_id:
            return
        with self._orphan_lock:
            self._orphans[task_id] = self._orphans.get(task_id, 0) + 1

        def _release(_future):
            with self._orphan_lock:
                left = self._orphans.get(task_id, 0) - 1
                if left <= 0:
                    self._orphans.pop(task_id, None)
                else:
                    self._orphans[task_id] = left

        future.add_done_callback(_release)

    # -- 执行循环 ---------------------------------------------------------
    def _loop(self) -> None:
        while True:
            task_id = self._queue.get()
            try:
                if task_id is None:
                    break
                with self._app.app_context():
                    self._run_one(task_id)
            except Exception:  # noqa: BLE001
                log.exception("runner failed on task %s", task_id)
            finally:
                self._queue.task_done()

    def _run_one(self, task_id: str) -> None:
        self._current = task_id
        cancel_event = threading.Event()
        self._cancel_event = cancel_event
        try:
            ok, msg = state_mod.transition(
                task_id, constants.TASK_RUNNING, expect=constants.TASK_QUEUED
            )
            if not ok:
                # 状态不允许执行（可能已被中止或已完成），不视为错误
                bus.publish(task_id, "skipped", {"reason": msg})
                return

            bus.publish(task_id, "task_start", {"task_id": task_id})

            # 延迟导入：避免 app 启动时把编排层整棵依赖树拉进来
            from agent.loop import run_task

            run_task(task_id, cancel_event=cancel_event)

        except Exception as exc:  # noqa: BLE001
            log.exception("execute error")
            # 任意持久化异常（例如约束冲突）都会让 session 进入 PendingRollback 状态；
            # 必须先回滚失效事务，再尝试把任务从 RUNNING 收敛到 FAILED，否则回退本身也会失败。
            try:
                db.session.rollback()
            except Exception:  # noqa: BLE001
                log.exception("execute error 后回滚 session 失败 task=%s", task_id)
            final_state = None
            try:
                ok, msg = state_mod.transition(
                    task_id, constants.TASK_FAILED, error_code="EXEC_ERROR"
                )
                if not ok:
                    log.error("执行异常后任务状态回退失败 task=%s: %s", task_id, msg)
                else:
                    final_state = constants.TASK_FAILED
            except Exception:  # noqa: BLE001
                log.exception("执行异常后任务状态回退异常 task=%s", task_id)
                try:
                    db.session.rollback()
                except Exception:  # noqa: BLE001
                    log.exception("状态回退异常后再次回滚失败 task=%s", task_id)
            if final_state is None:
                try:
                    final_state = state_mod.get_state(task_id)
                except Exception:  # noqa: BLE001
                    log.exception("读取异常任务最终状态失败 task=%s", task_id)
            bus.publish(task_id, "done", {
                "state": final_state or "UNKNOWN",
                "error": str(exc),
            })
        finally:
            self._cancel_event = None
            self._current = None


runner = TaskRunner()
