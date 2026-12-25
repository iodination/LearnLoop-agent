"""ENV-02 回归：视频临时工作目录不依赖系统 TEMP / tempfile.mkdtemp。"""

import os
import sys
import tempfile
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from core import workdirs  # noqa: E402


def _clear_env(monkeypatch):
    monkeypatch.delenv("MKAP_VIDEO_WORK_DIR", raising=False)
    monkeypatch.delenv("MKAP_WORK_DIR", raising=False)


def test_default_work_root_lives_under_platform_data_dir(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("MKAP_DATA_DIR", str(tmp_path / "data"))
    root = workdirs.work_root("video")
    assert root == (tmp_path / "data" / "work" / "video").resolve()
    assert root.is_dir()


def test_explicit_and_shared_env_overrides(tmp_path, monkeypatch):
    explicit = tmp_path / "sandbox-approved"
    monkeypatch.setenv("MKAP_VIDEO_WORK_DIR", str(explicit))
    assert workdirs.work_root("video") == explicit.resolve()
    assert explicit.is_dir()

    monkeypatch.delenv("MKAP_VIDEO_WORK_DIR")
    shared = tmp_path / "shared"
    monkeypatch.setenv("MKAP_WORK_DIR", str(shared))
    assert workdirs.work_root("video") == (shared / "video").resolve()


def test_create_workdir_does_not_call_mkdtemp_and_is_unique(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv("MKAP_DATA_DIR", str(tmp_path / "data"))

    def forbidden_mkdtemp(*_args, **_kwargs):
        raise AssertionError("受控工作目录不得再调用 tempfile.mkdtemp")

    monkeypatch.setattr(tempfile, "mkdtemp", forbidden_mkdtemp)
    first = Path(workdirs.create_workdir("video", prefix="fetch-"))
    second = Path(workdirs.create_workdir("video", prefix="fetch-"))
    assert first != second
    assert first.parent == second.parent == workdirs.work_root("video")
    assert first.name.startswith("fetch-") and second.name.startswith("fetch-")

    # 目录内普通创建、写入、改名、删除均可用（不是只有目录存在）。
    part = first / "audio.m4a.part"
    final = first / "audio.m4a"
    part.write_bytes(b"0123456789")
    os.replace(part, final)
    assert final.read_bytes() == b"0123456789"
    final.unlink()
    # 写权限探针文件必须清理干净，工作根下只留下本次执行目录。
    assert sorted(p.name for p in first.parent.iterdir()) == sorted([first.name, second.name])


def test_invalid_scope_and_unwritable_root_fail_with_clear_oserror(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        workdirs.work_root("../outside")

    not_a_dir = tmp_path / "occupied-by-file"
    not_a_dir.write_text("x", encoding="utf-8")
    monkeypatch.setenv("MKAP_VIDEO_WORK_DIR", str(not_a_dir))
    with pytest.raises(OSError):
        workdirs.create_workdir("video")
