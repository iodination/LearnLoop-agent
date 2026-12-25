"""tutor.parse 纯解析逻辑单测（不依赖数据库与真实模型）。"""

import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from plugins.tutor_parse.service import parser as parser_service
from plugins.tutor_parse.service.errors import TutorParseError


def test_parse_text_splits_items_and_constraints():
    text = "1. 解释牛顿第二定律\n2. 计算滑块加速度\n要求：字数不超过500字，必须手写推导过程"
    items, constraints = parser_service.parse_text_content(text)
    assert items == ["解释牛顿第二定律", "计算滑块加速度"]
    assert any("字数不超过500字" in c for c in constraints)
    assert any("必须手写推导过程" in c for c in constraints)


def test_parse_text_empty_raises():
    with pytest.raises(TutorParseError) as exc:
        parser_service.parse_text_content("  \n\n ")
    assert exc.value.code == "TUTOR_PARSE_FAILED"


def test_parse_text_splits_single_line_sentences():
    items, constraints = parser_service.parse_text_content(
        "请阅读第三章内容；总结主要观点。字数不少于300字"
    )
    assert "总结主要观点" in items
    assert any("字数不少于300字" in c for c in constraints)


def test_read_document_utf8_and_gbk(tmp_path):
    p = tmp_path / "a.txt"
    p.write_text("1. 完成实验报告\n2. 回答课后习题", encoding="utf-8")
    text = parser_service.read_document(str(p))
    items, _ = parser_service.parse_text_content(text)
    assert items == ["完成实验报告", "回答课后习题"]

    g = tmp_path / "b.md"
    g.write_bytes("请写出证明过程。".encode("gb18030"))
    assert "证明过程" in parser_service.read_document(str(g))


def test_read_document_unsupported_format(tmp_path):
    p = tmp_path / "a.pdf"
    p.write_bytes(b"%PDF-1.4")
    with pytest.raises(TutorParseError) as exc:
        parser_service.read_document(str(p))
    assert exc.value.code == "TUTOR_PARSE_FAILED"


_WORD_PASTE = (
    "题目描述\n公园门票规定\nDate: 2026-11-01 | Version: 1.0\nTable of Contents\n"
    "一、题目来源\n二、题目原文\n三、补充约定\n四、作业要求\n五、票种与优惠\n"
    "一、题目来源\n项\t内容\n题目编号\tExercise-4\n"
    "二、题目原文\n编号\t规定\nR1\t身高 1.2m 以下的儿童免票；\nR2\t在校学生半票。\n"
    "三、补充约定\n编号\t约定\nC1\t儿童指小于等于 14 岁；\n"
    "四、作业要求\n"
    "1.  结合等价类划分和边界值分析法，设计测试用例。\n"
    "2.  严格遵守题目给定的规定，不得自行增删优惠条款。\n"
    "3.  输入因素按年龄、身高、身份三个维度划分。\n"
    "五、票种与优惠\n票种\t含义\n免票\t不收取门票费用\n半票\t按全票价格的一半收取\n"
)


def test_word_pasted_tables_only_extract_real_requirements():
    analysis = parser_service.analyze_text(_WORD_PASTE)
    assert analysis["items"] == [
        "结合等价类划分和边界值分析法，设计测试用例",
        "输入因素按年龄、身高、身份三个维度划分",
    ]
    assert analysis["constraints"] == ["严格遵守题目给定的规定，不得自行增删优惠条款"]
    assert analysis["title_hint"] == "公园门票规定"
    assert [r["id"] for r in analysis["requirements"]] == ["R1", "C1", "R2"]
    joined = "\n".join(analysis["items"])
    for noise in ("题目描述", "Table of Contents", "题目编号", "R1", "C1", "|---|---|", "四、作业要求"):
        assert noise not in joined
    # 规则与约定保留为参考资料，不丢失但也不再机械地成为步骤。
    assert any("R1" in item and "免票" in item for item in analysis["reference"])


def test_markdown_headings_tables_and_toc_are_not_requirements():
    markdown = (
        "# 题目描述\n公园门票规定\n\n"
        "## 目录\n- [一、题目来源](#a)\n- [四、作业要求](#d)\n\n"
        "## 一、题目来源\n| 项 | 内容 |\n|---|---|\n| 题目编号 | Exercise-4 |\n| 考核方法 | 等价类划分 |\n\n"
        "## 二、题目原文\n| 编号 | 规定 |\n|---|---|\n| R1 | 儿童免票 |\n| R2 | 学生半票 |\n\n"
        "## 四、作业要求\n"
        "1. 结合等价类划分和边界值分析法，设计测试用例。\n"
        "2. 严格遵守题目给定的规定，不得自行增删优惠条款。\n"
        "3. 输入因素按年龄、身高、身份三个维度划分。\n"
        "## 五、票种与优惠\n| 票种 | 含义 |\n|---|---|\n| 免票 | 不收费 |\n"
    )
    analysis = parser_service.analyze_text(markdown)
    assert analysis["items"] == [
        "结合等价类划分和边界值分析法，设计测试用例",
        "输入因素按年龄、身高、身份三个维度划分",
    ]
    assert analysis["constraints"] == ["严格遵守题目给定的规定，不得自行增删优惠条款"]
    assert all("|" not in item and not item.startswith("#") and "目录" not in item for item in analysis["items"])


def test_requirement_table_uses_task_column_not_header_or_score():
    text = (
        "## 作业要求\n\n"
        "| 序号 | 作业要求 | 分值 |\n| --- | --- | --- |\n"
        "| 1 | 画出等价类表并设计测试用例 | 40 |\n"
        "| 2 | 写出边界值分析过程 | 60 |\n"
    )
    analysis = parser_service.analyze_text(text)
    assert analysis["items"] == ["画出等价类表并设计测试用例", "写出边界值分析过程"]
    joined = "\n".join(analysis["items"])
    assert "序号" not in joined and "分值" not in joined and "40" not in joined


def test_only_constraints_without_task_is_rejected():
    with pytest.raises(TutorParseError) as exc:
        parser_service.parse_text_content("作业要求：\n1. 必须使用黑色签字笔。\n2. 字数不超过500字。")
    assert exc.value.code == "TUTOR_PARSE_FAILED"
