from __future__ import annotations

import subprocess
import sys
import uuid
from types import SimpleNamespace

import pytest
from docx import Document as Word
from rag_eval_samples import api_data, api_item, golden, mcp_payload

from occupational_health.core.config import Settings
from occupational_health.mcp.server import _table_markdown, _table_window_markdown
from occupational_health.services.chunking.service import ChunkInput, split_pages
from occupational_health.services.embedding.model import Embedder
from occupational_health.services.extraction.document_loader import load_pages
from occupational_health.services.extraction.mineru import (
    ParsedPage,
    _merge_cross_page_tables,
    _table_segment,
    _wait_parser,
)
from occupational_health.services.extraction.pdf_evidence import (
    restore_breaks,
    restore_header_units,
    verify_inline_units,
)
from occupational_health.services.extraction.table_html import (
    canonical_rows,
    parse_html_table,
)
from occupational_health.services.extraction.tables import TableSegment
from occupational_health.services.indexing.qdrant import QdrantIndexer
from occupational_health.services.retrieval.keyword import numeric_terms
from occupational_health.services.retrieval.service import (
    _table_payload,
    clause_context,
)
from occupational_health.services.retrieval.terms import (
    cas_numbers,
    evidence_weight,
    standard_matches,
    standard_number,
)
from rag_eval.matching import evaluate, results_from_api, results_from_mcp

HEADER = (
    '<tr><td rowspan="2">序号</td><td rowspan="2">名称</td>'
    '<td rowspan="2">CAS号</td><td colspan="2">OELs</td></tr>'
    "<tr><td>MAC</td><td>PC-TWA</td></tr>"
)


def _html(*rows):
    return (
        "<table>"
        + HEADER
        + "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
        + "</table>"
    )


def test_default_ranking_flags_and_ab_switches():
    settings = Settings(_env_file=None)
    assert not settings.skip_short_query_boost and not settings.downrank_drafting_tables
    sample = "短问题需要匹配"
    assert evidence_weight(sample, sample, False, settings) == 5
    assert evidence_weight("查询", "起草单位", True, settings) == 1
    settings.skip_short_query_boost = settings.downrank_drafting_tables = True
    assert evidence_weight(sample, sample, False, settings) == 1
    assert evidence_weight("查询", "起草单位", True, settings) < 1
    assert evidence_weight("起草人", "起草人", True, settings) == 1


@pytest.mark.parametrize("query", ["532-27-4", "CAS 532–27–4", "查询CAS号：532 - 27 - 4的限值"])
def test_cas_not_tokenized_as_fragments(query):
    assert cas_numbers(query) == ["532-27-4"]
    assert numeric_terms(query) == ["532-27-4"]
    assert not cas_numbers("5.27.4 / 532-27-43 / 2025-01-01")
    settings = Settings(_env_file=None)
    assert evidence_weight(query, "CAS 532-27-4 | PC-TWA", True, settings) > (
        evidence_weight(query, "5.27.4 体检", False, settings)
    )


def test_named_limit_column_outweighs_biological_limit():
    settings = Settings(_env_file=None)
    assert evidence_weight("甲的 MAC", "| 甲 | MAC |", True, settings) > (
        evidence_weight("甲的 MAC", "| 甲 | 生物限值 |", True, settings)
    )


def test_limit_lookup_requires_evidence_in_a_column_not_a_project_title():
    settings = Settings(_env_file=None)
    query = "甲 职业接触限值 修改单"
    info = "| 立项名称 | 物质 | 负责人 |\n| 甲的职业接触限值 | 甲 | 某某 |"
    limits = "| 物质 | PC-TWA |\n| 甲 | 2 |"
    assert evidence_weight(query, limits, True, settings) > evidence_weight(
        query, info, True, settings
    )


def test_standard_number_only_when_unambiguous():
    assert standard_number("规范GBZ/T 123.4—2025.pdf") == "GBZ/T 123.4—2025"
    assert standard_number("GBZ 188—2025 代替 GBZ 188—2014") is None
    assert standard_number("没有编号的文件") is None


def test_large_table_keeps_both_header_rows_and_late_exact_hit():
    rows = [[str(i), "乙甲", "100-11-2", "-", "1"] for i in range(90)]
    rows.append(["91", "甲", "532-27-4", "-", "2"])
    table = _table_payload({"table_html": _html(*rows)}, {"row_start": 91, "row_end": 92})
    for query in ["甲的限值", "532–27–4", "甲的 MAC"]:
        brief, preview = _table_window_markdown(table, query)
        assert preview["matched_rows"] == [92]
        assert "| MAC | PC-TWA |" in brief
        assert "532-27-4" in brief
        assert "532-27-4" in _table_markdown(table, query)
    _, preview = _table_window_markdown(table, "11-11-1")
    assert preview["matched_rows"] == []


def test_one_representation_for_review_and_masking():
    html = _html(["1", "姓名：李明", "123-45-6", "--", "0.051"])
    table = _table_payload({"table_html": html})
    assert table["needs_review"]
    assert "待核" in table["markdown"] and "0.051" not in str(table)
    assert "李明" not in str(table) and "[姓名]" in table["markdown"]
    assert "李明" in _table_payload({"table_html": html}, include_raw=True)["markdown"]
    assert "待核" in _table_markdown(table)
    regular = _table_payload({"table_html": _html(["2", "甲", "101-11-1", "-", "0.051"])})
    assert not regular["needs_review"] and "0.051" in regular["markdown"]


def test_same_number_amendment_notice_bound_to_exact_row():
    html = _html(["1", "甲", "123-45-6", "-", "2"], ["2", "乙", "123-45-7", "-", "3"])
    table = _table_payload({"table_html": html}, amendments={"123-45-6": "第1号修改单"})
    assert "第1号修改单" in str(table["rows"][2])
    assert "修改单" not in str(table["rows"][3])
    assert table["row_amendments"][0]["row_key"] == "123-45-6"
    assert "第1号修改单" in _table_markdown(table)


def test_source_breaks_require_matching_serial_name_and_content():
    rows = parse_html_table(_html(["4", "组合甲类乙类", "123-45-6", "--", "0.051"]))
    evidence = ["4", "组合\n甲类\n乙类", "123-45-6", "—\n—", "0.05\n1"]
    verified = canonical_rows(restore_breaks(rows, [evidence]))
    assert verified[-1][-1].text == "0.05\n1"
    assert verified[-1][1].text == "组合\n甲类\n乙类"
    for bad in [[evidence, evidence], [["5", *evidence[1:]]], [[*evidence[:-1], "0.05\n2"]]]:
        assert "待核" in canonical_rows(restore_breaks(rows, bad))[-1][-1].text


def test_inline_unit_repair_uses_two_anchors():
    source = "启动计时之后每周不超过≤40 h的，计算平均值。"
    broken = source.replace("40 h", "40~l h")
    assert verify_inline_units(broken, source) == source
    assert verify_inline_units(broken, source.replace("40", "41")) == broken
    assert verify_inline_units(broken, source + source) == broken


def test_more_than_two_pages_keep_one_table_and_repeat_headers_in_children():
    pages = {}
    for page in (1, 2, 3, 4):
        title = "表1（续）" if page < 4 else "表2（续）"
        content = [
            {"type": "table_caption", "content": title},
            {"type": "table_body", "content": _html([str(page), "甲", "123-45-6", "-", "2"])},
        ]
        segment = _table_segment({"content": content}, page, 1, "test")
        pages[page] = ParsedPage(segment.text, [segment], False)
    _merge_cross_page_tables(pages)
    first = pages[1].segments[0]
    assert first.end_page == 3 and first.total_rows == 5 and pages[4].segments
    chunks = split_pages(
        [ChunkInput(1, first.text, "text_layer")],
        20,
        90,
        0,
        mode="parent_child",
        child_target=15,
        page_segments={1: [first]},
    )
    assert len(chunks) == 4
    assert all("PC-TWA" in c["text"] for c in chunks)
    assert chunks[-1]["page_offsets"]["row_end"] == 4


def test_visible_context_applies_to_both_interfaces_without_counting_hidden_parent():
    parent = "4.1 前一条。\n4.2 作业要求。测试锚点为42 h。\n4.3 下一条。"
    context = clause_context("作业要求。", parent)
    assert context == "4.2 作业要求。测试锚点为42 h。"
    item = golden(key="测试锚点", expect=[{"field": "时间", "value": "42", "unit": "h"}])
    hit = api_item(text="作业要求。", parent_text=parent)
    assert evaluate(results_from_api(api_data(hit)), item)["found_rank"] is None
    hit["clause_context"] = context
    assert evaluate(results_from_api(api_data(hit)), item)["found_rank"] == 1
    mcp = {"document": hit["document_name"], "text": hit["text"], "clause_context": context}
    assert evaluate(results_from_mcp(mcp_payload(mcp)), item)["found_rank"] == 1


def test_late_hit_and_context_are_bounded():
    text = "应记录检测条件。"
    parent = "前文。" * 600 + text + "后文。" * 300
    excerpt = clause_context(text, parent, 120)
    assert text in excerpt and len(excerpt) <= 120


@pytest.mark.parametrize("suffix", ["md", "txt", "docx"])
def test_section_boundaries_are_logical(tmp_path, suffix):
    path = tmp_path / f"doc.{suffix}"
    if suffix == "docx":
        doc = Word()
        doc.add_heading("甲", level=1)
        doc.add_paragraph("第一段正文")
        doc.add_heading("乙", level=2)
        doc.add_paragraph("第二段正文")
        doc.save(path)
    else:
        h1, h2 = ("# 甲", "## 乙") if suffix == "md" else ("第一章 甲", "第二章 乙")
        path.write_text(f"{h1}\n第一段正文\n{h2}\n第二段正文", encoding="utf8")
    pages = load_pages(path)
    assert len(pages) == 2 and "第一段正文" in pages[0] and "第二段正文" in pages[1]


def test_long_markdown_table_is_not_sliced_at_3000(tmp_path):
    path = tmp_path / "sample.md"
    path.write_text(
        "# 标题\n正文\n\n| 名称 | 值 |\n|---|---|\n" + "| 测试 | 123 |\n" * 430, encoding="utf8"
    )
    pages = load_pages(path)
    assert len(pages) == 2 and pages[1].count("123") == 430


def test_timeout_kills_our_subprocess(tmp_path):
    process = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(15)"])
    with pytest.raises(TimeoutError, match="MinerU"):
        _wait_parser(process, tmp_path / "test.log", 0.1, lambda p: None)
    assert process.poll() is not None


def test_lifecycle_payload_scoped_and_waited():
    requests = []
    fake = SimpleNamespace(set_payload=lambda *a, **kw: requests.append((a, kw)))
    doc_id = uuid.uuid4()
    QdrantIndexer(fake).set_document_lifecycle(doc_id, {"lifecycle_status": "abolished"})
    args, kwargs = requests[0]
    assert args[2].must[0].match.value == str(doc_id)
    assert args[1]["lifecycle_status"] == "abolished" and kwargs["wait"]


def test_gpu_batch_size_accounts_for_padding(tmp_path):
    model = Embedder("test", "main", tmp_path, "query", batch_size=64)
    seen = []
    model.device = "cuda"
    model._model = SimpleNamespace(encode=lambda texts, **kw: seen.append(kw["batch_size"]) or [])
    model.encode(["短句", "表" * 3000])
    assert seen == [1]


def test_displaced_unit_must_be_confirmed_in_same_pdf_column():
    rows = parse_html_table(_html(["1", "测试", "1", "-", "3"]).replace("OELs", "OELs3mg/m"))
    header = ["序号", "名称", "CAS号", "OELs\nmg/m\n3", ""]
    assert "mg/m³" in restore_header_units(rows, [header])[0][3].text
    assert restore_header_units(rows, [header[:3] + ["其他", "OELsmg/m3"]]) == rows


def test_identifier_boost_requires_matching_number_and_edition():
    assert standard_matches("查询GBZ188", "GBZ 188—2025")
    assert standard_matches("GBZ 188-2025体检", "GBZ 188—2025")
    assert not standard_matches("GBZ 188-2014", "GBZ 188—2025")
    assert not standard_matches("GBZ 18", "GBZ 188—2025")


@pytest.mark.parametrize(
    ("text", "match"),
    [("气温35 ℃", True), ("35 °C以上", True), ("135℃", False), ("350", False), ("0.35℃", False)],
)
def test_number_with_unit_has_boundaries(text, match):
    from occupational_health.services.retrieval.keyword import numeric_unit_match

    assert numeric_unit_match("35℃", text) is match
    assert numeric_unit_match("温度35℃以上", text) is None


def test_unsourced_quote_warning_requires_both_cas_and_limit_field():
    from occupational_health.services.retrieval.table_evidence import flag_unversioned_limits

    amendment = dict(
        kind="table",
        document_role="amendment",
        lifecycle_status="current",
        document_name="第1号修改单",
        text="| CAS | PC-TWA |\n| 123-45-6 | 4 |",
    )
    quote = dict(kind="chunk", document_role="main", text="标题\n\nCAS 123-45-6 PC-TWA 7")
    items = [
        amendment,
        quote,
        dict(quote, standard_no="XX2020"),
        dict(quote, text="CAS 123-45-7 PC-TWA 7"),
        dict(quote, text="CAS 123-45-6 MAC 7"),
    ]
    quote["clause_context"] = "概述。标题\n\nCAS 123-45-6 PC-TWA 7。其他条款。"
    items.append(dict(quote, text="CAS 123-45-6。另一物质 PC-TWA 7"))
    flag_unversioned_limits(items)
    assert items[1]["text"].startswith("标题\n\n【待核")
    assert "第1号修改单" in items[1]["text"]
    assert items[1]["text"] in items[1]["clause_context"]
    assert all("待核" not in item["text"] for item in items[2:])


def test_false_cas_match_and_filtered_documents_never_reappear(monkeypatch):
    import occupational_health.services.retrieval.service as retrieval

    doc_id, first, second = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    stub = SimpleNamespace(retrieve=lambda *a, **kw: [(str(first), 1.0), (str(second), 0.5)])
    service = retrieval.RetrievalService(Settings(_env_file=None), keyword=stub)
    data = dict(document_id=doc_id, block_type="text", page_start=1, page_end=1, version_number=1)
    visible = {
        first: dict(data, text="5.27.4 条件"),
        second: dict(data, text="CAS 532-27-4 甲"),
    }
    monkeypatch.setattr(retrieval, "visible_chunks", lambda ids: visible)
    context = {doc_id: dict(name="测试文档", lifecycle_status="current")}
    monkeypatch.setattr(service, "_contexts", lambda ids: context)
    result = service.search(None, "532-27-4", "keyword", 5, {}, False)
    assert [item["chunk_id"] for item in result["items"]] == [str(second)]
    context[doc_id]["lifecycle_status"] = "abolished"
    assert not service.search(None, "532-27-4", "keyword", 5, {}, False)["items"]


def test_shared_row_selection_keeps_label_and_both_headers():
    html = _html(["1", "甲", "123-45-6", "-", "2"], ["2", "乙", "123-45-7", "-", "3"])
    payload = _table_payload({"table_html": html}, query="乙的MAC")
    assert payload["matched_row_indices"] == [3]
    _, meta = _table_window_markdown(payload, "乙的MAC")
    assert meta["matched_rows"] == [3]


def test_formula_includes_detached_label_and_definitions_but_not_another_equation():
    segments = [
        TableSegment("text", "按式（B.5）计算浓度。"),
        TableSegment("formula", "X = m / V"),
        TableSegment("text", "…………\n\n(B.5)\n\n式中："),
        TableSegment("formula", "m——样品质量；"),
        TableSegment("text", "V 采样体积。"),
        TableSegment("formula", "Y = 4X"),
        TableSegment("text", "下一条规定。"),
    ]
    rows = split_pages(
        [ChunkInput(1, "doc", "pdf")],
        500,
        700,
        0,
        mode="parent_child",
        page_segments={1: segments},
    )
    row = next(r for r in rows if r["chunk_role"] == "child" and "X = m" in r["text"])
    for token in ["按式", "(B.5)", "式中", "样品质量", "采样体积"]:
        assert token in row["text"]
    assert "4X" not in row["text"]
    assert "下一条" not in row["text"]


@pytest.mark.parametrize(("role", "term"), [("amendment", "修改单"), ("corrigendum", "勘误")])
def test_explicit_correction_request_prioritizes_its_document_role(monkeypatch, role, term):
    import occupational_health.services.retrieval.service as retrieval

    original, correction, first, second = [uuid.uuid4() for _ in range(4)]
    stub = SimpleNamespace(retrieve=lambda *a, **kw: [(str(first), 1.0), (str(second), 0.5)])
    service = retrieval.RetrievalService(Settings(_env_file=None), keyword=stub)
    data = dict(block_type="text", page_start=1, page_end=1, version_number=1)
    visible = {
        first: dict(data, document_id=original, text="检测方法"),
        second: dict(data, document_id=correction, text="检测方法"),
    }
    monkeypatch.setattr(retrieval, "visible_chunks", lambda ids: visible)
    context = {original: dict(document_role="main"), correction: dict(document_role=role)}
    monkeypatch.setattr(service, "_contexts", lambda ids: context)
    result = service.search(None, f"检测方法 {term}", "keyword", 2, {}, False)
    assert result["items"][0]["document_id"] == str(correction)


def test_shared_single_limit_requires_source_for_every_numeric_cell():
    cells = ["5", "混合物", "123-45-6987-65-4", "-", "12"]
    rows = parse_html_table(_html(cells))
    original = ["5", "混合物", "123-45-6 \n987-65-4", "―", "12"]
    assert "待核" in canonical_rows(rows)[-1][-1].text
    verified = canonical_rows(restore_breaks(rows, [original]))[-1]
    assert verified[-1].text == "12"
    assert verified[2].text.splitlines() == ["123-45-6;", "987-65-4"]
    for bad in [
        cells,
        [*original[:-1], "1\n2"],
        [*original[:-1], "11"],
        [*original[:-2], "1", "12"],
    ]:
        assert "待核" in canonical_rows(restore_breaks(rows, [bad]))[-1][-1].text


@pytest.mark.parametrize("outcome", ["temporary", "persistent", "invalid"])
def test_upsert_retries_only_transient_transport_errors(monkeypatch, outcome):
    import httpx
    from qdrant_client.http.exceptions import ResponseHandlingException

    from occupational_health.services.indexing import qdrant

    calls = []
    sleeps = []
    monkeypatch.setattr(qdrant, "ensure_collection", lambda client: None)
    monkeypatch.setattr(qdrant.time, "sleep", sleeps.append)

    def send(collection, points, wait):
        assert wait
        calls.append(points[0].id)
        if outcome == "invalid":
            raise ResponseHandlingException(ValueError("invalid server response"))
        if outcome == "persistent" or len(calls) == 1:
            raise ResponseHandlingException(httpx.ConnectTimeout("temporary timeout"))

    indexer = QdrantIndexer(SimpleNamespace(upsert=send))
    points = [{"id": 12, "vector": [1.0]}]
    if outcome == "temporary":
        indexer.upsert(points)
        assert calls == [12, 12] and sleeps == [0.25]
    else:
        with pytest.raises(ResponseHandlingException):
            indexer.upsert(points)
        assert calls == ([12] if outcome == "invalid" else [12, 12, 12])
        assert sleeps == ([] if outcome == "invalid" else [0.25, 0.5])


def test_worker_releases_index_connection_on_failure(monkeypatch, tmp_path):
    from occupational_health.workers import pipeline

    closed = []
    client = SimpleNamespace(close=lambda: closed.append(True))
    monkeypatch.setattr(pipeline, "_indexer", lambda settings: SimpleNamespace(client=client))

    def fail(*args):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(pipeline, "_process", fail)
    source = tmp_path / "doc.md"
    source.write_text("# Example", encoding="utf-8")
    with pytest.raises(RuntimeError, match="interrupted"):
        pipeline.process_document(uuid.uuid4(), source, None)
    assert closed == [True]
