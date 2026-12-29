"""Read local PDF transcriptions without mutating published chunks or their raw OCR.

A table is identified by PDF bytes, its original page span and the parser's
actual HTML. Keep the local transcription file with the private object store.
"""

from __future__ import annotations

import hashlib
import re
from functools import lru_cache
from pathlib import Path

from occupational_health.core.config import get_settings
from occupational_health.services.extraction.table_html import TableCell, expand_rows
from occupational_health.services.retrieval.table_updates import (
    checked_record,
    manifest,
)
from occupational_health.services.retrieval.table_updates import (
    expected as _expected,
)


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _pdf_matches(path: Path, expected: str) -> bool:
    # Same-length edits can preserve all file timestamps on Windows.
    with path.open("rb") as pdf:
        return hashlib.file_digest(pdf, "sha256").hexdigest() == expected


def _cell(raw: str | list) -> TableCell:
    if isinstance(raw, str):
        return TableCell(raw)
    if not isinstance(raw, list) or len(raw) != 3 or not isinstance(raw[0], str):
        raise ValueError("非法单元格")
    if any(type(n) is not int or not 1 <= n <= 256 for n in raw[1:]):
        raise ValueError("非法合并范围")
    return TableCell(*raw)


def _decode(entry: dict) -> dict:
    start, end = entry["pages"]
    if type(start) is not int or type(end) is not int or not 1 <= start <= end:
        raise ValueError("无效页码")
    if entry.get("non_table") is True:
        if (
            any(
                not isinstance(entry[k], str) or not entry[k].strip()
                for k in ("text", "caption", "note")
            )
            or "rows" in entry
        ):
            raise ValueError("非表格校对记录不完整")
        return entry
    if not isinstance(entry["rows"], list) or not all(
        isinstance(row, list) for row in entry["rows"]
    ):
        raise ValueError("无效行数据")
    rows = [[_cell(c) for c in row] for row in entry["rows"]]
    depth = entry["depth"]
    if type(depth) is not int or not 1 <= depth < len(rows) or not all(rows):
        raise ValueError("表头或数据行不完整")
    if sum(c.rowspan * c.colspan for row in rows for c in row) > 30000:
        raise ValueError("表格过大")
    layout: list[str] = []
    grid = expand_rows(rows, layout_issues=layout)
    if layout or len(grid) != len(rows):
        raise ValueError("行列错位或合并关系不可靠")
    for caution in entry.get("cautions", []):
        if (
            not caution["note"].strip()
            or not caution["rows"]
            or any(type(n) is not int or not depth <= n < len(rows) for n in caution["rows"])
        ):
            raise ValueError("未定位待核行")
    if (
        not isinstance(entry["caption"], str)
        or not entry["note"].strip()
        or not isinstance(entry.get("warn", ""), str)
    ):
        raise ValueError("缺少核对记录")
    return {**entry, "rows": rows}


def table_key(record: dict) -> str:
    digest = _digest((record.get("table_html") or "").encode("utf-8"))
    return f"{record['file_sha256']}:{record['page_start']}:{record.get('page_end')}:{digest}"


@lru_cache(maxsize=2)
def _manifest(content: bytes) -> dict:
    return manifest(content)["tables"]


def _entry(path: Path, key: str, expected: str | None) -> dict | None:
    record = _manifest(path.read_bytes()).get(key)
    if record is None:
        return None
    return _decode(checked_record(key, record, expected)["data"])


def correction(record: dict, *, root: Path | None = None) -> tuple[dict | None, str]:
    """Only a matching local original can authorize the replacement of OCR values."""
    sha = record.get("file_sha256")
    try:
        from occupational_health.services.retrieval.table_updates import binding_digest

        tid = str(record.get("table_id"))
        expected = binding_digest(tid, sha) or _expected().get(tid)
        missing = "已校对的表格与本地记录不匹配，须重新核实原件" if expected else ""
        if not sha or not record.get("table_html") or not record.get("page_start"):
            return None, missing
        root = root or get_settings().storage_root
        index = root / "reviewed_tables.json"
        if not index.is_file():
            return None, missing
        patch = _entry(index, table_key(record), expected)
        if patch is None and expected:
            # A new parser may use a different HTML serialization. Only accept
            # the exact canonical rendition of an independently registered review.
            from occupational_health.services.retrieval.local_reviews import binding_for
            from occupational_health.services.extraction.table_html import rows_to_html

            locator = binding_for(tid, sha, _manifest(index.read_bytes()))
            if (
                locator
                and locator["key"].startswith(sha + ":")
                and locator["pages"] == [record["page_start"], record.get("page_end")]
            ):
                candidate = _entry(index, locator["key"], expected)
                if (
                    candidate
                    and not candidate.get("non_table")
                    and (rows_to_html(candidate["rows"]) == record["table_html"])
                ):
                    patch = candidate
        if patch is None or (patch.get("non_table") and not expected):
            return None, missing
        if not re.fullmatch("[a-f0-9]{64}", sha):
            raise ValueError("文件摘要格式异常")
        original = (root / "objects" / sha[:2] / (sha + ".pdf")).resolve()
        if root.resolve() not in original.parents or not _pdf_matches(original, sha):
            return None, "原件内容变化，暂停采用校对记录"
        return patch, ""
    except FileNotFoundError:
        return None, "无法找到原件或校对记录，暂停采用修订"
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RuntimeError):
        return None, "原件或校对记录校验失败，需重新核实"
