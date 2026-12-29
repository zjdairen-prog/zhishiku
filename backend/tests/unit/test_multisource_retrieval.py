"""Regression tests for multi-source retrieval, independent of the local index."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from occupational_health.api.schemas.search import SearchData
from occupational_health.domain.enums import RetrievalMode
from occupational_health.services.retrieval.aggregation import combine, distinct_passages
from occupational_health.services.retrieval.intent import EvidenceIntent
from occupational_health.services.retrieval.methods import analyte
from occupational_health.services.retrieval.planning import subqueries
from occupational_health.services.retrieval.ranking import QueryProfile
from occupational_health.services.retrieval.service import RetrievalService
from occupational_health.services.retrieval.table_matching import matched_rows


def hit(key, text, number="WS/T 101—2020", role="main"):
    return dict(
        chunk_id=key,
        document_id=key,
        document_role=role,
        page_start=2,
        page_end=2,
        text=text,
        standard_no=number,
    )


@pytest.mark.parametrize(
    "query",
    [
        "职业卫生评价报告中怎样选择类比企业",
        "工作场所空气中苯、甲苯、二甲苯和乙苯的测定",
        "苯的职业接触限值 71-43-2 和甲苯的限值",
        "GBZ 2.1—2019 电焊烟尘限值和锰检测方法",
        "噪声作业的分级原则和分级方法",
        "甲苯的采样和测定步骤",
        "焊接车间半自动焊和自动焊工位如何通风",
        "呼吸性粉尘采样器技术条件和试验方法",
    ],
)
def test_single_request_keeps_original(query):
    assert not subqueries(query, 5)


def test_subqueries_inherit_subject_and_handling():
    q = "工作场所空气中环己烷和正己烷分别如何采样测定？"
    assert [analyte(t) for t in subqueries(q, 5)] == ["环己烷", "己烷"]
    q = "清洗岗位正己烷的气相色谱检测方法和容器防护措施有哪些？"
    plan = subqueries(q, 5)
    assert analyte(plan[0]) == "己烷" and "气相色谱" in plan[0]
    assert "正己烷" in plan[1] and "防护" in plan[1]


def test_parallel_fields_and_limits_are_bounded():
    q = "检修岗位噪声测量、接触限值和作业分级，另查听力保护计划与体检周期"
    assert len(subqueries(q, 5)) == 5
    assert len(subqueries(q, 2)) == 2
    assert not subqueries(q, 1)
    terms = subqueries("甲苯与二甲苯的PC-TWA分别是多少？", 5)
    assert len(terms) == 2
    assert all("pc-twa" in t.casefold() for t in terms)


def test_two_focus_queries_one_table_merge_exact_rows():
    first = dict(hit("aa", "table"), parent_chunk_id="table1", table={"matched_row_indices": [15]})
    second = dict(hit("bb", "table"), parent_chunk_id="table1", table={"matched_row_indices": [22]})
    fallback = hit("cc", "背景")
    data = [[{"text": "PC-TWA"}]] + [[{"text": ""}] for _ in range(22)]
    data[15][0]["text"] = "锰"
    data[22][0]["text"] = "镍"
    for item in (first, second):
        item["table"]["rows"] = data
    rows = combine([fallback], [("锰 限值", [first]), ("镍 限值", [second])], 3)
    assert len(rows) == 2 and rows[-1] == fallback
    assert rows[0]["evidence_queries"] == ["锰 限值", "镍 限值"]
    assert rows[0]["table"]["matched_row_indices"] == [15, 22]


def test_a_similar_name_or_unrelated_row_is_not_chemical_limit_evidence():
    table = {
        "rows": [[{"text": value}] for value in ("PC-TWA", "甲苯", "苯")],
        "matched_row_indices": [1],
    }
    other = dict(hit("aa", "表"), table=table)
    results = combine([other], [("苯 职业接触限值", [other])], 5)
    assert results == [other] and "evidence_queries" not in other
    table["rows"][0][0]["text"] = "PC-TWAmg/m³"
    results = combine([], [("甲苯 职业接触限值", [other])], 5)
    assert results[0]["evidence_queries"] == ["甲苯 职业接触限值"]


def test_same_parent_distinct_sibling_evidence_and_partial_fallback():
    first = dict(hit("a", "岗位要求"), parent_chunk_id="p")
    second = dict(hit("b", "时间要求"), parent_chunk_id="p")
    other = hit("c", "其他要求")
    assert combine([other], [("岗位", [first]), ("时间", [second])], 2) == [first, second]
    assert combine([other], [("未找到", []), ("时间", [second])], 3) == [second, other]


def test_duplicate_edition_does_not_hide_amendments_or_revisions():
    a = hit("1", "检查 周期", "GBZ 188—2025")
    b = dict(hit("2", "检查周期", None), document_name="GBZ-188-2025_规范.pdf")
    other = hit("3", "检查周期", "GBZ 188—2014")
    notice = hit("4", "检查周期", "GBZ 188—2025", "amendment")
    entries = [(10, x, {"block_type": "text"}, {}) for x in [a, b, other, notice]]
    assert [t[1] for t in distinct_passages(entries)] == [a, other, notice]
    assert combine([b, other, notice], [("检查周期", [a]), ("原件", [b])], 5) == [a, other, notice]


def test_method_names_do_not_promote_confusable_compounds():
    unrelated = hit("a", "空气中的一氧化碳用采气袋采集")
    target = hit("b", "一氧化氮和二氧化氮的测定方法")
    branch = "空气中一氧化氮 采样测定原理"
    results = combine([target], [(branch, [unrelated]), ("修改单", [target])], 2)
    assert results == [target] and target["evidence_queries"] == [branch]


def test_principles_beat_covers_without_suppressing_bibliographic_search():
    cover = "中华人民共和国国家职业卫生标准\nGBZ/T 300.9—2017\n铬及其化合物"
    question = QueryProfile("GBZ/T 300.9—2017 铬及其化合物测定")
    assert question.passage_weight(
        "4.1 原理\n空气中铬及其化合物的采集", "text"
    ) > question.passage_weight(cover, "text")
    assert QueryProfile("GBZ/T 300.9—2017 封面").passage_weight(cover, "text") >= 1


def test_workplace_rows_do_not_override_numbers():
    table = {"matched_row_range": [2, 2]}
    cells = [
        ["项目", "岗位"],
        ["肼", "电厂水处理值班员"],
        ["换气次数", "中水处理间"],
        ["甲苯", "108-88-3"],
    ]
    assert matched_rows(table, "火电企业水处理车间主要检测内容", cells, 1) == [1]
    assert matched_rows(table, "水处理岗位 108-88-3", cells, 1) == [3]


@pytest.mark.parametrize("raw", [False, True])
def test_one_audit_shared_scope_and_failure_isolation(raw):
    cfg = SimpleNamespace(max_query_characters=512, max_top_k=5, rrf_k=60)
    audit = Mock()
    service = RetrievalService(cfg, audit=audit)
    service._search_one = Mock(side_effect=[([], ["semantic"]), ([], []), ([], ["keyword"])])
    actor = SimpleNamespace(id="abc", actor_type="user")
    scope = {"block_types": ["table"]}
    q = "甲苯和二甲苯的限值分别是多少？"
    search = service.search(actor, q, "hybrid", 5, scope, raw)
    calls = service._search_one.call_args_list
    assert len(calls) == 3
    assert all(
        c.args[3] is scope and c.args[4] is raw and c.args[5] is calls[0].args[5] for c in calls
    )
    assert all(c.args[1] == RetrievalMode.KEYWORD for c in calls[1:])
    assert search["degraded"] and search["total"] == 0
    assert len(SearchData.model_validate(search).subqueries) == 2
    audit.record_search.assert_called_once()
    assert q in audit.record_search.call_args.args


def test_single_file_scope_does_not_expand():
    cfg = SimpleNamespace(max_query_characters=512, max_top_k=5, rrf_k=60)
    service = RetrievalService(cfg)
    service._search_one = Mock(return_value=([], []))
    data = service.search(
        None, "总尘和呼尘分别如何计算浓度", "semantic", 5, {"document_ids": ["d"]}, False
    )
    service._search_one.assert_called_once()
    assert data["subqueries"] == []


def test_sentence_fallback_skips_background_and_ambiguous_pronouns():
    query = "某工厂正进行检修。如何测空气中正己烷？另查甲苯的PC-TWA。"
    parts = subqueries(query, 5)
    assert len(parts) == 2 and analyte(parts[0]) == "己烷"
    assert parts[1] == "甲苯的PC-TWA"
    assert not subqueries("检修时空气中正己烷怎么测？它是否有特殊要求？", 5)


def test_workface_qualifier_distinguishes_cutting_from_excavation():
    mining = QueryProfile("采煤机内外喷雾工作压力")
    driving = QueryProfile("掘进机内外喷雾工作压力")
    a = {"name": "综采工作面综合防尘技术规范"}
    b = {"name": "综掘工作面综合防尘技术规范"}
    assert mining.document_weight(a) > mining.document_weight(b)
    assert driving.document_weight(b) > driving.document_weight(a)


def test_hygiene_query_keeps_industry_and_control_type():
    request = QueryProfile("水泥生产企业破碎和输送如何防尘防毒")
    assert request.document_weight(
        {"name": "水泥生产企业防尘防毒技术规范"}
    ) > request.document_weight({"name": "其他行业防尘防毒技术规范"})
    assert request.passage_weight(
        "破碎机的输送设备应密闭并设除尘设施。", "text"
    ) > request.passage_weight("破碎机附近的值班室应为隔声室。", "text")


def test_signing_duties_and_signoff_both_beat_an_empty_signature_box():
    form = "报告审核人（签名） 项目负责人（签名）"
    duty = "参与人员按照职责分工在技术报告及记录上签字。"
    approval = "检测报告应有编写人和审核人签名。"
    intent = EvidenceIntent("检测报告应由谁签字")
    for clause in (duty, approval):
        assert intent.passage_weight(clause, "text") > intent.passage_weight(form, "text")
    template = EvidenceIntent("检测报告签字页模板")
    assert template.passage_weight(duty, "text") == template.passage_weight(form, "text")


def test_equivalent_passage_uses_official_attachment_in_both_orders(monkeypatch):
    from occupational_health.services.retrieval import aggregation

    monkeypatch.setattr(aggregation, "_OFFICIAL_COPIES", {"official"})
    local = (1, hit("local", "检查 周期", "GBZ 188—2025"), {"block_type": "text"}, {})
    source = (0.9, hit("source", "检查周期", "GBZ 188—2025"),
              {"block_type": "text", "file_sha256": "official"}, {})
    assert distinct_passages([local, source]) == [source]
    assert distinct_passages([source, local]) == [source]
    source[1]["page_start"] += 1
    assert distinct_passages([local, source]) == [local, source]
