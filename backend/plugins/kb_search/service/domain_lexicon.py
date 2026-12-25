"""软件测试课程的中英术语词典（确定性、本地、无模型依赖）。

检索痛点不是“没有语义”，而是课程幻灯片主要用英文术语（Decision Table /
condition stub / Normal Boundary Values），学生用中文自然提问时，字面 bigram
完全无法与目标页相交，只剩泛化词（设计、测试用例、步骤）在 EP/BVA 页面抢排序。

本模块只做一件事：把同一概念的课程中英写法归一到 synthetic 概念 token。
查询与文档各自过同一份词表，因此无需真的改写用户问题，也不依赖外部模型。
"""

from __future__ import annotations

import re
import unicodedata

CONCEPT_PREFIX = "\u00a7c:"

# 每个概念：中文课程写法 + 幻灯片英文写法（小写比较）。术语来自课程 07/08/09
# 的原始证据；仅使用测试领域标准术语及其常见英文变体。
CONCEPT_ALIASES: dict[str, tuple[str, ...]] = {
    "decision_table": (
        "判定表", "决策表", "decision table", "decision tables", "decision-table",
    ),
    "condition_stub": (
        "条件桩", "条件存根", "condition stub", "condition stubs",
    ),
    "action_stub": (
        "动作桩", "动作存根", "action stub", "action stubs",
    ),
    "condition_entry": (
        "条件项", "condition entry", "condition entries", "condition item",
        "condition items",
    ),
    "action_entry": (
        "动作项", "action entry", "action entries", "action item", "action items",
    ),
    "five_value_method": (
        "五值法", "五个值", "normal boundary values", "normal boundary value",
        "normal boundary value analysis", "normal boundary value testing",
    ),
    "robust_boundary_method": (
        "健壮性边界值", "健壮边界值", "健壮性边界", "健壮边界", "健壮性边界测试",
        "robust boundary values", "robust boundary value", "robustness boundary values",
        "robustness boundary value", "robust boundary analysis",
    ),
    "boundary_value_analysis": (
        "边界值分析", "边界值分析法", "边界值测试", "boundary value analysis",
        "boundary value testing", "bva",
    ),
    "equivalence_partitioning": (
        "等价类划分", "等价类划分法", "等价类", "equivalence partitioning",
        "equivalence partition", "equivalence partition method", "equivalence classes",
        "equivalence class",
    ),
    "worst_case_testing": (
        "最坏情况测试", "最坏情况", "最坏情形测试", "worst-case testing",
        "worst case testing", "worst-case", "worse-case testing", "worse case testing",
    ),
    "robust_worst_case": (
        "健壮最坏情况", "健壮最坏情况测试", "robust worst-case testing",
        "robust worst case testing", "robust worst-case", "robust multiple variable",
    ),
    "decision_table_structure": (
        # 文档侧可见的具体结构写法
        "decision table structure", "structure of decision table", "structure of a decision table",
        "components of decision table", "components of a decision table",
        "parts of decision table", "parts of a decision table",
        "判定表的结构", "判定表的组成", "判定表的组成部分",
    ),
    "decision_table_construction": (
        # 文档侧可见的“构造/制作步骤”写法
        "how to make a decision table", "how to make decision table",
        "how to construct a decision table", "how to build a decision table",
        "constructing a decision table", "construction of a decision table",
        "construction of decision table", "decision table construction",
        "构造判定表", "构建判定表", "建立判定表", "构造决策表",
    ),
}

_AGGREGATE_STRUCTURE = "decision_table_structure"
_AGGREGATE_CONSTRUCTION = "decision_table_construction"
_STRUCTURE_CHILDREN = ("condition_stub", "action_stub", "condition_entry", "action_entry")
_DT = "decision_table"

# 中文问法里的“意图词”：只有与判定表同时出现才提升对应结构/构造概念。
_STRUCTURE_INTENT = re.compile(
    r"(组成|构成|结构|哪些部分|哪些内容|哪些要素|什么部分|由什么|包含什么|包含哪些)"
)
_CONSTRUCTION_INTENT = re.compile(
    r"(构造|构建|建立|制作|如何做|怎么做|如何设计|怎么设计|步骤|过程|方法)"
)


def _normalize(text) -> str:
    return unicodedata.normalize("NFKC", str(text or "")).lower()


def _has_alias(haystack: str, alias: str) -> bool:
    """英文按词边界匹配，避免 bva 命中无关字母串；中文按子串。"""
    if alias.isascii():
        pattern = r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])"
        return bool(re.search(pattern, haystack))
    return alias in haystack


def detect_concepts(text) -> list[str]:
    """返回文本命中的概念名（去重、保序）。"""
    raw = _normalize(text)
    found: list[str] = []
    for concept, aliases in CONCEPT_ALIASES.items():
        if any(_has_alias(raw, alias) for alias in aliases):
            found.append(concept)
    # 具体结构词（条件桩/动作桩/条件项/动作项）自然蕴含“判定表结构”概念。
    if any(name in found for name in _STRUCTURE_CHILDREN) and _AGGREGATE_STRUCTURE not in found:
        found.append(_AGGREGATE_STRUCTURE)
    return found


def concept_tokens(text, *, for_query: bool = False) -> list[str]:
    """返回 synthetic 概念 token；查询侧额外把中文意图映射到结构与构造概念。"""
    raw = _normalize(text)
    names = detect_concepts(raw)
    if for_query and _DT in names:
        if _STRUCTURE_INTENT.search(raw) and _AGGREGATE_STRUCTURE not in names:
            names.append(_AGGREGATE_STRUCTURE)
        if _CONSTRUCTION_INTENT.search(raw) and _AGGREGATE_CONSTRUCTION not in names:
            names.append(_AGGREGATE_CONSTRUCTION)
    return [CONCEPT_PREFIX + name for name in dict.fromkeys(names)]


# 查询侧的泛化词 bigram：设计/步骤/测试用例/方法等几乎每页都有，不能主导排序。
# 文档 token 仍照常建立索引，只降低它们作为“查询词”的权重。
GENERIC_QUERY_TOKENS = {
    "设计", "计测", "测试", "试用", "用例", "案例", "步骤", "方法", "办法", "过程",
    "构造", "构建", "组成", "成部", "部分", "基本", "通常", "一般", "主要", "常见",
    "简单", "具体", "相关", "规则", "并按", "按规", "则设", "表并", "造判",
}

CONCEPT_WEIGHT = 3.0
GENERIC_QUERY_WEIGHT = 0.15


def query_term_weight(token: str) -> float:
    if token.startswith(CONCEPT_PREFIX):
        return CONCEPT_WEIGHT
    if token in GENERIC_QUERY_TOKENS:
        return GENERIC_QUERY_WEIGHT
    return 1.0
