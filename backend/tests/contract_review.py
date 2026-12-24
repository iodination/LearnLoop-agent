"""W5 复习契约测试。"""
import json
from datetime import datetime, timedelta

from core import loader
from core.host import db
from core.registry import settings
from .test_contract_kb import _ingest, _plugin_module, _run, stub_encoder  # noqa: F401
from .test_contract_tutor import _new_assignment

ROOT = "/api/plugins/review"


def test_group_and_defaults(client):
    report = loader.last()
    plugins = {r.id: r for r in report.plugins if r.id.startswith("review.")}
    assert set(plugins) == {"review.schedule", "review.weakpoint", "review.entry"}
    assert all(record.state == "enabled" for record in plugins.values())
    groups = client.get("/api/platform/groups").json["data"]["items"]
    assert next(group for group in groups if group["key"] == "review")["entry"] == "review.entry"
    assert settings.values()["review.daily_limit"] == 20
    assert settings.values()["review.interval_start"] == 1


def test_add_mark_due_and_history(app, client, stub_encoder, monkeypatch):
    assert _ingest(app).ok
    with app.app_context():
        hits = _run("kb_search", query="苹果").data["hits"]
        item = hits[0]
        other = next(row for row in _run("kb_store_list_items").data["items"] if row["id"] != item["item_id"])
        clock = datetime(2026, 11, 1, 10, 0)
        schedule = _plugin_module("review_due", "schedule")
        monkeypatch.setattr(schedule, "utcnow", lambda: clock)
        assert not settings.apply_patch({"review.daily_limit": 1})[1]

    body = {"item_id": item["item_id"]}
    row = client.post(ROOT + "/items", json=body).json["data"]
    assert client.post(ROOT + "/items", json=body).json["data"]["id"] == row["id"]
    assert client.get(ROOT + "/items").json["data"]["items"][0]["item"]["provenance"] == item["provenance"]
    mark = ROOT + "/items/" + row["id"] + "/mark"

    with app.app_context():
        due = _run("review_due", limit=1).data["items"][0]
        assert set(due) == {"id", "item_id", "due_at", "interval_days", "ease"}
        assert due["id"] == row["id"]

    assert client.post(mark, json={"remembered": "false"}).status_code == 400
    first = client.post(mark, json={"remembered": True}).json["data"]
    assert first["interval_days"] == 1
    assert first["due_at"] == "2026-11-02T10:00:00+00:00"
    assert client.post(mark, json={"remembered": False}).json["data"] == first
    extra = client.post(ROOT + "/items", json={"item_id": other["id"]}).json["data"]
    assert client.get(ROOT + "/items").json["data"]["items"] == []
    assert client.get(ROOT + "/items?view=all").json["data"]["total"] == 2
    assert client.get(ROOT + "/items?view=history").json["data"]["items"][0]["remembered"] is True

    clock += timedelta(days=1)
    assert client.get(ROOT + "/items").json["data"]["items"][0]["id"] == extra["id"]
    with app.app_context():
        assert not settings.apply_patch({"review.daily_limit": 2})[1]
    second = client.post(mark, json={"remembered": True}).json["data"]
    assert second["interval_days"] > first["interval_days"]
    clock += timedelta(days=second["interval_days"])
    third = client.post(mark, json={"remembered": False}).json["data"]
    assert third["interval_days"] == 1
    assert third["ease"] < second["ease"]
    recent = client.get(ROOT + "/items?view=history").json["data"]["items"][0]
    assert recent["remembered"] is False and recent["lapses"] == 1


def test_review_errors(client):
    assert client.get(ROOT + "/items?limit=0").status_code == 400
    assert client.get(ROOT + "/items?view=other").status_code == 400
    assert client.post(ROOT + "/items", json={"item_id": "missing"}).json["code"] == "REVIEW_ITEM_NOT_FOUND"
    assert client.post(ROOT + "/items/missing/mark", json={"remembered": False}).status_code == 404


def test_weakpoints_read_w4_and_keep_provenance(app, client):
    assignment_id = _new_assignment(client, "将 3 米换算成厘米。")
    ref = f"{assignment_id}#step=2"
    with app.app_context():
        for topic, severity in (("分式", 0.4), ("单位换算", 0.9)):
            result = _run("tutor_guide_record_weakpoint", topic=topic, severity=severity,
                          assignment_id=assignment_id, source="homework", ref=ref)
            assert result.ok, result
    data = client.get(ROOT + "/weakpoints").json["data"]
    assert data["available"]
    assert [row["topic"] for row in data["items"]] == ["单位换算", "分式"]
    assert all(row["ref"] == ref for row in data["items"])
    client.get(ROOT + "/weakpoints")
    with app.app_context():
        assert db.session.execute(db.text("SELECT count(*) FROM plg_review_weakpoint")).scalar() == 2


def test_review_loads_without_w4(tmp_path, monkeypatch):
    from app import create_app
    from core.registry import reset_all
    from .conftest import BACKEND

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "settings.json").write_text(json.dumps({"plugins": {"disabled": [
        "tutor.parse", "tutor.plan", "tutor.guide", "tutor.draft", "tutor.entry",
    ]}}), encoding="utf-8")
    monkeypatch.setenv("MKAP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("MKAP_PLUGINS_DIR", str(BACKEND / "plugins"))
    reset_all()
    try:
        app = create_app(start_runner=False)
        app.config.update(TESTING=True)   # 与 conftest 的 app 夹具一致：测试客户端免本机会话校验
        client = app.test_client()
        assert client.get(ROOT + "/items").status_code == 200
        assert client.get(ROOT + "/weakpoints").json["data"] == {
            "available": False, "items": [], "reason": "作业辅导依赖未就绪",
        }
    finally:
        reset_all()
