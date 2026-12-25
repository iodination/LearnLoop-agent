"""W4 作业辅导契约测试（对应 工作包/w4_tutor/CONTRACT.md）。

覆盖：
- 5 个插件加载、组 tutor 入口与依赖闭包、设置组 tutor、错误码前缀、5 张表、健康项；
- 作业解析（文本/文档上传/错误码/多模态未配置提示）、列表与详情；
- 步骤规划 + kb_search 知识点关联（空命中不失败、kb 不可用映射错误码）、覆盖自检；
- L1–L4 分级指导（L1 不调模型、L2–L4 模型失败可读、L4 强制标注且 submittable=false）；
- 级别切换留痕与读取、草稿检查（L3+、只返回 problems/questions、只追加不修改）；
- 弱项汇总与 since 过滤；
- tutoring 任务端到端与失败终态。
"""

import importlib
import io
import json
import sys
from types import SimpleNamespace

import pytest

from core.contracts.tool import ToolResult
from core.errors import DomainError, known_codes
from core.registry import settings as settings_reg
from core.registry import tasks as task_reg
from core.registry import tools as tool_reg

_TUTOR_PLUGINS = (
    "tutor.parse",
    "tutor.plan",
    "tutor.guide",
    "tutor.draft",
    "tutor.entry",
)
_TUTOR_TABLES = (
    "plg_tutor_parse_assignment",
    "plg_tutor_plan_step",
    "plg_tutor_plan_web_source",
    "plg_tutor_guide_level_log",
    "plg_tutor_guide_weakpoint",
    "plg_tutor_draft_record",
)


def _plugin_module(tool_name: str, suffix: str):
    tool = tool_reg.resolve_tool(tool_name)
    assert tool is not None, f"工具 {tool_name} 未注册"
    tools_module = sys.modules[tool.__class__.__module__]
    package = tools_module.__package__
    return importlib.import_module(f"{package}.{suffix}")


def _run_tool(app, name: str, **kwargs):
    tool = tool_reg.resolve_tool(name)
    assert tool is not None, f"工具 {name} 未注册"
    with app.app_context():
        return tool.run(ctx=None, **kwargs)


class _ToolProxy:
    def __init__(self, fn):
        self.run = fn


class _FakeKB:
    def __init__(self):
        self.calls = []
        self.hits = []
        self.empty_keywords = ()
        self.fail = None
        # 联网搜索 / 知识库扩充桩
        self.web_results = []
        self.web_calls = []
        self.web_fail = None
        self.ingest_calls = []
        self.ingest_fail = None
        self.lookup_calls = []
        self.lookup_fail = None
        self.web_items = {}
        self.return_web_hits = True
        self._counter = 0

    def run(self, ctx=None, **kwargs):
        self.calls.append(dict(kwargs))
        if self.fail:
            return ToolResult.failure(self.fail[0], self.fail[1])
        query = str(kwargs.get("query") or "")
        if any(keyword in query for keyword in self.empty_keywords):
            if self.web_items and self.return_web_hits:
                hits = [
                    {
                        "item_id": item["item_id"],
                        "provenance": item["provenance"],
                        "score": 0.85,
                        "source_type": item["source_type"],
                        "source_ref": item["source_ref"],
                        "text": "联网来源条目",
                    }
                    for item in self.web_items.values()
                ]
                return ToolResult.success({"hits": hits}, summary=f"命中 {len(hits)} 条")
            return ToolResult.success({"hits": []}, summary="命中 0 条")
        return ToolResult.success({"hits": list(self.hits)}, summary="fake kb")

    def run_web_search(self, query, top_k=None):
        self.web_calls.append({"query": query, "top_k": top_k})
        if self.web_fail:
            raise self.web_fail
        return {"results": list(self.web_results)}

    def run_ingest(self, ctx=None, **kwargs):
        self.ingest_calls.append(dict(kwargs))
        if self.ingest_fail:
            return ToolResult.failure(self.ingest_fail[0], self.ingest_fail[1])
        item_ids = []
        skipped = 0
        material_ref = str(kwargs.get("material_ref") or "")
        for chunk in kwargs.get("chunks") or []:
            provenance = str(chunk.get("provenance") or "")
            if provenance in self.web_items:
                skipped += 1
                continue
            self._counter += 1
            item_id = f"w{self._counter}"
            self.web_items[provenance] = {
                "item_id": item_id,
                "provenance": provenance,
                "source_ref": material_ref,
                "source_type": str(kwargs.get("source_type") or "other"),
            }
            item_ids.append(item_id)
        return ToolResult.success(
            {"indexed": len(item_ids), "item_ids": item_ids, "skipped": skipped},
            summary=f"入库 {len(item_ids)} 条，跳过 {skipped} 条",
        )

    def run_lookup(self, ctx=None, **kwargs):
        self.lookup_calls.append(dict(kwargs))
        if self.lookup_fail:
            return ToolResult.failure(self.lookup_fail[0], self.lookup_fail[1])
        provenances = kwargs.get("provenances")
        source_ref = kwargs.get("source_ref")
        items = []
        for item in self.web_items.values():
            if provenances is not None and item["provenance"] not in provenances:
                continue
            if source_ref is not None and item["source_ref"] != source_ref:
                continue
            items.append(dict(item))
        if provenances is not None:
            order = {str(p): i for i, p in enumerate(provenances)}
            items.sort(key=lambda it: order.get(it["provenance"], 10**9))
        return ToolResult.success({"items": items}, summary=f"查询到 {len(items)} 条")


@pytest.fixture()
def kb_stub(app, monkeypatch):
    planner = _plugin_module("tutor_plan_steps", "service.planner")
    real_resolve = planner.resolve_tool
    stub = _FakeKB()
    ingest_proxy = _ToolProxy(stub.run_ingest)
    lookup_proxy = _ToolProxy(stub.run_lookup)

    def fake_resolve(name):
        if name == "kb_search":
            return stub
        if name == "kb_ingest_chunks":
            return ingest_proxy
        if name == "kb_lookup_items":
            return lookup_proxy
        return real_resolve(name)

    monkeypatch.setattr(planner, "resolve_tool", fake_resolve)
    monkeypatch.setattr(planner, "web_search", stub.run_web_search)
    return stub


@pytest.fixture()
def llm_stub(app, monkeypatch):
    guide = _plugin_module("tutor_guide", "service.guide")
    stub = SimpleNamespace(
        available=True,
        calls=[],
        content="模型生成的示范内容",
        error=None,
    )

    def fake_available():
        return stub.available

    def fake_chat(messages, **kwargs):
        stub.calls.append({"messages": messages, "kwargs": kwargs})
        if stub.error:
            raise RuntimeError(stub.error)
        return {"message": SimpleNamespace(content=stub.content), "total_tokens": 12}

    monkeypatch.setattr(guide, "llm_available", fake_available)
    monkeypatch.setattr(guide, "llm_chat", fake_chat)
    return stub


def _hit(item_id="k1", provenance="mat-1#page=1", score=0.9):
    return {
        "item_id": item_id,
        "text": "知识库原文片段",
        "provenance": provenance,
        "score": score,
        "source_ref": provenance.split("#")[0],
        "source_type": "document",
    }


def _new_assignment(client, text):
    resp = client.post(
        "/api/plugins/tutor.entry/assignments",
        json={"raw_input": text, "raw_kind": "text"},
    )
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()["data"]["assignment_id"]


# ---------------------------------------------------------------------------
# 1. 插件组 / 设置 / 表 / 错误码 / 健康
# ---------------------------------------------------------------------------
def test_plugins_group_settings_tables_errors_health(app, client):
    from core import loader
    from infra import db as infra_db

    report = loader.last().to_dict()
    assert report["summary"]["failed"] == 0
    plugins = {p["id"]: p for p in report["plugins"]}
    for pid in _TUTOR_PLUGINS:
        assert pid in plugins, f"插件 {pid} 未加载"
        assert plugins[pid]["state"] == "enabled", plugins[pid]
        assert plugins[pid]["owner"] == "W4"

    # 组 tutor：入口唯一，依赖闭包覆盖全部成员
    groups = {g["key"]: g for g in report["groups"]}
    tutor_group = groups["tutor"]
    assert tutor_group["entry"] == "tutor.entry"
    assert {m["id"] for m in tutor_group["members"]} == set(_TUTOR_PLUGINS)
    recs = {r.id: r for r in loader.last().plugins}
    assert recs["tutor.entry"].manifest.frontend_entry is True
    for pid in _TUTOR_PLUGINS:
        if pid != "tutor.entry":
            assert not recs[pid].manifest.frontend_entry
    assert set(recs["tutor.plan"].manifest.requires) == {"tutor.parse", "kb.search"}
    assert set(recs["tutor.guide"].manifest.requires) == {"tutor.plan"}
    assert set(recs["tutor.draft"].manifest.requires) == {"tutor.guide"}
    assert set(recs["tutor.entry"].manifest.requires) == {"tutor.guide", "tutor.draft"}

    # 设置组 tutor 由 tutor.parse 唯一声明
    groups_meta = {g["key"]: g for g in settings_reg.groups()}
    assert groups_meta["tutor"]["owner"] == "tutor.parse"
    fields = {f["key"]: f for f in settings_reg.editable_fields()}
    for key in (
        "tutor.default_level",
        "tutor.max_steps",
        "tutor.web_max_results",
        "tutor.multimodal_model",
    ):
        assert key in fields
        assert fields[key]["owner"] == "tutor.parse"
    assert fields["tutor.default_level"]["choices"] == ["L1", "L2", "L3", "L4"]
    snap = client.get("/api/settings").get_json()["data"]["values"]
    assert snap["tutor.default_level"] == "L1"
    assert snap["tutor.max_steps"] == 10
    assert snap["tutor.web_max_results"] == 3
    assert snap["tutor.multimodal_model"] == ""

    # 5 张表均创建
    with app.app_context():
        tables = infra_db.table_names()
    for table in _TUTOR_TABLES:
        assert table in tables, f"表 {table} 未创建"

    # 错误码按插件前缀登记
    codes = known_codes()
    for prefix in (
        "TUTOR_PARSE_",
        "TUTOR_PLAN_",
        "TUTOR_GUIDE_",
        "TUTOR_DRAFT_",
        "TUTOR_ENTRY_",
    ):
        assert any(code.startswith(prefix) for code in codes), prefix

    # 任务类型注册
    assert task_reg.registry().get("tutoring") is not None

    # 健康项
    health = client.get("/api/health").get_json()
    items = health["checks"]["plugin_items"]
    for name in (
        "tutor_parse_ready",
        "tutor_plan_ready",
        "tutor_guide_ready",
        "tutor_draft_ready",
        "tutor_entry_ready",
    ):
        assert name in items, name
        assert items[name]["ok"] is True, items[name]


# ---------------------------------------------------------------------------
# 2. 作业要求解析（文本 / 文档上传 / 错误码 / 多模态未配置）
# ---------------------------------------------------------------------------
def test_parse_text_doc_and_errors(client):
    resp = client.post(
        "/api/plugins/tutor.entry/assignments",
        json={
            "raw_input": "1. 解释牛顿第二定律\n2. 计算滑块加速度\n要求：字数不超过500字",
            "raw_kind": "text",
        },
    )
    assert resp.status_code == 201, resp.get_json()
    payload = resp.get_json()
    assert payload["success"] is True
    data = payload["data"]
    assert data["items"] == ["解释牛顿第二定律", "计算滑块加速度"]
    assert any("字数不超过500字" in c for c in data["constraints"])
    aid = data["assignment_id"]

    detail = client.get(f"/api/plugins/tutor.entry/assignments/{aid}")
    assert detail.status_code == 200
    detail_data = detail.get_json()["data"]
    assert detail_data["id"] == aid
    assert detail_data["assist_level"] == "L1"
    assert detail_data["parsed"]["items"] == data["items"]

    listing = client.get("/api/plugins/tutor.entry/assignments").get_json()["data"]
    assert listing["total"] >= 1
    assert any(item["id"] == aid for item in listing["items"])

    # 空输入
    resp = client.post(
        "/api/plugins/tutor.entry/assignments",
        json={"raw_input": "   ", "raw_kind": "text"},
    )
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "TUTOR_PARSE_EMPTY_INPUT"

    # 非法 raw_kind
    resp = client.post(
        "/api/plugins/tutor.entry/assignments",
        json={"raw_input": "x", "raw_kind": "audio"},
    )
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "TUTOR_PARSE_BAD_INPUT"

    # 截图未配置多模态模型：明确提示改粘贴文字
    resp = client.post(
        "/api/plugins/tutor.entry/assignments",
        json={"raw_input": "", "raw_kind": "image", "file_id": "no-such-file"},
    )
    assert resp.status_code == 503
    assert resp.get_json()["code"] == "TUTOR_PARSE_MULTIMODAL_MISSING"
    assert "粘贴文字" in resp.get_json()["error"]

    # 文档上传（平台 /api/files）后按 file_id 解析
    upload = client.post(
        "/api/files",
        data={
            "file": (
                io.BytesIO("1. 完成实验报告\n2. 回答课后习题\n要求：不少于300字".encode("utf-8")),
                "job.txt",
            )
        },
        content_type="multipart/form-data",
    )
    assert upload.status_code in (200, 201), upload.get_json()
    file_id = upload.get_json()["data"]["id"]
    resp = client.post(
        "/api/plugins/tutor.entry/assignments",
        json={"raw_input": "", "raw_kind": "doc", "file_id": file_id},
    )
    assert resp.status_code == 201, resp.get_json()
    doc_data = resp.get_json()["data"]
    assert "完成实验报告" in doc_data["items"]
    assert any("不少于300字" in c for c in doc_data["constraints"])

    # 文件不存在（*_NOT_FOUND → 404）
    resp = client.post(
        "/api/plugins/tutor.entry/assignments",
        json={"raw_input": "", "raw_kind": "doc", "file_id": "no-such-file"},
    )
    assert resp.status_code == 404
    assert resp.get_json()["code"] == "TUTOR_PARSE_FILE_NOT_FOUND"


# ---------------------------------------------------------------------------
# 3. 步骤规划、知识点关联与覆盖自检
# ---------------------------------------------------------------------------
def test_plan_steps_knowledge_points_and_coverage(client, kb_stub):
    aid = _new_assignment(client, "1. 解释牛顿第二定律\n2. 计算滑块加速度")
    kb_stub.hits = [_hit()]
    kb_stub.empty_keywords = ("滑块",)

    resp = client.post(f"/api/plugins/tutor.entry/assignments/{aid}/plan", json={})
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert [s["seq"] for s in data["steps"]] == [1, 2]
    for step in data["steps"]:
        assert set(step.keys()) == {
            "seq",
            "action",
            "deliverable",
            "knowledge_points",
            "covered",
            "web_sources",
        }
        assert step["action"] and step["deliverable"]
        assert step["web_sources"] == []
    assert data["warnings"] == []
    first, second = data["steps"]
    assert first["covered"] is True
    assert first["knowledge_points"] == [
        {
            "item_id": "k1",
            "provenance": "mat-1#page=1",
            "score": 0.9,
            "source_type": "document",
            "source_ref": "mat-1",
        }
    ]
    # 空命中不失败，标未覆盖，不编造知识点
    assert second["covered"] is False
    assert second["knowledge_points"] == []
    assert second["web_sources"] == []
    assert data["coverage"] == {"covered": 1, "total": 2, "missing": [2]}
    assert [c["query"] for c in kb_stub.calls] == ["解释牛顿第二定律", "计算滑块加速度"]

    # GET steps 与规划结果一致
    got = client.get(f"/api/plugins/tutor.entry/assignments/{aid}/steps")
    assert got.status_code == 200
    got_data = got.get_json()["data"]
    assert got_data["steps"] == data["steps"]
    assert got_data["coverage"] == data["coverage"]

    # kb_search 失败 → TUTOR_PLAN_KB_UNAVAILABLE（capability → 503）
    kb_stub.fail = ("KB_SEARCH_INDEX_EMPTY", "知识库索引为空")
    resp = client.post(f"/api/plugins/tutor.entry/assignments/{aid}/plan", json={})
    assert resp.status_code == 503
    assert resp.get_json()["code"] == "TUTOR_PLAN_KB_UNAVAILABLE"
    kb_stub.fail = None

    # 作业不存在
    resp = client.post("/api/plugins/tutor.entry/assignments/no-such/plan", json={})
    assert resp.status_code == 404
    assert resp.get_json()["code"] == "TUTOR_PLAN_ASSIGNMENT_NOT_FOUND"


# ---------------------------------------------------------------------------
# 4. 分级指导：L1 不调用模型、L2–L4 模型路径、L4 强制标注
# ---------------------------------------------------------------------------
def test_guide_levels_l1_l4_and_llm_errors(client, kb_stub, llm_stub):
    aid = _new_assignment(client, "1. 解释牛顿第二定律\n要求：字数不超过500字")
    kb_stub.hits = [_hit()]
    assert client.post(f"/api/plugins/tutor.entry/assignments/{aid}/plan", json={}).status_code == 200

    # L1：不调用模型，确定性拼装步骤与知识点出处
    resp = client.post(
        f"/api/plugins/tutor.guide/assignments/{aid}/guide", json={"level": "L1"}
    )
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert data["level"] == "L1"
    assert data["submittable"] is True
    assert "未调用模型" in data["content"]
    assert "mat-1#page=1" in data["content"]
    assert "查看步骤拆解" in data["allowed"]
    assert "提交草稿检查" in data["forbidden"]
    assert llm_stub.calls == []

    # L2：模型未配置/不可用 → 可读错误
    llm_stub.available = False
    resp = client.post(
        f"/api/plugins/tutor.guide/assignments/{aid}/guide", json={"level": "L2"}
    )
    assert resp.status_code == 503
    assert resp.get_json()["code"] == "TUTOR_GUIDE_LLM_FAILED"

    # L4：模型生成，submittable=false，系统强制加标注
    llm_stub.available = True
    llm_stub.content = "这是完整的示范解答"
    resp = client.post(
        f"/api/plugins/tutor.guide/assignments/{aid}/guide",
        json={"level": "L4", "step_seq": 1},
    )
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert data["level"] == "L4"
    assert data["submittable"] is False
    assert data["content"].startswith("AI 生成，不可提交")
    assert "这是完整的示范解答" in data["content"]
    assert "查看完整示范解答" in data["allowed"]
    assert "直接提交该内容" in data["forbidden"]
    assert len(llm_stub.calls) == 1

    # 非法级别
    resp = client.post(
        f"/api/plugins/tutor.guide/assignments/{aid}/guide", json={"level": "L9"}
    )
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "TUTOR_GUIDE_BAD_LEVEL"


# ---------------------------------------------------------------------------
# 5. 级别留痕 + 草稿检查（只追加不修改）+ 弱项汇总
# ---------------------------------------------------------------------------
def test_level_log_draft_append_only_and_weakpoints(client, app, kb_stub):
    aid = _new_assignment(client, "1. 解释牛顿第二定律\n2. 计算滑块加速度")
    kb_stub.hits = [_hit()]
    kb_stub.empty_keywords = ("滑块",)
    assert client.post(f"/api/plugins/tutor.entry/assignments/{aid}/plan", json={}).status_code == 200

    # 默认 L1 不能提交草稿检查
    resp = client.post(
        f"/api/plugins/tutor.entry/assignments/{aid}/steps/1/draft",
        json={"body": "草稿内容"},
    )
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "TUTOR_DRAFT_LEVEL_TOO_LOW"

    # 切换到 L3 并留痕
    resp = client.post(
        f"/api/plugins/tutor.guide/assignments/{aid}/level",
        json={"level": "L3", "reason": "开始草稿检查"},
    )
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert data["level"] == "L3"
    assert data["from_level"] == "L1"
    assert data["logged"] is True
    assert data["changed_at"]

    logs_resp = client.get(f"/api/plugins/tutor.guide/assignments/{aid}/levels")
    assert logs_resp.status_code == 200
    logs = logs_resp.get_json()["data"]["logs"]
    assert len(logs) == 1
    assert logs[0]["from_level"] == "L1"
    assert logs[0]["to_level"] == "L3"
    assert logs[0]["reason"] == "开始草稿检查"
    assert logs[0]["changed_at"]

    # 重复切换到同一级别：不写留痕
    resp = client.post(
        f"/api/plugins/tutor.guide/assignments/{aid}/level", json={"level": "L3"}
    )
    assert resp.status_code == 200
    assert resp.get_json()["data"]["logged"] is False
    logs = client.get(f"/api/plugins/tutor.guide/assignments/{aid}/levels").get_json()["data"]["logs"]
    assert len(logs) == 1

    # 空草稿
    resp = client.post(
        f"/api/plugins/tutor.entry/assignments/{aid}/steps/1/draft",
        json={"body": "   "},
    )
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "TUTOR_DRAFT_EMPTY_BODY"

    # 第一次草稿检查：只返回 problems / questions
    resp = client.post(
        f"/api/plugins/tutor.entry/assignments/{aid}/steps/1/draft",
        json={"body": "不知道"},
    )
    assert resp.status_code == 200, resp.get_json()
    first = resp.get_json()["data"]
    assert set(first.keys()) == {"problems", "questions"}
    assert first["problems"] and first["questions"]
    assert not any("改写" in key or "rewrite" in key.lower() for key in first.keys())

    # 第二次检查：追加新记录，不改第一次
    body2 = "牛顿第二定律说明合外力等于质量乘以加速度，公式为 F=ma，可以举例说明。"
    resp = client.post(
        f"/api/plugins/tutor.entry/assignments/{aid}/steps/1/draft",
        json={"body": body2},
    )
    assert resp.status_code == 200, resp.get_json()
    second = resp.get_json()["data"]
    assert set(second.keys()) == {"problems", "questions"}

    rec_res = _run_tool(app, "tutor_draft_list_records", assignment_id=aid)
    assert rec_res.ok, rec_res.to_dict()
    records = rec_res.data["records"]
    assert len(records) == 2
    assert records[0]["body"] == "不知道"
    assert records[0]["feedback"]["problems"] == first["problems"]
    assert records[-1]["body"] == body2
    assert records[-1]["feedback"]["questions"] == second["questions"]

    # 弱项汇总：未覆盖知识点 + 草稿检查问题
    wp_res = _run_tool(app, "tutor_expose_weakpoints")
    assert wp_res.ok, wp_res.to_dict()
    weakpoints = wp_res.data["weakpoints"]
    assert weakpoints
    for item in weakpoints:
        assert set(item.keys()) == {"topic", "severity", "source", "ref", "updated_at"}
        assert item["source"] in ("homework", "review")
        assert item["ref"] and item["updated_at"]
    assert any(
        item["topic"] == "计算滑块加速度" and item["ref"].endswith("#step=2")
        for item in weakpoints
    )
    assert any(
        item["topic"].startswith("草稿内容过短") and item["severity"] == 0.8
        for item in weakpoints
    )
    severities = [item["severity"] for item in weakpoints]
    assert severities == sorted(severities, reverse=True)

    # since 过滤（未来时间应为空）
    future = _run_tool(app, "tutor_expose_weakpoints", since="2999-01-01T00:00:00")
    assert future.ok
    assert future.data["weakpoints"] == []


# ---------------------------------------------------------------------------
# 6. tutoring 任务端到端与失败终态
# ---------------------------------------------------------------------------
def test_tutoring_task_end_to_end_and_failure(client, execute, kb_stub):
    aid = _new_assignment(client, "1. 解释牛顿第二定律\n2. 计算滑块加速度")
    kb_stub.hits = [_hit()]

    resp = client.post(
        "/api/tasks", json={"type": "tutoring", "params": {"assignment_id": aid}}
    )
    assert resp.status_code == 201, resp.get_json()
    task_id = resp.get_json()["data"]["id"]
    result = execute(task_id)
    assert result["state"] == "SUCCEEDED", result

    turns = client.get(f"/api/tasks/{task_id}/turns").get_json()["data"]
    assert [t["tool"] for t in turns["items"]] == ["tutor_plan_steps"]
    assert turns["consistent"] is True
    steps = client.get(f"/api/plugins/tutor.entry/assignments/{aid}/steps").get_json()["data"]["steps"]
    assert len(steps) == 2

    # 工具失败 → 任务 FAILED（决策源不宣布完成）
    kb_stub.fail = ("KB_SEARCH_INDEX_EMPTY", "索引为空")
    resp = client.post(
        "/api/tasks", json={"type": "tutoring", "params": {"assignment_id": aid}}
    )
    assert resp.status_code == 201, resp.get_json()
    task_id2 = resp.get_json()["data"]["id"]
    execute(task_id2)
    task = client.get(f"/api/tasks/{task_id2}").get_json()["data"]
    assert task["state"] == "FAILED"


# ---------------------------------------------------------------------------
# 7. 作业级双开关、空命中联网搜索与知识库扩充、来源标注
# ---------------------------------------------------------------------------
def _set_options(client, aid, web_search_enabled, kb_expand_enabled):
    return client.post(
        f"/api/plugins/tutor.entry/assignments/{aid}/options",
        json={
            "web_search_enabled": web_search_enabled,
            "kb_expand_enabled": kb_expand_enabled,
        },
    )


def _web_result(url, title="示例页面", snippet="示例摘要"):
    return {
        "title": title,
        "url": url,
        "snippet": snippet,
        "summary": "",
        "published_at": "2026-12-17",
    }


def test_assignment_options_two_switches_default_off_and_persist(client):
    aid = _new_assignment(client, "1. 联网题")
    detail = client.get(f"/api/plugins/tutor.entry/assignments/{aid}").get_json()["data"]
    assert detail["web_search_enabled"] is False
    assert detail["kb_expand_enabled"] is False

    resp = _set_options(client, aid, True, False)
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert data == {
        "assignment_id": aid,
        "web_search_enabled": True,
        "kb_expand_enabled": False,
    }
    detail = client.get(f"/api/plugins/tutor.entry/assignments/{aid}").get_json()["data"]
    assert detail["web_search_enabled"] is True
    assert detail["kb_expand_enabled"] is False

    # 另一个作业保持默认关闭（按作业保存）
    other = _new_assignment(client, "1. 另一道题")
    other_detail = client.get(f"/api/plugins/tutor.entry/assignments/{other}").get_json()["data"]
    assert other_detail["web_search_enabled"] is False
    assert other_detail["kb_expand_enabled"] is False

    # 参数校验
    resp = client.post(
        f"/api/plugins/tutor.entry/assignments/{aid}/options",
        json={"web_search_enabled": True},
    )
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "TUTOR_ENTRY_BAD_PARAMS"
    resp = client.post(
        f"/api/plugins/tutor.entry/assignments/{aid}/options",
        json={"web_search_enabled": "yes", "kb_expand_enabled": False},
    )
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "TUTOR_ENTRY_BAD_PARAMS"
    resp = _set_options(client, "no-such-assignment", True, True)
    assert resp.status_code == 404
    assert resp.get_json()["code"] == "TUTOR_PARSE_ASSIGNMENT_NOT_FOUND"


def test_web_search_reference_only_when_kb_expand_off(client, kb_stub):
    aid = _new_assignment(client, "1. 联网题")
    kb_stub.empty_keywords = ("联网题",)
    kb_stub.web_results = [
        _web_result("https://example.com/a", title="参考A"),
        _web_result("https://example.com/b", title="参考B"),
    ]
    assert _set_options(client, aid, True, False).status_code == 200

    resp = client.post(f"/api/plugins/tutor.entry/assignments/{aid}/plan", json={})
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert data["warnings"] == []
    step = data["steps"][0]
    assert step["covered"] is True
    assert step["knowledge_points"] == []
    assert [w["url"] for w in step["web_sources"]] == [
        "https://example.com/a",
        "https://example.com/b",
    ]
    for src in step["web_sources"]:
        assert src["status"] == "reference"
        assert src["provenance"] == ""
        assert src["kb_item_id"] == ""
        assert src["title"] and src["snippet"]
    assert data["coverage"] == {"covered": 1, "total": 1, "missing": []}
    assert kb_stub.web_calls == [{"query": "联网题", "top_k": 3}]
    assert kb_stub.ingest_calls == []
    assert kb_stub.lookup_calls == []

    # 刷新后 GET steps 仍带联网参考来源
    got = client.get(f"/api/plugins/tutor.entry/assignments/{aid}/steps").get_json()["data"]
    assert got["steps"][0]["web_sources"] == step["web_sources"]


def test_kb_expand_requires_web_search_enabled(client, kb_stub):
    aid = _new_assignment(client, "1. 联网题")
    kb_stub.empty_keywords = ("联网题",)
    kb_stub.web_results = [_web_result("https://example.com/a")]
    assert _set_options(client, aid, False, True).status_code == 200

    resp = client.post(f"/api/plugins/tutor.entry/assignments/{aid}/plan", json={})
    assert resp.status_code == 200, resp.get_json()
    step = resp.get_json()["data"]["steps"][0]
    assert step["covered"] is False
    assert step["web_sources"] == []
    assert kb_stub.web_calls == []
    assert kb_stub.ingest_calls == []


def test_web_search_and_kb_expand_ingest_with_source_annotation(client, kb_stub):
    aid = _new_assignment(client, "1. 联网题")
    kb_stub.empty_keywords = ("联网题",)
    kb_stub.web_results = [
        _web_result("https://example.com/a", title="参考A", snippet="内容A"),
        _web_result("https://example.com/b", title="参考B", snippet="内容B"),
    ]
    assert _set_options(client, aid, True, True).status_code == 200

    resp = client.post(f"/api/plugins/tutor.entry/assignments/{aid}/plan", json={})
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    assert data["warnings"] == []
    step = data["steps"][0]
    assert step["covered"] is True
    assert len(step["web_sources"]) == 2
    for src in step["web_sources"]:
        assert src["status"] == "indexed"
        assert src["kb_item_id"]
        assert src["provenance"].endswith(f"#url={src['url']}")
        assert src["provenance"].startswith("web-")
        ref = src["provenance"].split("#", 1)[0]
        assert len(ref) == 20
        assert src["provenance"] == f"{ref}#url={src['url']}"

    # 每个 URL 单独调用一次 kb_ingest_chunks（source_type=other、W1 来源约定）
    assert len(kb_stub.ingest_calls) == 2
    for call in kb_stub.ingest_calls:
        assert call["source_type"] == "other"
        assert call["material_ref"].startswith("web-")
        assert len(call["chunks"]) == 1
        assert call["chunks"][0]["provenance"].startswith(call["material_ref"] + "#url=")
        assert call["chunks"][0]["text"].strip()

    # 入库后的知识点带来源标注与真实相似度
    assert len(step["knowledge_points"]) == 2
    for kp in step["knowledge_points"]:
        assert set(kp.keys()) == {
            "item_id",
            "provenance",
            "score",
            "source_type",
            "source_ref",
        }
        assert kp["source_type"] == "other"
        assert kp["source_ref"] == kp["provenance"].split("#", 1)[0]
        assert kp["provenance"].startswith(kp["source_ref"] + "#url=")
        assert kp["score"] == 0.85

    # L1 指导里也能显示联网来源（不调用模型）
    guide = client.post(
        f"/api/plugins/tutor.guide/assignments/{aid}/guide", json={"level": "L1"}
    )
    assert guide.status_code == 200, guide.get_json()
    assert "https://example.com/a" in guide.get_json()["data"]["content"]

    got = client.get(f"/api/plugins/tutor.entry/assignments/{aid}/steps").get_json()["data"]
    assert got["steps"][0]["web_sources"] == step["web_sources"]


def test_kb_expand_reuses_existing_item_via_lookup(client, kb_stub):
    aid = _new_assignment(client, "1. 联网题")
    kb_stub.empty_keywords = ("联网题",)
    kb_stub.web_results = [_web_result("https://example.com/a", title="参考A")]
    # 模拟知识库检索空命中，但来源条目已存在（min_score 过滤/幂等复用场景）
    kb_stub.return_web_hits = False
    from plugins.tutor_plan.service import rules as plan_rules

    material_ref, provenance = plan_rules.web_provenance("https://example.com/a")
    kb_stub.web_items[provenance] = {
        "item_id": "existing-1",
        "provenance": provenance,
        "source_ref": material_ref,
        "source_type": "other",
    }
    assert _set_options(client, aid, True, True).status_code == 200

    resp = client.post(f"/api/plugins/tutor.entry/assignments/{aid}/plan", json={})
    assert resp.status_code == 200, resp.get_json()
    step = resp.get_json()["data"]["steps"][0]
    assert step["web_sources"][0]["status"] == "existing"
    assert step["web_sources"][0]["kb_item_id"] == "existing-1"
    assert kb_stub.ingest_calls == []
    assert kb_stub.lookup_calls and "provenances" in kb_stub.lookup_calls[0]
    assert step["knowledge_points"] == [
        {
            "item_id": "existing-1",
            "provenance": provenance,
            "score": 0.0,
            "source_type": "other",
            "source_ref": material_ref,
        }
    ]


def test_web_search_handles_empty_kb_index_when_enabled(client, kb_stub):
    aid = _new_assignment(client, "1. 联网题")
    kb_stub.empty_keywords = ()
    kb_stub.fail = ("KB_SEARCH_INDEX_EMPTY", "知识库索引为空")
    kb_stub.web_results = [_web_result("https://example.com/a", title="参考A")]
    assert _set_options(client, aid, True, True).status_code == 200

    resp = client.post(f"/api/plugins/tutor.entry/assignments/{aid}/plan", json={})
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    step = data["steps"][0]
    assert step["covered"] is True
    assert step["web_sources"][0]["status"] == "indexed"
    assert step["knowledge_points"][0]["source_type"] == "other"
    assert len(kb_stub.ingest_calls) == 1

    # 未开联网开关时保持原有错误码语义
    other = _new_assignment(client, "1. 联网题")
    resp = client.post(f"/api/plugins/tutor.entry/assignments/{other}/plan", json={})
    assert resp.status_code == 503
    assert resp.get_json()["code"] == "TUTOR_PLAN_KB_UNAVAILABLE"


def test_web_search_failure_degrades_with_warning(client, kb_stub):
    aid = _new_assignment(client, "1. 联网题")
    kb_stub.empty_keywords = ("联网题",)
    kb_stub.web_fail = DomainError("WEB_SEARCH_UNAVAILABLE", "联网搜索未开启")
    assert _set_options(client, aid, True, True).status_code == 200

    resp = client.post(f"/api/plugins/tutor.entry/assignments/{aid}/plan", json={})
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    step = data["steps"][0]
    assert step["covered"] is False
    assert step["knowledge_points"] == []
    assert step["web_sources"] == []
    assert data["warnings"]
    assert "TUTOR_PLAN_WEB_SEARCH_FAILED" in " ".join(data["warnings"])
    assert "WEB_SEARCH_UNAVAILABLE" in " ".join(data["warnings"])


def test_kb_expand_failure_keeps_web_reference_and_warns(client, kb_stub):
    aid = _new_assignment(client, "1. 联网题")
    kb_stub.empty_keywords = ("联网题",)
    kb_stub.web_results = [_web_result("https://example.com/a", title="参考A")]
    kb_stub.ingest_fail = ("KB_EMBED_FAILED", "向量模型未配置")
    assert _set_options(client, aid, True, True).status_code == 200

    resp = client.post(f"/api/plugins/tutor.entry/assignments/{aid}/plan", json={})
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    step = data["steps"][0]
    assert step["covered"] is True
    assert step["knowledge_points"] == []
    assert len(step["web_sources"]) == 1
    assert step["web_sources"][0]["status"] == "failed"
    assert "KB_EMBED_FAILED" in step["web_sources"][0]["error"]
    assert "TUTOR_PLAN_KB_EXPAND_FAILED" in " ".join(data["warnings"])


def test_too_long_web_url_not_ingested(client, kb_stub):
    aid = _new_assignment(client, "1. 联网题")
    kb_stub.empty_keywords = ("联网题",)
    long_url = "https://example.com/" + "a" * 520
    kb_stub.web_results = [_web_result(long_url, title="超长链接")]
    assert _set_options(client, aid, True, True).status_code == 200

    resp = client.post(f"/api/plugins/tutor.entry/assignments/{aid}/plan", json={})
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()["data"]
    step = data["steps"][0]
    assert step["covered"] is True
    assert step["knowledge_points"] == []
    assert step["web_sources"][0]["status"] == "failed"
    assert "512" in step["web_sources"][0]["error"]
    assert kb_stub.ingest_calls == []
    assert "TUTOR_PLAN_KB_EXPAND_FAILED" in " ".join(data["warnings"])


def test_assignment_option_columns_lazy_migration(app, client):
    """旧库缺开关列时：首次读写自动 ALTER 补列，旧作业默认关闭。"""
    from core.host import db
    from sqlalchemy import text

    aid = _new_assignment(client, "1. 迁移题")
    with app.app_context():
        db.session.execute(
            text("ALTER TABLE plg_tutor_parse_assignment DROP COLUMN web_search_enabled")
        )
        db.session.execute(
            text("ALTER TABLE plg_tutor_parse_assignment DROP COLUMN kb_expand_enabled")
        )
        db.session.commit()

    detail = client.get(f"/api/plugins/tutor.entry/assignments/{aid}")
    assert detail.status_code == 200, detail.get_json()
    data = detail.get_json()["data"]
    assert data["web_search_enabled"] is False
    assert data["kb_expand_enabled"] is False

    resp = _set_options(client, aid, True, True)
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["data"]["web_search_enabled"] is True
    assert resp.get_json()["data"]["kb_expand_enabled"] is True


def test_structured_assignment_plan_keeps_only_real_requirements_and_never_truncates(client, kb_stub):
    pasted = (
        "题目描述\n公园门票规定\nDate: 2026-11-01 | Version: 1.0\nTable of Contents\n"
        "一、题目来源\n二、题目原文\n三、补充约定\n四、作业要求\n五、票种与优惠\n"
        "一、题目来源\n项\t内容\n题目编号\tExercise-4\n题目名称\t公园门票规定\n"
        "二、题目原文\n编号\t规定\nR1\t身高 1.2m 以下的儿童免票；\nR2\t在校学生半票。\n"
        "三、补充约定\n编号\t约定\nC1\t儿童指小于等于 14 岁；\n"
        "四、作业要求\n"
        "1.  结合等价类划分和边界值分析法，设计测试用例。\n"
        "2.  严格遵守题目给定的规定，不得自行增删优惠条款。\n"
        "3.  输入因素按年龄、身高、身份三个维度划分。\n"
        "五、票种与优惠\n票种\t含义\n免票\t不收取门票费用\n半票\t按全票价格的一半收取\n"
    )
    resp = client.post(
        "/api/plugins/tutor.entry/assignments",
        json={"raw_input": pasted, "raw_kind": "text"},
    )
    assert resp.status_code == 201, resp.get_json()
    data = resp.get_json()["data"]
    assert data["items"] == [
        "结合等价类划分和边界值分析法，设计测试用例",
        "输入因素按年龄、身高、身份三个维度划分",
    ]
    assert data["constraints"] == ["严格遵守题目给定的规定，不得自行增删优惠条款"]
    aid = data["assignment_id"]
    detail = client.get(f"/api/plugins/tutor.entry/assignments/{aid}").get_json()["data"]
    assert detail["title"] == "公园门票规定"
    assert detail["parsed"]["parser_version"] >= 2
    assert detail["parsed"]["is_current"] is True
    assert any("R1" in x and "免票" in x for x in detail["parsed"]["reference"])

    kb_stub.hits = [_hit()]
    planned = client.post(f"/api/plugins/tutor.entry/assignments/{aid}/plan", json={})
    assert planned.status_code == 200, planned.get_json()
    plan = planned.get_json()["data"]
    assert [s["action"] for s in plan["steps"]] == data["items"]
    assert len(plan["steps"]) == 2
    assert plan["coverage"]["total"] == 2
    assert plan["requirement_coverage"]["complete"] is True
    assert plan["requirement_coverage"]["covered"] == plan["requirement_coverage"]["total"] == 2
    assert plan["requirement_coverage"]["missing"] == []
    assert plan["requirement_coverage"]["truncated"] is False
    got = client.get(f"/api/plugins/tutor.entry/assignments/{aid}/steps").get_json()["data"]
    assert got["requirement_coverage"] == plan["requirement_coverage"]

    # 核心要求多于默认 max_steps=10：全部保留并提示，不产生看似满分的截断计划。
    many = "\n".join(f"{i}. 完成第{i}项核心任务" for i in range(1, 13))
    many_id = _new_assignment(client, many)
    planned_many = client.post(
        f"/api/plugins/tutor.entry/assignments/{many_id}/plan", json={}
    ).get_json()["data"]
    assert len(planned_many["steps"]) == 12
    assert [s["action"] for s in planned_many["steps"]] == [
        f"完成第{i}项核心任务" for i in range(1, 13)
    ]
    assert planned_many["requirement_coverage"]["complete"] is True
    assert planned_many["requirement_coverage"]["total"] == 12
    assert planned_many["coverage"]["total"] == 12
    assert any("全部保留" in w for w in planned_many["warnings"])
