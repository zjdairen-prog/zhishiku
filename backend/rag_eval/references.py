"""题库 reference_contexts 的解析：还原成表格（带列名路径）和正文。

完美检索自检（selfcheck）用它造“完美检索结果”；RAGAS 用它把参考原文投影成和知识库返回同样
形状的表格行（去掉“MAC ”“PC-TWA ”这类标签、去掉“列名路径/”前缀），再比字符串相似度。

支持的写法（一条 reference_contexts 一行）：

- 正文：原样抄，不含 “ | ”。
- “列名路径/单元格”：
  ``粉尘种类/矽尘 | 游离SiO₂含量W/%/10≤W≤50 | 时间加权平均容许浓度/(mg·m⁻³)/总尘/1``；
  多层表头用 “/” 连成路径，括号里的 “/”（μW/cm²）、字母之间的 “/”（g/m³、GBZ/T）不算分隔。
- 表头行：``表26 作业场所空气中粉尘职业接触限值 | 粉尘种类 | 游离SiO₂含量W/% | …``，
  后面的数据行可以写成“列名路径/单元格”，也可以原样写单元格（按位置对应列）。
- GBZ 2.1 风格：``表1 序号224 | 中文名 English | CAS号 … | 子项 铅尘 | MAC ― | PC-TWA 0.05 | …``
  （第一格以“序号N”或“：N”结尾，其余格是“标签 值”）。
- 表题：单独一行、紧挨在表格行前面的短句“表A.2 警示标识牌的尺寸 单位为米”。

只有单元格、既没有列名路径也没有表头行的表格行，还原不出表头（自检会说明原因）。
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from rag_eval.matching import expand_table_rows, split_path
from rag_eval.numbers import match_form, normalize_text

# GBZ 2.1 行：“表1 序号224 | 中文名 … | CAS号 … | 子项 … | MAC … | PC-TWA …”
_G1_SERIAL = re.compile(r"^(?P<caption>.*?)(?:序号\s*|[：:]\s*)(?P<serial>\d{1,4})\s*$")
_CAPTION = re.compile(r"^\s*(?:续)?表\s*[A-Z]?\.?\s*\d+")
_TABLE_NO = re.compile(r"表\s*([A-Z]?\.?\s*\d+(?:\.\d+)*)")
_G1_LABELS = (
    "临界不良健康效应",
    "职业接触生物限值",
    "化学有害因素名称",
    "生物监测指标",
    "PC-TWA总尘",
    "PC-TWA呼尘",
    "PC-STEL",
    "PC-TWA",
    "立项名称",
    "采样时间",
    "CAS号",
    "子项",
    "备注",
    "MAC",
)
_G1_ORDER = (
    "序号",
    "中文名",
    "英文名",
    "CAS号",
    "子项",
    "子项CAS号",
    "MAC",
    "PC-TWA",
    "PC-STEL",
    "PC-TWA总尘",
    "PC-TWA呼尘",
    "生物监测指标",
    "职业接触生物限值",
    "采样时间",
    "立项名称",
    "化学有害因素名称",
    "临界不良健康效应",
    "备注",
)
_G1_PATHS = {
    "MAC": "OELs mg/m³/MAC",
    "PC-TWA": "OELs mg/m³/PC-TWA",
    "PC-STEL": "OELs mg/m³/PC-STEL",
    "PC-TWA总尘": "PC-TWA mg/m³/总尘",
    "PC-TWA呼尘": "PC-TWA mg/m³/呼尘",
}
_FOOTNOTE_MARKS = re.compile(r"[\u1d43-\u1d5b\u1d9c-\u1dbf\u02b0-\u02b8]")
_OPEN = "([（【{"
_CLOSE = ")]）】}"


def _is_caption(text: str) -> bool:
    """“表A.2 警示标识牌的尺寸 单位为米”是表题；“表2 表下注：……。”不是。"""
    return bool(_CAPTION.match(text)) and len(text) <= 60 and not re.search(r"[：:。;；]", text)


@dataclass
class TableBlock:
    caption: str = ""
    paths: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)

    @property
    def headerless(self) -> bool:
        return not any(self.paths)


@dataclass
class Parsed:
    tables: list[TableBlock] = field(default_factory=list)
    prose: list[str] = field(default_factory=list)
    order: list[tuple[str, int]] = field(default_factory=list)
    # 第 i 条参考原文 → ("row", 表序号, 行序号) | ("prose", 段序号) | ("header",) | ("caption",)
    ref_map: dict[int, tuple] = field(default_factory=dict)


def split_cell(cell: str) -> list[str]:
    """“列名路径/单元格”按 “/” 切段：括号里的不切，字母/字母之间的（g/m³、GBZ/T、5d/w）不切。"""
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for index, char in enumerate(cell):
        if char in _OPEN:
            depth += 1
        elif char in _CLOSE:
            depth = max(0, depth - 1)
        if char == "/" and depth == 0:
            before = cell[index - 1] if index > 0 else ""
            after = cell[index + 1] if index + 1 < len(cell) else ""
            if re.match(r"[A-Za-zμΩ]", before) and re.match(r"[A-Za-zμΩ]", after):
                current.append(char)
                continue
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    parts.append("".join(current))
    return [part.strip() for part in parts]


def _value_like(segment: str) -> bool:
    text = segment.strip()
    return not text or bool(re.match(r"(?:[≤≥<>~]|-{1,3}$|\d)", text))


def _header_key(text: str) -> str:
    return match_form(_FOOTNOTE_MARKS.sub("", text))


def _split_with_header(cell: str, path: str) -> tuple[str, str] | None:
    wanted = _header_key(path)
    for index, char in enumerate(cell):
        if char == "/" and _header_key(cell[:index]) == wanted:
            return cell[:index].strip(), cell[index + 1 :].strip()
    return None


def _infer_columns(lines: list[list[str]], header: list[str] | None) -> TableBlock:
    width = max(len(line) for line in lines)
    lines = [line + [""] * (width - len(line)) for line in lines]
    paths: list[str] = []
    values = [[""] * width for _ in lines]
    for column in range(width):
        cells = [line[column] for line in lines]
        if header and column < len(header):
            # 表头已知：能按“表头/值”拆的就拆，拆不了的说明这一格原样写的就是值
            paths.append(header[column])
            for row, cell in enumerate(cells):
                split = _split_with_header(cell, header[column])
                values[row][column] = split[1] if split else cell
            continue
        segments = [split_cell(cell) for cell in cells]
        if len(cells) >= 2:
            size = 0
            limit = min(len(parts) - 1 for parts in segments)
            while size < limit and all(parts[size] == segments[0][size] for parts in segments):
                size += 1
        else:
            parts = segments[0]
            first_value = next(
                (index for index in range(1, len(parts)) if _value_like(parts[index])), None
            )
            size = first_value if first_value is not None else max(0, len(parts) - 1)
        paths.append("/".join(segments[0][:size]))
        for row, parts in enumerate(segments):
            values[row][column] = "/".join(parts[size:])
    return TableBlock(paths=paths, rows=values)


def _g1_row(cells: list[str]) -> dict[str, str]:
    row: dict[str, str] = {}
    unlabeled = 0
    for cell in cells:
        label = next(
            (
                name
                for name in _G1_LABELS
                if cell == name or cell.startswith(name + " ") or cell.startswith(name + "\u3000")
            ),
            None,
        )
        if label is None:
            unlabeled += 1
            name = {1: "中文名", 2: "英文名"}.get(unlabeled, f"其他{unlabeled}")
            row[name] = cell
            continue
        value = cell[len(label) :].strip()
        if label == "CAS号" and "CAS号" in row:
            label = "子项CAS号"
        row[label] = value
    return row


def parse_references(refs: Sequence[str]) -> Parsed:
    """把一道题的 reference_contexts 还原成表格块和正文（文字先做轻度规范化）。"""
    parsed = Parsed()
    texts = [normalize_text(ref, keep_minus=True) for ref in refs]
    g1_tables: dict[tuple, int] = {}
    g1_rows: dict[int, list[dict[str, str]]] = defaultdict(list)
    block_lines: list[list[str]] = []
    block_refs: list[int] = []
    block_header: list[str] | None = None
    block_caption = ""
    pending_caption = ""

    def flush() -> None:
        nonlocal block_lines, block_refs, block_header, block_caption
        if block_lines:
            table = _infer_columns(block_lines, block_header)
            table.caption = block_caption
            parsed.tables.append(table)
            parsed.order.append(("table", len(parsed.tables) - 1))
            for row, ref_index in enumerate(block_refs):
                parsed.ref_map[ref_index] = ("row", len(parsed.tables) - 1, row)
        block_lines, block_refs, block_header, block_caption = [], [], None, ""

    for index, text in enumerate(texts):
        if " | " not in text:
            next_is_table = index + 1 < len(texts) and " | " in texts[index + 1]
            if _is_caption(text) and next_is_table:
                flush()
                pending_caption = text
                parsed.ref_map[index] = ("caption",)
                continue
            flush()
            parsed.prose.append(text)
            parsed.ref_map[index] = ("prose", len(parsed.prose) - 1)
            if ("prose", 0) not in parsed.order:
                parsed.order.append(("prose", 0))
            continue
        cells = [cell.strip() for cell in text.split(" | ")]
        serial = _G1_SERIAL.match(cells[0])
        if serial and "/" not in cells[0]:
            flush()
            caption = (pending_caption or serial.group("caption")).strip(" ：:")
            pending_caption = ""
            row = _g1_row(cells[1:])
            row["序号"] = serial.group("serial")
            number = _TABLE_NO.findall(caption)
            group = (
                "修改单" in caption,
                re.sub(r"\s", "", number[-1]) if number else "",
                tuple(sorted(label for label in row if label != "子项CAS号")),
            )
            if group not in g1_tables:
                parsed.tables.append(TableBlock(caption=caption))
                g1_tables[group] = len(parsed.tables) - 1
                parsed.order.append(("table", g1_tables[group]))
            g1_rows[g1_tables[group]].append(row)
            parsed.ref_map[index] = ("row", g1_tables[group], len(g1_rows[g1_tables[group]]) - 1)
            continue
        if _CAPTION.match(cells[0]) and not re.search(r"[：:。]", cells[0]):
            flush()
            block_caption = cells[0]
            block_header = cells[1:]
            pending_caption = ""
            parsed.ref_map[index] = ("header",)
            continue
        if block_lines and len(cells) != len(block_lines[0]):
            header, caption = block_header, block_caption
            flush()
            if header and len(header) == len(cells):
                block_header, block_caption = header, caption
        if not block_lines and pending_caption:
            block_caption, pending_caption = pending_caption, ""
        block_lines.append(cells)
        block_refs.append(index)
    flush()
    for table_index, rows in g1_rows.items():
        labels = [label for label in _G1_ORDER if any(label in row for row in rows)]
        labels += sorted({label for row in rows for label in row} - set(labels))
        table = parsed.tables[table_index]
        table.paths = [_G1_PATHS.get(label, label) for label in labels]
        table.rows = [[row.get(label, "") for label in labels] for row in rows]
    return parsed


def reference_texts(refs: Sequence[str]) -> list[str]:
    """RAGAS 用：参考原文投影成知识库返回的形状（表格行只留单元格值，用“ | ”连接；正文原样）。
    表头行、表题不单独当参考原文。"""
    parsed = parse_references(refs)
    out: list[str] = []
    for index, ref in enumerate(refs):
        kind = parsed.ref_map.get(index, ("prose",))
        if kind[0] == "row":
            row = parsed.tables[kind[1]].rows[kind[2]]
            out.append(" | ".join(cell for cell in row if cell.strip()))
        elif kind[0] == "prose":
            out.append(normalize_text(ref))
    return [text for text in out if text.strip()]


# ---------------------------------------------------------------------------
# 表格 → HTTP 的 rows（rowspan/colspan）与 MCP 的 table_markdown
# ---------------------------------------------------------------------------


def header_rows(paths: Sequence[str]) -> list[list[dict]]:
    """列名路径 → 多层表头（共同前缀横向合并，较浅的列纵向合并）。"""
    levels = [split_path(path) or [""] for path in paths]
    depth = max((len(level) for level in levels), default=1)
    covered: set[tuple[int, int]] = set()
    rows: list[list[dict]] = [[] for _ in range(depth)]
    width = len(levels)
    for row in range(depth):
        column = 0
        while column < width:
            if (row, column) in covered or row >= len(levels[column]):
                column += 1
                continue
            level = levels[column]
            span = 1
            while (
                column + span < width
                and (row, column + span) not in covered
                and len(levels[column + span]) > row
                and levels[column + span][: row + 1] == level[: row + 1]
            ):
                span += 1
            last = all(len(levels[column + k]) == row + 1 for k in range(span))
            rowspan = depth - row if last else 1
            for dr in range(rowspan):
                for dc in range(span):
                    covered.add((row + dr, column + dc))
            rows[row].append({"text": level[row], "rowspan": rowspan, "colspan": span})
            column += span
    return [row for row in rows if row]


def table_dict(table: TableBlock) -> dict:
    """照 services/retrieval/service.py::_table_payload 的字段造 HTTP 的 table。"""
    head = header_rows(table.paths) if not table.headerless else []
    body = [[{"text": cell, "rowspan": 1, "colspan": 1} for cell in row] for row in table.rows]
    rows = head + body
    expanded = expand_table_rows(rows)
    return {
        "id": "selfcheck",
        "caption": table.caption or None,
        "header": "| " + " | ".join(cell["text"] for cell in rows[0]) + " |" if rows else "",
        "total_rows": len(expanded),
        "row_count": len(expanded),
        "column_count": max((len(row) for row in expanded), default=0),
        "row_range": [1, len(expanded)],
        "rows": rows,
    }


def mcp_table_markdown(table: dict) -> str:
    """和服务端 mcp/server.py::_table_markdown 相同的形状（表题、“表头”行、行号、<br>）。"""
    expanded = expand_table_rows(table.get("rows") or [])
    lines: list[str] = []
    if table.get("caption"):
        lines.append(f"表题：{table['caption']}")
    for index, row in enumerate(expanded):
        cells = [str(cell).replace("|", "\\|").replace("\n", "<br>") for cell in row]
        label = "表头" if index == 0 else str(index)
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
        if index == 0:
            lines.append("| --- |" + "|".join([" --- "] * len(cells)) + "|")
    return "\n".join(lines)
