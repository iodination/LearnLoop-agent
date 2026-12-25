"""设置注册表（E3 落地）：插件声明字段，平台合并成一份白名单。

这是本次改造里"最容易被做错"的一块，所以先把三条硬约束写死：

1. **密钥永不经过这里**。密钥在 `.env`，本模块只处理非敏感项，
   任何读写接口都不回传密钥值（只回传"是否已配置"）。
2. **写入前必须校验**，且是两级的：字段级（类型/范围/枚举/路径存在性）
   与插件级（跨字段一致性、连通性真实请求）。
   任何一项不通过则**整体拒绝**——部分写入会让配置处于"一半新一半旧"的状态。
3. **只允许改已声明的字段**。不在白名单里的键一律拒绝，而不是"忽略掉继续写"；
   静默忽略会让用户以为改成功了。

插件只写声明，不写渲染、不写落盘、不写页面：

    SETTINGS = SettingsContribution(group=..., fields={...}, defaults={...})

设置页的分组、字段控件、错误提示、连通性结果全部由平台生成。
"""

import logging
import re
from pathlib import Path

from config import constants
from config.settings import load_settings, save_settings, settings_file
from core.contracts.plugin_settings import RESERVED_GROUPS, SettingsContribution

log = logging.getLogger(__name__)

_GROUPS: dict[str, SettingsContribution] = {}

_ALLOWED_TYPES = (str, int, float, bool)


# ---------------------------------------------------------------------------
# 登记
# ---------------------------------------------------------------------------
def reset() -> None:
    _GROUPS.clear()


def register(contribution: SettingsContribution, *, plugin_id: str,
             allow_reserved: bool = False) -> None:
    """登记一个设置贡献。allow_reserved 仅供平台自身注册使用。"""
    problems = validate(contribution, plugin_id=plugin_id, allow_reserved=allow_reserved)
    if problems:
        raise ValueError(
            f"插件 {plugin_id} 的设置声明不合规，拒绝注册：{'; '.join(problems)}"
        )
    if not contribution.group.owner:
        contribution.group.owner = plugin_id
    if not contribution.owner:
        contribution.owner = plugin_id
    _GROUPS[contribution.group.key] = contribution


def has_group(key: str) -> bool:
    return key in _GROUPS


def validate(contribution: SettingsContribution, *, plugin_id: str,
             allow_reserved: bool = False) -> list[str]:
    problems: list[str] = []
    if not isinstance(contribution, SettingsContribution):
        return ["settings 扩展点必须返回 SettingsContribution"]

    group = contribution.group
    key = getattr(group, "key", "")
    if not re.match(constants.SETTINGS_GROUP_PATTERN, key or ""):
            problems.append("group.key 必须是小写标识符（如 kb）")
    elif key in RESERVED_GROUPS and not allow_reserved:
        problems.append(f"group.key 不得占用保留组 {RESERVED_GROUPS}")
    elif key in _GROUPS:
        problems.append(
            f"group.key {key!r} 已被插件 {_GROUPS[key].owner} 占用"
        )
    if not getattr(group, "label", ""):
        problems.append("group.label 不得为空（设置页要显示）")

    if not isinstance(contribution.fields, dict) or not contribution.fields:
        problems.append("fields 不得为空：至少声明一个配置项")

    for field_key, rule in (contribution.fields or {}).items():
        if not re.match(constants.SETTINGS_KEY_PATTERN, str(field_key)):
            problems.append(f"字段键 {field_key!r} 必须形如 <group>.<field>")
            continue
        if str(field_key).split(".")[0] != key:
            problems.append(f"字段键 {field_key} 必须以本插件分组前缀 {key}. 开头")
        if not isinstance(rule, dict):
            problems.append(f"字段 {field_key} 的规则必须是 dict")
            continue
        if rule.get("type") not in _ALLOWED_TYPES:
            problems.append(f"字段 {field_key} 的 type 必须是 str/int/float/bool")
        if not rule.get("label"):
            problems.append(f"字段 {field_key} 必须有 label")
        if "choices" in rule and not (
            isinstance(rule["choices"], (list, tuple)) or callable(rule["choices"])
        ):
            problems.append(f"字段 {field_key} 的 choices 必须是列表或可调用对象")
        for bound in ("min", "max"):
            if bound in rule and not isinstance(rule[bound], (int, float)):
                problems.append(f"字段 {field_key} 的 {bound} 必须是数字")
        if rule.get("path") not in (None, "dir", "file"):
            problems.append(f"字段 {field_key} 的 path 只能是 dir 或 file")

    defaults = contribution.defaults or {}
    if not isinstance(defaults, dict):
        problems.append("defaults 必须是 dict")
    else:
        stray = [k for k in defaults if k not in (contribution.fields or {})]
        if stray:
            # 默认值不在白名单里 = 用户永远看不到也改不了，属于声明错误
            problems.append(f"defaults 含未声明字段：{', '.join(sorted(stray))}")

    for hook in ("validate", "check", "on_change"):
        fn = getattr(contribution, hook, None)
        if fn is not None and not callable(fn):
            problems.append(f"{hook} 必须是可调用对象")

    return problems


# ---------------------------------------------------------------------------
# 快照（供设置页渲染）
# ---------------------------------------------------------------------------
def groups() -> list[dict]:
    return [
        c.group.to_dict()
        for c in sorted(_GROUPS.values(), key=lambda c: (c.group.order, c.group.key))
    ]


def field_rules() -> dict[str, dict]:
    """合并后的字段白名单（扁平键 -> 规则）。"""
    merged: dict[str, dict] = {}
    for contribution in _GROUPS.values():
        merged.update(contribution.fields)
    return merged


def _resolve_choices(rule: dict):
    """静态 choices 原样返回；choices 为无参函数时实时求值（用于本机模型等动态选项）。

    动态求值失败只让选项为空，不能拖垮整份设置快照；真正保存时仍会重新求值校验。
    """
    choices = rule.get("choices")
    if callable(choices):
        try:
            choices = choices()
        except Exception:  # noqa: BLE001
            log.exception("设置字段动态选项求值失败")
            return []
    if not isinstance(choices, (list, tuple)):
        return choices
    return list(choices)


def editable_fields() -> list[dict]:
    """可编辑项清单（前端渲染表单的唯一来源）。"""
    out: list[dict] = []
    for contribution in sorted(_GROUPS.values(), key=lambda c: (c.group.order, c.group.key)):
        for key, rule in contribution.fields.items():
            out.append({
                "key": key,
                "label": rule.get("label", key),
                "type": rule["type"].__name__,
                "choices": _resolve_choices(rule),
                "empty_choice_label": rule.get("empty_choice_label", ""),
                "min": rule.get("min"),
                "max": rule.get("max"),
                "allow_empty": bool(rule.get("allow_empty")),
                "group": contribution.group.key,
                "owner": contribution.owner,
            })
    return out


def _read_path(settings: dict, dotted: str):
    node = settings
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _write_path(settings: dict, dotted: str, value) -> None:
    parts = dotted.split(".")
    node = settings
    for part in parts[:-1]:
        nxt = node.setdefault(part, {})
        if not isinstance(nxt, dict):
            raise ValueError(f"路径 {dotted} 与既有配置结构冲突")
        node = nxt
    node[parts[-1]] = value


def values() -> dict:
    """当前值（扁平键）。缺失时用插件声明的默认值补全，前端不用自己兜底。"""
    settings = load_settings()
    out: dict = {}
    for contribution in _GROUPS.values():
        for key in contribution.fields:
            current = _read_path(settings, key)
            if current is None:
                current = _default_of(key, contribution)
            out[key] = current
    return out


def _default_of(key: str, contribution: SettingsContribution):
    return (contribution.defaults or {}).get(key)


def ensure_defaults() -> list[str]:
    """启动时把插件声明的默认值写进 settings.json（缺什么补什么）。

    为什么不在读取时懒补：用户打开 settings.json 就能看到插件配置，
    比"这个键为什么不在文件里"更好解释；也让备份/迁移时的配置是完整的。
    """
    settings = load_settings()
    changed: list[str] = []
    for contribution in _GROUPS.values():
        for key, value in (contribution.defaults or {}).items():
            if _read_path(settings, key) is None:
                _write_path(settings, key, value)
                changed.append(key)
    if changed:
        try:
            save_settings(settings)
        except OSError as exc:  # noqa: BLE001
            log.warning("插件默认设置写入失败：%s", exc)
            return []
    return changed


def snapshot() -> dict:
    from config import secrets
    from config.settings import data_dir, db_path

    return {
        "values": values(),
        "fields": editable_fields(),
        "groups": groups(),
        "secrets": secrets.configured(),      # 只有布尔，没有值
        "files": {"settings": str(settings_file())},
        "paths": {
            "data_dir": str(data_dir()),
            "database": str(db_path()),
        },
    }


# ---------------------------------------------------------------------------
# 校验与写入
# ---------------------------------------------------------------------------
def _coerce(rule: dict, value):
    """把前端传来的值转成目标类型；转不了就报错，不静默丢弃。"""
    expected = rule["type"]
    if expected is bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            if value.lower() in {"true", "1", "yes"}:
                return True
            if value.lower() in {"false", "0", "no"}:
                return False
        raise ValueError("应为布尔值")
    if expected is int:
        if isinstance(value, bool):
            raise ValueError("应为整数")
        return int(value)
    if expected is float:
        return float(value)
    return str(value)


def _check_rule(key: str, rule: dict, value):
    """字段级校验。返回错误文案，None 表示通过。"""
    expected = rule["type"]

    if expected is str:
        value = value.strip()
        if not rule.get("allow_empty") and not value:
            return "不能为空"
        min_len = rule.get("min_len")
        if min_len is not None and len(value) < min_len:
            return f"长度不得小于 {min_len}"
        pattern = rule.get("pattern")
        if pattern and value and not re.match(pattern, value):
            return "格式不正确"
        if rule.get("path") == "dir" and value:
            target = Path(value)
            if not target.exists():
                if rule.get("create"):
                    try:
                        target.mkdir(parents=True, exist_ok=True)
                    except OSError as exc:  # noqa: BLE001
                        return f"无法创建目录：{exc}"
                else:
                    return f"目录不存在：{value}"
            if not target.is_dir():
                return f"不是目录：{value}"
        if rule.get("path") == "file" and value and not Path(value).is_file():
            return f"文件不存在：{value}"
        choices = _resolve_choices(rule)
        # 可留空的枚举允许清空为 ""（例如用户取消已选本地模型，回到未选择）
        if choices and value not in choices and not (not value and rule.get("allow_empty")):
            return f"只能取 {list(choices)} 之一"

    if expected in (int, float):
        low, high = rule.get("min"), rule.get("max")
        if low is not None and value < low:
            return f"不得小于 {low}"
        if high is not None and value > high:
            return f"不得大于 {high}"

    return None


def validate_patch(patch: dict) -> tuple[dict, list[dict]]:
    """校验并规整一组配置修改。返回 (规整后的修改, 问题列表)。"""
    if not isinstance(patch, dict):
        return {}, [{"key": "*", "message": "配置必须是对象"}]

    rules = field_rules()
    cleaned: dict = {}
    problems: list[dict] = []

    for key, raw in patch.items():
        rule = rules.get(key)
        if rule is None:
            problems.append({"key": key, "message": "不是可修改的配置项"})
            continue
        try:
            value = _coerce(rule, raw)
        except (TypeError, ValueError) as exc:
            problems.append({"key": key, "message": f"类型不正确：{exc}"})
            continue
        message = _check_rule(key, rule, value)
        if message:
            problems.append({"key": key, "message": message})
            continue
        cleaned[key] = value

    if problems:
        return cleaned, problems

    # 插件级跨字段校验：插件声明什么由它自己决定，平台只负责调用与汇总。
    # merged 是**扁平的完整配置视图**（键形如 "kb.top_k"）：
    # 插件声明与校验使用的都是完整键，若传嵌套结构，merged.get("kb.min_score") 恒为 None，
    # 跨字段校验会静默失效——这类缺陷不会报错，只会"规则不生效"。
    merged = values()
    merged.update(cleaned)

    for contribution in _GROUPS.values():
        if contribution.validate is None:
            continue
        try:
            extra = contribution.validate(dict(cleaned), merged) or []
        except Exception as exc:  # noqa: BLE001
            extra = [{"key": "*", "message": f"插件 {contribution.owner} 校验钩子出错：{exc}"}]
        for item in extra:
            if isinstance(item, dict) and item.get("key"):
                problems.append(item)

    return cleaned, problems


def apply_patch(patch: dict) -> tuple[dict, list[dict], list[str]]:
    """写入配置并通知插件重建相关状态。返回 (当前快照, 问题, 生效提示)。"""
    cleaned, problems = validate_patch(patch)
    if problems:
        return snapshot(), problems, []

    current = load_settings()
    for key, value in cleaned.items():
        _write_path(current, key, value)

    try:
        save_settings(current)
    except OSError as exc:  # noqa: BLE001
        return snapshot(), [{"key": "*", "message": f"写入失败：{exc}"}], []

    notes = _notify_change(cleaned)
    data = snapshot()
    data["notes"] = notes
    return data, [], notes


def _notify_change(changed: dict) -> list[str]:
    """配置变了，依赖它的运行时状态必须跟着换，否则就是"改了没生效"。"""
    notes: list[str] = []
    for contribution in _GROUPS.values():
        touched = [k for k in changed if k in contribution.fields]
        if not touched or contribution.on_change is None:
            continue
        try:
            result = contribution.on_change({k: changed[k] for k in touched}) or []
        except Exception as exc:  # noqa: BLE001
            notes.append(f"{contribution.owner} 重建失败（改动将在下次成功加载时生效）：{exc}")
            continue
        notes.extend(str(x) for x in result)

    if any(k.startswith("plugins.") for k in changed):
        notes.append("插件目录或启停列表已更新，重启后端后生效")
    return notes


# ---------------------------------------------------------------------------
# 连通性校验（真实操作，不是"非空判断"）
# ---------------------------------------------------------------------------
def check_connectivity(*, verify_llm: bool = True) -> dict:
    """逐项校验，全部用真实操作。失败项的 detail 必须是"该怎么办"。"""
    import time

    from config import secrets

    items: list[dict] = []
    started = time.perf_counter()

    # ---- 1) 数据库 ----
    try:
        from infra.models import db
        from sqlalchemy import text

        db.session.execute(text("SELECT 1"))
        db.session.rollback()
        items.append({"name": "数据库", "ok": True, "detail": "可读写", "owner": "(platform)"})
    except Exception as exc:  # noqa: BLE001
        items.append({"name": "数据库", "ok": False, "detail": f"不可用：{exc}", "owner": "(platform)"})

    # ---- 2) 云端模型：真实发一次最小请求 ----
    if verify_llm:
        if not secrets.configured().get("llm_api_key"):
                items.append({
                    "name": "云端模型",
                    "ok": False,
                    "detail": "未配置密钥：在 backend/.env 填写 DEEPSEEK_API_KEY（或 MKAP_LLM_API_KEY）后重启后端",
                    "owner": "(platform)",
                })
        else:
            try:
                from infra.llm import gateway

                result = gateway().chat(
                    [{"role": "user", "content": "只回复两个字：通了"}],
                    # deepseek-flash 是思考模型：推理 token 也计入 max_tokens，
                    # 16 会被推理耗尽而返回空 content；给正文留足预算。
                    max_tokens=512,
                )
                text = (getattr(result.get("message"), "content", "") or "").strip()
                if not text:
                    raise RuntimeError(
                        f"模型已响应但正文为空（finish_reason={result.get('finish_reason')}，"
                        f"推理 token={result.get('reasoning_tokens', 0)}）；请增大 max_tokens 后重试"
                    )
                items.append({
                    "name": "云端模型",
                    "ok": True,
                    "detail": (
                        f"已连通，返回「{text[:12]}」，消耗 {result.get('total_tokens', 0)} tokens"
                        f"（其中推理 {result.get('reasoning_tokens', 0)} tokens）"
                    ),
                    "owner": "(platform)",
                })
            except Exception as exc:  # noqa: BLE001
                items.append({
                    "name": "云端模型",
                    "ok": False,
                    "detail": (
                        f"调用失败：{type(exc).__name__}: {str(exc)[:120]}。"
                        "排查顺序：密钥是否完整填写 → 账户余额 → 服务地址是否为 https://api.deepseek.com"
                        " → 模型名是否为 deepseek-flash"
                    ),
                    "owner": "(platform)",
                })

    # ---- 3) 插件自检：各自返回真实检查结果 ----
    for contribution in sorted(_GROUPS.values(), key=lambda c: (c.group.order, c.group.key)):
        if contribution.check is None:
            continue
        try:
            reported = contribution.check() or []
        except Exception as exc:  # noqa: BLE001
            items.append({
                "name": f"插件 {contribution.owner}",
                "ok": False,
                "detail": f"自检执行失败：{type(exc).__name__}: {exc}",
                "owner": contribution.owner,
            })
            continue
        for item in reported:
            if not isinstance(item, dict) or "name" not in item:
                continue
            items.append({
                "name": str(item.get("name")),
                "ok": bool(item.get("ok")),
                "detail": str(item.get("detail", "")),
                "owner": contribution.owner,
            })

    return {
        "ok": all(item["ok"] for item in items),
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
        "items": items,
    }
