"""平台不可变常量：状态枚举、限额、命名空间规则。

职责边界（NFR-M3）：本模块是平台内所有枚举的**唯一来源**，
前端经接口拉取，任何地方不得硬编码第二份。

只放"永不变化"的东西；凡用户可改的（端口、预算、模型地址）一律放 settings。
"""

# ---------------------------------------------------------------------------
# 平台身份
# ---------------------------------------------------------------------------
PLATFORM_NAME = "媒体知识化平台"
PLATFORM_CODE = "mkap"
VERSION = "1.0.0"                  # 首次总上传的基线版本，与 git tag 对齐
API_VERSION = "v1"

# ---------------------------------------------------------------------------
# 任务状态机（全平台共用，插件不得扩状态）
# ---------------------------------------------------------------------------
TASK_QUEUED = "QUEUED"
TASK_RUNNING = "RUNNING"
TASK_WAITING = "WAITING_INPUT"
TASK_SUCCEEDED = "SUCCEEDED"
TASK_PARTIAL = "PARTIAL"
TASK_FAILED = "FAILED"
TASK_ABORTED = "ABORTED"

TASK_STATE_META = {
    TASK_QUEUED:    {"text": "排队中",   "icon": "\u23f3", "terminal": False},
    TASK_RUNNING:   {"text": "执行中",   "icon": "\u25b6", "terminal": False},
    TASK_WAITING:   {"text": "等待输入", "icon": "\u23f8", "terminal": False},
    TASK_SUCCEEDED: {"text": "已完成",   "icon": "\u2705", "terminal": True},
    TASK_PARTIAL:   {"text": "部分完成", "icon": "\u26a0", "terminal": True},
    TASK_FAILED:    {"text": "失败",     "icon": "\u274c", "terminal": True},
    TASK_ABORTED:   {"text": "已中止",   "icon": "\u23f9", "terminal": True},
}

TASK_TRANSITIONS = {
    TASK_QUEUED:    {TASK_RUNNING, TASK_ABORTED},
    TASK_RUNNING:   {TASK_WAITING, TASK_SUCCEEDED, TASK_PARTIAL, TASK_FAILED, TASK_ABORTED},
    TASK_WAITING:   {TASK_RUNNING, TASK_FAILED, TASK_ABORTED},
    TASK_PARTIAL:   {TASK_QUEUED},
    TASK_FAILED:    {TASK_QUEUED},
    TASK_ABORTED:   {TASK_QUEUED},
    TASK_SUCCEEDED: set(),
}

# 崩溃恢复：上次进程留下的 RUNNING 已无执行者，标记为可人工续跑的 FAILED；
# WAITING 是等待用户输入的稳定停留态，保持不变。
CRASH_ROLLBACK = {
    TASK_RUNNING: TASK_FAILED,
    TASK_WAITING: TASK_WAITING,
}

# ---------------------------------------------------------------------------
# 工具回合结果
# ---------------------------------------------------------------------------
OUTCOME_OK = "ok"
OUTCOME_FAILED = "failed"
OUTCOME_SKIPPED = "skipped"

# ---------------------------------------------------------------------------
# 平台硬上限（settings 只能更保守，不能更宽松）
# ---------------------------------------------------------------------------
LIMIT_MAX_STEPS = 40
LIMIT_MAX_TASK_SECONDS = 30 * 60
LIMIT_MAX_TOOL_RETRY = 2
LIMIT_MAX_PLUGINS = 64

# ---------------------------------------------------------------------------
# 命名空间规则（插件契约的核心，公约为其文字版）
# ---------------------------------------------------------------------------
# 插件标识：反向域名风格，小写，至少两段，例如 kb.search / ingest.entry / team.kb
# 每段 1-24 字符：允许单字符段（kb.a），组内插件常用单字母编号。
PLUGIN_ID_PATTERN = r"^[a-z][a-z0-9]{0,23}(\.[a-z][a-z0-9]{0,23})+$"

# 保留前缀：平台自用，插件不得占用
RESERVED_PLUGIN_IDS = ("core", "platform", "sys", "api", "plugin")

# 任务类型码：小写+下划线
TASK_TYPE_PATTERN = r"^[a-z][a-z0-9_]{1,31}$"

# 设置键：<group>.<field>，group 单段小写，field 小写可含下划线
SETTINGS_GROUP_PATTERN = r"^[a-z][a-z0-9_]{0,23}$"
SETTINGS_KEY_PATTERN = r"^[a-z][a-z0-9_]{0,23}\.[a-z][a-z0-9_]{0,47}$"

# 插件表名前缀：plg_<id 下划线>_
TABLE_PREFIX = "plg_"

# 插件接口路径前缀
PLUGIN_API_PREFIX = "/api/plugins"

# 插件前端路由前缀（公约建议，不做强制）
PLUGIN_ROUTE_PREFIX = "/p"

# 版本号必须是 语义化三段
SEMVER_PATTERN = r"^\d+\.\d+\.\d+([-+][0-9A-Za-z.\-]+)?$"
