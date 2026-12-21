"""把检索结果拆成“证据单元”，再逐题判定数值、出处、误导值、公式。

证据单元有两种：

- 表格行（kind="row"）：带列名路径（多层表头拼成 “OELs(mg/m³)/PC-TWA”）。
  来源可以是 HTTP 接口的 ``table`` 字典（rows 带 rowspan/colspan），
  MCP 的 ``table_markdown``（第一列是“表头/行号”标签），或正文里的 Markdown 表格。
- 句子（kind="sentence"）：正文按“。！？；”、换行、列项编号（a) b) 1) （1））切开；
  HTTP 的 parent_text 也会切，但单独记（网页默认不显示 parent_text）。

判定口径（与题库说明一致）：

- found：证据必须来自 expected_docs 里的文档；key 与全部 expect 值出现在同一行/同一句；
  能解析出列名时，值必须落在列名包含 field 的那一列。分档物质的 field 写成 “PC-TWA/铅尘”：
  前缀能和列名对上的部分当列名，剩下的当子项名，子项名要在同一行（或该行拆开后的同一子行），
  子项名按边界匹配（“氟化氢”不落在“（不含氟化氢）”里）；子项挤在同一格时顺序要和数值一一对应。
  表格没有表头时：只有 1 个 field 的题按整行判；2 个及以上 field 判“无法定位列”
  （reason=no_header）。
  HTTP 只用网页默认显示的 text/table 判 found；只在 parent_text 里才有的另记 found_with_parent；
  不看出处的另记 found_any_doc。
- forbidden：误导值与 key 绑在同一行/句（有列名时只看对应列；表头丢失的行不判）。
  只有“行/句级”标注（该行/该句附近写了修改单、已修订……，或接口 row_amendments 含该行）才豁免；
  只有文档级提示（amendment_notice、related_documents、lifecycle、文档名含“修改单”）的
  照样算误导，另记 forbidden_hit_doc_notice。
- formula：式号原样出现（“(A.4)”“（1）”“式(B.1)”，全半角括号都认）、must_tokens 全出现
  （单字母变量按记号边界）、definitions 至少一半出现；只在 parent_text 里齐全的另记。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from rapidfuzz import fuzz

from rag_eval.numbers import (
    Token,
    find_value,
    flatten_scripts,
    is_dash_cell,
    match_form,
    must_token_match,
    normalize_text,
    parse_value,
    residue_after_tokens,
    roman_canonical,
    standards_equal,
    tokenize,
    tokens_equal,
    unit_key,
    value_matches,
    value_tokens,
)
from rag_eval.schema import Expect, FormulaSpec, GoldenItem

# ---------------------------------------------------------------------------
# 结果与证据单元
# ---------------------------------------------------------------------------

PARENT_SOURCES = {"parent_text", "parent_text_markdown"}


@dataclass
class Unit:
    kind: str  # "row" | "sentence"
    text: str
    source: (
        str  # table | table_markdown | text | text_markdown | parent_text | parent_text_markdown
    )
    cells: list[str] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)
    header_ok: bool = False
    caption: str = ""
    header_text: str = ""
    subrows: list[list[str]] = field(default_factory=list)
    label: str | None = None
    position: int = 0

    @property
    def visible(self) -> bool:
        return self.source not in PARENT_SOURCES


@dataclass
class Result:
    rank: int
    interface: str
    document_name: str
    document_id: str | None
    kind: str
    standard_no: str | None
    lifecycle_status: str | None
    amendment_notice: str | None
    related_documents: list
    document_role: str | None
    score: float | None
    text: str
    parent_text: str | None
    table: dict | None
    table_markdown: str | None
    pages: str
    row_range: list | None = None
    row_amendments: list = field(default_factory=list)
    _units: list[Unit] | None = field(default=None, repr=False)

    @property
    def units(self) -> list[Unit]:
        """全部证据单元（含 HTTP 的 parent_text）。"""
        if self._units is None:
            self._units = build_units(self)
        return self._units

    @property
    def visible_units(self) -> list[Unit]:
        """网页/MCP 默认显示的证据单元（不含 parent_text）。"""
        return [unit for unit in self.units if unit.visible]

    def units_for(self, include_parent: bool) -> list[Unit]:
        return self.units if include_parent else self.visible_units

    @property
    def caption(self) -> str:
        if self.table and self.table.get("caption"):
            return str(self.table.get("caption"))
        if self.table_markdown:
            first = self.table_markdown.strip().split("\n", 1)[0]
            if first.startswith("表题："):
                return first[3:].strip()
        return ""

    def display_text(self) -> str:
        """这个结果展示给人/模型的全部文字（表格按行拼接）。"""
        if self.table and self.table.get("rows"):
            grid = expand_table_rows(self.table.get("rows") or [])
            lines = [self.caption] if self.caption else []
            lines.extend(" | ".join(cell.replace("\n", " / ") for cell in row) for row in grid)
            return "\n".join(lines)
        if self.table_markdown:
            return self.table_markdown
        return self.text or ""

    def full_text(self) -> str:
        parts = [self.display_text(), self.parent_text or ""]
        if self.table and self.table.get("header"):
            parts.append(str(self.table.get("header")))
        return "\n".join(part for part in parts if part)

    def visible_text(self) -> str:
        parts = [self.display_text()]
        if self.caption and self.caption not in parts[0]:
            parts.append(self.caption)
        return "\n".join(part for part in parts if part)


def _str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _page_label(item: dict) -> str:
    start, end = item.get("page_start"), item.get("page_end")
    if start and end and start != end:
        return f"{start}-{end}"
    return str(start or "")


def _list(value: Any) -> list:
    return list(value) if isinstance(value, (list, tuple)) else []


def _displayed_text(item: dict) -> str:
    """Only explicitly displayed context counts. Legacy parent_text remains diagnostic."""
    text = str(item.get("text") or "")
    context = str(item.get("clause_context") or "").strip()
    if context and context not in text:
        return context if text in context else f"{text}\n{context}"
    return text


def results_from_api(data: dict | None) -> list[Result]:
    """HTTP POST /api/v1/search 的 data（envelope 里的 data）→ 结果列表。"""
    results = []
    for rank, item in enumerate((data or {}).get("items") or [], 1):
        scores = item.get("scores") or {}
        table = item.get("table") if isinstance(item.get("table"), dict) else None
        results.append(
            Result(
                rank=rank,
                interface="api",
                document_name=str(item.get("document_name") or ""),
                document_id=_str_or_none(item.get("document_id")),
                kind=str(item.get("kind") or "chunk"),
                standard_no=_str_or_none(item.get("standard_no")),
                lifecycle_status=_str_or_none(item.get("lifecycle_status")),
                amendment_notice=_str_or_none(item.get("amendment_notice")),
                related_documents=list(item.get("related_documents") or []),
                document_role=_str_or_none(item.get("document_role")),
                score=_float_or_none(scores.get("rrf")),
                text=_displayed_text(item),
                parent_text=_str_or_none(item.get("parent_text")),
                table=table,
                table_markdown=None,
                pages=_page_label(item),
                row_range=(table or {}).get("row_range") if table else None,
                row_amendments=_list(item.get("row_amendments"))
                or _list((table or {}).get("row_amendments")),
            )
        )
    return results


_TRUNCATED = re.compile(r"…\s*[(（]已截断[)）]\s*$")


def results_from_mcp(payload: dict | None) -> list[Result]:
    """MCP search_knowledge 的返回（dict）→ 结果列表。"""
    results = []
    for rank, item in enumerate((payload or {}).get("results") or [], 1):
        text = _TRUNCATED.sub("", _displayed_text(item))
        results.append(
            Result(
                rank=rank,
                interface="mcp",
                document_name=str(item.get("document") or ""),
                document_id=_str_or_none(item.get("document_id")),
                kind=str(item.get("kind") or "chunk"),
                standard_no=_str_or_none(item.get("standard_no")),
                lifecycle_status=_str_or_none(item.get("lifecycle_status")),
                amendment_notice=_str_or_none(item.get("amendment_notice")),
                related_documents=list(item.get("related_documents") or []),
                document_role=_str_or_none(item.get("document_role")),
                score=_float_or_none(item.get("score")),
                text=text,
                parent_text=None,
                table=None,
                table_markdown=_str_or_none(item.get("table_markdown")),
                pages=str(item.get("pages") or ""),
                row_range=item.get("row_range"),
                row_amendments=_list(item.get("row_amendments")),
            )
        )
    return results


# ---------------------------------------------------------------------------
# 表格展开与表头
# ---------------------------------------------------------------------------


def _span(value: Any) -> int:
    try:
        number = int(value or 1)
    except (TypeError, ValueError):
        return 1
    return max(1, min(number, 200))


def expand_table_rows(rows: Sequence[Sequence[dict]]) -> list[list[str]]:
    """按 rowspan/colspan 展开成矩形网格（不做任何“修补”，原样反映接口返回）。"""
    grid: dict[tuple[int, int], str] = {}
    max_col = 0
    total_rows = len(rows)
    for row_index, row in enumerate(rows):
        column = 0
        for cell in row or []:
            if not isinstance(cell, dict):
                cell = {"text": str(cell)}
            while (row_index, column) in grid:
                column += 1
            text = str(cell.get("text") or "")
            rowspan, colspan = _span(cell.get("rowspan")), _span(cell.get("colspan"))
            for dr in range(rowspan):
                if row_index + dr >= total_rows:
                    break
                for dc in range(colspan):
                    grid[(row_index + dr, column + dc)] = text
            column += colspan
            max_col = max(max_col, column)
    if not grid:
        return []
    return [[grid.get((r, c), "") for c in range(max_col)] for r in range(total_rows)]


def _is_value_cell(cell: str) -> bool:
    """单元格基本上就是数值（“0.05”“≤70”“1 f/mL”“—”），不是带数字的文字（“8h平均功率密度”）。"""
    if is_dash_cell(cell):
        return True
    tokens = value_tokens(cell)
    if not tokens:
        return False
    rest = residue_after_tokens(cell, tokens)
    return len(re.sub(r"[\s()（）%‰,，;；/~]", "", rest)) <= 2


def header_like_value(cell: str) -> bool:
    """表头带里允许出现的“值”：罗马数字等级（Ⅰ、Ⅱ级）、百分数（100%、10%～50%）、档位。"""
    tokens = value_tokens(cell)
    if not tokens:
        return False
    for token in tokens:
        if token.kind in {"roman", "roman_range"}:
            continue
        if token.kind in {"number", "range"} and token.unit and unit_key(token.unit) == "%":
            continue
        return False
    rest = residue_after_tokens(cell, tokens)
    return len(re.sub(r"[\s()（）%‰,，;；/~级类档等]", "", rest)) <= 2


def row_looks_like_data(cells: Sequence[str]) -> bool:
    nonempty = [cell for cell in cells if str(cell).strip()]
    if not nonempty:
        return False
    numeric = [cell for cell in nonempty if _is_value_cell(cell) and not header_like_value(cell)]
    return len(numeric) >= 2 and len(numeric) * 10 >= len(nonempty) * 3


def column_paths(header_rows: Sequence[Sequence[str]], width: int) -> list[str]:
    paths = []
    for column in range(width):
        parts: list[str] = []
        for row in header_rows:
            text = normalize_text(row[column] if column < len(row) else "").replace("\n", "")
            if text and (not parts or parts[-1] != text):
                parts.append(text)
        paths.append("/".join(parts))
    return paths


def _sub_header(header: Sequence[str], row: Sequence[str]) -> bool:
    """下一层表头：至少一格与上一层同列相同（跨行合并），至少一格不同；
    不同的格可以是文字，也可以是表头带里的罗马数字/百分数/档位，但不能是普通数值。

    上一层是跨列合并的格（OELs 横跨 MAC/PC-TWA/PC-STEL）而这一行其余位置是空格
    （接口丢了 rowspan）时，空格也当作“与上一层相同”。"""
    forms = [match_form(cell) for cell in header]

    def grouped(index: int) -> bool:
        form = forms[index] if index < len(forms) else ""
        neighbors = [forms[i] for i in (index - 1, index + 1) if 0 <= i < len(forms)]
        return bool(form) and form in neighbors

    same = differ = blanks = differ_grouped = 0
    for index, cell in enumerate(row):
        upper = forms[index] if index < len(forms) else ""
        if not str(cell).strip():
            if upper and not grouped(index):
                blanks += 1
            continue
        if match_form(cell) == upper:
            same += 1
            continue
        if _is_value_cell(cell) and not header_like_value(cell):
            return False
        differ += 1
        differ_grouped += grouped(index)
    if differ < 1:
        return False
    return same >= 1 or (blanks >= 1 and differ_grouped == differ)


def _header_count(rows: Sequence[Sequence[dict]], grid: list[list[str]]) -> int:
    if not grid or row_looks_like_data(grid[0]):
        return 0
    first = [cell if isinstance(cell, dict) else {"text": str(cell)} for cell in rows[0] or []]
    height = max((_span(cell.get("rowspan")) for cell in first), default=1)
    if (
        height == 1
        and any(_span(cell.get("colspan")) > 1 for cell in first)
        and len(grid) > 2
        and not row_looks_like_data(grid[1])
    ):
        height = 2
    return max(0, min(height, 4, max(len(grid) - 1, 1)))


def split_subrows(cells: Sequence[str]) -> list[list[str]]:
    """一格里用换行写了多个子项（铅尘/铅烟）时拆成子行：单行格共享，多行格底对齐。"""
    lines = [
        [part.strip() for part in str(cell).split("\n") if part.strip()] or [""] for cell in cells
    ]
    height = max((len(parts) for parts in lines), default=1)
    if height <= 1:
        return []
    subrows = []
    for index in range(height):
        row = []
        for parts in lines:
            if len(parts) == 1:
                row.append(parts[0])
            else:
                offset = height - len(parts)
                row.append(parts[index - offset] if index >= offset else "")
        subrows.append(row)
    return subrows


def _row_unit(
    cells: list[str],
    paths: list[str],
    header_ok: bool,
    caption: str,
    header_text: str,
    source: str,
    label: str | None = None,
) -> Unit:
    padded_paths = list(paths) + [""] * max(0, len(cells) - len(paths))
    return Unit(
        kind="row",
        # 多行格里的子项之间用“ / ”隔开，拍平后数字不会粘成千位写法（“50 100”≠50100）
        text=" | ".join(str(cell).replace("\n", " / ") for cell in cells),
        source=source,
        cells=[str(cell) for cell in cells],
        paths=padded_paths[: len(cells)],
        header_ok=header_ok,
        caption=caption,
        header_text=header_text,
        subrows=split_subrows(cells),
        label=label,
    )


def table_units_from_cells(
    rows: Sequence[Sequence[dict]], caption: str = "", source: str = "table"
) -> list[Unit]:
    grid = expand_table_rows(rows)
    if not grid:
        return []
    height = _header_count(rows, grid)
    width = max(len(row) for row in grid)
    paths = column_paths(grid[:height], width) if height else [""] * width
    header_text = " ".join(dict.fromkeys(cell for row in grid[:height] for cell in row if cell))
    header_signatures = {tuple(match_form(cell) for cell in row) for row in grid[:height]}
    units = []
    for row in grid[height:]:
        if not any(str(cell).strip() for cell in row):
            continue
        if tuple(match_form(cell) for cell in row) in header_signatures:
            continue  # 表中间重复出现的表头
        units.append(_row_unit(row, paths, height > 0, caption, header_text, source))
    return units


def _split_pipes(line: str) -> list[str]:
    inner = line.strip()
    if inner.startswith("|"):
        inner = inner[1:]
    if inner.endswith("|") and not inner.endswith("\\|"):
        inner = inner[:-1]
    parts = re.split(r"(?<!\\)\|", inner)
    return [
        re.sub(r"<br\s*/?>", "\n", part.replace("\\|", "|"), flags=re.IGNORECASE).strip()
        for part in parts
    ]


def _is_divider(cells: Sequence[str]) -> bool:
    filled = [cell.strip() for cell in cells if cell.strip()]
    return bool(filled) and all(re.fullmatch(r":?-{3,}:?", cell) for cell in filled)


def table_units_from_markdown(
    markdown: str, *, labeled: bool, caption: str = "", source: str = "table_markdown"
) -> list[Unit]:
    """MCP 的 table_markdown（labeled=True，第一列是“表头/行号”）或正文里的 Markdown 表格。"""
    rows: list[tuple[str | None, list[str]]] = []
    for line in markdown.split("\n"):
        stripped = line.strip()
        if stripped.startswith("表题："):
            caption = caption or stripped[3:].strip()
            continue
        if not (stripped.startswith("|") and stripped.count("|") >= 2):
            continue
        cells = _split_pipes(stripped)
        if _is_divider(cells):
            continue
        if labeled and cells:
            rows.append((cells[0], cells[1:]))
        else:
            rows.append((None, cells))
    if not rows:
        return []
    header_rows: list[list[str]] = []
    data_start = 0
    first_label, first_cells = rows[0]
    first_is_header = (first_label == "表头") if labeled else True
    if first_is_header and not row_looks_like_data(first_cells):
        header_rows.append(first_cells)
        data_start = 1
        while data_start < len(rows) and len(header_rows) < 3:
            if _sub_header(header_rows[-1], rows[data_start][1]):
                header_rows.append(rows[data_start][1])
                data_start += 1
            else:
                break
    width = max(len(cells) for _, cells in rows)
    paths = column_paths(header_rows, width) if header_rows else [""] * width
    header_text = " ".join(dict.fromkeys(cell for row in header_rows for cell in row if cell))
    header_signatures = {tuple(match_form(cell) for cell in row) for row in header_rows}
    units = []
    for label, cells in rows[data_start:]:
        if not any(cell.strip() for cell in cells):
            continue
        if tuple(match_form(cell) for cell in cells) in header_signatures:
            continue
        units.append(
            _row_unit(cells, paths, bool(header_rows), caption, header_text, source, label=label)
        )
    return units


# ---------------------------------------------------------------------------
# 正文切句
# ---------------------------------------------------------------------------

# 句末：。！？；（半角 ! ? ; 也算）
_SENTENCE_END = re.compile(r"(?<=[。！？!?；;])")
# 列项编号：a) b) 1) (1) (一)；只在行首或“：；。！？”、空白之后才算（“式(1)”“(t,h)”不算）
_LIST_ITEM = re.compile(
    r"(?:^|(?<=[：:；;。！？!?\s]))"
    r"(?=(?:[a-z]\)|\d{1,2}\)|\(\d{1,2}\)|\([一二三四五六七八九十]{1,3}\))\s*\S)"
)


def sentences(text: str) -> list[str]:
    """按“。！？；”、换行、列项编号（a) b) 1) （1））切句。"""
    value = _TRUNCATED.sub("", normalize_text(text))
    out: list[str] = []
    for line in value.split("\n"):
        line = line.strip()
        if not line:
            continue
        for part in _SENTENCE_END.split(line):
            for piece in _LIST_ITEM.split(part):
                piece = piece.strip()
                if piece:
                    out.append(piece)
    return out


def text_units(text: str | None, source: str) -> list[Unit]:
    """正文 → 句子单元；正文里夹的 Markdown 表格 → 表格行单元。"""
    if not text:
        return []
    units: list[Unit] = []
    prose: list[str] = []
    table_lines: list[str] = []

    def flush_prose() -> None:
        if prose:
            for sentence in sentences("\n".join(prose)):
                units.append(Unit(kind="sentence", text=sentence, source=source))
            prose.clear()

    def flush_table() -> None:
        if table_lines:
            units.extend(
                table_units_from_markdown(
                    "\n".join(table_lines), labeled=False, source=f"{source}_markdown"
                )
            )
            table_lines.clear()

    for line in normalize_text(text).split("\n"):
        stripped = line.strip()
        if stripped.startswith("|") and stripped.count("|") >= 2:
            flush_prose()
            table_lines.append(stripped)
            continue
        flush_table()
        prose.append(line)
    flush_table()
    flush_prose()
    return units


def build_units(result: Result) -> list[Unit]:
    units: list[Unit] = []
    if result.table and result.table.get("rows"):
        units.extend(table_units_from_cells(result.table["rows"], result.caption, "table"))
    elif result.table_markdown:
        units.extend(
            table_units_from_markdown(result.table_markdown, labeled=True, caption=result.caption)
        )
    if not units:
        units.extend(text_units(result.text, "text"))
    units.extend(text_units(result.parent_text, "parent_text"))
    for position, unit in enumerate(units):
        unit.position = position
    return units


# ---------------------------------------------------------------------------
# 带边界的文字匹配（key、子项名）
# ---------------------------------------------------------------------------

_FUNCTION_CHARS = set("的和与及或为对在中是于等时其之以")
# 正文里的物质名：只有紧挨着“化学名词素”时才算另一个物质（二甲苯、苯胺、苯乙烯、四乙基铅），
# 普通汉字（稳态噪声、接触苯作业、铅烟）不影响。
_CHEM_LEFT = set(
    "甲乙丙丁戊己庚辛壬癸一二三四五六七八九十氯溴碘氟硝氨胺羟巯基异正仲叔环硫氧对邻间偏聚亚次过全氢氰联苯萘酚醛酮酸酯醇醚烷烯炔"
)
_CHEM_RIGHT = set(
    "胺酚醛酮酸酯烷烯炔醇醚基腈酐肼脲嗪啶咪唑砜亚酰醌并甲乙丙丁二三四五六氯溴碘氟硝氨羟巯硫氧磺膦胂"
)
# 紧挨在名称前面、表示“排除/否定”的字：“（不含氟化氢）”“非高原”“除氟化氢外”
_NEGATION_BEFORE = ("不含", "不包括", "非", "除")


def _is_cjk(char: str) -> bool:
    return bool(char) and ("\u4e00" <= char <= "\u9fff" or "\u3400" <= char <= "\u4dbf")


def _cjk_count(text: str) -> int:
    return sum(1 for char in text if _is_cjk(char))


@dataclass(frozen=True)
class _Compact:
    """去掉空白的比较形式，记住每个字符前面原来有没有空白（空白也是边界）。"""

    text: str
    gaps: tuple[bool, ...]
    origin: tuple[int, ...]
    source: str


def _compact(text: object) -> _Compact:
    source = flatten_scripts(normalize_text(text)).casefold()
    chars: list[str] = []
    gaps: list[bool] = []
    origin: list[int] = []
    gap = True
    for index, char in enumerate(source):
        if char.isspace():
            gap = True
            continue
        chars.append(char)
        gaps.append(gap)
        origin.append(index)
        gap = False
    return _Compact("".join(chars), tuple(gaps), tuple(origin), source)


def _find_bounded(needle: str, hay: _Compact, mode: str | None) -> list[int]:
    """needle（match_form 形式）在 hay 里带边界的出现位置。

    mode：None 只查 ASCII 字母数字边界；"strict" 两侧不能紧贴虚词以外的汉字；
    "chem" 两侧不能紧贴化学名词素；"strict"/"chem" 都拒绝紧跟在“不含/非/除”后面的出现。
    """
    found: list[int] = []
    text = hay.text
    start = 0
    while needle:
        index = text.find(needle, start)
        if index < 0:
            return found
        start = index + 1
        end = index + len(needle)
        gap_before = hay.gaps[index]
        gap_after = end >= len(text) or hay.gaps[end]
        before = "" if gap_before or index == 0 else text[index - 1]
        after = "" if gap_after else text[end]
        ok = True
        if needle[0].isascii() and needle[0].isalnum() and before.isascii() and before:
            if before.isalnum() or (needle[0].isdigit() and before in ".-"):
                ok = False
        if needle[-1].isascii() and needle[-1].isalnum() and after.isascii() and after:
            if after.isalnum():
                ok = False
            elif needle[-1].isdigit() and after in ".-" and end + 1 < len(text):
                ok = ok and not text[end + 1].isdigit()
        if mode == "strict":
            if _is_cjk(needle[0]) and _is_cjk(before) and before not in _FUNCTION_CHARS:
                ok = False
            if _is_cjk(needle[-1]) and _is_cjk(after) and after not in _FUNCTION_CHARS:
                ok = False
        elif mode == "chem":
            if _is_cjk(needle[0]) and before in _CHEM_LEFT:
                ok = False
            if _is_cjk(needle[-1]) and after in _CHEM_RIGHT:
                ok = False
        if ok and mode in {"strict", "chem"} and not gap_before:
            if text[:index].endswith(_NEGATION_BEFORE):
                ok = False
        if ok:
            found.append(index)
    return found


def key_variants(key: str | None) -> list[str]:
    """key 可写多个备选，用 “|” 分隔（如 “苯|71-43-2”），命中任一即可。"""
    if not key:
        return []
    return [part.strip() for part in key.split("|") if part.strip()]


def _standard_of(text: str) -> tuple | None:
    """key 本身是一个标准号（GB 23466、GBZ/T 196—2025）时返回它的规范形式。"""
    tokens = tokenize(text)
    if len(tokens) != 1 or tokens[0].kind != "standard":
        return None
    if re.sub(r"[\s()（）]", "", residue_after_tokens(text, tokens)):
        return None
    return tokens[0].value  # type: ignore[return-value]


def _standard_in(standard: tuple, text: str) -> bool:
    return any(
        token.kind == "standard" and standards_equal(standard, token.value, strict_series=False)
        for token in tokenize(text)
    )


def key_in_cells(key: str | None, cells: Iterable[str]) -> bool:
    """表格行：key 出现在某一格里；三个汉字以内的 key 两侧不能紧贴别的汉字（苯≠甲苯/苯胺）。"""
    cell_list = [str(cell) for cell in cells]
    forms = [_compact(cell) for cell in cell_list]
    for variant in key_variants(key):
        standard = _standard_of(variant)
        if standard is not None:
            if any(_standard_in(standard, cell) for cell in cell_list):
                return True
            continue
        needle = match_form(variant)
        boundary = "strict" if 0 < _cjk_count(needle) <= 3 else None
        if any(_find_bounded(needle, form, boundary) for form in forms):
            return True
    return False


def key_in_sentence(key: str | None, sentence: str) -> bool:
    """句子：三个汉字以内的 key 两侧不能紧贴化学名词素（二甲苯、苯胺），更长的 key 直接包含。
    标准号作 key 时按（代号、编号、年份）比较：GB 23466 能匹配 GB 23466—2025、GB/T 23466。"""
    haystack = _compact(sentence)
    for variant in key_variants(key):
        standard = _standard_of(variant)
        if standard is not None:
            if _standard_in(standard, sentence):
                return True
            continue
        needle = match_form(variant)
        boundary = "chem" if 0 < _cjk_count(needle) <= 3 else None
        if _find_bounded(needle, haystack, boundary):
            return True
    return False


def sub_item_in_cell(sub_item: str, cell: str) -> bool:
    """表格里的子项名：两侧不能紧贴别的汉字/字母数字，也不能紧跟在“不含/非/除”后面。"""
    return bool(_find_bounded(match_form(sub_item), _compact(cell), "strict"))


def sub_item_in_sentence(sub_item: str, sentence: str) -> bool:
    return bool(_find_bounded(match_form(sub_item), _compact(sentence), "chem"))


# ---------------------------------------------------------------------------
# field / value
# ---------------------------------------------------------------------------

_FIELD_STRIP = re.compile(r"[\s\-_()（）\[\]【】{}·.:：,，、/／|]+")
META_FIELDS = {
    "standard_no": "standard_no",
    "标准号": "standard_no",
    "lifecycle_status": "lifecycle_status",
    "状态": "lifecycle_status",
    "生命周期状态": "lifecycle_status",
    "现行状态": "lifecycle_status",
    "amendment_notice": "amendment_notice",
    "修改单提示": "amendment_notice",
    "修改单": "amendment_notice",
    "document_role": "document_role",
    "文档角色": "document_role",
}
_STATUS_ALIASES = {
    "现行": "current",
    "有效": "current",
    "即将实施": "pending",
    "待实施": "pending",
    "被替代": "replaced",
    "已替代": "replaced",
    "替代": "replaced",
    "已被替代": "replaced",
    "废止": "abolished",
    "已废止": "abolished",
    "作废": "superseded",
    "已作废": "superseded",
}
_ROLE_ALIASES = {
    "正文": "main",
    "主文件": "main",
    "修改单": "amendment",
    "勘误": "corrigendum",
    "勘误单": "corrigendum",
    "补充": "supplement",
    "其他": "other",
}
_OUTDATED_STATUSES = {"replaced", "abolished", "superseded"}
_OPEN = "([（【{"
_CLOSE = ")]）】}"


def _field_key(text: str) -> str:
    value = roman_canonical(flatten_scripts(normalize_text(text)))
    return _FIELD_STRIP.sub("", value.casefold())


def is_meta(expect: Expect) -> bool:
    return bool(expect.field) and expect.field.strip() in META_FIELDS


def split_path(text: str | None) -> list[str]:
    """按 “/” 切路径，括号里的 “/” 不切（“稳态噪声限值(5d/w，=8h/d)”“辐照度(μW/cm²)”）。"""
    if not text:
        return []
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for char in text:
        if char in _OPEN:
            depth += 1
        elif char in _CLOSE:
            depth = max(0, depth - 1)
        if char in "/／" and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    parts.append("".join(current))
    return [part.strip() for part in parts if part.strip()]


def _field_parts(field_name: str | None) -> list[str]:
    return split_path(field_name)


def distinct_fields(expects: Sequence[Expect]) -> int:
    """题目里有几个不同的 field（表格没有表头时，2 个及以上就无法定位列）。"""
    return len(
        {_field_key(item.field) for item in expects if item.field and _field_key(item.field)}
    )


def resolve_columns(
    paths: Sequence[str], field_name: str | None
) -> tuple[list[int] | None, str | None]:
    """→ (候选列；None 表示表头未知；[] 表示表头已知但找不到该列, 子项名)。"""
    parts = _field_parts(field_name)
    keys = [_field_key(path) for path in paths]
    if not parts:
        return None, None
    if not any(keys):
        return None, "/".join(parts[1:]) or None
    for size in range(len(parts), 0, -1):
        terms = [_field_key(part) for part in parts[:size]]
        terms = [term for term in terms if term]
        if not terms:
            continue
        columns = [
            index
            for index, key in enumerate(keys)
            if all(_term_in_column(term, key) for term in terms)
        ]
        if columns:
            return columns, "/".join(parts[size:]) or None
    return [], "/".join(parts[1:]) or None


def _term_in_column(term: str, key: str) -> bool:
    """列名包含 field 的这一段，且不是“非8h平均功率密度”“不含……”这种否定的写法。"""
    start = 0
    while True:
        index = key.find(term, start)
        if index < 0:
            return False
        if not key[:index].endswith(_NEGATION_BEFORE):
            return True
        start = index + 1


def _row_has_sub_item(row: Sequence[str], sub_item: str) -> bool:
    """子项名（可以是“远红外线/>10”这样几段，每段都要在这一行的某一格里）是否在这一行。"""
    parts = split_path(sub_item) or [sub_item]
    return all(
        any(sub_item_in_cell(part, cell) for cell in row if str(cell).strip()) for part in parts
    )


def _candidate_rows(unit: Unit, sub_item: str | None) -> list[tuple[list[str], bool]]:
    """(候选行, 是否整行)：有子项名时先在拆开的子行里找，找不到再看整行。"""
    if not sub_item:
        return [(unit.cells, True)]
    rows = [(row, False) for row in unit.subrows if _row_has_sub_item(row, sub_item)]
    if not rows and _row_has_sub_item(unit.cells, sub_item):
        rows = [(unit.cells, True)]
    return rows


def _looks_like_serial(index: int, cell: str) -> bool:
    return index == 0 and re.fullmatch(r"\s*\d{1,4}\.?\s*", str(cell)) is not None


COLUMNS_STRICT = "strict"  # 能解析出列名时必须落在对应列；表头里没有该列就算没找到
COLUMNS_IGNORE = "ignore"  # 不看列名，只看同一行（诊断“列名缺失/对不上”用）
COLUMNS_FALLBACK = COLUMNS_STRICT  # 兼容旧名字（误导值检查现在也要求列名对得上）


@dataclass(frozen=True)
class MatchContext:
    """一道题判定时的公共信息。"""

    key: str | None
    expects: tuple[Expect, ...] = ()
    columns_mode: str = COLUMNS_STRICT
    allow_headerless: bool = True  # 表格没有表头时能否整行判（只有 1 个 field 时可以）

    @classmethod
    def for_item(
        cls,
        item: GoldenItem,
        *,
        columns_mode: str = COLUMNS_STRICT,
        allow_headerless: bool | None = None,
    ) -> MatchContext:
        content = tuple(expect for expect in item.expect if not is_meta(expect))
        if allow_headerless is None:
            allow_headerless = distinct_fields(content) <= 1
        return cls(item.key, content, columns_mode, allow_headerless)

    def sub_items(self, paths: Sequence[str]) -> list[str]:
        out = []
        for expect in self.expects:
            _, sub = resolve_columns(paths, expect.field)
            if sub and sub not in out and len(split_path(sub)) == 1:
                out.append(sub)
        return out


_STANDALONE_DASH = re.compile(r"(?<!\S)-{1,3}(?!\S)")
_ORDERED_KINDS = {"number", "sci", "range", "dash", "roman"}


def _value_list(cell: str) -> bool:
    """单元格是不是一串并列的值（“0.05 0.03”“― 20 15”），而不是“1次/3个月”这种复合写法。"""
    text = normalize_text(cell, keep_minus=True)
    tokens = value_tokens(text)
    rest = _STANDALONE_DASH.sub(" ", residue_after_tokens(text, tokens))
    return len(re.sub(r"[\s,，;；]", "", rest)) == 0


def _cell_items(cell: str) -> list[tuple[int, Token | None]]:
    """单行单元格里依次出现的“值”（数值记号，或单独的“—”），按位置排序。"""
    text = normalize_text(cell, keep_minus=True)
    items: list[tuple[int, Token | None]] = [
        (token.start, token) for token in value_tokens(text) if token.kind != "roman_bad"
    ]
    items.extend((match.start(), None) for match in _STANDALONE_DASH.finditer(text))
    return sorted(items, key=lambda pair: pair[0])


def _cjk_segments_after(cell: str, sub_item: str) -> int | None:
    """子项名后面（同一格里）还跟着几个以汉字开头/含汉字的段（用空白分隔）。"""
    hay = _compact(cell)
    positions = _find_bounded(match_form(sub_item), hay, "strict")
    if not positions:
        return None
    end = positions[0] + len(match_form(sub_item))
    origin_end = hay.origin[end - 1] + 1
    rest = hay.source[origin_end:]
    return sum(1 for part in rest.split() if any(_is_cjk(char) for char in part))


def _ordered_value_ok(
    row: Sequence[str],
    column: int,
    spec: Any,
    sub_item: str,
    siblings: Sequence[str],
) -> bool | None:
    """分档子项挤在同一格（“铅尘 铅烟”配“0.05 0.03”）：子项名顺序与数值顺序必须一一对应。

    返回 None 表示这一格只有一个值，不涉及顺序。
    """
    items = _cell_items(row[column])
    if len(items) <= 1:
        return None
    name_cell = next(
        (
            cell
            for index, cell in enumerate(row)
            if index != column and sub_item_in_cell(sub_item, cell)
        ),
        None,
    )
    if name_cell is None:
        return False
    hay = _compact(name_cell)
    known = []
    for name in dict.fromkeys([sub_item, *siblings]):
        positions = _find_bounded(match_form(name), hay, "strict")
        if positions:
            known.append((positions[0], name))
    if len(known) >= 2:
        known.sort()
        rank = [name for _, name in known].index(sub_item)
        from_end = len(known) - 1 - rank
    else:
        from_end = _cjk_segments_after(name_cell, sub_item)
        if from_end is None:
            return False
    target = len(items) - 1 - from_end
    if not 0 <= target < len(items):
        return False
    token = items[target][1]
    if spec.is_dash:
        return token is None
    return token is not None and tokens_equal(spec, token)


def expect_in_row(
    unit: Unit,
    expect: Expect,
    *,
    columns_mode: str = COLUMNS_STRICT,
    ctx: MatchContext | None = None,
) -> bool:
    spec = parse_value(expect.value)
    if not unit.header_ok and columns_mode == COLUMNS_STRICT and ctx and not ctx.allow_headerless:
        return False  # 表格没有表头，题目有多个 field：无法定位列
    columns, sub_item = resolve_columns(unit.paths if unit.header_ok else [], expect.field)
    if columns == [] and columns_mode == COLUMNS_STRICT:
        return False
    siblings = ctx.sub_items(unit.paths if unit.header_ok else []) if ctx else []
    for row, whole in _candidate_rows(unit, sub_item):
        if columns and columns_mode != COLUMNS_IGNORE:
            indexes = [index for index in columns if index < len(row)]
            lenient = False
        else:
            indexes = [
                index for index, cell in enumerate(row) if not _looks_like_serial(index, cell)
            ]
            lenient = True
        for index in indexes:
            cell = row[index]
            if (
                sub_item
                and whole
                and "\n" not in cell
                and spec.kind in _ORDERED_KINDS
                and len(split_path(sub_item)) == 1
                and _value_list(cell)
            ):
                ordered = _ordered_value_ok(row, index, spec, sub_item, siblings)
                if ordered is False:
                    continue
            if spec.is_dash or spec.kind == "text":
                if find_in_cell(spec, cell):
                    return True
                continue
            path = unit.paths[index] if index < len(unit.paths) else ""
            contexts = (cell, path, unit.caption, unit.header_text)
            if value_matches(spec, cell, expect.unit, contexts=contexts, lenient=lenient):
                return True
    return False


def find_in_cell(spec: Any, cell: str) -> bool:
    return bool(find_value(spec, cell))


def expect_in_sentence(unit: Unit, expect: Expect) -> bool:
    spec = parse_value(expect.value)
    if spec.is_dash:
        return True  # “—”在正文里无法定位，不作要求
    for part in _field_parts(expect.field)[1:]:
        if not sub_item_in_sentence(part, unit.text):
            return False
    return bool(value_matches(spec, unit.text, expect.unit))


def row_key_ok(unit: Unit, key: str | None, expects: Sequence[Expect]) -> bool:
    if not key:
        return True
    if key_in_cells(key, unit.cells):
        return True
    # 分档子项名本身包含 key（如 key=铅，子项=铅尘）时，子项出现即视为锚点出现（子项要按边界匹配）。
    for expect in expects:
        _, sub_item = resolve_columns(unit.paths if unit.header_ok else [], expect.field)
        if not sub_item or not _row_has_sub_item(unit.cells, sub_item):
            continue
        sub_forms = [match_form(part) for part in split_path(sub_item) or [sub_item]]
        if any(
            match_form(variant) in sub_form
            for variant in key_variants(key)
            for sub_form in sub_forms
        ):
            return True
    return False


def unit_satisfies(
    unit: Unit,
    key: str | None,
    expects: Sequence[Expect],
    *,
    columns_mode: str = COLUMNS_STRICT,
    ctx: MatchContext | None = None,
) -> bool:
    if not expects:
        return False
    if unit.kind == "row":
        if not row_key_ok(unit, key, expects):
            return False
        return all(
            expect_in_row(unit, item, columns_mode=columns_mode, ctx=ctx) for item in expects
        )
    if key and not key_in_sentence(key, unit.text):
        return False
    return all(expect_in_sentence(unit, item) for item in expects)


def _has_sub_path(expect: Expect) -> bool:
    return len(_field_parts(expect.field)) >= 2


def result_satisfies(
    units: Sequence[Unit],
    key: str | None,
    expects: Sequence[Expect],
    *,
    columns_mode: str = COLUMNS_STRICT,
    ctx: MatchContext | None = None,
) -> Unit | None:
    """一条结果是否给出了全部期望值，返回作证据的单元。

    先找“同一行/同一句全部满足”的单元；找不到时，带子项的期望（PC-TWA/铅尘）允许落在同一条
    结果的不同行里（分档物质常被拆成多行，如铅尘一行、铅烟一行），但每一行都要有 key，
    不带子项的期望仍须在同一行。
    """
    if ctx is None:
        ctx = MatchContext(key, tuple(expects), columns_mode)
    for unit in units:
        if unit_satisfies(unit, key, expects, columns_mode=columns_mode, ctx=ctx):
            return unit
    tiered = [item for item in expects if _has_sub_path(item)]
    if not tiered:
        return None
    plain = [item for item in expects if not _has_sub_path(item)]
    anchor: Unit | None = None
    if plain:
        anchor = next(
            (
                unit
                for unit in units
                if unit_satisfies(unit, key, plain, columns_mode=columns_mode, ctx=ctx)
            ),
            None,
        )
        if anchor is None:
            return None
    for item in tiered:
        holder = next(
            (
                unit
                for unit in units
                if unit_satisfies(unit, key, [item], columns_mode=columns_mode, ctx=ctx)
            ),
            None,
        )
        if holder is None:
            return None
        anchor = anchor or holder
    return anchor


def unit_has_key(unit: Unit, key: str | None, expects: Sequence[Expect]) -> bool:
    if not key:
        return False
    if unit.kind == "row":
        return row_key_ok(unit, key, expects)
    return key_in_sentence(key, unit.text)


# ---------------------------------------------------------------------------
# 元数据（出处）类期望
# ---------------------------------------------------------------------------


def meta_ok(result: Result, expect: Expect) -> bool:
    attribute = META_FIELDS.get((expect.field or "").strip(), "")
    wanted = (expect.value or "").strip()
    if attribute == "standard_no":
        got = result.standard_no or ""
        if not got:
            return False
        standard = _standard_of(wanted)
        if standard is not None:
            return any(
                token.kind == "standard" and standards_equal(standard, token.value)
                for token in tokenize(got)
            )
        return match_form(wanted) in match_form(got)
    if attribute == "lifecycle_status":
        code = _STATUS_ALIASES.get(wanted, wanted.casefold())
        return (result.lifecycle_status or "").casefold() == code
    if attribute == "amendment_notice":
        notice = result.amendment_notice or ""
        if not notice:
            return False
        return wanted in {"有", "存在", "是", "true", "True"} or match_form(wanted) in match_form(
            notice
        )
    if attribute == "document_role":
        code = _ROLE_ALIASES.get(wanted, wanted.casefold())
        return (result.document_role or "").casefold() == code
    return False


def key_in_result(result: Result, key: str | None, *, include_parent: bool = True) -> bool:
    if not key:
        return True
    body = result.full_text() if include_parent else result.visible_text()
    haystack = " ".join([result.document_name, result.standard_no or "", body])
    return key_in_sentence(key, haystack) or any(
        match_form(variant) in match_form(haystack)
        for variant in key_variants(key)
        if _standard_of(variant) is None
    )


# ---------------------------------------------------------------------------
# 文档名
# ---------------------------------------------------------------------------

_EXTENSIONS = re.compile(r"\.(?:pdf|md|markdown|docx?|txt|wps)$", re.IGNORECASE)
_PAREN_NOTE = re.compile(r"[(（][^()（）]*[)）]")
_NAME_STRIP = re.compile(r"[\s_\-—–·/／《》\"“”'‘’]+")
# 名字里多出这些字，就是另一份文件（解读、释义……），不能因为“包含原件名”就当成原件
_DERIVED_WORDS = ("解读", "释义", "讲解", "宣贯", "问答", "对照", "说明", "汇编", "图解")


def doc_key(name: str | None) -> str:
    value = normalize_text(name or "").strip()
    value = _EXTENSIONS.sub("", value)
    return _NAME_STRIP.sub("", flatten_scripts(value)).casefold()


def _doc_variants(name: str | None) -> set[str]:
    raw = normalize_text(name or "").strip()
    variants = {doc_key(raw), doc_key(_PAREN_NOTE.sub("", _EXTENSIONS.sub("", raw)))}
    return {variant for variant in variants if variant}


def doc_name_matches(name: str | None, expected: str) -> bool:
    """宽松匹配：去扩展名、去空白和连接符、全半角统一后，相等或（4 个字以上的）一方包含另一方；
    多出“解读/释义/宣贯……”的是另一份文件。"""
    for left in _doc_variants(name):
        for right in _doc_variants(expected):
            if left == right:
                return True
            shorter, longer = sorted((left, right), key=len)
            if len(shorter) >= 4 and shorter in longer:
                extra = longer.replace(shorter, "", 1)
                if any(word in extra for word in _DERIVED_WORDS):
                    continue
                return True
    return False


def canonical_doc_id(result: Result, expected_docs: Sequence[str], doc_ids: dict[str, str]) -> str:
    """RAGAS ID 指标用：命中某个期望文档就归到它的规范名，否则用自己的规范名。"""
    if result.document_id and result.document_id in doc_ids:
        return doc_key(doc_ids[result.document_id])
    for expected in expected_docs:
        if doc_name_matches(result.document_name, expected):
            return doc_key(expected)
    return doc_key(result.document_name) or f"doc:{result.document_id or result.rank}"


def result_from_expected_doc(
    result: Result, expected_docs: Sequence[str], expected_ids: set[str] | None = None
) -> bool:
    if expected_ids and result.document_id in expected_ids:
        return True
    return any(doc_name_matches(result.document_name, expected) for expected in expected_docs)


def doc_rank(
    results: Sequence[Result],
    expected_docs: Sequence[str],
    expected_ids: set[str] | None = None,
) -> int | None:
    for result in results:
        if result_from_expected_doc(result, expected_docs, expected_ids):
            return result.rank
    return None


# ---------------------------------------------------------------------------
# 修改单 / 已替代 标注
# ---------------------------------------------------------------------------

_LOCAL_MARKERS = re.compile(r"修改单|已修订|已修改|修订为|修改为|已被替代|已替代|已废止|已作废")


def document_notice(result: Result) -> str | None:
    """文档级的“有修改单/已替代”提示（不再豁免误导值，只单独统计）。"""
    if result.amendment_notice:
        return "amendment_notice"
    if (result.lifecycle_status or "").casefold() in _OUTDATED_STATUSES:
        return f"lifecycle_status={result.lifecycle_status}"
    if result.related_documents:
        return "related_documents"
    if "修改单" in result.document_name:
        return "document_name"
    return None


amendment_annotation = document_notice  # 旧名字


def _row_amendment_keys(entries: Sequence[Any]) -> set[str]:
    keys: set[str] = set()
    for entry in entries:
        if isinstance(entry, dict):
            for name in ("row_key", "key", "row", "serial", "序号", "name", "label", "id"):
                value = entry.get(name)
                if value not in (None, ""):
                    keys.add(match_form(value))
        elif entry not in (None, ""):
            keys.add(match_form(entry))
    return {key for key in keys if key}


def local_annotation(result: Result, units: Sequence[Unit], position: int) -> str | None:
    """行/句级的修改单标注：该行/该句（或相邻句）写了修改单、已修订……，或 row_amendments 含该行。"""
    unit = units[position]
    if unit.kind == "row":
        if _LOCAL_MARKERS.search(" ".join(unit.cells)):
            return "row_text"
        keys = _row_amendment_keys(result.row_amendments)
        if keys:
            names = {match_form(cell) for cell in unit.cells if str(cell).strip()}
            if unit.label:
                names.add(match_form(unit.label))
            if keys & names:
                return "row_amendments"
        return None
    if _LOCAL_MARKERS.search(unit.text):
        return "sentence_text"
    for neighbor in (position - 1, position + 1):
        if 0 <= neighbor < len(units):
            other = units[neighbor]
            if other.kind == "sentence" and other.source == unit.source:
                if _LOCAL_MARKERS.search(other.text):
                    return "nearby_sentence"
    return None


# ---------------------------------------------------------------------------
# 公式
# ---------------------------------------------------------------------------

_CORE_STRIP = re.compile(r"[^0-9a-z\u3400-\u4dbf\u4e00-\u9fff]+")


def _core(text: str) -> str:
    return _CORE_STRIP.sub("", match_form(text))


def formula_number_present(number: str | None, text: str) -> bool:
    """式号要原样带括号出现：“(A.4)”“（1）”“式(B.1)”都认，去掉括号的“A.4”“1”不认。"""
    if not number:
        return True
    core = re.sub(r"^式|[()（）\s]", "", normalize_text(number))
    if not core:
        return True
    pattern = r"\(\s*" + r"\s*".join(re.escape(char) for char in core) + r"\s*\)"
    return re.search(pattern, normalize_text(text), flags=re.IGNORECASE) is not None


def definition_present(definition: str, text: str, threshold: float = 90.0) -> bool:
    needle = _core(definition)
    if not needle:
        return True
    haystack = _core(text)
    if needle in haystack:
        return True
    if len(needle) < 6:
        return False
    return fuzz.partial_ratio(needle, haystack) >= threshold


def _formula_text(result: Result, include_parent: bool) -> str:
    parts = [result.text if not result.table else "", result.visible_text(), result.caption]
    if include_parent:
        parts.append(result.parent_text or "")
    return "\n".join(dict.fromkeys(part for part in parts if part))


def formula_check(result: Result, spec: FormulaSpec, *, include_parent: bool = True) -> dict:
    text = _formula_text(result, include_parent)
    number_ok = formula_number_present(spec.number, text)
    statuses = {token: must_token_match(token, text) for token in spec.must_tokens}
    tokens_missing = [token for token, status in statuses.items() if status is None]
    tokens_sup_lost = [token for token, status in statuses.items() if status == "sup_lost"]
    definitions_found = [item for item in spec.definitions if definition_present(item, text)]
    variables_found = [
        item for item in spec.variables if _core(item) and _core(item) in _core(text)
    ]
    definitions_ok = (
        len(definitions_found) * 2 >= len(spec.definitions) if spec.definitions else True
    )
    return {
        "rank": result.rank,
        "document": result.document_name,
        "include_parent": include_parent,
        "number_ok": number_ok,
        "tokens_missing": tokens_missing,
        "tokens_sup_lost": tokens_sup_lost,
        "definitions_found": len(definitions_found),
        "definitions_total": len(spec.definitions),
        "variables_found": len(variables_found),
        "variables_total": len(spec.variables),
        "ok": number_ok and not tokens_missing and definitions_ok,
    }


# ---------------------------------------------------------------------------
# 整题判定
# ---------------------------------------------------------------------------

_STANDARD_IN_QUERY = re.compile(
    r"(?<![A-Za-z])(?:GBZ|GB|WS|AQ|MT|DL|HJ|SL|GA|JGJ|YY)(?:\s*/\s*[TZ]|T)?\s*\d+(?:\.\d+)*"
    r"(?:\s*-\s*\d{4})?",
    re.IGNORECASE,
)


def _evidence(result: Result, unit: Unit) -> dict:
    return {
        "rank": result.rank,
        "document": result.document_name,
        "source": unit.source,
        "text": unit.text[:300],
        "columns": [path for path in unit.paths if path][:12] if unit.kind == "row" else [],
        "header_ok": unit.header_ok if unit.kind == "row" else None,
    }


def _selected_results(
    results: Sequence[Result],
    item: GoldenItem,
    docs: str,
    expected_ids: set[str] | None,
) -> list[Result]:
    if docs == "any":
        return list(results)
    return [
        result
        for result in results
        if result_from_expected_doc(result, item.expected_docs, expected_ids)
    ]


def find_evidence(
    results: Sequence[Result],
    item: GoldenItem,
    *,
    columns_mode: str = COLUMNS_STRICT,
    docs: str = "any",
    include_parent: bool = True,
    expected_ids: set[str] | None = None,
    allow_headerless: bool | None = None,
) -> tuple[Result, Unit | None] | None:
    """第一个给出全部期望值的结果（及证据单元；只有元数据期望时单元为 None）。"""
    content = [expect for expect in item.expect if not is_meta(expect)]
    meta = [expect for expect in item.expect if is_meta(expect)]
    if not content and not meta:
        return None
    ctx = MatchContext.for_item(item, columns_mode=columns_mode, allow_headerless=allow_headerless)
    for result in _selected_results(results, item, docs, expected_ids):
        if meta and not all(meta_ok(result, expect) for expect in meta):
            continue
        if not content:
            if key_in_result(result, item.key, include_parent=include_parent):
                return result, None
            continue
        unit = result_satisfies(
            result.units_for(include_parent),
            item.key,
            content,
            columns_mode=columns_mode,
            ctx=ctx,
        )
        if unit is not None:
            return result, unit
    return None


def find_rank(
    results: Sequence[Result],
    item: GoldenItem,
    *,
    columns_mode: str = COLUMNS_STRICT,
    docs: str = "any",
    include_parent: bool = True,
    expected_ids: set[str] | None = None,
    allow_headerless: bool | None = None,
) -> tuple[int | None, dict | None]:
    """名次与证据。默认不看出处、含 parent_text（底层判定）；evaluate 里的 found 用
    docs="expected"、include_parent=False。"""
    hit = find_evidence(
        results,
        item,
        columns_mode=columns_mode,
        docs=docs,
        include_parent=include_parent,
        expected_ids=expected_ids,
        allow_headerless=allow_headerless,
    )
    if hit is None:
        return None, None
    result, unit = hit
    if unit is None:
        return result.rank, {
            "rank": result.rank,
            "document": result.document_name,
            "source": "metadata",
            "text": "",
            "columns": [],
        }
    return result.rank, _evidence(result, unit)


def superscript_lost_count(result: Result, item: GoldenItem, *, include_parent: bool) -> int:
    """证据结果里，科学计数的期望值只以“上标丢失”的写法出现（6×107）的个数。"""
    count = 0
    units = result.units_for(include_parent)
    for expect in item.expect:
        if is_meta(expect):
            continue
        spec = parse_value(expect.value)
        if spec.kind not in {"sci", "range"}:
            continue
        tokens: list[Token] = []
        for unit in units:
            texts = unit.cells if unit.kind == "row" else [unit.text]
            for text in texts:
                tokens.extend(token for token in tokenize(text) if tokens_equal(spec, token))
        if tokens and all(token.sup_lost for token in tokens):
            count += 1
    return count


def forbidden_check(results: Sequence[Result], item: GoldenItem) -> list[dict]:
    """误导值：与 key 绑在同一行/句（有列名时只看对应列；表头丢失的行不判）。

    annotated=True 只表示行/句级标注（豁免）；只有文档级提示的照样算误导，doc_notice 记来源。
    """
    hits: list[dict] = []
    ctx = MatchContext(item.key, (), COLUMNS_STRICT, True)
    for result in results:
        notice = document_notice(result)
        units = result.units
        for forbidden in item.forbidden:
            probe = Expect(forbidden.field, forbidden.value, None)
            spec = parse_value(forbidden.value)
            for position, unit in enumerate(units):
                if unit.kind == "row":
                    if not unit.header_ok:
                        continue  # 表头丢失：不再整行判误导值
                    if not row_key_ok(unit, item.key, [probe]):
                        continue
                    columns, _ = resolve_columns(unit.paths, forbidden.field)
                    if forbidden.field and not columns:
                        continue  # 列名对不上：不判
                    bound = expect_in_row(unit, probe, columns_mode=COLUMNS_STRICT, ctx=ctx)
                else:
                    # “—”在正文里无法定位（期望值里它被当作“不要求”），误导值里直接跳过。
                    if spec.is_dash or (item.key and not key_in_sentence(item.key, unit.text)):
                        continue
                    bound = expect_in_sentence(unit, probe)
                if not bound:
                    continue
                annotation = local_annotation(result, units, position)
                hits.append(
                    {
                        "rank": result.rank,
                        "document": result.document_name,
                        "field": forbidden.field,
                        "value": forbidden.value,
                        "annotated": annotation is not None,
                        "annotation": annotation,
                        "doc_notice": notice if annotation is None else None,
                        "source": unit.source,
                        "text": unit.text[:200],
                    }
                )
                break
    return hits


REASON_TEXT = {
    "found": "命中",
    "no_results": "没有返回任何结果",
    "parent_only": "数值只在 parent_text（上下文）里，网页默认不显示",
    "no_header": "表格没有表头（续表丢表头），题目有多个列，无法定位列",
    "column_mismatch": "目标行在，但列名缺失或对不上（分不清是哪一列的值）",
    "wrong_doc": "数值在别的文档里找到，但出处不是题目指定的原件",
    "value_mismatch": "目标行/句在，但数值不对或缺失",
    "row_missing": "出处文件找到了，但返回片段里没有目标行/句",
    "doc_missing": "出处文件没进前几条",
    "not_found": "没找到",
}


def diagnose_reason(
    results: Sequence[Result],
    item: GoldenItem,
    *,
    found_rank: int | None,
    with_parent_rank: int | None,
    loose_rank: int | None,
    headerless_rank: int | None,
    any_doc_rank: int | None,
    doc_hit: int | None,
    expected_ids: set[str] | None = None,
) -> str:
    if found_rank is not None:
        return "found"
    if not results:
        return "no_results"
    if with_parent_rank is not None:
        return "parent_only"
    if headerless_rank is not None:
        return "no_header"
    if loose_rank is not None:
        return "column_mismatch"
    if any_doc_rank is not None:
        return "wrong_doc"
    content = [expect for expect in item.expect if not is_meta(expect)]
    selected = _selected_results(results, item, "expected", expected_ids)
    if item.key and any(
        unit_has_key(unit, item.key, content)
        for result in selected
        for unit in result.visible_units
    ):
        return "value_mismatch"
    if doc_hit is not None:
        return "row_missing"
    if item.expected_docs:
        return "doc_missing"
    return "not_found"


def diagnose(
    results: Sequence[Result],
    item: GoldenItem,
    found_rank: int | None,
    loose_rank: int | None,
    doc_hit: int | None,
) -> str:
    """兼容旧接口：返回中文诊断。"""
    reason = diagnose_reason(
        results,
        item,
        found_rank=found_rank,
        with_parent_rank=None,
        loose_rank=loose_rank,
        headerless_rank=None,
        any_doc_rank=None,
        doc_hit=doc_hit,
    )
    return REASON_TEXT[reason]


def negative_check(results: Sequence[Result], query: str) -> dict:
    standards = [match_form(item) for item in _STANDARD_IN_QUERY.findall(normalize_text(query))]
    scores = [result.score for result in results if result.score is not None]
    echoed = []
    for result in results:
        haystack = match_form(
            " ".join([result.document_name, result.standard_no or "", result.full_text()])
        )
        if any(standard and standard in haystack for standard in standards):
            echoed.append(result.rank)
    return {
        "result_count": len(results),
        "top_score": max(scores) if scores else None,
        "query_standards": standards,
        "standard_echoed": bool(echoed),
        "echo_ranks": echoed,
    }


def provenance_stats(results: Sequence[Result]) -> dict:
    return {
        "results": len(results),
        "with_standard_no": sum(1 for result in results if result.standard_no),
        "with_lifecycle_status": sum(1 for result in results if result.lifecycle_status),
        "with_amendment_notice": sum(1 for result in results if result.amendment_notice),
        "top1": (
            {
                "standard_no": results[0].standard_no,
                "lifecycle_status": results[0].lifecycle_status,
                "amendment_notice": results[0].amendment_notice,
            }
            if results
            else None
        ),
    }


def _formula_ranks(
    results: Sequence[Result],
    item: GoldenItem,
    expected_ids: set[str] | None,
) -> dict:
    spec = item.formula
    assert spec is not None
    expected = _selected_results(results, item, "expected", expected_ids)
    visible = [formula_check(result, spec, include_parent=False) for result in expected]
    with_parent = [formula_check(result, spec, include_parent=True) for result in expected]
    any_doc = [formula_check(result, spec, include_parent=False) for result in results]

    def first(checks: list[dict]) -> int | None:
        return next((check["rank"] for check in checks if check["ok"]), None)

    passing = [check for check in visible if check["ok"]]
    detail = passing[0] if passing else None
    if detail is None:
        pool = visible or any_doc
        if pool:
            detail = max(
                pool,
                key=lambda check: (
                    check["number_ok"],
                    -len(check["tokens_missing"]),
                    check["definitions_found"],
                ),
            )
    return {
        "formula_rank": first(visible),
        "formula_with_parent_rank": first(with_parent),
        "formula_any_doc_rank": first(any_doc),
        "formula_detail": detail,
        "formula_sup_lost": len(detail["tokens_sup_lost"]) if detail and detail["ok"] else 0,
    }


def evaluate(
    results: Sequence[Result],
    item: GoldenItem,
    *,
    query: str = "",
    expected_ids: set[str] | None = None,
) -> dict:
    """一道题（一个问法、一个接口）的全部判定，返回可写进 items.jsonl 的字典。"""
    content_or_meta = bool(item.expect)
    outcome: dict[str, Any] = {
        "n_results": len(results),
        "top_docs": [
            {
                "rank": result.rank,
                "document": result.document_name,
                "kind": result.kind,
                "pages": result.pages,
                "score": result.score,
            }
            for result in results
        ],
        "provenance": provenance_stats(results),
    }
    if item.is_negative:
        outcome["negative"] = negative_check(results, query or item.query)
        outcome.update(
            found_applicable=False,
            doc_applicable=False,
            forbidden_applicable=False,
            formula_applicable=False,
            found_rank=None,
            found_any_doc_rank=None,
            found_with_parent_rank=None,
            loose_rank=None,
            doc_rank=None,
            reason=None,
            no_header=False,
            superscript_lost=0,
            forbidden_hit=None,
            forbidden_hit_doc_notice=None,
            forbidden_hits=[],
            formula_rank=None,
            formula_with_parent_rank=None,
            diagnosis="（反例题，只统计不判对错）",
        )
        return outcome
    found_applicable = content_or_meta and bool(item.expected_docs)
    common = {"expected_ids": expected_ids}
    found = with_parent = any_doc = loose = headerless = None
    evidence = loose_evidence = None
    superscript_lost = 0
    if found_applicable:
        hit = find_evidence(results, item, docs="expected", include_parent=False, **common)
        if hit is not None:
            result, unit = hit
            found = result.rank
            evidence = (
                _evidence(result, unit)
                if unit is not None
                else {
                    "rank": result.rank,
                    "document": result.document_name,
                    "source": "metadata",
                    "text": "",
                    "columns": [],
                }
            )
            superscript_lost = superscript_lost_count(result, item, include_parent=False)
        with_parent, _ = find_rank(results, item, docs="expected", include_parent=True, **common)
        any_doc, _ = find_rank(results, item, docs="any", include_parent=False, **common)
        if found is None:
            loose, loose_evidence = find_rank(
                results,
                item,
                columns_mode=COLUMNS_IGNORE,
                docs="expected",
                include_parent=False,
                **common,
            )
            ctx = MatchContext.for_item(item)
            if not ctx.allow_headerless:
                headerless, _ = find_rank(
                    results,
                    item,
                    docs="expected",
                    include_parent=False,
                    allow_headerless=True,
                    **common,
                )
        else:
            loose, loose_evidence = found, evidence
    rank_doc = doc_rank(results, item.expected_docs, expected_ids)
    hits = forbidden_check(results, item) if item.forbidden else []
    misleading = [hit for hit in hits if not hit["annotated"]]
    formula: dict[str, Any] = {
        "formula_rank": None,
        "formula_with_parent_rank": None,
        "formula_any_doc_rank": None,
        "formula_detail": None,
        "formula_sup_lost": 0,
    }
    if item.formula is not None:
        formula = _formula_ranks(results, item, expected_ids)
    reason = (
        diagnose_reason(
            results,
            item,
            found_rank=found,
            with_parent_rank=with_parent,
            loose_rank=loose,
            headerless_rank=headerless,
            any_doc_rank=any_doc,
            doc_hit=rank_doc,
            expected_ids=expected_ids,
        )
        if found_applicable
        else None
    )
    outcome.update(
        found_applicable=found_applicable,
        doc_applicable=bool(item.expected_docs),
        forbidden_applicable=bool(item.forbidden),
        formula_applicable=item.formula is not None,
        found_rank=found,
        found_any_doc_rank=any_doc,
        found_with_parent_rank=with_parent,
        loose_rank=loose,
        evidence=evidence or loose_evidence,
        reason=reason,
        no_header=reason == "no_header",
        superscript_lost=superscript_lost + formula["formula_sup_lost"],
        doc_rank=rank_doc,
        forbidden_hit=(bool(misleading) if item.forbidden else None),
        forbidden_hit_doc_notice=(
            any(hit["doc_notice"] for hit in misleading) if item.forbidden else None
        ),
        forbidden_hits=hits,
        formula_rank=formula["formula_rank"],
        formula_with_parent_rank=formula["formula_with_parent_rank"],
        formula_any_doc_rank=formula["formula_any_doc_rank"],
        formula_detail=formula["formula_detail"],
        diagnosis=(
            REASON_TEXT[reason]
            if reason
            else ("公式完整" if formula["formula_rank"] else "公式不完整或没找到")
        ),
    )
    return outcome
