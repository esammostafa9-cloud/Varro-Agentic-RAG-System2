"""PDF text extraction, page rendering and passage highlighting (pypdfium2).

PDFium is not thread-safe, and FastAPI runs sync routes in a threadpool, so every call into
it goes through one lock.
"""

import io
import math
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium

from app.errors import ValidationError

_LOCK = threading.Lock()
MAX_PAGES = 2000
MAX_RENDER_PIXELS = 16_000_000  # about 64 MB as RGBA


@dataclass(frozen=True)
class Rect:
    """A highlight box as fractions of the page size, origin at the top-left."""

    x: float
    y: float
    w: float
    h: float


def _open(path: Path) -> pdfium.PdfDocument:
    try:
        return pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError as exc:
        raise ValidationError("This PDF could not be read. It may be damaged or password-protected.") from exc


def extract_pages(path: Path) -> list[str]:
    """Text of each page, in order. Offsets in this text line up with highlight lookups."""
    with _LOCK:
        doc = _open(path)
        try:
            if len(doc) > MAX_PAGES:
                raise ValidationError(f"PDFs are limited to {MAX_PAGES} pages")
            pages = []
            for i in range(len(doc)):
                page = doc[i]
                textpage = page.get_textpage()
                try:
                    pages.append(textpage.get_text_range())
                finally:
                    textpage.close()
                    page.close()
            return pages
        finally:
            doc.close()


def render_page_png(path: Path, page_number: int, width: int = 1400) -> bytes:
    """Render one page (1-based) to PNG at roughly `width` pixels wide."""
    with _LOCK:
        doc = _open(path)
        try:
            if not 1 <= page_number <= len(doc):
                raise ValidationError(f"Page {page_number} does not exist in this document")
            page = doc[page_number - 1]
            try:
                page_width, page_height = (max(side, 1.0) for side in page.get_size())
                # A hostile page size must not turn into a giant bitmap: cap the pixel count too.
                # 0.99: PDFium rounds each side up to a whole pixel.
                pixel_cap = math.sqrt(MAX_RENDER_PIXELS / (page_width * page_height)) * 0.99
                scale = min(4.0, width / page_width, pixel_cap)
                image = page.render(scale=scale).to_pil()
            except pdfium.PdfiumError as exc:
                raise ValidationError("This page could not be rendered") from exc
            finally:
                page.close()
        finally:
            doc.close()
    buf = io.BytesIO()
    image.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


OCR_DPI = 300  # measured on samples/: 0.99 of words read right at 300 dpi, 0.97 at 200 dpi


def render_for_ocr(path: Path, page_numbers: list[int]) -> Iterator:
    """PIL images of the given pages (1-based) at about 300 dpi, within the pixel cap, one at a
    time: a long scan held in memory at once (about 25 MB a page) could exhaust a small machine.
    The lock is held only while a page renders, not while the caller reads it."""
    for number in page_numbers:
        with _LOCK:
            doc = _open(path)
            try:
                page = doc[number - 1]
                try:
                    width, height = (max(side, 1.0) for side in page.get_size())
                    pixel_cap = math.sqrt(MAX_RENDER_PIXELS / (width * height)) * 0.99
                    image = page.render(scale=min(OCR_DPI / 72, pixel_cap)).to_pil()
                except pdfium.PdfiumError as exc:
                    raise ValidationError(f"Page {number} could not be rendered for OCR") from exc
                finally:
                    page.close()
            finally:
                doc.close()
        yield image


def find_highlights(path: Path, page_number: int, start: int, text: str) -> list[Rect]:
    """Boxes covering `text` on the page. Uses the stored offset, then falls back to search."""
    if not text.strip():
        return []
    with _LOCK:
        doc = _open(path)
        try:
            if not 1 <= page_number <= len(doc):
                return []
            page = doc[page_number - 1]
            textpage = page.get_textpage()
            try:
                width, height = page.get_size()
                span = _locate(textpage, start, text)
                if span is None:
                    return []
                index, count = span
                rects = []
                for i in range(textpage.count_rects(index, count)):
                    left, bottom, right, top = textpage.get_rect(i)
                    rects.append(
                        Rect(
                            x=round(max(0.0, left / width), 5),
                            y=round(max(0.0, (height - top) / height), 5),
                            w=round(min(1.0, (right - left) / width), 5),
                            h=round(min(1.0, (top - bottom) / height), 5),
                        )
                    )
                return [r for r in rects if r.w > 0 and r.h > 0]
            finally:
                textpage.close()
                page.close()
        finally:
            doc.close()


def _locate(textpage: pdfium.PdfTextPage, start: int, text: str) -> tuple[int, int] | None:
    total = textpage.count_chars()
    in_range = start >= 0 and start + len(text) <= total
    if in_range and textpage.get_text_range(start, len(text)) == text:
        return start, len(text)
    # Offset didn't match (e.g. unusual characters); search for the opening words instead.
    probe = " ".join(text.split())[:80]
    for candidate in (probe, probe[:40]):
        if not candidate:
            continue
        searcher = textpage.search(candidate, match_case=False)
        try:
            hit = searcher.get_next()
        finally:
            searcher.close()
        if hit:
            index, _ = hit
            return index, min(len(text), total - index)
    return None
