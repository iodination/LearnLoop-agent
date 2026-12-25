"""应用入口：create_app() 只做装配，不写业务。

**装配顺序是平台契约的一部分**，详见《01 体系结构设计说明》4.1 节，不得随意调换：

  1. 加载插件（发现 → 校验 → 导入模型）   ← 必须早于建表，否则插件表不会创建
  2. 合并插件设置默认值                   ← 必须早于设置接口首次被调用
  3. 初始化数据库并建表                   ← 此时能看见插件声明的表
  4. 插件状态落库（诊断用）
  5. 崩溃恢复扫描                         ← 必须早于执行器启动，否则会取到僵尸任务
  6. 注册蓝图（平台 + 插件）
  7. 启动单线程执行器
  8. 统一错误响应

启动方式：
    cd backend
    python app.py
"""

import logging
import sys
from pathlib import Path

# 允许 `python app.py` 直接运行时把 backend 加入模块搜索路径
sys.path.insert(0, str(Path(__file__).resolve().parent))

from flask import Flask, jsonify  # noqa: E402

from api import register_blueprints, security  # noqa: E402
from config import constants  # noqa: E402
from config.settings import load_settings  # noqa: E402
from core import loader  # noqa: E402
from core.registry import settings as settings_reg  # noqa: E402
from core.registry import tasks as task_reg  # noqa: E402
from core.registry import tools as tool_reg  # noqa: E402
from infra import db as infra_db  # noqa: E402
from infra import state as state_mod  # noqa: E402
from infra.runner import runner  # noqa: E402


def _setup_logging(settings: dict) -> None:
    level = str((settings.get("log") or {}).get("level") or "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)-5s %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )


def _sync_tool_catalog(app) -> None:
    """把当前注册表的工具清单写进 tool 表（契约的持久化登记）。

    失败不阻塞启动：工具表的用途是"给人和脚本看现在有哪些工具"，
    它不影响任何执行路径。
    """
    from core.registry import tools as tool_reg
    from infra.models import ToolRecord, db

    try:
        with app.app_context():
            registry = tool_reg.registry()
            seen: set[str] = set()
            for item in registry.catalog():
                row = db.session.get(ToolRecord, item["name"])
                if row is None:
                    row = ToolRecord(name=item["name"])
                    db.session.add(row)
                row.description = item["description"]
                row.timeout_ms = item["timeout_ms"]
                row.max_retry = item["max_retry"]
                row.owner = item["owner"]
                row.enabled = True
                seen.add(item["name"])
            # 没被任何插件注册的工具标记为停用（不删除：历史轨迹仍引用它）
            for row in db.session.query(ToolRecord).all():
                if row.name not in seen:
                    row.enabled = False
            db.session.commit()
    except Exception as exc:  # noqa: BLE001
        app.logger.warning("工具清单登记失败（不影响运行）：%s", exc)


def create_app(plugins_root: str | None = None, *, start_runner: bool = True) -> Flask:
    app = Flask(__name__)
    app.json.ensure_ascii = False          # 中文不转义，便于调试
    app.json.sort_keys = False

    settings = load_settings()
    _setup_logging(settings)

    # ---- 1) 插件：发现 / 校验 / 导入模型 ----
    root = Path(plugins_root) if plugins_root else None
    report = loader.keep(loader.load_all(root=root))

    # ---- 2) 平台自带设置 + 插件设置默认值合并进白名单 ----
    from core import platform_settings

    platform_problems = platform_settings.bootstrap()
    if platform_problems:
        app.logger.warning("平台设置组注册失败：%s", "; ".join(platform_problems))

    try:
        added = settings_reg.ensure_defaults()
        if added:
            app.logger.info("已补全默认设置：%s", ", ".join(added))
    except Exception as exc:  # noqa: BLE001
        app.logger.warning("默认设置补全失败：%s", exc)

    # ---- 3) 数据库（此时插件表已可被 create_all 看到）----
    infra_db.init_app(app)

    # ---- 4) 插件状态落库 ----
    loader.persist(app, report)

    # ---- 5) 崩溃恢复（必须早于执行器）----
    with app.app_context():
        rolled = state_mod.rollback_interrupted()
        if rolled:
            app.logger.warning(
                "崩溃恢复：%d 个孤儿 RUNNING 任务已标记失败（ORPHAN_RUNNING），可人工续跑",
                len(rolled),
            )

    # ---- 6) 蓝图 ----
    blueprint_problems = register_blueprints(app)
    if blueprint_problems:
        app.logger.warning("有 %d 个插件蓝图注册失败", len(blueprint_problems))
    # SEC-01：本机访问保护（Host 校验 + 会话 Cookie + CSRF 自定义头）。
    security.install(app)

    # ---- 7) 工具清单登记 + 执行器 ----
    _sync_tool_catalog(app)
    if start_runner:
        runner.start(app)

    # ---- 8) 统一错误响应结构 ----
    @app.errorhandler(404)
    def _not_found(_e):
        return jsonify({"success": False, "error": "资源不存在", "code": "NOT_FOUND"}), 404

    @app.errorhandler(405)
    def _method_not_allowed(_e):
        return jsonify({"success": False, "error": "方法不允许", "code": "METHOD_NOT_ALLOWED"}), 405

    @app.errorhandler(Exception)
    def _internal(e):
        app.logger.exception("unhandled error")
        return jsonify({"success": False, "error": f"服务端错误：{e}", "code": "INTERNAL"}), 500

    app.config["MKAPP_SETTINGS"] = settings
    app.config["MKAPP_PLUGIN_REPORT"] = report

    app.logger.info(
        "%s v%s 装配完成：插件 %s，工具 %d，任务类型 %d",
        constants.PLATFORM_NAME,
        constants.VERSION,
        report.summary(),
        len(tool_reg.registry().names()),
        len(task_reg.registry().codes()),
    )
    return app


if __name__ == "__main__":
    # 刻意不在模块级创建 app：模块级副作用会让测试无法构造干净的实例
    # （导入 app.py 就装配一次，测试再 create_app 就会撞上重复注册）。
    application = create_app()
    s = application.config["MKAPP_SETTINGS"]["server"]
    application.run(host=s["host"], port=s["port"], debug=s["debug"], threaded=True)
