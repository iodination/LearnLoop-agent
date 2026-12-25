"""作业要求解析编排：输入分发 → 解析 → 持久化。"""

from core.host import file_path, get_setting

from . import parser as parser_service
from . import store
from .errors import TutorParseError

_KINDS = ("text", "doc", "image")
_LEVELS = ("L1", "L2", "L3", "L4")


def _resolve_level() -> str:
    level = str(get_setting("tutor.default_level", "L1") or "L1").strip()
    return level if level in _LEVELS else "L1"


def parse_assignment(raw_input="", raw_kind="text", file_id=None) -> dict:
    """解析作业要求并落库，返回契约 data。"""
    kind = str(raw_kind or "text").strip().lower()
    if kind not in _KINDS:
        raise TutorParseError(
            "TUTOR_PARSE_BAD_INPUT", f"raw_kind 必须为 text / doc / image，收到：{raw_kind}"
        )
    raw = "" if raw_input is None else str(raw_input)
    fid = "" if file_id is None else str(file_id).strip()

    if kind == "text":
        if not raw.strip():
            raise TutorParseError("TUTOR_PARSE_EMPTY_INPUT", "作业要求不能为空")
        analysis = parser_service.analyze_text(raw)
        items, constraints = analysis["items"], analysis["constraints"]
        title = parser_service.derive_title(items, raw, analysis.get("title_hint", ""))
        stored_raw = raw.strip()
    elif kind == "doc":
        if not fid:
            raise TutorParseError("TUTOR_PARSE_EMPTY_INPUT", "上传文档缺少 file_id")
        path = file_path(fid)
        if not path:
            raise TutorParseError("TUTOR_PARSE_FILE_NOT_FOUND", f"文件 {fid} 不存在")
        try:
            text = parser_service.read_document(path)
        except TutorParseError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise TutorParseError("TUTOR_PARSE_FAILED", f"{type(exc).__name__}: {exc}") from exc
        analysis = parser_service.analyze_text(text)
        items, constraints = analysis["items"], analysis["constraints"]
        title = parser_service.derive_title(items, text, analysis.get("title_hint", "")) or fid
        stored_raw = raw.strip()
    else:  # image
        model = str(get_setting("tutor.multimodal_model", "") or "").strip()
        if not model:
            raise TutorParseError(
                "TUTOR_PARSE_MULTIMODAL_MISSING",
                "未配置截图解析多模态模型，请改粘贴文字，或先在设置中配置 tutor.multimodal_model",
            )
        if not fid:
            raise TutorParseError("TUTOR_PARSE_EMPTY_INPUT", "上传截图缺少 file_id")
        path = file_path(fid)
        if not path:
            raise TutorParseError("TUTOR_PARSE_FILE_NOT_FOUND", f"文件 {fid} 不存在")
        items, constraints = parser_service.parse_image_file(path, model, raw)
        title = parser_service.derive_title(items, raw) or fid
        stored_raw = raw.strip()
        analysis = {
            "items": items,
            "constraints": constraints,
            "requirements": (
                [
                    {"id": f"R{i}", "kind": "deliverable", "text": text, "section": "截图"}
                    for i, text in enumerate(items, 1)
                ]
                + [
                    {"id": f"C{i}", "kind": "constraint", "text": text, "section": "截图"}
                    for i, text in enumerate(constraints, 1)
                ]
            ),
            "reference": [],
            "parser_version": parser_service.PARSER_VERSION,
            "needs_confirmation": False,
        }

    try:
        assignment_id = store.create_assignment(
            title=title,
            raw_input=stored_raw,
            raw_kind=kind,
            items=items,
            constraints=constraints,
            assist_level=_resolve_level(),
            analysis=analysis,
        )
    except TutorParseError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise TutorParseError("TUTOR_PARSE_DB_FAILED", f"{type(exc).__name__}: {exc}") from exc
    return {"assignment_id": assignment_id, "items": items, "constraints": constraints}
