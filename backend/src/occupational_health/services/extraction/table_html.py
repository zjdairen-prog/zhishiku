"""Shared helpers for structured tables (HTML -> cells -> Markdown/HTML).

Used by both the MinerU adapter (which receives real HTML with rowspan/colspan)
and the regular-expression fallback (which only has Markdown rows). Keeping the
conversion in one place means the review page and the search API can rely on a
single canonical representation.
"""

from __future__ import annotations

import html as html_lib
import re
from collections import Counter
from dataclasses import dataclass, replace
from html.parser import HTMLParser

from occupational_health.services.extraction.latex import (
    normalize_math_text,
    normalize_units,
)

_INLINE_WHITESPACE = re.compile(r"[ \t]+")
_NEWLINE_RUN = re.compile(r"\n+")
_BR_TAG = re.compile(r"<br\s*/?>", re.I)


@dataclass(frozen=True)
class TableCell:
    text: str
    rowspan: int = 1
    colspan: int = 1


def _positive_int(value: str | None) -> int:
    try:
        parsed = int(value or "1")
    except ValueError:
        return 1
    return max(1, min(parsed, 20))


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[TableCell]] = []
        self._row: list[TableCell] | None = None
        self._cell: dict | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._row = []
            return
        if tag in ("td", "th") and self._row is not None:
            values = dict(attrs)
            self._cell = {
                "parts": [],
                "rowspan": _positive_int(values.get("rowspan")),
                "colspan": _positive_int(values.get("colspan")),
            }
            return
        if tag == "br" and self._cell is not None:
            self._cell["parts"].append("\n")

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell["parts"].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            raw = "".join(self._cell["parts"])
            raw = "\n".join(_INLINE_WHITESPACE.sub(" ", part).strip() for part in raw.split("\n"))
            text = _NEWLINE_RUN.sub("\n", raw).strip()
            # 单元格里的公式与单位（"$35 ^{\circ} C$"、"m g / m ^3"）要还原成文本，
            # 否则表格文本和向量化输入里全是 LaTeX 命令。
            self._row.append(
                TableCell(
                    "\n".join(
                        normalize_units(normalize_math_text(line)) for line in text.split("\n")
                    ),
                    self._cell["rowspan"],
                    self._cell["colspan"],
                )
            )
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None


def parse_html_table(source: str) -> list[list[TableCell]]:
    """Parse a ``<table>`` fragment, keeping rowspan/colspan information."""
    parser = _TableParser()
    parser.feed(source)
    parser.close()
    return parser.rows


def header_depth(rows: list[list[TableCell]]) -> int:
    if not rows or not rows[0]:
        return 0
    return min(len(rows), max(cell.rowspan for cell in rows[0]), 4)


_REVIEW = "【待核，请查原件】"
_LIMIT_HEADER = re.compile(r"PC[-_ ]?(?:TWA|STEL)|MAC|限值|OEL|声[压]?级峰值", re.I)
_VALUE = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_MULTIPLE = re.compile(r"(?:\d+\.){2,}\d+|[-—―]{2,}\d+(?:\.\d+)?")
_NUMBER_LIKE = re.compile(r"[<>≤≥=~～±+-]?([\d.OoIlS|?？�□]+)(?:dB(?:\(A\))?|mg/m³|ppm|%)?")


def suspect_number(text: str) -> bool:
    """Flag ambiguous OCR glyphs without interpreting them as particular digits."""
    value = re.sub(r"\s+", "", text)
    if value in {"?", "？", "�", "□"} or re.fullmatch(r"\d+\(\)", value):
        return True
    match = _NUMBER_LIKE.fullmatch(value)
    return bool(match and re.search(r"\d", match[1]) and re.search(r"[^\d.]|\.\.", match[1]))


def canonical_rows(rows: list[list[TableCell]]) -> list[list[TableCell]]:
    """保留跨行跨列。只有明确分行的多档数值才与对应的名称对齐。"""
    depth = header_depth(rows)
    if not depth:
        return rows
    headers = expand_rows(rows[:depth])
    limits = {
        i for header in headers for i, text in enumerate(header) if _LIMIT_HEADER.search(text)
    }
    output = rows[:depth]
    for row in rows[depth:]:
        # The legacy display helper can split a few familiar OCR strings. Never
        # turn its guesses into evidence, even if other grouping markers are missing.
        merged = _merged_subrow([cell.text for cell in row])
        if merged:
            row = [replace(cell, text=_REVIEW) if cell.text == merged[1] else cell for cell in row]
        # 对存在跨行影响的行不推断列，避免把条款号当作粘连数。
        if not limits or len(row) != len(headers[0]) or any(c.rowspan > 1 for c in row):
            output.append(row)
            continue
        cells = list(row)
        markers = any(re.fullmatch(r"[-—―](?:\s*[-—―])+", c.text) for c in row)
        grouped = markers or any(
            "\n" not in c.text and re.search(r"\d[-‐‑–—－]\d{2}[-‐‑–—－]\d", c.text)
            and c.text.count("-") >= 4 for c in row
        )
        for index in limits:
            if index >= len(cells):
                continue
            text = cells[index].text
            if (
                _MULTIPLE.fullmatch(text)
                or (grouped and _VALUE.fullmatch(text))
                or any(suspect_number(line) for line in text.splitlines())
            ):
                cells[index] = replace(cells[index], text=_REVIEW)
        output.append(cells)
    return output


def _merged_subrow(row: list[str]) -> tuple[str, str, tuple[tuple[str, str], ...]] | None:
    text = " ".join(cell for cell in row if cell)
    rules = (
        (
            ("铅及其无机化合物", "铅尘铅烟", "0.050.03"),
            (("铅尘", "0.05"), ("铅烟", "0.03")),
        ),
        (
            ("镍及其无机化合物", "金属镍与难溶性镍化合物", "10.5"),
            (("金属镍与难溶性镍化合物", "1"), ("可溶性镍化合物", "0.5")),
        ),
        (
            ("钼及其化合物", "不溶性化合物", "64"),
            (("钼，不溶性化合物", "6"), ("钼，可溶性化合物", "4")),
        ),
    )
    for needles, replacements in rules:
        if needles[-1] not in row or not all(needle in text for needle in needles[:-1]):
            continue
        return needles[0], needles[-1], replacements
    return None


def _known_subrow_repair(row: list[str]) -> list[list[str]] | None:
    merged = _merged_subrow(row)
    if not merged:
        return None
    subject, merged_value, replacements = merged
    repaired: list[list[str]] = []
    for name, value in replacements:
        cells = list(row)
        for index, cell in enumerate(cells):
            if subject in cell:
                cells[index] = name
            elif cell == merged_value:
                cells[index] = value
        repaired.append(cells)
    return repaired


def expand_rows(
    rows: list[list[TableCell]], *, layout_issues: list[str] | None = None
) -> list[list[str]]:
    """Flatten merged cells into a rectangular grid of repeated values."""
    grid: dict[tuple[int, int], str] = {}
    max_column = 0
    overlaps = False
    for row_index, row in enumerate(rows):
        column = 0
        for cell in row:
            while (row_index, column) in grid:
                column += 1
            for dr in range(cell.rowspan):
                for dc in range(cell.colspan):
                    if layout_issues is not None and (row_index + dr, column + dc) in grid:
                        overlaps = True
                    grid[(row_index + dr, column + dc)] = cell.text
            column += cell.colspan
            max_column = max(max_column, column)
    if not grid:
        return []
    max_row = max(row for row, _ in grid) + 1
    if layout_issues is not None:
        # Check occupancy before padding. An explicit empty cell still occupies its column.
        if overlaps or max_row > len(rows):
            layout_issues.append("合并单元格重叠或跨出表尾，行列对应关系不可靠")
        if max_row != len(rows) or len(grid) != max_row * max_column:
            widths = Counter(r for r, _ in grid)
            depth = header_depth(rows)
            for i, row in enumerate(rows):
                # Some older multi-page tables retained an exact copy of just the
                # second header row. Keep its index for existing search offsets.
                if i >= depth and row and row in rows[1:depth]:
                    continue
                if widths[i] != max_column:
                    layout_issues.append(f"表格第 {i + 1} 行展开后列数不一致，可能缺列或错位")
                    break
    expanded = [
        [grid.get((row, column), "") for column in range(max_column)]
        for row in range(max_row)
    ]
    repaired: list[list[str]] = []
    for row in expanded:
        fixed = _known_subrow_repair(row)
        repaired.extend(fixed if fixed else [row])
    return repaired


def rows_to_markdown(rows: list[list[TableCell]]) -> list[str]:
    lines: list[str] = []
    for cells in expand_rows(rows):
        normalized = [cell.replace("\n", "<br>") for cell in cells]
        lines.append("| " + " | ".join(normalized) + " |")
    return lines


def _cell_html(value: str) -> str:
    """Escape cell text while keeping sub-row breaks as real <br> tags."""
    normalized = _BR_TAG.sub("\n", value)
    return "<br>".join(html_lib.escape(part) for part in normalized.split("\n"))


def rows_to_html(rows: list[list[TableCell]]) -> str:
    """Serialise cells back to a normalised, escaped HTML table."""
    parts = ["<table>"]
    for row in rows:
        parts.append("<tr>")
        for cell in row:
            attrs = ""
            if cell.rowspan > 1:
                attrs += f' rowspan="{cell.rowspan}"'
            if cell.colspan > 1:
                attrs += f' colspan="{cell.colspan}"'
            parts.append(f"<td{attrs}>{_cell_html(cell.text)}</td>")
        parts.append("</tr>")
    parts.append("</table>")
    return "".join(parts)


def markdown_rows_to_html(rows: list[str]) -> str:
    """Build a displayable HTML table from canonical Markdown rows."""
    parts = ["<table>"]
    for index, row in enumerate(rows):
        cells = [cell.strip() for cell in row.strip().strip("|").split("|")]
        parts.append("<tr>")
        for cell in cells:
            tag = "th" if index == 0 else "td"
            parts.append(f"<{tag}>{_cell_html(cell)}</{tag}>")
        parts.append("</tr>")
    parts.append("</table>")
    return "".join(parts)


def header_signature(rows: list[list[TableCell]]) -> str:
    if not rows:
        return ""
    return " | ".join(cell.text for cell in rows[0])


def merge_rows(
    first: list[list[TableCell]],
    second: list[list[TableCell]],
    drop_header: bool = True,
) -> list[list[TableCell]]:
    """Append a continuation table, dropping its repeated header row."""
    if not first:
        return list(second)
    if not second:
        return list(first)
    depth = header_depth(first)
    if drop_header and depth and first[:depth] == second[:depth]:
        return [*first, *second[depth:]]
    return [*first, *second]


def rows_to_text(caption: str | None, rows: list[list[TableCell]]) -> str:
    """Canonical text used for embedding and plain-text fallbacks."""
    markdown = rows_to_markdown(rows)
    if not markdown:
        return ""
    header = markdown[0]
    column_count = max(len([cell for cell in header.split("|") if cell.strip()]), 1)
    divider = "| " + " | ".join(["---"] * column_count) + " |"
    return "\n".join(([caption] if caption else []) + [header, divider, *markdown[1:]])
