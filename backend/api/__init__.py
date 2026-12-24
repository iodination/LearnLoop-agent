"""接入层：蓝图注册。

与 demo 版本的差别：这里不再列"平台有哪几个业务域"。平台只注册自己的
基础设施接口，其余蓝图**全部来自插件注册表**——新增一个带接口的插件，
不需要改本文件（NFR-M1 的第二条判据）。
"""

from api import events, files, platform, security, settings_api, system, task
from core.registry import blueprints as bp_reg

# 平台自用蓝图。插件蓝图名不得与它们相同（预检阶段已拦）。
PLATFORM_BLUEPRINTS = (
    system.bp,
    settings_api.bp,
    task.bp,
    events.bp,
    platform.bp,
    files.bp,
    security.bp,
)

PLATFORM_BLUEPRINT_NAMES = tuple(bp.name for bp in PLATFORM_BLUEPRINTS)


def register_blueprints(app) -> list[str]:
    """注册平台蓝图 + 插件蓝图。返回失败项（插件蓝图出错不影响平台启动）。"""
    problems: list[str] = []

    for bp in PLATFORM_BLUEPRINTS:
        app.register_blueprint(bp)

    for bp in bp_reg.registry().all():
        try:
            app.register_blueprint(bp)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{bp.name}（{bp_reg.registry().owner_of(bp.name)}）：{exc}")
            app.logger.warning("插件蓝图注册失败：%s", problems[-1])

    return problems
