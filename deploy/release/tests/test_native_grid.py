"""Synthetic layout, edition and failure tests. No installed knowledge base is needed."""

import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import native_grid as grid


def _page(tmp_path, *, wrong_unit=False, serial="15", clipped=False):
    pdf = tmp_path / "synthetic.pdf"
    doc = Canvas(str(pdf), pagesize=(900, 350))
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    doc.setFont("STSong-Light", 11)
    doc.drawString(20, 310, "GBZ 2.1—2019")
    doc.drawString(400, 290, "表1（续）")
    bounds = (20, 68, 175, 280, 391, 466, 551, 626, 795, 860)
    for i, x in enumerate(bounds):
        doc.line(x, 150, x, 230 if i in (5, 6) else 270)
    for y in (150, 210, 270):
        doc.line(bounds[0], y, bounds[-1], y)
    doc.line(bounds[4], 230, bounds[7], 230)
    headings = [
        "序号",
        "中文名",
        "英文名",
        "化学文摘号CAS号",
        "OELs ppm" if wrong_unit else "OELs mg/m3",
        "",
        "",
        "临界不良健康效应",
        "备注",
    ]
    for i, field in enumerate(headings):
        doc.drawString(bounds[i] + 5, 245, field)
    for i, field in enumerate(("MAC", "PC-TWA", "PC-STEL"), 4):
        doc.drawString(bounds[i] + 5, 216, field)
    for i, field in enumerate(
        (serial, "样品", "Sample", "64-17-5;67-", "-", "1.2", "4", "模拟", "-")
    ):
        doc.drawString(bounds[i] + 5, 180, field)
    if not clipped:
        doc.drawString(bounds[3] + 5, 160, "64-1")
    doc.save()
    return pdf


def _register(monkeypatch, pdf):
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    monkeypatch.setattr(grid, "DIGESTS", {digest})
    monkeypatch.setitem(grid._RANGES, digest, ((1, 1, (15, 16)),))
    return digest


def test_end_to_end(tmp_path, monkeypatch):
    pdf = _page(tmp_path)
    digest = _register(monkeypatch, pdf)
    result = grid.evidence(pdf, digest)
    assert not result["rejected"], result["rejected"]
    assert len(result["items"]) == 1
    [item] = result["items"]
    assert item["key"] == "t1-15"
    assert item["pages"] == [1, 1]
    assert item["rows"][0][4] == ["OELs mg/m³", 1, 3]
    assert item["rows"][2][3:7] == ["64-17-5;\n67-64-1", "-", "1.2", "4"]
    assert result == grid.evidence(pdf, digest)
    pdf.write_bytes(b"changed")
    with pytest.raises(ValueError, match="原件"):
        grid.evidence(pdf, digest)


@pytest.mark.parametrize(
    "params", [{"wrong_unit": True}, {"serial": "16"}, {"clipped": True}]
)
def test_rejects_unreliable_layout(tmp_path, monkeypatch, params):
    pdf = _page(tmp_path, **params)
    result = grid.evidence(pdf, _register(monkeypatch, pdf))
    assert not result["items"]
    assert [(r["serial"], r["page"]) for r in result["rejected"]] == [(15, 1)]


def test_targets_are_unique_and_do_not_reinstate_superseded_rows():
    main = grid.targets(grid.MAIN)
    assert len(main) == 358 + 49 - 5
    assert main["t1-1"] == 7 and main["t1-358"] == 31
    assert main["t2-40"] == 34 and main["t2-49"] == 35
    assert grid.targets(grid.SECOND) == {"t1-359": 1}
    for number in (12, 21, 69, 136, 138, 359):
        assert f"t1-{number}" not in main
    assert not grid.targets("unknown")


@pytest.mark.parametrize(
    "value", ["64-17-4", "64-17-", "64-17-5;64-17-5", "64-175", "64-17-567-64-1"]
)
def test_incomplete_or_duplicate_cas(value):
    with pytest.raises(ValueError, match="CAS"):
        grid._cas(value)


def test_physical_cas_breaks_are_not_missing_separators():
    assert grid._cas("64-17-\n5") == "64-17-5"
    assert grid._cas("64-17-5\n67-64-1") == "64-17-5\n67-64-1"
    with pytest.raises(ValueError, match="CAS"):
        grid._cas("64-17-5\n64-17-5")
    with pytest.raises(ValueError, match="CAS"):
        grid._cas("64-17-5\n67-64-2")


def test_only_verified_placeholders_survive():
    row = ["33", "试验", "Test", "―", "-", "1", "2", "示例", "皮"]
    assert grid._body(1, 33, row, None, None)[0][3] == "―"
    row[0] = "34"
    with pytest.raises(ValueError, match="CAS"):
        grid._body(1, 34, row, None, None)


@pytest.mark.parametrize(
    "values",
    [
        ["0", "-", "-"],
        ["-", ".5", "3"],
        ["-", "3", "2"],
        ["1", "2", "-"],
        ["-", "1.02.0", "-"],
        ["-", "1 f/mL", "-"],
    ],
)
def test_limit_syntax_and_column_alignment(values):
    with pytest.raises(ValueError):
        grid._numbers(1, values)


def test_pdfium_must_independently_match_numeric_rows():
    boxes = [(0, 0, 10, 10)] * 8
    first = ["x"] * 4 + ["1\n2", "3", "y", "z"]
    other = iter(["x"] * 4 + ["12", "3", "y", "z"])
    layer = SimpleNamespace(get_text_bounded=lambda *_: next(other))
    with pytest.raises(ValueError, match="第5列"):
        grid._check_cells(layer, 10, boxes, first, body=True)


def test_silica_condition_tiers_stay_with_both_dust_columns():
    def glyphs(c):
        return SimpleNamespace(
            chars=[{"text": "x", "top": y, "size": 10} for y in positions[c]]
        )

    positions = {
        1: [5, 20, 35, 50],
        2: [5, 20, 35, 50],
        4: [20, 35, 50],
        5: [20, 35, 50],
    }
    page = SimpleNamespace(crop=glyphs)
    cells = list(range(8))
    row = [
        "40",
        "测试\n10%≤游离SiO2含量≤40%\n40%＜游离SiO2含量≤60%\n游离SiO2含量＞60%",
        "Test\n10%≤free SiO2≤40%\n40%＜free SiO2≤60%\nfree SiO2＞60%",
        "14808-60-7",
        "5\n4\n3",
        "3\n2\n1",
        "测试",
        "示例",
    ]
    output = grid._body(2, 40, row, page, cells)
    assert [r[4:6] for r in output] == [["5", "3"], ["4", "2"], ["3", "1"]]
    assert output[1][1] == "测试\n40%＜游离SiO2含量≤60%"
    row[2] = row[2].replace("≤40%", "<40%")
    with pytest.raises(ValueError, match="边界"):
        grid._body(2, 40, row, page, cells)
    positions[5][2] += 9
    with pytest.raises(ValueError, match="基线"):
        grid._body(2, 40, row, page, cells)


def test_group_cas_stays_with_heading_and_is_not_assigned_to_subtypes():
    page = SimpleNamespace(
        crop=lambda c: SimpleNamespace(
            chars=[
                {"text": "x", "top": y, "size": 10}
                for y in ([5, 20, 35] if c < 4 else [20, 35])
            ]
        )
    )
    row = [
        "282",
        "组名\n甲类\n乙类",
        "Sample\nA\nB",
        "67-64-1\n―\n―",
        "―\n―",
        "9\n7",
        "―\n―",
        "模拟",
        "―\n―",
    ]
    result = grid._body(1, 282, row, page, list(range(9)))
    assert result[0][:7] == [["282", 3, 1], "组名", "Sample", "67-64-1", "", "", ""]
    assert result[1][:6] == ["甲类", "A", "―", "―", "9", "―"]
    assert result[2][:6] == ["乙类", "B", "―", "―", "7", "―"]
    row[5] = "97"
    with pytest.raises(ValueError, match="分档"):
        grid._body(1, 282, row, page, list(range(9)))


def test_replacement_or_amendment_can_never_be_projected_onto_another_row():
    row = ["15", "试验", "Test", "71-43-2;\n64-17-5", "-", "1", "2", "示例", "皮"]
    with pytest.raises(ValueError, match="涉及修改单"):
        grid._body(1, 15, row, None, None)
    row[0], row[3] = "359", "67-64-1"
    with pytest.raises(ValueError, match="新增行"):
        grid._body(1, 359, row, None, None)
