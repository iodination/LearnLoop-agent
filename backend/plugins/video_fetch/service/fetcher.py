"""视频抓取服务：yt-dlp 下载（音频优先）、时长探测与落盘。

复用旧项目 `scripts/fetch_bili.py` 的经验：
- 用 yt-dlp 的 Python API 取结构化 info（标题/时长/产物路径）；
- 默认只下音轨（ba/b）——转写只需要音频，体积与耗时都更小；
- noplaylist、Referer、重试与并发分片；临时目录用 ASCII 路径，产物再交平台文件存储；
- 需要登录的清晰度不在此处处理（仅抓公开可访问内容）。
"""

import contextvars
import os
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path

from core.host import (
    DomainError, create_workdir, file_path, save_upload, validate_outbound_url,
)

# 单次内部落盘上限（下载音频通常远小于此；平台上传接口另有 storage.max_upload_mb）
_DOWNLOAD_MAX_MB = 512

# 当前工具调用的取消事件（由 tools.py 在进入线程时绑定；yt-dlp 进度回调里检查）。
_CANCEL_EVENT = contextvars.ContextVar("video_fetch_cancel_event", default=None)


@contextmanager
def fetch_context(cancel_event=None):
    """在执行线程内绑定取消事件，供 yt-dlp 进度回调检查任务是否已被中止。"""
    token = _CANCEL_EVENT.set(cancel_event)
    try:
        yield
    finally:
        _CANCEL_EVENT.reset(token)


class FetchError(Exception):
    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(detail or code)


class _FileAdapter:
    """把普通文件对象适配成 Host API save_upload 需要的“文件名 + read(n)”。"""

    def __init__(self, path: Path):
        self.filename = path.name
        self._fp = open(path, "rb")

    def read(self, size: int = -1):
        return self._fp.read(size)

    def close(self):
        try:
            self._fp.close()
        except Exception:  # noqa: BLE001
            pass


def _pick_single(info: dict) -> dict:
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise FetchError("VIDEO_FETCH_FAILED", "链接没有可下载的视频条目")
        return entries[0]
    return info


def _locate_file(ydl, info: dict) -> Path:
    for item in info.get("requested_downloads") or []:
        candidate = item.get("filepath") or item.get("_filename")
        if candidate:
            path = Path(candidate)
            if path.exists():
                return path
            for sibling in path.parent.glob(path.stem + ".*"):
                if sibling.suffix not in {".part", ".ytdl", ".info.json"}:
                    return sibling
    guess = Path(ydl.prepare_filename(info))
    for sibling in guess.parent.glob(guess.stem + ".*"):
        if sibling.suffix not in {".part", ".ytdl", ".info.json"}:
            return sibling
    raise FetchError("VIDEO_FETCH_FAILED", "下载完成但找不到产物文件")


def download_url(url: str) -> dict:
    """下载一条视频的音频到临时目录。返回 {path, title, duration, tmpdir}。

    测试可 monkeypatch 本函数，避免真实网络访问。
    """
    try:
        import yt_dlp
    except ModuleNotFoundError as exc:
        raise FetchError(
            "VIDEO_FETCH_DEPENDENCY_MISSING",
            "未安装 yt-dlp，请按 video_fetch/README.md 安装后重试",
        ) from exc

    # SEC-03：入口层已校验过一次，这里再兜底一次（防止绕过工具/接口直接调用）。
    try:
        validate_outbound_url(url)
    except DomainError as exc:
        raise FetchError("VIDEO_FETCH_BAD_INPUT", exc.message) from exc

    cancel_event = _CANCEL_EVENT.get()
    limit_bytes = _DOWNLOAD_MAX_MB * 1024 * 1024

    def _progress(status):
        """yt-dlp 进度回调：超过体积上限或被中止时立刻中断下载。"""
        if cancel_event is not None and cancel_event.is_set():
            raise FetchError("VIDEO_FETCH_FAILED", "任务已取消，已停止下载")
        downloaded = int(status.get("downloaded_bytes") or 0)
        expected = int(status.get("total_bytes") or status.get("total_bytes_estimate") or 0)
        if downloaded > limit_bytes or expected > limit_bytes:
            raise FetchError(
                "VIDEO_FETCH_FAILED", f"下载内容超过上限 {_DOWNLOAD_MAX_MB} MB，已停止下载"
            )

    # 不用系统 TEMP / mkdtemp：测试沙箱可能拒写 mkdtemp 生成的目录。
    # 工作目录固定在平台受控数据目录（可用 MKAP_VIDEO_WORK_DIR / MKAP_WORK_DIR 覆盖）。
    try:
        tmpdir = create_workdir("video", prefix="fetch-")
    except OSError as exc:
        raise FetchError(
            "VIDEO_FETCH_FAILED",
            "视频下载工作目录不可写："
            f"{exc}；请检查平台数据目录权限，或把 MKAP_VIDEO_WORK_DIR 指向可写目录",
        ) from exc
    options = {
        "paths": {"home": tmpdir},
        "outtmpl": "audio.%(ext)s",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "warnings": False,
        "retries": 3,
        "fragment_retries": 3,
        "concurrent_fragment_downloads": 4,
        "socket_timeout": 20,
        "progress_hooks": [_progress],
        # ba/b：优先纯音频流；没有纯音频流时退回带音轨的整段
        "format": "ba/b",
    }
    if "bilibili.com" in url or "b23.tv" in url:
        options["http_headers"] = {"Referer": "https://www.bilibili.com/"}

    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=True)
            info = _pick_single(info)
            target = _locate_file(ydl, info)
        return {
            "path": target,
            "title": str(info.get("title") or url)[:500],
            "duration": float(info.get("duration") or 0.0),
            "tmpdir": tmpdir,
        }
    except FetchError:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(tmpdir, ignore_errors=True)
        message = str(exc).strip().splitlines()[0][:300] if str(exc).strip() else type(exc).__name__
        raise FetchError("VIDEO_FETCH_FAILED", f"yt-dlp 抓取失败：{message}") from exc


def persist_download(downloaded: dict) -> dict:
    """把临时下载产物存入平台文件存储，返回 {file_id, local_path, title, duration}。"""
    path = Path(downloaded["path"])
    tmpdir = downloaded.get("tmpdir") or ""
    adapter = _FileAdapter(path)
    try:
        saved = save_upload(adapter, max_mb=_DOWNLOAD_MAX_MB)
    except Exception as exc:  # noqa: BLE001
        raise FetchError("VIDEO_FETCH_FAILED", f"下载产物落盘失败：{exc}") from exc
    finally:
        adapter.close()
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)
    return {
        "file_id": saved["id"],
        "local_path": saved["path"],
        "title": str(downloaded.get("title") or path.stem)[:500],
        "duration": float(downloaded.get("duration") or 0.0),
    }


def probe_duration(path: str) -> float:
    """探测媒体时长（秒）；失败返回 0.0（未知时长不阻塞流程）。"""
    if not path or not Path(path).is_file():
        return 0.0
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        try:
            proc = subprocess.run(
                [
                    ffprobe, "-v", "error", "-show_entries", "format=duration",
                    "-of", "default=nw=1:nk=1", str(path),
                ],
                capture_output=True, text=True, timeout=30,
                encoding="utf-8", errors="ignore",
            )
            value = (proc.stdout or "").strip().splitlines()
            if proc.returncode == 0 and value:
                return max(0.0, float(value[0]))
        except Exception:  # noqa: BLE001
            pass
    try:
        import av

        with av.open(str(path), mode="r", metadata_errors="ignore") as container:
            if container.duration:
                return max(0.0, float(container.duration) / float(av.time_base))
    except Exception:  # noqa: BLE001
        pass
    return 0.0


def resolve_local_path(file_id: str, fallback: str = "") -> str:
    """按平台 file_id 解析当前落盘路径；解析不到再用记录的 local_path。"""
    if file_id:
        resolved = file_path(str(file_id))
        if resolved:
            return str(resolved)
    if fallback and Path(fallback).is_file():
        return str(fallback)
    return ""


def ffmpeg_available() -> bool:
    return bool(shutil.which("ffmpeg"))


def ytdlp_available() -> bool:
    try:
        import yt_dlp  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def quick_cleanup(path: str) -> None:
    try:
        if path and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass
