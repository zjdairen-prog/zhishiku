"""Regression checks for method, technical clause, table and formula retrieval."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from qdrant_client.http import models

from occupational_health.services.retrieval.keyword import KeywordRetriever
from occupational_health.services.retrieval.methods import analyte, mentions_analyte, method_weight
from occupational_health.services.retrieval.ranking import QueryProfile, diversify


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("空气中二氧化硫的甲醛缓冲液分光光度法", "二氧化硫"),
        ("用甲醛缓冲液法测定空气中的二氧化硫", "二氧化硫"),
        ("火电厂水处理岗位空气中的肼如何采样测定", "肼"),
        ("清洗岗位空气中正己烷的测定方法", "己烷"),
        ("空气样品中硫化氢用硝酸银比色测定的步骤", "硫化氢"),
        ("钨及其化合物的工作场所空气测定方法", "钨"),
        ("空气中环己烷浓度如何检测", "环己烷"),
        ("苯在空气中的测定方法", "苯"),
        ("正庚烷的采样方法", "庚烷"),
    ],
)
def test_extract_target_before_reagent_and_apart_from_workplace(query, expected):
    assert analyte(query) == expected


@pytest.mark.parametrize(
    "query",
    [
        "GBZ/T 300.60—2017 正己烷测定",
        "110-54-3 如何采样",
        "工作场所空气测定方法",
        "工作场所空气有毒物质测定 总则",
        "甲醛检测的职业接触限值",
        "清洗作业正己烷检测与防护",
        "粉尘采样器技术要求",
        "噪声测量计算公式",
        "密闭空间直读式气体检测仪如何选用",
    ],
)
def test_do_not_expand_unrelated_or_explicit_lookups(query):
    assert not analyte(query)


@pytest.mark.parametrize(
    ("name", "hit", "miss"),
    [
        ("肼", "空气中的蒸气态肼和偏二甲基肼", "偏二甲基肼的测定"),
        ("己烷", "正己烷的溶剂解吸法", "环己烷的测定"),
        ("己烷", "戊烷、己烷、庚烷", "异己烷的干扰"),
        ("甲苯", "苯、甲苯和二甲苯", "甲苯二异氰酸酯的测定"),
        ("苯", "空气中苯的测定", "甲苯的测定"),
    ],
)
def test_embedded_name_does_not_gain_a_subject_bonus(name, hit, miss):
    assert mentions_analyte(name, hit)
    assert not mentions_analyte(name, miss)


def test_principle_beats_a_reagent_or_interference_note():
    principle = "4.1 原理\n空气中的蒸气态肼用酸性硅胶采集。"
    assert method_weight("肼", principle) > method_weight("肼", "肼的共存会干扰测定")
    assert method_weight("肼", principle) > method_weight("肼", "4.1 原理\n偏二甲基肼用硅胶采集。")
    profile = QueryProfile("空气中二氧化硫的甲醛缓冲液分光光度法")
    assert profile.passage_weight(
        "4 二氧化硫的甲醛缓冲液分光光度法", "text"
    ) > profile.passage_weight("4 甲醛的分光光度法", "text")


@pytest.mark.parametrize("raw", [True, False])
def test_method_recall_keeps_query_scope_visibility_and_limit(raw):
    client = Mock()
    client.query_points.return_value = SimpleNamespace(points=[SimpleNamespace(id="a", score=1)])
    scope = models.Filter()
    query = "清洗岗位空气中正己烷的测定方法"
    assert KeywordRetriever(client).retrieve(query, 50, scope, raw) == [("a", 1.0)]
    calls = [c.kwargs for c in client.query_points.call_args_list]
    assert all(c["query_filter"] is scope for c in calls)
    assert {(c["query"].text, c["using"], c["limit"]) for c in calls} == {
        (q, field, count)
        for field in (["masked_text", "raw_text"] if raw else ["masked_text"])
        for q, count in [(query, 50), ("己烷 测定 原理", 20)]
    }


def test_limit_table_with_exact_name_beats_examples_and_similar_substances():
    profile = QueryProfile("甲苯的时间加权平均容许浓度")
    row = "| 中文名 | 化学文摘号CAS号 | PC-TWA |\n| 甲苯 | 108-88-3 |"
    weight = profile.passage_weight(row, "table")
    for other in ["告知卡\n" + row, "限值比值\n" + row, row.replace("甲苯", "二甲苯")]:
        assert profile.passage_weight(other, "table") < weight
    assert not QueryProfile("甲苯告知卡上的容许浓度").direct_limit
    assert not QueryProfile("职业接触限值比值算例").direct_limit


def test_instrument_requires_normative_text_and_not_a_table_of_contents():
    profile = QueryProfile("呼吸性粉尘个体采样器要符合哪些技术要求")
    technical = "4.1 设计要求\n个体采样器应配备计时器和佩戴装置。"
    for other in [
        "目 次\n4 技术要求\n4.1 设计要求\n5 试验方法",
        "4 技术要求\n4.1 设计要求……2",
        "个体采样器应符合 AQ 4204 的有关技术要求",
    ]:
        assert profile.passage_weight(technical, "text") > profile.passage_weight(other, "text")
    exact = QueryProfile("WS/T 762—2008 第5.1条 采样器技术要求")
    assert exact.passage_weight("5.1 试验条件", "text") > exact.passage_weight(technical, "text")


def test_calculation_scope_and_caption_disambiguate_formulas():
    sample = QueryProfile("呼吸性粉尘浓度怎么算")
    group = QueryProfile("矿山接尘作业人群呼吸性粉尘浓度几何平均计算公式")
    lead = "呼尘浓度按式（1）计算"
    average = "接尘作业人群呼吸性粉尘浓度几何平均按式（2）计算"
    assert sample.passage_weight("C=(W2-W1)/V", "formula", lead) > sample.passage_weight(
        "C=exp(x)", "formula", average
    )
    assert group.passage_weight("C=exp(x)", "formula", average) > group.passage_weight(
        "C=(W2-W1)/V", "formula", lead
    )
    assert sample.document_weight({"name": "呼吸性粉尘浓度测定"}) > sample.document_weight(
        {"name": "矿山呼吸性粉尘浓度测定"}
    )


def test_diversification_is_soft_stable_and_preserves_hits():
    entries = [(10 - i, {"document_id": key}, i) for i, key in enumerate("AAAABB")]
    result = diversify(entries)
    assert [entry[2] for entry in result] == [0, 1, 4, 5, 2, 3]
    assert diversify(entries[:4]) == entries[:4]


def test_optional_expansion_timeout_keeps_results_but_primary_failure_propagates():
    client = Mock()
    hit = SimpleNamespace(points=[SimpleNamespace(id="a", score=3)])
    client.query_points.side_effect = [hit, TimeoutError(), TimeoutError()]
    retriever = KeywordRetriever(client)
    query = "空气中肼的测定方法"
    assert retriever.retrieve(query, 4, None) == [("a", 3.0)]
    assert all(c.kwargs["limit"] == 4 for c in client.query_points.call_args_list)
    with pytest.raises(TimeoutError):
        retriever.retrieve(query, 4, None)


@pytest.mark.parametrize(
    ("query", "preferred", "other", "kind"),
    [
        (
            "个体采样器的负载能力要求",
            "4.3.2 按规定方法进行负载能力试验，流量变化应在规定范围内。",
            "本标准主要变化如下，增加个体采样器的负载能力要求。",
            "text",
        ),
        (
            "矿山怎样确定采样对象",
            "4.2 采样对象的选择\n依据调查结果和评价目的，选择具有代表性的作业人员作为采样对象。",
            "A.3 矿山采样对象的选择按 GBZ 159 执行。",
            "text",
        ),
        (
            "二异氰酸甲苯酯岗位的职业病危害告知卡",
            "4.2.17 二异氰酸甲苯酯\n| 有毒物品 注意防护 |",
            "4.2.1 二甲苯\n| 有毒物品 注意防护 |",
            "table",
        ),
        (
            "火电厂控制效果评价检测内容",
            "表 C.1 主要职业卫生检测内容\n| 类别 | 项目 |",
            "表 B.1 火电厂控制效果评价报告清单",
            "table",
        ),
        (
            "清洗时使用溶剂的防护",
            "清洗时应使用专用容器降低风险。",
            "清洗时使用溶剂的防护知识培训。",
            "text",
        ),
    ],
)
def test_select_requested_evidence_over_incidental_mentions(query, preferred, other, kind):
    profile = QueryProfile(query)
    assert profile.passage_weight(preferred, kind) > profile.passage_weight(other, kind)


@pytest.mark.parametrize("wanted,other", [("呼尘", "总尘"), ("总尘", "呼尘")])
def test_same_formula_different_dust_fractions(wanted, other):
    profile = QueryProfile(f"用滤膜质量怎么计算{wanted}浓度")
    eq = "C=(W2-W1)/V"
    assert profile.passage_weight(eq, "formula", f"按式计算{wanted}浓度") > profile.passage_weight(
        eq, "formula", f"按式计算{other}浓度"
    )
