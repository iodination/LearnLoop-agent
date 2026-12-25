"""Host API：插件**唯一**允许使用的平台能力面。

插件与平台的关系是"客户与服务"：插件请求能力，平台负责实现与演进。
所以插件里出现 `from infra...`、`from agent...`、`from domains...` 一律是错误，
`scripts/check_boundaries.py` 会在 CI 里把它拦下来。

允许插件 import 的，只有这两类：

    core.contracts.*   —— 契约（数据结构定义）
    core.host          —— 能力（本文件）

这样做换来三件事：
  1. 内核重构不需要改插件（只要 Host API 不变）；
  2. 插件能做什么是**可枚举**的，评审时一眼能看完；
  3. 越权访问不留"先例"，避免一个人 import 了 infra，后面所有人都跟着 import。
"""

import logging

from config.settings import load_settings
from core.contracts.api import HealthItem
from core.contracts.manifest import PluginManifest
from core.contracts.plugin_settings import (
    RESERVED_GROUPS,
    SettingsContribution,
    SettingsGroup,
)
from core.contracts.task import TaskType
from core.contracts.tool import Tool, ToolResult, ToolSpec
from core.errors import (
    CAT_CAPABILITY,
    CAT_INPUT,
    CAT_INTERNAL,
    CAT_QUALITY,
    CATEGORY_META,
    DomainError,
    ErrorInfo,
    register_catalog,
)
from infra.models import db

__all__ = [
    # 契约
    "CAT_CAPABILITY", "CAT_INPUT", "CAT_INTERNAL", "CAT_QUALITY", "CATEGORY_META",
    "DomainError", "ErrorInfo", "HealthItem", "PluginManifest",
    "RESERVED_GROUPS", "SettingsContribution", "SettingsGroup",
    "TaskType", "Tool", "ToolResult", "ToolSpec", "register_catalog",
    # 数据
    "db", "get_task", "list_tasks", "list_turns",
    # 事件与日志
    "publish_event", "get_logger",
    # 文件与任务（平台基础能力）
    "save_upload", "file_path", "delete_upload", "create_task",
    # 受控工作目录（放临时中间产物，不依赖系统 TEMP）
    "work_dir", "create_workdir",
    # 模型
    "llm_chat", "llm_available",
    # 联网搜索
    "web_search", "web_search_available",
    # 出站地址校验（SSRF 防护）
    "validate_outbound_url",
    # 注册表只读查询（写只能通过 manifest 声明）
    "resolve_tool", "list_tools",
    # 编排（决策脚本）
    "tool_decision", "final_decision", "human_decision",
    "scripted_decider", "llm_decider",
    # 设置
    "get_setting", "get_settings",
    # 杂项
    "new_id", "now_iso", "utcnow",
]


def get_logger(name: str) -> logging.Logger:
    """统一日志出口。插件日志与平台日志同格式，便于一次 grep 定位。"""
    return logging.getLogger(f"plugin.{name}")


def new_id() -> str:
    """平台统一的主键生成（26 位稳定标识）。"""
    from utils.ids import new_id as _new_id

    return _new_id()


def now_iso() -> str:
    """统一的 UTC 时间戳字符串（秒级）。"""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 任务：只读视图 + 事件推送
# ---------------------------------------------------------------------------
def get_task(task_id: str) -> dict | None:
    """读取任务快照（dict，不是 ORM 对象）。

    刻意不返回 ORM 实例：插件拿到实例就能直接 `task.state = ...`，
    绕过迁移入口——状态机就不再是唯一事实来源了。
    """
    from infra.models import Task

    task = db.session.get(Task, task_id)
    if task is None:
        return None
    import json

    return {
        "id": task.id,
        "type": task.type,
        "state": task.state,
        "params": json.loads(task.params) if task.params else {},
        "result": json.loads(task.result) if task.result else None,
        "error_code": task.error_code,
        "created_at": task.created_at.isoformat(timespec="seconds") if task.created_at else None,
        "started_at": task.started_at.isoformat() if task.started_at else None,
        "finished_at": task.finished_at.isoformat() if task.finished_at else None,
    }


def list_tasks(limit: int = 50) -> list[dict]:
    from infra.models import Task

    rows = db.session.query(Task).order_by(Task.created_at.desc()).limit(limit).all()
    return [
        {
            "id": t.id,
            "type": t.type,
            "state": t.state,
            "created_at": t.created_at.isoformat(timespec="seconds") if t.created_at else None,
        }
        for t in rows
    ]


def publish_event(task_id: str, event_type: str, data: dict | None = None) -> None:
    """往任务事件流里发一条事件。前端经 SSE 收到，落库由平台负责。"""
    from infra.bus import bus

    bus.publish(task_id, event_type, data or {})


def list_turns(task_id: str) -> list[dict]:
    """任务的执行轨迹（只读，按 seq 升序）。

    统计与回看类功能用它，避免直接访问 `infra.models.AgentTurn`。
    """
    from infra.models import AgentTurn

    rows = (
        db.session.query(AgentTurn)
        .filter(AgentTurn.task_id == task_id)
        .order_by(AgentTurn.seq)
        .all()
    )
    return [
        {
            "seq": row.seq,
            "tool": row.tool_name,
            "decision": row.decision,
            "input": row.input,
            "output": row.output,
            "duration_ms": row.duration_ms or 0,
            "outcome": row.outcome,
            "created_at": row.created_at.isoformat(timespec="seconds") if row.created_at else None,
        }
        for row in rows
    ]


# ---------------------------------------------------------------------------
# 模型网关：插件不得自建客户端
# ---------------------------------------------------------------------------
def get_settings() -> dict:
    return load_settings()


def get_setting(dotted: str, default=None):
    """按 `a.b.c` 读取已声明的设置项。未声明的键读不到（返回 default）。"""
    node = load_settings()
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def llm_available() -> bool:
    from config import secrets

    return bool(secrets.configured().get("llm_api_key"))


def web_search(query: str, top_k: int | None = None) -> dict:
    """联网搜索（DeepSeek Search API）。

    返回 {"results": [{title, url, snippet, summary, published_at}]}。
    需在设置页把 search.provider 设为 deepseek；密钥复用 MKAP_LLM_API_KEY。
    失败抛 DomainError：WEB_SEARCH_UNAVAILABLE（未开启/无密钥/鉴权失败）、
    WEB_SEARCH_FAILED（网络/超时/服务错误）、BAD_PARAMS（query 为空）。
    空结果是合法结果（results 为空数组），不是错误。
    """
    from infra.web_search import web_search as _impl

    return _impl(query, top_k=top_k)


def web_search_available() -> bool:
    """联网搜索是否已显式开启且具备可用配置。"""
    from infra.web_search import web_search_available as _impl

    return _impl()


def validate_outbound_url(url: str) -> None:
    """校验用户提交的外部链接（只允许公网 http/https；拒绝本机/内网/保留地址）。

    供下载类插件（如 video.fetch）在发起请求前调用；不合规抛 DomainError(BAD_PARAMS)。
    """
    from core.net_guard import outbound_url_problem

    problem = outbound_url_problem(str(url or ""))
    if problem:
        raise DomainError("BAD_PARAMS", problem)


def llm_chat(messages: list, tools: list | None = None, **kwargs):
    """走平台模型网关的一次对话调用。失败抛 DomainError(PROVIDER_UNREACHABLE)。

    插件不接触密钥、不自己建 HTTP 客户端——换服务商时只改平台一处。
    """
    from infra.llm import gateway

    if not llm_available():
        raise DomainError("PROVIDER_UNREACHABLE", "未配置模型密钥：请在 backend/.env 设置 DEEPSEEK_API_KEY（兼容 MKAP_LLM_API_KEY）")
    try:
        return gateway().chat(messages, tools=tools, **kwargs)
    except DomainError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise DomainError("PROVIDER_UNREACHABLE", f"{type(exc).__name__}: {exc}") from exc


# ---------------------------------------------------------------------------
# 注册表的只读查询：插件可以看别人提供了什么，但不能改
# ---------------------------------------------------------------------------
def resolve_tool(name: str):
    """按名字取工具（只读）。写只能通过 manifest 的 tools 扩展点声明。"""
    from core.registry import tools as tool_reg

    return tool_reg.resolve_tool(name)


def list_tools() -> list[dict]:
    from core.registry import tools as tool_reg

    return tool_reg.registry().catalog()


# ---------------------------------------------------------------------------
# 编排契约：插件构造决策脚本，但不 import 编排层
# ---------------------------------------------------------------------------
def tool_decision(tool: str, args: dict | None = None, reason: str = ""):
    """构造"调用某个工具"的决策。"""
    from agent.deciders import KIND_TOOL, Decision

    return Decision(kind=KIND_TOOL, tool=tool, args=dict(args or {}), reason=reason)


def final_decision(content: str):
    """构造"宣布任务完成"的决策。"""
    from agent.deciders import KIND_FINAL, Decision

    return Decision(kind=KIND_FINAL, content=content)


def human_decision(question: str):
    """构造"需要用户输入"的决策（任务进入 WAITING_INPUT）。"""
    from agent.deciders import KIND_HUMAN, Decision

    return Decision(kind=KIND_HUMAN, question=question)


def scripted_decider(steps: list, final_text: str = "预设序列已执行完毕"):
    """按固定序列决策。适合"流程确定、不需要模型判断"的任务类型。"""
    from agent.deciders import ScriptedDecider

    return ScriptedDecider(steps, final_text=final_text)


def llm_decider(registry):
    """由模型决策下一步（function calling）。需要配置 MKAP_LLM_API_KEY。"""
    from agent.deciders import LLMDecider

    return LLMDecider(registry)


def utcnow():
    """统一的 UTC 时间（无时区），插件建表时用作 default。"""
    from infra.models import utcnow as _utcnow

    return _utcnow()


# ---------------------------------------------------------------------------
# 文件与任务：平台提供的基础能力
# ---------------------------------------------------------------------------
def save_upload(file_obj, *, max_mb: int | None = None) -> dict:
    """保存上传文件，返回 {id, name, size, path}。

    参数 file_obj 是 werkzeug FileStorage 或任何带 filename/read 的对象
    （HTTP 接口 POST /api/files 用的是同一实现）。
    超过 storage.max_upload_mb 时抛 DomainError(FILE_TOO_LARGE)；
    空文件抛 EMPTY_FILE；文件名非法抛 BAD_FILENAME。
    """
    from core import files as file_store

    return file_store.save_upload(file_obj, max_mb=max_mb)


def file_path(file_id: str) -> str | None:
    """按文件 id 取落盘路径（绝对路径字符串）；不存在返回 None。"""
    from core import files as file_store

    path = file_store.file_path(file_id)
    return str(path) if path else None


def delete_upload(file_id: str) -> bool:
    """删除一个上传文件；不存在返回 False。"""
    from core import files as file_store

    return file_store.delete_upload(file_id)


def work_dir(scope: str = "video") -> str:
    """返回并确保存在平台受控的工作根目录（默认 MKAP_DATA_DIR/work/<scope>）。

    可用 MKAP_<SCOPE>_WORK_DIR 单独覆盖某能力目录，或用 MKAP_WORK_DIR 覆盖共享根。
    插件用 create_workdir 创建每次执行独立的子目录。
    """
    from core.workdirs import work_root

    return str(work_root(scope))


def create_workdir(scope: str = "video", prefix: str = "work-") -> str:
    """在受控工作根下创建唯一子目录并返回绝对路径；不可写时抛 OSError。"""
    from core.workdirs import create_workdir as _create_workdir

    return _create_workdir(scope, prefix=prefix)


def create_task(task_type: str, params: dict | None = None) -> str:
    """创建任务并入队，返回任务 id。

    供插件在工具或流程中链式触发其他任务类型（例如摄入完成后触发索引）。
    任务类型必须已由某个插件注册，否则抛 DomainError(NO_TASK_TYPE)。
    """
    import json

    from config import constants
    from core.registry import tasks as task_reg
    from core.schema_check import validate_json_schema
    from infra.bus import bus
    from infra.models import Task
    from infra.runner import runner

    task_type_def = task_reg.registry().get(task_type)
    if task_type_def is None:
        raise DomainError("NO_TASK_TYPE", f"任务类型未注册：{task_type}")
    if params is not None and not isinstance(params, dict):
        raise DomainError("BAD_PARAMS", "任务参数必须是对象")
    problems = validate_json_schema(params or {}, task_type_def.params_schema or {})
    if problems:
        raise DomainError(
            "BAD_PARAMS", "任务参数不符合参数定义：" + "；".join(problems[:6])
        )

    task = Task(
        id=new_id(),
        type=task_type,
        state=constants.TASK_QUEUED,
        params=json.dumps(params or {}, ensure_ascii=False),
    )
    db.session.add(task)
    db.session.commit()

    bus.publish(task.id, "task_created", {"task_id": task.id, "type": task_type})
    runner.submit(task.id)
    return task.id
