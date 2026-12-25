"""用户配置层：可改的东西放这里，随 settings.json 持久化。

三层配置（NFR-M4）：
  - 不可变常量 -> config/constants.py
  - 用户设置   -> 本模块（settings.json）
  - 密钥       -> config/secrets.py（环境变量 / .env）

本模块只负责读写与默认值合并，不做"配置是否正确"的判断。
字段白名单与校验在 core/registry/settings.py（插件声明制的合并结果）。

**路径一律用函数求值，不用模块级常量**：数据目录要能被环境变量
（MKAP_DATA_DIR / MKAP_PLUGINS_DIR）在运行时改写，测试才能不碰真实 data/。
*_DIR / *_FILE 这类常量在 import 时就固定了，是"改了环境变量却不生效"的经典来源。
"""

import copy
import json
import os
from pathlib import Path

# backend/config/settings.py -> parents[0]=config, [1]=backend, [2]=项目根
PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = PROJECT_ROOT / "backend"

# 官方演示示例的默认接入（2026-12）：base_url 不带 /v1，模型为 deepseek-flash。
OFFICIAL_DEEPSEEK_BASE_URL = "https://api.deepseek.com"
OFFICIAL_DEEPSEEK_MODEL = "deepseek-flash"
# 旧版本内置但当前官方端点不再提供的模型名；仅在仍指向 DeepSeek 官方主机时迁移，
# 不覆盖用户自己配置的第三方兼容网关。
_LEGACY_OFFICIAL_MODELS = {"deepseek-chat", "deepseek-v4.1-flash"}


def data_dir() -> Path:
    """数据目录（库、日志、settings.json）。可被 MKAP_DATA_DIR 改写。"""
    return Path(os.environ.get("MKAP_DATA_DIR") or (PROJECT_ROOT / "data"))


def logs_dir() -> Path:
    return data_dir() / "logs"


def settings_file() -> Path:
    return data_dir() / "settings.json"


def plugins_dir() -> Path:
    """插件根目录，优先级：MKAP_PLUGINS_DIR > settings.json 的 plugins.dir > backend/plugins。"""
    env = os.environ.get("MKAP_PLUGINS_DIR")
    if env:
        return Path(env)
    raw = str((_load_raw().get("plugins", {}) or {}).get("dir") or "").strip()
    if raw:
        path = Path(raw).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path
    return BACKEND_ROOT / "plugins"


def uploads_dir() -> Path:
    """上传文件的落盘目录：storage.upload_dir 优先，留空则用 data/uploads。

    平台级能力，插件通过 Host API（save_upload / file_path）使用，不直接读写该目录。
    """
    raw = str((_load_raw().get("storage", {}) or {}).get("upload_dir") or "").strip()
    if raw:
        path = Path(raw).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path
    path = data_dir() / "uploads"
    path.mkdir(parents=True, exist_ok=True)
    return path


# 平台默认设置。**不含任何业务字段**：业务默认值全部由插件在
# core/registry/settings.py 里声明，启动时合并进来。
DEFAULT_SETTINGS = {
    "server": {
        "host": "127.0.0.1",
        "port": 5000,
        "debug": False,
    },
    "ui": {
        # 前端顶栏文案由后端提供，插件页不重复写一份
        "title": "媒体知识化平台",
        "subtitle": "插件化基础平台",
    },
    "plugins": {
        # 被禁用的插件 id 列表；未列出的插件默认启用
        "disabled": [],
        # 插件目录；留空则用 backend/plugins
        "dir": "",
    },
    "model": {
        # 平台级模型网关（Host API 统一出口），插件不得自建客户端
        "llm_base_url": OFFICIAL_DEEPSEEK_BASE_URL,
        "llm_model": OFFICIAL_DEEPSEEK_MODEL,
        "multimodal_model": "",
        # 思考模型的结构化/长文本输出单次预算（含推理 token）。用户可在设置页调整。
        "generation_max_tokens": 4096,
        "generation_retry_max_tokens": 8192,
    },
    "budget": {
        "max_steps": 40,
        "max_task_seconds": 1800,
        "token_limit": 500000,
    },
    "log": {
        "level": "INFO",
    },
    "storage": {
        # 上传文件的落盘目录；留空则用 data/uploads
        "upload_dir": "",
        # 单文件上限（MB）
        "max_upload_mb": 50,
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    """把 override 合并进 base 的副本，只覆盖重叠的键。"""
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def ensure_dirs() -> None:
    """确保运行时目录存在。启动时调用一次即可。"""
    for d in (data_dir(), logs_dir()):
        d.mkdir(parents=True, exist_ok=True)


def _load_raw() -> dict:
    """读磁盘上的原始配置（不加默认值）。供 plugins_dir() 这类引导期查询用。"""
    path = settings_file()
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def load_settings() -> dict:
    """读取 settings.json，缺失项用默认值补齐。"""
    ensure_dirs()
    if not settings_file().exists():
        save_settings(DEFAULT_SETTINGS)
        return copy.deepcopy(DEFAULT_SETTINGS)
    return _migrate_legacy_model(_deep_merge(DEFAULT_SETTINGS, _load_raw()))


def _migrate_legacy_model(settings: dict) -> dict:
    """把旧官方默认配置迁到当前官方示例；自定义非官方网关保持原样。"""
    model = settings.get("model")
    if not isinstance(model, dict):
        return settings
    base = str(model.get("llm_base_url") or "").strip().rstrip("/").lower()
    name = str(model.get("llm_model") or "").strip().lower()
    if base in {"https://api.deepseek.com", "https://api.deepseek.com/v1"} and name in _LEGACY_OFFICIAL_MODELS:
        model["llm_base_url"] = OFFICIAL_DEEPSEEK_BASE_URL
        model["llm_model"] = OFFICIAL_DEEPSEEK_MODEL
    return settings


def save_settings(data: dict) -> None:
    """原子写 settings.json：先写 .tmp 再替换。"""
    ensure_dirs()
    merged = _deep_merge(DEFAULT_SETTINGS, data)
    path = settings_file()
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def db_path() -> Path:
    return data_dir() / "mkap.db"


def db_uri() -> str:
    """SQLAlchemy 的 SQLite URI。Windows 路径需转正斜杠且三斜杠开头。"""
    p = db_path().as_posix()
    return f"sqlite:///{p}"
