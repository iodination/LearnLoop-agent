"""接口测试：平台的对外承诺（健康、插件自省、设置、任务）。

main 已移除全部示例插件（demo.*），这里只依赖 W1–W6 核心插件；示例插件与
原始 demo 冒烟测试见参考分支 `reference/1.0.0-dev`（提交 19da266）。
"""


CORE_PLUGIN_IDS = {
    "kb.store", "kb.embed", "kb.search", "kb.qa", "kb.entry",
    "ingest.parse", "ingest.chunk", "ingest.entry",
    "video.fetch", "video.transcribe", "video.entry",
    "tutor.parse", "tutor.plan", "tutor.guide", "tutor.draft", "tutor.entry",
    "review.schedule", "review.weakpoint", "review.entry",
    "insight.stats", "insight.entry",
}


def test_health(client):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["status"] == "ok"
    assert body["checks"]["database"]["ok"] is True
    # 插件贡献的健康项必须出现（来自核心插件）
    plugin_items = body["checks"]["plugin_items"]
    assert plugin_items["kb_entry_api"]["ok"] is True
    assert "video_entry_api" in plugin_items and "insight_entry_ready" in plugin_items
    summary = body["checks"]["plugins"]["summary"]
    assert summary["total"] == summary["enabled"] == 21
    assert summary["failed"] == 0


def test_platform_plugins(client):
    body = client.get("/api/platform/plugins").get_json()
    assert body["success"] is True
    ids = {p["id"] for p in body["data"]["plugins"]}
    assert ids == CORE_PLUGIN_IDS
    assert body["data"]["summary"]["enabled"] == 21
    assert not any(pid.startswith("demo.") for pid in ids)


def test_platform_contracts(client):
    body = client.get("/api/platform/contracts").get_json()["data"]
    assert "tools" in body["extension_points"]
    tool_names = {t["name"] for t in body["tools"]}
    assert {"kb_search", "kb_ingest_chunks", "video_fetch", "tutor_plan_steps"} <= tool_names
    assert not any(name.startswith("demo_") for name in tool_names)
    group_keys = {g["key"] for g in body["settings_groups"]}
    assert {"kb", "ingest", "video", "tutor", "review", "insight"} <= group_keys
    assert "demo" not in group_keys and "demofull" not in group_keys
    assert {t["code"] for t in body["task_types"]} == {
        "ingest_document", "tutoring", "video_ingest",
    }


def test_platform_errors_contains_plugin_codes(client):
    body = client.get("/api/platform/errors").get_json()["data"]
    codes = {item["code"] for item in body["items"]}
    assert "KB_STORE_NOT_FOUND" in codes
    assert "INGEST_FILE_MISSING" in codes
    assert not any(code.startswith("DEMO_") for code in codes)


def test_meta_task_types(client):
    body = client.get("/api/meta/task-types").get_json()["data"]
    assert {t["code"] for t in body["items"]} == {"ingest_document", "tutoring", "video_ingest"}


def test_settings_snapshot_has_plugin_group(client):
    body = client.get("/api/settings").get_json()["data"]
    keys = {g["key"] for g in body["groups"]}
    assert {"kb", "ingest", "video", "tutor", "review", "insight"} <= keys
    assert "demo" not in keys and "demofull" not in keys
    # 插件声明的默认值
    assert body["values"]["ingest.chunk_target_chars"] == 800
    assert body["values"]["kb.top_k"] == 5
    assert "demo.echo_text" not in body["values"]
    # 密钥只回布尔
    assert isinstance(body["secrets"], dict)


def test_settings_reject_undeclared_key(client):
    resp = client.put("/api/settings", json={"values": {"nope.key": 1}})
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["code"] == "CONFIG_INVALID"
    assert body["details"][0]["key"] == "nope.key"


def test_settings_reject_bad_value(client):
    resp = client.put("/api/settings", json={"values": {"ingest.chunk_target_chars": 0}})
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["code"] == "CONFIG_INVALID"
    assert body["details"][0]["key"] == "ingest.chunk_target_chars"


def test_settings_cross_field_validation(client):
    """插件的 validate 钩子必须被调用：目标块长不能超过单块硬上限。"""
    resp = client.put(
        "/api/settings",
        json={"values": {"ingest.chunk_target_chars": 2000, "ingest.chunk_max_chars": 1000}},
    )
    assert resp.status_code == 400
    keys = [d["key"] for d in resp.get_json()["details"]]
    assert "ingest.chunk_target_chars" in keys


def test_settings_save_ok(client):
    resp = client.put("/api/settings", json={"values": {"ingest.chunk_target_chars": 900}})
    assert resp.status_code == 200
    body = resp.get_json()["data"]
    assert body["values"]["ingest.chunk_target_chars"] == 900
    assert isinstance(body.get("notes"), list)


def test_task_create_detail_list_and_abort(client):
    """只创建/查看/中止排队任务，不驱动执行器（没有模型、不访问网络）。"""
    resp = client.post(
        "/api/tasks", json={"type": "ingest_document", "params": {"file_id": "file-001"}},
    )
    assert resp.status_code == 201
    task_id = resp.get_json()["data"]["id"]

    detail = client.get(f"/api/tasks/{task_id}").get_json()["data"]
    assert detail["type"] == "ingest_document"
    assert detail["state"] == "QUEUED"
    assert detail["params"] == {"file_id": "file-001"}

    listed = client.get("/api/tasks").get_json()["data"]["items"]
    assert any(item["id"] == task_id for item in listed)

    turns = client.get(f"/api/tasks/{task_id}/turns").get_json()["data"]
    assert turns["count"] == 0 and turns["consistent"] is True

    aborted = client.post(f"/api/tasks/{task_id}/abort")
    assert aborted.status_code == 200
    assert aborted.get_json()["data"]["state"] == "ABORTED"


def test_task_rejects_unknown_type(client):
    resp = client.post("/api/tasks", json={"type": "no_such_type"})
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "BAD_TYPE"


def test_core_plugin_api_smoke(client):
    """核心入口插件的 HTTP 接口可被平台正常路由。"""
    stats = client.get("/api/plugins/kb.entry/stats")
    assert stats.status_code == 200
    body = stats.get_json()
    assert body["success"] is True
    assert body["data"]["items"] == 0

    sources = client.get("/api/plugins/video.entry/sources")
    assert sources.status_code == 200
    assert sources.get_json()["data"]["items"] == []

    assignments = client.get("/api/plugins/tutor.entry/assignments")
    assert assignments.status_code == 200
    assert assignments.get_json()["data"]["items"] == []
