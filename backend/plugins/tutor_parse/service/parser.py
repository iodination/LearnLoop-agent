"""作业要求解析：结构清洗 → 要求抽取 → 约束分类；截图仍走多模态模型。

文本/DOCX 路径必须完全确定性（不依赖生成式模型）：
- 先识别 Markdown 标题、纯文本章节标题、目录、表格和列表；
- 有明确“作业要求/任务内容”等章节时，只从该章节抽取需要完成的任务；
- 题目原文、票种表、补充约定等只作为参考资料，绝不变成步骤；
- 保留原有 items/constraints 两个字段供旧调用方使用，同时输出可追溯的 requirements。
"""

import base64
import json
import mimetypes
import re
from pathlib import Path

from core.host import llm_chat

from .errors import TutorParseError

# v2：结构感知解析。旧记录没有该版本号，读取时会被重新解析或标记为陈旧。
PARSER_VERSION = 2
SUPPORTED_DOC_EXTS = {".txt", ".md", ".markdown", ".text", ".docx"}

_MD_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_CN_SECTION_RE = re.compile(r"^[一二三四五六七八九十百]+[、.．]\s*\S")
_BULLET_RE = re.compile(
    r"^\s*(?:[-*+•·]\s+(?:\[[ xX]\]\s*)?|\d+\s*[.、)）]\s*|[（(]\s*\d+\s*[)）]\s*|"
    r"[一二三四五六七八九十]+\s*[、.）)]\s*)"
)
_SPLIT_RE = re.compile(r"[。；;！!？?\n]+")
_CONSTRAINT_RE = re.compile(
    r"(必须|不得|不能|禁止|严禁|至少|不少于|不超过|至多|最多|字数|页数|行距|字体|字号|"
    r"格式|截止|严格遵守|须|需提交|需要提交|提交方式|提交时间|提交格式|提交平台|"
    r"提交要求|文件命名|命名规范|查重率)"
)
_STRONG_SECTION_RE = re.compile(
    r"(作业要求|任务要求|作业内容|任务内容|作答要求|答题要求|实验要求|实践要求|项目要求|"
    r"实训要求|课后作业|课后任务|本章作业|需要完成的任务)"
)
_CONSTRAINT_SECTION_RE = re.compile(r"(格式要求|提交要求|评分标准|评分细则|考核要求|注意事项)")
_TOC_WORDS = {"目录", "table of contents", "contents", "contents list"}
_GENERIC_TITLES = {
    "题目描述", "题目", "作业", "作业要求", "任务", "任务描述", "题目要求", "目录",
    "table of contents", "作业内容", "任务内容", "作业题目", "实验名称", "实验题目",
}
_CN_ACTION_START_RE = re.compile(
    r"^(?:请|完成|设计|编写|提交|回答|解释|计算|分析|说明|论述|证明|阅读|总结|实现|"
    r"绘制|列出|给出|制定|调研|撰写|整理|复述|比较|查询|收集|观察|测试|复习|预习|"
    r"结合|根据|输入|描述|阐述|讨论|写|画|做|举)"
)
_METADATA_RE = re.compile(
    r"^(?:题目编号|题目名称|所属课程|考核方法|课程名称|学生姓名|姓名|学号|班级|专业|"
    r"指导教师|任课教师|提交日期|日期|版本|作者|学院|学校|audience|author|date|version)"
    r"\s*[:：]\s*",
    re.IGNORECASE,
)
_LABEL_ONLY_RE = re.compile(r"^(?:要求|说明|注意|备注)\s*[:：]\s*(.+)$")
_SEPARATOR_CELL_RE = re.compile(r"^:?-{1,}:?$")


def _dedup(seq: list[str]) -> list[str]:
    return list(dict.fromkeys(s for s in (str(x).strip() for x in seq) if s))


def _clean_inline(text: str) -> str:
    value = str(text or "")
    value = re.sub(r"<br\s*/?>", " ", value, flags=re.IGNORECASE)
    value = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"</?[A-Za-z][^>]*>", " ", value)
    value = value.replace("**", "").replace("__", "").replace("`", "")
    value = value.replace("\\|", "|")
    return re.sub(r"[ \t\u00a0]+", " ", value).strip()


def _join_wrapped(left: str, right: str) -> str:
    if not left:
        return right
    if not right:
        return left
    if re.search(r"[A-Za-z0-9]$", left) and re.match(r"^[A-Za-z0-9]", right):
        return left + " " + right
    return left + right


def _heading_text(text: str) -> str:
    return _clean_inline(text).strip().strip("：:").strip()


def _plain_heading(line: str):
    """识别非 Markdown 的章节标题；返回 (heading, 同行正文) 或 None。"""
    raw = str(line or "").strip()
    if not raw or len(raw) > 48:
        return None
    lowered = raw.rstrip("：:").strip().lower()
    if lowered in _TOC_WORDS:
        return _heading_text(raw), ""
    # “一、设计测试用例”是中文序号任务，不是章节标题；根据动作动词区分。
    cn = _CN_SECTION_RE.match(raw)
    if cn and not _CN_ACTION_START_RE.match(raw[2:].lstrip("、.． ")):
        if raw[-1] not in "，,：:":
            return _heading_text(raw), ""
    if _BULLET_RE.match(raw) or raw.endswith(("。", "；", "！", "？", ";", "!", "?")):
        return None
    marker = re.match(
        r"^(?:[一二三四五六七八九十百]+[、.．]\s*)?"
        r"(作业要求|任务要求|作业内容|任务内容|作答要求|答题要求|实验要求|实践要求|项目要求|"
        r"实训要求|课后作业|课后任务|本章作业)\s*[:：]?\s*(.*)$",
        raw,
    )
    if marker and marker.group(2) and len(marker.group(2)) > 80:
        return None
    if marker:
        return marker.group(1), marker.group(2).strip()
    if _CONSTRAINT_SECTION_RE.search(raw) and len(raw) <= 24:
        return _heading_text(raw), ""
    return None


def _section_kind(heading: str) -> str:
    text = str(heading or "").strip()
    lower = text.lower()
    if not text:
        return "reference"
    if lower in _TOC_WORDS or re.sub(r"\s+", "", lower) in {"目录", "tableofcontents"}:
        return "toc"
    if _STRONG_SECTION_RE.search(text):
        return "requirements"
    if _CONSTRAINT_SECTION_RE.search(text):
        return "constraints"
    return "reference"


def _looks_pipe_table(line: str) -> bool:
    text = str(line or "").strip()
    # DOCX 读取器把表格行输出为 “单元格 | 单元格”（无外层竖线），与 Markdown 的
    # 外框写法都要识别；普通正文中偶尔出现的单个竖线不构成表格。
    return text.count("|") >= 1 and (
        text.startswith("|") or text.endswith("|") or " | " in text
    )


def _looks_tsv_table(line: str) -> bool:
    return "\t" in str(line or "").strip()


def _cells_pipe(line: str) -> list[str]:
    text = str(line or "").strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    return [_clean_inline(cell) for cell in re.split(r"(?<!\\)\|", text)]


def _is_separator_row(cells: list[str]) -> bool:
    nonempty = [c for c in cells if c]
    return bool(nonempty) and all(_SEPARATOR_CELL_RE.match(c) for c in nonempty)


def _rows_to_table(rows: list[list[str]]) -> dict | None:
    """把原始行转为 {headers, data}；分隔行、空行不是数据。"""
    kept = [r for r in rows if any(str(c).strip() for c in r) and not _is_separator_row(r)]
    if not kept:
        return None
    headers = kept[0] if len(kept) >= 2 else []
    data = kept[1:] if len(kept) >= 2 else []
    return {"headers": headers, "data": data}


def _table_records(table: dict) -> list[str]:
    headers = [str(h).strip() for h in (table.get("headers") or [])]
    out: list[str] = []
    for row in table.get("data") or []:
        cells = [str(c).strip() for c in row]
        if headers and len(headers) == len(cells):
            pairs = [f"{h}：{v}" for h, v in zip(headers, cells) if v]
            if pairs:
                out.append("；".join(pairs))
                continue
        joined = " | ".join(c for c in cells if c)
        if joined:
            out.append(joined)
    return out


_DENY_REQUIREMENT_COLUMN = re.compile(
    r"(序号|编号|题号|分值|分数|权重|得分|占比|比例|完成时间|截止时间|提交时间|备注|类型)"
)
_PREFER_REQUIREMENT_COLUMN = re.compile(r"(要求|任务|内容|描述|题目|作答|问题|目标|活动)")


def _requirement_table_texts(table: dict) -> list[str]:
    """从“作业要求”章节的表格中取任务列；序号/分值/表头绝不成为任务。"""
    headers = [str(h).strip() for h in (table.get("headers") or [])]
    data = table.get("data") or []
    if not headers or not data:
        return []
    chosen = [
        idx for idx, header in enumerate(headers)
        if header and _PREFER_REQUIREMENT_COLUMN.search(header)
        and not _DENY_REQUIREMENT_COLUMN.search(header)
    ]
    if not chosen:
        chosen = [
            idx for idx, header in enumerate(headers)
            if header and not _DENY_REQUIREMENT_COLUMN.search(header)
        ]
    out: list[str] = []
    for row in data:
        for idx in chosen:
            if idx < len(row):
                text = _clean_inline(row[idx])
                if text:
                    out.append(text)
    return out


def _parse_table(lines: list[str], tsv: bool) -> dict | None:
    rows: list[list[str]] = []
    if tsv:
        for line in lines:
            cells = [_clean_inline(c) for c in str(line).split("\t")]
            if any(cells):
                rows.append(cells)
    else:
        for line in lines:
            cells = _cells_pipe(line)
            if any(cells):
                rows.append(cells)
    return _rows_to_table(rows)


def _sentence_parts(text: str) -> list[str]:
    value = _clean_inline(text)
    parts = [p.strip(" \t，,") for p in _SPLIT_RE.split(value) if p.strip(" \t，,")]
    return _dedup(parts)


def _parse_section_lines(lines: list[str]) -> dict:
    """返回普通句子与表格；表格按行/列整体处理，不把竖线或表头当句子。"""
    sentences: list[str] = []
    tables: list[dict] = []
    index = 0
    total = len(lines)

    while index < total:
        raw = str(lines[index] or "")
        stripped = raw.strip()
        if not stripped:
            index += 1
            continue
        if _looks_pipe_table(raw) or _looks_tsv_table(raw):
            tsv = _looks_tsv_table(raw) and not _looks_pipe_table(raw)
            probe = _looks_tsv_table if tsv else _looks_pipe_table
            group = [raw]
            index += 1
            while index < total and probe(lines[index] or ""):
                group.append(lines[index])
                index += 1
            table = _parse_table(group, tsv=tsv)
            if table:
                tables.append(table)
            continue
        bullet = _BULLET_RE.match(raw)
        if bullet:
            content = _clean_inline(raw[bullet.end():])
            index += 1
            while index < total:
                nxt = str(lines[index] or "")
                if not nxt.strip() or _looks_pipe_table(nxt) or _looks_tsv_table(nxt):
                    break
                if _BULLET_RE.match(nxt):
                    break
                # 一行一个任务的常见写法：紧跟的“要求/说明/注意：”是约束标签，
                # 不是上一条任务的折行。
                if re.match(r"^(?:要求|说明|注意|备注|格式要求|提交要求)\s*[:：]", nxt.strip()):
                    break
                if _plain_heading(nxt):
                    break
                content = _join_wrapped(content, _clean_inline(nxt))
                index += 1
            sentences.extend(_sentence_parts(content))
            continue
        # 纯文本章节标题行本身不是正文（容错：调用方偶发传入未切分的标题）。
        if _plain_heading(raw):
            index += 1
            continue
        # 未带项目符号的正文按行保留边界；同一行内的句号/分号仍拆成独立条目。
        sentences.extend(_sentence_parts(stripped))
        index += 1
    return {"sentences": _dedup(sentences), "tables": tables}


def _split_sections(text: str) -> list[dict]:
    sections: list[dict] = [{"heading": "", "level": 0, "lines": []}]
    for raw in str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.rstrip()
        md = _MD_HEADING_RE.match(line)
        if md:
            sections.append({
                "heading": _heading_text(md.group(2)),
                "level": len(md.group(1)),
                "lines": [],
            })
            continue
        plain = _plain_heading(line)
        if plain:
            heading, inline = plain
            sections.append({"heading": heading, "level": 1, "lines": []})
            if inline:
                sections[-1]["lines"].append(inline)
            continue
        sections[-1]["lines"].append(line)
    return sections


def _is_noise(text: str) -> bool:
    value = str(text or "").strip()
    if not value:
        return True
    lower = value.lower()
    if lower in _TOC_WORDS or lower in {g.lower() for g in _GENERIC_TITLES}:
        return True
    if _METADATA_RE.match(value):
        return True
    if re.fullmatch(r"[-_=*—–\s]+", value):
        return True
    if re.fullmatch(r"\d+|[（(]\d+[)）]|[一二三四五六七八九十百]+[、.．）)]?", value):
        return True
    if re.search(r"(?:\.{3,}|…{2,})\s*\d*$", value):
        return True
    if value.startswith("#") or value.count("|") >= 2:
        return True
    return False


def _classify(text: str) -> tuple[str, str]:
    """返回 (kind, cleaned_text)，kind 为 deliverable / constraint / noise。"""
    value = _clean_inline(text).strip()
    if _is_noise(value):
        return "noise", ""
    label = _LABEL_ONLY_RE.match(value)
    if label:
        value = label.group(1).strip()
    value = value.strip(" \t，,。；;")
    if not value or _is_noise(value):
        return "noise", ""
    if _CONSTRAINT_RE.search(value):
        return "constraint", value
    return "deliverable", value


def _guess_title(parsed_sections: list[dict]) -> str:
    for section in parsed_sections:
        if _section_kind(section.get("heading", "")) != "reference":
            continue
        for sentence in section.get("sentences") or []:
            value = _clean_inline(sentence).strip()
            if not value or len(value) > 40 or _is_noise(value):
                continue
            if value.endswith(("。", "；", "！", "？", ";", "!", "?")):
                continue
            if re.search(r"[，,：:]", value):
                continue
            return value[:80]
    return ""


def analyze_text(text: str) -> dict:
    """结构感知解析入口，返回旧字段与可追溯的新字段。"""
    raw = str(text or "")
    if not raw.strip():
        raise TutorParseError("TUTOR_PARSE_FAILED", "未提取到有效的作业要求内容")
    sections: list[dict] = []
    for section in _split_sections(raw):
        parsed = _parse_section_lines(section["lines"])
        parsed["heading"] = section["heading"]
        parsed["kind"] = _section_kind(section["heading"])
        sections.append(parsed)

    def candidates(parsed: dict) -> list[str]:
        out = list(parsed.get("sentences") or [])
        for table in parsed.get("tables") or []:
            out.extend(_requirement_table_texts(table))
        return out

    requirement_sections = [
        s for s in sections if s["kind"] == "requirements" and candidates(s)
    ]
    explicit = bool(requirement_sections)
    if explicit:
        chosen = [
            s for s in sections if s["kind"] in {"requirements", "constraints"}
        ]
    else:
        chosen = [s for s in sections if s["kind"] != "toc"]

    items: list[str] = []
    constraints: list[str] = []
    requirements: list[dict] = []
    seen_items: set[str] = set()
    seen_constraints: set[str] = set()
    for section in chosen:
        for text in candidates(section):
            kind, cleaned = _classify(text)
            if kind == "noise":
                continue
            if kind == "deliverable":
                if cleaned in seen_constraints or cleaned in seen_items:
                    continue
                seen_items.add(cleaned)
                items.append(cleaned)
                requirements.append({
                    "id": f"R{len(items)}",
                    "kind": "deliverable",
                    "text": cleaned,
                    "section": section.get("heading") or "",
                })
            else:
                if cleaned in seen_constraints or cleaned in seen_items:
                    continue
                seen_constraints.add(cleaned)
                constraints.append(cleaned)
                requirements.append({
                    "id": f"C{len(constraints)}",
                    "kind": "constraint",
                    "text": cleaned,
                    "section": section.get("heading") or "",
                })

    if not items:
        raise TutorParseError("TUTOR_PARSE_FAILED", "未提取到有效的作业要求内容")

    reference: list[str] = []
    for section in sections:
        if section["kind"] in {"toc", "requirements", "constraints"}:
            continue
        for sentence in section.get("sentences") or []:
            value = _clean_inline(sentence)
            if value and not _is_noise(value):
                reference.append(value)
        for table in section.get("tables") or []:
            reference.extend(_table_records(table))

    return {
        "items": _dedup(items),
        "constraints": _dedup(constraints),
        "requirements": requirements,
        "reference": _dedup(reference),
        "title_hint": _guess_title(sections),
        "parser_version": PARSER_VERSION,
        "needs_confirmation": False,
    }


def split_segments(text: str) -> list[str]:
    """兼容旧接口：返回文本里清洗后的有序句子片段。"""
    out: list[str] = []
    for section in _split_sections(text):
        if _section_kind(section["heading"]) == "toc":
            continue
        out.extend(_parse_section_lines(section["lines"])["sentences"])
    return _dedup(out)


def parse_text_content(text: str) -> tuple[list[str], list[str]]:
    """确定性拆分作业要求：返回 (items, constraints)。"""
    analysis = analyze_text(text)
    return list(analysis["items"]), list(analysis["constraints"])


def derive_title(items: list[str], fallback_text: str = "", title_hint: str = "") -> str:
    hint = str(title_hint or "").strip()
    if hint:
        return hint[:80]
    base = (items[0] if items else "") or str(fallback_text or "").strip().splitlines()[0:1]
    if isinstance(base, list):
        base = base[0] if base else ""
    text = str(base or "").strip()
    return text[:80]


def decode_document(raw: bytes) -> str:
    """按 UTF-8（含 BOM）优先、GB18030 兜底解码文档字节。"""
    if not raw:
        raise TutorParseError("TUTOR_PARSE_FAILED", "文档内容为空")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise TutorParseError("TUTOR_PARSE_FAILED", "文档编码无法识别，请改为粘贴文字")


def _read_docx_text(path: str) -> str:
    """按正文顺序读取 DOCX 段落与表格；表格行用 ` | ` 交给同一结构解析器。"""
    from zipfile import ZipFile

    try:
        with ZipFile(path) as package:
            if "word/document.xml" not in package.namelist():
                raise TutorParseError("TUTOR_PARSE_FAILED", "DOCX 文档结构无效，请另存为标准 .docx")
            if sum(item.file_size for item in package.infolist()) > 512 * 1024 * 1024:
                raise TutorParseError("TUTOR_PARSE_FAILED", "DOCX 解压后超过 512 MB，请拆分后上传")
    except TutorParseError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise TutorParseError("TUTOR_PARSE_FAILED", f"DOCX 文档无法读取：{exc}") from exc
    try:
        from docx import Document
        from docx.table import Table
    except ModuleNotFoundError as exc:
        raise TutorParseError(
            "TUTOR_PARSE_FAILED", "暂不能读取 DOCX：服务端未安装 python-docx，可另存为 txt/md 或粘贴文字"
        ) from exc
    try:
        document = Document(path)
        lines: list[str] = []
        if hasattr(document, "iter_inner_content"):
            blocks = document.iter_inner_content()
        else:
            raise TutorParseError("TUTOR_PARSE_FAILED", "python-docx 版本过旧，请升级后读取 DOCX")
        for block in blocks:
            if isinstance(block, Table):
                for row in block.rows:
                    cells = [re.sub(r"\s+", " ", cell.text).strip() for cell in row.cells]
                    if any(cells):
                        lines.append(" | ".join(cells))
            else:
                text = str(getattr(block, "text", "") or "").strip()
                if text:
                    lines.append(text)
        return "\n".join(lines)
    except TutorParseError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise TutorParseError("TUTOR_PARSE_FAILED", f"DOCX 文档解析失败：{exc}") from exc


def read_document(path: str) -> str:
    """读取 txt/md/docx 文档并提取正文；不支持的格式给出可读错误。"""
    p = Path(str(path or ""))
    if not str(path or "").strip():
        raise TutorParseError("TUTOR_PARSE_FILE_NOT_FOUND", "文档路径为空")
    suffix = p.suffix.lower()
    if suffix and suffix not in SUPPORTED_DOC_EXTS:
        raise TutorParseError(
            "TUTOR_PARSE_FAILED",
            f"暂不支持 {suffix} 文档，请上传 txt/md/docx 或改为粘贴文字",
        )
    if suffix == ".docx":
        if not p.is_file():
            raise TutorParseError("TUTOR_PARSE_FILE_NOT_FOUND", "文档读取失败：文件不存在")
        return _read_docx_text(str(p))
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise TutorParseError("TUTOR_PARSE_FILE_NOT_FOUND", f"文档读取失败：{exc}") from exc
    text = decode_document(raw)
    if not text.strip():
        raise TutorParseError("TUTOR_PARSE_FAILED", "未提取到有效的作业要求内容")
    return text


def _extract_json(text: str):
    content = str(text or "").strip()
    if content.startswith("```"):
        content = re.sub(r"^```[a-zA-Z]*\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    try:
        return json.loads(content)
    except (json.JSONDecodeError, TypeError):
        pass
    start, end = content.find("{"), content.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(content[start : end + 1])
        except json.JSONDecodeError:
            return None
    return None


def _clean_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return _dedup([str(v) for v in value if str(v).strip()])


def parse_image_file(path: str, model: str, context_text: str = "") -> tuple[list[str], list[str]]:
    """调用多模态模型解析截图作业；模型失败/返回不可用时抛结构化错误。"""
    p = Path(str(path or ""))
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise TutorParseError("TUTOR_PARSE_FILE_NOT_FOUND", f"截图读取失败：{exc}") from exc
    if not raw:
        raise TutorParseError("TUTOR_PARSE_FAILED", "截图文件为空")
    mime = mimetypes.guess_type(p.name)[0] or "image/png"
    if not mime.startswith("image/"):
        mime = "image/png"
    encoded = base64.b64encode(raw).decode("ascii")
    messages = [
        {
            "role": "system",
            "content": (
                "你是作业要求解析器。只输出 JSON："
                '{"items": ["需要完成的条目"], "constraints": ["格式/字数/截止等约束"]}；'
                "不要编造截图中不存在的要求。只抽取需要学生完成的任务，"
                "标题、目录、题号、表头、题目背景与规则表不要作为 items。"
            ),
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": "请解析截图中的作业要求，按约定 JSON 返回。"
                    + (f"\n补充文字：{context_text}" if str(context_text or "").strip() else ""),
                },
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}},
            ],
        },
    ]
    try:
        resp = llm_chat(messages, model=str(model), temperature=0.0, max_tokens=1200)
        message = (resp or {}).get("message")
        content = getattr(message, "content", "") if message is not None else ""
    except Exception as exc:  # noqa: BLE001
        raise TutorParseError("TUTOR_PARSE_LLM_FAILED", f"截图解析模型调用失败：{exc}") from exc
    payload = _extract_json(content)
    if not isinstance(payload, dict):
        raise TutorParseError("TUTOR_PARSE_LLM_FAILED", "截图解析模型返回格式无法识别")
    items = _clean_list(payload.get("items"))
    constraints = _clean_list(payload.get("constraints"))
    if not items:
        raise TutorParseError("TUTOR_PARSE_FAILED", "截图未解析出有效的作业要求")
    if not constraints:
        constraints = [s for s in items if _CONSTRAINT_RE.search(s)]
    return items, constraints
