"""Shape structured table evidence once for all search consumers."""

from __future__ import annotations

import re

from sqlalchemy import select

from occupational_health.db.models.content import Chunk
from occupational_health.db.models.documents import Document
from occupational_health.domain.enums import DocumentRole, DocumentStatus
from occupational_health.services.extraction.table_html import (
    TableCell,
    canonical_rows,
    expand_rows,
    header_depth,
    parse_html_table,
    rows_to_text,
)
from occupational_health.services.masking.service import mask_text
from occupational_health.services.retrieval.table_matching import matched_rows
from occupational_health.services.retrieval.terms import (
    cas_numbers,
    standard_number,
    standard_parts,
)


def _edition(identifier: str) -> str:
    # 主文只认同一分册、同一版次。修改单序号不是年份的一部分。
    number = standard_number(identifier)
    if not number:
        return ""
    base, year = standard_parts(number)
    return f"{base}-{year}" if year else ""


def amendment_rows(db, documents) -> dict[str, dict[str, str]]:
    """Require the same standard, year and exact CAS in a published correction table."""
    standards = {}
    for doc in documents:
        number = doc.standard_no or standard_number(doc.title)
        if (
            number
            and re.search(r"[-‐‑‒–—−－]\s*\d{4}$", number)
            and doc.document_role == DocumentRole.MAIN
        ):
            if edition := _edition(number):
                standards.setdefault(edition, set()).add(number)
    amendments: dict[str, dict[str, str]] = {}
    if not standards:
        return amendments
    rows = db.execute(
        select(Document.standard_no, Document.title, Chunk.masked_text)
        .join(Chunk, Chunk.document_id == Document.id)
        .where(
            Document.document_role.in_([DocumentRole.AMENDMENT, DocumentRole.CORRIGENDUM]),
            Document.lifecycle_status == "current",
            Document.status == DocumentStatus.SEARCHABLE,
            Document.current_version_id == Chunk.version_id,
            Document.active_pipeline_revision == Chunk.pipeline_revision,
            Chunk.index_visible.is_(True),
            Chunk.block_type == "table",
            Chunk.chunk_role != "child",
        )
        .order_by(Document.title, Chunk.ordinal)
    )
    for number, title, table_text in rows:
        identifiers = standards.get(_edition(number or standard_number(title) or ""))
        if not identifiers or not re.search(r"PC[-_ ]?(?:TWA|STEL)|\bMAC\b", table_text, re.I):
            continue
        if number and re.search(r"第\s*\d+\s*号", number):
            title = number
        for line in table_text.splitlines():
            if line.startswith("|"):
                for cas in cas_numbers(line):
                    for standard in identifiers:
                        index = amendments.setdefault(standard, {})
                        if title not in index.get(cas, "").split("、"):
                            index[cas] = "、".join(filter(None, [index.get(cas), title]))
    return amendments


def table_payload(
    record: dict,
    offsets: dict | None = None,
    include_raw: bool = False,
    amendments: dict[str, str] | None = None,
    *,
    query: str = "",
) -> dict:
    """One set of cells drives the web table, clipboard, plain text and MCP."""

    def expose(value):
        return value if include_raw or not value else mask_text(value)[0]

    rows = canonical_rows(parse_html_table(record.get("table_html") or ""))
    if not include_raw:
        rows = [[TableCell(expose(c.text), c.rowspan, c.colspan) for c in row] for row in rows]
    notices = []
    depth = header_depth(rows)
    header = " ".join(cell.text for row in rows[:depth] for cell in row)
    if amendments and re.search(r"PC[-_ ]?(?:TWA|STEL)|\bMAC\b", header, re.I):
        for row in rows[depth:]:
            for cas in cas_numbers(" | ".join(c.text for c in row)):
                if cas in amendments and row:
                    title = amendments[cas]
                    notices.append({"row_key": cas, "document": title})
                    last = row[-1]
                    row[-1] = TableCell(
                        f"{last.text} 【涉及修改单或勘误，请核对《{title}》】",
                        last.rowspan,
                        last.colspan,
                    )
    expanded = expand_rows(rows)
    caption = expose(record.get("section_title"))
    match_range = None
    if offsets and offsets.get("row_start") and offsets.get("row_end"):
        match_range = [offsets["row_start"], offsets["row_end"]]
    payload = {
        "id": record.get("table_id") or "",
        "caption": caption,
        "header": expose(record.get("table_header")),
        "header_rows": header_depth(rows),
        "row_amendments": notices,
        "matched_row_range": match_range,
        "markdown": rows_to_text(caption, rows),
        "needs_review": any("【待核" in cell.text for row in rows for cell in row),
        "total_rows": len(expanded),
        "row_count": len(expanded),
        "column_count": max((len(row) for row in expanded), default=0),
        "row_range": [
            (record.get("page_offsets") or {}).get("row_start") or 1,
            (record.get("page_offsets") or {}).get("row_end") or len(expanded),
        ],
        "rows": [
            [{"text": cell.text, "rowspan": cell.rowspan, "colspan": cell.colspan} for cell in row]
            for row in rows
        ],
    }
    if query:
        payload["matched_row_indices"] = matched_rows(payload, query, expanded, depth)
    return payload


_LIMIT_FIELD = re.compile(r"(?<![a-z])(?:PC[-_ ]?(?:TWA|STEL)|MAC)(?![a-z])", re.I)


def _limit_fields(text: str) -> set[str]:
    return {re.sub(r"[-_ ]", "", match.upper()) for match in _LIMIT_FIELD.findall(text)}


def flag_unversioned_limits(items: list[dict]) -> None:
    """A matching correction is a reason to verify an unsourced quote, not proof it applies."""
    corrections = []
    for item in items:
        if (
            item.get("document_role") in {"amendment", "corrigendum"}
            and item.get("lifecycle_status") == "current"
            and item.get("kind") == "table"
        ):
            fields = _limit_fields(item["text"])
            for line in item["text"].splitlines():
                if line.startswith("|"):
                    for number in cas_numbers(line):
                        corrections.append((number, fields, item["document_name"]))
    if not corrections:
        return
    for item in items:
        if (
            item.get("standard_no")
            or item.get("document_role") != "main"
            or item["kind"] != "chunk"
        ):
            continue
        for key in ("text", "clause_context"):
            body = item.get(key)
            if not body:
                continue
            # Keep the notice in the same sentence, including when a heading precedes it.
            parts = re.split(r"(?<=[。！？\n])", body)
            for i, sentence in enumerate(parts):
                numbers = set(cas_numbers(sentence))
                if not numbers:
                    continue
                cited_fields = _limit_fields(sentence)
                for number, fields, title in corrections:
                    if number in numbers and fields.intersection(cited_fields):
                        note = f"【待核，本句未注明标准版本，请核对修改单或勘误《{title}》】"
                        parts[i] = note + sentence
                        break
            item[key] = "".join(parts)
