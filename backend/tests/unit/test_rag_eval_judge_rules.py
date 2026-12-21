"""rag_eval 判分规则（2026-12 修订）：比较符、范围、单位、无表头、子项边界与顺序、第二层表头、
切句、出处与 parent_text、误导值豁免、公式式号与记号、日期与标准号。

查漏报告（D:/Dev/tmp/kb-eval/gap-audit）里实测过的反例都在这里固定下来（P1–P18）。
"""

from __future__ import annotations

from dataclasses import replace

from rag_eval_samples import (
    api_data,
    api_item,
    cell,
    gbz21_table,
    golden,
    mcp_payload,
    mcp_result_from_api,
    table_payload,
)

from rag_eval.matching import (
    doc_name_matches,
    evaluate,
    find_rank,
    forbidden_check,
    formula_number_present,
    key_in_sentence,
    results_from_api,
    results_from_mcp,
    sentences,
    split_path,
    table_units_from_cells,
    table_units_from_markdown,
)
from rag_eval.numbers import (
    must_token_match,
    parse_value,
    tokenize,
    unit_in_text,
    unit_key,
    value_in_cell,
    value_in_sentence,
)


def kinds(text: str) -> list[tuple[str, str]]:
    return [(token.kind, token.raw) for token in tokenize(text)]


def mcp(*results: dict) -> list:
    return results_from_mcp(mcp_payload(*results))


def md_result(markdown: str, document: str = "GBZ2.1规范.pdf") -> dict:
    return {"document": document, "document_id": "d", "kind": "table", "table_markdown": markdown}


# ---------------------------------------------------------------------------
# 1) 比较符、范围、算式
# ---------------------------------------------------------------------------


def test_comparator_is_part_of_the_value() -> None:
    assert parse_value("≤70").op == "≤" and parse_value("≥ 85 dB").op == "≥"
    assert parse_value("＞25 dBHL").op == ">" and parse_value("≦8").op == "≤"
    sentence = "噪声作业岗位噪声暴露等效声级≥85 dB LAeq,8h，1年"
    assert not value_in_sentence(parse_value("85"), sentence, "dB")  # P1：不带比较符的期望严格
    assert value_in_sentence(parse_value("≥85"), sentence, "dB")
    assert value_in_sentence(parse_value("≥ 85"), sentence, "dB")
    assert not value_in_sentence(parse_value("≤85"), sentence, "dB")
    assert value_in_sentence(parse_value("＞25"), "纯音气导听阈＞25 dBHL的", "dBHL")


def test_comparator_cell_gbz1_table5() -> None:
    """P1：GBZ 1 表5 单元格写“≤70”，期望写 70 不算对，写 ≤70 才算。"""
    markdown = "\n".join(
        [
            "| 表头 | 地点名称 | 噪声声级dB(A) | 工效限值dB(A) |",
            "| --- | --- | --- | --- |",
            "| 1 | 主控室、精密加工室 | ≤70 | ≤55 |",
        ]
    )
    plain = golden(key="主控室", expect=[{"field": "噪声声级", "value": "70", "unit": "dB(A)"}])
    strict = golden(key="主控室", expect=[{"field": "噪声声级", "value": "≤70", "unit": "dB(A)"}])
    results = mcp(md_result(markdown))
    assert evaluate(results, plain)["found_rank"] is None
    assert evaluate(results, strict)["found_rank"] == 1


def test_ranges_are_tokens_and_compare_as_ranges() -> None:
    assert kinds("1.1m～1.3m")[0][0] == "range"
    assert value_in_sentence(
        parse_value("1.1～1.3"), "坐姿操作，测量点高度分别取1.1m～1.3m、0.8m～1m", "m"
    )
    assert value_in_sentence(parse_value("1.05～1.20"), "k——安全系数，取1.05～1.20。")
    assert not value_in_sentence(parse_value("1.05"), "k——安全系数，取1.05～1.20。")  # P2
    assert not value_in_sentence(parse_value("90"), "加标回收率应在90%～110%之间", "%")  # P3
    assert value_in_sentence(parse_value("90～110"), "加标回收率应在90%～110%之间", "%")
    assert value_in_sentence(parse_value("80～85"), "声级为80～85 dB时", "dB")
    assert value_in_sentence(parse_value("75～＜80"), "75～＜80")
    assert not value_in_sentence(parse_value("75～80"), "75～＜80")
    assert value_in_sentence(parse_value("1×10⁴～1×10¹³"), "比电阻在1×10⁴～1×10¹³ Ω·cm的", "Ω·cm")


def test_arithmetic_minus_is_not_a_range() -> None:
    text = "PNR84 = 34 − [(34 − 30)/8] ×（106.4 − 104.1 − 2）= 33.85 dB(A)"
    assert all(kind != "range" for kind, _ in kinds(text))
    assert value_in_sentence(parse_value("30"), text)
    assert value_in_sentence(parse_value("106.4"), "（Lp,C−Lp,A）=106.4−104.1=2.3 dB")
    assert kinds("1.2-1.5")[0][0] == "range"  # 横线两侧无空格：连写/范围


# ---------------------------------------------------------------------------
# 2) 单位：规范化后整体相等
# ---------------------------------------------------------------------------


def test_units_must_match_as_a_whole() -> None:
    assert not value_in_sentence(parse_value("3"), "排风口高度3mm", "m")
    assert value_in_sentence(parse_value("3"), "排风口高于屋顶3 m以上", "m")
    assert not value_in_sentence(parse_value("90"), "噪声90 dB", "d")
    assert value_in_sentence(parse_value("90"), "离岗前的90 d内", "d")
    assert not value_in_sentence(parse_value("85"), "限值为85 dB(A)", "dB")  # dB ≠ dB(A)
    assert value_in_sentence(parse_value("400"), "温度高于400° C时", "°C")
    assert value_in_sentence(parse_value("400"), "温度高于400 ℃时", "°C")
    assert unit_key("° C") == unit_key("℃") == unit_key("°C")
    assert unit_key("µg/m3") == unit_key("μg/m³") == unit_key("ug/m3")
    assert value_in_sentence(parse_value("50"), "含尘浓度高于50g/m³时", "g/m³")
    assert not value_in_sentence(parse_value("50"), "浓度为50mg/m³", "g/m³")
    assert not unit_in_text("g/m³", "OELs mg/m³")
    assert unit_in_text("m", "表A.2 警示标识牌的尺寸 单位为米")
    assert not unit_in_text("m", "单位为毫米")
    assert value_in_sentence(parse_value("30"), "结束之日起30个工作日内", "个工作日")
    assert not value_in_sentence(parse_value("30"), "结束之日起30个工作日内", "天")
    assert value_in_sentence(parse_value("500"), "生物限值 500 µg/g Cr", "µg/g Cr")


def test_cell_with_explicit_other_unit_is_rejected() -> None:
    """表头写 mg/m³，但这一格明确写了 f/mL：期望 mg/m³ 不能算对。"""
    rows = [
        [cell("序号"), cell("中文名"), cell("PC-TWA mg/m³")],
        [cell("29"), cell("人造矿物纤维绝热棉粉尘"), cell("1 f/mL")],
    ]
    results = results_from_api(api_data(api_item(table=table_payload(rows, "表2"))))
    fiber = golden(key="人造矿物纤维", expect=[{"field": "PC-TWA", "value": "1", "unit": "f/mL"}])
    mass = golden(key="人造矿物纤维", expect=[{"field": "PC-TWA", "value": "1", "unit": "mg/m³"}])
    assert evaluate(results, fiber)["found_rank"] == 1
    assert evaluate(results, mass)["found_rank"] is None


# ---------------------------------------------------------------------------
# 3) 无表头、分档子项顺序、子项边界
# ---------------------------------------------------------------------------


def test_headerless_swapped_columns_not_found() -> None:
    """P7：续表丢表头，总尘/呼尘的值对调了也会被整行判中——2 个 field 时判“无法定位列”。"""
    rows = [[cell("矽尘"), cell("10≤W≤50"), cell("0.7"), cell("1")]]
    item = golden(
        key="矽尘",
        expect=[
            {"field": "总尘/10≤W≤50", "value": "1", "unit": "mg/m³"},
            {"field": "呼尘/10≤W≤50", "value": "0.7", "unit": "mg/m³"},
        ],
    )
    results = results_from_api(api_data(api_item(table={"caption": None, "rows": rows})))
    outcome = evaluate(results, item)
    assert outcome["found_rank"] is None and outcome["reason"] == "no_header"
    header = [cell("粉尘种类"), cell("游离SiO2含量W/%"), cell("总尘 mg/m³"), cell("呼尘 mg/m³")]
    with_header = results_from_api(
        api_data(api_item(table={"caption": None, "rows": [header, *rows]}))
    )
    assert evaluate(with_header, item)["found_rank"] is None  # 有表头：对调就是错


def test_mcp_headerless_window_is_no_header() -> None:
    markdown = "\n".join(
        [
            "| 表头 | 12 | 苯 | Benzene | 71-43-2 | - | 6 | 10 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    units = table_units_from_markdown(markdown, labeled=True)
    assert units and not units[0].header_ok
    two = golden(
        expect=[
            {"field": "PC-TWA", "value": "6", "unit": "mg/m³"},
            {"field": "PC-STEL", "value": "10", "unit": "mg/m³"},
        ]
    )
    assert evaluate(mcp(md_result(markdown)), two)["reason"] == "no_header"


def _lead_rows(values: str) -> list[list[dict]]:
    return [
        [cell("序号"), cell("中文名"), cell("OELs mg/m³", 1, 2)],
        [cell(""), cell(""), cell("MAC"), cell("PC-TWA")],
        [cell("224"), cell("铅及其无机化合物 铅尘 铅烟"), cell("—"), cell(values)],
    ]


def test_tiered_values_in_one_cell_must_follow_name_order() -> None:
    """P8：“铅尘 铅烟”挤在一格、数值“0.03 0.05”也挤在一格：顺序对不上就是错。"""
    item = golden(
        key="铅",
        expect=[
            {"field": "PC-TWA/铅尘", "value": "0.05", "unit": "mg/m³"},
            {"field": "PC-TWA/铅烟", "value": "0.03", "unit": "mg/m³"},
        ],
    )
    swapped = results_from_api(api_data(api_item(table={"rows": _lead_rows("0.03 0.05")})))
    right = results_from_api(api_data(api_item(table={"rows": _lead_rows("0.05 0.03")})))
    assert evaluate(swapped, item)["found_rank"] is None
    assert evaluate(right, item)["found_rank"] == 1
    single = golden(key="铅烟", expect=[{"field": "PC-TWA/铅烟", "value": "0.03", "unit": "mg/m³"}])
    assert evaluate(right, single)["found_rank"] == 1
    assert evaluate(swapped, single)["found_rank"] is None


def test_sub_item_needs_word_boundary() -> None:
    """P9：子项名“氟化氢”不能命中“氟及其化合物（不含氟化氢）”那一行（误导值误报）。"""
    rows = [
        [cell("序号"), cell("中文名"), cell("OELs mg/m³", 1, 3)],
        [cell(""), cell(""), cell("MAC"), cell("PC-TWA"), cell("PC-STEL")],
        [cell("110"), cell("氟化氢（按F计）"), cell("2"), cell("—"), cell("—")],
        [cell("111"), cell("氟及其化合物（不含氟化氢）（按F计）"), cell("—"), cell("2"), cell("—")],
    ]
    item = golden(
        key="氟化氢",
        expect=[{"field": "MAC", "value": "2", "unit": "mg/m³"}],
        forbidden=[{"field": "PC-TWA/氟化氢", "value": "2", "reason": "不是氟化氢的值"}],
    )
    results = results_from_api(api_data(api_item(table={"rows": rows})))
    outcome = evaluate(results, item)
    assert outcome["found_rank"] == 1
    assert forbidden_check(results, item) == [] and outcome["forbidden_hit"] is False


def test_sub_item_parts_can_sit_in_different_cells() -> None:
    rows = [
        [cell("光谱范围"), cell("波长(nm)"), cell("照射时间(s)"), cell("辐照度(W/cm²)")],
        [cell("远红外线"), cell("1 400～1×10⁶"), cell("10⁻³～10"), cell("0.56t^0.25")],
        [cell("远红外线"), cell("1 400～1×10⁶"), cell(">10"), cell("0.1")],
    ]
    item = golden(
        key="远红外线", expect=[{"field": "辐照度/远红外线/>10", "value": "0.1", "unit": "W/cm²"}]
    )
    assert (
        evaluate(results_from_api(api_data(api_item(table={"rows": rows}))), item)["found_rank"]
        == 1
    )
    wrong = golden(
        key="远红外线", expect=[{"field": "辐照度/远红外线/>10", "value": "0.56", "unit": "W/cm²"}]
    )
    assert (
        evaluate(results_from_api(api_data(api_item(table={"rows": rows}))), wrong)["found_rank"]
        is None
    )


def test_field_split_respects_brackets() -> None:
    """P4：field 里括号中的“/”不是分段（“稳态噪声限值(5d/w，=8h/d)”）。"""
    assert split_path("稳态噪声限值(5d/w，=8h/d)") == ["稳态噪声限值(5d/w，=8h/d)"]
    assert split_path("PC-TWA/总尘/10%≤游离SiO2含量≤50%") == [
        "PC-TWA",
        "总尘",
        "10%≤游离SiO2含量≤50%",
    ]
    item = golden(
        key="噪声",
        expect=[{"field": "稳态噪声限值(5d/w，=8h/d)", "value": "85", "unit": "dB(A)"}],
    )
    results = results_from_api(
        api_data(api_item(text="每周工作5d，每天工作8h，稳态噪声限值为85dB(A)。"))
    )
    assert evaluate(results, item)["found_rank"] == 1


# ---------------------------------------------------------------------------
# 4) 第二层表头：罗马数字、百分数、档位
# ---------------------------------------------------------------------------

WBGT = "\n".join(
    [
        "表题：表8 工作场所不同体力劳动强度WBGT限值 ℃",
        "| 表头 | 接触时间率 | 体力劳动强度 | 体力劳动强度 | 体力劳动强度 | 体力劳动强度 |",
        "| --- | --- | --- | --- | --- | --- |",
        "| 1 | 接触时间率 | Ⅰ | Ⅱ | Ⅲ | Ⅳ |",
        "| 2 | 100% | 30 | 28 | 26 | 25 |",
        "| 3 | 75% | 31 | 29 | 28 | 26 |",
    ]
)


def test_roman_second_header_row_in_mcp() -> None:
    units = table_units_from_markdown(WBGT, labeled=True)
    assert units[0].paths[1:] == [
        "体力劳动强度/Ⅰ",
        "体力劳动强度/Ⅱ",
        "体力劳动强度/Ⅲ",
        "体力劳动强度/Ⅳ",
    ]
    assert units[0].cells[0] == "100%"
    right = golden(key="75%", expect=[{"field": "体力劳动强度/Ⅲ", "value": "28", "unit": "℃"}])
    wrong = golden(key="75%", expect=[{"field": "体力劳动强度/Ⅲ", "value": "29", "unit": "℃"}])
    results = mcp(md_result(WBGT, "GBZ2.1规范.pdf"))
    assert evaluate(results, right)["found_rank"] == 1
    assert evaluate(results, wrong)["found_rank"] is None


def test_percent_and_grade_header_rows_and_lost_rowspan() -> None:
    rows = [
        [cell("CTWA"), cell("监测频次", 1, 2)],
        [cell(""), cell("10%～50%"), cell("Ⅰ级")],
        [cell("粉尘"), cell("1次/年"), cell("1次/3年")],
    ]
    units = table_units_from_cells(rows)
    assert units[0].header_ok and units[0].paths == ["CTWA", "监测频次/10%~50%", "监测频次/Ⅰ级"]
    # 同一张表的 MCP 渲染：第二层表头那一行左边是空格（接口丢了 rowspan），也认作表头
    http = api_item(table=table_payload(rows, "表X"))
    markdown = mcp_result_from_api(http, detail="full")["table_markdown"]
    units = table_units_from_markdown(markdown, labeled=True)
    assert units[0].paths[1] == "监测频次/10%~50%"
    # 普通数值行不能当表头
    data = "\n".join(
        [
            "| 表头 | 名称 | 限值 | 限值 |",
            "| --- | --- | --- | --- |",
            "| 1 | 名称 | 30 | 28 |",
        ]
    )
    assert table_units_from_markdown(data, labeled=True)[0].cells == ["名称", "30", "28"]


# ---------------------------------------------------------------------------
# 5) 切句；拍平的表格行不按千位合并
# ---------------------------------------------------------------------------


def test_sentence_split_on_semicolon_newline_and_list_items() -> None:
    text = (
        "7.1.2.3 健康检查周期：a) 噪声作业岗位噪声暴露等效声级≥85 dB LAeq,8h，1年；"
        "b) 噪声作业岗位噪声暴露等效声级≥80 dB LAeq,8h，＜85dB LAeq,8h，2年。\n"
        "1) 白细胞计数低于3.5×10⁹/L 2) 血小板计数低于125×10⁹/L\n"
        "应包括下列材料：（1）第一项 （2）第二项"
    )
    parts = sentences(text)
    assert parts[0] == "7.1.2.3 健康检查周期:"
    assert parts[1].startswith("a) ") and parts[1].endswith("1年;")
    assert parts[2].startswith("b) ")
    assert parts[3].startswith("1) ") and parts[4].startswith("2) ")
    assert "(1)第一项" in parts and "(2)第二项" in parts
    # 式号、括号里的字母不是列项
    assert sentences("应按式(1)将采样体积换算成标准采样体积。") == [
        "应按式(1)将采样体积换算成标准采样体积。"
    ]
    assert len(sentences("工作日接触时间(t，h)为4 h")) == 1


def test_key_and_value_from_different_clauses_are_not_bound() -> None:
    text = "a) 噪声作业岗位，每年1次；b) 其他岗位，2年。"
    item = golden(key="噪声作业岗位", expect=[{"field": "周期", "value": "2", "unit": "年"}])
    assert evaluate(results_from_api(api_data(api_item(text=text))), item)["found_rank"] is None


def test_flattened_table_row_numbers_not_merged() -> None:
    """P16：“— 50 100 皮”是拍平的表格行，50 和 100 是两个格，不能读成 50100。"""
    assert [raw for _, raw in kinds("甲苯 Toluene 108-88-3 — 50 100 皮")] == [
        "108-88-3",
        "50",
        "100",
    ]
    assert [raw for _, raw in kinds("暴露浓度为2 150 mg/m³")] == ["2 150"]
    assert [raw for _, raw in kinds("1 000 1 000")] == ["1 000", "1 000"]
    flat = api_item(text="甲苯 Toluene 108-88-3 — 50 100 皮")
    item = golden(key="甲苯", expect=[{"field": None, "value": "100", "unit": None}])
    assert evaluate(results_from_api(api_data(flat)), item)["found_rank"] == 1


# ---------------------------------------------------------------------------
# 6) 出处、parent_text、found_any_doc
# ---------------------------------------------------------------------------


def test_found_requires_expected_document() -> None:
    item = golden(expect=[{"field": "PC-TWA", "value": "6", "unit": "mg/m³"}])
    other = api_item("某培训讲义.pdf", table=gbz21_table(lead=None), document_id="doc-x")
    outcome = evaluate(results_from_api(api_data(other)), item)
    assert outcome["found_rank"] is None and outcome["found_any_doc_rank"] == 1
    assert outcome["reason"] == "wrong_doc"
    both = results_from_api(api_data(other, api_item(table=gbz21_table(lead=None))))
    assert evaluate(both, item)["found_rank"] == 2
    # 没有 expected_docs 的题不参与 found
    no_docs = replace(item, expected_docs=())
    assert evaluate(results_from_api(api_data(other)), no_docs)["found_applicable"] is False


def test_http_parent_text_only_counts_as_found_with_parent() -> None:
    """probes3：值只在 parent_text 里（网页只显示命中句）。"""
    item = golden(
        key="仅制定有PC-TWA",
        expected_docs=["GBZ2.1规范.pdf"],
        expect=[{"field": "次数", "value": "4", "unit": "次"}],
    )
    result = api_item(
        text="且在任何情况下都不能超过PC-TWA值的5倍。",
        parent_text="6.3.3 劳动者接触仅制定有PC-TWA但尚未制定PC-STEL的化学有害因素时，"
        "瞬时超出PC-TWA值3倍的接触每次不得超过15 min，一个工作日期间不得超过4次。",
    )
    outcome = evaluate(results_from_api(api_data(result)), item)
    assert outcome["found_rank"] is None and outcome["found_with_parent_rank"] == 1
    assert outcome["reason"] == "parent_only"
    assert find_rank(results_from_api(api_data(result)), item)[0] == 1  # 底层判定（含上下文）


def test_derived_document_name_is_not_the_original() -> None:
    """P18：“煤矿安全规程（2022修订）解读.pdf”不是“煤矿安全规程.pdf”。"""
    assert not doc_name_matches("煤矿安全规程（2022修订）解读.pdf", "煤矿安全规程.pdf")
    assert doc_name_matches("GB2.1.pdf", "GB2.1（实为GBZ 2.1-2019第2号修改单）.pdf")
    assert not doc_name_matches("GBZ 2.1-2007.pdf", "GBZ2.1规范.pdf")


# ---------------------------------------------------------------------------
# 7) 误导值：只认行/句级标注；表头丢失不判
# ---------------------------------------------------------------------------


def test_sentence_level_annotation_and_caption_mention() -> None:
    item = golden(
        key="苯",
        expect=[{"field": "PC-TWA", "value": "3", "unit": "mg/m³"}],
        forbidden=[{"field": "PC-TWA", "value": "6", "reason": "旧值"}],
    )
    annotated = api_item(text="苯的PC-TWA原为6 mg/m³，已修订，以第1号修改单为准。")
    nearby = api_item(text="苯的PC-TWA为6 mg/m³。该值已被第1号修改单修改为3 mg/m³。")
    plain = api_item(text="苯的PC-TWA为6 mg/m³。")
    for result, expected in ((annotated, False), (nearby, False), (plain, True)):
        outcome = evaluate(results_from_api(api_data(result)), item)
        assert outcome["forbidden_hit"] is expected
    # P10：表题里笼统提到“修改单”（不是这一行）不算行级标注
    rows = [
        [cell("序号"), cell("中文名"), cell("OELs mg/m³", 1, 3)],
        [cell(""), cell(""), cell("MAC"), cell("PC-TWA"), cell("PC-STEL")],
        [cell("12"), cell("苯"), cell("—"), cell("6"), cell("10")],
    ]
    caption_only = api_item(table=table_payload(rows, "表1（含第2号修改单新增行）"))
    outcome = evaluate(results_from_api(api_data(caption_only)), item)
    assert outcome["forbidden_hit"] is True


def test_forbidden_not_judged_on_headerless_rows() -> None:
    rows = [[cell(text) for text in ("12", "苯", "Benzene", "71-43-2", "-", "6", "10")]]
    item = golden(
        expect=[{"field": "PC-TWA", "value": "3", "unit": "mg/m³"}],
        forbidden=[{"field": "PC-TWA", "value": "6", "reason": "旧值"}],
    )
    results = results_from_api(api_data(api_item(table={"caption": None, "rows": rows})))
    assert forbidden_check(results, item) == []


# ---------------------------------------------------------------------------
# 8) 公式：式号原样、单字母变量边界、上标丢失
# ---------------------------------------------------------------------------


def test_formula_number_must_keep_parentheses() -> None:
    """P11：去掉括号的“A.4”“1”不算式号。"""
    assert not formula_number_present("(A.4)", "A.4 当工作场所中存在两种以上化学有害因素时 I=C1/L1")
    assert not formula_number_present("(1)", "BMI = W/H2  检查周期每年1次")
    for text in ("……（A.4）", "按式(A.4)计算", "式（1）", "式(B.1)", "…… (1)"):
        number = (
            "(1)" if "1）" in text or "(1)" in text else ("(B.1)" if "B.1" in text else "(A.4)")
        )
        assert formula_number_present(number, text), text
    assert not formula_number_present("(A.4)", "见式（A.41）")


def test_must_tokens_single_letter_boundaries_and_superscripts() -> None:
    """P12：W 不能落在 kW 里；² 与 W/H2 规范化后对得上，但记为上标丢失。"""
    assert must_token_match("W", "功率 5 kW") is None
    assert must_token_match("W", "BMI = W/H²") == "ok"
    assert must_token_match("M", "PNRx = Mx − [(Mx − Lx)/8]") == "ok"
    assert must_token_match("M", "MAC 限值") is None
    assert must_token_match("c", "单位 cm") is None
    assert must_token_match("²", "BMI = W/H²") == "ok"
    assert must_token_match("²", "BMI = W/H^2") == "ok"
    assert must_token_match("²", "BMI = W/H2") == "sup_lost"


def test_superscript_lost_is_counted() -> None:
    """P13：6×107 仍判对，但单独统计“上标丢失”。"""
    item = golden(
        key="白僵蚕孢子",
        expect=[{"field": "MAC", "value": "6×10⁷", "unit": "孢子数/m³"}],
    )
    lost = api_item(text="白僵蚕孢子 MAC 6×107 孢子数/m³")
    kept = api_item(text="白僵蚕孢子 MAC 6×10⁷ 孢子数/m³")
    outcome = evaluate(results_from_api(api_data(lost)), item)
    assert outcome["found_rank"] == 1 and outcome["superscript_lost"] == 1
    assert evaluate(results_from_api(api_data(kept)), item)["superscript_lost"] == 0
    formula = golden(
        id="g1-bmi",
        category="formula",
        key=None,
        expect=[],
        formula={"number": "(1)", "must_tokens": ["W", "²"], "definitions": []},
    )
    outcome = evaluate(results_from_api(api_data(api_item(text="BMI = W/H2 ……（1）"))), formula)
    assert outcome["formula_rank"] == 1 and outcome["superscript_lost"] == 1


# ---------------------------------------------------------------------------
# 9) 日期、标准号
# ---------------------------------------------------------------------------


def test_dates_compare_across_writings() -> None:
    """P14。"""
    spec = parse_value("2025年5月1日")
    for text in (
        "该修改单自2025年5月1日起实施。",
        "该修改单自 2025 年 5 月 1 日起实施。",
        "实施日期：2025-05-01",
        "2025.05.01",
    ):
        assert value_in_sentence(spec, text), text
    assert not value_in_sentence(spec, "2025-05-02")
    assert value_in_sentence(parse_value("2019 - 08 - 27"), "2019-08-27发布")


def test_standard_numbers_as_keys_and_values() -> None:
    text = "GB 23466—2025 代替GB/T 23466—2009 听力防护装备的选择、使用和维护"
    for key in ("GB 23466", "GB23466", "GB 23466-2025", "GB/T 23466", "GB 23466—2009"):
        assert key_in_sentence(key, text), key
    assert not key_in_sentence("GB 23466-2019", text)
    assert key_in_sentence("AQ/T 4233", "编号由“AQ/T 4233—2013”调整为“WS/T 882—2013”")
    assert key_in_sentence("GBZ 2.1", "GBZ 2.1—2019 第1号修改单")
    assert not key_in_sentence("GBZ 2.1", "GBZ 2.2—2007")
    assert value_in_sentence(parse_value("GB 23466—2025"), text)
    assert value_in_sentence(parse_value("GB/T 23466—2009"), text)
    assert not value_in_sentence(parse_value("GB/T 23466—2025"), text)
    assert value_in_cell(parse_value("GBZ/T 196"), "GBZ/T 196—2025")


def test_field_does_not_match_negated_column_name() -> None:
    """自检的“换成同一行别的列的值”扰动查出来的：field“8h平均功率密度”不能对上“非8h平均功率密度”列。"""
    from rag_eval.matching import resolve_columns

    paths = ["类型", "8h平均功率密度(μW/cm²)", "非8h平均功率密度(μW/cm²)"]
    assert resolve_columns(paths, "8h平均功率密度") == ([1], None)
    assert resolve_columns(paths, "非8h平均功率密度") == ([2], None)
    rows = [[cell(path) for path in paths], [cell("连续微波"), cell("50"), cell("400")]]
    results = results_from_api(api_data(api_item(table={"rows": rows})))
    right = golden(
        key="连续微波", expect=[{"field": "8h平均功率密度", "value": "50", "unit": "μW/cm²"}]
    )
    wrong = golden(
        key="连续微波", expect=[{"field": "8h平均功率密度", "value": "400", "unit": "μW/cm²"}]
    )
    assert evaluate(results, right)["found_rank"] == 1
    assert evaluate(results, wrong)["found_rank"] is None
