"""W3 视频知识化契约测试（对应 工作包/w3_video/CONTRACT.md）。

覆盖：
- 3 个插件加载、组 video 入口与依赖闭包、设置组 video、错误码目录、两张表；
- video_fetch / video_transcribe 的工具契约字段与错误码（下载与模型使用确定性桩）；
- video_ingest 任务端到端（抓取→转写→分块→kb_ingest_chunks），以及四段工具轨迹；
- 低质量显式标记且不入库；模型目录缺失健康项不可用、来源显式失败、不崩溃；
- 4 条 HTTP 接口（统一响应结构、状态映射、非阻塞提交、删除冲突）；
- 长音频转写分批断点续跑（单次工具调用不超时）。

真实 faster-whisper 模型由 `tests/test_video_real_model.py`（默认 skip）与手工验收覆盖。
"""

import importlib
import io
import json
import math
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.errors import known_codes
from core.registry import settings as settings_reg
from core.registry import tasks as task_reg
from core.registry import tools as tool_reg

_LEXICON = ("苹果", "香蕉", "量子", "物理")
_DIM = len(_LEXICON)


def _plugin_package(tool_name: str) -> str:
    tool = tool_reg.resolve_tool(tool_name)
    assert tool is not None, f"工具 {tool_name} 未注册"
    tools_module = sys.modules[tool.__class__.__module__]
    return tools_module.__package__


def _plugin_module(tool_name: str, suffix: str):
    return importlib.import_module(f"{_plugin_package(tool_name)}.{suffix}")


def _run(tool_name: str, **kwargs):
    tool = tool_reg.resolve_tool(tool_name)
    assert tool is not None, f"工具 {tool_name} 未注册"
    return tool.run(ctx=None, **kwargs)


def _vec(text: str) -> list:
    values = [1.0 if word in text else 0.0 for word in _LEXICON]
    norm = math.sqrt(sum(v * v for v in values)) or 1.0
    return [v / norm for v in values]


def _fake_encode_documents(texts):
    return [_vec(str(t)) for t in texts], _DIM, "fake-model"


def _fake_encode_query(text):
    return _vec(str(text)), _DIM, "fake-model"


@pytest.fixture()
def stub_encoder(app, monkeypatch):
    enc = _plugin_module("kb_ingest_chunks", "service.encoder")
    monkeypatch.setattr(enc, "encode_documents", _fake_encode_documents)
    monkeypatch.setattr(enc, "encode_query", _fake_encode_query)
    monkeypatch.setattr(enc, "encoder_dim", lambda: _DIM)
    monkeypatch.setattr(enc, "current_model_label", lambda: "fake-model")
    monkeypatch.setattr(enc, "check_model_ready", lambda: (True, "桩模型就绪"))
    return enc


@pytest.fixture()
def fetch_stub(app, monkeypatch, tmp_path):
    """替换 video_fetch 的下载与时长探测，避免真实网络与媒体依赖。"""
    fetcher = _plugin_module("video_fetch", "service.fetcher")
    stub = SimpleNamespace()
    stub.duration = 120.0
    stub.probe_value = 70.0
    stub.download_calls = 0
    stub.fetch_mod = fetcher

    def fake_download(url):
        stub.download_calls += 1
        folder = tmp_path / f"dl_{stub.download_calls}"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / "audio.mp4"
        target.write_bytes(b"fake-media-bytes")
        return {
            "path": target,
            "title": "测试视频",
            "duration": float(stub.duration),
            "tmpdir": str(folder),
        }

    monkeypatch.setattr(fetcher, "download_url", fake_download)
    monkeypatch.setattr(fetcher, "probe_duration", lambda path: float(stub.probe_value))
    return stub


@pytest.fixture()
def transcribe_stub(app, monkeypatch, fetch_stub):
    """替换 faster-whisper 模型加载/推理与音频切片，返回确定性段落。"""
    stub = fetch_stub
    tpackage = _plugin_package("video_transcribe")
    whisper_mod = importlib.import_module(f"{tpackage}.service.whisper")
    audio_mod = importlib.import_module(f"{tpackage}.service.audio")
    quality_mod = importlib.import_module(f"{tpackage}.service.quality")
    settings_mod = importlib.import_module(f"{tpackage}.settings")

    stub.whisper_mod = whisper_mod
    stub.audio_mod = audio_mod
    stub.quality_mod = quality_mod
    stub.settings_mod = settings_mod
    stub.tpackage = tpackage
    stub.transcribe_calls = []
    stub.segment_specs = [
        (10.0, 20.0, "苹果是一种常见的水果，富含维生素和膳食纤维。", 0.95, -0.2),
        (25.0, 35.0, "香蕉是黄色的水果，热量较高但营养丰富。", 0.94, -0.25),
        (40.0, 50.0, "量子力学研究微观粒子的运动规律。", 0.92, -0.3),
    ]

    def default_impl(audio_path, handle, offset, language="zh", soft_deadline_sec=400.0):
        stub.transcribe_calls.append(float(offset))
        segments = []
        for index, (start, end, text, prob, logprob) in enumerate(stub.segment_specs, start=1):
            segments.append(quality_mod.RawSegment(
                index=index,
                start=offset + float(start),
                end=offset + float(end),
                text=text,
                probability=float(prob),
                avg_logprob=float(logprob),
                no_speech_prob=0.01,
                compression_ratio=1.1,
            ))
        last_end = max([float(s[1]) for s in stub.segment_specs] or [0.0])
        return segments, {"ended_early": False, "last_end": last_end, "language": "zh"}

    stub.transcribe_impl = default_impl

    def fake_transcribe(audio_path, handle, offset, language="zh", soft_deadline_sec=400.0):
        return stub.transcribe_impl(
            audio_path, handle, offset, language, soft_deadline_sec=soft_deadline_sec
        )

    handle = whisper_mod.ModelHandle(
        model=object(), model_dir="stub", device="cpu", compute_type="int8",
        cached=True, warnings=[],
    )
    stub.handle = handle
    monkeypatch.setattr(whisper_mod, "load_with_fallback", lambda force_cpu=False: stub.handle)
    monkeypatch.setattr(whisper_mod, "transcribe_audio", fake_transcribe)

    def fake_extract(src, start, dur, out):
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_bytes(b"RIFF" + b"\x00" * 44)
        return out

    monkeypatch.setattr(audio_mod, "extract_window", fake_extract)
    return stub


# ---------------------------------------------------------------------------
# 1. 平台装配与契约登记
# ---------------------------------------------------------------------------
def test_video_plugins_loaded_and_contract_registered(app, client):
    from core import loader

    report = loader.last()
    by_id = {r.id: r for r in report.plugins}
    for pid in ("video.fetch", "video.transcribe", "video.entry"):
        assert by_id[pid].state == "enabled", (pid, by_id[pid].reason)
        assert by_id[pid].manifest.group == "video"
    assert by_id["video.entry"].manifest.frontend_entry is True
    assert by_id["video.transcribe"].manifest.requires == ("video.fetch",)
    assert {"video.transcribe", "kb.store", "kb.embed"} <= set(
        by_id["video.entry"].manifest.requires
    )

    # 对外工具与归属
    assert tool_reg.registry().owner_of("video_fetch") == "video.fetch"
    assert tool_reg.registry().owner_of("video_transcribe") == "video.transcribe"
    assert tool_reg.registry().owner_of("video_chunk") == "video.transcribe"
    assert task_reg.registry().get("video_ingest") is not None
    assert task_reg.registry().get("video_ingest").owner == "video.entry"

    # 设置组 video 由 video.transcribe 声明全部 6 个字段
    groups = {g["key"]: g for g in settings_reg.groups()}
    assert groups["video"]["owner"] == "video.transcribe"
    rules = settings_reg.field_rules()
    assert set(rules) >= {
        "video.whisper_dir", "video.whisper_fallback_dir", "video.device",
        "video.compute", "video.language", "video.max_duration_minutes",
    }

    # 错误码目录（按插件前缀）
    codes = known_codes()
    for code in (
        "VIDEO_FETCH_BAD_INPUT", "VIDEO_FETCH_FAILED", "VIDEO_FETCH_TOO_LONG",
        "VIDEO_FETCH_NOT_FOUND", "VIDEO_FETCH_DEPENDENCY_MISSING", "VIDEO_FETCH_DB_FAILED",
        "VIDEO_TRANSCRIBE_BAD_INPUT", "VIDEO_TRANSCRIBE_MODEL_MISSING",
        "VIDEO_TRANSCRIBE_DEPENDENCY_MISSING", "VIDEO_TRANSCRIBE_FAILED",
        "VIDEO_TRANSCRIBE_LOW_QUALITY", "VIDEO_TRANSCRIBE_DB_FAILED",
        "VIDEO_ENTRY_BAD_PARAMS", "VIDEO_ENTRY_NOT_FOUND", "VIDEO_ENTRY_STATE_CONFLICT",
    ):
        assert code in codes, code
    assert "VIDEO_BAD_INPUT" not in codes and "VIDEO_LOW_QUALITY" not in codes

    # 两张表
    with app.app_context():
        from infra import db as infra_db

        tables = infra_db.table_names()
    assert "plg_video_fetch_source" in tables
    assert "plg_video_fetch_segment" in tables

    # 组视图
    payload = client.get("/api/platform/plugins").get_json()
    assert payload["success"] is True
    group = next((g for g in payload["data"]["groups"] if g["key"] == "video"), None)
    assert group is not None
    assert group["entry"] == "video.entry"
    assert {m["id"] for m in group["members"]} == {
        "video.fetch", "video.transcribe", "video.entry"
    }

    # 健康项：模型目录默认空 → 模型健康项不可用且给出可读指引
    health = client.get("/api/health").get_json()
    items = health["checks"]["plugin_items"]
    for name in ("video_fetch", "video_transcribe_model", "video_transcribe_deps", "video_entry_api"):
        assert name in items, name
    model_item = items["video_transcribe_model"]
    assert model_item["ok"] is False
    assert "video.whisper_dir" in model_item["detail"]


# ---------------------------------------------------------------------------
# 2. video_fetch：输入校验、下载桩、时长上限、本地文件
# ---------------------------------------------------------------------------
def test_video_fetch_url_file_and_errors(app, client, fetch_stub):
    # 非法输入
    with app.app_context():
        for kwargs in ({}, {"url": "https://a.com/v", "file_id": "x"},
                       {"url": "ftp://a.com/v"}):
            res = _run("video_fetch", **kwargs)
            assert not res.ok
            assert res.error_code == "VIDEO_FETCH_BAD_INPUT", (kwargs, res.to_dict())

        ok_url = _run("video_fetch", url="https://example.com/v/1")
        assert ok_url.ok, ok_url.to_dict()
        data = ok_url.data
        assert set(data) == {"source_id", "title", "duration", "local_path"}
        assert data["title"] == "测试视频"
        assert data["duration"] == 120.0
        assert Path(data["local_path"]).is_file()
        assert fetch_stub.download_calls == 1

        source = _run("video_fetch_get_source", source_id=data["source_id"]).data
        assert source["state"] == "fetched"
        assert source["url"] == "https://example.com/v/1"
        assert source["file_id"]

        # 时长上限
        fetch_stub.duration = 999999.0
        too_long = _run("video_fetch", url="https://example.com/v/long")
        assert not too_long.ok
        assert too_long.error_code == "VIDEO_FETCH_TOO_LONG"
        failed = _run("video_fetch_list_sources", limit=10, offset=0).data["items"][0]
        assert failed["state"] == "failed"
        assert failed["error_code"] == "VIDEO_FETCH_TOO_LONG"
        fetch_stub.duration = 120.0

        # 本地文件（平台上传 + file_id）
        upload = client.post(
            "/api/files",
            data={"file": (io.BytesIO(b"fake-local-media"), "clip.mp4")},
            content_type="multipart/form-data",
        )
        assert upload.status_code == 201, upload.get_json()
        file_id = upload.get_json()["data"]["id"]
        fetch_stub.probe_value = 70.0
        ok_file = _run("video_fetch", file_id=file_id)
        assert ok_file.ok, ok_file.to_dict()
        assert ok_file.data["duration"] == 70.0
        assert "clip.mp4" in ok_file.data["title"]
        assert Path(ok_file.data["local_path"]).is_file()


# ---------------------------------------------------------------------------
# 3. video_transcribe：分批断点续跑与幂等返回
# ---------------------------------------------------------------------------
def test_transcribe_batches_checkpoint_and_idempotent(app, client, monkeypatch, fetch_stub, transcribe_stub):
    stub = transcribe_stub
    upload = client.post(
        "/api/files",
        data={"file": (io.BytesIO(b"fake-local-media"), "clip.mp4")},
        content_type="multipart/form-data",
    )
    file_id = upload.get_json()["data"]["id"]
    fetch_stub.probe_value = 70.0

    with app.app_context():
        fetched = _run("video_fetch", file_id=file_id)
        assert fetched.ok
        source_id = fetched.data["source_id"]

        # 强制 CPU 配置：首个时间窗为 60 秒音频，70 秒素材需要两批
        monkeypatch_cfg = {
            "whisper_dir": "", "fallback_dir": "", "device": "cpu",
            "compute": "int8", "language": "zh",
        }
        monkeypatch.setattr(stub.whisper_mod, "current_config", lambda: dict(monkeypatch_cfg))

        def batch_impl(audio_path, handle, offset, language="zh", soft_deadline_sec=400.0):
            stub.transcribe_calls.append(float(offset))
            if offset < 60:
                specs = [
                    (5.0, 15.0, "苹果是一种常见的水果，富含维生素和膳食纤维。"),
                    (20.0, 30.0, "香蕉是黄色的水果，热量较高但营养丰富。"),
                ]
            else:
                specs = [(2.0, 8.0, "量子力学研究微观粒子的运动规律。")]
            segs = [
                stub.quality_mod.RawSegment(
                    index=i, start=offset + s, end=offset + e, text=text,
                    probability=0.95, avg_logprob=-0.2, no_speech_prob=0.01,
                    compression_ratio=1.1,
                )
                for i, (s, e, text) in enumerate(specs, start=1)
            ]
            return segs, {
                "ended_early": False,
                "last_end": max((e for _, e, _ in specs), default=0.0),
                "language": "zh",
            }

        stub.transcribe_impl = batch_impl

        first = _run("video_transcribe", source_id=source_id)
        assert first.ok, first.to_dict()
        assert first.data["done"] is False
        assert first.data["cursor"] == 60.0
        assert first.data["quality"] == "unknown"
        assert len(first.data["segments"]) == 2
        mid = _run("video_fetch_get_source", source_id=source_id).data
        assert mid["transcribe_done"] is False and mid["transcribe_cursor"] == 60.0
        assert mid["state"] == "transcribing"

        second = _run("video_transcribe", source_id=source_id)
        assert second.ok, second.to_dict()
        assert second.data["done"] is True
        assert second.data["cursor"] == 70.0
        assert second.data["quality"] == "ok"
        assert len(second.data["segments"]) == 1
        done = _run("video_fetch_get_source", source_id=source_id).data
        assert done["transcribe_done"] is True
        assert done["state"] == "transcribed"
        segments = _run("video_fetch_segments", source_id=source_id).data["items"]
        assert len(segments) == 3
        assert [s["seq"] for s in segments] == [1, 2, 3]

        # 已完成后的重复调用：幂等返回已保留段落
        again = _run("video_transcribe", source_id=source_id)
        assert again.ok and again.data["done"] is True
        assert len(again.data["segments"]) == 3
        assert stub.transcribe_calls == [0.0, 60.0]


# ---------------------------------------------------------------------------
# 4. 端到端任务：抓取 → 转写 → 分块 → 入库 → 可检索
# ---------------------------------------------------------------------------
def test_video_ingest_task_end_to_end_and_search(app, client, execute, fetch_stub, transcribe_stub, stub_encoder):
    resp = client.post(
        "/api/plugins/video.entry/sources",
        json={"url": "https://example.com/v/e2e"},
    )
    assert resp.status_code == 202, resp.get_json()
    payload = resp.get_json()
    assert payload["success"] is True
    created = payload["data"]
    assert set(created) == {"source_id", "task_id", "state"}
    source_id, task_id = created["source_id"], created["task_id"]
    assert created["state"] == "queued"

    # 非阻塞：任务已入队但尚未执行
    task = client.get(f"/api/tasks/{task_id}").get_json()["data"]
    assert task["state"] == "QUEUED"

    result = execute(task_id)
    assert result["state"] == "SUCCEEDED", result

    # 四段工具回合均在任务轨迹中，顺序正确、结果成功
    turns = client.get(f"/api/tasks/{task_id}/turns").get_json()["data"]
    tools = [item["tool"] for item in turns["items"]]
    assert tools == ["video_fetch", "video_transcribe", "video_chunk", "kb_ingest_chunks"]
    assert all(item["outcome"] == "ok" for item in turns["items"])
    assert turns["consistent"] is True

    detail = client.get(f"/api/plugins/video.entry/sources/{source_id}").get_json()
    assert detail["success"] is True
    data = detail["data"]
    assert data["state"] == "succeeded"
    assert data["quality"] == "ok"
    assert data["error_code"] == ""
    assert data["indexed_count"] == 1
    assert data["chunks_count"] == 1
    assert data["duration"] == 120.0
    assert data["task"]["state"] == "SUCCEEDED"
    assert len(data["segments"]) == 3
    first_seg = data["segments"][0]
    assert set(first_seg) >= {
        "id", "seq", "text", "start_sec", "end_sec", "confidence", "low_confidence"
    }
    assert first_seg["text"].startswith("苹果")
    assert first_seg["low_confidence"] is False

    # provenance 格式：<source_id>#t=<起>-<止>
    with app.app_context():
        chunks = _run("video_fetch_chunks_batch", source_id=source_id, cursor=0, limit=30).data
        assert chunks["total"] == 1
        provenance = chunks["chunks"][0]["provenance"]
        assert re.match(rf"^{re.escape(source_id)}#t=\d+-\d+$", provenance), provenance

        # 知识库可检索到该文本
        found = _run("kb_search", query="苹果")
        assert found.ok, found.to_dict()
        hits = found.data["hits"]
        assert hits
        hit = hits[0]
        assert "苹果" in hit["text"]
        assert hit["provenance"] == provenance
        assert hit["source_ref"] == source_id
        assert hit["source_type"] == "video"


# ---------------------------------------------------------------------------
# 5. 模型目录缺失：来源显式失败、健康项不可用、接口可读（不崩溃）
# ---------------------------------------------------------------------------
def test_task_model_missing_degrades_readably(app, client, execute, fetch_stub):
    resp = client.post(
        "/api/plugins/video.entry/sources",
        json={"url": "https://example.com/v/model-missing"},
    )
    assert resp.status_code == 202
    source_id = resp.get_json()["data"]["source_id"]
    task_id = resp.get_json()["data"]["task_id"]

    execute(task_id)
    task = client.get(f"/api/tasks/{task_id}").get_json()["data"]
    assert task["state"] == "FAILED"
    assert "VIDEO_TRANSCRIBE_MODEL_MISSING" in (task.get("result") or {}).get("summary", "")

    detail = client.get(f"/api/plugins/video.entry/sources/{source_id}")
    assert detail.status_code == 200
    data = detail.get_json()["data"]
    assert data["state"] == "failed"
    assert data["error_code"] == "VIDEO_TRANSCRIBE_MODEL_MISSING"
    assert any("video.whisper_dir" in w for w in data["warnings"])

    health = client.get("/api/health").get_json()
    item = health["checks"]["plugin_items"]["video_transcribe_model"]
    assert item["ok"] is False
    assert "video.whisper_dir" in item["detail"] or "whisper_fallback_dir" in item["detail"]


# ---------------------------------------------------------------------------
# 6. 低质量：显式标记、保留段落、不入库
# ---------------------------------------------------------------------------
def test_task_low_quality_marked_and_not_ingested(app, client, execute, fetch_stub, transcribe_stub, stub_encoder):
    stub = transcribe_stub
    stub.duration = 60.0
    stub.segment_specs = [
        (2.0, 8.0, "这一段语音识别置信度偏低但文字内容仍然保留下来。", 0.2, -0.2),
        (10.0, 16.0, "另外一段同样置信度偏低，界面应当高亮并给出降级说明。", 0.2, -0.2),
        (20.0, 26.0, "第三段置信度也偏低，这样可以稳定触发低质量判定阈值。", 0.2, -0.2),
        (30.0, 36.0, "最后一段内容置信度不足，任务应停止写入知识库条目。", 0.2, -0.2),
    ]
    resp = client.post(
        "/api/plugins/video.entry/sources",
        json={"url": "https://example.com/v/low"},
    )
    assert resp.status_code == 202
    created = resp.get_json()["data"]
    execute(created["task_id"])

    detail = client.get(f"/api/plugins/video.entry/sources/{created['source_id']}").get_json()["data"]
    assert detail["state"] == "low_quality"
    assert detail["quality"] == "low"
    assert detail["error_code"] == "VIDEO_TRANSCRIBE_LOW_QUALITY"
    assert any("低置信度段占" in w for w in detail["warnings"])
    assert len(detail["segments"]) == 4
    assert all(seg["low_confidence"] for seg in detail["segments"])
    assert detail["chunks_count"] == 0
    assert detail["indexed_count"] == 0
    assert detail["task"]["state"] == "FAILED"

    with app.app_context():
        stats = _run("kb_store_stats")
        assert stats.ok and stats.data["items"] == 0


# ---------------------------------------------------------------------------
# 7. HTTP 接口：参数校验、列表/详情/删除、任务运行中冲突
# ---------------------------------------------------------------------------
def test_http_sources_crud_validation_and_conflict(app, client):
    empty = client.get("/api/plugins/video.entry/sources").get_json()
    assert empty["success"] is True
    assert empty["data"]["items"] == [] and empty["data"]["total"] == 0

    for bad in (
        {},
        {"url": "https://example.com/v", "file_id": "x"},
        {"url": "ftp://example.com/v"},
        {"url": 123},
        {"file_id": "not-a-valid-file-id"},
    ):
        r = client.post("/api/plugins/video.entry/sources", json=bad)
        assert r.status_code == 400, (bad, r.get_json())
        assert r.get_json()["code"] == "VIDEO_ENTRY_BAD_PARAMS"

    for query in ({"limit": "0"}, {"limit": "abc"}, {"offset": "-1"}, {"limit": "101"}):
        r = client.get("/api/plugins/video.entry/sources", query_string=query)
        assert r.status_code == 400
        assert r.get_json()["code"] == "VIDEO_ENTRY_BAD_PARAMS"

    # 直接创建来源（无任务）→ 列表 / 详情 / 删除
    with app.app_context():
        created = _run("video_fetch_create_source", url="https://example.com/v/direct").data
    sid = created["id"]

    listing = client.get("/api/plugins/video.entry/sources").get_json()["data"]
    assert listing["total"] == 1 and listing["items"][0]["id"] == sid
    detail = client.get(f"/api/plugins/video.entry/sources/{sid}")
    assert detail.status_code == 200
    d = detail.get_json()["data"]
    assert d["id"] == sid and d["segments"] == [] and d["task"] is None

    deleted = client.delete(f"/api/plugins/video.entry/sources/{sid}")
    assert deleted.status_code == 200
    assert deleted.get_json()["data"]["deleted"] is True
    missing = client.get(f"/api/plugins/video.entry/sources/{sid}")
    assert missing.status_code == 404
    assert missing.get_json()["code"] == "VIDEO_ENTRY_NOT_FOUND"
    assert client.delete(f"/api/plugins/video.entry/sources/{sid}").status_code == 404

    # 创建任务后（QUEUED）不允许删除
    queued = client.post(
        "/api/plugins/video.entry/sources", json={"url": "https://example.com/v/q"}
    )
    assert queued.status_code == 202
    qsid = queued.get_json()["data"]["source_id"]
    conflict = client.delete(f"/api/plugins/video.entry/sources/{qsid}")
    assert conflict.status_code == 409
    assert conflict.get_json()["code"] == "VIDEO_ENTRY_STATE_CONFLICT"


# ---------------------------------------------------------------------------
# 8. 设置 check / on_change / validate
# ---------------------------------------------------------------------------
def test_video_settings_check_and_on_change(app):
    settings_mod = _plugin_module("video_transcribe", "settings")
    results = settings_mod.SETTINGS.check()
    by_name = {item["name"]: item for item in results}
    assert "转写模型" in by_name
    assert by_name["转写模型"]["ok"] is False
    assert "video.whisper_dir" in by_name["转写模型"]["detail"]
    notes = settings_mod.SETTINGS.on_change({"video.whisper_dir": "/tmp/model"})
    assert notes and any("模型缓存" in n for n in notes)
    problems = settings_mod.SETTINGS.validate(
        {}, {"video.device": "cpu", "video.compute": "float16"}
    )
    assert problems and problems[0]["key"] == "video.compute"


# ---------------------------------------------------------------------------
# 9. DEF-04 回归：失败任务续跑要真正重新抓取，而不是重放旧错误
# ---------------------------------------------------------------------------
def test_failed_fetch_resume_really_retries_and_succeeds(
    app, client, execute, fetch_stub, transcribe_stub, stub_encoder, monkeypatch
):
    fetcher = fetch_stub.fetch_mod
    real_download = fetcher.download_url
    attempts = {"count": 0}

    def flaky_download(url):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise fetcher.FetchError("VIDEO_FETCH_FAILED", "模拟首次抓取失败（网络抖动）")
        return real_download(url)

    monkeypatch.setattr(fetcher, "download_url", flaky_download)
    resp = client.post(
        "/api/plugins/video.entry/sources",
        json={"url": "https://example.com/v/retry"},
    )
    assert resp.status_code == 202
    created = resp.get_json()["data"]
    source_id, task_id = created["source_id"], created["task_id"]

    first = execute(task_id)
    assert first["state"] == "FAILED"
    assert attempts["count"] == 1
    failed = client.get(f"/api/plugins/video.entry/sources/{source_id}").get_json()["data"]
    assert failed["state"] == "failed"
    assert failed["error_code"] == "VIDEO_FETCH_FAILED"
    assert "模拟首次抓取失败" in " ".join(failed["warnings"])

    resumed = client.post(f"/api/tasks/{task_id}/resume")
    assert resumed.status_code == 200, resumed.get_json()
    assert resumed.get_json()["data"]["state"] == "QUEUED"

    second = execute(task_id)
    assert second["state"] == "SUCCEEDED", second
    # 必须发生第二次真实下载调用；仅重新入队/立刻重放旧错误都会让此断言失败。
    assert attempts["count"] == 2
    ok = client.get(f"/api/plugins/video.entry/sources/{source_id}").get_json()["data"]
    assert ok["state"] == "succeeded"
    assert ok["error_code"] == "" and ok["warnings"] == []
    assert ok["task"]["state"] == "SUCCEEDED"
    assert not ok["task"]["error_code"]
    assert ok["indexed_count"] == 1 and ok["chunks_count"] == 1
    stats = ok["stats"]
    assert stats["attempt"] == 2 and stats["retry_count"] == 1
    assert stats["last_retry_phase"] == "fetch"
    history = stats["failure_history"]
    assert len(history) == 1
    assert history[0]["attempt"] == 1
    assert history[0]["error_code"] == "VIDEO_FETCH_FAILED"
    assert "模拟首次抓取失败" in history[0]["detail"]


def test_failed_fetch_resume_second_failure_keeps_turns_and_failed_dashboard(
    app, client, execute, fetch_stub, transcribe_stub, stub_encoder, monkeypatch
):
    fetcher = fetch_stub.fetch_mod
    attempts = {"count": 0}

    def always_fail(url):
        attempts["count"] += 1
        raise fetcher.FetchError(
            "VIDEO_FETCH_FAILED", f"模拟第 {attempts['count']} 次抓取失败"
        )

    monkeypatch.setattr(fetcher, "download_url", always_fail)
    resp = client.post(
        "/api/plugins/video.entry/sources",
        json={"url": "https://example.com/v/retry-twice"},
    )
    assert resp.status_code == 202
    created = resp.get_json()["data"]
    source_id, task_id = created["source_id"], created["task_id"]

    assert execute(task_id)["state"] == "FAILED"
    first_turns = client.get(f"/api/tasks/{task_id}/turns").get_json()["data"]
    assert [(t["seq"], t["tool"], t["outcome"]) for t in first_turns["items"]] == [
        (1, "video_fetch", "failed")
    ]

    resumed = client.post(f"/api/tasks/{task_id}/resume")
    assert resumed.status_code == 200, resumed.get_json()
    second = execute(task_id)
    assert second["state"] == "FAILED", second
    assert attempts["count"] == 2

    # 第二次失败回合必须落在 seq=2；旧轨迹保留且任务不能停在 RUNNING。
    turns = client.get(f"/api/tasks/{task_id}/turns").get_json()["data"]
    assert [(t["seq"], t["tool"], t["outcome"]) for t in turns["items"]] == [
        (1, "video_fetch", "failed"),
        (2, "video_fetch", "failed"),
    ]
    assert turns["consistent"] is True
    task = client.get(f"/api/tasks/{task_id}").get_json()["data"]
    assert task["state"] == "FAILED"
    assert task["error_code"] == "DECIDE_ERROR"
    assert task["finished_at"]
    assert task["step_count"] == 2
    assert "模拟第 2 次抓取失败" in (task.get("result") or {}).get("summary", "")
    source = client.get(f"/api/plugins/video.entry/sources/{source_id}").get_json()["data"]
    assert source["state"] == "failed"
    assert source["error_code"] == "VIDEO_FETCH_FAILED"
    assert source["stats"]["attempt"] == 2
    assert source["stats"]["retry_count"] == 1
    assert "模拟第 2 次抓取失败" in " ".join(source["warnings"])
    assert "模拟第 1 次抓取失败" in source["stats"]["failure_history"][0]["detail"]

    stats = client.get("/api/plugins/insight/stats").get_json()["data"]
    assert stats["tasks"]["by_state"] == {"FAILED": 1}
    assert stats["tasks"]["success_rate"] == 0.0
    assert stats["failures"] == [{"code": "DECIDE_ERROR", "count": 1}]
    tools = {item["name"]: item for item in stats["tools"]}
    assert tools["video_fetch"]["calls"] == 2
    assert tools["video_fetch"]["failed"] == 2


def test_real_download_url_uses_platform_workdir_without_mkdtemp(app, tmp_path, monkeypatch):
    """ENV-02：真实 download_url 路径把 yt-dlp 输出放进受控目录，不碰系统 TEMP。"""
    import tempfile
    import types

    fetcher = _plugin_module("video_fetch", "service.fetcher")
    monkeypatch.delenv("MKAP_VIDEO_WORK_DIR", raising=False)
    monkeypatch.delenv("MKAP_WORK_DIR", raising=False)

    def forbidden_mkdtemp(*_args, **_kwargs):
        raise AssertionError("video_fetch 不得再依赖 tempfile.mkdtemp")

    monkeypatch.setattr(tempfile, "mkdtemp", forbidden_mkdtemp)
    seen = {}

    class FakeYDL:
        def __init__(self, options):
            self.options = options
            self.home = Path(options["paths"]["home"])
            seen["home"] = self.home
            seen["outtmpl"] = options["outtmpl"]

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def extract_info(self, url, download=True):
            assert download is True and url == "https://example.com/v/workdir"
            target = self.home / "audio.mp4"
            target.write_bytes(b"fake-audio-in-controlled-workdir")
            return {
                "title": "受控目录测试视频",
                "duration": 12.0,
                "requested_downloads": [{"filepath": str(target)}],
            }

        def prepare_filename(self, _info):
            return str(self.home / "audio.mp4")

    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=FakeYDL))
    downloaded = fetcher.download_url("https://example.com/v/workdir")
    expected_root = (tmp_path / "data" / "work" / "video").resolve()
    assert seen["home"].resolve().parent == expected_root
    assert seen["home"].name.startswith("fetch-")
    assert downloaded["tmpdir"] == str(seen["home"].resolve())
    assert Path(downloaded["path"]).read_bytes() == b"fake-audio-in-controlled-workdir"
    assert downloaded["title"] == "受控目录测试视频"
    import shutil
    shutil.rmtree(downloaded["tmpdir"], ignore_errors=True)
