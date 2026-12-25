"""混合检索：稠密向量 + 领域词项 BM25 词法召回，再融合排序。

不维护持久索引文件：每次检索都从 `plg_kb_store_embedding` 读取向量
（经 kb.store 的内部工具 `kb_store_load_index`），因此进程重启后自动
从表中重建索引。向量存储与编码输出都已完成 L2 归一化，余弦相似度
等于点积。

纯向量检索对“五值法/判定表”这类必须精确命中的领域术语不稳定：通用句向量
容易被疑问句和泛化上下文稀释。这里增加一路基于知识条目原文的中文二元词项
BM25（无需额外分词依赖），两路各有独立准入门槛，融合分用于排序：
  - 没有任何词法命中时，保持原余弦分数与阈值行为不变（纯语义召回仍可用）；
  - 词法命中达到门槛时，融合分 = 0.25 * 余弦 + 0.75 * 词法相关度，
    并以词法高置信档优先于仅稠密命中的条目（详见 rank_hybrid 的两档映射）。
返回字段与旧契约完全一致（score 为融合后的 0–1 相关度，仅用于排序/展示）。
"""

import base64
import math
import re
import struct
import unicodedata
from collections import Counter

from core.host import get_setting, resolve_tool

from .domain_lexicon import concept_tokens, query_term_weight

DEFAULT_TOP_K = 5
DEFAULT_MIN_SCORE = 0.45
# 词法通道准入：归一化后的信息覆盖率 + BM25 相对强度；低于该值视为仅有偶然字面重叠。
# 0.22：让仅命中“Decision Table”单个强概念的版式/类型页也能进入高置信档，
# 同时要求有真实领域词项（泛化词已降权，纯“设计/步骤”不再轻易越线）。
DEFAULT_LEXICAL_MIN_SCORE = 0.22
# 查询命中课程领域概念时，概念本身已是强证据：相关页面的覆盖率门槛可放宽到 0.12，
# 让同一主题的不同版式/类型/构造页都进入词法高置信档，而不是被泛化向量召回挤掉。
CONCEPT_LEXICAL_MIN_SCORE = 0.12
DENSE_WEIGHT = 0.25
LEXICAL_WEIGHT = 0.75


class SearchError(Exception):
    """检索层错误：携带错误码与可读细节。"""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(detail or code)


def _internal_tool(name: str):
    tool = resolve_tool(name)
    if tool is None:
        raise SearchError(
            "KB_SEARCH_INDEX_EMPTY",
            f"内部工具 {name} 未注册（依赖插件未启用）",
        )
    return tool


def _resolve_top_k(top_k) -> int:
    if top_k is None:
        try:
            top_k = int(get_setting("kb.top_k", DEFAULT_TOP_K))
        except (TypeError, ValueError):
            top_k = DEFAULT_TOP_K
    try:
        value = int(top_k)
    except (TypeError, ValueError):
        value = DEFAULT_TOP_K
    return max(1, min(50, value))


def _resolve_min_score() -> float:
    try:
        value = float(get_setting("kb.min_score", DEFAULT_MIN_SCORE))
    except (TypeError, ValueError):
        value = DEFAULT_MIN_SCORE
    return value


def cosine_scores(query_vector: list, entries: list) -> list:
    """纯函数：计算查询向量与每条向量（dict 含 vector）的点积。

    入参 entries：list[{"item_id", "text", ..., "vector": tuple/list[float]}]。
    维度不一致的条目会被跳过（例如更换模型后尚未重建的旧向量）。
    返回 [(entry, score)]，未排序。
    """
    dim = len(query_vector)
    scored: list = []
    for entry in entries:
        vector = entry.get("vector") or ()
        if len(vector) != dim:
            continue
        score = sum(float(a) * float(b) for a, b in zip(query_vector, vector))
        scored.append((entry, score))
    return scored


def rank_hits(scored: list, top_k: int, min_score: float) -> list:
    """纯函数：过滤低于阈值的命中，按分数降序取前 top_k 条。"""
    filtered = [(entry, score) for entry, score in scored if score >= min_score]
    filtered.sort(key=lambda pair: (-pair[1], str(pair[0].get("item_id") or "")))
    return filtered[: max(0, int(top_k))]


_CJK_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_LATIN_WORD = re.compile(r"[a-z0-9]+")

# 只去掉疑问句式与提问语气，不改写领域词本身；例如：
#   “五值法取哪五个值” -> “五值法”
#   “判定表由哪些部分构成” -> “判定表”
_QUESTION_PATTERNS = (
    re.compile(
        r"(?:请问|请(?:说明|简述|解释|列出|告诉我|帮我)|帮我|麻烦(?:你)?|告诉我)"
    ),
    re.compile(r"(?:什么是|是什么|何谓|什么叫|指的是什么|意思是什么)"),
    re.compile(r"(?:应该|应当|到底|究竟|通常|一般)"),
    re.compile(
        r"(?:由|取|选|有|是)?哪(?:些|个|几|[一二三四五六七八九十两]+)?"
        r"(?:个|项|种)?(?:部分|内容|要素|方面|值)?(?:构成|组成)?"
    ),
    re.compile(r"(?:如何|怎么样?|怎样|为什么|为何|是否|能否|可不可以)"),
    re.compile(
        r"(?:有什么|有何|起什么|具有什么)(?:作用|意义|用途|特点|优点|缺点|区别|不同)?"
    ),
    re.compile(r"或者"),
    # 连接词/语气助词替换为空格，避免产生“析的/和的/应该”这类跨词噪声 bigram；
    # “目的/有的”等词里的“的”保留。
    re.compile(r"(?<!目)的"),
    re.compile(r"[了和与及或吗呢吧啊呀]"),
)
_TRAILING_PARTICLES = re.compile(r"(?:吗|呢|吧|呀|啊|的)+$")


def normalize_lexical_query(query) -> str:
    """NFKC + 小写 + 去疑问套话；保留领域术语与中英文/数字内容。"""
    text = unicodedata.normalize("NFKC", str(query or "")).lower().strip()
    for pattern in _QUESTION_PATTERNS:
        text = pattern.sub(" ", text)
    text = _TRAILING_PARTICLES.sub("", text.strip())
    text = re.sub(r"[^\w\u3400-\u4dbf\u4e00-\u9fff]+", " ", text, flags=re.UNICODE)
    return " ".join(text.split()).strip()


def lexical_tokens(text) -> list:
    """中文字符二元词项（bigram）+ 英文/数字单词；不依赖第三方分词器。"""
    normalized = unicodedata.normalize("NFKC", str(text or "")).lower()
    tokens: list = []
    for match in _CJK_RUN.finditer(normalized):
        run = match.group()
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i: i + 2] for i in range(len(run) - 1))
    tokens.extend(w for w in _LATIN_WORD.findall(normalized) if len(w) >= 2)
    return tokens


def lexical_scores(query, entries: list) -> list:
    """纯函数：查询词项对每条原文的 BM25 词法相关度（0–1，与 entries 对齐）。

    相关度 = 0.5 * IDF 加权信息覆盖率 + 0.5 * BM25 相对强度。
    覆盖率衡量问题中的领域词项有多少被条目覆盖，相对强度让同一术语出现更多的
    条目更靠前；完全无词项命中为 0。问句虚词经 normalize 去除，避免“哪/个/的”
    等 bigram 制造跨文档误召回。

    课程中英术语经 domain_lexicon 归一为 synthetic 概念 token（权重 3.0）：中文
    “判定表”与英文 “Decision Table” 命中同一个概念；“条件桩”与 condition stub
    同理。设计/步骤/测试用例/方法等泛化 bigram 的查询权重降为 0.15，仍可兜底
    普通自然语言查询，但不能压过领域概念。
    """
    normalized = normalize_lexical_query(query)
    q_tokens = list(dict.fromkeys(
        lexical_tokens(normalized) + concept_tokens(query, for_query=True)
    ))
    if not q_tokens or not entries:
        return [0.0 for _ in entries]
    docs = [
        Counter(
            lexical_tokens(entry.get("text") or "")
            + concept_tokens(entry.get("text") or "")
        )
        for entry in entries
    ]
    total_docs = len(docs)
    df = Counter()
    for counts in docs:
        df.update(counts.keys())
    avg_len = sum(sum(c.values()) for c in docs) / max(1, total_docs)
    idf = {}
    for token in q_tokens:
        n = df.get(token, 0)
        idf[token] = math.log(1.0 + (total_docs - n + 0.5) / (n + 0.5))
    weighted_idf = {
        token: idf[token] * query_term_weight(token) for token in q_tokens
    }
    denominator = sum(weighted_idf.values()) or 1.0
    k1, b = 1.2, 0.75
    raw: list = []
    coverage: list = []
    for counts in docs:
        dl = sum(counts.values())
        bm25 = 0.0
        matched_weight = 0.0
        for token in q_tokens:
            tf = counts.get(token, 0)
            if not tf:
                continue
            bm25 += weighted_idf[token] * (tf * (k1 + 1.0)) / (
                tf + k1 * (1.0 - b + b * dl / max(1.0, avg_len))
            )
            # tf=1 覆盖 0.5，tf=2 覆盖 0.75，tf>=3 饱和到 1；避免长条目堆词压过短语命中。
            matched_weight += weighted_idf[token] * (1.0 - 0.5 ** min(tf, 8))
        raw.append(bm25)
        coverage.append(matched_weight / denominator)
    strongest = max(raw)
    if strongest <= 0:
        return [0.0 for _ in entries]
    compact_query = normalized.replace(" ", "")
    scores: list = []
    for entry, raw_score, cov in zip(entries, raw, coverage):
        if raw_score <= 0:
            scores.append(0.0)
            continue
        score = 0.5 * cov + 0.5 * (raw_score / strongest)
        # 完整术语短语出现在原文中，给小幅加成；不足以让无关条目越过准入门槛。
        compact_doc = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(entry.get("text") or "")))
        if len(compact_query) >= 2 and compact_query in compact_doc:
            score = min(1.0, score + 0.1)
        scores.append(round(min(1.0, max(0.0, score)), 6))
    return scores


def rank_hybrid(scored: list, entries: list, query, top_k: int, min_score: float,
                lexical_min_score: float = DEFAULT_LEXICAL_MIN_SCORE) -> list:
    """纯函数：合并稠密与词法两路结果，返回 [(entry, score)]，按分数非增排序。

    - 词法命中达到 lexical_min_score：先算 blended = 0.25*cos + 0.75*lex，视为高置信
      的一档（领域术语被原文覆盖，应排在“只有泛化语义相似”的条目之前）；
    - 仅稠密命中达到 min_score：仍保留为语义召回，不因没有字面重叠而丢弃；
    - 两路都未达门槛：不返回，避免无关查询被强行命中。
    若本次查询存在词法命中，则对外 score 分两档单调映射：词法命中落在
    [min + 0.5*(1-min), 1]，纯稠密命中落在 [min, min + 0.49*(1-min)]；
    若不存在词法命中，纯稠密命中保持原余弦分数。两档映射都严格单调，因此
    展示分仍满足非增排序且不低于门槛，同时高置信术语命中不会被泛化向量分压住。
    """
    lexical = lexical_scores(query, entries)
    concept_gate = bool(concept_tokens(query, for_query=True))
    effective_lexical_gate = (
        min(float(lexical_min_score), CONCEPT_LEXICAL_MIN_SCORE)
        if concept_gate else float(lexical_min_score)
    )
    by_id = {id(entry): lex for entry, lex in zip(entries, lexical)}
    lexical_hits: list = []
    dense_only: list = []
    for entry, dense in scored:
        try:
            dense_score = float(dense)
        except (TypeError, ValueError):
            dense_score = 0.0
        lex = float(by_id.get(id(entry), 0.0) or 0.0)
        if lex > 0 and lex >= effective_lexical_gate:
            blended = DENSE_WEIGHT * max(0.0, min(1.0, dense_score)) + LEXICAL_WEIGHT * lex
            lexical_hits.append((entry, blended, lex))
        elif dense_score >= min_score:
            dense_only.append((entry, dense_score))
    limit = max(0, int(top_k))
    floor = float(min_score)
    if lexical_hits:
        lexical_hits.sort(key=lambda row: (-row[1], -row[2], str(row[0].get("item_id") or "")))
        dense_only.sort(key=lambda row: (-row[1], str(row[0].get("item_id") or "")))
        ranked = [
            (entry, floor + (1.0 - floor) * (0.5 + 0.5 * blended))
            for entry, blended, _ in lexical_hits
        ]
        ranked.extend(
            (entry, floor + 0.49 * (dense - floor)) for entry, dense in dense_only
        )
    else:
        dense_only.sort(key=lambda row: (-row[1], str(row[0].get("item_id") or "")))
        ranked = [(entry, dense) for entry, dense in dense_only]
    return [
        (entry, min(1.0, max(0.0, float(display)))) for entry, display in ranked[:limit]
    ]


def _decode_vectors(items: list) -> list:
    entries: list = []
    for item in items:
        blob = base64.b64decode(item.get("vector_b64") or "")
        count = len(blob) // 4
        if count == 0 or count != int(item.get("dim") or 0):
            continue
        entries.append({
            "item_id": item.get("item_id"),
            "text": item.get("text"),
            "provenance": item.get("provenance"),
            "source_ref": item.get("source_ref"),
            "source_type": item.get("source_type"),
            "vector": struct.unpack(f"<{count}f", blob),
        })
    return entries


def search(query, top_k=None) -> dict:
    """kb_search 的业务实现。返回 {"hits": [...]}。"""
    query = str(query or "").strip()
    if not query:
        raise SearchError("KB_SEARCH_EMPTY_QUERY", "检索问题不能为空")

    limit = _resolve_top_k(top_k)
    min_score = _resolve_min_score()

    # 1) 先编码查询：向量模型未配置/加载失败时给出明确的 capability 错误
    embed_tool = resolve_tool("kb_embed_text")
    if embed_tool is None:
        raise SearchError(
            "KB_SEARCH_EMBED_FAILED",
            "内部工具 kb_embed_text 未注册（kb.embed 未启用）",
        )
    embedded = embed_tool.run(ctx=None, text=query, is_query=True)
    if not embedded.ok:
        raise SearchError(
            "KB_SEARCH_EMBED_FAILED",
            f"查询向量编码失败：{embedded.error_code} {embedded.error}",
        )
    vector = list((embedded.data or {}).get("vector") or [])
    if not vector:
        raise SearchError("KB_SEARCH_EMBED_FAILED", "查询向量为空")

    # 2) 从向量表加载索引（不持久化索引文件，重启后自动从表重建）
    index_tool = _internal_tool("kb_store_load_index")
    loaded = index_tool.run(ctx=None)
    if not loaded.ok:
        raise SearchError(
            "KB_SEARCH_INDEX_EMPTY",
            f"索引不可用：{loaded.error_code} {loaded.error}",
        )
    items = (loaded.data or {}).get("items") or []
    if not items:
        raise SearchError("KB_SEARCH_INDEX_EMPTY", "知识库索引为空，请先写入内容或执行 kb_reindex")

    entries = _decode_vectors(items)
    if not entries:
        raise SearchError("KB_SEARCH_INDEX_EMPTY", "索引中的向量格式无效，请执行 kb_reindex 重建")

    scored = cosine_scores(vector, entries)
    if not scored:
        raise SearchError(
            "KB_SEARCH_INDEX_EMPTY",
            "现有向量维度与当前模型不一致，请执行 kb_reindex 重建索引",
        )

    hits: list = []
    # 词法通道直接读条目原文（不新增索引文件/表），旧库无需迁移即可生效。
    for entry, score in rank_hybrid(scored, entries, query, limit, min_score):
        hits.append({
            "item_id": entry["item_id"],
            "text": entry["text"],
            "provenance": entry["provenance"],
            "score": round(float(score), 6),
            "source_ref": entry["source_ref"],
            "source_type": entry["source_type"],
        })
    return {"hits": hits}
