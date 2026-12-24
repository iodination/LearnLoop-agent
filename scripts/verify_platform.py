"""一键自检：交付前跑这一条，确保平台能装起来、插件都合规。

    python 基本框架/scripts/verify_platform.py
    python 基本框架/scripts/verify_platform.py --strict   # 有失败插件即返回非零

检查四件事：
  1. 插件目录的依赖边界（越界 import）
  2. 平台能否装配成功（create_app 不启动执行器）
  3. 每个插件是否 enabled，失败原因是什么
  4. 注册表规模与设置分组是否齐全

注意：本脚本会创建一个**临时数据目录**，不会碰真实 data/。
"""

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))


def main() -> int:
    parser = argparse.ArgumentParser(description="平台自检")
    parser.add_argument("--strict", action="store_true", help="有失败插件时返回非零")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    problems: list[str] = []

    # 1) 边界
    from core.boundary import scan_plugin_dir

    boundary = scan_plugin_dir(BACKEND / "plugins")
    if not boundary["ok"]:
        problems.append(f"插件存在 {boundary['total']} 处越界 import")

    # 2) 装配（临时数据目录）
    tmp = tempfile.mkdtemp(prefix="mkapp-verify-")
    os.environ["MKAP_DATA_DIR"] = str(Path(tmp) / "data")
    os.environ["MKAP_PLUGINS_DIR"] = str(BACKEND / "plugins")

    from core.registry import reset_all

    reset_all()

    report_data: dict = {"boundary": boundary}
    try:
        from app import create_app

        application = create_app(start_runner=False)
        from core import loader
        from core.registry import settings as settings_reg
        from core.registry import tasks as task_reg
        from core.registry import tools as tool_reg

        report = loader.last()
        summary = report.summary() if report else {}
        report_data["summary"] = summary
        report_data["plugins"] = report.to_dict()["plugins"] if report else []
        report_data["tools"] = tool_reg.registry().names()
        report_data["task_types"] = task_reg.registry().codes()
        report_data["settings_groups"] = [g["key"] for g in settings_reg.groups()]

        if summary.get("failed"):
            problems.append(f"{summary['failed']} 个插件加载失败")
        if not report_data["tools"]:
            problems.append("没有任何工具注册：请检查 W1–W6 核心插件是否启用")
        if not report_data["task_types"]:
            problems.append("没有任何任务类型注册：任务台将无法提交")

        with application.app_context():
            from infra import db as infra_db

            tables = infra_db.table_names()
        report_data["tables"] = tables
    except Exception as exc:  # noqa: BLE001
        problems.append(f"平台装配失败：{type(exc).__name__}: {exc}")
        report_data["error"] = str(exc)
    finally:
        reset_all()

    report_data["ok"] = not problems
    report_data["problems"] = problems

    if args.json:
        print(json.dumps(report_data, ensure_ascii=False, indent=2))
    else:
        summary = report_data.get("summary", {})
        print("== 平台自检 ==")
        print(f"插件：共 {summary.get('total', 0)} / 启用 {summary.get('enabled', 0)} / "
              f"失败 {summary.get('failed', 0)} / 禁用 {summary.get('disabled', 0)}")
        print(f"工具：{', '.join(report_data.get('tools', [])) or '（无）'}")
        print(f"任务类型：{', '.join(report_data.get('task_types', [])) or '（无）'}")
        print(f"设置分组：{', '.join(report_data.get('settings_groups', [])) or '（无）'}")
        tables = report_data.get("tables", [])
        print(f"数据表：{len(tables)} 张")
        for item in report_data.get("plugins", []):
            if item["state"] != "enabled":
                print(f"  [{item['state']}] {item['id']}：{item['reason']}")
        if problems:
            print("\n未通过：")
            for item in problems:
                print(f"  - {item}")
        else:
            print("\n全部通过。")

    return 1 if (problems and args.strict) else 0


if __name__ == "__main__":
    raise SystemExit(main())
