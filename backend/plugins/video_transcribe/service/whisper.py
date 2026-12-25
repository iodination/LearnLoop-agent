"""faster-whisper 封装：模型单例缓存 + 回退链 + 反幻觉参数 + 分批流式读取。

关键取舍（参考旧项目 domains/und/whisper.py）：
- 缓存键是 (模型目录, device, compute_type)，换设备/精度不会误用同一实例；
- 回退链：主模型（配置设备/精度）→ 主模型 cpu/int8 → 兜底目录（配置设备/精度）→ 兜底 cpu/int8；
- `local_files_only=True`：只使用本地模型，绝不联网下载；
- Windows CUDA 运行库：把 site-packages/nvidia/*/bin 加入 DLL 搜索路径；
- 反幻觉参数：压缩比/对数概率/无语音阈值 + `condition_on_previous_text=False` + VAD；
- 转写返回生成器，必须逐个消费；这里边消费边看软截止时间，超时则保留已产出段并标记
  `ended_early`，由上层按段落边界推进 cursor，避免撞上平台单工具 10 分钟硬超时。
"""

import math
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from core.host import get_setting

from .errors import TranscribeError
from .quality import RawSegment

_CACHE: dict[tuple[str, str, str], tuple[object, int]] = {}
_LOCK = threading.Lock()
_DLL_PATHS_READY = False

DEFAULT_DEVICE = "cuda"
DEFAULT_COMPUTE = "float16"
DEFAULT_LANGUAGE = "zh"


def current_config() -> dict:
    return {
        "whisper_dir": str(get_setting("video.whisper_dir", "") or "").strip(),
        "fallback_dir": str(get_setting("video.whisper_fallback_dir", "") or "").strip(),
        "device": str(get_setting("video.device", DEFAULT_DEVICE) or DEFAULT_DEVICE).strip().lower(),
        "compute": str(get_setting("video.compute", DEFAULT_COMPUTE) or DEFAULT_COMPUTE).strip().lower(),
        "language": str(get_setting("video.language", DEFAULT_LANGUAGE) or "").strip(),
    }


def _ensure_cuda_dll_paths() -> None:
    global _DLL_PATHS_READY
    if _DLL_PATHS_READY or os.name != "nt":
        return
    _DLL_PATHS_READY = True
    root = Path(sys.executable).resolve().parent / "Lib" / "site-packages" / "nvidia"
    if not root.is_dir():
        return
    for directory in sorted(root.glob("*/bin")):
        if not directory.is_dir():
            continue
        try:
            os.add_dll_directory(str(directory))
        except (AttributeError, OSError):
            pass
        os.environ["PATH"] = f"{directory}{os.pathsep}{os.environ.get('PATH', '')}"


def model_dir_ok(model_dir: str) -> bool:
    if not model_dir:
        return False
    path = Path(model_dir)
    return path.is_dir() and (path / "model.bin").is_file()


def check_models() -> tuple[bool, str]:
    cfg = current_config()
    primary = cfg["whisper_dir"]
    fallback = cfg["fallback_dir"]
    if not primary and not fallback:
        return (
            False,
            "未选择转写模型：请在设置页 video.whisper_dir 选择已下载到本机的本地模型"
            "（video.whisper_fallback_dir 可选；需为 faster-whisper / CTranslate2 模型目录，含 model.bin）。"
            "项目不附带模型权重，也不会自动下载或自动选择；请先把模型下载到本机外部目录",
        )
    ok_primary = model_dir_ok(primary)
    ok_fallback = model_dir_ok(fallback)
    if ok_primary or ok_fallback:
        parts = []
        if primary:
            parts.append(f"主模型 {primary}：{'可用' if ok_primary else '不可用'}")
        if fallback:
            parts.append(f"兜底模型 {fallback}：{'可用' if ok_fallback else '不可用'}")
        return True, "；".join(parts)
    return (
        False,
        f"转写模型目录不可用：video.whisper_dir={primary or '(空)'}，"
        f"video.whisper_fallback_dir={fallback or '(空)'}；"
        "请确认目录存在且含 model.bin（faster-whisper 本地模型）",
    )


def check_dependencies() -> tuple[bool, str]:
    from . import audio

    missing: list[str] = []
    try:
        import faster_whisper  # noqa: F401
    except Exception:  # noqa: BLE001
        missing.append("faster-whisper（pip install faster-whisper）")
    if not audio.ffmpeg_available():
        missing.append("ffmpeg（加入 PATH）")
    if missing:
        return False, "转写依赖缺失：" + "；".join(missing)
    return True, "转写依赖就绪：faster-whisper 可导入，ffmpeg 在 PATH 中"


@dataclass
class ModelHandle:
    model: object
    model_dir: str
    device: str
    compute_type: str
    cached: bool
    warnings: list


def get_model(model_dir: str, device: str, compute_type: str) -> ModelHandle:
    key = (str(model_dir), device, compute_type)
    with _LOCK:
        hit = _CACHE.get(key)
        if hit is not None:
            return ModelHandle(hit[0], key[0], device, compute_type, True, [])

        if not model_dir or not Path(model_dir).is_dir():
            raise TranscribeError(
                "VIDEO_TRANSCRIBE_MODEL_MISSING",
                f"模型目录不存在：{model_dir or '(未配置)'}",
            )
        if not (Path(model_dir) / "model.bin").is_file():
            raise TranscribeError(
                "VIDEO_TRANSCRIBE_MODEL_MISSING",
                f"模型目录缺少 model.bin（需 faster-whisper / CTranslate2 模型）：{model_dir}",
            )
        try:
            _ensure_cuda_dll_paths()
            from faster_whisper import WhisperModel
        except ModuleNotFoundError as exc:
            raise TranscribeError(
                "VIDEO_TRANSCRIBE_DEPENDENCY_MISSING",
                f"缺少依赖 faster-whisper：{getattr(exc, 'name', str(exc))}",
            ) from exc
        except Exception as exc:  # noqa: BLE001
            raise TranscribeError(
                "VIDEO_TRANSCRIBE_MODEL_MISSING",
                f"{device}/{compute_type}: {type(exc).__name__}: {exc}",
            ) from exc

        started = time.perf_counter()
        try:
            model = WhisperModel(
                str(model_dir),
                device=device,
                compute_type=compute_type,
                local_files_only=True,
            )
        except Exception as exc:  # noqa: BLE001
            raise TranscribeError(
                "VIDEO_TRANSCRIBE_MODEL_MISSING",
                f"模型加载失败（{device}/{compute_type}）：{type(exc).__name__}: {exc}",
            ) from exc
        _CACHE[key] = (model, int((time.perf_counter() - started) * 1000))
        return ModelHandle(model, key[0], device, compute_type, False, [])


def load_with_fallback(*, force_cpu: bool = False) -> ModelHandle:
    cfg = current_config()
    primary = cfg["whisper_dir"]
    fallback = cfg["fallback_dir"]
    device = cfg["device"]
    compute = cfg["compute"]
    if force_cpu:
        device, compute = "cpu", "int8"

    attempts: list[tuple[str, str, str]] = []
    if primary:
        attempts.append((primary, device, compute))
        if device != "cpu":
            attempts.append((primary, "cpu", "int8"))
    if fallback:
        attempts.append((fallback, device, compute))
        if device != "cpu":
            attempts.append((fallback, "cpu", "int8"))
    # 去重并保持优先级
    seen: set = set()
    ordered = []
    for item in attempts:
        if item not in seen:
            seen.add(item)
            ordered.append(item)

    if not ordered:
        raise TranscribeError(
            "VIDEO_TRANSCRIBE_MODEL_MISSING",
            "未选择转写模型：请在设置页 video.whisper_dir 选择已下载到本机的本地模型"
            "（项目不附带模型权重、不自动下载或自动选择）",
        )

    errors: list[str] = []
    for model_dir, dev, comp in ordered:
        try:
            handle = get_model(model_dir, dev, comp)
            if (dev, comp) != (device, compute):
                handle.warnings.append(
                    f"主配置 {device}/{compute} 不可用，已降级为 {dev}/{comp}"
                )
            if primary and Path(model_dir) != Path(primary):
                handle.warnings.append(f"已使用兜底模型：{Path(model_dir).name}")
            return handle
        except TranscribeError as exc:
            errors.append(
                f"{Path(model_dir).name}[{dev}/{comp}]: {exc.detail or exc.code}"
            )
    raise TranscribeError(
        "VIDEO_TRANSCRIBE_MODEL_MISSING",
        "；".join(errors[-3:]) or "未配置可用的模型目录",
    )


def transcribe_audio(
    audio_path: str,
    handle: ModelHandle,
    offset_sec: float,
    language: str = "zh",
    *,
    soft_deadline_sec: float = 400.0,
) -> tuple[list[RawSegment], dict]:
    """转写一个音频窗口；返回 (原始分段列表, meta)。

    分段起止时间已加上 offset_sec（绝对秒）。若消费生成器期间超过软截止时间，
    就停在已产出的最后一个分段边界，meta['ended_early'] 为 True。
    """
    try:
        from faster_whisper.vad import VadOptions
    except ModuleNotFoundError as exc:
        raise TranscribeError(
            "VIDEO_TRANSCRIBE_DEPENDENCY_MISSING",
            f"缺少依赖 faster-whisper：{getattr(exc, 'name', str(exc))}",
        ) from exc

    kwargs = dict(
        language=(language or None),
        beam_size=5,
        vad_filter=True,
        vad_parameters=VadOptions(min_silence_duration_ms=500),
        compression_ratio_threshold=2.4,
        log_prob_threshold=-1.0,
        no_speech_threshold=0.6,
        # 切断前文对后续解码的条件依赖：重复循环的主要入口
        condition_on_previous_text=False,
        word_timestamps=False,
    )

    started = time.monotonic()
    segments: list[RawSegment] = []
    last_end = 0.0
    ended_early = False
    info = None
    try:
        raw_segments, info = handle.model.transcribe(str(audio_path), **kwargs)
        for index, item in enumerate(raw_segments, start=1):
            rel_start = float(getattr(item, "start", 0.0) or 0.0)
            rel_end = float(getattr(item, "end", 0.0) or 0.0)
            avg_logprob = float(getattr(item, "avg_logprob", 0.0) or 0.0)
            probability = float(getattr(item, "probability", 0.0) or 0.0)
            # 新版 faster-whisper 的 Segment 不保证有 probability；用 avg_logprob 换算
            if probability <= 0 and avg_logprob:
                probability = max(0.0, min(1.0, math.exp(avg_logprob)))
            segments.append(RawSegment(
                index=index,
                start=offset_sec + rel_start,
                end=offset_sec + rel_end,
                text=(getattr(item, "text", "") or "").strip(),
                probability=probability,
                avg_logprob=avg_logprob,
                no_speech_prob=float(getattr(item, "no_speech_prob", 0.0) or 0.0),
                compression_ratio=float(getattr(item, "compression_ratio", 0.0) or 0.0),
            ))
            last_end = max(0.0, rel_end)
            if time.monotonic() - started > soft_deadline_sec and segments:
                ended_early = True
                break
    except TranscribeError:
        raise
    except Exception as exc:  # noqa: BLE001
        text = str(exc).lower()
        cuda_markers = ("cublas", "cudnn", "cudart", "cuda", "out of memory",
                        "no kernel image", "dll")
        if any(marker in text for marker in cuda_markers):
            raise TranscribeError(
                "VIDEO_TRANSCRIBE_MODEL_MISSING", f"CUDA 推理失败：{type(exc).__name__}: {exc}"
            ) from exc
        raise TranscribeError(
            "VIDEO_TRANSCRIBE_FAILED", f"{type(exc).__name__}: {exc}"
        ) from exc

    meta = {
        "ended_early": ended_early,
        "last_end": last_end,
        "language": getattr(info, "language", None) if info is not None else None,
    }
    return segments, meta


def clear_cache() -> None:
    with _LOCK:
        _CACHE.clear()
