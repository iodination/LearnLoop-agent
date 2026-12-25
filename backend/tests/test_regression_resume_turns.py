"""DEF-05 回归：续跑必须追加持久化轨迹，不能重复 seq 或卡死在 RUNNING。

这些用例走真实的 Flask/SQLAlchemy 测试库与 run_task/runner 路径；工具使用本地
确定性工具（不联网、不调用模型），避免把平台级编排回归与外部环境耦合。
"""

import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from agent.deciders import Decision, KIND_FINAL, KIND_TOOL, ScriptedDecider
from config import constants


class _FirstAttemptToolThenRaise:
    """模拟旧版失败轨迹：调用一个工具并失败，随后决策源抛错使任务 FAILED。"""

    def decide(self, ctx):
        if not ctx.observations:
            return Decision(
                kind=KIND_TOOL,
                tool="video_fetch_get_source",
                args={"source_id": "def05-missing"},
                reason="首次尝试：调用工具后失败",
            )
        raise RuntimeError("首次尝试终止")


class _SecondAttemptToolThenRaise:
    """续跑后仍失败：新回合也必须落库，然后任务才允许进入 FAILED。"""

    def decide(self, ctx):
        if not ctx.observations:
            return Decision(
                kind=KIND_TOOL,
                tool="video_fetch_get_source",
                args={"source_id": "def05-still-missing"},
                reason="续跑第 2 次尝试：再次调用工具",
            )
        raise RuntimeError("续跑尝试仍然失败")


def _new_task(client) -> str:
    resp = client.post(
        "/api/tasks", json={"type": "ingest_document", "params": {"file_id": "def05"}}
    )
    assert resp.status_code in (200, 201), resp.get_json()
    return resp.get_json()["data"]["id"]


def _run_attempt(app, task_id: str, decider):
    from agent.loop import run_task
    from infra import state as state_mod

    with app.app_context():
        ok, msg = state_mod.transition(
            task_id, constants.TASK_RUNNING, expect=constants.TASK_QUEUED
        )
        assert ok, msg
        return run_task(task_id, decider=decider)


def _turns(client, task_id: str):
    payload = client.get(f"/api/tasks/{task_id}/turns").get_json()["data"]
    return payload


def test_resumed_task_success_appends_turn_and_dashboard_is_accurate(app, client):
    task_id = _new_task(client)

    first = _run_attempt(app, task_id, _FirstAttemptToolThenRaise())
    assert first["state"] == "FAILED"
    first_turns = _turns(client, task_id)
    assert [(t["seq"], t["tool"], t["outcome"]) for t in first_turns["items"]] == [
        (1, "video_fetch_get_source", "failed")
    ]
    failed_task = client.get(f"/api/tasks/{task_id}").get_json()["data"]
    assert failed_task["error_code"] == "DECIDE_ERROR"
    assert failed_task["step_count"] == 1

    resumed = client.post(f"/api/tasks/{task_id}/resume")
    assert resumed.status_code == 200, resumed.get_json()
    assert resumed.get_json()["data"]["state"] == "QUEUED"

    second_decider = ScriptedDecider(
        [
            Decision(
                kind=KIND_TOOL,
                tool="video_fetch_create_source",
                args={"url": "https://example.com/def05/success"},
                reason="续跑新回合：登记来源",
            ),
            Decision(kind=KIND_FINAL, content="续跑完成"),
        ]
    )
    second = _run_attempt(app, task_id, second_decider)
    assert second["state"] == "SUCCEEDED", second

    turns = _turns(client, task_id)
    # 历史轨迹保留，新回合从持久化最大 seq 之后继续；没有 UNIQUE 冲突或覆盖。
    assert [(t["seq"], t["tool"], t["outcome"]) for t in turns["items"]] == [
        (1, "video_fetch_get_source", "failed"),
        (2, "video_fetch_create_source", "ok"),
    ]
    assert turns["consistent"] is True
    task = client.get(f"/api/tasks/{task_id}").get_json()["data"]
    assert task["state"] == "SUCCEEDED"
    assert not task["error_code"]
    assert task["finished_at"]
    assert task["step_count"] == 2

    stats = client.get("/api/plugins/insight/stats").get_json()["data"]
    assert stats["tasks"]["total"] == 1
    assert stats["tasks"]["by_state"] == {"SUCCEEDED": 1}
    assert stats["tasks"]["success_rate"] == 1.0
    assert stats["failures"] == []
    tools = {item["name"]: item for item in stats["tools"]}
    assert tools["video_fetch_get_source"]["calls"] == 1
    assert tools["video_fetch_get_source"]["failed"] == 1
    assert tools["video_fetch_create_source"]["calls"] == 1
    assert tools["video_fetch_create_source"]["failed"] == 0


def test_resumed_task_failure_persists_new_failed_turn_and_dashboard_counts_it(app, client):
    task_id = _new_task(client)
    assert _run_attempt(app, task_id, _FirstAttemptToolThenRaise())["state"] == "FAILED"

    resumed = client.post(f"/api/tasks/{task_id}/resume")
    assert resumed.status_code == 200, resumed.get_json()
    second = _run_attempt(app, task_id, _SecondAttemptToolThenRaise())
    assert second["state"] == "FAILED", second

    turns = _turns(client, task_id)
    assert [(t["seq"], t["tool"], t["outcome"]) for t in turns["items"]] == [
        (1, "video_fetch_get_source", "failed"),
        (2, "video_fetch_get_source", "failed"),
    ]
    assert turns["consistent"] is True
    task = client.get(f"/api/tasks/{task_id}").get_json()["data"]
    assert task["state"] == "FAILED"
    assert task["error_code"] == "DECIDE_ERROR"
    assert "续跑尝试仍然失败" in (task.get("result") or {}).get("summary", "")
    assert task["finished_at"]
    assert task["step_count"] == 2

    stats = client.get("/api/plugins/insight/stats").get_json()["data"]
    assert stats["tasks"]["total"] == 1
    assert stats["tasks"]["by_state"] == {"FAILED": 1}
    assert stats["tasks"]["success_rate"] == 0.0
    assert stats["failures"] == [{"code": "DECIDE_ERROR", "count": 1}]
    tools = {item["name"]: item for item in stats["tools"]}
    assert tools["video_fetch_get_source"]["calls"] == 2
    assert tools["video_fetch_get_source"]["failed"] == 2


def test_runner_rolls_back_failed_session_before_marking_task_failed(app, client, monkeypatch):
    from agent import loop
    from infra.models import db
    from infra.runner import runner
    from sqlalchemy import text

    task_id = _new_task(client)

    def poisoned_save(*_args, **_kwargs):
        # 模拟 _save_turn 遇到数据库异常：此刻 session 已失效，必须先 rollback。
        db.session.execute(text("INSERT INTO table_that_does_not_exist (x) VALUES (1)"))

    monkeypatch.setattr(loop, "_save_turn", poisoned_save)
    monkeypatch.setattr(
        loop,
        "_decider_for",
        lambda *_args, **_kwargs: ScriptedDecider(
            [
                Decision(
                    kind=KIND_TOOL,
                    tool="video_fetch_get_source",
                    args={"source_id": "def05-poison"},
                    reason="触发保存异常",
                )
            ]
        ),
    )
    with app.app_context():
        runner._run_one(task_id)
        assert runner.current_task is None

    task = client.get(f"/api/tasks/{task_id}").get_json()["data"]
    assert task["state"] == "FAILED", task
    assert task["error_code"] == "EXEC_ERROR"
    assert task["finished_at"]
    # 失败回合无法落库时不伪造轨迹；但任务必须收敛为终态且 session 可继续查询。
    assert _turns(client, task_id)["items"] == []
    stats = client.get("/api/plugins/insight/stats").get_json()["data"]
    assert stats["tasks"]["by_state"] == {"FAILED": 1}
    assert stats["tasks"]["success_rate"] == 0.0
    assert stats["failures"] == [{"code": "EXEC_ERROR", "count": 1}]


def test_startup_recovery_marks_orphan_running_failed_and_resumable(app, client):
    from infra import state as state_mod
    from infra.models import Task, db, utcnow

    task_id = _new_task(client)
    with app.app_context():
        task = db.session.get(Task, task_id)
        task.state = constants.TASK_RUNNING
        task.started_at = utcnow()
        task.finished_at = None
        task.error_code = "OLD_ERROR"
        db.session.commit()
        rolled = state_mod.rollback_interrupted()
        assert task_id in rolled

    task = client.get(f"/api/tasks/{task_id}").get_json()["data"]
    assert task["state"] == "FAILED"
    assert task["error_code"] == "ORPHAN_RUNNING"
    assert task["finished_at"]
    stats = client.get("/api/plugins/insight/stats").get_json()["data"]
    assert stats["tasks"]["by_state"] == {"FAILED": 1}
    assert stats["tasks"]["success_rate"] == 0.0
    assert stats["failures"] == [{"code": "ORPHAN_RUNNING", "count": 1}]

    # 孤儿已被标成 FAILED 而不是不会自动出队的 QUEUED，可人工续跑进入 QUEUED。
    resumed = client.post(f"/api/tasks/{task_id}/resume")
    assert resumed.status_code == 200, resumed.get_json()
    assert resumed.get_json()["data"]["state"] == "QUEUED"
