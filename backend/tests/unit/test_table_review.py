"""Table safety checks run on stored HTML, without rebuilding the index."""

import pytest

from occupational_health.services.retrieval.table_evidence import table_payload


def evidence(rows, caption="", query=""):
    return table_payload(
        {"table_html": f"<table>{rows}</table>", "section_title": caption}, query=query
    )


def test_fragmented_noise_table_is_blocked_even_when_the_selected_row_has_a_time():
    # The broken weekly schedule must not be reconstructed from the other data row.
    rows = (
        '<tr><td>接触时</td><td>间</td><td></td><td>接触限</td><td>值dB(A</td>'
        '<td colspan="2"></td><td>备注</td><td></td></tr>'
        '<tr><td>5d/w,</td><td>8h/d</td><td></td><td></td><td>85</td>'
        '<td colspan="2">非稳态噪声</td><td>十算81</td><td>等效声级</td></tr>'
        '<tr><td colspan="2">5d/w,</td><td></td><td colspan="2">85</td>'
        '<td colspan="3">计算8h等 声级</td><td></td></tr>'
    )
    table = evidence(rows, "表9 工作场所噪声职业接触限值", "非稳态噪声")
    assert table["needs_review"] and table["matched_row_indices"] == [1]
    assert any("工时条件" in reason for reason in table["review_reasons"])
    assert any("错位" in reason for reason in table["review_reasons"])
    assert table["rows"][2][0]["text"] == "5d/w,"
    assert "≠" not in table["markdown"]


@pytest.mark.parametrize(
    ("rows", "issue"),
    [
        ("<tr><td>名称</td><td>限值</td></tr><tr><td>甲</td></tr>", "列数"),
        (
            '<tr><td>名称</td><td rowspan="2">限值</td></tr>'
            '<tr><td colspan="2">甲</td></tr>',
            "重叠",
        ),
        (
            "<tr><td>名称</td><td>PC-TWA</td><td>PC-TWA</td></tr>"
            "<tr><td>甲</td><td>2</td><td>4</td></tr>",
            "重复",
        ),
        (
            "<tr><td>名称</td><td>OELs3mg/m</td></tr>"
            "<tr><td>甲</td><td>2</td></tr>",
            "单位",
        ),
        ("<tr><td>名称</td><td>限值</td></tr>", "数据行"),
        ("", "表头"),
    ],
)
def test_unreliable_structure_requires_whole_table_review(rows, issue):
    table = evidence(rows)
    assert table["needs_review"]
    assert any(issue in reason for reason in table["review_reasons"])


@pytest.mark.parametrize("time", ["", "5d/w,", "∞", "4&lt;", "【待核，请查原件】"])
def test_lost_condition_is_not_a_local_numeric_mark(time):
    table = evidence(
        "<tr><td>日接触时间/h</td><td>限值dB(A)</td></tr>"
        f"<tr><td>{time}</td><td>85</td></tr>"
    )
    assert any("工时" in reason for reason in table["review_reasons"])


@pytest.mark.parametrize("value", ["0.050.03", "8S", "1..5", "O.5", "6()", "【待核，请查原件】"])
def test_local_numeric_ambiguity_keeps_the_other_column_usable(value):
    table = evidence(
        "<tr><td>对象</td><td>PC-TWA</td><td>PC-STEL</td></tr>"
        f"<tr><td>甲</td><td>{value}</td><td>2</td></tr>"
    )
    assert table["needs_review"] and not table["review_reasons"]
    assert "【待核" in table["rows"][1][1]["text"]
    assert table["rows"][1][2]["text"] == "2"
    assert "【待核，请查原件】 | 2" in table["markdown"]


def test_no_inferred_numeric_split_even_when_other_ocr_markers_are_lost():
    table = evidence(
        "<tr><td>对象</td><td>PC-TWA</td></tr>"
        "<tr><td>钼及其化合物 不溶性化合物 可溶性化合物</td><td>64</td></tr>"
    )
    assert table["row_count"] == 2 and table["needs_review"]
    assert "【待核" in table["markdown"] and "| 6 |" not in table["markdown"]


def test_subheaders_belong_to_their_parent_and_exact_repeats_keep_row_offsets():
    subhead = "<tr><td>MAC</td><td>PC-TWA</td><td>MAC</td><td>PC-TWA</td></tr>"
    line = "<tr><td>甲</td><td>-</td><td>2</td><td>-</td><td>3</td></tr>"
    table = evidence(
        '<tr><td rowspan="2">名称</td><td colspan="2">分组一</td>'
        '<td colspan="2">分组二</td></tr>' + subhead + line + subhead + line
    )
    assert not table["needs_review"] and table["review_reasons"] == []
    assert table["row_count"] == 5


def test_valid_side_by_side_groups_and_repeated_values_are_preserved():
    table = evidence(
        "<tr><td>接触时间</td><td>限值</td><td>接触时间</td><td>限值</td></tr>"
        "<tr><td>4&lt;t≤8</td><td>2</td><td>t≤2</td><td>4</td></tr>"
        "<tr><td>2&lt;t≤4</td><td>2</td><td></td><td></td></tr>"
    )
    assert not table["needs_review"] and table["review_reasons"] == []


def test_checkboxes_are_not_ocr_damage():
    table = evidence(
        "<tr><td>检查项目</td><td>□是 □否</td></tr>"
        "<tr><td>是否设置通风设施</td><td>□是 □否</td></tr>"
    )
    assert not table["needs_review"]


def test_ambiguous_grade_and_pulse_count_are_not_corrected_by_guessing():
    grade = (
        '<tr><td rowspan="2">接触时间率</td><td colspan="4">体力劳动强度</td></tr>'
        "<tr><td>I</td><td>Ⅱ</td><td>Ⅲ</td><td>N</td></tr>"
        "<tr><td>50%</td><td>1</td><td>2</td><td>3</td><td>4</td></tr>"
    )
    assert evidence(grade, "WBGT限值")["review_reasons"]
    assert not evidence(grade.replace(">N<", ">Ⅳ<"), "WBGT限值")["needs_review"]
    pulse = (
        "<tr><td>工作日接触次数(n,次)</td><td>声压级峰值[dB(A)]</td></tr>"
        "<tr><td>100n</td><td>40</td></tr>"
    )
    broken = evidence(pulse, "脉冲噪声限值")
    assert broken["review_reasons"] and "100n" in broken["markdown"]
    assert not evidence(pulse.replace("100n", "n≤100"), "脉冲噪声限值")["needs_review"]
