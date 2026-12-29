"""Synthetic source PDFs and adverse geometry tests. No private reviews or originals."""

import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import grading_grid as grid


def _document(tmp_path, monkeypatch, *, label="注：另核条件。", part=2, title=1):
    path = tmp_path / "sample.pdf"
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    doc = Canvas(str(path), pagesize=(300, 350))
    doc.setFont("STSong-Light", 10)
    doc.drawString(45, 300, f"GBZ/T 229.{part}—2025")
    doc.drawString(45, 245, f"表{title} 样例")
    for y in (235, 205, 175, 145):
        doc.line(40, y, 260, y)
    for x in (40, 260):
        doc.line(x, 145, x, 235)
    doc.line(150, 175, 150, 235)
    for x, y, text in (
        (45, 216, "指标"),
        (165, 216, "条件"),
        (45, 186, "测试"),
        (165, 186, "X≤3"),
        (45, 156, label),
    ):
        doc.drawString(x, y, text)
    doc.save()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(grid, "DIGESTS", {digest})
    monkeypatch.setitem(grid._LOCATORS, digest, {1: (1, 0, 3, 1)})
    return path, digest


def test_registered_grids_exclude_illustrations():
    assert grid.targets(grid.DUST) == {
        "grading-1": 4,
        "grading-2": 4,
        "grading-3": 4,
        "grading-4": 5,
        "grading-5": 6,
    }
    assert grid.targets(grid.CHEMICAL) == {
        "grading-1": 4,
        "grading-2": 4,
        "grading-3": 5,
        "grading-5": 8,
    }
    assert not grid.targets("unregistered")


def test_two_engines_and_merged_note(tmp_path, monkeypatch):
    path, digest = _document(tmp_path, monkeypatch)
    result = grid.evidence(path, digest)
    assert not result["rejected"]
    [item] = result["items"]
    assert item["pages"] == [1, 1] and item["caption"] == "表1 样例"
    assert item["rows"] == [
        ["指标", "条件"],
        ["测试", "X≤3"],
        [["注：另核条件。", 1, 2]],
    ]
    assert result == grid.evidence(path, digest)
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="原件"):
        grid.evidence(path, digest)


@pytest.mark.parametrize(
    "changes",
    [
        {"label": "注2：标号缺失。"},
        {"label": "注：未完"},
        {"part": 1},
        {"title": 11},
    ],
)
def test_unreliable_tables_are_held(tmp_path, monkeypatch, changes):
    path, digest = _document(tmp_path, monkeypatch, **changes)
    result = grid.evidence(path, digest)
    assert not result["items"]
    assert [r["key"] for r in result["rejected"]] == ["grading-1"]


@pytest.mark.parametrize("other", ["x>1", "x≤\n1", ""])
def test_independent_cell_check(monkeypatch, other):
    monkeypatch.setattr(grid, "extract_text", lambda *_args, **kwargs: "x≤1")
    page = SimpleNamespace(chars=[], height=100, find_tables=list)
    reader = grid._Page(page, SimpleNamespace(get_text_bounded=lambda *_: other))
    with pytest.raises(ValueError):
        reader.read((0, 0, 100, 40))


def test_padding_cannot_move_a_value_across_a_header():
    # Only a complete partition of the first column under the second group
    # heading may be reassembled. A missing strip or an overhang is ambiguous.
    head = [(0, 0, 5, 9), (5, 0, 10, 9), (10, 0, 25, 9), (25, 0, 30, 9)]
    cells = [(i, 9, i + 5, 18) for i in range(0, 30, 5)]
    assert grid._align(cells, head) == [
        (0, 9, 5, 18),
        (5, 9, 10, 18),
        (10, 9, 25, 18),
        (25, 9, 30, 18),
    ]
    for bad in [
        cells[:3] + cells[4:],
        cells + [(30, 9, 31, 18)],
        [*cells[:3], (14, 9, 20, 18), *cells[4:]],
        [*cells[:3], (15, 10, 20, 18), *cells[4:]],
    ]:
        with pytest.raises(ValueError):
            grid._align(bad, head)


def test_continuation_requires_adjacent_page_columns_and_level():
    def stripe(y):
        return SimpleNamespace(
            bbox=(0, y, 40, y + 10),
            rows=[SimpleNamespace(cells=[(0, y, 20, y + 10), (20, y, 40, y + 10)])],
        )

    main, tail = stripe(80), stripe(10)
    first = SimpleNamespace(
        page=SimpleNamespace(page_number=4, height=100), grids=[main]
    )
    values = ["Ⅳ（样本）", "8.5"]
    following = SimpleNamespace(
        page=SimpleNamespace(page_number=5, height=100),
        grids=[tail],
        version=lambda *_: None,
        read=lambda b: values[int(b[0] > 0)],
    )
    rows = [
        ["项目", "权重"],
        ["Ⅰ（甲）", "1.1"],
        ["Ⅱ（乙）", "2.2"],
        ["Ⅲ（丙）", "3.3"],
    ]
    assert grid._continue(first, main, rows, following) == rows + [values]
    values[0] = "Ⅲ（重复）"
    with pytest.raises(ValueError, match="连续"):
        grid._continue(first, main, rows, following)
    values[0] = "Ⅳ（样本）"
    following.page.page_number = 6
    with pytest.raises(ValueError, match="跨页"):
        grid._continue(first, main, rows, following)
    following.page.page_number = 5
    tail.rows[0].cells[0] = (0, 10, 22, 20)
    with pytest.raises(ValueError, match="错位"):
        grid._continue(first, main, rows, following)


def test_matrix_preserves_group_and_rejects_mismatched_band():
    bands = ["甲", "乙", "丙", "丁"]
    levels = list("ⅠⅡⅢⅣ")
    refs = {
        1: {"rows": [["样本"], *[[v] for v in bands]]},
        3: {"rows": [["指标"], *[[v] for v in levels]]},
    }
    cells = [
        [(0, 0, 1, 2), (1, 0, 2, 2), (2, 0, 4, 1), (4, 0, 9, 1)],
        [(x, 1, x + 1, 2) for x in range(2, 9)],
    ]
    for i in range(16):
        y = i + 2
        row = [(x, y, x + 1, y + 1) for x in range(1, 9)]
        if i % 4 == 0:
            row.insert(0, (0, y, 1, y + 4))
        cells.append(row)

    def read(box, *, wrapped=False):
        x, y, _, _ = box
        if y < 2:
            return f"列{x}"
        if x == 0:
            return bands[(y - 2) // 4]
        if x == 1:
            return levels[(y - 2) % 4]
        return "Ⅱ～Ⅲ" if x == 4 else "Ⅰ"

    page = SimpleNamespace(read=read)
    source = SimpleNamespace(
        bbox=(0, 0, 9, 18), rows=[SimpleNamespace(cells=r) for r in cells]
    )
    result = grid._matrix(page, source, refs)
    grid._round_trip(result)
    assert result[0][-1] == ["列4", 1, 5]
    assert result[2][0] == ["甲", 4, 1] and result[6][0] == ["乙", 4, 1]
    assert result[2][4] == result[3][3] == "Ⅱ～Ⅲ"
    refs[1]["rows"][1] = ["未知档位"]
    with pytest.raises(ValueError, match="分档"):
        grid._matrix(page, source, refs)
