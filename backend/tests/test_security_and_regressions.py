"""本轮修复的回归测试：SEC-01~03、INT-01~03。

只用 pytest 的 app/client/execute 夹具；不访问真实网络、不启动后台执行器。
"""

import json
import threading
from concurrent.futures import Future

import pytest

from core.errors import DomainError
from core import net_guard
from core.schema_check import validate_json_schema


# ---------------------------------------------------------------------------
# SEC-01：本机会话 + CSRF + Host 校验
# ---------------------------------------------------------------------------
def test_api_guard_requires_session_csrf_and_known_host(app, client):
    app.config["TESTING"] = False   # 打开真实守卫（pytest 夹具默认 TESTING=True 会跳过）

    # 健康检查是探活白名单；其他接口没有会话一律 401
    assert client.get("/api/health").status_code == 200
    unauthorized = client.get("/api/tasks")
    assert unauthorized.status_code == 401
    assert unauthorized.get_json()["code"] == "UNAUTHORIZED"

    # 跨站 Origin 不能建立会话
    evil = client.post("/api/auth/session", headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403 and evil.get_json()["code"] == "ORIGIN_NOT_ALLOWED"
    assert client.get("/api/tasks").status_code == 401

    # 本机 Vite 开发地址可建立会话，Cookie 带 HttpOnly + SameSite=Strict
    session = client.post("/api/auth/session", headers={"Origin": "http://127.0.0.1:5173"})
    assert session.status_code == 200
    set_cookie = " ".join(session.headers.getlist("Set-Cookie")).lower()
    assert "mkap_session=" in set_cookie
    assert "httponly" in set_cookie and "samesite=strict" in set_cookie

    assert client.get("/api/tasks").status_code == 200

    body = {"type": "ingest_document", "params": {"file_id": "guard-file"}}
    # 有 Cookie 但写请求没有 X-MKAP-Client 自定义头 → CSRF 拒绝
    no_header = client.post("/api/tasks", json=body)
    assert no_header.status_code == 403 and no_header.get_json()["code"] == "CSRF_REQUIRED"
    # 有自定义头但 Origin 非本机开发地址 → 拒绝
    bad_origin = client.post(
        "/api/tasks", json=body,
        headers={"X-MKAP-Client": "web", "Origin": "https://evil.example"},
    )
    assert bad_origin.status_code == 403 and bad_origin.get_json()["code"] == "ORIGIN_NOT_ALLOWED"
    # 正常同源写请求
    good = client.post(
        "/api/tasks", json=body,
        headers={"X-MKAP-Client": "web", "Origin": "http://127.0.0.1:5173"},
    )
    assert good.status_code == 201

    # DNS rebinding：伪造 Host 即使访问 /api/health 也被拒
    rebinding = client.get("/api/health", headers={"Host": "evil.example:5000"})
    assert rebinding.status_code == 403
    assert rebinding.get_json()["code"] == "HOST_NOT_ALLOWED"


# ---------------------------------------------------------------------------
# SEC-02：模型/搜索 base_url 白名单 + 运行时兜底
# ---------------------------------------------------------------------------
def test_provider_base_url_must_be_allowlisted_https(app):
    from core.registry import settings as settings_reg

    assert net_guard.provider_base_url_problem("https://api.deepseek.com/v1") is None
    for bad in (
        "http://api.deepseek.com/v1",
        "https://evil.example/v1",
        "https://api.deepseek.com.evil.example/v1",
        "https://127.0.0.1/v1",
        "https://user:pass@api.deepseek.com/v1",
    ):
        assert net_guard.provider_base_url_problem(bad), bad

    _, problems, _ = settings_reg.apply_patch({"model.llm_base_url": "https://evil.example/v1"})
    assert any(item["key"] == "model.llm_base_url" for item in problems)
    _, problems, _ = settings_reg.apply_patch({"search.base_url": "https://evil.example"})
    assert any(item["key"] == "search.base_url" for item in problems)
    # 被拒绝后设置没有被改写
    assert settings_reg.values()["model.llm_base_url"] == "https://api.deepseek.com/v1"
    # 不修改地址的其他合法设置照常保存
    _, problems, _ = settings_reg.apply_patch({"model.llm_model": "deepseek-chat"})
    assert problems == []


def test_provider_base_url_runtime_guard_even_if_settings_file_edited(app, monkeypatch):
    """绕过设置接口直接改 settings.json 也不能把 Key 发往任意地址。"""
    from config import settings as cfg
    from core import host
    from infra.llm import gateway

    path = cfg.settings_file()
    original = path.read_text(encoding="utf-8")
    data = json.loads(original)
    data["model"]["llm_base_url"] = "http://127.0.0.1:9/v1"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("MKAP_LLM_API_KEY", "sk-test-not-real")
    gateway().reload()
    try:
        with pytest.raises(DomainError) as exc:
            host.llm_chat([{"role": "user", "content": "hi"}])
        assert exc.value.code == "PROVIDER_UNREACHABLE"
        assert "不被允许" in exc.value.message
    finally:
        path.write_text(original, encoding="utf-8")
        gateway().reload()


def test_provider_allowlist_can_be_extended_for_self_hosted(app, monkeypatch):
    monkeypatch.setenv("MKAP_LLM_ALLOWED_HOSTS", "llm.corp.example")
    assert net_guard.provider_base_url_problem("https://llm.corp.example/v1") is None
    # 私网/回环还需要显式允许私网端点
    monkeypatch.setenv("MKAP_LLM_ALLOWED_HOSTS", "127.0.0.1")
    assert net_guard.provider_base_url_problem("https://127.0.0.1:8443/v1") is not None
    monkeypatch.setenv("MKAP_ALLOW_PRIVATE_ENDPOINTS", "1")
    assert net_guard.provider_base_url_problem("https://127.0.0.1:8443/v1") is None


# ---------------------------------------------------------------------------
# SEC-03：视频下载链接只能访问公网 http(s)，且入口统一
# ---------------------------------------------------------------------------
def test_outbound_url_guard_blocks_internal_and_non_http():
    for bad in (
        "http://127.0.0.1:5000/api/health",
        "http://localhost:8000/x",
        "http://[::1]:5000/x",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5/x",
        "https://192.168.1.10/x",
        "http://0.0.0.0/x",
        "file:///C:/Windows/win.ini",
        "ftp://example.com/video.mp4",
        "http://user:pass@example.com/x",
        "http://intranet/x",
        "https://printer.local/x",
    ):
        assert net_guard.outbound_url_problem(bad), bad
    # 普通公网域名的解析失败不误杀（离线测试环境）；解析成功且为公网地址也通过
    assert net_guard.outbound_url_problem("https://example.com/video") is None


def test_video_url_validation_enforced_at_http_and_tool_entries(app, client):
    from core.registry import tools

    resp = client.post(
        "/api/plugins/video.entry/sources",
        json={"url": "http://127.0.0.1:5000/api/health"},
    )
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "VIDEO_ENTRY_BAD_PARAMS"

    fetch_tool = tools.resolve_tool("video_fetch")
    res = fetch_tool.run(None, url="http://127.0.0.1:5000/api/health")
    assert not res.ok and res.error_code == "VIDEO_FETCH_BAD_INPUT"

    create_tool = tools.resolve_tool("video_fetch_create_source")
    res = create_tool.run(None, url="http://10.0.0.1/internal")
    assert not res.ok and res.error_code == "VIDEO_FETCH_BAD_INPUT"


def test_video_task_params_url_never_reaches_download(app, client, execute, monkeypatch):
    from core.registry import tools

    tool = tools.resolve_tool("video_fetch")

    def explode(*_args, **_kwargs):
        raise AssertionError("非法 URL 不应进入下载阶段")

    monkeypatch.setattr(tool, "run", explode)
    resp = client.post(
        "/api/tasks",
        json={"type": "video_ingest", "params": {"url": "http://127.0.0.1:5000/api/health"}},
    )
    assert resp.status_code == 201
    task_id = resp.get_json()["data"]["id"]
    result = execute(task_id)
    assert result["ok"] is False
    detail = client.get(f"/api/tasks/{task_id}").get_json()["data"]
    assert detail["state"] == "FAILED"
    assert "不允许访问" in (detail.get("result") or {}).get("summary", "")
    assert detail["error_code"] == "DECIDE_ERROR"


# ---------------------------------------------------------------------------
# INT-01：任务参数 JSON Schema 在创建任务时执行
# ---------------------------------------------------------------------------
def test_task_params_schema_is_enforced_at_creation(app, client):
    wrong_type = client.post(
        "/api/tasks", json={"type": "ingest_document", "params": {"file_id": 123}},
    )
    assert wrong_type.status_code == 400
    assert wrong_type.get_json()["code"] == "BAD_PARAMS"
    assert "params.file_id" in wrong_type.get_json()["error"]

    missing = client.post("/api/tasks", json={"type": "ingest_document", "params": {}})
    assert missing.status_code == 400
    assert missing.get_json()["code"] == "BAD_PARAMS"
    assert "file_id" in missing.get_json()["error"]

    ok = client.post(
        "/api/tasks", json={"type": "ingest_document", "params": {"file_id": "ok"}},
    )
    assert ok.status_code == 201

    from core import host

    with app.app_context():
        with pytest.raises(DomainError) as exc:
            host.create_task("ingest_document", {})
        assert exc.value.code == "BAD_PARAMS"


def test_schema_validator_handles_core_json_types():
    schema = {
        "type": "object",
        "properties": {
            "count": {"type": "integer", "minimum": 1},
            "mode": {"enum": ["a", "b"]},
            "flag": {"type": "boolean"},
        },
        "required": ["count"],
    }
    assert validate_json_schema({"count": 2, "mode": "a", "flag": True}, schema) == []
    assert validate_json_schema({}, schema)
    assert validate_json_schema({"count": True}, schema)          # bool 不是 integer
    assert validate_json_schema({"count": 0}, schema)             # minimum
    assert validate_json_schema({"count": 1, "mode": "c"}, schema)  # enum


# ---------------------------------------------------------------------------
# INT-02：依赖失败传递到闭包内的所有上层插件
# ---------------------------------------------------------------------------
def test_dependency_failure_propagates_to_all_dependents(tmp_path, monkeypatch):
    from app import create_app
    from core import loader
    from core.registry import reset_all
    from .conftest import BACKEND

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "settings.json").write_text(
        json.dumps({"plugins": {"disabled": ["kb.store"]}}), encoding="utf-8",
    )
    monkeypatch.setenv("MKAP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("MKAP_PLUGINS_DIR", str(BACKEND / "plugins"))
    reset_all()
    try:
        create_app(start_runner=False)
        by_id = {record.id: record for record in loader.last().plugins}
        assert by_id["kb.store"].state == "disabled"
        # 原来只失败一层：kb.embed；上层 kb.search/kb.qa/... 仍会被启用。现在必须全部失败。
        for pid in (
            "kb.embed", "kb.search", "kb.qa", "kb.entry",
            "tutor.plan", "tutor.guide", "tutor.draft", "tutor.entry",
            "review.schedule", "review.weakpoint", "review.entry",
            "video.entry", "ingest.entry",
        ):
            assert by_id[pid].state == "failed", (pid, by_id[pid].state, by_id[pid].reason)
        # 无关/独立插件不受影响
        assert by_id["insight.stats"].state == "enabled"
        assert by_id["insight.entry"].state == "enabled"
        assert by_id["video.fetch"].state == "enabled"
        assert not any(pid.startswith("demo.") for pid in by_id)
    finally:
        reset_all()


# ---------------------------------------------------------------------------
# INT-03：超时残留线程与中止/续跑竞态
# ---------------------------------------------------------------------------
def test_runner_orphans_and_cancel_gate_resume(app, client):
    from config import constants
    from infra import state as state_mod
    from infra.runner import runner

    resp = client.post(
        "/api/tasks", json={"type": "ingest_document", "params": {"file_id": "x"}},
    )
    task_id = resp.get_json()["data"]["id"]
    with app.app_context():
        ok, msg = state_mod.transition(task_id, constants.TASK_RUNNING, expect=constants.TASK_QUEUED)
        assert ok, msg

    old_current, old_event = runner._current, runner._cancel_event
    cancel_event = threading.Event()
    runner._current, runner._cancel_event = task_id, cancel_event
    try:
        aborted = client.post(f"/api/tasks/{task_id}/abort")
        assert aborted.status_code == 200
        assert cancel_event.is_set()        # 中止必须给正在运行的工具发取消信号
        # 旧执行者还没退出时，续跑必须被拒绝（否则同一任务有两个执行流）
        blocked = client.post(f"/api/tasks/{task_id}/resume")
        assert blocked.status_code == 409
        assert blocked.get_json()["code"] == "BAD_STATE"
    finally:
        runner._current, runner._cancel_event = old_current, old_event

    # 旧执行者已退出，但有一个超时工具线程仍然存活：同样不允许续跑
    orphan = Future()
    runner.register_orphan(task_id, orphan)
    try:
        assert runner.is_task_busy(task_id)
        blocked = client.post(f"/api/tasks/{task_id}/resume")
        assert blocked.status_code == 409
    finally:
        orphan.set_result(None)
    assert not runner.has_orphans(task_id)
    allowed = client.post(f"/api/tasks/{task_id}/resume")
    assert allowed.status_code == 200


def test_run_task_honours_cancel_event_before_next_decision(app, client):
    from agent.loop import run_task
    from config import constants
    from infra import state as state_mod

    resp = client.post(
        "/api/tasks", json={"type": "ingest_document", "params": {"file_id": "x"}},
    )
    task_id = resp.get_json()["data"]["id"]

    class NeverCallDecider:
        def decide(self, ctx):
            raise AssertionError("任务已取消，不应再调用决策源")

    event = threading.Event()
    event.set()
    with app.app_context():
        ok, msg = state_mod.transition(task_id, constants.TASK_RUNNING, expect=constants.TASK_QUEUED)
        assert ok, msg
        ok, msg = state_mod.transition(task_id, constants.TASK_ABORTED, expect=constants.TASK_RUNNING)
        assert ok, msg
        result = run_task(task_id, decider=NeverCallDecider(), cancel_event=event)
    assert result["state"] == "ABORTED"
