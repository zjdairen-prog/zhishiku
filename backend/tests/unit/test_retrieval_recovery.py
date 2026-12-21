"""Composite questions, evidence checks and bounded retries without external services."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from occupational_health.api.schemas.search import SearchData
from occupational_health.services.retrieval.aggregation import combine
from occupational_health.services.retrieval.methods import analyte
from occupational_health.services.retrieval.planning import subqueries
from occupational_health.services.retrieval.service import RetrievalService
from occupational_health.services.retrieval.support import alternate, method_passage


def passage(key, text):
    return dict(document_id=key, chunk_id=key, text=text, page_start=1, page_end=1)


def engine(calls):
    settings = SimpleNamespace(max_query_characters=512, max_top_k=5, rrf_k=60)
    service = RetrievalService(settings, audit=Mock())
    service._search_one = Mock(side_effect=calls)
    return service


actor = SimpleNamespace(actor_type="user", id="tester")


@pytest.mark.parametrize(
    "question",
    [
        "工作场所空气中肼和氢氧化钠分别如何采集？",
        "肼及氢氧化钠在工作场所空气中怎么采样？",
        "如何分别测定空气中的肼、氢氧化钠？",
        "肼与氢氧化钠在空气里的测定方法各是什么？",
    ],
)
def test_subject_and_verb_order(question):
    assert [analyte(t) for t in subqueries(question, 5)] == ["肼", "氢氧化钠"]


@pytest.mark.parametrize("modal", ["要", "需要", "需", "该", "必须", "可以"])
def test_modal_before_a_shared_action_is_not_a_name_suffix(modal):
    plan = subqueries(f"空气中苯和甲苯{modal}怎样采集？", 5)
    assert [analyte(t) for t in plan] == ["苯", "甲苯"]


def test_equation_keeps_its_caption_even_when_other_results_have_prose():
    equation = dict(passage("a", "X = a / b"), clause_context="按下式计算呼尘浓度。X = a / b")
    example = passage("b", "示例中呼吸性粉尘浓度如何计算。")
    focus = "呼吸性粉尘 浓度计算公式"
    assert combine([], [(focus, [equation, example])], 1) == [equation]


def test_shared_list_does_not_swallow_an_independent_report_task():
    plan = subqueries("火电厂水处理车间检测内容有哪些？正己烷、环己烷在空气中如何采样？", 5)
    assert {analyte(t) for t in plan if t.startswith("空气中")} == {"己烷", "环己烷"}
    assert len(plan) == 3 and any("水处理" in t for t in plan)


def test_preserves_family_names_and_two_distinct_actions():
    plan = subqueries("锰及其化合物、铅及其化合物如何测定？", 5)
    assert len(plan) == 2 and all("及其化合物" in x for x in plan)
    plan = subqueries("空气中甲苯与二甲苯的采样方法和职业接触限值怎么查？", 5)
    assert len(plan) == 4 and sum("限值" in t for t in plan) == 2


@pytest.mark.parametrize(
    "question",
    [
        "班前、班中、班末的生物样品如何采集？",
        "个体呼吸性粉尘采样对象如何选择和确定采样时间？",
        "测定空气中的苯和甲苯，按 GBZ/T 300.66—2017 的要求",
        "甲苯108-88-3和二甲苯的限值",
    ],
)
def test_no_spurious_analytes_or_expansion_of_identifiers(question):
    assert subqueries(question, 5) == []


def test_sampling_context_and_machine_controls_stay_separate():
    plan = subqueries("采煤机喷雾水压如何核对？岩尘样品中游离二氧化硅怎么用焦磷酸法测定？", 5)
    assert len(plan) == 2 and any("采煤机" in t for t in plan)
    assert all("岩尘样品" not in t for t in plan)


def test_independent_unknown_question_and_two_known_tasks():
    plan = subqueries("噪声如何测量和分级？项目归档需要哪些文件？", 5)
    assert len(plan) == 3 and "项目归档需要哪些文件" in plan


def test_container_is_not_a_measurement_subject():
    plan = subqueries("清洗用正己烷的容器如何防护，另一个物质甲苯的PC-TWA是多少？", 5)
    assert len(plan) == 2 and any("正己烷" in t and "容器" in t for t in plan)
    assert any(t.startswith("甲苯 ") for t in plan)


def test_sodium_hydroxide_in_parentheses_is_distinct_from_reagent():
    method = passage("m", "空气中水溶性钠及其化合物（包括氢氧化钠和碳酸钠等）用滤膜采集。")
    reagent = passage("r", "空气中其他物质用氢氧化钠溶液采集。")
    listing = dict(passage("l", "采样岗位 | 氢氧化钠 | 肼"), table={"rows": [[]]})
    assert method_passage("氢氧化钠", method)
    assert not method_passage("氢氧化钠", reagent)
    assert not method_passage("氢氧化钠", listing)
    assert not method_passage("肼", passage("a", "空气中甲基肼用硅胶采集。"))


def test_matched_job_is_required_not_an_unrelated_row_in_the_same_table():
    table = dict(
        passage("w", "主要检测内容 水处理 机修"),
        table={
            "rows": [[{"text": "机修"}], [{"text": "水处理值班员"}]],
            "matched_row_indices": [0],
        },
    )
    plan = [("火力发电企业 水处理 职业卫生检测内容", [table])]
    assert combine([], plan, 5) == []
    table["table"]["matched_row_indices"] = [1]
    assert combine([], plan, 5) == [table]


def test_direct_passage_from_original_beats_an_incidental_context_match():
    scope = dict(passage("a", "本文件适用于卸煤设备。"), clause_context="上文提及落料和诱导风。")
    direct = passage("b", "转运过程的落料会引起诱导风。")
    focus = "输送及转运 落料 诱导风"
    result = combine([direct], [(focus, [scope])], 3)
    assert result[0]["evidence_queries"] == [focus]
    assert result[0]["chunk_id"] == "b"


def test_specific_record_duties_are_not_satisfied_by_general_approval():
    signoff = passage("a", "报告编写人和审核人签名。")
    duties = passage("b", "项目参与人员在技术报告及原始记录上签字。")
    query = "报告审核人 原始记录 签字"
    assert combine([], [(query, [signoff, duties])], 1) == [duties]
    assert not combine([], [(query, [signoff])], 5)


@pytest.mark.parametrize("raw", [True, False])
def test_only_the_gap_is_retried_and_filter_audit_and_original_label_are_kept(raw):
    q = "空气中肼与甲苯分别如何采样？"
    first, second = subqueries(q, 5)
    a = passage("a", "空气中肼用吸附管采集。")
    b = passage("b", "空气中甲苯用活性炭采集。")
    service = engine([([], []), ([a], []), ([a], []), ([b], [])])
    scope = {"block_types": ["text"]}
    data = service.search(actor, q, "hybrid", 2, scope, raw)
    calls = service._search_one.call_args_list
    assert [c.args[0] for c in calls] == [q, first, second, alternate(second)]
    assert all(
        c.args[3] is scope and c.args[4] is raw and c.args[5] is calls[0].args[5] for c in calls
    )
    assert data["total"] == 2 and data["items"][1]["evidence_queries"] == [second]
    assert data["supplemental_queries"] == [
        dict(focus=second, query=alternate(second), matched=True)
    ]
    assert not data["unmatched_queries"]
    service.audit.record_search.assert_called_once()


def test_reuse_original_and_never_label_an_unrelated_substance():
    q = "甲苯与正己烷在空气中怎样采样？"
    a = passage("a", "甲苯用活性炭采集。")
    other = passage("r", "环己烷用活性炭采集。")
    service = engine([([a], []), ([], []), ([other], []), ([other], [])])
    data = service.search(actor, q, "hybrid", 5, {}, False)
    assert service._search_one.call_count == 4
    assert data["unmatched_queries"] == subqueries(q, 5)[1:]
    assert not data["supplemental_queries"][0]["matched"]
    assert data["items"] == [a]


def test_max_two_additional_calls_and_no_retries_after_source_failure():
    q = "乙二醇、甲苯、肼与锰分别如何采样？"
    assert len(subqueries(q, 5)) == 4
    service = engine([([], []) for _ in range(7)])
    data = SearchData.model_validate(service.search(actor, q, "hybrid", 5, {}, False))
    assert len(data.supplemental_queries) == 2 and len(data.unmatched_queries) == 4
    partial = engine([([], []) for _ in range(5)] + [([], ["semantic"])])
    result = partial.search(actor, q, "hybrid", 5, {}, False)
    assert partial._search_one.call_count == 6 and result["degraded"]
    assert len(result["supplemental_queries"]) == 1
