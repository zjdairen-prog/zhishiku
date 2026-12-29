from __future__ import annotations

import re

_DASH = r"[-‐‑‒–—−－]"
CAS = re.compile(
    rf"(?<![0-9-])(?:CAS(?:\s*(?:号|NO\.?))?\s*[:：-]?\s*)?"
    rf"(\d{{2,7}})\s*{_DASH}\s*(\d{{2}})\s*{_DASH}\s*(\d)(?![0-9-])",
    re.IGNORECASE,
)
STANDARD = re.compile(
    rf"(?<![A-Z])(?:GBZ?|WS|AQ|DL|HJ|KA|MT|JGJ|YY|HG|JB|DB\d{{2}})"
    rf"(?:[ \t]*[/／_-]?[ \t]*T)?"
    rf"[ \t]*\d+(?:\.\d+)?(?:[ \t]*{_DASH}[ \t]*\d{{4}})?(?!\d)",
    re.I,
)
PC_TWA = re.compile(r"(?<![a-z])PC[-_ ]?TWA(?![a-z])", re.IGNORECASE)
LIMIT = re.compile(
    r"限值|(?:最高)?容许浓度|接触浓度|最高容许|超限倍数|"
    r"(?<![a-z])(?:PC[-_ ]?(?:TWA|STEL)|MAC|OELs?)(?![a-z])",
    re.I,
)
_DRAFTING = re.compile(r"起草单位|起草人|主要编制单位|主要编制人")
_WHITESPACE = re.compile(r"\s+")
_COLUMN_QUESTION = re.compile(
    r"(?:应当|应|要|需|该|是|在|对应|查|看|对照|参照|核对|找|用|位于|选|取|指|表中)*"
    r"哪(?:一|个|条|几)?(?:行|列|项|条|格|个值|张表|个表)(?:中|里|的值)?"
)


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


def cas_numbers(text: str) -> list[str]:
    return list(dict.fromkeys("-".join(match.groups()) for match in CAS.finditer(text)))


def standard_number(title: str) -> str | None:
    """Only use an explicit, unambiguous identifier. Do not infer from citations."""
    values = {m.group() for m in STANDARD.finditer(title or "")}
    value = next(iter(values)) if len(values) == 1 else None
    return value if value and len(value) <= 120 else None


def standard_parts(value: str) -> tuple[str, str]:
    """Normalize /T in filenames, preserving the part, edition and mandatory status."""
    value = _WHITESPACE.sub("", value).upper()
    value = re.sub(r"(?<!M)[/／_-]?T(?=\d)", "/T", value)
    base, _, year = re.sub(_DASH, "-", value).partition("-")
    return base, year


def standard_matches(query: str, identifier: str | None) -> bool:
    number = standard_number(identifier or "")
    if not number:
        return False

    base, year = standard_parts(number)
    for match in STANDARD.finditer(query):
        requested, edition = standard_parts(match[0])
        if requested == base and (not edition or edition == year):
            return True
    return False


def clause_number(query: str) -> str:
    """Only resolve dotted clauses in an explicit standard lookup, not decimal values."""
    if not STANDARD.search(query):
        return ""
    match = re.search(
        r"(?:^|\s|第)(\d+(?:\.\d+){1,4})(?=条|款|节|\s|$)(?!\s*(?:mg|mL|ppm|dB|%|℃))",
        STANDARD.sub(" ", query),
        re.I,
    )
    return match[1] if match else ""


def limit_subject(query: str) -> str:
    if not LIMIT.search(query) or CAS.search(query):
        return ""
    # A field locator can be longer than the analyte, e.g. “铅的 PC-TWA 应对照哪一行”.
    query = _COLUMN_QUESTION.sub(" ", query)
    text = LIMIT.sub(" ", STANDARD.sub(" ", query))
    # Keep the analyte after an exposure verb, even when the job title is longer.
    # Do not split column names such as 短时间接触 or 职业接触.
    text = re.sub(
        r"^.*?(?:(?<!职业)(?<!时间)接触(?:到)?|暴露于)(?:的)?(?=\s*[\u4e00-\u9fffA-Za-z])",
        "",
        text,
    )
    text = re.sub(
        r"(?:第\s*[一二三四五六七八九十\d]+\s*号)?修改单|勘误|职业接触|工作场所|"
        r"时间加权平均|短时间接触|请问|查询|是多少|多少|是什么|分别|现在|请查|的|为|和|及|"
        r"表(?:中|里|内)|表$|[？?，,：:。]",
        " ",
        text,
    )
    return max(text.split(), key=len, default="").casefold()


def evidence_weight(query: str, text: str, is_table: bool, settings) -> float:
    compact = re.sub(r"\s+", "", query)
    coverage = (
        0.0
        if getattr(settings, "skip_short_query_boost", False) and len(compact) <= 12
        else verbatim_coverage(query, text)
    )
    weight = 1 + 4 * coverage
    requested = cas_numbers(query)
    if requested:
        present = set(cas_numbers(text))
        weight *= 10 if present.intersection(requested) else 0.1
    if is_table:
        # 数据行里出现「某物质接触限值」项目名称，不代表这张表列出了限值。
        header = next((line for line in text.splitlines() if "|" in line), "")
        limit_table = bool(
            LIMIT.search(header)
            or re.search(r"PC[-_ ]?(?:TWA|STEL)|\bMAC\b|OELs?", text[:400], re.I)
        )
        field = re.search(r"PC[-_ ]?(?:TWA|STEL)|(?<![a-z])MAC(?![a-z])", query, re.I)
        if field:
            normalized = re.sub(r"[ _-]", "", field[0]).upper()
            if normalized in re.sub(r"[ _-]", "", text[:400]).upper():
                weight *= 2.5
        if limit_table and (requested or LIMIT.search(query)):
            subject = limit_subject(query)
            cells = [c.strip().casefold() for c in re.split(r"\||<br>|\n", text)]
            if not subject or subject in cells:
                weight *= 5
            elif subject in text.casefold():
                weight *= 1.8
        if getattr(settings, "downrank_drafting_tables", False) and _DRAFTING.search(text[:200]):
            if not _DRAFTING.search(query):
                weight *= 0.25
    return weight
