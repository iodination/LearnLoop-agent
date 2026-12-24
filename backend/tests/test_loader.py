"""加载器测试：发现、校验、依赖、半装回滚。

main 已移除示例插件，这里的真实插件断言只针对 W1–W6 核心插件；
合成插件目录（sample.*）只用于校验失败路径。
"""

import pytest

CORE_PLUGIN_IDS = {
    "kb.store", "kb.embed", "kb.search", "kb.qa", "kb.entry",
    "ingest.parse", "ingest.chunk", "ingest.entry",
    "video.fetch", "video.transcribe", "video.entry",
    "tutor.parse", "tutor.plan", "tutor.guide", "tutor.draft", "tutor.entry",
    "review.schedule", "review.weakpoint", "review.entry",
    "insight.stats", "insight.entry",
}


def _states():
    from core import loader

    report = loader.last()
    assert report is not None
    return {r.id: r.state for r in report.plugins}


def test_core_plugins_all_enabled(app):
    states = _states()
    assert set(states) == CORE_PLUGIN_IDS
    assert all(state == "enabled" for state in states.values()), states


def test_tools_registered(app):
    from core.registry import tools as tool_reg

    names = tool_reg.registry().names()
    assert {"kb_search", "kb_ingest_chunks", "video_fetch", "tutor_plan_steps"} <= set(names)
    assert tool_reg.registry().owner_of("kb_search") == "kb.search"
    assert tool_reg.registry().owner_of("video_fetch") == "video.fetch"
    assert not any(name.startswith("demo_") for name in names)


def test_task_type_registered(app):
    from core.registry import tasks as task_reg

    assert set(task_reg.registry().codes()) == {"ingest_document", "tutoring", "video_ingest"}
    assert task_reg.registry().get("ingest_document").owner == "ingest.entry"
    assert task_reg.registry().get("video_ingest").owner == "video.entry"
    assert task_reg.registry().get("tutoring").owner == "tutor.entry"


def test_settings_groups_merged(app):
    from core.registry import settings as settings_reg

    keys = {g["key"] for g in settings_reg.groups()}
    assert {"kb", "ingest", "video", "tutor", "review", "insight"} <= keys
    assert "demo" not in keys and "demofull" not in keys
    assert settings_reg.field_rules()["ingest.chunk_target_chars"]["label"] == "目标块长（字符）"


def test_plugin_table_created(app):
    from infra import db as infra_db

    with app.app_context():
        tables = infra_db.table_names()
        assert "plg_kb_store_item" in tables
        assert "plg_ingest_material" in tables
        assert "plg_video_fetch_source" in tables
        assert "plg_demo_full_note" not in tables


def test_plugin_state_persisted(app):
    from infra.models import PluginState, db

    with app.app_context():
        row = db.session.get(PluginState, "kb.search")
        assert row is not None
        assert row.state == "enabled"


def _write_plugin(plugins, dirname: str, manifest: str, health: bool = True) -> None:
    bad = plugins / dirname
    bad.mkdir(parents=True)
    (bad / "__init__.py").write_text("", encoding="utf-8")
    (bad / "manifest.py").write_text(manifest, encoding="utf-8")
    if health:
        (bad / "health.py").write_text(
            "from core.host import HealthItem\n"
            "ITEMS = [HealthItem(name='x', check=lambda: (True, 'ok'))]\n",
            encoding="utf-8",
        )


def test_dir_name_must_match_plugin_id(tmp_path, monkeypatch):
    """目录名与 id 不一致必须拒绝：这是"复制目录后忘改 id"的典型事故。"""
    plugins = tmp_path / "plugins"
    _write_plugin(
        plugins, "wrong_dir",
        "MANIFEST = {'id': 'sample.wrong', 'version': '1.0.0', "
        "'entries': {'health': 'health.py:ITEMS'}}\n",
    )

    monkeypatch.setenv("MKAP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MKAP_PLUGINS_DIR", str(plugins))

    from core.registry import reset_all

    reset_all()

    from app import create_app

    create_app(start_runner=False)

    from core import loader

    report = loader.last()
    assert report is not None
    assert any(r.state == "failed" and "目录名" in r.reason for r in report.plugins)


def test_manifest_invalid_is_reported(tmp_path, monkeypatch):
    plugins = tmp_path / "plugins"
    _write_plugin(
        plugins, "sample_bad",
        "MANIFEST = {'id': 'sample.bad', 'version': 'not-semver', 'entries': {}}\n",
        health=False,
    )

    monkeypatch.setenv("MKAP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MKAP_PLUGINS_DIR", str(plugins))

    from core.registry import reset_all

    reset_all()

    from app import create_app

    create_app(start_runner=False)

    from core import loader

    report = loader.last()
    assert any(r.state == "failed" for r in report.plugins)


def test_dependency_missing_is_reported(tmp_path, monkeypatch):
    plugins = tmp_path / "plugins"
    _write_plugin(
        plugins, "sample_needy",
        "MANIFEST = {'id': 'sample.needy', 'version': '1.0.0', "
        "'requires': ['not.exists'], 'entries': {'health': 'health.py:ITEMS'}}\n",
    )

    monkeypatch.setenv("MKAP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MKAP_PLUGINS_DIR", str(plugins))

    from core.registry import reset_all

    reset_all()

    from app import create_app

    create_app(start_runner=False)

    from core import loader

    report = loader.last()
    failed = [r for r in report.plugins if r.state == "failed"]
    assert failed and "依赖" in failed[0].reason


def test_disabled_plugin_is_skipped(tmp_path, monkeypatch):
    """写 settings.json 的 plugins.disabled，插件应被标记禁用而不是失败。"""
    import json
    import shutil
    from pathlib import Path

    # 临时插件目录里需要有一个真实核心插件，否则没有被禁用的对象可标记
    backend = Path(__file__).resolve().parents[1]
    plugins = tmp_path / "plugins"
    shutil.copytree(
        backend / "plugins" / "insight_stats", plugins / "insight_stats",
        ignore=shutil.ignore_patterns("__pycache__"),
    )

    data = tmp_path / "data"
    data.mkdir(parents=True)
    (data / "settings.json").write_text(
        json.dumps({"plugins": {"disabled": ["insight.stats"]}}), encoding="utf-8"
    )

    monkeypatch.setenv("MKAP_DATA_DIR", str(data))
    monkeypatch.setenv("MKAP_PLUGINS_DIR", str(plugins))

    from core.registry import reset_all

    reset_all()

    from app import create_app

    create_app(start_runner=False)

    from core import loader

    states = {r.id: r.state for r in loader.last().plugins}
    assert states.get("insight.stats") == "disabled"
