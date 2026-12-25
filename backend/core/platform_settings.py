"""平台自带的设置分组。

为什么平台也要走设置贡献：要求是"系统设置集成到平台自带的设置页"。
若平台级配置（模型地址、预算、日志级别）游离在白名单之外，会出现两种结果：
  - 设置页只显示插件配置，平台自身的配置只能手改 JSON（文档与实现不一致）；
  - 改了配置却没有统一的校验与生效提示。

因此平台以**同一个契约**注册五组设置：model / budget / log / storage / search。
与插件的唯一差别是允许使用保留分组名（`allow_reserved=True`），
其余校验、渲染、落盘路径完全一致。
"""

from core.contracts.plugin_settings import SettingsContribution, SettingsGroup
from core import net_guard
from core.registry import settings as settings_reg


def _on_change(changed: dict) -> list[str]:
    notes: list[str] = []

    if any(key.startswith("model.") for key in changed):
        try:
            from infra.llm import gateway

            gateway().reload()
            notes.append("模型网关已重新加载")
        except Exception as exc:  # noqa: BLE001
            notes.append(f"模型网关重载失败，重启后端后生效：{exc}")

    if any(key.startswith("budget.") for key in changed):
        notes.append("预算上限已更新，下一次任务生效")

    if "log.level" in changed:
        notes.append("日志级别已保存，重启后端后生效")

    if any(key.startswith("search.") for key in changed):
        notes.append("联网搜索设置已更新，立即生效")

    return notes


def _validate_model(_patch: dict, merged: dict) -> list[dict]:
    """SEC-02：模型服务地址会承载 API Key，拒绝 http 与不在白名单的主机。"""
    problem = net_guard.provider_base_url_problem(str(merged.get("model.llm_base_url") or ""))
    problems = [{"key": "model.llm_base_url", "message": problem}] if problem else []
    try:
        initial = int(merged.get("model.generation_max_tokens"))
        retry = int(merged.get("model.generation_retry_max_tokens"))
    except (TypeError, ValueError):
        return problems + [{
            "key": "model.generation_max_tokens",
            "message": "生成预算必须是整数 tokens",
        }]
    if retry < initial:
        problems.append({
            "key": "model.generation_retry_max_tokens",
            "message": "截断重试预算不能小于初始生成预算",
        })
    return problems


def _validate_search(_patch: dict, merged: dict) -> list[dict]:
    """SEC-02：搜索服务复用同一 API Key，同样只允许白名单内的 https 主机。"""
    raw = str(merged.get("search.base_url") or "").strip()
    if not raw:
        return []
    problem = net_guard.provider_base_url_problem(raw)
    return [{"key": "search.base_url", "message": problem}] if problem else []


MODEL_SETTINGS = SettingsContribution(
    group=SettingsGroup(
        key="model",
        label="模型服务",
        note="平台级配置：插件通过 Host API 使用，不直接读取，也不接触密钥",
        order=10,
    ),
    fields={
        "model.llm_base_url": {
            "type": str, "pattern": r"^https?://", "label": "模型服务地址（官方示例 https://api.deepseek.com）",
        },
        "model.llm_model": {"type": str, "min_len": 1, "label": "对话模型名"},
        "model.multimodal_model": {
            "type": str, "allow_empty": True, "label": "多模态模型名（留空表示未配置）",
        },
        "model.generation_max_tokens": {
            "type": int, "min": 256, "max": 32768,
            "label": "单次生成预算（tokens，含思考过程）",
        },
        "model.generation_retry_max_tokens": {
            "type": int, "min": 512, "max": 65536,
            "label": "截断重试预算（tokens，须不小于初始预算）",
        },
    },
    defaults={
        "model.llm_base_url": "https://api.deepseek.com",
        "model.llm_model": "deepseek-flash",
        "model.multimodal_model": "",
        "model.generation_max_tokens": 4096,
        "model.generation_retry_max_tokens": 8192,
    },
    validate=_validate_model,
    on_change=_on_change,
)

BUDGET_SETTINGS = SettingsContribution(
    group=SettingsGroup(
        key="budget",
        label="预算与上限",
        note="只能比平台常量上限更保守；超限时任务进入部分完成，不丢失已有成果",
        order=20,
    ),
    fields={
        "budget.max_steps": {"type": int, "min": 1, "max": 40, "label": "单任务最大回合"},
        "budget.max_task_seconds": {"type": int, "min": 30, "max": 1800, "label": "单任务最长时长（秒）"},
        "budget.token_limit": {"type": int, "min": 1000, "max": 10_000_000, "label": "token 预算"},
    },
    defaults={
        "budget.max_steps": 40,
        "budget.max_task_seconds": 1800,
        "budget.token_limit": 500_000,
    },
    on_change=_on_change,
)

LOG_SETTINGS = SettingsContribution(
    group=SettingsGroup(
        key="log",
        label="运行日志",
        note="日志级别，修改后重启后端生效",
        order=30,
    ),
    fields={
        "log.level": {
            "type": str,
            "choices": ["DEBUG", "INFO", "WARNING", "ERROR"],
            "label": "日志级别",
        },
    },
    defaults={"log.level": "INFO"},
    on_change=_on_change,
)

STORAGE_SETTINGS = SettingsContribution(
    group=SettingsGroup(
        key="storage",
        label="文件存储",
        note="平台级能力：上传文件经 Host API 保存；插件不直接读写该目录",
        order=40,
    ),
    fields={
        "storage.upload_dir": {
            "type": str, "allow_empty": True, "path": "dir", "create": True,
            "label": "上传文件目录（留空=data/uploads）",
        },
        "storage.max_upload_mb": {"type": int, "min": 1, "max": 500, "label": "单文件上限（MB）"},
    },
    defaults={"storage.upload_dir": "", "storage.max_upload_mb": 50},
    on_change=_on_change,
)

def _check_search() -> list[dict]:
    """联网搜索连通性检查：真实发起一次搜索。

    注意：DeepSeek Search API 仅在成功且返回非空结果时计费；无结果不计费。
    """
    from core.errors import DomainError
    from infra.web_search import web_search, web_search_available

    if not web_search_available():
        return [{
            "name": "联网搜索",
            "ok": False,
            "detail": "未开启或未配置：把 search.provider 设为 deepseek，并确认 MKAP_LLM_API_KEY 已配置",
        }]
    try:
        result = web_search("连通性测试", top_k=1)
        count = len(result.get("results") or [])
        return [{
            "name": "联网搜索",
            "ok": True,
            "detail": f"已连通，返回 {count} 条结果",
        }]
    except DomainError as exc:
        return [{"name": "联网搜索", "ok": False, "detail": exc.message}]


SEARCH_SETTINGS = SettingsContribution(
    group=SettingsGroup(
        key="search",
        label="联网搜索",
        note="默认关闭（off）；设为 deepseek 后复用 MKAP_LLM_API_KEY 与模型服务地址",
        order=50,
    ),
    fields={
        "search.provider": {
            "type": str, "choices": ["off", "deepseek"],
            "label": "搜索供应商（off=关闭，deepseek=DeepSeek Search API）",
        },
        "search.base_url": {
            "type": str, "allow_empty": True, "pattern": r"^https?://",
            "label": "搜索接口地址（留空=由 model.llm_base_url 推导）",
        },
        "search.max_results": {"type": int, "min": 1, "max": 50, "label": "结果数上限"},
        "search.timeout_ms": {"type": int, "min": 1000, "max": 60000, "label": "超时（毫秒）"},
    },
    defaults={
        "search.provider": "off",
        "search.base_url": "",
        "search.max_results": 8,
        "search.timeout_ms": 15000,
    },
    validate=_validate_search,
    check=_check_search,
    on_change=_on_change,
)

ALL = (MODEL_SETTINGS, BUDGET_SETTINGS, LOG_SETTINGS, STORAGE_SETTINGS, SEARCH_SETTINGS)


def bootstrap() -> list[str]:
    """注册平台自带的设置分组。已注册的分组跳过（支持重复装配）。"""
    problems: list[str] = []
    for contribution in ALL:
        if settings_reg.has_group(contribution.group.key):
            continue
        try:
            settings_reg.register(contribution, plugin_id="(platform)", allow_reserved=True)
        except ValueError as exc:
            problems.append(str(exc))
    return problems
