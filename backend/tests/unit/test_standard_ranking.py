"""Regression tests for evidence selection across editions and related standards."""

from __future__ import annotations

import pytest

from occupational_health.services.retrieval.ranking import QueryProfile, catalog_identity
from occupational_health.services.retrieval.table_evidence import _edition
from occupational_health.services.retrieval.terms import (
    clause_number,
    limit_subject,
    standard_matches,
    standard_number,
)


@pytest.mark.parametrize("prefix", ["GBZ/T", "GBZ／T", "GBZ-T", "GBZ_T", "GBZT", "gbz / t"])
def test_filename_variants_keep_the_edition_and_part(prefix):
    number = f"{prefix} 192.2—2025"
    assert standard_matches("GBZ/T 192.2", number)
    assert standard_matches("GBZ/T 192.2-2025", number)
    assert not standard_matches("GBZ/T 192.1", number)
    assert not standard_matches("GBZ 192.2", number)
    assert not standard_matches("GBZ/T 192.2-2007", number)


def test_old_codes_require_an_explicit_alias():
    profile = QueryProfile("MT/T 1171-2019")
    standard = {"standard_no": "KA/T 1171-2019"}
    alias = {"name": "MT/T 1171—2019"}
    assert standard_number(standard["standard_no"]) == standard["standard_no"]
    assert not standard_matches(profile.query, "MT 1171-2019")
    assert profile.document_weight({**standard, "tags": [alias]}) > profile.document_weight(
        standard
    )
    assert profile.document_weight(
        {**standard, "tags": [{"name": "参考 MT/T 1171—2019"}]}
    ) == profile.document_weight(standard)


def test_cover_can_fill_a_missing_edition_but_cannot_override_another_standard():
    cover = "GBZ/T 192.2—2025\n代替 GBZ/T 192.2—2007\n第2部分：呼吸性粉尘浓度\n前言"
    number, title = catalog_identity(None, "GBZT 192.2.pdf", cover)
    assert number == "GBZ/T 192.2—2025"
    assert "呼吸性粉尘" in title and "代替" not in title
    assert catalog_identity(None, "文献.pdf", cover) == (None, "文献.pdf")
    assert catalog_identity("GBZ/T 192.2-2007", "原始文件", cover) == (
        "GBZ/T 192.2-2007",
        "原始文件",
    )
    assert catalog_identity(None, "GBZT 192.1.pdf", cover) == ("GBZT 192.1", "GBZT 192.1.pdf")


def test_amendments_only_apply_to_the_same_unambiguous_edition():
    first = "GBZ 2.1-2019 第1号修改单"
    assert _edition(first) == _edition("GBZ 2.1—2019") != ""
    assert _edition(first) != _edition("GBZ 2.1-2007")
    assert _edition(first) != _edition("GBZ 2.2-2019")
    assert not _edition("GBZ 2.1")
    assert not _edition("GBZ 2.1-2019 代替 GBZ 2.1-2007")
    assert standard_matches("GBZ 2.1-2019", first)
    cover = "《工作场所有害因素职业接触限值》（GBZ 2.1—2019）\n第1号修改单"
    number, title = catalog_identity(first, "修订.pdf", cover)
    assert number == first and "职业接触限值" in title
    profile = QueryProfile("GBZ 2.1-2019 第2号修改单")
    amendment = {"document_role": "amendment"}
    assert profile.document_weight({**amendment, "standard_no": first}) < profile.document_weight(
        {**amendment, "standard_no": first.replace("第1", "第2")}
    )


def test_clause_must_be_requested_and_have_a_boundary():
    assert not clause_number("GBZ/T 192.1—2025 0.5 mg")
    assert not clause_number("样品 6.1.2")
    assert not clause_number("GBZ/T 192.1-2025")
    profile = QueryProfile("GBZ/T 192.1 第6.1.2条")
    assert profile.passage_weight("6.1.2 采样", "text") > profile.passage_weight(
        "6.1.20 采样", "text"
    )


def test_sample_preparation_in_the_right_part_outranks_similar_introductory_text():
    profile = QueryProfile("总尘的滤膜怎么称重")
    right = {"name": "粉尘测定 第1部分：总粉尘浓度"}
    adjacent = {"name": "粉尘测定 第2部分：呼吸性粉尘浓度"}
    assert profile.document_weight(right) > profile.document_weight(adjacent)
    assert profile.passage_weight("滤膜的称量", "text") > profile.passage_weight(
        "主要技术变化为增加了滤膜称量要求", "text"
    )


def test_formula_lead_disambiguates_daily_and_weekly_equations():
    profile = QueryProfile("每周40小时噪声等效声级的计算公式")
    assert profile.relevant_lead("每周40 h等效声级按下式计算")
    assert not profile.relevant_lead("系数按下式计算")
    assert profile.passage_weight("L=W", "formula", "每周40 h等效声级") > profile.passage_weight(
        "L=D", "formula", "每日8 h等效声级"
    )
    label = "每周40 h噪声等效声级"
    assert profile.passage_weight("L=W", "formula", label) == profile.passage_weight(
        label + "\nL=W", "formula", label
    )
    assert profile.passage_weight("L=W", "formula", label) > profile.passage_weight(
        "每周40 h等效声级计算公式参见 GBZ/T 189.8",
        "formula",
        "每周40 h等效声级计算公式参见 GBZ/T 189.8",
    )


def test_pre_sample_weighing_does_not_surface_post_sample_instructions_first():
    query = QueryProfile("总尘采样前滤膜怎么称重")
    initial = "6.1.2 称量:准确称量滤膜，记录质量。"
    final = "采样后的滤膜在天平上称量。"
    assert query.passage_weight(initial, "text") > query.passage_weight(final, "text")
    assert query.passage_weight(initial, "text") > query.passage_weight(
        "采样前后均应使用同一台天平称量滤膜。", "text"
    )


def test_named_method_beats_generic_transport_text():
    query = QueryProfile("氨的采样和保存 纳氏试剂法")
    assert query.passage_weight("4 氨的纳氏试剂分光光度法", "text") > query.passage_weight(
        "采样后将样品放入容器中运输和保存。", "text"
    )


def test_limit_evidence_requires_the_right_substance_and_column():
    assert limit_subject("硫化氢的最高容许浓度") == "硫化氢"
    assert limit_subject("焊工接触电焊烟尘的限值是多少") == "电焊烟尘"
    assert limit_subject("巡检人员接触到的苯的职业接触限值") == "苯"
    assert limit_subject("二氧化硫的短时间接触容许浓度") == "二氧化硫"
    profile = QueryProfile("苯的职业接触限值")
    row = "| 中文名 | PC-TWA |\n| 苯 | 见说明 |"
    base = profile.passage_weight(row, "table")
    assert profile.passage_weight(row, "table", correction=True) > base
    assert base > profile.passage_weight(row.replace("苯", "甲苯"), "table", correction=True)
    assert base > profile.passage_weight("| 立项名称 | 苯的职业接触限值 |", "table")
    assert base > profile.passage_weight("| 生物限值 | 苯 |", "table")
