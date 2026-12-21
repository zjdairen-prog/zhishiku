"""rag_eval.numbers：技术文本数值的规范化、切分与比较。"""

from __future__ import annotations

from decimal import Decimal

import pytest

from rag_eval.numbers import (
    is_dash_cell,
    must_token_present,
    normalize_text,
    numbers_in,
    parse_value,
    tokenize,
    unit_in_text,
    unit_key,
    value_in_cell,
    value_in_sentence,
)


def kinds(text: str) -> list[tuple[str, object]]:
    return [(token.kind, token.value) for token in tokenize(text)]


def test_normalize_fullwidth_dashes_tildes() -> None:
    assert normalize_text("０．０１０ｍｇ／ｍ３") == "0.010mg/m3"
    for dash in ("—", "―", "－", "−", "–", "‐"):
        assert normalize_text(f"A{dash}B") == "A-B"
    for tilde in ("～", "〜", "∼"):
        assert normalize_text(f"2{tilde}150") == "2~150"
    assert normalize_text("400 µg/L") == "400 μg/L"


def test_thousands_space_equals_plain_number() -> None:
    spec = parse_value("2 150")
    assert spec.kind == "number" and spec.value == Decimal("2150")
    assert value_in_sentence(spec, "8 h加权平均暴露浓度为2150 mg/m³", "mg/m³")
    assert value_in_sentence(parse_value("2150"), "加权平均暴露浓度为 2 150 mg/m³", "mg/m3")


@pytest.mark.parametrize("text", ["2~150", "2～150", "2-150", "2 ~ 150", "2~150~mg/m³"])
def test_range_or_hyphen_never_equals_thousands(text: str) -> None:
    assert not value_in_sentence(parse_value("2 150"), text)
    assert not value_in_sentence(parse_value("2150"), text)
    assert not value_in_sentence(parse_value("150"), text)


def test_ranges_compare_as_ranges() -> None:
    assert value_in_sentence(parse_value("10～50"), "适用范围 10~50 mg/m³")
    assert not value_in_sentence(parse_value("10～50"), "适用范围 10~60 mg/m³")


def test_cas_standard_and_clause_numbers_are_not_limit_values() -> None:
    row = "苯 71-43-2 ― 6 10 皮，G1"
    assert numbers_in(row) == ["6", "10"]
    assert kinds("71-43-2")[0][0] == "cas"
    for value in ("71", "43", "2"):
        assert not value_in_cell(parse_value(value), "71-43-2")
    standard = "依据 GBZ 2.1—2019 和 GBZ/T 189.9-2025"
    assert [kind for kind, _ in kinds(standard)] == ["standard", "standard"]
    assert not value_in_sentence(parse_value("2.1"), standard)
    assert not value_in_sentence(parse_value("2019"), standard)
    assert not value_in_sentence(parse_value("5.2"), "按 5.2.1 条执行")
    assert not value_in_sentence(parse_value("4"), "见式（A.4）")
    assert not value_in_sentence(parse_value("1"), "见表1")
    assert not value_in_sentence(parse_value("1"), "第1号修改单")
    assert not value_in_sentence(parse_value("2"), "游离SiO2含量")


def test_scientific_notation_variants() -> None:
    expected = parse_value("1×10⁻³")
    assert expected.kind == "sci" and expected.value == Decimal("0.001")
    for text in ("1×10⁻³ mg/m³", "1×10-3 mg/m³", "1E-3", "1e-3", "1×10^-3", "0.001"):
        assert value_in_sentence(expected, text), text
    assert value_in_sentence(parse_value("2×10⁶"), "约 2×106 次")  # 上标丢失的写法
    assert not value_in_sentence(expected, "1×10⁻⁴")


def test_superscript_and_unit_variants() -> None:
    assert unit_key("mg/m3") == unit_key("mg/m³") == unit_key("mg·m⁻³") == "mg/m3"
    assert unit_key("µg/m³") == unit_key("μg/m3") == unit_key("ug/m3")
    assert unit_key("dB（A）") == unit_key("dBA") == unit_key("dB (A)") == "dB(A)"
    assert unit_key("℃") == unit_key("°C")
    assert unit_key("根/cm³") == unit_key("f/mL") == unit_key("f/ml")
    assert unit_in_text("mg/m³", "OELsmg/m³")  # 真实表头常把空格丢掉
    assert unit_in_text("mg/m3", "OELs(mg/m³)/PC-TWA")
    assert unit_in_text("h", "8h") and not unit_in_text("h", "Lithium hydride")


def test_value_followed_by_other_unit_is_rejected() -> None:
    assert value_in_sentence(parse_value("15"), "接触时间 15 min", "min")
    assert not value_in_sentence(parse_value("15"), "浓度 15 mg/m3，时间 30 min", "min")
    assert value_in_sentence(parse_value("85"), "噪声限值为85 dB(A)", "dB(A)")
    assert not value_in_sentence(parse_value("85"), "噪声限值为85", "dB(A)")


def test_glued_values_are_their_own_kind() -> None:
    for glued in ("0.050.03", "10.70.5", "0.70.30.2", "--2015"):
        spec = parse_value(glued)
        assert spec.kind in {"multidot", "glued"}
        assert value_in_cell(spec, glued)
    assert not value_in_cell(parse_value("0.05"), "0.050.03")
    assert not value_in_cell(parse_value("0.03"), "0.050.03")
    assert not value_in_cell(parse_value("20"), "--2015")
    assert not value_in_cell(parse_value("2015"), "--2015")
    assert value_in_cell(parse_value("0.051"), "0.051")  # 看起来像正常值的粘连值，靠误导值清单抓


def test_roman_numerals_strict() -> None:
    assert value_in_cell(parse_value("Ⅲ"), "III")
    assert value_in_cell(parse_value("Ⅲ级"), "Ⅲ")
    assert not value_in_cell(parse_value("Ⅲ"), "ⅡI")  # 识别错的“ⅡI”不是Ⅲ
    assert not value_in_cell(parse_value("Ⅳ"), "N")
    assert not value_in_cell(parse_value("Ⅳ"), "V")
    assert value_in_cell(parse_value("Ⅲ～Ⅳ"), "III~IV")
    assert not value_in_cell(parse_value("Ⅲ～Ⅳ"), "II~IV")


def test_comparisons_and_dashes() -> None:
    assert value_in_sentence(parse_value("≤1"), "当I ≤ 1时")
    assert not value_in_sentence(parse_value("≤1"), "当I<1时")
    assert not value_in_sentence(parse_value("1"), "I≤1")
    assert value_in_sentence(parse_value("＞80%"), "游离SiO2含量>80 %")
    for dash in ("—", "―", "-", "－", "--"):
        assert is_dash_cell(dash)
    assert not is_dash_cell("/") and not is_dash_cell("") and not is_dash_cell("-5")
    assert parse_value("—").kind == "dash"
    assert value_in_cell(parse_value("—"), "―")


def test_text_values_respect_word_boundaries() -> None:
    assert value_in_cell(parse_value("G1"), "皮，G1")
    assert not value_in_cell(parse_value("G2"), "G2B")
    assert value_in_cell(parse_value("皮"), "皮，G1")


def test_must_tokens_use_numeric_boundaries() -> None:
    assert must_token_present("≤1", "I=C₁/PC-TWA₁+……≤1 ……(A.4)")
    assert must_token_present("≤1", "当 I ≤ 1 时")
    assert not must_token_present("1", "C1/PC-TWA1+C2")
    assert not must_token_present("≤1", "≤10")
