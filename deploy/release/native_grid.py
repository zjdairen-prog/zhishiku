"""Read the ruled air/dust tables of the registered GBZ 2.1 files.

This is a search aid, not a limit decision. Data come exclusively from the
submitted PDF. The edition-specific map contains locators, never limit values.
"""

from __future__ import annotations

import hashlib
import itertools
import re
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from unicodedata import normalize

from occupational_health.services.extraction.pdf_reader import _reader, layout
from occupational_health.services.extraction.table_html import (
    TableCell,
    canonical_rows,
    expand_rows,
    parse_html_table,
    rows_to_html,
)
from occupational_health.services.reporting.checked_limits import AIR
from occupational_health.services.reporting.verified import AMENDMENTS

MAIN = "1fda5167317a55be7db01f98645bb50ae9c514127fcc3d95dbf90010264a0d02"
SECOND = "3c89643c40c05aba8e03a0573f5ec8bf9d2324b3a250507885878c0ebc9abee5"
DIGESTS = frozenset((MAIN, SECOND))
# Printed start serial on each physical page, plus a terminal sentinel.
_RANGES = {
    MAIN: (
        (
            1,
            7,
            (
                1,
                18,
                35,
                47,
                63,
                80,
                93,
                110,
                124,
                138,
                154,
                171,
                186,
                204,
                215,
                223,
                234,
                251,
                262,
                278,
                292,
                307,
                321,
                338,
                357,
                359,
            ),
        ),
        (2, 32, (1, 19, 33, 49, 50)),
    ),
    SECOND: ((1, 1, (359, 360)),),
}
_SUBHEADS = {1: ("MAC", "PC-TWA", "PC-STEL"), 2: ("总尘", "呼尘")}
_DASH = {"―", "—", "-"}
_CAS = re.compile(r"([1-9][0-9]{1,6})-([0-9]{2})-([0-9])(?:\([A-Z][a-z]?\))?")
# Never duplicate the focused rows. #12 in the base document is superseded,
# even if the user has not yet acquired the replacement file.
_RESERVED = {12, *(int(r.serial) for r in AIR.values())}
_NOTE = "双引擎按格核对，保留横线和备注。仅供定位，另核表注、附录和项目条件。"


def _pages(digest):
    for table, first, bounds in _RANGES.get(digest, ()):
        for page, (a, b) in enumerate(itertools.pairwise(bounds), first):
            yield page, table, range(a, b)


def _reserved(table, serial):
    return table == 1 and serial in _RESERVED


def targets(digest):
    """Candidate keys only. A candidate is not proof of a successful extraction."""
    return {
        f"t{table}-{serial}": page
        for page, table, numbers in _pages(digest)
        for serial in numbers
        if not _reserved(table, serial)
    }


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _compact(value):
    return "".join(value.split())


def _lines(value):
    return [_compact(line) for line in value.splitlines() if line.strip()]


def _check_cells(layer, height, boxes, values, *, body=False):
    """Compare the PDFMiner grid to independently clipped PDFium glyphs."""
    for index, (box, value) in enumerate(zip(boxes, values, strict=True)):
        if box is None and value is None and not body:
            continue
        _require(box and value and value.strip(), "单元格缺失或跨行未闭合")
        _require(not re.search(r"[|\x00-\x09\x0b-\x1f�□]|\(cid:", value), "字符不可靠")
        left, top, right, bottom = box
        other = layer.get_text_bounded(left, height - bottom, right, height - top)
        # Even when concatenated digits agree, a lost physical line could
        # change a pair of limits into a single, wrong decimal.
        if body and 3 <= index < len(values) - 2:
            same = _lines(value) == _lines(other)
        else:
            same = _compact(value) == _compact(other)
        _require(same, f"第{index + 1}列两次读取不一致")


def _header(table, raw):
    columns = _SUBHEADS[table]
    span = len(columns)
    first = [
        "序号",
        "中文名",
        "英文名",
        "化学文摘号CAS号",
        ("OELs" if table == 1 else "PC-TWA") + "mg/m3",
        *([None] * (span - 1)),
        "临界不良健康效应",
        "备注",
    ]
    second = [None] * 4 + list(columns) + [None] * 2
    for actual, expected in zip(raw[:2], (first, second), strict=True):
        _require(
            [_compact(s) if s else s for s in actual] == expected,
            "复合表头、单位或列顺序不符",
        )
    return [
        [
            [s.replace("\n", " ").replace("mg/m3", "mg/m³"), 1, span]
            if i == 4
            else [_compact(s), 2, 1]
            for i, s in enumerate(raw[0])
            if s
        ],
        [_compact(s) for s in raw[1] if s],
    ]


def _cas(value, *, allow_dash=False):
    text = _compact(value)
    if allow_dash and text in _DASH:
        return text
    # A hard wrap can occur inside an identifier. Join only within this
    # physical cell and never invent a separator or a missing check digit.
    physical = _lines(value)
    separate = len(physical) > 1 and all(_CAS.fullmatch(s) for s in physical)
    atoms = physical if separate else normalize("NFKC", text).split(";")
    seen = set()
    for atom in atoms:
        if atom.startswith("(") and atom.endswith(")"):
            atom = atom[1:-1]
        match = _CAS.fullmatch(atom)
        _require(match, "CAS号残缺或分隔关系不明")
        digits = match[1] + match[2]
        total = sum(i * int(c) for i, c in enumerate(reversed(digits), 1))
        _require(
            total % 10 == int(match[3]) and digits not in seen, "CAS号校验失败或重复"
        )
        seen.add(digits)
    return "\n".join(physical) if separate else re.sub(r"(?<=[;；])", "\n", text)


def _numbers(table, values, *, heading=False):
    numbers = []
    for value in values:
        if value in _DASH:
            numbers.append(None)
        else:
            _require(
                re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", value)
                and Decimal(value) > 0,
                "多档数值、特殊单位或缺损数字",
            )
            numbers.append(Decimal(value))
    if heading:
        _require(not any(numbers), "分组标题含数值")
    elif table == 1:
        mac, twa, stel = numbers
        _require(
            (mac and not twa and not stel)
            or (not mac and twa and (not stel or stel >= twa)),
            "三类限值列关系异常",
        )
    else:
        total, respirable = numbers
        _require(
            total and (not respirable or total >= respirable), "总尘与呼尘列关系异常"
        )


def _aligned(page, cells, columns, count):
    """The last N labels and all N values must share the same baselines."""
    anchors = []
    for column in columns:
        glyphs = page.crop(cells[column]).chars
        tops = sorted(c["top"] for c in glyphs if c["text"].strip() and c["size"] >= 7)
        lines = []
        for y in tops:
            if not lines or y - lines[-1] > 3:
                lines.append(y)
        _require(
            len(lines) >= count if column < 4 else len(lines) == count, "分档行数不一致"
        )
        anchors.append(lines[-count:])
    for line in zip(*anchors, strict=True):
        _require(max(line) - min(line) <= 3.5, "项目条件与数值基线错位")


def _tiers(table, serial, row, page, cells):
    """Only split registered multi-line shapes. Never guess glued decimals."""
    if table == 2:
        # Three distinct concentration bands or material types. The printed
        # common name stays with each tier, including its qualifying condition.
        _require(serial in (22, 40), "多档单位或CAS归属待核")
        n = 3
        parts = [s.splitlines() for s in row]
        _require(
            len(parts[1]) == len(parts[2]) == (4 if serial == 40 else 5)
            and len(parts[4]) == len(parts[5]) == n,
            "分档条件或数值不全",
        )
        _aligned(page, cells, (1, 2, 4, 5), n)
        if serial == 40:
            cas = _cas(row[3])
            _require(len(parts[7]) == 1, "备注范围待核")
        else:
            _require(
                len(parts[3]) == len(parts[7]) == n
                and all(x in _DASH for x in parts[3] + parts[7]),
                "分档标识不完整",
            )
        output = []
        for i in range(-n, 0):
            names = ["\n".join([*p[:-n], p[i]]) for p in parts[1:3]]
            if serial == 40:
                # Both language columns must carry identical inequalities.
                bands = [
                    re.sub(
                        r"[^0-9.%≤≥<>]", "", normalize("NFKC", p[i]).replace("SiO2", "")
                    )
                    for p in parts[1:3]
                ]
                _require(bands[0] == bands[1] and "%" in bands[0], "分档边界不一致")
            values = [p[i] for p in parts[4:6]]
            _numbers(table, values)
            output.append(
                [
                    row[0],
                    *names,
                    cas if serial == 40 else parts[3][i],
                    *values,
                    row[6],
                    row[7] if serial == 40 else parts[7][i],
                ]
            )
        return output

    # Keep the printed group name and group CAS on a separate line. There
    # is no numeric entry there. Never assign that CAS to a specific subtype.
    _require(serial in (107, 224, 282, 313), "多档化学物质归属待核")
    n = 4 if serial == 313 else 2
    parts = [s.splitlines() for s in row]
    _require(
        len(parts[1]) == len(parts[2]) == n + (2 if serial == 224 else 1)
        and len(parts[3]) == n + 1
        and all(len(p) == n for p in parts[4:7]),
        "分档项目不全",
    )
    _aligned(page, cells, (1, 2, 3, 4, 5, 6), n)
    common = ["".join(parts[1][:-n]), " ".join(parts[2][:-n]), _cas(parts[3][0])]
    result = [[[row[0], n + 1, 1], *common, "", "", ""]]
    for i in range(-n, 0):
        values = [p[i] for p in parts[4:7]]
        _numbers(table, values, heading=(serial == 313 and i == -3))
        result.append(
            [parts[1][i], parts[2][i], _cas(parts[3][i], allow_dash=True), *values]
        )
    for index in (7, 8):
        if serial == 107 or (index == 8 and serial != 224):
            _require(len(parts[index]) == n, "分档效应或备注不全")
            result[0].append("")
            for line, extra in zip(result[1:], parts[index], strict=True):
                line.append(extra)
        else:
            result[0].append([_compact(row[index]), n + 1, 1])
    return result


def _body(table, serial, row, page, cells):
    _require(row[0] == str(serial) and all(row), "序号或单元格缺失")
    if any("\n" in value for value in row[4:-2]):
        return _tiers(table, serial, row, page, cells)
    _numbers(table, row[4:-2])
    cas = _cas(row[3], allow_dash=table == 2 or serial in {33, 111, 115, 156, 236})
    remark = _compact(row[-1])
    _require(
        remark in _DASH
        or re.fullmatch(
            r"(?:皮|敏|G1|G2[AB])(?:\([^()]+\))?(?:[,;](?:皮|敏|G1|G2[AB])(?:\([^()]+\))?)*",
            normalize("NFKC", remark),
        ),
        "备注或条件不明",
    )
    if table == 1:
        for digest, change in AMENDMENTS.items():
            for item in change["changes"]:
                if item.get("medium") != "空气":
                    continue
                identity = (_compact(row[1]), cas)
                revised = (item["subject"], item["cas"])
                if digest == SECOND and serial == 359:
                    _require(
                        identity == revised and item["locator"] == "4.1 表1 序号359",
                        "新增行与修改单不符",
                    )
                elif identity[0] == revised[0] or revised[1] in re.split(
                    r"[;；\n]", cas
                ):
                    raise ValueError("涉及修改单")
    return [
        [
            row[0],
            _compact(row[1]),
            " ".join(row[2].split()),
            cas,
            *row[4:-2],
            _compact(row[-2]),
            remark,
        ]
    ]


def _round_trip(rows):
    parsed = [
        [TableCell(c) if isinstance(c, str) else TableCell(*c) for c in line]
        for line in rows
    ]
    issues = []
    expand_rows(parsed, layout_issues=issues)
    restored = canonical_rows(parse_html_table(rows_to_html(parsed)))
    _require(not issues and parsed == restored, "转换后行列或字符发生变化")


def _read_grid(page, layer, table, numbers):
    grids = [
        g for g in page.find_tables() if len(g.columns) == len(_SUBHEADS[table]) + 6
    ]
    _require(len(grids) == 1, "唯一网格无法定位")
    grid = grids[0]
    top = grid.bbox[1]
    above = _compact(page.crop((0, 0, page.width, top)).extract_text())
    _require(
        above
        == _compact(
            layer.get_text_bounded(0, page.height - top, page.width, page.height)
        )
        and "GBZ2.1—2019" in above,
        "版本或标题不一致",
    )
    if numbers.start == 359:
        _require(
            above.endswith("第2号修改单一、第4.1条的表1增加序号359，内容为：")
            and "该修改单自2025年5月1日起实施。" in _compact(page.extract_text())
            and AMENDMENTS.get(SECOND, {}).get("effective") == "2025-05-01",
            "修改单序号或施行日不符",
        )
    elif numbers.start == 1:
        name = "化学有害因素" if table == 1 else "粉尘"
        _require(
            above.endswith(f"表{table}工作场所空气中{name}职业接触限值"), "首表标题不符"
        )
    else:
        _require(above.endswith(f"表{table}（续）"), "续表标题不符")
    raw = grid.extract(y_tolerance=5)
    extra = {31: 1, 35: 2}.get(page.page_number, 0)
    _require(
        len(raw) == len(numbers) + 2 + extra
        and [line[0] for line in raw[2 : 2 + len(numbers)]] == list(map(str, numbers)),
        "序号重复、断行或跨页残行",
    )
    for i in (0, 1, *range(2 + len(numbers), len(raw))):
        _check_cells(layer, page.height, grid.rows[i].cells, raw[i])
    return grid, raw, _header(table, raw)


def evidence(path: Path, digest: str):
    """Return single-page evidence and explicit holds for every printed serial."""
    _require(digest in DIGESTS, "未登记的表格版本")
    data = Path(path).read_bytes()
    _require(hashlib.sha256(data).hexdigest() == digest, "原件发生变化")
    pages = {p: (t, ns) for p, t, ns in _pages(digest)}
    result = {"items": [], "rejected": [], "reserved": []}
    with layout(data, pages=sorted(pages)) as pdf, _reader(data) as doc:
        _require(
            [page.page_number for page in pdf.pages] == list(pages), "原件页数不符"
        )
        for page in pdf.pages:
            p = page.page_number
            table, numbers = pages[p]
            with closing(doc[p - 1]) as reader, closing(reader.get_textpage()) as layer:
                try:
                    grid, raw, header = _read_grid(page, layer, table, numbers)
                    issue = ""
                except (ValueError, IndexError, TypeError) as exc:
                    issue = str(exc) or "页面结构异常"
                for i, serial in enumerate(numbers, 2):
                    status = {"page": p, "table": table, "serial": serial}
                    if _reserved(table, serial):
                        result["reserved"].append(status)
                        continue
                    try:
                        _require(not issue, issue)
                        cells = grid.rows[i].cells
                        _check_cells(layer, page.height, cells, raw[i], body=True)
                        rows = header + _body(table, serial, raw[i], page, cells)
                        _round_trip(rows)
                    except (ValueError, IndexError, TypeError) as exc:
                        result["rejected"].append(
                            dict(status, reason=str(exc) or "行结构异常")
                        )
                        continue
                    title = f"表{table} 序号{serial}"
                    if digest == SECOND:
                        title += (
                            "（第2号修改单新增，自2025-05-01起施行，须合并主件核对）"
                        )
                    elif table == 2:
                        title += "（须核第35页表注、游离SiO₂含量和石棉例外）"
                    elif raw[i][3] in _DASH:
                        title += "（未列CAS号，须另核物质范围、表注与附录A）"
                    else:
                        title += "（须核表注与附录A）"
                    result["items"].append(
                        {
                            "key": f"t{table}-{serial}",
                            "pages": [p, p],
                            "rows": rows,
                            "caption": title,
                            "depth": 2,
                            "note": _NOTE,
                        }
                    )
            page.close()
    return result
