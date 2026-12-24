"""学习看板工具与 HTTP 契约。"""
from datetime import timedelta
from shutil import copytree

from core.errors import known_codes
from core.host import db, get_task, new_id, resolve_tool, utcnow
from core.registry import settings
from infra.models import AgentTurn, Task

ROOT = "/api/plugins/insight/stats"


def test_empty_settings_and_group(app, client):
    with app.app_context():
        assert not settings.apply_patch({"insight.window_days": 30})[1]
        assert {"INSIGHT_BAD_WINDOW", "INSIGHT_FAILED"} <= set(known_codes())
    group = next(g for g in client.get("/api/platform/groups").json["data"]["items"] if g["key"] == "insight")
    assert group["entry"] == "insight.entry" and group["state"] == "enabled"
    assert client.get(ROOT).json == {"success": True, "data": {
        "window_days": 30,
        "tasks": {"total": 0, "by_state": {}, "by_type": {}, "success_rate": 0, "avg_duration_ms": 0},
        "failures": [], "tools": [], "recent_tasks": [],
    }}


def test_stats_with_real_tasks_and_turns(app, client):
    now = utcnow()
    with app.app_context():
        for hours, state, code, duration in [
            (1, "SUCCEEDED", None, 1200),
            (2, "FAILED", "TIMEOUT", 3600),
            (3, "FAILED", "TIMEOUT", 2400),
            (4, "FAILED", None, None),
            (5, "QUEUED", None, None),
            (6, "ABORTED", None, None),
            (7, "PARTIAL", "BUDGET", None),
            (48, "FAILED", "OLD", None),
        ]:
            start = now - timedelta(hours=hours)
            task = Task(id=new_id(), type="example", state=state, error_code=code, created_at=start)
            if duration is not None:
                task.started_at = start + timedelta(seconds=3)
                task.finished_at = task.started_at + timedelta(milliseconds=duration)
            db.session.add(task)
            db.session.flush()
            if hours in (1, 2, 48):
                db.session.add_all([
                    AgentTurn(task_id=task.id, seq=1, tool_name="sample_tool", outcome="ok", duration_ms=10),
                    AgentTurn(task_id=task.id, seq=2, tool_name="sample_tool", outcome="failed", duration_ms=30),
                    AgentTurn(task_id=task.id, seq=3, tool_name="unused", outcome="skipped", duration_ms=0),
                    AgentTurn(task_id=task.id, seq=4, outcome="ok", duration_ms=20),
                ])
        db.session.commit()
        task = Task.query.filter_by(state="SUCCEEDED").one()
        assert get_task(task.id)["started_at"] == task.started_at.isoformat()
        assert get_task(task.id)["finished_at"] == task.finished_at.isoformat()

    data = client.get(ROOT + "?days=1").json["data"]
    assert data["tasks"] == {
        "total": 7, "by_state": {"SUCCEEDED": 1, "FAILED": 3, "QUEUED": 1, "ABORTED": 1, "PARTIAL": 1},
        "by_type": {"example": 7}, "success_rate": 0.1667, "avg_duration_ms": 2400,
    }
    assert data["failures"] == [{"code": "TIMEOUT", "count": 2}, {"code": "UNKNOWN", "count": 1}]
    assert data["tools"] == [{"name": "sample_tool", "calls": 4, "failed": 2, "avg_ms": 20}]
    assert len(data["recent_tasks"]) == 7
    assert data["recent_tasks"][0]["state"] == "SUCCEEDED"
    assert client.get(ROOT + "?limit=2").json["data"]["tasks"]["total"] == 2
    assert client.get(ROOT + "?days=7").json["data"]["tasks"]["total"] == 8


def test_invalid_filters(app, client):
    for query in ("days=0", "days=91", "days=1.5", "days=", "limit=-1", "limit=1001", "limit=text"):
        result = client.get(ROOT + "?" + query)
        assert result.status_code == 400
        assert result.json["code"] == "INSIGHT_BAD_WINDOW"
        assert result.json["error"]
    with app.app_context():
        assert resolve_tool("insight_stats").run(None, days=True).error_code == "INSIGHT_BAD_WINDOW"


def test_dashboard_without_business_plugins(tmp_path, monkeypatch):
    from app import create_app
    from core.registry import reset_all
    from .conftest import BACKEND

    plugins = tmp_path / "plugins"
    plugins.mkdir()
    for name in ("insight_entry", "insight_stats"):

        copytree(BACKEND / "plugins" / name, plugins / name)
    monkeypatch.setenv("MKAP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MKAP_PLUGINS_DIR", str(plugins))
    reset_all()
    try:
        app = create_app(start_runner=False)
        app.config.update(TESTING=True)   # 与 conftest 的 app 夹具一致：测试客户端免本机会话校验
        assert app.test_client().get(ROOT).json["data"]["tasks"]["total"] == 0
    finally:
        reset_all()
