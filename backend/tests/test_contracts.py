"""契约本身的单元测试：不合规的声明必须在这里就被挡住。

这些测试不依赖 Flask、不依赖数据库——契约是纯数据结构，
没有理由让它跑不起来。
"""

from config import constants
from core.contracts.manifest import PluginManifest, from_module
from core.contracts.tool import ToolResult, ToolSpec
from core.errors import code_prefix


# ---------------------------------------------------------------------------
# 工具契约
# ---------------------------------------------------------------------------
def test_tool_spec_ok():
    spec = ToolSpec(
        name="sample_echo",
        description="回显",
        schema={"type": "object"},
        error_codes=["X_1"],
    )
    assert spec.validate() == []


def test_tool_spec_rejects_bad_name():
    spec = ToolSpec(name="Echo Tool", description="回显", schema={}, error_codes=["X_1"])
    problems = spec.validate()
    assert any("name" in p for p in problems)


def test_tool_spec_rejects_missing_error_codes():
    spec = ToolSpec(name="sample_echo", description="回显", schema={})
    assert any("error_codes" in p for p in spec.validate())


def test_tool_spec_rejects_absurd_timeout():
    spec = ToolSpec(
        name="sample_slow", description="很慢", schema={}, error_codes=["X_1"], timeout_ms=999999999
    )
    assert any("timeout_ms" in p for p in spec.validate())


def test_tool_result_summary_and_brief():
    ok = ToolResult.success({"a": 1}, summary="一句话")
    assert ok.brief() == "一句话"
    bad = ToolResult.failure("SAMPLE_EMPTY", "空")
    assert "SAMPLE_EMPTY" in bad.brief()


# ---------------------------------------------------------------------------
# 清单契约
# ---------------------------------------------------------------------------
def _manifest(**over):
    raw = {
        "id": "sample.hello",
        "version": "1.0.0",
        "entries": {"tools": "tools.py:TOOLS"},
    }
    raw.update(over)
    return from_module({"MANIFEST": raw})


def test_manifest_ok():
    assert _manifest().validate() == []


def test_manifest_requires_two_segments():
    assert any("id" in p for p in _manifest(id="hello").validate())


def test_manifest_rejects_reserved_prefix():
    assert any("保留字" in p for p in _manifest(id="core.thing").validate())


def test_manifest_requires_entries():
    assert any("entries" in p for p in _manifest(entries={}).validate())


def test_manifest_rejects_unknown_extension():
    assert any("未知扩展点" in p for p in _manifest(entries={"tool": "a.py:B"}).validate())


def test_manifest_rejects_unknown_top_key():
    import pytest

    with pytest.raises(ValueError):
        from_module({"MANIFEST": {"id": "sample.x", "version": "1.0.0",
                                  "entries": {"tools": "a.py:B"}, "toolz": 1}})


def test_manifest_rejects_bad_target_shape():
    assert any("module.py:ATTR" in p for p in _manifest(entries={"tools": "tools.py"}).validate())


# ---------------------------------------------------------------------------
# 命名空间
# ---------------------------------------------------------------------------
def test_error_code_prefix():
    assert code_prefix("sample.hello") == "SAMPLE_HELLO_"


def test_settings_key_patterns():
    import re

    assert re.match(constants.SETTINGS_KEY_PATTERN, "sample.echo_text")
    assert not re.match(constants.SETTINGS_KEY_PATTERN, "sample")
    assert re.match(constants.SETTINGS_GROUP_PATTERN, "sample")
    assert not re.match(constants.SETTINGS_GROUP_PATTERN, "sample.hello")
