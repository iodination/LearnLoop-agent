"""已下载本地 Whisper 模型的只读发现（不下载、不复制、不打包权重）。

设置页的模型下拉只列出本机**已经存在**的 faster-whisper / CTranslate2 模型目录：
目录本身必须含 `model.bin`（与 ``whisper.model_dir_ok`` 的判定一致）。

扫描根（从高到低）：
1. 环境变量 ``MKAP_VIDEO_MODEL_DIRS``：多个根用系统路径分隔符分隔；
2. 当前已保存的主模型 / 兜底模型目录及其父目录（让已保存的选择始终可见）；
3. 外部常见模型仓库：Windows 的 ``D:\\Models``，以及用户主目录下 ``Models`` / ``models``。

每个根只做两层判断：根本身就是模型目录则收录；否则只看它的直接子目录。
这里不会递归遍历磁盘、不读取模型权重内容、不访问网络，也不会替用户选中任何模型。
"""

from __future__ import annotations

import os
from pathlib import Path

from core.host import get_setting

MODEL_DIRS_ENV = "MKAP_VIDEO_MODEL_DIRS"


def is_model_dir(path: object) -> bool:
    """是否为本机可直接加载的本地模型目录（只做轻量文件存在性检查）。"""
    raw = str(path or "").strip()
    if not raw:
        return False
    try:
        folder = Path(raw).expanduser()
        return folder.is_dir() and (folder / "model.bin").is_file()
    except OSError:
        return False


def _env_roots() -> list[Path]:
    raw = os.environ.get(MODEL_DIRS_ENV, "")
    roots: list[Path] = []
    for part in raw.split(os.pathsep):
        value = part.strip().strip('"').strip("'")
        if not value:
            continue
        try:
            roots.append(Path(os.path.expandvars(value)).expanduser())
        except (OSError, ValueError):
            continue
    return roots


def _default_external_roots() -> list[Path]:
    """项目之外、常见的已下载模型目录；不存在时自然跳过。"""
    roots: list[Path] = []
    if os.name == "nt":
        roots.append(Path("D:/Models"))
    try:
        home = Path.home()
        roots.extend([home / "Models", home / "models"])
    except (OSError, RuntimeError):
        pass
    return roots


def _saved_model_roots() -> list[Path]:
    roots: list[Path] = []
    for key in ("video.whisper_dir", "video.whisper_fallback_dir"):
        try:
            value = str(get_setting(key, "") or "").strip()
        except Exception:  # noqa: BLE001 - 设置尚未就绪时下拉为空，不影响保存校验
            value = ""
        if value:
            path = Path(value).expanduser()
            roots.extend([path, path.parent])
    return roots


def _identity(path: Path) -> str:
    try:
        return os.path.normcase(str(path.resolve()))
    except OSError:
        return os.path.normcase(str(path))


def available_local_models() -> list[str]:
    """返回设置页下拉可用的本机模型目录（绝对路径，按扫描根顺序去重）。"""
    roots = _env_roots() + _saved_model_roots() + _default_external_roots()
    found: list[str] = []
    seen: set[str] = set()

    def add(candidate: Path) -> None:
        if not is_model_dir(candidate):
            return
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = candidate.absolute()
        identity = _identity(resolved)
        if identity in seen:
            return
        seen.add(identity)
        found.append(str(resolved))

    for root in roots:
        if not is_model_dir(root):
            try:
                children = sorted(root.iterdir(), key=lambda p: p.name.lower())
            except (OSError, ValueError):
                continue
            for child in children:
                add(child)
            continue
        add(root)
    return found


__all__ = ["MODEL_DIRS_ENV", "available_local_models", "is_model_dir"]
