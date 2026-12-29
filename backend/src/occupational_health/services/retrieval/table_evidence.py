"""Shape structured table evidence once for all search consumers."""

from __future__ import annotations

import re
import unicodedata

from sqlalchemy import select

from occupational_health.db.models.content import Chunk
from occupational_health.db.models.documents import Document, DocumentVersion
from occupational_health.domain.enums import DocumentRole, DocumentStatus
from occupational_health.services.extraction.table_html import (
    TableCell,
    canonical_rows,
    expand_rows,
    header_depth,
    parse_html_table,
    rows_to_text,
    suspect_number,
)
from occupational_health.services.masking.service import mask_text
from occupational_health.services.reporting.verified import AMENDMENTS
from occupational_health.services.retrieval.table_corrections import correction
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


def amendment_rows(db, documents, as_of: str = "") -> dict[str, dict[str, str]]:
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
        select(
            Document.standard_no,
            Document.title,
            Chunk.masked_text,
            Chunk.table_id,
            Chunk.table_html,
            Chunk.page_start,
            Chunk.page_end,
            DocumentVersion.content_sha256.label("file_sha256"),
        )
        .select_from(Document)
        .join(Chunk, Chunk.document_id == Document.id)
        .join(DocumentVersion, DocumentVersion.id == Chunk.version_id)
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
    for row in rows.mappings():
        number, title, table_text = row["standard_no"], row["title"], row["masked_text"]
        identifiers = standards.get(_edition(number or standard_number(title) or ""))
        if not identifiers:
            continue
        reviewed = AMENDMENTS.get(row["file_sha256"])
        if reviewed and as_of and as_of < reviewed["effective"]:
            continue
        patch, _ = correction(row)
        if patch:
            table_text = rows_to_text(patch["caption"], patch["rows"])
        if not re.search(r"PC[-_ ]?(?:TWA|STEL)|\bMAC\b", table_text, re.I):
            continue
        if number and re.search(r"第\s*\d+\s*号", number):
            title = number
        if reviewed:
            condition = "已施行，原行不得直接采用" if as_of else "起施行，先核对基准日"
            title = f"{title}（{reviewed['effective']}{condition}）"
        for line in table_text.splitlines():
            if line.startswith("|"):
                for cas in cas_numbers(line):
                    for standard in identifiers:
                        index = amendments.setdefault(standard, {})
                        if title not in index.get(cas, "").split("、"):
                            index[cas] = "、".join(filter(None, [index.get(cas), title]))
    return amendments


_TIME_FIELD = re.compile(r"接触时间|接触时长|工作时间|工时|暴露时间|照射时间")
_MEASURE = re.compile(r"限值|峰值|PC[-_ ]?(?:TWA|STEL)|MAC|OEL|dB|WBGT", re.I)
_BROKEN_HEADER = re.compile(r"【待核|�|□(?![\u4e00-\u9fff])|\(cid:\d+\)|[23](?:[mμu]?g)/m$")
_BROKEN_CONDITION = re.compile(r"【待核|[∞�□？?]|[,，、;；/<>≤≥≠=~～]$|^[-—―…./]*$")


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def _condition_review(
    labels: list[str], columns: list[str], body: list[list[str]], subject: str
) -> list[str]:
    """A lost qualifier invalidates the mapping even if the numbers look plausible."""
    header = "".join(labels)
    measured = [i for i, label in enumerate(columns) if _MEASURE.search(label)]
    times = [i for i, label in enumerate(columns) if _TIME_FIELD.search(label)]
    issues = []
    if times and (measured or _MEASURE.search(subject)):
        values = measured or [i for i in range(len(columns)) if i not in times]
        if any(
            (_BROKEN_CONDITION.search(line[i]) or suspect_number(line[i]))
            and any(line[j] for j in values)
            for i in times
            for line in body
        ):
            issues.append("接触时间或工时条件缺失、截断或疑似 OCR 误识别")
    # A split header can leave a dangling weekly schedule outside any recognised column.
    elif "接触时" in header and any(
        re.search(r"\d+d/(?:w|周),$", cell, re.I) for line in body for cell in line
    ):
        issues.append("周工作天数后的工时条件不完整")
    if "脉冲噪声" in subject:
        for i, field in enumerate(columns):
            if (
                "次" in field
                and "n" in field.lower()
                and any(re.search(r"\d[nN]|[nN]\d|\d[<>≤≥]\d", line[i]) for line in body)
            ):
                issues.append("脉冲次数条件中的变量或比较符号可能丢失")
                break
    if "体力劳动强度" in subject + header:
        # A stray N/IN alongside Roman numerals is ambiguous. Never infer a grade.
        for series in [labels, *zip(*body, strict=True)]:
            grades = set(series)
            if len(grades & {"I", "II", "III", "IV"}) >= 2 and grades & {"N", "IN"}:
                issues.append("体力劳动强度等级含疑似 OCR 误识别，无法确认分档")
                break
    return issues


def _table_review(
    rows: list[list[TableCell]], expanded: list[list[str]], depth: int, caption: str | None
) -> list[str]:
    """Inspect all rows before query-specific previews. Local marks stay cell-scoped."""
    if not depth or len(rows) <= depth or not expanded:
        return ["缺少表头或数据行，无法核实列的含义"]
    issues = []
    labels = [_compact(c.text) for row in rows[:depth] for c in row]
    if not any(labels) or any(
        _BROKEN_HEADER.search(label)
        or label.count("(") > label.count(")")
        or label.count("[") > label.count("]")
        for label in labels
    ):
        issues.append("表头含疑似 OCR 错字、残缺单位或待核标记")
    # Only compare complete paths. Two groups may legitimately share the same subheadings.
    paths = [tuple(map(_compact, path)) for path in zip(*expanded[:depth], strict=True)]
    columns = ["".join(dict.fromkeys(path)) for path in paths]
    fields = ("接触时间", "工作时间", "接触限值", "PC-TWA", "PC-STEL")
    if any(f in "".join(labels) and not any(f in label for label in labels) for f in fields):
        issues.append("工时或限值表头被拆到不同列，条件与数值可能错位")
    # A printed table may put two independent sets of time/limit pairs side by side.
    half = len(paths) // 2
    parallel = (
        half >= 2
        and paths[:half] == paths[half:]
        and any(_TIME_FIELD.search(f) for f in columns[:half])
        and any(_MEASURE.search(f) for f in columns[:half])
    )
    # Full-width footnotes are not exposure conditions.
    body = [
        [_compact(cell) for cell in line]
        for line in expanded[depth:]
        if not re.match(r"^注[：:\s\d]", line[0])
    ]
    if parallel:
        paths, columns = paths[:half], columns[:half]
        body = [part for line in body for part in (line[:half], line[half:]) if any(part)]
    if any(
        path in paths[:i] and (_MEASURE.search(columns[i]) or _TIME_FIELD.search(columns[i]))
        for i, path in enumerate(paths)
    ):
        issues.append("工时或限值列重复，无法区分各列的适用条件")
    issues.extend(_condition_review(labels, columns, body, _compact(caption or "")))
    return issues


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

    patch, patch_error = correction(record)
    if patch and patch.get("non_table"):
        # Keep the original parent id and OCR intact. Expose the checked prose
        # consistently to search, exact-match filters, audits and rereading.
        note = patch["note"] + ("。" + patch["warn"] if patch.get("warn") else "")
        return {
            "id": record.get("table_id"),
            "non_table": True,
            "caption": expose(patch["caption"]),
            "markdown": expose(patch["text"]),
            "correction": {"note": expose(note), "pages": patch["pages"], "non_table": True},
            "rows": [],
            "needs_review": False,
            "review_reasons": [],
            "row_amendments": [],
        }
    rows = (
        patch["rows"] if patch else canonical_rows(parse_html_table(record.get("table_html") or ""))
    )
    if patch:
        # Child offsets refer to the old OCR row layout. Re-match the corrected grid.
        offsets = None
        rows = [list(row) for row in rows]
    if not include_raw:
        rows = [[TableCell(expose(c.text), c.rowspan, c.colspan) for c in row] for row in rows]
    notices = []
    depth = patch["depth"] if patch else header_depth(rows)
    if patch:
        for caution in patch.get("cautions", []):
            for n in caution["rows"]:
                # Mark the row in every representation, including clipboard text.
                cell = rows[n][-1]
                rows[n][-1] = TableCell(
                    cell.text + " 【待核本行】" + expose(caution["note"]),
                    cell.rowspan,
                    cell.colspan,
                )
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
    review_reasons: list[str] = [patch_error] if patch_error else []
    if patch and patch.get("warn"):
        review_reasons.append(expose(patch["warn"]))
    expanded = expand_rows(rows, layout_issues=review_reasons)
    caption = expose(patch["caption"] if patch else record.get("section_title"))
    review_reasons.extend(_table_review(rows, expanded, depth, caption))
    match_range = None
    if offsets and offsets.get("row_start") and offsets.get("row_end"):
        match_range = [offsets["row_start"], offsets["row_end"]]
    payload = {
        "id": record.get("table_id") or "",
        "caption": caption,
        "header": header if patch else expose(record.get("table_header")),
        "header_rows": depth,
        **(
            {"correction": {"note": expose(patch["note"]), "pages": patch["pages"]}}
            if patch
            else {}
        ),
        "row_amendments": notices,
        "matched_row_range": match_range,
        "markdown": rows_to_text(caption, rows),
        "review_reasons": review_reasons,
        "needs_review": bool(review_reasons)
        or any("【待核" in cell.text for row in rows for cell in row),
        "total_rows": len(expanded),
        "row_count": len(expanded),
        "column_count": max((len(row) for row in expanded), default=0),
        "row_range": [1, len(expanded)]
        if patch
        else [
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
    if patch and patch.get("usage"):
        usage = expose(patch["usage"])
        payload["correction"]["note"] += "。使用限制。" + usage
        payload["markdown"] += "\n\n使用限制。" + usage
        payload["usage"] = usage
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
