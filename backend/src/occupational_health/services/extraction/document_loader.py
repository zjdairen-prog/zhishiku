from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import fitz  # PyMuPDF
from markdown_it import MarkdownIt

from occupational_health.core.errors import ApiError

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md", ".markdown"}

SUPPORTED_MEDIA_TYPES = [
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "text/plain",
    "text/markdown",
]

# 伪页以章节和段落为边界。超出目标的完整表格与代码块单独成页。
_TEXT_PAGE_CHARS = 3000
SECTION_HEADING = re.compile(
    r"^(?:#{1,6}\s+\S|第[一二三四五六七八九十百千万零〇两\d]+[编章节篇]"
    r"|附录\s*[A-Z一二三四五六七八九十](?:\s|$)|\d+(?:\.\d+){1,4}\s+\S)"
)


def document_format(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise ApiError(400, "UNSUPPORTED_TYPE", "不支持的文件类型")
    with path.open("rb") as stream:
        head = stream.read(4096)
    if head.startswith(b"%PDF-"):
        return "pdf"
    if suffix == ".docx" or head.startswith(b"PK\x03\x04"):
        return "docx"
    if suffix in {".txt", ".md", ".markdown"}:
        return "text"
    # 兼容旧数据：早期上传把 TXT/MD 也存成了 .pdf 后缀，按纯文本回退解析。
    # 只检查二进制特征，不能在截断样本上做严格 UTF-8 解码（可能切断多字节字符）。
    if b"\x00" in head:
        raise ApiError(400, "DOCUMENT_INVALID", "PDF 文件已损坏或不受支持")
    return "text"


@lru_cache(maxsize=64)
def load_pages(path: Path) -> list[str]:
    """Return the raw text of every (pseudo-)page of a document."""
    fmt = document_format(path)
    if fmt == "pdf":
        return _load_pdf_pages(path)
    if fmt == "docx":
        return _load_docx_pages(path)
    return _load_text_pages(path)


def extract_page_text(path: Path, page_number: int, min_chars: int) -> tuple[str, int]:
    """Return raw text and effective character count for one page.

    ``min_chars`` is accepted for interface compatibility; callers compare the
    returned effective count against it themselves.
    """
    del min_chars
    pages = load_pages(path)
    raw = pages[page_number - 1] if 1 <= page_number <= len(pages) else ""
    effective = len([ch for ch in raw if not ch.isspace()])
    return raw, effective


def _load_pdf_pages(path: Path) -> list[str]:
    document = fitz.open(path)
    try:
        if document.needs_pass:
            raise ApiError(400, "PDF_ENCRYPTED", "文档已加密，无法解析")
        return [document[i].get_text("text") or "" for i in range(document.page_count)]
    finally:
        document.close()


def _load_docx_pages(path: Path) -> list[str]:
    try:
        from docx import Document
    except ImportError as exc:
        raise ApiError(503, "MODEL_UNAVAILABLE", "Word 解析依赖未安装") from exc
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(str(path))
    blocks: list[tuple[str, bool, bool]] = []
    for child in document.element.body.iterchildren():
        if child.tag == qn("w:p"):
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            if text:
                style = paragraph.style.name if paragraph.style else ""
                heading = bool(re.match(r"^(?:Heading|标题|Title)\s*\d*$", style, re.I))
                blocks.append((text, heading or bool(SECTION_HEADING.match(text)), False))
        elif child.tag == qn("w:tbl"):
            table = Table(child, document)
            rows = [
                "| " + " | ".join(" ".join(cell.text.split()) for cell in row.cells) + " |"
                for row in table.rows
            ]
            if not rows:
                continue
            column_count = len(table.rows[0].cells)
            divider = "| " + " | ".join(["---"] * column_count) + " |"
            blocks.append(("\n".join([rows[0], divider, *rows[1:]]), False, True))
    return _pack_blocks(blocks)


def _load_text_pages(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    return _chunk_text(text, markdown=path.suffix.lower() != ".txt")


def _pack_blocks(blocks: list[tuple[str, bool, bool]]) -> list[str]:
    pages: list[str] = []
    current = ""

    def flush() -> None:
        nonlocal current
        if current.strip():
            pages.append(current.rstrip("\n"))
        current = ""

    for block, heading, atomic in blocks:
        if not block.strip():
            continue
        if heading or len(current) + len(block) + 2 > _TEXT_PAGE_CHARS:
            flush()
        if not atomic:
            while len(block) > _TEXT_PAGE_CHARS:
                limit = _TEXT_PAGE_CHARS
                boundary = max(block.rfind(ch, 0, limit) for ch in "\n。！？；;.!? ")
                end = boundary + 1 if boundary >= limit // 2 else limit
                pages.append(block[:end])
                block = block[end:]
        current = current + "\n\n" + block if current else block
    flush()
    return pages


def _chunk_text(text: str, *, markdown: bool = True) -> list[str]:
    if not text.strip():
        return []
    lines = text.splitlines()
    special = {}
    if markdown:
        for token in MarkdownIt("commonmark").enable("table").parse(text):
            if token.map and token.type in {"heading_open", "table_open", "fence", "code_block"}:
                start, end = token.map
                special[start] = (end, token.type == "heading_open")
    blocks = []
    i = 0
    while i < len(lines):
        if i in special:
            end, heading = special[i]
            blocks.append(("\n".join(lines[i:end]), heading, True))
            i = end
        elif not lines[i].strip():
            i += 1
        else:
            start = i
            heading = bool(SECTION_HEADING.match(lines[i].strip()))
            table = lines[i].lstrip().startswith("|")
            i += 1
            while i < len(lines) and i not in special and lines[i].strip():
                if (
                    SECTION_HEADING.match(lines[i].strip())
                    or lines[i].lstrip().startswith("|") != table
                ):
                    break
                i += 1
            blocks.append(("\n".join(lines[start:i]), heading, table))
    return _pack_blocks(blocks)
