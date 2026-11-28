from occupational_health.services.extraction.latex import (
    latex_to_text,
    normalize_inline_math,
    normalize_math_text,
    normalize_units,
)


def test_inline_temperature_span_becomes_readable() -> None:
    # GBZ/T 192.2：原解析结果把 35 ℃ 识别成 $35 ^{\circ} C 、$。
    raw = r"在采样点温度低于 5 ℃和高于 $35 ^{\circ} C 、$ 大气压低于 98.8 $\mathrm { k P a }$ 时"
    assert normalize_inline_math(raw) == (
        "在采样点温度低于 5 ℃和高于 35℃、大气压低于 98.8 kPa 时"
    )


def test_units_are_flattened() -> None:
    assert latex_to_text(r"( mg/m ^3 )") == "(mg/m³)"
    assert latex_to_text(r"\left( mg/m ^3 \right)") == "(mg/m³)"
    assert latex_to_text(r"\mathrm { m g / m } ^ { 3 }") == "mg/m³"
    assert latex_to_text(r"S i O _ { 2 }") == "SiO₂"


def test_display_formula_keeps_structure() -> None:
    latex = (
        r"\mathrm{V}_{0}=\mathrm{V} \times \frac{293}{273+\mathrm{t}}"
        r" \times \frac{\mathrm{P}}{101.3}\tag{…… (1}"
    )
    assert latex_to_text(latex) == "V₀=V×293/(273+t)×P/101.3"


def test_formula_tag_and_unbalanced_braces_are_dropped() -> None:
    assert latex_to_text(r"\mathit { N R } = L _ { \mathrm { A } } - 5\tag{5.2.3-2}") == (
        "NR=L_A-5"
    )
    # OCR 把式号识别成省略号且括号不配对，不能把公式内容一起丢掉。
    assert latex_to_text(r"E_{8}=\sqrt{\frac{1}{T_{0}}}\tag{········(4}") == "E₈=√(1/T₀)"


def test_prose_spacing_is_preserved() -> None:
    raw = "应按照 GBZ 159 规定换算成标准采样体积"
    assert normalize_inline_math(raw) == raw


def test_table_cell_math_is_normalized_without_markup() -> None:
    assert normalize_math_text("1. $4 { \\leqslant } P { < } 6 .$ 4") == "1.4≤P<6.4"
    assert normalize_math_text("P_{1} \\leqslant P < P_{2}^{\\mathrm{b}}") == "P₁≤P<P₂^b"
    assert normalize_math_text("铅尘 0.05 mg/m3") == "铅尘 0.05 mg/m3"


def test_orphaned_command_name_is_dropped() -> None:
    # 切分把 "$\mathrm{LD_{50}}$" 的反斜杠切在上一块，命令名会留成裸词。
    assert latex_to_text(r"mathrm{LD_{50}}") == "LD₅₀"
    assert latex_to_text(r"mathrm{h}+0") == "h+0"


def test_lost_superscripts_are_restored() -> None:
    # PDF 文本层常把上标压成普通数字：1.21×108、mg/m3。
    assert normalize_units("1.21×108") == "1.21×10⁸"
    assert normalize_units("3.5×109 /L") == "3.5×10⁹ /L"
    assert normalize_units("OELs mg/m3") == "OELs mg/m³"
    assert normalize_units("500 m2") == "500 m²"
    # 不是指数的写法不能被改。
    assert normalize_units("EC/RfC×1000") == "EC/RfC×1000"
    assert normalize_units("GB 50073-2013") == "GB 50073-2013"


def test_plain_text_is_untouched() -> None:
    raw = "工作场所空气中粉尘测定 第2部分：总粉尘浓度"
    assert normalize_math_text(raw) == raw
