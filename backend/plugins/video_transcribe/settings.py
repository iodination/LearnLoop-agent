"""E3 设置：设置分组 `video`（组 video 全局唯一，由本插件声明全部字段）。"""

from core.host import SettingsContribution, SettingsGroup, get_setting

from .service import local_models, whisper


def _check() -> list[dict]:
    ok, detail = whisper.check_models()
    dep_ok, dep_detail = whisper.check_dependencies()
    cfg = whisper.current_config()
    return [
        {"name": "转写模型", "ok": ok, "detail": detail},
        {"name": "转写依赖", "ok": dep_ok, "detail": dep_detail},
        {
            "name": "转写参数",
            "ok": True,
            "detail": (
                f"device={cfg['device']}，compute={cfg['compute']}，"
                f"language={cfg['language'] or '自动'}，"
                f"最大时长={get_setting('video.max_duration_minutes', 180)} 分钟"
            ),
        },
    ]


def _on_change(changed: dict) -> list[str]:
    whisper.clear_cache()
    keys = set(changed)
    notes: list[str] = []
    if keys & {"video.whisper_dir", "video.whisper_fallback_dir", "video.device", "video.compute"}:
        notes.append("转写模型配置已更新，模型缓存已清空，下次转写按新配置加载")
    if "video.language" in keys:
        notes.append("转写语言已更新，下次转写生效")
    if "video.max_duration_minutes" in keys:
        notes.append("最长时长上限已更新，影响后续抓取校验")
    return notes or ["视频设置已更新"]


def _validate(patch: dict, merged: dict) -> list:
    problems: list[dict] = []
    device = str(merged.get("video.device") or "cuda").lower()
    compute = str(merged.get("video.compute") or "float16").lower()
    if device not in {"cuda", "cpu"}:
        problems.append({"key": "video.device", "message": "只能是 cuda 或 cpu"})
    if device == "cpu" and compute == "float16":
        problems.append({
            "key": "video.compute",
            "message": "CPU 设备建议使用 int8 / int8_float16 / float32，float16 在部分 CPU 上不可用",
        })
    for key, label in (
        ("video.whisper_dir", "本地转写模型"),
        ("video.whisper_fallback_dir", "兜底模型"),
    ):
        value = str(merged.get(key) or "").strip()
        if value and not whisper.model_dir_ok(value):
            problems.append({
                "key": key,
                "message": (
                    f"{label}目录不可用：请选择已下载到本机的 faster-whisper 模型目录"
                    "（须存在且含 model.bin）；项目不附带模型权重"
                ),
            })
    return problems


SETTINGS = SettingsContribution(
    group=SettingsGroup(
        key="video",
        label="视频知识化",
        note="视频转写模型、设备与时长上限（由 video.transcribe 声明）",
        order=820,
    ),
    fields={
        "video.whisper_dir": {
            "type": str, "path": "dir", "allow_empty": True,
            "choices": local_models.available_local_models,
            "empty_choice_label": "未选择（请先下载本地模型；不自动选择）",
            "label": "本地转写模型（选择已下载到本机的 faster-whisper 模型）",
        },
        "video.whisper_fallback_dir": {
            "type": str, "path": "dir", "allow_empty": True,
            "choices": local_models.available_local_models,
            "empty_choice_label": "不使用兜底模型",
            "label": "兜底模型（可选，同样从已下载的本地模型中选择）",
        },
        "video.device": {
            "type": str, "choices": ["cuda", "cpu"], "label": "推理设备（cuda / cpu）",
        },
        "video.compute": {
            "type": str,
            "choices": ["float16", "int8", "int8_float16", "float32"],
            "label": "计算精度（float16 / int8 / int8_float16 / float32）",
        },
        "video.language": {
            "type": str, "allow_empty": True, "min_len": 0, "max_len": 16,
            "label": "转写语言（如 zh，留空自动检测）",
        },
        "video.max_duration_minutes": {
            "type": int, "min": 1, "max": 1440,
            "label": "单次视频时长上限（分钟，1–1440）",
        },
    },
    defaults={
        "video.whisper_dir": "",
        "video.whisper_fallback_dir": "",
        "video.device": "cuda",
        "video.compute": "float16",
        "video.language": "zh",
        "video.max_duration_minutes": 180,
    },
    check=_check,
    validate=_validate,
    on_change=_on_change,
)
