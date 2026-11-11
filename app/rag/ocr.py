"""Optional OCR for scanned PDF pages, meaning pages without a text layer.

Installed separately (pip install -r requirements-ocr.txt) because it adds roughly 100 MB of
packages. The engine is RapidOCR on ONNX Runtime with its models bundled in the package, so
it runs entirely on this computer and downloads nothing at run time.
"""

import json
import threading
from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import lru_cache

from app.config import settings
from app.rag.pdf import Rect

MIN_CONFIDENCE = 0.5  # drop fragments the engine itself is unsure about
# When less of a page's text than this is read confidently, the page may be upside down
# (measured on samples/: upright pages 1.0, upside-down pages at most 0.59). Reading a page
# twice by mistake only costs time: the gibberish reading is shorter and loses.
MIN_READABLE = 0.8
# The engine shrinks larger images before reading them. 4000 px keeps a 300 dpi letter or A4
# page at full size; at its default of 2000 px it ran words together.
MAX_SIDE = 4000

_lock = threading.Lock()  # one page at a time: the engine is CPU-bound and not documented as thread-safe


def available() -> bool:
    """OCR is switched on and its package is installed."""
    if not settings.ocr_enabled:
        return False
    try:
        import rapidocr_onnxruntime  # noqa: F401
    except ImportError:
        return False
    return True


@lru_cache(maxsize=1)
def _engine():
    from rapidocr_onnxruntime import RapidOCR

    # use_cls=False: its line-angle classifier turned some upright lines into gibberish and
    # barely helped upside-down pages, which read_image turns around whole instead.
    # text_score=0: return every line, so read_image can tell how much of a page was readable.
    return RapidOCR(max_side_len=MAX_SIDE, use_cls=False, text_score=0.0)


@dataclass(frozen=True)
class OcrLine:
    """One line of OCR text: its characters in the page text, and its box on the page."""

    start: int
    end: int
    x: float  # fractions of the page size, origin at the top-left, like PDF highlights
    y: float
    w: float
    h: float


@dataclass(frozen=True)
class OcrPage:
    text: str
    lines: tuple[OcrLine, ...] = ()


def read_image(image) -> OcrPage:
    """Text found in a page image (PIL): lines in reading order, blank lines between blocks.

    If most of a page reads as gibberish, it may be upside down (a sheet fed the wrong way
    round): it is read again turned around, and the better reading is kept, with its line
    boxes turned back to match the page as shown.
    """
    page, readable = _read(image)
    if readable < MIN_READABLE:
        turned, _ = _read(image.rotate(180))
        if len(turned.text) > len(page.text):
            return _turned_back(turned)
    return page


def _read(image) -> tuple[OcrPage, float]:
    """The confidently read lines, and the share of all the text found that they hold."""
    import numpy as np
    from PIL import ImageFilter

    # Scanners save pages as JPEG, whose soft edges make the engine run words together. Measured
    # on a 200 dpi scan at JPEG quality 75: 0.58 of words right as scanned, 1.00 sharpened.
    sharp = image.convert("RGB").filter(ImageFilter.UnsharpMask(radius=2, percent=150, threshold=3))
    with _lock:
        result, _ = _engine()(np.asarray(sharp))
    boxes, kept, found = [], 0, 0
    for points, text, confidence in result or []:
        size = len(str(text).strip())
        found += size
        if float(confidence) < MIN_CONFIDENCE:
            continue
        kept += size
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        boxes.append((min(ys), max(ys), min(xs), max(xs), str(text)))
    width, height = image.size
    return layout(sorted(boxes), width, height), (kept / found if found else 1.0)


def _turned_back(page: OcrPage) -> OcrPage:
    """A page read turned around, with its line boxes placed on the page as it is shown."""
    lines = tuple(
        replace(line, x=_fraction(1 - line.x - line.w, 1), y=_fraction(1 - line.y - line.h, 1))
        for line in page.lines
    )
    return OcrPage(page.text, lines)


def layout(boxes: list[tuple[float, float, float, float, str]], width: float, height: float) -> OcrPage:
    """Group word boxes (top, bottom, left, right, text) into lines, and lines into paragraphs.

    Boxes must be sorted top to bottom. The text comes out already normalised (single spaces,
    no stray line breaks), so the offsets recorded for each line stay valid after ingestion.
    """
    lines: list[dict] = []
    for top, bottom, left, right, raw in boxes:
        text = " ".join(raw.split())
        if not text:
            continue
        current = lines[-1] if lines else None
        if current and top < (current["top"] + current["bottom"]) / 2:
            current["parts"].append((left, right, text))
            current["bottom"] = max(current["bottom"], bottom)
        else:
            lines.append({"top": top, "bottom": bottom, "parts": [(left, right, text)]})
    out: list[str] = []
    placed: list[OcrLine] = []
    offset = 0
    for i, line in enumerate(lines):
        if i:
            previous = lines[i - 1]
            gap = "\n\n" if line["top"] - previous["bottom"] > previous["bottom"] - previous["top"] else "\n"
            out.append(gap)
            offset += len(gap)
        parts = sorted(line["parts"])
        text = " ".join(part for _, _, part in parts)
        left, right = parts[0][0], max(r for _, r, _ in parts)
        placed.append(
            OcrLine(
                start=offset,
                end=offset + len(text),
                x=_fraction(left, width),
                y=_fraction(line["top"], height),
                w=_fraction(right - left, width),
                h=_fraction(line["bottom"] - line["top"], height),
            )
        )
        out.append(text)
        offset += len(text)
    return OcrPage("".join(out), tuple(placed))


def _fraction(value: float, total: float) -> float:
    return round(min(1.0, max(0.0, float(value) / total)), 5)


def find_highlights(lines: Sequence[OcrLine], start: int, text: str) -> list[Rect]:
    """Boxes covering `text` (found at `start` in the page text), cut from the OCR line boxes.

    A passage that begins or ends inside a line gets that share of the line's width, assuming
    characters of even width, so these highlights are close but not exact.
    """
    if not text.strip():
        return []
    end = start + len(text)
    rects = []
    for line in lines:
        first, last = max(start, line.start), min(end, line.end)
        if last <= first:
            continue
        span = line.end - line.start
        left = line.x + line.w * (first - line.start) / span
        width = line.w * (last - first) / span
        rects.append(Rect(x=round(left, 5), y=line.y, w=round(width, 5), h=line.h))
    return [r for r in rects if r.w > 0 and r.h > 0]


def dump_lines(lines: Sequence[OcrLine]) -> str:
    """Lines as compact JSON, for the database."""
    rows = [[line.start, line.end, line.x, line.y, line.w, line.h] for line in lines]
    return json.dumps(rows, separators=(",", ":"))


def load_lines(raw: str) -> tuple[OcrLine, ...]:
    """Lines stored by dump_lines; empty if the stored value is unusable."""
    try:
        return tuple(
            OcrLine(int(a), int(b), float(x), float(y), float(w), float(h))
            for a, b, x, y, w, h in json.loads(raw)
        )
    except (TypeError, ValueError):
        return ()
