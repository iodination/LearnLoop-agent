"""边界扫描测试：核心插件自己必须守规矩。

该测试不仅用于确认当前无违规，更用于保证**示例代码不传播错误用法**：
若参考实现直接 `from infra.models import db`，后续插件将普遍效仿。
"""

from pathlib import Path

from core import boundary

PLUGINS = Path(__file__).resolve().parents[1] / "plugins"


def test_plugins_respect_boundary():
    report = boundary.scan_plugin_dir(PLUGINS)
    assert report["ok"] is True, report


def test_scanner_catches_infra_import(tmp_path):
    f = tmp_path / "bad.py"
    f.write_text("from infra.models import db\n", encoding="utf-8")
    violations = boundary.scan_file(f)
    assert violations and "平台内部模块" in violations[0].reason


def test_scanner_catches_core_internal(tmp_path):
    f = tmp_path / "bad.py"
    f.write_text("from core.registry import tools\n", encoding="utf-8")
    violations = boundary.scan_file(f)
    assert violations


def test_scanner_allows_host_and_contracts(tmp_path):
    f = tmp_path / "ok.py"
    f.write_text(
        "from core.host import ToolResult\n"
        "from core.contracts.tool import ToolSpec\n"
        "from .service import x\n"
        "import json\n",
        encoding="utf-8",
    )
    assert boundary.scan_file(f) == []


def test_scanner_catches_absolute_plugin_import(tmp_path):
    f = tmp_path / "bad.py"
    f.write_text("from plugins.some_core.tools import TOOLS\n", encoding="utf-8")
    violations = boundary.scan_file(f)
    assert violations and "相对导入" in violations[0].reason
