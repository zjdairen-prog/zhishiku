"""rag_eval.schema：题库 JSONL 校验与中文报错。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from rag_eval_samples import BACKEND, golden_record, work_dir

from rag_eval.schema import (
    GoldenValidationError,
    load_golden,
    load_many,
    main,
    validate_lines,
)

SAMPLE = BACKEND / "rag_eval" / "examples" / "golden_sample.jsonl"


def lines(*records: dict) -> list[str]:
    return [json.dumps(record, ensure_ascii=False) for record in records]


def test_example_file_is_valid() -> None:
    items = load_golden(SAMPLE)
    assert [item.id for item in items] == [
        "ex-benzene-amendment",
        "ex-lead-tiered",
        "ex-silica-dust",
        "ex-formula-a4",
        "ex-negative-gb39800",
    ]
    benzene = items[0]
    assert benzene.queries()[0] == ("q", benzene.query)
    assert [variant for variant, _ in benzene.queries()] == ["q", "a1", "a2"]
    assert benzene.expect[0].value == "3" and benzene.forbidden[0].value == "6"
    assert items[3].formula is not None and items[3].formula.number == "(A.4)"
    assert items[4].is_negative and items[4].source is None


def test_number_value_reports_line_and_hint() -> None:
    bad = golden_record(expect=[{"field": "PC-TWA", "value": 0.05, "unit": "mg/m³"}])
    report = validate_lines(lines(golden_record(id="g1-ok"), bad))
    assert len(report.items) == 1
    assert any(
        "第 2 行" in message and "expect[0].value 必须是字符串（加引号）" in message
        for message in report.errors
    )


def test_missing_field_and_duplicate_id() -> None:
    missing = golden_record(id="g1-missing")
    del missing["evidence"]
    report = validate_lines(lines(golden_record(), missing, golden_record()))
    assert any("第 2 行" in message and "缺少字段 evidence" in message for message in report.errors)
    assert any("第 3 行" in message and "与第 1 行重复" in message for message in report.errors)


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"category": "limit"}, "category 取值“limit”不在允许范围"),
        ({"id": "g2-benzene"}, "id 必须以组号开头"),
        ({"id": "G1_Benzene"}, "id 只能用小写字母、数字和连字符"),
        ({"doc_type": "pdf"}, "doc_type 取值“pdf”不在允许范围"),
        ({"verified_by": "eyes"}, "verified_by 取值“eyes”不在允许范围"),
        ({"alt_queries": ["a", "b", "c", "d"]}, "alt_queries 最多 3 项"),
        ({"alt_queries": ["苯的PC-TWA和PC-STEL是多少"]}, "与 query 完全相同"),
        ({"expected_docs": []}, "expected_docs 不能为空"),
        ({"reference_contexts": []}, "reference_contexts 不能为空"),
        (
            {"source": {"file": "GBZ2.1规范.pdf", "pdf_page": 0}},
            "source.pdf_page 必须是从 1 开始的整数",
        ),
        ({"category": "formula", "formula": None}, "formula 类题目必须填写 formula"),
        ({"expect": [], "formula": None}, "这道题没有可判分的内容"),
        ({"expect": [{"field": "PC-TWA"}]}, "expect[0] 缺少 value"),
        (
            {"forbidden": [{"field": "PC-TWA", "value": 6, "reason": "x"}]},
            "forbidden[0].value 必须是字符串",
        ),
        (
            {"formula": {"variables": ["C1"]}},
            "formula 至少要有 number、must_tokens、definitions 之一",
        ),
    ],
)
def test_field_errors_are_reported_in_chinese(overrides: dict, fragment: str) -> None:
    report = validate_lines(lines(golden_record(**overrides)))
    assert not report.items
    assert any(fragment in message for message in report.errors), report.errors


def test_negative_rules() -> None:
    negative = golden_record(
        id="g1-neg",
        category="negative",
        source=None,
        doc_type=None,
        expected_docs=[],
        reference_contexts=[],
        expect=[],
        key=None,
        answer="库中无此内容",
    )
    assert validate_lines(lines(negative)).ok
    with_docs = dict(negative, expected_docs=["GBZ2.1规范.pdf"])
    assert any(
        "negative 题的 expected_docs 必须是 []" in m
        for m in validate_lines(lines(with_docs)).errors
    )


def test_bad_json_and_comment_lines() -> None:
    report = validate_lines(["# 注释行", "", "{not json", *lines(golden_record())])
    assert len(report.items) == 1
    assert any(message.startswith("第 3 行：不是合法的 JSON") for message in report.errors)


def test_unknown_tag_and_extra_field_are_warnings_only() -> None:
    report = validate_lines(lines(golden_record(difficulty_tags=["new_tag"], note="随手记")))
    assert report.ok and len(report.items) == 1
    assert any("new_tag" in message for message in report.warnings)
    assert any("note" in message for message in report.warnings)


def test_load_golden_raises_with_all_errors_and_corpus_check() -> None:
    with work_dir() as folder:
        path = folder / "bad.jsonl"
        path.write_text(
            "\n".join(lines(golden_record(expected_docs=["不存在的文件.pdf"]))), encoding="utf-8"
        )
        corpus = folder / "corpus"
        corpus.mkdir()
        (corpus / "GBZ2.1规范.pdf").write_bytes(b"%PDF-1.4")
        with pytest.raises(GoldenValidationError) as caught:
            load_golden(path, corpus_dir=corpus)
        assert "在原件目录里找不到" in caught.value.errors[0]
        good = folder / "good.jsonl"
        good.write_text("\n".join(lines(golden_record())), encoding="utf-8-sig")  # 带 BOM 也能读
        assert len(load_golden(good, corpus_dir=corpus)) == 1
        other = folder / "other.jsonl"
        other.write_text("\n".join(lines(golden_record())), encoding="utf-8")
        with pytest.raises(GoldenValidationError) as twice:
            load_many([good, other])
        assert "重复" in twice.value.errors[0]


def test_cli_exit_codes(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(SAMPLE)]) == 0
    assert "通过 5 题" in capsys.readouterr().out
    with work_dir() as folder:
        path = Path(folder) / "bad.jsonl"
        path.write_text("{}", encoding="utf-8")
        assert main([str(path)]) == 1
        assert "缺少字段 id" in capsys.readouterr().out
