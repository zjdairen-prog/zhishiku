"""rag_eval.matching：证据单元拆分与逐题判定（HTTP 与 MCP 的真实返回形状）。"""

from __future__ import annotations

from rag_eval_samples import (
    api_data,
    api_item,
    dust_table,
    gbz21_table,
    golden,
    mcp_payload,
    mcp_result_from_api,
)

from rag_eval.matching import (
    doc_name_matches,
    evaluate,
    key_in_cells,
    key_in_sentence,
    resolve_columns,
    results_from_api,
    results_from_mcp,
    split_subrows,
    table_units_from_cells,
    table_units_from_markdown,
)

BENZENE_OLD = dict(
    expect=[
        {"field": "PC-TWA", "value": "6", "unit": "mg/m³"},
        {"field": "PC-STEL", "value": "10", "unit": "mg/m³"},
    ]
)
BENZENE_NEW = dict(
    category="amendment",
    expected_docs=["GBZ2.1修改单（第1号）.pdf", "GBZ2.1规范.pdf"],
    expect=[
        {"field": "PC-TWA", "value": "3", "unit": "mg/m³"},
        {"field": "PC-STEL", "value": "6", "unit": "mg/m³"},
    ],
    forbidden=[{"field": "PC-TWA", "value": "6", "reason": "已被第1号修改单改为 3"}],
)
LEAD = dict(
    id="g1-lead",
    category="tiered_limit",
    key="铅",
    expect=[
        {"field": "PC-TWA/铅尘", "value": "0.05", "unit": "mg/m³"},
        {"field": "PC-TWA/铅烟", "value": "0.03", "unit": "mg/m³"},
    ],
    forbidden=[{"field": "PC-TWA", "value": "0.050.03", "reason": "粘连"}],
)


def amendment_table() -> dict:
    from rag_eval_samples import cell, table_payload

    header = [
        cell("序号", 2),
        cell("中文名", 2),
        cell("英文名", 2),
        cell("化学文摘号CAS号", 2),
        cell("OELs mg/m3", 1, 3),
        cell("临界不良健康效应", 2),
        cell("备注", 2),
    ]
    row = ["12", "苯", "Benzene", "71-43-2", "—", "3", "6", "神经系统损害；血液毒性", "皮，G1"]
    return table_payload(
        [header, [cell("MAC"), cell("PC-TWA"), cell("PC-STEL")], [cell(text) for text in row]],
        "一、第4.1条 表1 序号12 的内容修改为",
    )


# ---------------------------------------------------------------------------
# 表格结构
# ---------------------------------------------------------------------------


def test_multi_level_header_becomes_column_paths() -> None:
    units = table_units_from_cells(gbz21_table(lead=None)["rows"], "表1")
    assert units[0].header_ok
    assert units[0].paths[4:7] == ["OELs mg/m³/MAC", "OELs mg/m³/PC-TWA", "OELs mg/m³/PC-STEL"]
    assert [unit.cells[1] for unit in units[:5]] == ["安妥", "氨", "苯胺", "苯", "甲苯"]


def test_field_path_resolution_prefers_columns_then_sub_item() -> None:
    paths = ["序号", "中文名", "PC-TWA mg/m3/总尘", "PC-TWA mg/m3/呼尘"]
    assert resolve_columns(paths, "PC-TWA/总尘") == ([2], None)
    assert resolve_columns(paths, "PC-TWA/呼尘/10%≤游离SiO2含量≤50%") == (
        [3],
        "10%≤游离SiO2含量≤50%",
    )
    assert resolve_columns(["中文名", "OELs/PC-TWA"], "PC-TWA/铅尘") == ([1], "铅尘")
    assert resolve_columns(["中文名", "OELs", "OELs"], "PC-TWA") == ([], None)
    assert resolve_columns(["", ""], "PC-TWA/铅尘") == (None, "铅尘")


def test_subrows_bottom_aligned() -> None:
    rows = split_subrows(["224", "铅及其无机化合物（按Pb计）\n铅尘\n铅烟", "-", "0.05\n0.03"])
    assert rows == [
        ["224", "铅及其无机化合物（按Pb计）", "-", ""],
        ["224", "铅尘", "-", "0.05"],
        ["224", "铅烟", "-", "0.03"],
    ]


def test_short_chinese_keys_need_word_boundaries() -> None:
    assert key_in_cells("苯", ["12", "苯", "Benzene"])
    assert not key_in_cells("苯", ["11", "苯胺", "Aniline"])
    assert not key_in_cells("苯", ["13", "甲苯", "Toluene"])
    assert key_in_cells("铅", ["铅及其无机化合物（按Pb计）"])
    assert not key_in_cells("铅", ["四乙基铅（按Pb计）"])
    assert key_in_cells("矽尘", ["矽尘10 %≤游离SiO2含量≤50 %"])
    assert key_in_cells("71-43-2", ["71-43-2"]) and not key_in_cells("1-43-2", ["71-43-2"])
    assert key_in_cells("苯|71-43-2", ["x", "71-43-2"])
    assert key_in_sentence("苯", "苯的PC-TWA为3 mg/m³")
    assert not key_in_sentence("苯", "二甲苯的PC-TWA为50 mg/m³")
    assert key_in_sentence("噪声", "每天工作8 h，稳态噪声限值为85 dB(A)")


# ---------------------------------------------------------------------------
# HTTP 接口
# ---------------------------------------------------------------------------


def test_http_table_found_with_column_binding() -> None:
    results = results_from_api(api_data(api_item(table=gbz21_table())))
    outcome = evaluate(results, golden(**BENZENE_OLD))
    assert outcome["found_rank"] == 1
    assert outcome["doc_rank"] == 1
    assert outcome["diagnosis"] == "命中"
    assert "PC-TWA" in " ".join(outcome["evidence"]["columns"])


def test_http_swapped_columns_are_not_found() -> None:
    swapped = golden(
        expect=[
            {"field": "PC-TWA", "value": "10", "unit": "mg/m³"},
            {"field": "PC-STEL", "value": "6", "unit": "mg/m³"},
        ]
    )
    outcome = evaluate(results_from_api(api_data(api_item(table=gbz21_table()))), swapped)
    assert outcome["found_rank"] is None
    assert outcome["loose_rank"] == 1  # 值都在同一行，只是列不对
    assert "列名" in outcome["diagnosis"]


def test_aniline_row_does_not_answer_benzene() -> None:
    # 苯胺 PC-TWA 也是 3：若“苯”能匹配到“苯胺”就会误判为找到修改后的苯限值。
    only_three = golden(expect=[{"field": "PC-TWA", "value": "3", "unit": "mg/m³"}])
    outcome = evaluate(results_from_api(api_data(api_item(table=gbz21_table()))), only_three)
    assert outcome["found_rank"] is None


def test_tiered_substance_lines_in_one_cell() -> None:
    outcome = evaluate(results_from_api(api_data(api_item(table=gbz21_table()))), golden(**LEAD))
    assert outcome["found_rank"] == 1
    assert outcome["forbidden_hit"] is False


def test_tiered_substance_glued_is_wrong_and_misleading() -> None:
    results = results_from_api(api_data(api_item(table=gbz21_table(lead="glued"))))
    outcome = evaluate(results, golden(**LEAD))
    assert outcome["found_rank"] is None
    assert outcome["forbidden_hit"] is True
    assert outcome["forbidden_hits"][0]["value"] == "0.050.03"


def test_dust_three_part_field_path() -> None:
    item = golden(
        id="g1-silica",
        category="dust_limit",
        key="矽尘",
        expect=[
            {"field": "PC-TWA/总尘/10%≤游离SiO2含量≤50%", "value": "1", "unit": "mg/m³"},
            {"field": "PC-TWA/呼尘/10%≤游离SiO2含量≤50%", "value": "0.7", "unit": "mg/m³"},
        ],
    )
    results = results_from_api(api_data(api_item(table=dust_table())))
    assert evaluate(results, item)["found_rank"] == 1
    wrong_band = golden(
        id="g1-silica-wrong",
        key="矽尘",
        expect=[{"field": "PC-TWA/总尘/10%≤游离SiO2含量≤50%", "value": "0.7", "unit": "mg/m³"}],
    )
    assert evaluate(results, wrong_band)["found_rank"] is None


def test_continuation_table_without_header_one_field_whole_row_two_fields_no_header() -> None:
    from rag_eval_samples import cell

    rows = [[cell(text) for text in ("12", "苯", "Benzene", "71-43-2", "-", "6", "10")]]
    units = table_units_from_cells(rows)
    assert units and not units[0].header_ok
    results = results_from_api(
        api_data(api_item(table={"caption": None, "rows": rows, "row_range": [1, 1]}))
    )
    # 只有 1 个 field：整行判
    one = golden(expect=[{"field": "PC-TWA", "value": "6", "unit": "mg/m³"}])
    assert evaluate(results, one)["found_rank"] == 1
    # 2 个 field：续表丢了表头，分不清哪个是 PC-TWA 哪个是 PC-STEL → 无法定位列
    outcome = evaluate(results, golden(**BENZENE_OLD))
    assert outcome["found_rank"] is None
    assert outcome["reason"] == "no_header" and outcome["no_header"] is True
    assert "表头" in outcome["diagnosis"]


def test_document_level_notice_no_longer_exempts_forbidden() -> None:
    plain = api_item(table=gbz21_table(lead=None))
    annotated = api_item(
        table=gbz21_table(lead=None),
        amendment_notice="存在关联amends文件：GBZ2.1修改单（第1号）.pdf",
        related_documents=[{"document_id": "x", "title": "修改单", "relation_type": "amends"}],
    )
    replaced = api_item(table=gbz21_table(lead=None), lifecycle_status="replaced")
    named = api_item("GBZ2.1规范（含修改单）.pdf", table=gbz21_table(lead=None))
    item = golden(**BENZENE_NEW)
    outcome = evaluate(results_from_api(api_data(plain)), item)
    assert outcome["forbidden_hit"] is True and outcome["forbidden_hit_doc_notice"] is False
    for doc_level in (annotated, replaced, named):
        outcome = evaluate(results_from_api(api_data(doc_level)), item)
        # 文档级提示不再整份豁免：照样算误导，另记 forbidden_hit_doc_notice
        assert outcome["forbidden_hit"] is True
        assert outcome["forbidden_hit_doc_notice"] is True
        hit = outcome["forbidden_hits"][0]
        assert hit["annotated"] is False and hit["doc_notice"]


def test_row_level_annotation_exempts_forbidden() -> None:
    from rag_eval_samples import cell, table_payload

    header = [
        cell("序号", 2),
        cell("中文名", 2),
        cell("英文名", 2),
        cell("化学文摘号CAS号", 2),
        cell("OELs mg/m³", 1, 3),
        cell("备注", 2),
    ]
    marked = ["12", "苯", "Benzene", "71-43-2", "-", "6", "10", "已修订，以第1号修改单为准"]
    table = table_payload(
        [header, [cell("MAC"), cell("PC-TWA"), cell("PC-STEL")], [cell(t) for t in marked]],
        "表1",
    )
    item = golden(**BENZENE_NEW)
    outcome = evaluate(results_from_api(api_data(api_item(table=table))), item)
    assert outcome["forbidden_hits"] and outcome["forbidden_hits"][0]["annotation"] == "row_text"
    assert outcome["forbidden_hit"] is False
    # 将来接口提供 row_amendments（含该行的键）也算行级标注
    flagged = api_item(table=gbz21_table(lead=None), row_amendments=[{"row_key": "12"}])
    outcome = evaluate(results_from_api(api_data(flagged)), item)
    assert outcome["forbidden_hit"] is False
    assert outcome["forbidden_hits"][0]["annotation"] == "row_amendments"
    # 只标了别的行不算
    other = api_item(table=gbz21_table(lead=None), row_amendments=["13"])
    assert evaluate(results_from_api(api_data(other)), item)["forbidden_hit"] is True


def test_amendment_answer_found_in_amendment_document() -> None:
    results = results_from_api(
        api_data(
            api_item(table=gbz21_table(lead=None)),
            api_item("GBZ2.1修改单（第1号）.pdf", table=amendment_table(), document_id="doc-am1"),
        )
    )
    outcome = evaluate(results, golden(**BENZENE_NEW))
    assert outcome["found_rank"] == 2
    assert outcome["doc_rank"] == 1
    # 修改单那条结果里 PC-STEL 恰好也是 6，但列不同，不能算成误导值“PC-TWA 6”
    assert [hit["rank"] for hit in outcome["forbidden_hits"]] == [1]


def test_prose_sentence_and_parent_text() -> None:
    item = golden(
        id="g1-noise",
        category="clause_value",
        key="噪声",
        expected_docs=["GBZ 2.2.pdf"],
        reference_contexts=["稳态噪声限值为85 dB(A)"],
        expect=[{"field": "限值", "value": "85", "unit": "dB(A)"}],
    )
    sentence = api_item(
        "GBZ 2.2.pdf",
        text="每周工作5 d，每天工作8 h，稳态噪声限值为85 dB(A)，"
        "非稳态噪声等效声级的限值为85 dB(A)。",
    )
    assert evaluate(results_from_api(api_data(sentence)), item)["found_rank"] == 1
    via_parent = api_item(
        "GBZ 2.2.pdf",
        text="见表9。",
        parent_text="噪声职业接触限值：稳态噪声限值为85 dB(A)。",
    )
    outcome = evaluate(results_from_api(api_data(via_parent)), item)
    # 网页默认只显示 text：只在 parent_text 里的不算 found，另记 found_with_parent
    assert outcome["found_rank"] is None
    assert outcome["found_with_parent_rank"] == 1
    assert outcome["reason"] == "parent_only"
    wrong_unit = api_item("GBZ 2.2.pdf", text="稳态噪声限值为85 mg/m³。")
    assert evaluate(results_from_api(api_data(wrong_unit)), item)["found_rank"] is None


# ---------------------------------------------------------------------------
# MCP（table_markdown 由服务端真实函数生成）
# ---------------------------------------------------------------------------


def test_mcp_brief_window_header_rows() -> None:
    # 用服务端真实的窗口函数：不同版本的服务端行为不同，两种都要判对。
    http = api_item(table=gbz21_table(lead=None))
    result = mcp_result_from_api(http, query="苯的PC-TWA是多少", detail="brief")
    assert "| 表头 |" in result["table_markdown"]
    outcome = evaluate(results_from_mcp(mcp_payload(result)), golden(**BENZENE_OLD))
    if "| MAC | PC-TWA |" in result["table_markdown"]:
        # 窗口里带了第二层表头（修复后的服务端）：判分把它并进表头，能按列找到
        assert outcome["found_rank"] == 1
    else:
        # 89fa60a 的 brief 窗口只有第一层表头：只能“不看列名”找到，并报列名缺失
        assert outcome["found_rank"] is None
        assert outcome["loose_rank"] == 1
        assert "列名" in outcome["diagnosis"]


def test_mcp_window_missing_second_header_is_diagnosed() -> None:
    # 与服务端版本无关：删掉窗口里第二层表头那一行，模拟只给第一层表头的输出
    http = api_item(table=gbz21_table(lead=None))
    result = mcp_result_from_api(http, query="苯的PC-TWA是多少", detail="brief")
    lines = result["table_markdown"].split("\n")
    result["table_markdown"] = "\n".join(line for line in lines if "| MAC | PC-TWA |" not in line)
    outcome = evaluate(results_from_mcp(mcp_payload(result)), golden(**BENZENE_OLD))
    assert outcome["found_rank"] is None
    assert outcome["loose_rank"] == 1
    assert "列名" in outcome["diagnosis"]


def test_mcp_full_table_keeps_second_header_row() -> None:
    http = api_item(table=gbz21_table(lead=None))
    result = mcp_result_from_api(http, query="苯", detail="full")
    units = table_units_from_markdown(result["table_markdown"], labeled=True)
    assert units[0].header_ok and "OELs mg/m³/PC-TWA" in units[0].paths
    assert units[0].label == "2"  # 第二层表头那一行（行号 1）被并进了表头
    assert evaluate(results_from_mcp(mcp_payload(result)), golden(**BENZENE_OLD))["found_rank"] == 1


def test_mcp_repairs_glued_lead_rows() -> None:
    # 服务端 expand_rows 对铅有写死的拆分；HTTP 原样返回粘连值。
    http = api_item(table=gbz21_table(lead="glued"))
    result = mcp_result_from_api(http, query="铅", detail="full")
    outcome = evaluate(results_from_mcp(mcp_payload(result)), golden(**LEAD))
    assert outcome["found_rank"] == 1
    assert outcome["forbidden_hit"] is False


def test_mcp_text_result_is_split_into_sentences() -> None:
    item = golden(
        id="g1-noise",
        key="噪声",
        expected_docs=["GBZ 2.2.pdf"],
        expect=[{"field": "限值", "value": "85", "unit": "dB(A)"}],
    )
    http = api_item("GBZ 2.2.pdf", text="其他内容。" * 200 + "稳态噪声限值为85 dB(A)。")
    result = mcp_result_from_api(http)
    assert result["text"].endswith("…（已截断）")
    assert evaluate(results_from_mcp(mcp_payload(result)), item)["found_rank"] is None
    short = mcp_result_from_api(api_item("GBZ 2.2.pdf", text="稳态噪声限值为85 dB(A)。"))
    assert evaluate(results_from_mcp(mcp_payload(short)), item)["found_rank"] == 1


# ---------------------------------------------------------------------------
# 公式、出处、反例
# ---------------------------------------------------------------------------

FORMULA = dict(
    id="g1-a4",
    category="formula",
    key=None,
    expect=[],
    formula={
        "number": "(A.4)",
        "must_tokens": ["≤1"],
        "variables": ["C1", "PC-TWA1"],
        "definitions": [
            "C1，C2……Cn——所测得的各化学物质的浓度",
            "PC-TWA1，PC-TWA2……PC-TWAn——各化学物质对应的容许浓度限值",
        ],
    },
)


def test_formula_complete_visible_vs_with_parent_text() -> None:
    item = golden(**FORMULA)
    definitions = (
        "式中：C₁，C₂……Cₙ——所测得的各化学物质的浓度；"
        "PC-TWA₁，PC-TWA₂……PC-TWAₙ——各化学物质对应的容许浓度限值。"
    )
    visible = api_item(text="I=C₁/PC-TWA₁+C₂/PC-TWA₂+……+Cₙ/PC-TWAₙ……≤1 ……（A.4）" + definitions)
    outcome = evaluate(results_from_api(api_data(visible)), item)
    assert outcome["formula_rank"] == 1
    assert outcome["formula_detail"]["definitions_found"] == 2
    # 式中说明只在 parent_text 里：网页默认不显示，公式完整只记在“含上下文”里
    split = api_item(
        text="I=C₁/PC-TWA₁+C₂/PC-TWA₂+……+Cₙ/PC-TWAₙ……≤1 ……（A.4）", parent_text=definitions
    )
    outcome = evaluate(results_from_api(api_data(split)), item)
    assert outcome["formula_rank"] is None
    assert outcome["formula_with_parent_rank"] == 1


def test_formula_missing_number_or_condition_fails() -> None:
    item = golden(**FORMULA)
    no_number = api_item(
        text="I=C₁/PC-TWA₁+C₂/PC-TWA₂+……≤1",
        parent_text="式中：C₁，C₂……Cₙ——所测得的各化学物质的浓度",
    )
    no_condition = api_item(text="I=C₁/PC-TWA₁+C₂/PC-TWA₂ （A.4）", parent_text=None)
    for result in (no_number, no_condition):
        outcome = evaluate(results_from_api(api_data(result)), item)
        assert outcome["formula_rank"] is None
    detail = evaluate(results_from_api(api_data(no_condition)), item)["formula_detail"]
    assert detail["number_ok"] and detail["tokens_missing"] == ["≤1"]
    assert not evaluate(results_from_api(api_data(api_item(text="见式（A.41）"))), item)[
        "formula_rank"
    ]


def test_document_name_loose_matching() -> None:
    assert doc_name_matches("GB2.1.pdf", "GB2.1（实为GBZ 2.1-2019第2号修改单）.pdf")
    assert doc_name_matches("GBZ2.1规范", "GBZ2.1规范.pdf")
    assert doc_name_matches(
        "WS/T 751-2015 用人单位职业病危害现状评价技术导则.pdf",
        "WS_T 751-2015 用人单位职业病危害现状评价技术导则（原编号AQ_T 4270-2015）.pdf",
    )
    assert not doc_name_matches("GBZ2.1规范.pdf", "GBZ2.1修改单（第1号）.pdf")
    assert not doc_name_matches("GBZ 2.2.pdf", "GBZ2.1规范.pdf")
    results = results_from_api(api_data(api_item("某文件.pdf", document_id="d-1", text="x")))
    assert evaluate(results, golden(), expected_ids={"d-1"})["doc_rank"] == 1


def test_provenance_metadata_expects_and_stats() -> None:
    item = golden(
        id="g1-prov",
        category="provenance",
        key=None,
        expect=[{"field": "标准号", "value": "GBZ 2.1—2019", "unit": None}],
    )
    with_no = api_item(text="x", standard_no="GBZ 2.1-2019", lifecycle_status="current")
    without = api_item(text="x")
    assert evaluate(results_from_api(api_data(without, with_no)), item)["found_rank"] == 2
    stats = evaluate(results_from_api(api_data(without, with_no)), item)["provenance"]
    assert stats["results"] == 2 and stats["with_standard_no"] == 1


def test_negative_question_only_records_statistics() -> None:
    item = golden(
        id="g1-neg",
        category="negative",
        query="GB 39800.1-2020 对焊工防护装备有什么要求",
        alt_queries=[],
        expected_docs=[],
        reference_contexts=[],
        answer="库中无此内容",
        key=None,
        expect=[],
    )
    echo = api_item("个体防护.pdf", text="依据 GB 39800.1—2020 配备", score=0.02)
    outcome = evaluate(results_from_api(api_data(echo, api_item(text="无关", score=0.01))), item)
    assert outcome["found_applicable"] is False
    assert outcome["negative"]["top_score"] == 0.02
    assert outcome["negative"]["standard_echoed"] is True
    assert outcome["negative"]["echo_ranks"] == [1]
