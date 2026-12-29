"""Extract the three reviewed government pages without packaging the originals.

The downloader must require the exact URL and reject redirects. Both the original
HTTP body and the extracted UTF-8 text are pinned independently. A site redesign,
even one affecting only the navigation, requires a fresh review.
"""

from __future__ import annotations

import hashlib
import re
from html.parser import HTMLParser

WEB_SOURCES = {
    162: (
        "https://rsj.wuhan.gov.cn/zwgk_17/zc/qtzdgkwj/zcfg/202001/t20200108_676358.html",
        "4e5eae72101edc693573e2a47c0e03de6dff63dd63c4d420d0d7865b080b5c36",
        "223c92026df69e9a390c82a0e44499f48cec12a5af23d9fcea532b398d69e6cf",
    ),
    488: (
        "https://www.mem.gov.cn/gk/gwgg/agwzlfl/zjl_01/201503/t20150301_233698.shtml",
        "ec40a22dc1011a519894947e2ea8f71f5561bc0e720bc52d9c586f9ba5bc14f1",
        "d62011107aa17f5682468609c7794f3a524c000fc8dd2a57ba85a887e1923b3f",
    ),
    542: (
        "https://www.gjxfj.gov.cn/2018-12/29/c_139960098.htm",
        "e0426f377f01085d91e98b6e22fb90027607423969707003d82e594aa972f681",
        "90d5fd2fb6dca799aa7855d9f51e1ffa30b466e0e36ab556a278e4c8b7134faa",
    ),
}

# Container, title, paragraphs outside tables, articles.
_PAGES = {
    162: ("id", "contentDiv", "防暑降温措施管理办法", 55, 25),
    488: ("class", "TRS_Editor", "煤矿作业场所职业病危害防治规定", 181, 73),
    542: ("id", "BodyLabel", "中华人民共和国职业病防治法", 253, 88),
}

# Order matters. Dimensions include all header rows and the note in table 1.
_TABLES = ((8, 3, 1), (7, 4, 2), (9, 3, 1), (5, 2, 1))
_SCRIPTS = {
    "sub": str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉"),
    "sup": str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹"),
}


def _article(n: int) -> str:
    digits = "零一二三四五六七八九"
    tens, ones = divmod(n, 10)
    prefix = "" if tens < 2 else digits[tens]
    return (
        "第" + prefix + ("十" if tens else "") + (digits[ones] if ones else "") + "条"
    )


def _table(rows, shape) -> str:
    """Expand only HTML-declared spans. Reject overlaps, holes and shifted columns."""
    height, width, depth = shape
    grid = [[""] * width for _ in range(height)]
    if len(rows) != height:
        raise ValueError("法规表格行数不符")
    for r, row in enumerate(rows):
        for text, down, across in row:
            c = next((j for j, s in enumerate(grid[r]) if not s), width)
            if not text or not 1 <= down <= height - r or not 1 <= across <= width - c:
                raise ValueError("法规表格空白或越界")
            for i in range(r, r + down):
                for j in range(c, c + across):
                    if grid[i][j]:
                        raise ValueError("法规表格单元格重叠")
                    grid[i][j] = text
        if not all(grid[r]):
            raise ValueError("法规表格缺列")

    # Repeat the parent heading on both child columns. A full-width footer
    # remains a single paragraph below the table, never a measurement row.
    header = [" / ".join(dict.fromkeys(col)) for col in zip(*grid[:depth])]
    note = ""
    if len(rows[-1]) == 1 and rows[-1][0][2] == width:
        note = "\n\n" + grid.pop()[0]
    lines = [header, ["---"] * width, *grid[depth:]]
    return "\n".join("| " + " | ".join(row) + " |" for row in lines) + note


class _Body(HTMLParser):
    def __init__(self, number: int):
        super().__init__()
        self.number = number
        self.attr, self.selector, self.title, self.count, self.last = _PAGES[number]
        self.depth = self.matches = self.paragraphs = self.tables = 0
        self.blocks = []
        self.parts = None
        self.script = None
        self.rows = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "div":
            if self.selector in (values.get(self.attr) or "").split():
                self.matches += 1
                self.depth = 1
            elif self.depth:
                self.depth += 1
        if not self.depth:
            return
        if tag in {"script", "iframe", "meta", "img", "style"}:
            raise ValueError("法规正文含未核验的网页元素")
        if tag == "table":
            # Wuhan's first table contains page metadata, not part of the notice.
            self.rows = []
        elif tag == "tr" and self.rows is not None:
            self.rows.append([])
        elif tag in {"th", "td"} and self.number == 488:
            self.spans = (int(values.get("rowspan", 1)), int(values.get("colspan", 1)))
            self.parts = []
        elif tag == "p" and self.rows is None:
            self.parts = []
        elif tag in _SCRIPTS:
            self.script = tag

    def handle_data(self, data):
        if self.depth and self.parts is not None:
            self.parts.append(
                data.translate(_SCRIPTS[self.script]) if self.script else data
            )

    def handle_endtag(self, tag):
        if not self.depth:
            return
        if tag == "div":
            self.depth -= 1
        elif tag in _SCRIPTS:
            self.script = None
        elif tag == "table":
            if self.number == 488:
                if (
                    self.tables >= len(_TABLES)
                    or not self.blocks
                    or not self.blocks[-1].startswith(f"表{self.tables + 1} ")
                ):
                    raise ValueError("法规表号或表题不符")
                self.blocks.append(_table(self.rows, _TABLES[self.tables]))
            self.tables += 1
            self.rows = None
        elif self.parts is not None:
            paragraph = tag == "p" and self.rows is None
            if paragraph or tag in {"td", "th"}:
                text = " ".join("".join(self.parts).split())
                self.parts = None
                if not paragraph:
                    self.rows[-1].append((text, *self.spans))
                elif text:
                    self.blocks.append(text)
                    self.paragraphs += 1

    def markdown(self) -> bytes:
        if self.matches != 1 or self.depth or self.paragraphs != self.count:
            raise ValueError("法规正文缺失、重复或不完整")
        if self.tables != {162: 1, 488: len(_TABLES), 542: 0}[self.number]:
            raise ValueError("法规表格数量不符")
        found = [
            m[0]
            for p in self.blocks
            if (m := re.match(r"第[一二三四五六七八九十]+条", p))
        ]
        if found != [_article(i) for i in range(1, self.last + 1)]:
            raise ValueError("法规条号不连续")
        if self.number == 542:  # The title is outside #BodyLabel.
            self.blocks.insert(0, self.title)
        title = self.blocks.index(self.title)
        self.blocks[title] = "# " + self.title
        return ("\n\n".join(self.blocks) + "\n").encode("utf-8")


def extract(number: int, raw: bytes) -> bytes:
    if type(number) is not int or number not in WEB_SOURCES:
        raise ValueError("未经核验的法规网页")
    _, source_sha, text_sha = WEB_SOURCES[number]
    if hashlib.sha256(raw).hexdigest() != source_sha:
        raise ValueError("法规网页原始指纹不符，请核查来源或页面变更")
    parser = _Body(number)
    parser.feed(raw.decode("utf-8"))
    parser.close()
    result = parser.markdown()
    if hashlib.sha256(result).hexdigest() != text_sha:
        raise ValueError("法规正文指纹不符，请核查解析结果")
    return result
