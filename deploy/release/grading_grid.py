"""Recover the normative ruled grids in the two registered GBZ/T 229 editions.

Only locators and structural constraints are registered. Every heading, value,
condition and footnote comes from the user's verified PDF at import time.
"""

from __future__ import annotations

import hashlib
import itertools
import re
from contextlib import ExitStack, closing
from pathlib import Path

from occupational_health.services.extraction.pdf_reader import _reader, layout
from occupational_health.services.extraction.table_html import (
    TableCell,
    canonical_rows,
    expand_rows,
    parse_html_table,
    rows_to_html,
)
from pdfplumber.utils import extract_text

DUST = "e70289128a47e1c98b0605baa5e53f6a938311ea46336906e399280e2ded543e"
CHEMICAL = "33665e49ab02d5ee95832876c8e73fed9253f996a3a60f1f56adbcd9e287188f"
DIGESTS = frozenset((DUST, CHEMICAL))

# Physical page, zero-based grid position, physical rows, number of printed notes.
# Part 2 table 4 is a diagram. No informative examples are registered.
_LOCATORS = {
    DUST: {
        1: (4, 0, 5, 0),
        2: (4, 1, 3, 0),
        3: (4, 2, 4, 0),
        4: (5, 1, 6, 0),
        5: (6, 0, 18, 0),
    },
    CHEMICAL: {1: (4, 0, 6, 4), 2: (4, 1, 3, 0), 3: (5, 0, 6, 1), 5: (8, 0, 6, 1)},
}
_NOTE = (
    "按原件网格逐格核对两种文本提取结果，并复核合并范围。须结合标准正文判断适用条件。"
)
_LEVELS = "ⅠⅡⅢⅣ"


def targets(digest):
    return {f"grading-{n}": spec[0] for n, spec in _LOCATORS.get(digest, {}).items()}


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


class _Page:
    def __init__(self, page, layer):
        self.page, self.layer = page, layer
        self.grids = page.find_tables()

    def read(self, box, *, wrapped=False):
        """Select glyph centres so a neighbouring glyph edge cannot duplicate a digit."""
        left, top, right, bottom = box
        glyphs = [
            c
            for c in self.page.chars
            if left <= (c["x0"] + c["x1"]) / 2 < right
            and top <= (c["top"] + c["bottom"]) / 2 < bottom
        ]
        # Keep the printed subscripts in the same line as their base letter.
        first = extract_text(glyphs, y_tolerance=6)
        other = self.layer.get_text_bounded(
            left, self.page.height - bottom, right, self.page.height - top
        )
        value = "".join(first.split())
        _require(
            value and not re.search(r"[|\x00-\x1f�□]|\(cid:", value), "空格或字符缺损"
        )
        _require(value == "".join(other.split()), "单元格两次读取不一致")
        if not wrapped:
            _require(
                all(len(v.strip().splitlines()) == 1 for v in (first, other)),
                "数字或条件存在多行歧义",
            )
        return value

    def band(self, top, bottom):
        return self.read((0, top, self.page.width, bottom), wrapped=True)

    def version(self, digest):
        part, end = (1, 76) if digest == DUST else (2, 94)
        _require(self.band(0, end) == f"GBZ/T229.{part}—2025", "页眉版本不符")


def _boxes(row):
    return [box for box in row.cells if box is not None]


def _pairs(page, grid, notes=0):
    """Read a two-column table, retaining a full-width printed note as one cell."""
    rows = []
    left, _, right, _ = grid.bbox
    middle = grid.rows[0].cells[0][2]
    for i, row in enumerate(grid.rows):
        cells = _boxes(row)
        if notes and i == len(grid.rows) - 1:
            _require(
                len(cells) == 1 and cells[0][::2] == (left, right), "表注跨列范围不符"
            )
            text = page.read(cells[0], wrapped=True)
            tags = re.findall(r"注(\d*)：", text)
            expected = [""] if notes == 1 else [str(k + 1) for k in range(notes)]
            _require(
                text.startswith("注") and text.endswith("。") and tags == expected,
                "表注缺失或次序错误",
            )
            rows.append([[re.sub(r"(?<=。)(?=注\d+：)", "\n", text), 1, 2]])
        else:
            _require(
                len(cells) == 2
                and cells[0][::2] == (left, middle)
                and cells[1][::2] == (middle, right)
                and cells[0][1::2] == cells[1][1::2],
                "双列边界或行高不符",
            )
            rows.append([page.read(c) for c in cells])
    return rows


def _continue(first, grid, rows, following):
    """Only join the final labour intensity row when both pages support the join."""
    following.version(DUST)
    tail = following.grids[0]
    _require(
        following.page.page_number == first.page.page_number + 1
        and grid is first.grids[-1]
        and grid.bbox[3] > 0.85 * first.page.height
        and tail.bbox[1] < 0.15 * following.page.height
        and len(tail.rows) == 1,
        "跨页位置或行数不符",
    )
    for before, after in zip(_boxes(grid.rows[-1]), _boxes(tail.rows[0]), strict=True):
        _require(
            all(abs(a - b) < 0.1 for a, b in zip(before[::2], after[::2])),
            "续行列边界错位",
        )
    joined = rows + _pairs(following, tail)
    _require(
        [r[0][0] for r in joined[1:]] == list(_LEVELS)
        and all(re.fullmatch(r"[ⅠⅡⅢⅣ]（[^（）]+）", r[0]) for r in joined[1:]),
        "体力劳动强度级别不连续",
    )
    _require(
        all(re.fullmatch(r"\d+\.\d+", r[1]) for r in joined[1:]), "续行权重格式异常"
    )
    return joined


def _align(cells, headers):
    """Map a body row to the physical second-tier headers, never to text positions."""
    result = []
    start = 0
    for index, header in enumerate(headers):
        end = start
        while end < len(cells) and cells[end][2] <= header[2]:
            end += 1
        pieces = cells[start:end]
        _require(
            len(pieces) == 1 or (index == 2 and len(pieces) == 3), "存在未经核实的拆列"
        )
        _require(
            pieces[0][0] == header[0]
            and pieces[-1][2] == header[2]
            and all(a[2] == b[0] for a, b in itertools.pairwise(pieces)),
            "分档列存在间隙或压线",
        )
        _require(all(b[1::2] == cells[0][1::2] for b in pieces), "分档行未对齐")
        # Some fill rectangles split column 5 into three pieces. Read the entire
        # printed cell with both engines; never stitch fragments into a value.
        result.append((header[0], cells[0][1], header[2], cells[0][3]))
        start = end
    _require(start == len(cells), "表体存在额外列")
    return result


def _matrix(page, grid, verified):
    _require(1 in verified and 3 in verified, "粉尘分档或体力劳动强度参照表待核")
    top, second, *body = map(_boxes, grid.rows)
    _require(
        len(top) == 4 and len(second) == 7 and len(body) == 16, "多级表头或分档行数不符"
    )
    _require(
        top[0][3] == top[1][3] == second[0][3]
        and all(v[1] == grid.bbox[1] for v in top)
        and top[2][3] == top[3][3] == second[0][1]
        and top[0][0] == grid.bbox[0]
        and top[3][2] == grid.bbox[2]
        and top[0][2] == top[1][0]
        and top[1][2] == second[0][0]
        and top[2][::2] == (second[0][0], second[1][2])
        and top[3][::2] == (second[2][0], second[-1][2])
        and all(v[1::2] == second[0][1::2] for v in second)
        and all(a[2] == b[0] for a, b in itertools.pairwise(second)),
        "多级表头范围错位",
    )
    spans = ((2, 1), (2, 1), (1, 2), (1, 5))
    rows = [
        [[page.read(c, wrapped=True), *span] for c, span in zip(top, spans)],
        [page.read(c) for c in second],
    ]
    bands = [r[0] for r in verified[1]["rows"][1:]]
    levels = [r[0][0] for r in verified[3]["rows"][1:]]
    previous = second[0][3]
    for i, cells in enumerate(body):
        line = []
        if i % 4 == 0:
            band, *cells = cells
            value = page.read(band)
            _require(
                value == bands[i // 4]
                and band[::2] == top[0][::2]
                and band[1] == cells[0][1]
                and band[3] == body[i + 3][0][3],
                "纵向合并分档与表1不符",
            )
            line.append([value, 4, 1])
        level, *values = cells
        label = page.read(level)
        _require(
            level[::2] == top[1][::2]
            and level[1] == previous
            and label == levels[i % 4]
            and level[1::2] == values[0][1::2],
            "劳动强度级别与表3不符",
        )
        previous = level[3]
        grades = [page.read(box) for box in _align(values, second)]
        _require(
            all(re.fullmatch(r"[0ⅠⅡⅢⅣ](?:～[ⅠⅡⅢⅣ])?", g) for g in grades),
            "级别或跨级范围不明确",
        )
        rows.append([*line, label, *grades])
    _require(previous == grid.bbox[3], "表尾未闭合")
    return rows


def _round_trip(rows):
    cells = [
        [TableCell(c) if isinstance(c, str) else TableCell(*c) for c in r] for r in rows
    ]
    issues = []
    expand_rows(cells, layout_issues=issues)
    restored = canonical_rows(parse_html_table(rows_to_html(cells)))
    _require(not issues and restored == cells, "转换后行列或文字有变化")


def _table(pages, digest, n, verified):
    physical, position, size, notes = _LOCATORS[digest][n]
    page = pages[physical]
    page.version(digest)
    grid = page.grids[position]
    _require(len(grid.rows) == size, "原表行数不符")
    top = grid.bbox[1]
    title = page.band(top - 22, top - 0.3)
    prefix = f"表{n}"
    _require(re.match(prefix + r"[一-龥]", title), "表号或标题不符")
    caption = prefix + " " + title[len(prefix) :]
    span = [physical, physical]
    note = _NOTE
    depth = 1
    if digest == DUST and n == 5:
        rows = _matrix(page, grid, verified)
        depth = 2
        # The rule for a range of grades is on the preceding page, below table 4.
        prior = pages[physical - 1]
        prior.version(DUST)
        bottom = prior.grids[-1].bbox[3]
        rule = prior.band(bottom + 1, bottom + 54)
        warning = re.fullmatch(
            r"4\.4\.3[^。]+表5[^。]+。(表中跨级[^。]+计算方法[^。]+)。", rule
        )
        _require(warning, "跨级适用条件不符")
        caption += "（见4.4.3，" + warning[1] + "）"
        note += rule
    else:
        rows = _pairs(page, grid, notes)
        if digest == DUST and n == 3:
            rows = _continue(page, grid, rows, pages[physical + 1])
            span[1] += 1
    _round_trip(rows)
    return {
        "key": f"grading-{n}",
        "pages": span,
        "rows": rows,
        "caption": caption,
        "depth": depth,
        "note": note,
    }


def evidence(path: Path, digest: str):
    """Reject unknown files. An uncertain table does not hide unrelated valid tables."""
    _require(digest in DIGESTS, "未登记的分级表版本")
    data = Path(path).read_bytes()
    _require(hashlib.sha256(data).hexdigest() == digest, "分级表原件发生变化")
    selected = sorted(set(targets(digest).values()))
    verified, rejected = {}, []
    with (
        layout(data, pages=selected) as pdf,
        _reader(data) as doc,
        ExitStack() as stack,
    ):
        pages = {}
        for p in pdf.pages:
            reader = stack.enter_context(closing(doc[p.page_number - 1]))
            layer = stack.enter_context(closing(reader.get_textpage()))
            pages[p.page_number] = _Page(p, layer)
        _require(list(pages) == selected, "分级表原件缺页")
        for n, (physical, *_) in _LOCATORS[digest].items():
            try:
                verified[n] = _table(pages, digest, n, verified)
            except (ValueError, TypeError, IndexError, KeyError) as exc:
                rejected.append(
                    {
                        "key": f"grading-{n}",
                        "page": physical,
                        "table": n,
                        "reason": str(exc) or "分级表结构异常",
                    }
                )
    return {"items": list(verified.values()), "rejected": rejected}
