"""用户可调生成预算：设置项默认值、持久化、跨字段校验与两个业务调用点生效。"""

import importlib
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))


def _problems_by_key(problems):
    return {item.get("key") for item in problems}


def _plugin_service(tool_name, suffix):
    from core.registry import tools as tool_reg

    tool = tool_reg.resolve_tool(tool_name)
    assert tool is not None, f"工具 {tool_name} 未注册"
    package = sys.modules[tool.__class__.__module__].__package__
    return importlib.import_module(f"{package}.{suffix}")


def test_generation_budget_settings_defaults_and_user_adjustment(app, client):
    from core.host import get_setting
    from core.registry import settings as settings_reg

    values = settings_reg.values()
    assert values["model.generation_max_tokens"] == 4096
    assert values["model.generation_retry_max_tokens"] == 8192
    fields = {item["key"]: item for item in settings_reg.editable_fields()}
    assert fields["model.generation_max_tokens"]["type"] == "int"
    assert fields["model.generation_retry_max_tokens"]["max"] == 65536
    assert "tokens" in fields["model.generation_max_tokens"]["label"]

    snapshot = settings_reg.snapshot()
    assert snapshot["values"]["model.generation_max_tokens"] == 4096
    assert snapshot["values"]["model.generation_retry_max_tokens"] == 8192

    data, problems, notes = settings_reg.apply_patch({
        "model.generation_max_tokens": 2048,
        "model.generation_retry_max_tokens": 6144,
    })
    assert problems == [], problems
    assert data["values"]["model.generation_max_tokens"] == 2048
    assert data["values"]["model.generation_retry_max_tokens"] == 6144
    assert any("生成预算" in note or "模型网关" in note for note in notes)
    assert get_setting("model.generation_max_tokens") == 2048

    # 新值落盘并同时驱动 tutor.guide 与 kb.qa 的调用预算。
    qa = _plugin_service("kb_ask", "service.qa")
    guide = _plugin_service("tutor_guide", "service.guide")

    assert guide._guide_token_budgets() == (2048, 6144)
    assert qa._qa_token_budgets() == (2048, 6144)

    # 设置接口返回新值，可在设置页直接修改；再次读取保持用户值。
    resp = client.get("/api/settings")
    assert resp.status_code == 200
    payload = resp.get_json()
    shown = payload.get("data", payload)
    assert shown["values"]["model.generation_max_tokens"] == 2048
    assert shown["values"]["model.generation_retry_max_tokens"] == 6144


def test_generation_budget_settings_reject_unsafe_values_without_partial_write(app):
    from core.host import get_setting
    from core.registry import settings as settings_reg

    _, problems, _ = settings_reg.apply_patch({"model.generation_max_tokens": 100})
    assert "model.generation_max_tokens" in _problems_by_key(problems)
    assert get_setting("model.generation_max_tokens") == 4096

    _, problems, _ = settings_reg.apply_patch({"model.generation_retry_max_tokens": 70000})
    assert "model.generation_retry_max_tokens" in _problems_by_key(problems)
    assert get_setting("model.generation_retry_max_tokens") == 8192

    # 重试预算必须 >= 初始预算；非法组合整体拒绝，不能只改一半。
    _, problems, _ = settings_reg.apply_patch({
        "model.generation_max_tokens": 9000,
        "model.generation_retry_max_tokens": 5000,
    })
    assert "model.generation_retry_max_tokens" in _problems_by_key(problems)
    assert get_setting("model.generation_max_tokens") == 4096
    assert get_setting("model.generation_retry_max_tokens") == 8192

    # 合法调低：必须同时提交两个键，新的较低预算才生效。
    _, problems, _ = settings_reg.apply_patch({
        "model.generation_max_tokens": 1024,
        "model.generation_retry_max_tokens": 2048,
    })
    assert problems == []
    assert get_setting("model.generation_max_tokens") == 1024
    assert get_setting("model.generation_retry_max_tokens") == 2048
