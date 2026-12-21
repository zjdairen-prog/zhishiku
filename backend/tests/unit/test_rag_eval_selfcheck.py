"""rag_eval.selfcheck：用题目自己的参考原文造“完美检索结果”（HTTP 与 MCP 两种形状），
必须判对；把期望值换掉/从原文删掉后必须判错，否则标 insensitive。"""

from __future__ import annotations

import json

from rag_eval_samples import BACKEND, golden, work_dir

from rag_eval.references import mcp_table_markdown, parse_references, reference_texts, table_dict
from rag_eval.schema import load_golden
from rag_eval.selfcheck import (
    FAIL,
    INSENSITIVE,
    PASS,
    SKIP,
    check_item,
    delete_value,
    different_value,
    invalid_map,
    main,
    perfect_results,
)

SAMPLE = BACKEND / "rag_eval" / "examples" / "golden_sample.jsonl"

SILICA_REFS = [
    "第六百九十七条 作业场所空气中粉尘职业接触限值应当符合表26的要求。",
    "表26 作业场所空气中粉尘职业接触限值 | 粉尘种类 | 游离SiO₂含量W/% | "
    "时间加权平均容许浓度/(mg·m⁻³)/总尘 | 时间加权平均容许浓度/(mg·m⁻³)/呼尘",
    "粉尘种类/矽尘 | 游离SiO₂含量W/%/10≤W≤50 | 时间加权平均容许浓度/(mg·m⁻³)/总尘/1 | "
    "时间加权平均容许浓度/(mg·m⁻³)/呼尘/0.7",
    "粉尘种类/矽尘 | 游离SiO₂含量W/%/50＜W≤80 | 时间加权平均容许浓度/(mg·m⁻³)/总尘/0.7 | "
    "时间加权平均容许浓度/(mg·m⁻³)/呼尘/0.3",
]
SILICA = dict(
    id="g3-coal-silica",
    group="g3",
    category="dust_limit",
    key="矽尘",
    expected_docs=["煤矿安全规程.pdf"],
    reference_contexts=SILICA_REFS,
    expect=[
        {"field": "总尘/10≤W≤50", "value": "1", "unit": "mg/m³"},
        {"field": "呼尘/10≤W≤50", "value": "0.7", "unit": "mg/m³"},
    ],
)


def test_parse_path_style_table_with_header_line() -> None:
    parsed = parse_references(SILICA_REFS)
    assert parsed.prose == [SILICA_REFS[0]]
    table = parsed.tables[0]
    assert table.caption == "表26 作业场所空气中粉尘职业接触限值"
    assert table.paths[2] == "时间加权平均容许浓度/(mg·m⁻³)/总尘"
    assert table.rows == [["矽尘", "10≤W≤50", "1", "0.7"], ["矽尘", "50<W≤80", "0.7", "0.3"]]
    # HTTP：三层表头（共同前缀横向合并、较浅的列纵向合并）；MCP：和服务端一样的 markdown
    rows = table_dict(table)["rows"]
    assert rows[0][0] == {"text": "粉尘种类", "rowspan": 3, "colspan": 1}
    assert rows[0][2] == {"text": "时间加权平均容许浓度", "rowspan": 1, "colspan": 2}
    markdown = mcp_table_markdown(table_dict(table))
    assert markdown.splitlines()[0] == "表题：表26 作业场所空气中粉尘职业接触限值"
    assert markdown.splitlines()[1].startswith("| 表头 | 粉尘种类 |")


def test_parse_other_reference_styles() -> None:
    # 没有表头行时：多行取共同前缀，单行取到第一个像值的段为止；单位里的 “/” 不切
    parsed = parse_references(
        [
            "温度/℃/40 | 进入时间/min/25",
            "温度/℃/45 | 进入时间/min/20",
        ]
    )
    assert parsed.tables[0].paths == ["温度/℃", "进入时间/min"]
    single = parse_references(["接触时间率/75% | 体力劳动强度/Ⅲ/28 | 浓度/50g/m³时"])
    assert single.tables[0].paths == ["接触时间率", "体力劳动强度/Ⅲ", "浓度"]
    assert single.tables[0].rows == [["75%", "28", "50g/m³时"]]
    # 表头行 + 原样单元格；短句表题挂到下一张表上；GBZ 2.1“标签 值”
    plain = parse_references(["表1 限值 | 序号 | 中文名 | PC-TWA", "12 | 苯 | 6"])
    assert plain.tables[0].paths == ["序号", "中文名", "PC-TWA"]
    assert plain.tables[0].rows == [["12", "苯", "6"]]
    caption = parse_references(
        ["表A.2 警示标识牌的尺寸 单位为米", "型号/7 | 圆形标识的外直径/1.110"]
    )
    assert caption.tables[0].caption == "表A.2 警示标识牌的尺寸 单位为米" and not caption.prose
    g1 = parse_references(
        ["表1 序号12 | 苯 | Benzene | CAS号 71-43-2 | MAC ― | PC-TWA 6 | PC-STEL 10 | 备注 皮"]
    )
    assert g1.tables[0].paths[:5] == ["序号", "中文名", "英文名", "CAS号", "OELs mg/m³/MAC"]
    assert g1.tables[0].rows[0][:6] == ["12", "苯", "Benzene", "71-43-2", "-", "6"]
    # 长句不是表题
    note = parse_references(
        ["表2 表下注：凡游离SiO2等于或高于10%者，均按矽尘对待。", "表2 序号40 | 矽尘"]
    )
    assert note.prose and note.tables[0].caption == "表2"


def test_reference_projection_for_ragas() -> None:
    assert reference_texts(SILICA_REFS) == [
        SILICA_REFS[0],
        "矽尘 | 10≤W≤50 | 1 | 0.7",
        "矽尘 | 50<W≤80 | 0.7 | 0.3",
    ]


def test_perfect_results_found_in_both_shapes_and_perturbations_fail() -> None:
    item = golden(**SILICA)
    perfect = perfect_results(item)
    assert [result.kind for result in perfect["http"]] == ["chunk", "table"]
    assert perfect["mcp"][1].table_markdown.startswith("表题：表26")
    entry = check_item(item)
    assert entry["status"] == PASS, entry["reasons"]
    assert entry["shapes"]["http"]["found_rank"] == 2 and entry["shapes"]["mcp"]["found_rank"] == 2
    kinds = {(case["expect"], case["kind"]) for case in entry["perturbations"]}
    assert kinds == {
        (index, kind)
        for index in (0, 1)
        for kind in ("change_value", "delete_value", "swap_column")
    }
    assert not any(case["still_ok"] for case in entry["perturbations"])


def test_value_perturbation_helpers() -> None:
    texts = ["矽尘 | 10≤W≤50 | 1 | 0.7"]
    changed = different_value("0.7", texts)
    assert changed != "0.7" and changed not in texts[0]
    assert different_value("≤70", ["≤70"]).startswith("≤")
    assert delete_value(["PC-TWA 0.05 | 0.050"], "0.05") == ["PC-TWA □ | □"]
    assert delete_value(["KN 95级别"], "KN95") == ["□级别"]


def test_fail_with_reasons_comparator_and_sentence_spread() -> None:
    comparator = golden(
        id="g3-noise",
        group="g3",
        category="clause_value",
        key="噪声作业岗位",
        expected_docs=["GBZ 188—2025职业健康监护技术规范.pdf"],
        reference_contexts=["a) 噪声作业岗位噪声暴露等效声级≥85 dB LAeq,8h，1年；"],
        expect=[{"field": "分档界限", "value": "85", "unit": "dB"}],
    )
    entry = check_item(comparator)
    assert entry["status"] == FAIL
    assert any("比较符不一致" in reason and "≥85" in reason for reason in entry["reasons"])
    spread = golden(
        id="g3-leave",
        group="g3",
        category="clause_value",
        key="离岗",
        expected_docs=["GBZ 188—2025职业健康监护技术规范.pdf"],
        reference_contexts=[
            "如最后一次在岗期间的检查是在离岗前的90 d内，视为离岗时检查。"
            "如劳动者在该岗位的30 d内离岗，免于离岗时检查。"
        ],
        expect=[
            {"field": "视为离岗时检查期限", "value": "90", "unit": "d"},
            {"field": "免检期限", "value": "30", "unit": "d"},
        ],
    )
    entry = check_item(spread)
    assert entry["status"] == FAIL
    assert any("不在同一行/同一句" in reason for reason in entry["reasons"])
    headerless = golden(
        id="g1-plain",
        reference_contexts=["12 | 苯 | Benzene | 71-43-2 | — | 6 | 10"],
        expect=[
            {"field": "PC-TWA", "value": "6", "unit": "mg/m³"},
            {"field": "PC-STEL", "value": "10", "unit": "mg/m³"},
        ],
    )
    entry = check_item(headerless)
    assert entry["status"] == FAIL
    assert any("没写列名" in reason for reason in entry["reasons"])


def test_insensitive_question_is_flagged() -> None:
    """正文里的“—”不作要求：从原文删掉“—”仍判对 → 这道题永远判对。"""
    item = golden(
        id="g3-dash",
        group="g3",
        category="clause_value",
        key="铅烟",
        expected_docs=["X.pdf"],
        reference_contexts=["铅烟的PC-STEL为— ，PC-TWA为0.03 mg/m³。"],
        expect=[
            {"field": "PC-TWA", "value": "0.03", "unit": "mg/m³"},
            {"field": "PC-STEL", "value": "—", "unit": None},
        ],
    )
    entry = check_item(item)
    assert entry["status"] == INSENSITIVE
    assert any("删掉 expect[1]" in reason for reason in entry["reasons"])
    assert invalid_map([entry]) == {"g3-dash": {"status": INSENSITIVE, "reasons": entry["reasons"]}}


def test_formula_perturbation_and_negative_skip() -> None:
    item = golden(
        id="g3-bmi",
        group="g3",
        category="formula",
        key=None,
        expect=[],
        reference_contexts=["标准体重计算按式（1）：BMI = W/H² ……（1） 式中：W——标准体重"],
        formula={"number": "(1)", "must_tokens": ["W", "H", "²"], "definitions": ["W——标准体重"]},
    )
    entry = check_item(item)
    assert entry["status"] == PASS, entry["reasons"]
    assert {case["description"] for case in entry["perturbations"]} >= {
        "从原文里删掉式号 (1)",
        "从原文里删掉 must_token「W」",
    }
    negative = golden(
        id="g1-neg",
        category="negative",
        expected_docs=[],
        reference_contexts=[],
        expect=[],
        key=None,
        answer="库中无此内容",
    )
    assert check_item(negative)["status"] == SKIP


def test_example_file_and_cli_exit_codes(capsys) -> None:
    entries = {item.id: check_item(item) for item in load_golden(SAMPLE)}
    assert {ident: entry["status"] for ident, entry in entries.items()} == {
        "ex-benzene-amendment": PASS,
        "ex-lead-tiered": PASS,
        "ex-silica-dust": PASS,
        "ex-formula-a4": FAIL,  # 参考原文里没有公式本身（缺 PC-TWA、≤1）
        "ex-negative-gb39800": SKIP,
    }
    with work_dir() as folder:
        out = folder / "selfcheck.json"
        assert main([str(SAMPLE), "--json", str(out)]) == 1
        payload = json.loads(out.read_text(encoding="utf-8"))
        assert payload["summary"]["by_group"]["ex"] == {"pass": 3, "fail": 1, "skip": 1}
        assert main([str(SAMPLE), "--ids", "ex-lead-tiered,ex-silica-dust"]) == 0
        bad = folder / "bad.jsonl"
        bad.write_text("{}", encoding="utf-8")
        assert main([str(bad)]) == 2
    printed = capsys.readouterr().out
    assert "| ex | 3 | 1 | 0 | 1 |" in printed and "[判不中] ex-formula-a4" in printed


def test_column_swap_perturbation_warns_when_field_is_ambiguous() -> None:
    refs = [
        "表2 粉尘限值 | 中文名 | PC-TWA mg/m³/总尘 | PC-TWA mg/m³/呼尘",
        "煤尘 | 4 | 2.5",
    ]
    precise = golden(
        id="g1-coal",
        key="煤尘",
        reference_contexts=refs,
        expect=[{"field": "PC-TWA/总尘", "value": "4", "unit": "mg/m³"}],
    )
    entry = check_item(precise)
    assert entry["status"] == PASS and not entry["warnings"]
    swaps = [case for case in entry["perturbations"] if case["kind"] == "swap_column"]
    assert swaps and not any(case["still_ok"] for case in swaps)
    # field 只写 PC-TWA：总尘、呼尘两列都对得上，换成另一列的值也判对 → 提醒（不改结果）
    vague = golden(
        id="g1-coal-vague",
        key="煤尘",
        reference_contexts=refs,
        expect=[{"field": "PC-TWA", "value": "4", "unit": "mg/m³"}],
    )
    entry = check_item(vague)
    assert entry["status"] == PASS
    assert any("可能对应了多列" in warning for warning in entry["warnings"])
