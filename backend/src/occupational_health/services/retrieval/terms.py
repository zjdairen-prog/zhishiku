from __future__ import annotations

import re

CAS = re.compile(r"\bCAS\s*[\-: ]?\s*\d{1,7}[\-]\d{2}[\-]\d\b", re.IGNORECASE)
STANDARD = re.compile(
    r"\b(?:GB|GBZ|GB/T|GBZ/T|WS|AQ|AQ/T)\s*\d+(?:\.\d+)?(?:[—\-–]\d{4})?\b"
)
PC_TWA = re.compile(r"\bPC[-_ ]?TWA\b", re.IGNORECASE)
_WHITESPACE = re.compile(r"\s+")


def extract_exact_terms(query: str) -> list[str]:
    terms = []
    for match in CAS.finditer(query):
        terms.append(match.group(0).upper())
    for match in STANDARD.finditer(query):
        terms.append(match.group(0).upper())
    for _match in PC_TWA.finditer(query):
        terms.append("PC-TWA")
    return list(dict.fromkeys(terms))


def verbatim_coverage(query: str, text: str, size: int = 6) -> float:
    """查询与正文的逐字重合比例（忽略空白），用于整句粘贴检索的加权。

    MinerU 会在数字与单位之间补空格（"5 ℃"），用户复制/输入时通常没有，
    所以比较前先把空白去掉。用字符 n-gram 而不是整句匹配：正文常有
    "应按照 GBZ 159 规定" 这类与查询措辞不同的地方，n-gram 仍然能命中。
    """
    compact_query = _WHITESPACE.sub("", query)
    compact_text = _WHITESPACE.sub("", text)
    if len(compact_query) < size or not compact_text:
        return 0.0
    grams = {compact_query[index : index + size] for index in range(len(compact_query) - size + 1)}
    if not grams:
        return 0.0
    hits = sum(1 for gram in grams if gram in compact_text)
    return hits / len(grams)
