"""Reconcile noisy inline units and line breaks against the source PDF, never a lookup table."""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import replace

from occupational_health.services.extraction.pdf_reader import layout

from occupational_health.services.extraction.latex import normalize_units
from occupational_health.services.extraction.table_html import (
    TableCell,
    header_depth,
    parse_html_table,
    rows_to_html,
    rows_to_text,
)

_LOGGER = logging.getLogger(__name__)
_SYMBOLS = str.maketrans("‐‑–—―−－", "-------")
_VALUE = re.compile(r"(?:\d+(?:\.\d+)?|-)")
_UNIT_NOISE = re.compile(r"([≤≥<>]\s*\d+(?:\.\d+)?)\s*~?[lI1]\s+([a-zA-Z℃μ]+)(?=[\u4e00-\u9fff])")


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "").translate(_SYMBOLS)


def verify_inline_units(text: str, source: str) -> str:
    """Require both neighbouring anchors including the comparator, number and exact unit."""
    compact = _norm(source)

    def check(match: re.Match) -> str:
        left = (
            _norm(text[: match.start()]).replace("_", "").replace(")", "）").replace("(", "（")[-6:]
        )
        right = _norm(text[match.end() :])[:6]
        corrected = f"{match[1]} {match[2]}"
        if min(len(left), len(right)) >= 4 and compact.count(left + _norm(corrected) + right) == 1:
            return corrected
        return match[0]

    return _UNIT_NOISE.sub(check, text)


def _row_key(row: list[str]) -> tuple[str, str]:
    return _norm(row[0]), _norm(row[1])


def _restore_shared_identifiers(row: list[TableCell], native: list[str]) -> list[TableCell]:
    """A single value can cover multiple identifiers. Verify the entire numeric grid first."""
    for i, cell in enumerate(row):
        value = _norm(cell.text)
        if value.count("-") < 4 or value != _norm(native[i]):
            continue
        # PDF line wrapping can split a single CAS number. A break between two complete
        # identifiers, or an explicit separator, is sufficient to restore a boundary.
        source = re.sub(
            r"(-\d\d-\d)\s+(?=\d{2,7}-\d\d-\d)",
            r"\1;",
            native[i].translate(_SYMBOLS),
        )
        parts = [v for v in re.split(r"(?<=[;；])", _norm(source)) if v]
        if len(parts) < 2 or not all(
            re.fullmatch(r"\d{2,7}-\d\d-\d(?:[（(][^（）()]*[）)])*[;；]?", v) for v in parts
        ):
            continue
        if not any(_VALUE.fullmatch(c.text) and c.text != "-" for c in row[i + 1 :]):
            continue
        for other, original in zip(row[i + 1 :], native[i + 1 :], strict=True):
            parsed = _norm(other.text)
            actual = _norm(original)
            if _VALUE.fullmatch(parsed) or _VALUE.fullmatch(actual):
                if parsed != actual or len(original.strip().splitlines()) != 1:
                    return row
        repaired = list(row)
        repaired[i] = replace(cell, text="\n".join(parts))
        return repaired
    return row


def restore_breaks(rows: list[list[TableCell]], native: list[list[str]]) -> list[list[TableCell]]:
    """Recover breaks only for a unique serial/name match and identical cell contents."""
    candidates = [row for row in native if len(row) > 1 and _norm(row[0]).isdigit()]
    counts = Counter(_row_key(r) for r in candidates)
    by_key = {_row_key(r): r for r in candidates if counts[_row_key(r)] == 1}
    output = []
    for row in rows:
        original = by_key.get(_row_key([c.text for c in row])) if len(row) > 1 else None
        if not original or len(row) != len(original) or any(c.colspan != 1 for c in row):
            output.append(row)
            continue
        # Require evidence of independent numeric tiers, not a wrapped sentence.
        parts = [(value or "").splitlines() for value in original]
        tiers = max(
            (
                len(lines)
                for lines in parts
                if len(lines) > 1
                and all(_VALUE.fullmatch(_norm(v)) for v in lines)
                and any(_norm(v) != "-" for v in lines)
            ),
            default=0,
        )
        # Reject the whole repair if a numeric column differs. Restoring just the dash
        # column would erase the visual cue for a glued value in an adjacent column.
        conflicts = any(
            len(lines) >= 2
            and all(_VALUE.fullmatch(_norm(v)) for v in lines)
            and _norm(row[i].text) != _norm(original[i])
            for i, lines in enumerate(parts)
        )
        if tiers < 2 and not conflicts:
            output.append(_restore_shared_identifiers(row, original))
            continue
        if len(parts[1]) < tiers or conflicts:
            output.append(row)
            continue
        restored = list(row)
        for i, (cell, lines) in enumerate(zip(row, parts, strict=True)):
            if len(lines) < tiers or _norm(cell.text) != _norm(original[i]):
                continue
            if i in (1, 2, 3) or all(_VALUE.fullmatch(_norm(v)) for v in lines):
                prefix = "".join(v.strip() for v in lines[:-tiers])
                values = [v.strip() for v in lines[-tiers:]]
                if prefix:
                    values.insert(0, prefix)
                restored[i] = replace(cell, text="\n".join(values))
        output.append(restored)
    return output


def _native_cells(page) -> list[list[str]]:
    # Table.extract may place a subscript on a line of its own. Use the text layer's
    # reading order inside the detected cell rectangles.
    return [
        [page.crop(box).extract_text().strip() if box else "" for box in row.cells]
        for table in page.find_tables()
        for row in table.rows
    ]


def restore_header_units(
    rows: list[list[TableCell]], native: list[list[str]]
) -> list[list[TableCell]]:
    if not rows or not native:
        return rows
    header = list(rows[0])
    for i, cell in enumerate(header):
        # A displaced exponent can be moved only when this very column in the
        # matching PDF header contains the same unit and exponent in normal order.
        match = re.fullmatch(r"(.+?)([23])((?:[mμu]?g)/m)", _norm(cell.text))
        if not match:
            continue
        expected = match[1] + match[3] + match[2]
        source_column = sum(c.colspan for c in header[:i])
        matches = [
            r
            for r in native
            if len(r) > source_column
            and _norm(r[0]) == _norm(header[0].text)
            and _norm(r[source_column]) == expected
        ]
        if len(matches) == 1:
            header[i] = replace(cell, text=normalize_units(expected))
    return [header, *rows[1:]]


def _needs_native(rows: list[list[TableCell]]) -> bool:
    header = " ".join(c.text for row in rows[: header_depth(rows)] for c in row)
    return bool(
        re.search(r"PC[-_ ]?(TWA|STEL)|MAC|限值|OEL", header, re.I)
        and (
            re.search(r"[23](?:[mμu]?g)/m", header)
            or any(
                re.fullmatch(r"[-—―]{2,}|(?:\d+\.){2,}\d+", c.text) or _norm(c.text).count("-") >= 4
                for row in rows
                for c in row
            )
        )
    )


def reconcile_pdf(path, pages) -> None:
    """Run before joining tables across pages so row identities stay page-local."""
    with layout(path) as doc:
        pdf = doc.pages
        for number, parsed in pages.items():
            if parsed.used_ocr or not 1 <= number <= len(pdf):
                continue
            page = pdf[number - 1]
            native = None
            for idx, segment in enumerate(parsed.segments):
                if segment.kind == "text" and _UNIT_NOISE.search(segment.text):
                    text = verify_inline_units(segment.text, page.extract_text())
                    parsed.segments[idx] = replace(segment, text=text)
                if segment.kind != "table" or not segment.html:
                    continue
                rows = parse_html_table(segment.html)
                if not _needs_native(rows):
                    continue
                if native is None:
                    try:
                        native = _native_cells(page)
                    except Exception:
                        _LOGGER.warning("无法核对第 %s 页表格，保留待核标记", number)
                        native = []
                restored = restore_breaks(restore_header_units(rows, native), native)
                if rows != restored:
                    parsed.segments[idx] = replace(
                        segment,
                        html=rows_to_html(restored),
                        text=rows_to_text(segment.section_title, restored),
                    )
