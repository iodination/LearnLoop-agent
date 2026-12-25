"""DEF-03 P1 回归：测试领域中英术语桥接与查询意图映射。

真实课件片段夹具不随仓库公开（未入库）；这里只覆盖由测试领域标准术语
构建的确定性词表/意图逻辑。通用词法排序回归见 test_ranking.py 的合成语料。
"""

import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[3]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from plugins.kb_search.service import domain_lexicon as lx  # noqa: E402


def test_chinese_and_english_domain_terms_share_canonical_concepts():
    pairs = [
        ("判定表", "Decision Table"),
        ("条件桩", "condition stub"),
        ("动作桩", "action stub"),
        ("条件项", "condition entries"),
        ("动作项", "action items"),
        ("五值法", "Normal Boundary Values"),
        ("健壮性边界值", "Robustness Boundary Values"),
        ("等价类划分法", "Equivalence Partitioning"),
        ("边界值分析", "Boundary Value Analysis"),
        ("最坏情况测试", "Worst-Case Testing"),
    ]
    for chinese, english in pairs:
        zh = set(lx.concept_tokens(chinese, for_query=True))
        en = set(lx.concept_tokens(english))
        assert zh, chinese
        assert zh & en, (chinese, english, zh, en)


def test_question_intent_maps_to_decision_table_structure_and_construction():
    parts = set(lx.concept_tokens("判定表由哪些部分组成？", for_query=True))
    assert lx.CONCEPT_PREFIX + "decision_table" in parts
    assert lx.CONCEPT_PREFIX + "decision_table_structure" in parts
    construct = set(lx.concept_tokens("如何构造判定表？", for_query=True))
    assert lx.CONCEPT_PREFIX + "decision_table_construction" in construct
    mixed = set(lx.concept_tokens("Decision Table 的组成部分与构造方法", for_query=True))
    assert {
        lx.CONCEPT_PREFIX + "decision_table",
        lx.CONCEPT_PREFIX + "decision_table_structure",
        lx.CONCEPT_PREFIX + "decision_table_construction",
    } <= mixed


def test_domain_concept_weight_exceeds_generic_query_terms():
    concept = lx.concept_tokens("判定表", for_query=True)[0]
    assert lx.query_term_weight(concept) == lx.CONCEPT_WEIGHT == 3.0
    for generic in ("设计", "步骤", "测试", "试用", "用例", "方法", "构造"):
        assert lx.query_term_weight(generic) == lx.GENERIC_QUERY_WEIGHT == 0.15
    # 真正的领域词 bigram 保持正常权重。
    assert lx.query_term_weight("条件") == 1.0
