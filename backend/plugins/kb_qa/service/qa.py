"""检索增强问答（RAG）：带引用、无覆盖不调用模型、引用必须可验证。

三条硬规则：
1. 检索无命中（或索引为空）→ 直接返回 covered=false、answer 说明
   "知识库暂无覆盖"，**不调用模型**；
2. citations 的 item_id 必须来自本次检索命中；模型给出的越界编号、
   不存在的 item_id 一律丢弃；
3. 模型没有给出任何可验证引用时不得编造出处，按无覆盖处理。
"""

import json
import re

from core.host import get_setting, llm_available, llm_chat, resolve_tool

NO_COVERAGE_ANSWER = "知识库暂无覆盖：当前知识库中没有与问题相关的内容。"
_MAX_CONTEXT_CHARS = 6000
_CITATION_MARK = re.compile(r"\[(\d{1,3})\](?!\()")
# 思考模型的推理 token 也计入 max_tokens。结构化 JSON 必须完整，不能被预算截断。
# 默认初始 4096、截断重试 8192；与指导生成共用设置页可调的模型生成预算。
_DEFAULT_INITIAL_TOKENS = 4096
_DEFAULT_RETRY_TOKENS = 8192
_MIN_INITIAL_TOKENS, _MAX_INITIAL_TOKENS = 256, 32768
_MIN_RETRY_TOKENS, _MAX_RETRY_TOKENS = 512, 65536
_QA_RESPONSE_FORMAT = {"type": "json_object"}

SYSTEM_PROMPT = """你是学习资料知识库的问答助手。

规则：
1. 只能依据给定的资料回答，不得使用资料之外的知识；
2. 回答中的每个关键结论后用 [编号] 标注来源，编号取给定资料前的方括号数字；
3. 如果给定资料不足以回答这个问题，把 sufficient 设为 false，并在 answer 里说明"知识库暂无覆盖"以及缺什么，不要猜测；
4. 回答简洁，用中文，不要复述规则本身。
5. sufficient 必须是 JSON 布尔值 true/false；answer 必须是普通答案正文，不能是 JSON 字符串。
6. 所有 JSON 字符串必须正确转义双引号、反斜杠与换行，只输出合法 JSON。

只输出一个 JSON 对象，不要任何额外文字：
{"answer": "带 [1] 这种标注的回答正文", "citations": [1], "sufficient": true}"""


class QaError(Exception):
    """问答层错误：携带错误码与可读细节。"""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(detail or code)


def _no_coverage(reason: str) -> dict:
    return {
        "answer": NO_COVERAGE_ANSWER,
        "citations": [],
        "covered": False,
        "reason": reason,
    }


def _qa_token_budgets() -> tuple[int, int]:
    """读取用户可调预算并在平台安全范围内归一化。"""
    try:
        initial = int(get_setting("model.generation_max_tokens", _DEFAULT_INITIAL_TOKENS))
    except (TypeError, ValueError):
        initial = _DEFAULT_INITIAL_TOKENS
    try:
        retry = int(get_setting("model.generation_retry_max_tokens", _DEFAULT_RETRY_TOKENS))
    except (TypeError, ValueError):
        retry = _DEFAULT_RETRY_TOKENS
    initial = max(_MIN_INITIAL_TOKENS, min(_MAX_INITIAL_TOKENS, initial))
    retry = max(_MIN_RETRY_TOKENS, min(_MAX_RETRY_TOKENS, retry))
    return initial, max(initial, retry)


def build_context(hits: list, max_chars: int = _MAX_CONTEXT_CHARS) -> tuple[str, list]:
    """按相关度顺序编号化命中结果；超长时在条目边界截断。"""
    used: list = []
    blocks: list = []
    total = 0
    for hit in hits:
        block = (
            f"[{len(used) + 1}] 出处：{hit.get('provenance', '')}"
            f"（来源类型：{hit.get('source_type', '')}）\n{hit.get('text', '')}"
        )
        if used and total + len(block) > max_chars:
            break
        used.append(hit)
        blocks.append(block)
        total += len(block) + 2
    return "\n\n".join(blocks), used


def extract_content(response) -> str:
    """从 llm_chat 的返回值中取出 assistant 文本。"""
    if response is None:
        return ""
    if isinstance(response, str):
        return response.strip()
    message = None
    if isinstance(response, dict):
        message = response.get("message")
    else:
        message = getattr(response, "message", None)
    content = None
    if message is not None:
        content = getattr(message, "content", None)
        if content is None and isinstance(message, dict):
            content = message.get("content")
    if content is None and isinstance(response, dict):
        content = response.get("content") or response.get("text")
    if content is None and isinstance(response, str):
        content = response
    return str(content or "").strip()


def _response_finish_reason(response):
    if isinstance(response, dict):
        return response.get("finish_reason")
    return getattr(response, "finish_reason", None)


def _response_reasoning_tokens(response) -> int:
    raw = response.get("reasoning_tokens") if isinstance(response, dict) else 0
    try:
        return int(raw or 0)
    except (TypeError, ValueError):
        return 0


def _looks_like_raw_json(text: str) -> bool:
    """答案字段本身不应是未解析的协议 JSON（含 200 但解析失败时漏出的原文）。"""
    value = str(text or "").strip()
    if not value.startswith(("{", "```")):
        return False
    if value.startswith("```"):
        return any(key in value for key in ('"sufficient"', '"citations"', '"answer"'))
    try:
        obj = json.loads(value)
        return isinstance(obj, dict) and bool({"sufficient", "citations", "answer"} & set(obj))
    except (TypeError, ValueError):
        return any(key in value for key in ('"sufficient"', '"citations"', '"answer"'))


def _schema_error(payload) -> str:
    """严格校验模型 JSON 的字段与类型；返回空串表示通过。"""
    if not isinstance(payload, dict):
        return "模型输出不是 JSON 对象"
    if "sufficient" not in payload or type(payload.get("sufficient")) is not bool:
        return "模型输出的 sufficient 缺失或不是 JSON 布尔值"
    answer = payload.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        return "模型输出的 answer 缺失或为空"
    if _looks_like_raw_json(answer):
        return "模型输出的 answer 是未解析的协议 JSON，拒绝当作普通答案"
    citations = payload.get("citations")
    if not isinstance(citations, list):
        return "模型输出的 citations 不是整数数组"
    if any(type(ref) is not int for ref in citations):
        return "模型输出的 citations 含非整数编号"
    if any(ref <= 0 for ref in citations):
        return "模型输出的 citations 含非正编号"
    return ""


def _mark_numbers(answer_text: str) -> list[int]:
    numbers: list[int] = []
    for match in _CITATION_MARK.finditer(str(answer_text or "")):
        try:
            value = int(match.group(1))
        except (TypeError, ValueError):
            continue
        if value not in numbers:
            numbers.append(value)
    return numbers


def _strip_citation_marks(answer_text: str) -> str:
    """无覆盖回答不返回 citations，正文里也不得留下悬空的 [n] 标记。"""
    return _CITATION_MARK.sub("", str(answer_text or "")).strip()


def parse_json_block(text: str):
    """从模型输出中提取 JSON 对象；容忍 ```json 围栏与前后说明文字。"""
    if not text:
        return None
    stripped = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", stripped, flags=re.S)
    candidate = fence.group(1).strip() if fence else stripped
    try:
        obj = json.loads(candidate)
    except (TypeError, ValueError):
        start, end = candidate.find("{"), candidate.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            obj = json.loads(candidate[start:end + 1])
        except (TypeError, ValueError):
            return None
    return obj if isinstance(obj, dict) else None


def resolve_citations(raw_citations, hits: list) -> list:
    """把模型给出的引用（编号或 item_id）映射到本次检索命中。

    无效引用（越界编号、不存在的 item_id、布尔值等）一律丢弃；
    返回去重后的 [{item_id, provenance}]，保持首次出现顺序。
    """
    by_id = {str(h.get("item_id")): h for h in hits}
    resolved: list = []
    seen: set = set()
    for ref in raw_citations or []:
        hit = None
        if isinstance(ref, bool):
            continue
        if isinstance(ref, int):
            idx = ref - 1
            if 0 <= idx < len(hits):
                hit = hits[idx]
        elif isinstance(ref, str):
            value = ref.strip()
            if value.isdigit():
                idx = int(value) - 1
                if 0 <= idx < len(hits):
                    hit = hits[idx]
            elif value in by_id:
                hit = by_id[value]
        if hit is None:
            continue
        item_id = str(hit.get("item_id") or "")
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        resolved.append({
            "item_id": item_id,
            "provenance": str(hit.get("provenance") or ""),
        })
    return resolved


def citations_from_marks(answer_text: str, hits: list) -> list:
    """模型没给 citations 字段时，从正文的 [n] 标记提取（越界编号丢弃）。"""
    numbers: list = []
    for match in _CITATION_MARK.finditer(answer_text or ""):
        try:
            numbers.append(int(match.group(1)))
        except (TypeError, ValueError):
            continue
    return resolve_citations(numbers, hits)


def _search(question: str) -> list:
    search_tool = resolve_tool("kb_search")
    if search_tool is None:
        raise QaError("KB_QA_COVERAGE_NONE", "kb_search 工具未注册（依赖插件 kb.search 未启用）")
    searched = search_tool.run(ctx=None, query=question)
    if not searched.ok:
        if searched.error_code == "KB_SEARCH_INDEX_EMPTY":
            raise _IndexEmpty(searched.error or "索引为空")
        raise QaError(
            searched.error_code or "KB_QA_COVERAGE_NONE",
            f"检索失败：{searched.error}",
        )
    return list((searched.data or {}).get("hits") or [])


class _IndexEmpty(Exception):
    """内部信号：检索索引为空，按无覆盖处理。"""


def answer(question) -> dict:
    """kb_ask 的业务实现。返回 {answer, citations, covered, reason}。"""
    question = str(question or "").strip()
    if not question:
        raise QaError("KB_QA_EMPTY_QUESTION", "问题不能为空")

    try:
        hits = _search(question)
    except _IndexEmpty as exc:
        return _no_coverage(f"知识库索引为空或不可用：{exc}")

    if not hits:
        return _no_coverage("检索未命中任何条目，或相关度均低于阈值")

    if not llm_available():
        raise QaError(
            "KB_QA_LLM_FAILED",
            "未配置模型密钥（MKAP_LLM_API_KEY），无法进行检索增强问答",
        )

    context, used_hits = build_context(hits)
    if not used_hits:
        return _no_coverage("没有可放入上下文的知识条目")

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"资料：\n{context}\n\n问题：{question}"},
    ]
    budgets = _qa_token_budgets()
    last_problem = "模型输出未通过格式或引用核验"
    for attempt, max_tokens in enumerate(budgets):
        try:
            response = llm_chat(
                messages,
                temperature=0.2,
                max_tokens=max_tokens,
                response_format=dict(_QA_RESPONSE_FORMAT),
            )
        except Exception as exc:  # noqa: BLE001
            raise QaError(
                "KB_QA_LLM_FAILED", f"模型调用失败：{type(exc).__name__}: {exc}"
            ) from exc

        finish_reason = _response_finish_reason(response)
        reasoning_tokens = _response_reasoning_tokens(response)
        content = extract_content(response)
        if finish_reason == "length":
            last_problem = (
                f"模型输出达到生成预算上限（max_tokens={max_tokens}，"
                f"推理 token={reasoning_tokens}），结构化回答被截断"
            )
            if attempt + 1 < len(budgets):
                continue
            break
        if not content:
            last_problem = (
                f"模型返回空内容（finish_reason={finish_reason or 'unknown'}，"
                f"推理 token={reasoning_tokens}）"
            )
            if attempt + 1 < len(budgets):
                continue
            break
        if finish_reason not in (None, "stop"):
            # None 仅兼容旧的测试桩/历史响应；真实网关始终返回 finish_reason。
            return _no_coverage(
                f"模型未正常完成（finish_reason={finish_reason}），无法核验回答与引用"
            )

        payload = parse_json_block(content)
        schema_problem = _schema_error(payload)
        if schema_problem:
            # 非法 JSON / 原始协议文本 / 字段类型错误：绝不当作普通答案或 covered=true。
            last_problem = f"{schema_problem}；原始输出已丢弃"
            if attempt + 1 < len(budgets):
                continue
            break

        model_answer = payload["answer"].strip()
        if payload["sufficient"] is False:
            return {
                "answer": (
                    _strip_citation_marks(model_answer)
                    or "知识库暂无覆盖：给定资料不足以回答该问题。"
                ),
                "citations": [],
                "covered": False,
                "reason": "模型判断给定资料不足以回答该问题",
            }

        declared = payload["citations"]
        invalid_declared = [
            ref for ref in declared if ref < 1 or ref > len(used_hits)
        ]
        if invalid_declared:
            last_problem = (
                f"模型 citations 含越界编号 {invalid_declared}，本次仅有 {len(used_hits)} 条资料"
            )
            if attempt + 1 < len(budgets):
                continue
            break

        # 正文中的 [n] 是唯一权威：模型自报的 citations 只做合法性核对，
        # 最终引用列表由正文实际有效编号按首次出现顺序生成。
        marks = _mark_numbers(model_answer)
        if not marks:
            last_problem = "模型声明 sufficient=true，但正文没有任何 [n] 引用标记"
            if attempt + 1 < len(budgets):
                continue
            break
        invalid_marks = [ref for ref in marks if ref < 1 or ref > len(used_hits)]
        if invalid_marks:
            last_problem = (
                f"正文引用编号 {invalid_marks} 超出本次检索范围（仅 {len(used_hits)} 条资料）"
            )
            if attempt + 1 < len(budgets):
                continue
            break
        citations = resolve_citations(marks, used_hits)
        if len(citations) != len(marks):
            last_problem = "正文引用标记无法逐一映射到本次检索命中"
            if attempt + 1 < len(budgets):
                continue
            break

        return {
            "answer": model_answer,
            "citations": citations,
            "covered": True,
            "reason": "",
        }

    # 重试后仍不完整/不合法：保守降级为无覆盖，绝不返回原始 JSON 或悬空引用。
    return _no_coverage(last_problem)
