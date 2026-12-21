"""Use the same row selection in web search and MCP, including legacy payloads."""

from __future__ import annotations

import re

from occupational_health.services.retrieval.terms import LIMIT, cas_numbers, limit_subject

_QUERY_TERM_RE = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*")
_QUERY_STOPWORDS = {
    "请问",
    "请查询",
    "查询",
    "检索",
    "知识库中",
    "知识库",
    "职业",
    "health",
    "的是多少",
    "是多少",
    "的是",
    "相关",
    "要求",
    "规定",
    "多少",
    "什么",
    "怎么",
    "如何",
    "请",
    "的",
}


def _query_terms(query: str) -> list[str]:
    normalized = (query or "").casefold()
    for stopword in sorted(_QUERY_STOPWORDS, key=len, reverse=True):
        normalized = normalized.replace(stopword, " ")
    terms: list[str] = []
    for match in _QUERY_TERM_RE.findall(normalized):
        term = match.strip()
        if len(term) < 1 or term in _QUERY_STOPWORDS:
            continue
        if term not in terms:
            terms.append(term)
    return terms


def matched_rows(table: dict, query: str, expanded: list, depth: int) -> list[int]:
    numbers = set(cas_numbers(query))
    subject = limit_subject(query)
    terms = [term for term in _query_terms(query) if not LIMIT.fullmatch(term)]
    if subject and subject not in terms:
        terms.insert(0, subject)
    matches = []
    window = table.get("matched_row_range")
    for index in range(depth, len(expanded)):
        row = expanded[index]
        cells = [line.strip().casefold() for cell in row for line in str(cell).splitlines()]
        body = " ".join(cells)
        if numbers:
            score = 100 if numbers.intersection(cas_numbers(body)) else 0
        else:
            score = max(
                (
                    40 + min(20, len(term))
                    if term in cells
                    else min(20, len(term))
                    if term in body
                    else 0
                    for term in terms
                ),
                default=0,
            )
            # A long natural-language question may contain the entire name as one
            # short substring. Prefer it over isolated digits in a footnote.
            for cell in cells:
                if 2 <= len(cell) <= 30 and re.search(r"[\u4e00-\u9fff]", cell) and cell in query:
                    score = max(score, 30 + min(10, len(cell)))
        in_window = bool(window and window[0] <= index <= window[1])
        if score:
            matches.append((score, in_window, -index))
    if matches:
        top = max(matches)[0]
        return [-i for score, _, i in sorted(matches, reverse=True) if score == top]
    if window and not numbers:
        return list(range(max(depth, window[0]), min(len(expanded), window[1] + 1)))
    return []
