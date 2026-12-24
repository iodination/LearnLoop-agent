"""插件的加载、校验与装配（平台内核里唯一的"动态"部分）。

一次加载分**两个阶段**，这是本模块最重要的设计：

  阶段 A 预检（prepare）：发现目录 → 读清单 → 校验 → 导入模块 → 逐项做契约检查。
                         **不向任何注册表写入**。
  阶段 B 提交（commit）：全部通过后才真正注册。

为什么必须两阶段：如果边校验边注册，一个在第 5 步才失败的插件会把前 4 步
注册的工具留在注册表里——平台随后处于"半装"状态，而它又没出现在插件清单中，
排查时会以为是平台自己的 bug。预检把这类失败挡在"零副作用"的位置。

加载失败策略：**单个插件失败不影响平台启动**。失败原因记进报告，
通过 `/api/platform/plugins` 与启动日志同时可见。
"""

import hashlib
import importlib
import logging
import re
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path

from config import constants
from config.settings import load_settings, plugins_dir
from core.contracts.manifest import EXTENSION_POINTS, PluginManifest, from_module
from core.contracts.plugin_settings import SettingsContribution
from core.registry import blueprints as bp_reg
from core.registry import errors as err_reg
from core.registry import health as health_reg
from core.registry import settings as settings_reg
from core.registry import tasks as task_reg
from core.registry import tools as tool_reg

log = logging.getLogger(__name__)

# 插件状态
STATE_PENDING = "pending"
STATE_ENABLED = "enabled"
STATE_DISABLED = "disabled"
STATE_FAILED = "failed"
STATE_OVERRIDDEN = "overridden"


@dataclass
class PluginRecord:
    """一个插件的加载记录。诊断接口与启动日志都读它。"""

    id: str
    dirname: str
    path: str
    manifest: PluginManifest | None = None
    state: str = STATE_PENDING
    reason: str = ""
    # 预检阶段取出的扩展点对象（commit 阶段直接注册，不再 import）
    staged: dict = field(default_factory=dict)
    provided: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        man = self.manifest
        return {
            "id": self.id,
            "dir": self.dirname,
            "version": man.version if man else "",
            "title": (man.title or self.id) if man else self.id,
            "owner": man.owner if man else "",
            "description": man.description if man else "",
            "group": (man.group or self.id) if man else self.id,
            "group_declared": bool(man.group) if man else False,
            "frontend_entry": bool(man.frontend_entry) if man else False,
            "state": self.state,
            "reason": self.reason,
            "provides": dict(self.provided),
            "entries": list(man.entries) if man else [],
            "requires": list(man.requires) if man else [],
            "overrides": list(man.overrides) if man else [],
        }


@dataclass
class LoadReport:
    root: str
    plugins: list = field(default_factory=list)

    def by_id(self) -> dict:
        return {r.id: r for r in self.plugins}

    def enabled(self) -> list:
        return [r for r in self.plugins if r.state == STATE_ENABLED]

    def summary(self) -> dict:
        counts = {}
        for record in self.plugins:
            counts[record.state] = counts.get(record.state, 0) + 1
        return {
            "total": len(self.plugins),
            "enabled": counts.get(STATE_ENABLED, 0),
            "disabled": counts.get(STATE_DISABLED, 0),
            "failed": counts.get(STATE_FAILED, 0),
            "overridden": counts.get(STATE_OVERRIDDEN, 0),
        }

    def to_dict(self) -> dict:
        return {
            "root": self.root,
            "summary": self.summary(),
            "groups": self.group_view(),
            "plugins": [r.to_dict() for r in self.plugins],
        }

    def group_view(self) -> list[dict]:
        """按插件组聚合的视图。

        组的定义：声明了相同 `group` 的插件；未声明则自身成组。
        入口（entry）：组内声明 `frontend_entry` 的插件，至多一个（加载器已校验）。
        """
        groups: dict[str, list] = {}
        for record in self.plugins:
            key = (record.manifest.group or record.id) if record.manifest else record.id
            groups.setdefault(key, []).append(record)

        items: list[dict] = []
        for key, members in groups.items():
            entries = [m for m in members if m.manifest and m.manifest.frontend_entry]
            entry = entries[0].id if entries else ""
            states = {m.state for m in members}
            if states == {STATE_ENABLED}:
                group_state = STATE_ENABLED
            elif STATE_FAILED in states:
                group_state = "degraded"
            else:
                group_state = "partial"
            items.append({
                "key": key,
                "entry": entry,
                "state": group_state,
                "count": len(members),
                "members": [m.to_dict() for m in members],
            })
        items.sort(key=lambda item: item["key"])
        return items


# ---------------------------------------------------------------------------
# 目录发现
# ---------------------------------------------------------------------------
def _safe_stem(rel: str) -> str:
    """`tools.py` -> `tools`；`sub/mod.py` -> `sub.mod`。"""
    rel = rel.replace("\\", "/")
    if not rel.endswith(".py"):
        raise ValueError(f"扩展点模块必须是 .py 文件：{rel}")
    if rel.startswith("/") or ".." in rel.split("/"):
        raise ValueError(f"扩展点模块必须位于插件目录内：{rel}")
    return rel[:-3].replace("/", ".")


def _import_entry(pkg_name: str, dirname: str, target: str):
    """按 "module.py:ATTR" 导入扩展点对象。"""
    if ":" not in target:
        raise ValueError(f"扩展点声明必须形如 'module.py:ATTR'：{target}")
    module_rel, attr = target.split(":", 1)
    module_name = f"{pkg_name}.{dirname}.{_safe_stem(module_rel)}"
    module = importlib.import_module(module_name)
    if not hasattr(module, attr):
        raise ValueError(f"{module_name} 里没有属性 {attr}")
    return getattr(module, attr)


def _read_manifest(pkg_name: str, dirname: str) -> PluginManifest:
    module = importlib.import_module(f"{pkg_name}.{dirname}.manifest")
    return from_module(vars(module))


_ROOT_PACKAGES: dict = {}


def _ensure_pkg_path(root: Path) -> str:
    """为插件根目录建立一个**独立命名空间包**，返回包名前缀。

    为什么不能直接把 `root.parent` 加入 `sys.path`、用 `root.name` 当包名：
    两个不同的插件根目录若同名（测试用临时目录、多人共用一台机器时都可能发生），
    会得到同一个包名，`sys.modules` 缓存导致后加载的那份指向错误的目录。
    按绝对路径取哈希命名，可保证不同目录互不干扰。

    插件因此在 `<包名>.<目录名>.<模块>` 下导入，内部多文件之间可正常写
    `from .service import X`，无需任何 hack。
    """
    resolved = root.resolve()
    key = str(resolved)
    if key in _ROOT_PACKAGES:
        return _ROOT_PACKAGES[key]

    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
    name = f"_mkapp_plugins_{digest}"
    module = types.ModuleType(name)
    module.__path__ = [key]
    module.__package__ = name
    sys.modules[name] = module
    _ROOT_PACKAGES[key] = name
    return name


# ---------------------------------------------------------------------------
# 预检：每一项都做契约检查，但不写注册表
# ---------------------------------------------------------------------------
def _stage(record: PluginRecord, pkg_name: str) -> None:
    man = record.manifest
    assert man is not None

    staged: dict = {}

    # E5 数据表：建表之前必须完成导入，否则 create_all 看不到这些表
    if man.has("models"):
        _import_entry(pkg_name, record.dirname, man.entry("models"))
        staged["models"] = True
        record.provided["models"] = 1

    # E6 错误码
    if man.has("errors"):
        catalog = _import_entry(pkg_name, record.dirname, man.entry("errors"))
        if not isinstance(catalog, dict):
            raise ValueError("errors 扩展点必须返回 dict[str, ErrorInfo]")
        prefix = err_reg.prefix_for(man.id)
        bad = [c for c in catalog if not str(c).startswith(prefix)]
        if bad:
            raise ValueError(
                f"错误码必须带前缀 {prefix}，不合规：{', '.join(sorted(map(str, bad)))}"
            )
        staged["errors"] = catalog
        record.provided["errors"] = len(catalog)

    # E1 工具
    if man.has("tools"):
        items = _import_entry(pkg_name, record.dirname, man.entry("tools"))
        items = list(items or [])
        for tool in items:
            if not hasattr(tool, "spec") or not hasattr(tool, "run"):
                raise ValueError("tools 扩展点必须返回 Tool 实例列表")
            problems = tool.spec.validate()
            if problems:
                raise ValueError(f"工具 {tool.spec.name!r} 契约不完整：{'; '.join(problems)}")
            if tool_reg.registry().get(tool.spec.name) is not None:
                raise ValueError(f"工具名 {tool.spec.name} 已被占用")
        names = [t.spec.name for t in items]
        if len(set(names)) != len(names):
            raise ValueError(f"插件内工具名重复：{names}")
        staged["tools"] = items
        record.provided["tools"] = len(items)

    # E4 任务类型
    if man.has("tasks"):
        items = list(_import_entry(pkg_name, record.dirname, man.entry("tasks")) or [])
        for task_type in items:
            problems = task_reg.validate(task_type)
            if problems:
                raise ValueError(
                    f"任务类型 {getattr(task_type, 'code', '?')!r} 不合规：{'; '.join(problems)}"
                )
            if task_reg.registry().get(task_type.code) is not None:
                raise ValueError(f"任务类型 {task_type.code} 已被占用")
        staged["tasks"] = items
        record.provided["tasks"] = len(items)

    # E2 接口
    if man.has("api"):
        raw = _import_entry(pkg_name, record.dirname, man.entry("api"))
        items = raw if isinstance(raw, (list, tuple)) else [raw]
        for bp in items:
            problems = bp_reg.validate(bp)
            if problems:
                raise ValueError(f"蓝图不合规：{'; '.join(problems)}")
            if bp.name in {b.name for b in bp_reg.registry().all()}:
                raise ValueError(f"蓝图名 {bp.name} 已被占用")
        staged["api"] = list(items)
        record.provided["api"] = len(items)

    # E3 设置
    if man.has("settings"):
        contribution = _import_entry(pkg_name, record.dirname, man.entry("settings"))
        if not isinstance(contribution, SettingsContribution):
            raise ValueError("settings 扩展点必须返回 SettingsContribution")
        problems = settings_reg.validate(contribution, plugin_id=man.id)
        if problems:
            raise ValueError(f"设置声明不合规：{'; '.join(problems)}")
        staged["settings"] = contribution
        record.provided["settings"] = len(contribution.fields)

    # E9 健康项
    if man.has("health"):
        items = list(_import_entry(pkg_name, record.dirname, man.entry("health")) or [])
        staged["health"] = items
        record.provided["health"] = len(items)

    record.staged = staged


# ---------------------------------------------------------------------------
# 提交：只写注册表，不 import
# ---------------------------------------------------------------------------
def _commit(record: PluginRecord) -> None:
    man = record.manifest
    assert man is not None
    staged = record.staged

    if "errors" in staged:
        err_reg.register_plugin_errors(man.id, staged["errors"])
    for tool in staged.get("tools", []):
        tool_reg.registry().register(tool, owner=man.id)
    for task_type in staged.get("tasks", []):
        task_reg.registry().register(task_type, owner=man.id)
    for bp in staged.get("api", []):
        bp_reg.registry().register(bp, owner=man.id)
    if "settings" in staged:
        settings_reg.register(staged["settings"], plugin_id=man.id)
    for item in staged.get("health", []):
        health_reg.registry().register(item, owner=man.id)


# ---------------------------------------------------------------------------
# 依赖排序
# ---------------------------------------------------------------------------
def _toposort(records: list) -> tuple[list, list]:
    by_id = {r.id: r for r in records}
    ordered: list = []
    done: set = set()
    visiting: set = set()
    cycles: list = []

    def visit(rid: str, path: list) -> bool:
        if rid in done:
            return True
        if rid in visiting:
            cycles.append(" -> ".join(path + [rid]))
            return False
        record = by_id.get(rid)
        if record is None:
            return True
        visiting.add(rid)
        ok = True
        for dep in record.manifest.requires:
            if not visit(dep, path + [rid]):
                ok = False
        visiting.discard(rid)
        if not ok:
            return False
        done.add(rid)
        ordered.append(record)
        return True

    for record in sorted(records, key=lambda r: (r.manifest.order, r.id)):
        visit(record.id, [])
    return ordered, cycles


def _transitive_requires(plugin_id: str, by_id: dict, seen: set | None = None) -> set:
    """入口插件的 requires 传递闭包。"""
    seen = set() if seen is None else seen
    record = by_id.get(plugin_id)
    if record is None or record.manifest is None:
        return seen
    for dep in record.manifest.requires:
        if dep in seen:
            continue
        seen.add(dep)
        _transitive_requires(dep, by_id, seen)
    return seen


def _validate_groups(records: list) -> list[str]:
    """插件组校验（C1–C3）。

    C1  组内声明 frontend_entry 的插件至多一个；
    C2  组内非入口插件必须位于入口插件的 requires 传递闭包内；
    C3  组内零入口合法——纯能力组不产生导航入口，但插件照常加载。

    为什么 C2 必须存在：组的意义是"一个功能的所有能力部件"，入口是它的唯一界面。
    若某成员与入口没有依赖关系，它实际上不属于这个功能——那种"挂错组"的插件
    在演示时表现为"明明装了却像没生效"，比直接报错更难查。
    """
    by_id = {r.id: r for r in records if r.manifest is not None}
    groups: dict[str, list] = {}
    for record in records:
        if record.manifest is None:
            continue
        key = record.manifest.group or record.id
        groups.setdefault(key, []).append(record)

    problems: list[str] = []
    for key, members in groups.items():
        entries = [m for m in members if m.manifest and m.manifest.frontend_entry]

        if len(entries) > 1:
            names = ", ".join(sorted(e.id for e in entries))
            message = f"组 {key} 内声明了 {len(entries)} 个前端入口（{names}），一组至多一个"
            for record in entries:
                record.state = STATE_FAILED
                record.reason = message
            problems.append(message)
            continue

        if not entries:
            continue  # C3：纯能力组

        entry = entries[0]
        if entry.state != STATE_PENDING:
            for record in members:
                if record is entry:
                    continue
                record.state = STATE_FAILED
                record.reason = f"组 {key} 的入口插件 {entry.id} 未成功加载"
                problems.append(record.reason)
            continue

        closure = _transitive_requires(entry.id, by_id)
        for record in members:
            if record is entry:
                continue
            if record.id not in closure:
                record.state = STATE_FAILED
                record.reason = (
                    f"组 {key} 的入口是 {entry.id}，但本插件不在其依赖链上；"
                    f"应在 requires 中链式声明到入口，或将其移出该组"
                )
                problems.append(record.reason)

    return problems


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def load_all(*, root: Path | None = None) -> LoadReport:
    """发现并装配全部插件。返回加载报告（不抛异常，失败记在报告里）。"""
    root = Path(root or plugins_dir())
    report = LoadReport(root=str(root))

    if not root.is_dir():
        log.warning("插件目录不存在：%s", root)
        return report

    pkg_name = _ensure_pkg_path(root)
    disabled = set((load_settings().get("plugins", {}) or {}).get("disabled") or [])

    # ---- 1) 读清单 ----
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry.name.startswith(("_", ".")):
            continue
        record = PluginRecord(id=entry.name.replace("_", "."), dirname=entry.name, path=str(entry))
        report.plugins.append(record)

        try:
            manifest = _read_manifest(pkg_name, entry.name)
        except Exception as exc:  # noqa: BLE001
            record.state = STATE_FAILED
            record.reason = f"清单读取失败：{type(exc).__name__}: {exc}"
            continue

        record.manifest = manifest
        problems = manifest.validate()
        if problems:
            record.state = STATE_FAILED
            record.reason = "；".join(problems)
            continue

        # 目录名必须是 id 的下划线形式：复制目录后忘记改 id 是最常见的低级错误，
        # 一旦放过，两个插件会以同一个 id 竞争同一批设置键与表前缀。
        expected = manifest.id.replace(".", "_")
        if entry.name != expected:
            record.state = STATE_FAILED
            record.reason = f"目录名必须等于插件 id 的下划线形式（应为 {expected}/）"
            continue

        if manifest.id in disabled:
            record.state = STATE_DISABLED
            record.reason = "在 settings.json 的 plugins.disabled 中"
            continue

    # ---- 2) 处理 overrides：被替换的插件不加载 ----
    replaced: dict[str, str] = {}
    for record in report.plugins:
        if record.state in (STATE_FAILED, STATE_DISABLED) or record.manifest is None:
            continue
        for target in record.manifest.overrides:
            replaced[target] = record.id

    for record in report.plugins:
        if record.manifest is None or record.state != "pending":
            continue
        if record.id in replaced:
            record.state = STATE_OVERRIDDEN
            record.reason = f"被插件 {replaced[record.id]} 替换"

    # ---- 3) 依赖检查（INT-02：失败要沿依赖链传递到不动点） ----
    candidates = [r for r in report.plugins if r.state == STATE_PENDING]
    ready = {r.id for r in candidates}

    def _propagate_dependency_failures() -> None:
        """反复标记依赖不在 ready 中的插件，直到没有新的失败（传递闭包）。"""
        changed = True
        while changed:
            changed = False
            for record in candidates:
                if record.state != STATE_PENDING or record.id not in ready:
                    continue
                missing = [d for d in record.manifest.requires if d not in ready]
                if missing:
                    record.state = STATE_FAILED
                    record.reason = f"依赖未启用或不存在：{', '.join(missing)}"
                    ready.discard(record.id)
                    changed = True

    _propagate_dependency_failures()
    candidates = [r for r in candidates if r.state == STATE_PENDING]

    # ---- 4) 拓扑排序 + 环检测 ----
    ordered, cycles = _toposort(candidates)
    if cycles:
        broken = {rid for cycle in cycles for rid in cycle.split(" -> ")}
        for record in candidates:
            if record.id in broken:
                record.state = STATE_FAILED
                record.reason = f"依赖存在环：{cycles[0]}"
                ready.discard(record.id)
        # 环内插件失败后，依赖它们的上层插件同样必须失败（不能半启用）。
        _propagate_dependency_failures()
        candidates = [r for r in candidates if r.state == STATE_PENDING]

    # ---- 5) 插件组校验（入口唯一性与依赖链归属）----
    group_problems = _validate_groups(candidates)
    if group_problems:
        for problem in group_problems:
            log.warning("插件组校验未通过：%s", problem)

    # ---- 6) 预检（零副作用） ----
    for record in ordered:
        if record.state != STATE_PENDING:
            continue
        if any(dep not in ready for dep in record.manifest.requires):
            record.state = STATE_FAILED
            record.reason = "依赖插件加载失败"
            ready.discard(record.id)
            _propagate_dependency_failures()
            continue
        try:
            _stage(record, pkg_name)
        except Exception as exc:  # noqa: BLE001
            record.state = STATE_FAILED
            record.reason = f"预检未通过：{type(exc).__name__}: {exc}"
            ready.discard(record.id)
            _propagate_dependency_failures()
            log.warning("插件 %s 预检未通过：%s", record.id, record.reason)

    # ---- 6) 提交 ----
    for record in ordered:
        if record.state != STATE_PENDING:
            continue
        try:
            _commit(record)
        except Exception as exc:  # noqa: BLE001
            # 提交阶段理论不会再失败（冲突已在预检排除）；真失败说明注册表自身有问题
            record.state = STATE_FAILED
            record.reason = f"注册失败：{type(exc).__name__}: {exc}"
            ready.discard(record.id)
            _propagate_dependency_failures()
            log.exception("插件 %s 注册失败", record.id)
            continue
        record.state = STATE_ENABLED

    enabled = [r.id for r in report.plugins if r.state == STATE_ENABLED]
    log.info(
        "插件加载完成：%d 个目录，启用 %d，禁用 %d，失败 %d，被替换 %d",
        len(report.plugins),
        len(enabled),
        sum(1 for r in report.plugins if r.state == STATE_DISABLED),
        sum(1 for r in report.plugins if r.state == STATE_FAILED),
        sum(1 for r in report.plugins if r.state == STATE_OVERRIDDEN),
    )
    for record in report.plugins:
        if record.state == STATE_ENABLED:
            log.info("  [启用] %s v%s（%s）", record.id, record.manifest.version, record.manifest.owner or "未署名")
        elif record.state == STATE_FAILED:
            log.warning("  [失败] %s：%s", record.id, record.reason)
        elif record.state == STATE_DISABLED:
            log.info("  [禁用] %s：%s", record.id, record.reason)
        elif record.state == STATE_OVERRIDDEN:
            log.info("  [替换] %s：%s", record.id, record.reason)

    return report


def persist(app, report: LoadReport) -> None:
    """把加载结果落到 plugin_state 表（需要 app context）。失败不阻塞启动。"""
    try:
        from infra.models import PluginState, db

        with app.app_context():
            for record in report.plugins:
                row = db.session.get(PluginState, record.id)
                if row is None:
                    row = PluginState(id=record.id)
                    db.session.add(row)
                row.version = record.manifest.version if record.manifest else ""
                row.owner = record.manifest.owner if record.manifest else ""
                row.state = record.state
                row.reason = record.reason
                row.dirname = record.dirname
            db.session.commit()
    except Exception as exc:  # noqa: BLE001
        log.warning("插件状态落库失败（不影响运行）：%s", exc)


# ---------------------------------------------------------------------------
# 便捷查询（供接口层与诊断使用，全局只保留最后一次加载报告）
# ---------------------------------------------------------------------------
_LAST: LoadReport | None = None


def keep(report: LoadReport) -> LoadReport:
    global _LAST
    _LAST = report
    return report


def last() -> LoadReport | None:
    return _LAST
