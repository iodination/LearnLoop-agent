"""DEF-09 设置页本地转写模型选择：只发现已下载模型、无默认、严格校验、不附带/复制权重。"""

import importlib
import sys


def _local_models_module():
    from core.registry import tools as tool_reg

    tool = tool_reg.resolve_tool("video_transcribe")
    assert tool is not None
    pkg = sys.modules[tool.__class__.__module__].__package__
    return importlib.import_module(f"{pkg}.service.local_models")


def _fake_model_dir(path):
    """测试临时目录里的轻量哨兵文件；只验证发现/校验逻辑，绝不是模型权重。"""
    path.mkdir(parents=True, exist_ok=True)
    (path / "model.bin").write_bytes(b"test sentinel, not model weights")
    (path / "config.json").write_text("{}", encoding="utf-8")
    return path


def test_discovers_only_downloaded_local_model_dirs_and_never_selects(app, tmp_path, monkeypatch):
    lm = _local_models_module()
    root = tmp_path / "external_models"
    large = _fake_model_dir(root / "faster-whisper-large-v3")
    base = _fake_model_dir(root / "faster-whisper-base")
    # 非模型目录、嵌套目录、任意文件都不应进入候选。
    (root / "not-a-model").mkdir()
    (root / "not-a-model" / "README.md").write_text("no weight", encoding="utf-8")
    _fake_model_dir(large / "nested")
    monkeypatch.setenv(lm.MODEL_DIRS_ENV, str(root))
    monkeypatch.setattr(lm, "_default_external_roots", lambda: [])
    found = lm.available_local_models()
    assert found == [str(base.resolve()), str(large.resolve())]
    # 发现是只读的，不复制、不删除、不写哨兵目录。
    assert (large / "model.bin").read_bytes() == b"test sentinel, not model weights"
    assert not (tmp_path / "data" / "models").exists()


def test_settings_page_dropdown_lists_models_but_default_value_stays_empty(app, client, tmp_path, monkeypatch):
    lm = _local_models_module()
    root = tmp_path / "downloaded"
    chosen = _fake_model_dir(root / "faster-whisper-large-v3")
    _fake_model_dir(root / "faster-whisper-base")
    (root / "bge-small-zh-v1.5").mkdir()
    monkeypatch.setenv(lm.MODEL_DIRS_ENV, str(root))
    monkeypatch.setattr(lm, "_default_external_roots", lambda: [])

    snap = client.get("/api/settings").get_json()["data"]
    fields = {f["key"]: f for f in snap["fields"]}
    primary = fields["video.whisper_dir"]
    fallback = fields["video.whisper_fallback_dir"]
    assert primary["choices"] == [str((root / "faster-whisper-base").resolve()), str(chosen.resolve())]
    assert fallback["choices"] == primary["choices"]
    assert primary["empty_choice_label"] and fallback["empty_choice_label"]
    # 不做默认：模型已经下载并被发现，但主模型/兜底值仍为空。
    assert snap["values"]["video.whisper_dir"] == ""
    assert snap["values"]["video.whisper_fallback_dir"] == ""
    health = client.get("/api/health").get_json()["checks"]["plugin_items"]["video_transcribe_model"]
    assert health["ok"] is False and "未选择" in health["detail"]

    saved = client.put("/api/settings", json={"values": {"video.whisper_dir": str(chosen)}})
    assert saved.status_code == 200 and saved.get_json()["success"] is True
    data = saved.get_json()["data"]
    assert data["values"]["video.whisper_dir"] == str(chosen.resolve())
    assert any("模型缓存已清空" in n for n in data["notes"])
    health = client.get("/api/health").get_json()["checks"]["plugin_items"]["video_transcribe_model"]
    assert health["ok"] is True and "faster-whisper-large-v3" in health["detail"]


def test_settings_rejects_missing_directory_or_non_model_folder(app, client, tmp_path, monkeypatch):
    lm = _local_models_module()
    root = tmp_path / "downloaded"; _fake_model_dir(root / "valid-model")
    bogus = root / "just-a-folder"; bogus.mkdir()
    monkeypatch.setenv(lm.MODEL_DIRS_ENV, str(root))
    monkeypatch.setattr(lm, "_default_external_roots", lambda: [])

    for bad in (str(root / "missing-model"), str(bogus), str(root / "model.bin")):
        r = client.put("/api/settings", json={"values": {"video.whisper_dir": bad}})
        assert r.status_code == 400, bad
        payload = r.get_json(); assert payload["code"] == "CONFIG_INVALID"
        assert any(item["key"] == "video.whisper_dir" for item in payload["details"]), payload

    # 普通文件夹校验信息应明确要求已下载模型、含 model.bin、项目不附带权重。
    settings_mod = importlib.import_module(lm.__package__.rsplit(".", 1)[0] + ".settings")
    problems = settings_mod.SETTINGS.validate({}, {"video.device": "cpu", "video.compute": "int8", "video.whisper_dir": str(bogus)})
    assert problems and "model.bin" in problems[0]["message"] and "不附带" in problems[0]["message"]
    # 空值仍合法（用户未选择），不会自动回填任何已发现模型。
    cleared = client.put("/api/settings", json={"values": {"video.whisper_dir": ""}})
    assert cleared.status_code == 200 and cleared.get_json()["success"] is True
    snap = client.get("/api/settings").get_json()["data"]
    assert snap["values"]["video.whisper_dir"] == ""
    health = client.get("/api/health").get_json()["checks"]["plugin_items"]["video_transcribe_model"]
    assert health["ok"] is False and "未选择" in health["detail"]
