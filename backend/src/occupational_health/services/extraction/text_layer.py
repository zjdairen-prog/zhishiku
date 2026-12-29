from __future__ import annotations

from occupational_health.services.extraction.pdf_reader import page_text


def extract_page_text(path, page_number: int, min_chars: int) -> tuple[str, int]:
    """Return raw text and effective character count for one page."""
    raw = page_text(path, page_number)
    effective = len([ch for ch in raw if not ch.isspace()])
    return raw, effective
