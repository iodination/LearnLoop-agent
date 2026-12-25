"""平台错误分类与错误码目录（单一注册表）。

四类失败的处置方式不同，这是 Agent 能"自己决定怎么办"的前提：

  - input      ：不重试，给出可执行的降级路径
  - capability ：不做无意义重试，说明缺什么
  - quality    ：可换参数重试一次，仍不达标则带缺陷降级并显式标记
  - internal   ：退避后重试，受重试上限约束

**分类机制只有一份**（本模块），**错误码目录按域注册**。
插件必须通过 `register_catalog` 登记自己的错误码，且码前缀为
`<插件 ID 大写、点换下划线>_`；不登记或前缀不合规的插件在加载阶段被拒绝。

注册表是进程级全局字典，写入只发生在插件加载的 import 阶段，运行时只读。
"""

import threading
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# 四个失败类别（全局唯一定义源）
# ---------------------------------------------------------------------------
CAT_INPUT = "input"
CAT_CAPABILITY = "capability"
CAT_QUALITY = "quality"
CAT_INTERNAL = "internal"

CATEGORY_META = {
    CAT_INPUT: {
        "text": "输入问题",
        "retryable": False,
        "action": "不重试，给出可执行的降级路径",
    },
    CAT_CAPABILITY: {
        "text": "能力缺失",
        "retryable": False,
        "action": "不做无意义重试，直接失败并说明缺什么",
    },
    CAT_QUALITY: {
        "text": "质量未达标",
        "retryable": True,
        "action": "可换参数重试一次，仍不达标则带缺陷降级并显式标记",
    },
    CAT_INTERNAL: {
        "text": "瞬时或未知失败",
        "retryable": True,
        "action": "退避后重试，受重试上限约束",
    },
}


@dataclass(frozen=True)
class ErrorInfo:
    """一条错误的静态定义：类别 + 面向用户的可执行文案。"""

    category: str
    message: str


# ---------------------------------------------------------------------------
# 平台自身的错误码（插件不得占用 PLUGIN_* 与 CONFIG_* 前缀）
# ---------------------------------------------------------------------------
CORE_ERRORS: dict[str, ErrorInfo] = {
    # 输入层
    "BAD_ID": ErrorInfo(CAT_INPUT, "标识格式非法，应为 26 位稳定标识"),
    "BAD_PARAMS": ErrorInfo(CAT_INPUT, "参数不合法，请按接口文档修正"),
    "NOT_FOUND": ErrorInfo(CAT_INPUT, "资源不存在，可能已被删除"),
    "BAD_STATE": ErrorInfo(CAT_INPUT, "当前状态不允许该操作"),
    "BAD_TYPE": ErrorInfo(CAT_INPUT, "任务类型未注册，请先启用对应插件"),
    # 配置
    "CONFIG_INVALID": ErrorInfo(CAT_INPUT, "配置项校验未通过，请按提示逐项修正"),
    "CONFIG_WRITE_FAILED": ErrorInfo(CAT_INPUT, "配置写入失败，请检查 data 目录是否可写"),
    # 插件
    "PLUGIN_MANIFEST_INVALID": ErrorInfo(CAT_INPUT, "插件清单不完整或格式非法，已拒绝加载"),
    "PLUGIN_DUPLICATE": ErrorInfo(CAT_INPUT, "插件标识或扩展点与已加载插件冲突"),
    "PLUGIN_DEPENDENCY_MISSING": ErrorInfo(CAT_CAPABILITY, "插件依赖的插件未启用，已跳过加载"),
    "PLUGIN_DEPENDENCY_CYCLE": ErrorInfo(CAT_INPUT, "插件依赖存在环，已拒绝加载"),
    "PLUGIN_BOUNDARY_VIOLATION": ErrorInfo(CAT_INPUT, "插件直接引用了平台内核模块，请改用 Host API"),
    "PLUGIN_LOAD_FAILED": ErrorInfo(CAT_INTERNAL, "插件加载过程抛出异常，已跳过该插件"),
    "PLUGIN_DISABLED": ErrorInfo(CAT_CAPABILITY, "插件已被禁用，请在配置文件 plugins.disabled 中移除"),
    "PLUGIN_NAMESPACE_VIOLATION": ErrorInfo(CAT_INPUT, "扩展点未使用规定的命名空间前缀"),
    "PLUGIN_GROUP_MULTIPLE_ENTRY": ErrorInfo(CAT_INPUT, "同一插件组内声明了多个前端入口，一组至多一个"),
    "PLUGIN_GROUP_ORPHAN": ErrorInfo(CAT_INPUT, "插件不在本组入口插件的依赖链上"),
    # 工具与模型
    "NO_SUCH_TOOL": ErrorInfo(CAT_INPUT, "工具不存在，可能是决策源给出了臆造的工具名"),
    "NO_TASK_TYPE": ErrorInfo(CAT_INPUT, "任务类型未注册，无法执行"),
    "BAD_ARGS": ErrorInfo(CAT_INPUT, "工具入参与其声明不一致"),
    "PROVIDER_UNREACHABLE": ErrorInfo(CAT_CAPABILITY, "模型服务调用失败，请检查密钥、余额、地址与模型名"),
    "WEB_SEARCH_UNAVAILABLE": ErrorInfo(CAT_CAPABILITY, "联网搜索未开启或未配置：在设置页开启 search.provider 并配置模型密钥"),
    "WEB_SEARCH_FAILED": ErrorInfo(CAT_INTERNAL, "联网搜索失败，请稍后重试"),
    "TIMEOUT": ErrorInfo(CAT_INTERNAL, "处理超时，请稍后重试或缩小输入规模"),
    "INTERNAL": ErrorInfo(CAT_INTERNAL, "处理过程中出现未预期错误，请重试；若持续出现请查看后端日志"),
    "EXEC_ERROR": ErrorInfo(CAT_INTERNAL, "任务执行异常终止，可尝试续跑"),
    "ORPHAN_RUNNING": ErrorInfo(CAT_INTERNAL, "任务执行进程中断，已停止并标记失败，可人工续跑"),
    "DECIDE_ERROR": ErrorInfo(CAT_INTERNAL, "决策源出错，任务无法继续"),
    "BUDGET": ErrorInfo(CAT_INTERNAL, "已达到回合或时长上限，成果已保留，可续跑"),
    # 运行期兜底：文件与依赖
    "FILE_NOT_FOUND": ErrorInfo(CAT_INPUT, "文件不存在或已被移动"),
    "FILE_TOO_LARGE": ErrorInfo(CAT_INPUT, "文件超过上传大小上限"),
    "EMPTY_FILE": ErrorInfo(CAT_INPUT, "文件是 0 字节"),
    "UPLOAD_FAILED": ErrorInfo(CAT_INTERNAL, "文件保存失败，请检查存储目录是否可写"),
    "BAD_FILENAME": ErrorInfo(CAT_INPUT, "文件名不合法"),
    "DEPENDENCY_MISSING": ErrorInfo(CAT_CAPABILITY, "缺少运行依赖，请安装 requirements.txt 中的依赖"),
}

_REGISTRY: dict[str, ErrorInfo] = {}
_LOCK = threading.Lock()


def register_catalog(errors: dict[str, ErrorInfo], *, source: str = "") -> None:
    """登记一组错误码。

    同一个码不允许被两处以不同语义重复登记——那会让 `category_of(code)` 的
    结果取决于谁先被导入，是典型的"看起来能用、偶发行为不一致"的缺陷。
    """
    with _LOCK:
        for code, info in errors.items():
            if code in _REGISTRY and _REGISTRY[code] != info:
                raise ValueError(
                    f"错误码 {code} 已被登记为 {_REGISTRY[code]}，"
                    f"{source or '本域'} 不能覆盖为 {info}"
                )
            _REGISTRY[code] = info


register_catalog(CORE_ERRORS, source="core")


def lookup(code: str) -> ErrorInfo:
    return _REGISTRY.get(code) or CORE_ERRORS["INTERNAL"]


def resolve_code(code: str) -> str:
    """未登记的码一律归为 INTERNAL，避免把拼错的码当成一个"新类别"往外冒。"""
    return code if code in _REGISTRY else "INTERNAL"


def category_of(code: str) -> str:
    return lookup(code).category


def retryable_of(code: str) -> bool:
    """这一类失败是否值得自动重试。直接喂给 Agent 的决策上下文。"""
    return bool(CATEGORY_META[category_of(code)]["retryable"])


def message_of(code: str) -> str:
    return lookup(code).message


def known_codes() -> dict[str, ErrorInfo]:
    """全部已登记的错误码（只读快照，供自检脚本与诊断接口使用）。"""
    return dict(_REGISTRY)


def code_prefix(plugin_id: str) -> str:
    """插件错误码前缀：`kb.search` -> `KB_SEARCH_`。"""
    return plugin_id.upper().replace(".", "_") + "_"


class DomainError(Exception):
    """插件与平台共用的领域错误：错误码 + 类别 + 是否可重试 + 可执行文案。"""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = resolve_code(code)
        info = lookup(self.code)
        self.category = info.category
        self.retryable = retryable_of(self.code)
        self.base_message = info.message
        self.detail = (detail or "").strip()
        super().__init__(self.message)

    @property
    def message(self) -> str:
        return f"{self.base_message}（{self.detail}）" if self.detail else self.base_message

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "category": self.category,
            "category_text": CATEGORY_META[self.category]["text"],
            "retryable": self.retryable,
            "message": self.message,
        }
