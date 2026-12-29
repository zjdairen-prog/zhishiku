"""Combine ranked lists without equating RRF scores from different queries."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from itertools import zip_longest
from pathlib import Path

from occupational_health.services.retrieval.engineering import engineering_task
from occupational_health.services.retrieval.table_updates import public_base
from occupational_health.services.retrieval.methods import analyte
from occupational_health.services.retrieval.support import (
    method_passage,
    passage_requirements,
    supports,
)
from occupational_health.services.retrieval.terms import (
    LIMIT,
    STANDARD,
    cas_numbers,
    limit_subject,
    standard_matches,
    standard_number,
    standard_parts,
)


# Pin provenance only among otherwise indistinguishable, same-page copies.
# File hashes were checked against the listed official attachments.
_OFFICIAL_COPIES = frozenset(
    ()
    if public_base()
    else json.loads(Path(__file__).with_name("official_copies.json").read_bytes())
)


def _edition(item: dict) -> tuple:
    """Only collapse copies of an identifiable, same-edition primary standard."""
    fallback = ("document", item["document_id"])
    if item.get("document_role", "main") != "main":
        return fallback
    # A common filename-only spelling is GBZ-188-2025_*.pdf.
    title = re.sub(
        r"\b(GBZ?|WS|AQ|DL|KA)-(?=\d)", r"\1 ", item.get("document_name", ""), flags=re.I
    )
    identifier = standard_number(item.get("standard_no") or title)
    if not identifier:
        return fallback
    base, year = standard_parts(identifier)
    if not year:
        return fallback
    return base, year, item.get("lifecycle_status", "current")


def distinct_passages(ranked: list[tuple]) -> list[tuple]:
    """Preserve separate revisions, corrections, short equations and table windows."""
    seen = {}
    bodies = set()
    preferred, repeated = [], []
    for entry in ranked:
        _, item, record, _ = entry
        if record["block_type"] != "text":
            preferred.append(entry)
            continue
        text = re.sub(r"\s+", "", item["text"])
        key = (_edition(item), text, item["page_start"], item["page_end"])
        if key in seen:
            group, index = seen[key]
            if (
                record.get("file_sha256") in _OFFICIAL_COPIES
                and group[index][2].get("file_sha256") not in _OFFICIAL_COPIES
                and item["document_id"] != group[index][1]["document_id"]
            ):
                group[index] = entry
            continue
        # Identical prose in different standards still has distinct provenance.
        # Defer the other sources rather than discarding a valid citation.
        group = repeated if len(text) >= 30 and text in bodies else preferred
        seen[key] = (group, len(group))
        group.append(entry)
        bodies.add(text)
    return [*preferred, *repeated]


def _passage_key(item: dict) -> tuple:
    if item.get("table"):
        return ("table", item.get("parent_chunk_id") or item["chunk_id"])
    return (_edition(item), re.sub(r"\s+", "", item["text"]), item["page_start"], item["page_end"])


def _limit_row(hit: dict, subject: str, focus: str) -> bool:
    """A keyword fallback window alone is not a substance-specific table hit."""
    table = hit.get("table") or {}
    rows = table.get("rows", [])
    header = " ".join(cell["text"] for row in rows[: table.get("header_rows") or 1] for cell in row)
    # Some extracted headers join the field and unit, e.g. "PC-TWAmg/m³".
    header = re.sub(r"(?i)(TWA|STEL|MAC|OELs?)(?=(?:mg|μg|ppm))", r"\1 ", header)
    if not LIMIT.search(header) and not LIMIT.search(table.get("caption") or ""):
        return False
    if re.search("参考接触浓度|实测浓度|限值比值|生物监测|生物限值|起草单位", header):
        return False
    if not re.search(r"pc[-_ ]?(twa|stel)|\bmac\b|oels?|mg/m|纤维", header, re.I):
        return False
    requested = re.search(r"pc[-_ ]?(twa|stel)|\bmac\b", focus, re.I)
    if requested:
        column = requested[1] or "mac"
        table_fields = re.sub(r"[-_\s]", "", header).casefold()
        if column.casefold() not in table_fields:
            explicit_fields = re.search("pctwa|pcstel|mac", table_fields)
            if explicit_fields or not re.search("oels?|职业接触限值", table_fields):
                return False
    if cas_numbers(subject):
        return any(
            subject in cas_numbers(cell["text"])
            for index in table.get("matched_row_indices", [])
            if 0 <= index < len(rows)
            for cell in rows[index]
        )
    return any(
        re.split(r"[(（]", re.sub(r"\s+", "", line).casefold(), maxsplit=1)[0] == subject
        for index in table.get("matched_row_indices", [])
        if 0 <= index < len(rows)
        for cell in rows[index]
        for line in cell["text"].splitlines()
    )


def _eligible(focus: str, candidates: list[dict], original: list[dict]) -> list[dict]:
    """Similarity alone cannot stand in for the requested substance or correction."""
    name = analyte(focus) if focus.startswith("空气中") else ""
    subject = limit_subject(focus) if "噪声" not in focus else ""
    requirements = passage_requirements(focus)
    task = engineering_task(focus)

    def matches(hit: dict, *, context: bool = False) -> bool:
        check = hit.get("version_check") or {}
        if check.get("status") == "excluded":
            return False
        if hit.get("document_role") == "main" and any(
            change["active"]
            and change["medium"] == "空气"
            and (change["subject"] == subject or change.get("cas") in cas_numbers(focus))
            for change in check.get("changes", [])
        ):
            return False
        if STANDARD.search(focus) and not standard_matches(focus, hit.get("standard_no")):
            return False
        if codes := cas_numbers(focus):
            return _limit_row(hit, codes[0], focus)
        if "修改单" in focus and hit.get("document_role") != "amendment":
            return False
        if task:
            excerpt = hit.get("clause_context") if context else hit["text"]
            return task.source(hit.get("document_name", "")) and task.supports(excerpt or "")
        if name:
            return method_passage(name, hit)
        if subject in {"高温", "紫外辐射", "微波辐射", "激光辐射", "粉尘"}:
            code = "GBZ 2.1" if subject == "粉尘" else "GBZ 2.2"
            return standard_matches(code, hit.get("standard_no")) and supports(
                hit, (subject, "限值|wbgt|pc-twa"), context=context
            )
        if (
            "噪声" in focus
            and "测量方法" in focus
            and not standard_matches("GBZ/T 189.8", hit.get("standard_no"))
        ):
            return False
        if subject:
            return _limit_row(hit, subject, focus)
        # A separately indexed equation has its caption in clause_context.
        # Treat that attached caption as part of the equation itself.
        if "公式" in focus and re.search(r"[=＝]", hit["text"]):
            return supports(hit, requirements) or supports(hit, requirements, context=True)
        return not requirements or supports(hit, requirements, context=context)

    # The original wording can have a better direct passage. A generic
    # heading with the topic only in neighbouring text must not displace it.
    matching = [hit for hit in candidates if matches(hit)]
    if "听力保护计划" in focus:
        matching.sort(key=lambda hit: "建立听力保护计划" not in hit["text"])
    if not matching and (name or subject or requirements or task):
        matching = [hit for hit in original if matches(hit)]
    if not matching and (task or (requirements and not name and not subject)):
        matching = [hit for hit in [*candidates, *original] if matches(hit, context=True)]
    return matching


def combine(
    original: list[dict],
    branches: list[tuple[str, list[dict]]],
    top_k: int,
    recover: Callable[[str], list[dict]] | None = None,
) -> list[dict]:
    """Reserve each focus a turn, then include the original and interleave alternatives."""
    chosen = []
    for focus, hits in branches:
        evidence = _eligible(focus, hits, original)
        if not evidence and recover:
            # A rewritten query must pass the *original* evidence checks.
            evidence = _eligible(focus, recover(focus), [])
        chosen.append((focus, evidence))
    branches = chosen
    selected: dict[tuple, dict] = {}

    def add(hit: dict, focus: str = "") -> None:
        key = _passage_key(hit)
        if key not in selected:
            if len(selected) >= top_k:
                return
            selected[key] = hit
        current = selected[key]
        if not focus:
            return
        labels = current.setdefault("evidence_queries", [])
        if focus not in labels:
            labels.append(focus)
        # Same parent, different matched rows. Never transfer a row index to
        # another table, or replace the first subject with the second.
        if current is not hit and current.get("table") and hit.get("table"):
            tab = current["table"]
            indices = tab.get("matched_row_indices", [])
            other = hit["table"].get("matched_row_indices", [])
            tab["matched_row_indices"] = list(dict.fromkeys([*indices, *other]))

    for focus, hits in branches:
        if hits:
            add(hits[0], focus)
    queues = [original, *(hits[1:] for _, hits in branches)]
    labels = ["", *(focus for focus, _ in branches)]
    for group in zip_longest(*queues):
        if len(selected) == top_k:
            break
        for label, hit in zip(labels, group, strict=True):
            if hit:
                add(hit, label)
            if len(selected) == top_k:
                break
    return list(selected.values())
