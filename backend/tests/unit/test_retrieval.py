from __future__ import annotations

import pytest

from occupational_health.core.errors import ApiError
from occupational_health.services.retrieval.fusion import reciprocal_rank_fusion
from occupational_health.services.retrieval.highlights import find_highlights
from occupational_health.services.retrieval.keyword import (
    numeric_terms,
    space_variants,
)
from occupational_health.services.retrieval.terms import (
    extract_exact_terms,
    verbatim_coverage,
)
from occupational_health.services.retrieval.validation import validate_query


def test_rrf_boosts_items_in_both_lists() -> None:
    fused = reciprocal_rank_fusion([["b"], ["b", "a"]], k=60)
    assert fused[0][0] == "b"
    assert fused[1][0] == "a"


def test_extract_exact_terms() -> None:
    terms = extract_exact_terms("CAS 71-43-2 和 PC-TWA 的接触限值 GBZ 2.1-2019")
    assert "CAS 71-43-2" in terms
    assert "PC-TWA" in terms
    assert any(term.startswith("GBZ") for term in terms)


def test_validation_rejects_empty_and_too_long() -> None:
    with pytest.raises(ApiError) as empty:
        validate_query("   ", 512, "hybrid", 10, 50)
    assert empty.value.code == "QUERY_EMPTY"
    with pytest.raises(ApiError) as long_query:
        validate_query("长" * 513, 512, "hybrid", 10, 50)
    assert long_query.value.code == "QUERY_TOO_LONG"
    with pytest.raises(ApiError) as symbols:
        validate_query("!!!", 512, "hybrid", 10, 50)
    assert symbols.value.code == "VALIDATION_ERROR"


def test_highlights_find_terms() -> None:
    highlights = find_highlights("喷漆岗位苯系物接触限值", ["苯系物"])
    assert highlights and highlights[0]["end_offset"] > highlights[0]["start_offset"]


def test_verbatim_coverage_ignores_spacing() -> None:
    chunk = "在采样点温度低于 5 ℃和高于 35℃、大气压低于 98.8 kPa 和高于 103.4 kPa 时"
    query = "在采样点温度低于5℃和高于35℃、大气压低于98.8kPa"
    assert verbatim_coverage(query, chunk) > 0.8
    assert verbatim_coverage("完全无关的粉尘采样问题", chunk) < 0.3


def test_space_variants_cover_both_unit_forms() -> None:
    assert space_variants("5℃") == ["5℃", "5 ℃"]
    assert space_variants("98.8 kPa") == ["98.8 kPa", "98.8kPa"]
    assert space_variants("采样点温度") == ["采样点温度"]


def test_numeric_terms_extract_units_and_numbers() -> None:
    # 纯数字词元在 Qdrant 多语言分词器里不建索引，需要数据库兜底。
    assert numeric_terms("35℃") == ["35℃"]
    assert numeric_terms("98.8 kPa") == ["98.8kPa"]
    assert numeric_terms("1.21×10⁸") == ["1.21", "10⁸"]
    assert numeric_terms("采样点温度") == []
    assert numeric_terms("5℃") == ["5℃"]
