"""Cross-cutting regressions for the difference between discovery and citation."""

from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from occupational_health.api.schemas.evaluation import Citation, Finding
from occupational_health.mcp.server import build_server
from occupational_health.services.reporting.locators import leading_clause
from occupational_health.services.reporting.planning import build_plan
from occupational_health.services.reporting.review import _fact_issues, _quote_issues, _verbatim
from occupational_health.services.reporting.workflow import _research, writing_hint
from occupational_health.services.retrieval.service import RetrievalService


def source(text, **overrides):
    return dict(
        {
            "chunk_id": str(uuid4()),
            "document_name": "模拟来源",
            "page_start": 5,
            "page_end": 5,
            "text": text,
            "kind": "chunk",
            "block_type": "text",
            "standard_no": "GBZ/T 196-2025",
            "lifecycle_status": "current",
            "version_check": {"status": "eligible", "reasons": []},
        },
        **overrides,
    )


def issue_item(item_id, kind="scope", standards=None):
    return {
        "id": item_id,
        "query": "模拟分项",
        "kind": kind,
        "standards": standards or ["GBZ/T 196"],
    }


def reference(hit, quote, locator="6.1"):
    return Citation(
        chunk_id=hit["chunk_id"],
        pages="5",
        locator=locator,
        quote=quote,
        standard_no=hit["standard_no"],
    )


def test_real_split_shape_verifies_only_the_correct_heading():
    phrase = "本项目属于技术改造项目，评价需关注利旧设施情况。"
    body = phrase + "\n6.2 其他条件\n另一条内容与利旧设施无关。"
    page = "6.1 评价范围\n" + body.replace("，", ",").replace("。", ".")
    label = leading_clause(page, body)
    assert label == "6.1"
    assert not leading_clause(page + "\n" + page, body)
    assert not leading_clause("6.1 名称相同但原文不同", body)
    assert not leading_clause(page, "6.1 评价范围\n" + body)
    hit = source(body, leading_clause=label)
    item = issue_item("reuse")
    assert not _quote_issues(item, reference(hit, phrase), hit)
    assert _quote_issues(item, reference(hit, phrase, "6.2"), hit)
    assert _quote_issues(item, reference(hit, "另一条内容与利旧设施无关。"), hit)
    assert _quote_issues(item, reference(hit, "利旧设施无需纳入评价。"), hit)


def test_do_not_reverse_meaning_or_crop_a_measurement():
    project = "现场记录第3页写明未安装排风机。"
    finding = Finding(
        item_id="control",
        fact="安装排风机",
        fact_source="现场记录第3页",
        comparison="已有排风机足以满足要求",
        conclusion="符合",
    )
    assert _fact_issues(finding, project)
    assert not _verbatim("5mg/m³", "浓度15mg/m³")
    assert not _verbatim("5mg/m³", "浓度≥5mg/m³")
    hit = source("6.1 技术改造不得将利旧设施排除在评价范围之外。")
    assert _quote_issues(issue_item("reuse"), reference(hit, "将利旧设施排除在评价范围之外"), hit)


def test_wrong_hazard_and_incomplete_query_are_not_cleared():
    item = issue_item("noise_limit", "limit", ["GBZ 2.2"])
    quote = "高温作业场所限值应执行表中要求。"
    hit = source("6.1 " + quote, standard_no="GBZ 2.2-2007")
    assert any("对象" in msg for msg in _quote_issues(item, reference(hit, quote), hit))
    svc = Mock()
    svc.search.return_value = dict(
        items=[source("工业企业应逐项说明利旧情况、负荷及其影响。")],
        degraded=False,
        unmatched_queries=["岗位防护"],
    )
    evidence = _research(issue_item("reuse"), "2026-12-25", svc, None)
    assert evidence["state"] == "review" and evidence["unmatched_queries"]


def test_unsafe_target_table_not_evicted_by_clean_prose_or_neighbour():
    svc = Mock()
    task = dict(issue_item("xylene_limit", "limit", ["GBZ 2.1"]), subject="二甲苯")
    rows = [
        [{"text": v} for v in row]
        for row in [["中文名", "PC-TWA"], ["二甲苯（全部异构体）", "【待核】"], ["甲苯", "55"]]
    ]
    table = source(
        "",
        standard_no="GBZ 2.1-2019",
        kind="table",
        table={"matched_row_indices": [1], "rows": rows},
    )
    text = source("这是某一文件中的相关介绍，不能作为数值的凭证。", standard_no="GBZ 2.1-2019")
    svc.search.return_value = {"items": [text, text, text, table], "degraded": False}
    result = _research(task, "2026-12-25", svc, None)
    first = result["sources"][0]
    assert first["kind"] == "table" and "55" not in first["excerpt"]
    assert any("待核值" in problem for problem in first["issues"])
    table["table"]["matched_row_indices"] = [2]
    missing = _research(task, "2026-12-25", svc, None)
    assert any("未找到该物质" in e for e in missing["issues"])


@pytest.mark.parametrize(
    "query", ["实测噪声87dB(A)，是否达标？", "苯测值4mg/m³，合格吗？", "判断噪声是否超标"]
)
def test_implicit_judgement_triggers_plan(query):
    assert writing_hint(query)
    assert not writing_hint("GBZ 2.1 的封面和目录")


def test_six_analytes_and_noise_overflow_remain_visible():
    svc = RetrievalService(SimpleNamespace(max_query_characters=512, max_top_k=5, rrf_k=60))
    svc._search_one = Mock(return_value=([], []))
    result = svc.search(
        None, "请查苯、甲苯、二甲苯、丙酮、乙醇、甲醇的职业接触限值", "hybrid", 5, {}, False
    )
    assert not result["deferred_queries"]
    assert result["subqueries"][-2:] == ["乙醇 职业接触限值", "甲醇 职业接触限值"]
    assert len(result["topic_results"]) == 6
    assert len(result["unmatched_queries"]) == 6
    noise = svc.search(
        None,
        "检修岗位噪声测量、接触限值和作业分级，另查听力保护计划与体检周期",
        "hybrid",
        5,
        {},
        False,
    )
    assert any("限值" in q for q in noise["subqueries"])
    assert not noise["deferred_queries"] and len(noise["subqueries"]) == 5
    assert len(noise["unmatched_queries"]) == 5


def test_cases_from_occupational_hygiene_standard_appendices():
    def ids(text):
        return {i["id"] for i in build_plan(text, "现状评价")["items"]}

    textile = ids("纺织厂，三班倒工作制度，每班8 h、每周工作5 d。噪声是主要因素。")
    assert "noise_grading" in textile and "extended_shift" not in textile
    cleaning = ids("电子制造企业清洗工，每周6 d工作制，每班工作时间8 h，清洗剂组分为甲苯。")
    assert {"extended_shift", "toluene_limit", "chemical_method"} <= cleaning
    assert "combined_exposure" in ids("同时使用甲苯和二甲苯。")


def test_missing_measurement_requires_investigation_and_does_not_fill_record():
    for text in ("机修工未提供噪声检测报告", "噪声测量结果待补"):
        plan = build_plan(text, "现状评价")
        row = next(x for x in plan["items"] if x["id"] == "noise_method")
        assert "代表性测量记录和工况" in row["missing_facts"]


def test_clauses_expose_referenced_standards_for_follow_up():
    svc = Mock()
    svc.search.return_value = {
        "items": [source("利旧设施还须按 GBZ 1 和 GBZ 2.2 查明要求。详见 GBZ/T 196。")],
        "degraded": False,
    }
    hit = _research(issue_item("reuse"), "2026-12-25", svc, None)["sources"][0]
    assert hit["referenced_standards"] == ["GBZ 1", "GBZ 2.2"]


@pytest.mark.asyncio
async def test_mcp_lists_standard_outside_first_page_without_prefix_confusion(monkeypatch):
    from occupational_health.mcp import server

    async def stub(method, path, token):
        page = 1 if "page=1&" in path else 2
        doc = {"id": str(page), "title": ("GBZT 1960—2019" if page == 1 else "GBZT 196—2025")}
        return {"meta": {"total_pages": 2}, "items": [doc]}, None

    monkeypatch.setattr(server, "_request", stub)
    tool = build_server()._tool_manager.get_tool("list_documents")
    result = await tool.fn(None, keyword="GBZ/T 196")
    assert result["total"] == 1 and result["documents"][0]["document_id"] == "2"


@pytest.mark.asyncio
async def test_mcp_catalog_checks_year_from_verified_version_not_replaced_title(monkeypatch):
    from occupational_health.mcp import server

    async def stub(method, path, token):
        assert "as_of=2026-12-25" in path
        doc = {
            "id": "d",
            "title": "GBZ 2.2.pdf",
            "standard_no": None,
            "version_check": {"standard_no": "GBZ 2.2-2007", "status": "eligible"},
        }
        return {"meta": {"total_pages": 1}, "items": [doc]}, None

    monkeypatch.setattr(server, "_request", stub)
    tool = build_server()._tool_manager.get_tool("list_documents")
    data = await tool.fn(None, keyword="GBZ 2.2—2007", as_of="2026-12-25")
    assert data["documents"][0]["version_check"]["status"] == "eligible"
    assert data["documents"][0]["standard_no"] == "GBZ 2.2-2007"
