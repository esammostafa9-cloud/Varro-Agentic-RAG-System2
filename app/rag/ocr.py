"""Optional OCR for scanned PDF pages, meaning pages without a text layer.

Installed separately (pip install -r requirements-ocr.txt) because it adds roughly 100 MB of
packages. The engine is RapidOCR on ONNX Runtime with its models bundled in the package, so
it runs entirely on this computer and downloads nothing at run time.
"""

import threading
from functools import lru_cache

from app.config import settings

MIN_CONFIDENCE = 0.5  # drop fragments the engine itself is unsure about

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

    return RapidOCR()


def read_image(image) -> str:
    """Text found in a page image (PIL), as lines in reading order with blank lines between blocks."""
    import numpy as np

    with _lock:
        result, _ = _engine()(np.asarray(image.convert("RGB")))
    boxes = []
    for points, text, confidence in result or []:
        if float(confidence) < MIN_CONFIDENCE or not str(text).strip():
            continue
        ys = [p[1] for p in points]
        boxes.append((min(ys), max(ys), min(p[0] for p in points), str(text).strip()))
    return _lines(sorted(boxes))


def _lines(boxes: list[tuple[float, float, float, str]]) -> str:
    """Group word boxes into lines (overlapping vertically), and lines into paragraphs."""
    lines: list[dict] = []
    for top, bottom, left, text in boxes:
        current = lines[-1] if lines else None
        if current and top < (current["top"] + current["bottom"]) / 2:
            current["parts"].append((left, text))
            current["bottom"] = max(current["bottom"], bottom)
        else:
            lines.append({"top": top, "bottom": bottom, "parts": [(left, text)]})
    out: list[str] = []
    for i, line in enumerate(lines):
        if i:
            previous = lines[i - 1]
            height = previous["bottom"] - previous["top"]
            out.append("\n\n" if line["top"] - previous["bottom"] > height else "\n")
        out.append(" ".join(text for _, text in sorted(line["parts"])))
    return "".join(out)
