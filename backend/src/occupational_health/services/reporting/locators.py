"""Locate a split heading using only the current, masked, completed page."""

from __future__ import annotations

import re

HEADING = re.compile(
    r"(?m)^[ \t]*(?P<loc>(?:[A-Z]\.)?\d+(?:\.\d+){0,5}|第[一二三四五六七八九十百千零\d]+条)"
    r"(?=\s|$)"
)


def _normal(text: str) -> str:
    return re.sub(r"\s+", "", text.translate(str.maketrans("，。；：", ",.;:")))


def evidence_clause(parent: str, excerpt: str, leading: str = "") -> str:
    """Associate a verbatim hit with its own heading, never an earlier sibling."""
    headings = list(HEADING.finditer(parent))
    spans = [(leading, 0)] + [(m["loc"], m.start()) for m in headings]
    key = _normal(excerpt)
    if not key or _normal(parent).count(key) != 1:
        return ""
    for i, (label, start) in enumerate(spans):
        stop = spans[i + 1][1] if i + 1 < len(spans) else len(parent)
        if key in _normal(parent[start:stop]):
            return label
    return ""


def leading_clause(page: str, body: str) -> str:
    """Do not guess by incrementing clause numbers or carrying a heading over a page."""
    if not page or HEADING.match(body.strip()):
        return ""
    first = HEADING.search(body)
    anchor = _normal(body[: first.start()] if first else body)
    if len(anchor) < 12 or _normal(page).count(anchor) != 1:
        return ""
    headings = list(HEADING.finditer(page))
    for i, heading in enumerate(headings):
        end = headings[i + 1].start() if i + 1 < len(headings) else len(page)
        if anchor in _normal(page[heading.end() : end]):
            return heading["loc"]
    return ""
