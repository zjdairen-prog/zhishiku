"""Bound PDFium's native lifetimes to one process-local critical section.

Do not share open PDFium handles across threads or across a Celery task boundary.
Layout extraction is independent of the renderer and is done with pdfplumber.
"""

from __future__ import annotations

import io
import threading
from contextlib import contextmanager
from pathlib import Path

import pdfplumber
import pypdfium2 as pdfium
from pdfminer.pdfexceptions import PDFException
from pdfminer.pdfdocument import PDFPasswordIncorrect, PDFTextExtractionNotAllowed

from occupational_health.core.errors import ApiError

_RENDER_LOCK = threading.RLock()


@contextmanager
def _reader(source: Path | bytes):
    with _RENDER_LOCK:
        try:
            doc = pdfium.PdfDocument(source)
        except pdfium.PdfiumError as exc:
            if exc.err_code == pdfium.raw.FPDF_ERR_PASSWORD:
                raise ApiError(400, "PDF_ENCRYPTED", "文档已加密，无法解析") from exc
            raise ValueError("PDF 文件无法读取") from exc
        try:
            yield doc
        finally:
            doc.close()


def page_count(source: Path | bytes) -> int:
    with _reader(source) as doc:
        return len(doc)


def _page_text(doc, n):
    page = doc[n]
    try:
        layer = page.get_textpage()
        try:
            return layer.get_text_bounded().replace("\r\n", "\n").replace("\r", "\n")
        finally:
            layer.close()
    finally:
        page.close()


def text_runs(page):
    """Follow PDF text objects in source order, preserving explicit spaces and column breaks."""
    out = []
    prev = None
    for char in page.chars:
        token = char["text"]
        if not token:
            continue
        if prev is not None:
            scale = max(abs(char["size"]), abs(prev["size"]), 0.01)
            gap = (char["x0"] - prev["x1"]) / scale
            dy = abs(char["matrix"][5] - prev["matrix"][5]) / scale
            if dy > 0.58 or gap > 0.8 or gap < -0.82:
                out.append("\n")
            elif (
                gap > 0.15
                and not token.isspace()
                and not out[-1].isspace()
                and not (_cjk(prev["text"][-1]) or _cjk(token[0]))
            ):
                out.append(" ")
        out.append(token)
        prev = char
    return "".join(out)


def _cjk(char):
    return "\u3000" <= char <= "\u9fff" or "\uff01" <= char <= "\uff60"


def _native(page):
    try:
        text = text_runs(page)
        if "(cid:" in text or "\ufffd" in text or "\x00" in text:
            return None
        return text
    finally:
        page.close()


def _native_pages(path: Path, selection=None):
    # Read the embedded text objects without relying on host font substitution.
    # PDFium is retained for rasterisation and as a fallback for unreadable CMaps.
    with _reader(path) as doc:
        nums = selection if selection is not None else range(1, len(doc) + 1)
        if any(n < 1 or n > len(doc) for n in nums):
            raise ValueError("页码超出范围")
        result = {}
        try:
            with layout(path, pages=selection) as source:
                for page in source.pages:
                    result[page.page_number] = _native(page)
        except (PDFException, IndexError, KeyError, OverflowError, TypeError, ZeroDivisionError):
            # Damaged layout data should not abort import of otherwise readable pages.
            result.clear()
        for n in nums:
            if not result.get(n):
                fallback = _page_text(doc, n - 1)
                result[n] = fallback if "(cid:" not in fallback and "\ufffd" not in fallback else ""
        return [result[n] for n in nums]


def text_pages(path: Path):
    return _native_pages(path)


def page_text(path: Path, n: int) -> str:
    return _native_pages(path, [n])[0]


def render_png(
    source: Path | bytes, n: int, *, scale: float, turn: bool = False, max_side: int = 6800
) -> bytes:
    with _reader(source) as doc:
        if not 1 <= n <= len(doc):
            raise ValueError("页码超出范围")
        page = doc[n - 1]
        try:
            width, height = page.get_size()
            if min(width, height) <= 0 or scale <= 0:
                raise ValueError("无效的页面大小")
            scale = min(scale, max_side / max(width, height))
            bitmap = page.render(scale=scale, rotation=90 if turn else 0)
            try:
                out = io.BytesIO()
                with bitmap.to_pil() as image:
                    image.save(out, "PNG")
                return out.getvalue()
            finally:
                bitmap.close()
        finally:
            page.close()


@contextmanager
def layout(source: Path | bytes, *, pages=None):
    stream = io.BytesIO(source) if isinstance(source, bytes) else source
    try:
        with pdfplumber.open(stream, pages=pages) as doc:
            if not doc.doc.is_extractable:
                raise ValueError("文件权限不允许提取文本")
            yield doc
    except (PDFPasswordIncorrect, PDFTextExtractionNotAllowed) as exc:
        raise ValueError("文档已加密或不允许提取文本") from exc


def glyphs(page):
    """Original glyph sequence for exact, page-bound review locators."""
    return "".join(c["text"] for c in page.chars)
