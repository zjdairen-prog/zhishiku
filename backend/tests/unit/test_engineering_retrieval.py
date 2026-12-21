"""Tests for process-specific evidence checks independent of the document collection."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from occupational_health.services.retrieval.aggregation import combine
from occupational_health.services.retrieval.engineering import engineering_task, engineering_tasks
from occupational_health.services.retrieval.methods import analyte
from occupational_health.services.retrieval.planning import subqueries
from occupational_health.services.retrieval.ranking import QueryProfile
from occupational_health.services.retrieval.service import RetrievalService
from occupational_health.services.retrieval.terms import limit_subject


def _passage(name, text, key="1", **extra):
    return dict(
        document_id=key,
        chunk_id=key,
        document_name=name,
        text=text,
        page_start=3,
        page_end=3,
        **extra,
    )


def _engine(*answers):
    settings = SimpleNamespace(max_query_characters=512, max_top_k=5, rrf_k=60)
    service = RetrievalService(settings, audit=Mock())
    service._search_one = Mock(side_effect=answers)
    return service


_ACTOR = SimpleNamespace(actor_type="user", id="tester")
_OXYGEN = "有限空间内焊接时，能直接用氧气换气吗？"
_TITLE = "焊接与切割安全"


def test_link_independent_actions_to_pair_and_keep_column():
    q = "班组接触环己烷与乙二醇，前者怎样测定，后者的PC-STEL应核对哪一行？"
    method, column = subqueries(q, 5)
    assert analyte(method) == "环己烷"
    assert limit_subject(column) == "乙二醇" and "stel" in column.casefold()
    assert not subqueries("苯、甲苯和乙醇，前者如何测定，后者的PC-TWA是多少？", 5)
    assert not subqueries("氨和肼，已更换原料，前者如何测定，后者的PC-TWA是多少？", 5)


@pytest.mark.parametrize("question", ["表里苯的PC-STEL查哪列？", "苯的PC-TWA应当查哪一行？"])
def test_locator_words_are_not_the_limit_subject(question):
    assert limit_subject(question) == "苯"


@pytest.mark.parametrize("name", ["工作场所风速", "压差", "前者", "通风阻力", "检测内容"])
def test_no_phantom_analytes(name):
    assert not analyte(f"空气中{name}的测定方法")


def test_shared_records_and_independent_equipment_properties():
    pair = subqueries("袋式和电除尘的运行记录如何整理？", 5)
    assert len(pair) == 2
    assert {t[:2] for t in pair} == {"袋式", "电除"}
    plan = subqueries("袋式除尘器的进出口压差如何监测？电除尘器的运行记录在哪里上报？", 5)
    assert len(plan) == 2 and "压差" in plan[0] and "电除尘" in plan[1]
    assert not subqueries("HJ 2028—2013 电除尘和袋式除尘记录怎么管？", 5)


@pytest.mark.parametrize(
    "prompt",
    ["煤矿用防尘口罩的过滤效率如何测定？", "袋式除尘器运行记录样表", "焊接辅助人员的听力防护"],
)
def test_do_not_turn_unrelated_requests_into_clauses(prompt):
    assert not engineering_tasks(prompt)


def test_process_title_discriminates_identical_wording():
    scr = "脱硝工程技术规范 选择性催化还原法"
    sncr = "脱硝工程技术规范 选择性非催化还原法"
    body = "储存与供应区域设置洗眼器和防毒面罩。"
    first = _passage(scr, body, "a")
    second = _passage(sncr, body, "b")
    a, b = subqueries("SCR和SNCR的储存与供应区洗眼器和防毒面罩如何设置？", 5)
    assert combine([], [(a, [second, first]), (b, [first, second])], 5) == [first, second]
    assert first["evidence_queries"] == [a] and second["evidence_queries"] == [b]
    profile = QueryProfile("SNCR还原剂系统")
    assert profile.document_weight({"name": sncr}) > profile.document_weight({"name": scr})


def test_same_title_and_page_do_not_make_a_test_method_a_requirement():
    task = engineering_task("粉尘浓度传感器连续运行的基本误差有什么要求？")
    assert task
    assert not task.supports("传感器连续运行一段时间，再计算基本误差。")
    assert not task.supports("连续运行后记录基本误差。试验期间不得调整传感器。")
    assert task.supports("连续工作的基本误差应符合下列要求。")
    assert not task.supports("连续工作时间见图。5.3.2基本误差应符合设计。")


def test_multiple_properties_are_distinct_even_in_the_same_standard():
    plan = subqueries("井下防尘口罩按结构分为几种，过滤效率又有几个等级？", 5)
    assert len(plan) == 2
    assert any("结构" in q for q in plan) and any("效率" in q for q in plan)
    plan = subqueries(
        "氨法脱硫储罐区围堰容量按什么确定？洗眼器如何设置？氨泄漏报警还有哪些要求？",
        5,
    )
    assert len(plan) == 3 and all("氨法" in q for q in plan)
    assert len(set(plan)) == 3


def test_process_changes_bind_the_next_control_to_the_right_unit():
    plan = subqueries(
        "电厂有SCR脱硝和氨法烟气脱硫。脱硫侧洗眼器的保护半径如何查？"
        "脱硝侧的还原剂区气体泄漏报警怎么设置？",
        5,
    )
    assert len(plan) == 2
    assert any("氨法" in q and "洗眼器" in q for q in plan)
    assert any("催化还原" in q and "泄漏" in q for q in plan)


def test_management_and_maintenance_are_distinct():
    plan = subqueries("煤矿井下局扇日常由谁负责，运转多久要升井检修？", 5)
    assert len(plan) == 2 and all("局部通风机" in q for q in plan)
    assert not engineering_tasks("普通厂房局部通风机的检修周期")


@pytest.mark.parametrize("header", ["参考接触浓度", "OELs PC-STEL", "实测浓度"])
def test_a_secondary_or_different_limit_column_cannot_be_credited(header):
    def row(name, key):
        table = dict(
            header_rows=1, rows=[[{"text": name}], [{"text": "甲苯"}]], matched_row_indices=[1]
        )
        return _passage("限值表", name, key, table=table)

    wrong, right = row(header, "a"), row("PC-TWA", "b")
    assert combine([], [("甲苯 PC-TWA", [wrong, right])], 5) == [right]


@pytest.mark.parametrize("raw", [True, False])
def test_single_clause_reuses_original_and_retries_only_missing_evidence(raw):
    wrong = _passage(_TITLE, "氧气切割时应用局部机械通风去除烟雾。")
    right = _passage(_TITLE, "氧气与混合气不得用于通风。", "2")
    engine = _engine(([wrong], []), ([right], []))
    scope = {"block_types": ["text"]}
    result = engine.search(_ACTOR, _OXYGEN, "hybrid", 5, scope, raw)
    assert len(result["supplemental_queries"]) == 1
    retry = result["supplemental_queries"][0]
    assert retry["matched"] and retry["query"] != _OXYGEN
    assert result["items"][0] is right and "evidence_queries" not in wrong
    first, second = engine._search_one.call_args_list
    assert second.args[3] is scope and second.args[4] is raw and second.args[5] is first.args[5]
    assert engine.audit.record_search.call_count == 1


def test_another_standard_and_parent_only_are_not_enough():
    misplaced = _passage("矿井通风", "氧气与混合气不得用于通风。")
    parent_only = _passage(_TITLE, "目录", "2", parent_text=misplaced["text"])
    engine = _engine(([misplaced], []), ([parent_only], []))
    result = engine.search(_ACTOR, _OXYGEN, "hybrid", 5, {}, False)
    assert result["unmatched_queries"] == result["subqueries"]
    assert result["supplemental_queries"][0]["matched"] is False
    assert not any("evidence_queries" in hit for hit in result["items"])


@pytest.mark.parametrize(
    "query,failures,scope",
    [
        (_OXYGEN, ["keyword"], {}),
        (_OXYGEN, [], {"document_ids": ["00000000-0000-0000-0000-000000000001"]}),
        ("GB 9448—2025 8.1.4 " + _OXYGEN, [], {}),
        ("7782-44-7 " + _OXYGEN, [], {}),
    ],
)
def test_no_new_search_when_scoped_identified_or_degraded(query, failures, scope):
    engine = _engine(([], failures))
    result = engine.search(_ACTOR, query, "hybrid", 5, scope, False)
    assert not result["supplemental_queries"] and engine._search_one.call_count == 1
