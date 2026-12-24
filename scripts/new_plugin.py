"""脚手架：生成一个**最小可运行**的插件骨架。

用法（在 backend 目录下执行）：

    python ../scripts/new_plugin.py team.myplug --owner 张三
    python ../scripts/new_plugin.py team.myplug --owner 张三 --with-api --with-settings --with-task --with-models
    python ../scripts/new_plugin.py team.myplug --dry-run

该脚本存在的目的：新建插件时最易出现以下三类错误——
1) 目录名与 id 不一致（sample.myplug 与 sample_myplug）
   2) 遗漏 entries（插件未加载且无显式报错）
   3) 从其他插件复制后未修改 id / 工具名 / 表名前缀
脚手架保证这三项一次写对，业务逻辑仍需自行实现。
"""

import argparse
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
PLUGINS = BACKEND / "plugins"

ID_PATTERN = re.compile(r"^[a-z][a-z0-9]{0,23}(\.[a-z][a-z0-9]{0,23})+$")


def die(msg: str, code: int = 1):
    print(f"[new_plugin] {msg}", file=sys.stderr)
    raise SystemExit(code)


def snake(plugin_id: str) -> str:
    return plugin_id.replace(".", "_")


def upper(plugin_id: str) -> str:
    return plugin_id.upper().replace(".", "_")


def group_key(plugin_id: str) -> str:
    """设置分组键：取 id 的第二段，去掉非法字符，保证单段小写。"""
    parts = plugin_id.split(".")
    raw = parts[-1]
    key = re.sub(r"[^a-z0-9_]", "", raw.lower())
    return key or "plug"


def write(path: Path, content: str, *, dry: bool) -> None:
    if dry:
        print(f"  [dry-run] 将写入 {path.relative_to(PLUGINS.parent.parent)}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    print(f"  写入 {path.relative_to(PLUGINS.parent.parent)}")


def build(args) -> dict:
    pid = args.plugin_id
    pkg = snake(pid)
    prefix = upper(pid)
    group = group_key(pid)
    tool = f"{pkg.split('_')[-1]}_do"

    manifest = f'''"""插件清单：只写声明，不写逻辑。

目录名必须是插件 id 的下划线形式：{pkg}/
新增扩展点时，注意 entries 的键只能是：
  errors / models / tools / settings / tasks / api / health
"""

MANIFEST = {{
    "id": "{pid}",
    "version": "0.1.0",
    "title": "{args.title or pid}",
    "owner": "{args.owner}",
    "description": "{args.description or '待补充：这个插件解决什么问题'}",
    "domain": "{group}",
    "order": 100,
    "entries": {{
        "health": "health.py:ITEMS",
    }},
}}
'''

    init = f'''"""{pid}：{args.title or pid}。

由 scripts/new_plugin.py 生成。第一件事：把 README 里的"负责什么"写清楚，
否则评审时没人知道这个插件该测什么。
"""
'''

    health = f'''"""健康项：让本插件是否可用出现在 /api/health 里。"""

from core.host import HealthItem


def _check() -> tuple:
    return True, "{pid} 已加载"


ITEMS = [HealthItem(name="{pkg}", check=_check, order=100)]
'''

    readme = f'''# {args.title or pid}

- 插件 id：`{pid}`
- 目录：`backend/plugins/{pkg}/`
- 归属：{args.owner or '待填'}
- 版本：0.1.0

## 负责什么

（一句话说清楚这个插件解决什么问题、给谁用。）

## 用到的扩展点

| 扩展点 | 位置 | 说明 |
| --- | --- | --- |
| health | `health.py:ITEMS` | 加载状态 |

## 配置项

（暂无。有设置项时写在这里，并注明默认值。）

## 依赖

- 平台版本 ≥ 1.0.0
- 其他插件：无

## 已知限制

（写清楚哪些情况不支持，避免验收时被当成缺陷。）
'''

    files = {
        f"{pkg}/__init__.py": init,
        f"{pkg}/manifest.py": manifest,
        f"{pkg}/health.py": health,
        f"{pkg}/README.md": readme,
    }

    if args.with_errors:
        files[f"{pkg}/errors.py"] = f'''"""错误码：前缀必须是 {prefix}_。"""

from core.host import CAT_INPUT, ErrorInfo

ERRORS = {{
    "{prefix}_INVALID": ErrorInfo(CAT_INPUT, "输入不合法，请检查参数"),
}}
'''
        manifest_add_errors = True
    else:
        manifest_add_errors = False

    if args.with_tools:
        files[f"{pkg}/tools.py"] = f'''"""工具：Agent 可调度的最小单元。"""

from core.host import Tool, ToolResult, ToolSpec


class DoTool(Tool):
    spec = ToolSpec(
        name="{tool}",
        description="待补充：什么情况下该调用这个工具",
        schema={{
            "type": "object",
            "properties": {{
                "text": {{"type": "string", "description": "输入文本"}},
            }},
            "required": ["text"],
        }},
        timeout_ms=10000,
        error_codes=["{prefix}_INVALID"],
    )

    def run(self, ctx, **kwargs) -> ToolResult:
        text = str(kwargs.get("text") or "").strip()
        if not text:
            return ToolResult.failure("{prefix}_INVALID", "text 为空")
        return ToolResult.success({{"text": text}}, summary=f"处理 {{len(text)}} 个字符")


TOOLS = [DoTool()]
'''

    if args.with_api:
        files[f"{pkg}/api.py"] = f'''"""接口：路径必须落在 /api/plugins/{pid} 下。"""

from flask import Blueprint

bp = Blueprint("{pkg}_api", __name__, url_prefix="/api/plugins/{pid}")


@bp.get("/ping")
def ping():
    return {{"ok": True, "plugin": "{pid}"}}
'''

    if args.with_settings:
        files[f"{pkg}/settings.py"] = f'''"""设置：声明字段，平台负责渲染、校验、落盘。

注意 defaults 的键必须与 fields 的键完全一致（都是完整键 {group}.xxx）。
"""

from core.host import SettingsContribution, SettingsGroup, get_setting


def _check() -> list:
    value = get_setting("{group}.enabled", False)
    return [{{"name": "{pid} 开关", "ok": True, "detail": f"当前值为 {{value}}"}}]


SETTINGS = SettingsContribution(
    group=SettingsGroup(
        key="{group}",
        label="{args.title or pid}",
        note="由插件 {pid} 声明",
        order=950,
    ),
    fields={{
        "{group}.enabled": {{"type": bool, "label": "启用本插件的高级功能"}},
        "{group}.limit": {{"type": int, "min": 1, "max": 100, "label": "数量上限"}},
    }},
    defaults={{
        "{group}.enabled": False,
        "{group}.limit": 10,
    }},
    check=_check,
)
'''

    if args.with_task:
        files[f"{pkg}/tasks.py"] = f'''"""任务类型：平台据此调度本插件的流程。"""

from core.host import TaskType, final_decision, scripted_decider


def _build_decider(params: dict, registry):
    text = str((params or {{}}).get("text") or "")
    steps = [] if not text else []
    return scripted_decider(steps, final_text="任务完成")


TASKS = [
    TaskType(
        code="{group}_run",
        title="{args.title or pid}",
        description="待补充：这个任务做什么",
        params_schema={{"type": "object", "properties": {{"text": {{"type": "string"}}}}}},
        build_decider=_build_decider,
    )
]
'''

    if args.with_models:
        files[f"{pkg}/models.py"] = f'''"""数据表：表名必须以 plg_{pkg}_ 开头。"""

from core.host import db, new_id, utcnow


class Record(db.Model):
    __tablename__ = "plg_{pkg}_record"

    id = db.Column(db.String(26), primary_key=True, default=new_id)
    body = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=utcnow)


MODELS = (Record,)
'''

    return files, manifest_add_errors


def main() -> None:
    parser = argparse.ArgumentParser(description="生成插件骨架")
    parser.add_argument("plugin_id", help="插件 id，例如 team.myplug")
    parser.add_argument("--title", default="", help="展示名")
    parser.add_argument("--owner", default="", help="归属人（写进 manifest 与 CODEOWNERS 建议）")
    parser.add_argument("--description", default="", help="一句话说明")
    parser.add_argument("--with-errors", action="store_true", help="生成错误码扩展点")
    parser.add_argument("--with-tools", action="store_true", help="生成工具扩展点")
    parser.add_argument("--with-api", action="store_true", help="生成接口扩展点")
    parser.add_argument("--with-settings", action="store_true", help="生成设置扩展点")
    parser.add_argument("--with-task", action="store_true", help="生成任务类型扩展点")
    parser.add_argument("--with-models", action="store_true", help="生成数据表扩展点")
    parser.add_argument("--all", action="store_true", help="以上全要")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不写文件")
    args = parser.parse_args()

    if args.all:
        for flag in ("with_errors", "with_tools", "with_api", "with_settings", "with_task", "with_models"):
            setattr(args, flag, True)

    # 工具会引用自己的错误码，所以有工具就必须有错误码扩展点
    if args.with_tools:
        args.with_errors = True

    if not ID_PATTERN.match(args.plugin_id):
        die("插件 id 必须形如 team.myplug（小写、至少两段、每段 1-24 字符）")

    pkg = snake(args.plugin_id)
    target = PLUGINS / pkg
    if target.exists() and any(target.iterdir()):
        die(f"目录已存在且非空：{target}")

    print(f"[new_plugin] 生成 {args.plugin_id} -> {target}")
    files, _ = build(args)
    for rel, content in files.items():
        write(target / rel, content, dry=args.dry_run)

    if not args.with_api:
        print("\n提示：没有生成接口扩展点（--with-api）。需要对外提供 HTTP 接口时再加。")

    print("\n下一步：")
    print(f"  1. 编辑 backend/plugins/{pkg}/manifest.py 确认 entries")
    print(f"  2. 填 backend/plugins/{pkg}/README.md 的「负责什么」")
    print("  3. 重启后端，看 /api/platform/plugins 里它是否 enabled")
    print("  4. python -m pytest tests/test_boundary.py 确认没有越界 import")


if __name__ == "__main__":
    main()
