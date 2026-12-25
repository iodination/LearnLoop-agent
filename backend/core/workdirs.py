"""平台受控工作目录：给插件存放临时下载/转写中间产物。

为什么不直接用 `tempfile.mkdtemp()`：在受限 Windows 测试沙箱里，系统 TEMP
可能指向进程无权创建/写入子项的位置（或 mkdtemp 生成的 0700 目录与沙箱身份
不匹配）。这里把工作目录固定在平台自己的数据目录（MKAP_DATA_DIR）下，用普通
`os.mkdir` 创建随机子目录，不复用系统临时目录，也不依赖 mkdtemp。

解析优先级（scope=video 时）：
  1. MKAP_VIDEO_WORK_DIR：显式指定的该能力专用可写目录；
  2. MKAP_WORK_DIR：所有能力共享的工作根，下面按 scope 建子目录；
  3. MKAP_DATA_DIR/work/<scope>：默认，跟随平台数据目录（生产 data/，测试隔离 tmp）。

这些目录只放短期中间产物；产物最终仍由平台 save_upload 落到上传目录。
"""

from __future__ import annotations

import os
import re
import secrets
from pathlib import Path

from config.settings import data_dir

_SCOPE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_PREFIX_BAD_RE = re.compile(r"[^A-Za-z0-9_-]+")


def work_root(scope: str) -> Path:
    """返回并确保存在该能力的可写工作根目录（绝对路径）。"""
    name = str(scope or "").strip()
    if not _SCOPE_RE.fullmatch(name):
        raise ValueError(f"非法工作目录 scope：{scope!r}")
    specific_raw = str(os.environ.get(f"MKAP_{name.upper()}_WORK_DIR") or "").strip()
    generic_raw = str(os.environ.get("MKAP_WORK_DIR") or "").strip()
    if specific_raw:
        base = Path(os.path.expandvars(specific_raw)).expanduser()
    elif generic_raw:
        base = Path(os.path.expandvars(generic_raw)).expanduser() / name
    else:
        base = data_dir() / "work" / name
    base.mkdir(parents=True, exist_ok=True)
    return base.resolve()


def _probe_writable(base: Path) -> None:
    """在目标目录内验证创建、写入、改名、删除全部可行；失败抛 OSError。"""
    token = secrets.token_hex(6)
    probe = base / f".write-probe-{token}"
    renamed = base / f".write-probe-{token}.renamed"
    try:
        with open(probe, "w", encoding="ascii") as handle:
            handle.write("ok")
        os.replace(probe, renamed)
    finally:
        for path in (probe, renamed):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass


def create_workdir(scope: str, prefix: str = "work-") -> str:
    """在 work_root(scope) 下创建一个唯一、已做写权限预检的子目录并返回绝对路径。"""
    base = work_root(scope)
    _probe_writable(base)
    clean_prefix = _PREFIX_BAD_RE.sub("_", str(prefix or "work-")).strip("_-") or "work"
    clean_prefix = clean_prefix[:40] + "-"
    for _ in range(8):
        target = base / f"{clean_prefix}{secrets.token_hex(8)}"
        try:
            os.mkdir(target)
            return str(target.resolve())
        except FileExistsError:
            continue
    raise OSError(f"无法在 {base} 创建唯一工作子目录（随机名连续冲突）")


__all__ = ["work_root", "create_workdir"]
