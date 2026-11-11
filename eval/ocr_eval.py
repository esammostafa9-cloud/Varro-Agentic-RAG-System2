"""OCR on scans that look like real ones (local, no API calls).

    python -m eval.ocr_eval

Takes six pages of the sample PDFs, whose text layer is the right answer, and turns each into a
scanned PDF: an image of the page and nothing else, saved as JPEG at 200 dpi like an office
scanner does, with one kind of damage at a time (skew, noise, blur, poor lighting, heavy JPEG, a
fax, a realistic mix, a page fed upside down). Each scan then goes through the app's own reading of PDFs
(ingestion.parse: render at 300 dpi, RapidOCR, the upside-down retry), and what comes back is
compared with the page's real text:

- word accuracy: 1 minus the word error rate (substitutions, insertions and deletions over the
  number of words), so a reading that adds or drops whole lines is penalised;
- word recall: the share of the page's words found anywhere in the reading;
- number recall: the same for words with a digit in them (amounts, dates, counts), which are
  what answers most often hang on.

The damage is drawn with a fixed seed, so every run sees the same scans. Needs the optional
OCR package (pip install -r requirements-ocr.txt). Results go to eval/ocr_results.md and .json.
"""

import json
import re
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"
RESULTS = ROOT / "eval" / "ocr_results"
SCAN_DPI = 200
SEED = 20261109

# (file, page): prose, a table of figures, a list of actions, a policy with numbered rules.
PAGES = (
    ("kestrel_annual_report_2025.pdf", 2),
    ("kestrel_annual_report_2025.pdf", 3),
    ("kestrel_staff_handbook_2026.pdf", 2),
    ("kestrel_station_operations_review.pdf", 9),
    ("kestrel_rider_safety_policy.pdf", 1),
    ("kestrel_penang_launch_plan.pdf", 1),
)

CONDITIONS = (
    ("clean", "A clean 200 dpi scan"),
    ("skew 2°", "Fed at a slight angle"),
    ("skew 5°", "Fed clearly crooked"),
    ("noise", "Speckled: grain and dust"),
    ("blur", "Out of focus"),
    ("poor lighting", "Faded, with a shadow across the page"),
    ("JPEG 25", "Saved with heavy compression"),
    ("fax", "100 dpi, black and white only"),
    ("realistic", "Slight skew, yellowed paper, grain, softness and JPEG together"),
    ("upside down", "Fed the wrong way round"),
)

_WORD = re.compile(r"[a-z0-9]+(?:[.,:/'-][a-z0-9]+)*")


def words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def word_errors(truth: list[str], read: list[str]) -> int:
    """Word-level edit distance (substitutions, insertions, deletions)."""
    previous = list(range(len(read) + 1))
    for i, t in enumerate(truth, start=1):
        current = [i] + [0] * len(read)
        for j, r in enumerate(read, start=1):
            current[j] = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (t != r))
        previous = current
    return previous[-1]


def recall(truth: list[str], read: list[str]) -> float:
    if not truth:
        return 1.0
    pool: dict[str, int] = {}
    for w in read:
        pool[w] = pool.get(w, 0) + 1
    found = 0
    for w in truth:
        if pool.get(w, 0):
            pool[w] -= 1
            found += 1
    return found / len(truth)


def score(truth_text: str, read_text: str) -> dict:
    truth, read = words(truth_text), words(read_text)
    numbers = [w for w in truth if any(c.isdigit() for c in w)]
    return {
        "word_accuracy": max(0.0, 1 - word_errors(truth, read) / max(len(truth), 1)),
        "word_recall": recall(truth, read),
        "number_recall": recall(numbers, [w for w in read if any(c.isdigit() for c in w)]),
        "words": len(truth),
        "numbers": len(numbers),
    }


def damage(image, condition: str, rng):
    """The page image as the scanner would have produced it."""
    import numpy as np
    from PIL import Image, ImageFilter

    gray = image.convert("L")

    def rotated(img, degrees):
        return img.rotate(degrees, resample=Image.BICUBIC, expand=True, fillcolor=255)

    def grain(img, sigma, specks=0.0):
        a = np.asarray(img, dtype=np.float32)
        a = a + rng.normal(0, sigma, a.shape)
        if specks:
            mask = rng.random(a.shape)
            a[mask < specks / 2] = 0
            a[mask > 1 - specks / 2] = 255
        return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))

    def jpeg(img, quality):
        import io

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        return Image.open(io.BytesIO(buf.getvalue())).convert("L")

    if condition == "clean":
        return gray
    if condition == "skew 2°":
        return rotated(gray, 2)
    if condition == "skew 5°":
        return rotated(gray, -5)
    if condition == "noise":
        return grain(gray, 30, specks=0.01)
    if condition == "blur":
        return gray.filter(ImageFilter.GaussianBlur(1.6))
    if condition == "poor lighting":
        a = np.asarray(gray, dtype=np.float32)
        a = 95 + a * (195 - 95) / 255  # faded: ink grey, paper grey
        shade = np.linspace(1.0, 0.62, a.shape[1])[None, :]  # a shadow towards one edge
        return Image.fromarray(np.clip(a * shade, 0, 255).astype(np.uint8))
    if condition == "JPEG 25":
        return jpeg(gray, 25)
    if condition == "fax":
        small = gray.resize((gray.width // 2, gray.height // 2), Image.BILINEAR)
        return small.point(lambda v: 255 if v > 150 else 0).convert("L")
    if condition == "realistic":
        tinted = rotated(gray, 1.5)
        a = np.asarray(tinted, dtype=np.float32) * 0.93 + 8  # yellowed, slightly darker paper
        img = grain(Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)), 12)
        return jpeg(img.filter(ImageFilter.GaussianBlur(0.7)), 60)
    if condition == "upside down":
        return gray.rotate(180)
    raise ValueError(condition)


def main() -> int:
    import numpy as np
    import pypdfium2 as pdfium

    from app.rag import ingestion, ocr, pdf

    if not ocr.available():
        print("OCR is not installed: pip install -r requirements-ocr.txt")
        return 1
    rows: list[dict] = []
    with tempfile.TemporaryDirectory() as tmp:
        for name, number in PAGES:
            source = SAMPLES / name
            truth = pdf.extract_pages(source)[number - 1]
            doc = pdfium.PdfDocument(str(source))
            try:
                clean = doc[number - 1].render(scale=SCAN_DPI / 72).to_pil()
            finally:
                doc.close()
            for c_index, (condition, _) in enumerate(CONDITIONS):
                rng = np.random.default_rng(SEED + c_index)
                scan = damage(clean, condition, rng)
                dpi = SCAN_DPI // 2 if condition == "fax" else SCAN_DPI
                path = Path(tmp) / f"{source.stem}-{number}-{c_index}.pdf"
                scan.convert("RGB").save(path, "PDF", resolution=dpi)
                started = time.perf_counter()
                parsed = ingestion.parse("pdf", path)
                seconds = time.perf_counter() - started
                read = "\n".join(p.text for p in parsed.pages)
                result = score(truth, read) | {"page": f"{name}#{number}", "condition": condition}
                result["seconds"] = round(seconds, 2)
                rows.append(result)
                print(
                    f"  {name}#{number:<2} {condition:<14} words {result['word_accuracy']:.3f}  "
                    f"recall {result['word_recall']:.3f}  numbers {result['number_recall']:.3f}  "
                    f"{seconds:.1f}s",
                    flush=True,
                )
    report = summarise(rows)
    lf = chr(10)
    RESULTS.with_suffix(".json").write_text(json.dumps(report, indent=2) + lf, encoding="utf-8", newline=lf)
    RESULTS.with_suffix(".md").write_text(markdown(report), encoding="utf-8", newline=lf)
    print(f"\nWrote {RESULTS.with_suffix('.md')} and {RESULTS.with_suffix('.json')}")
    return 0


def summarise(rows: list[dict]) -> dict:
    summary = []
    for condition, description in CONDITIONS:
        mine = [r for r in rows if r["condition"] == condition]
        summary.append(
            {
                "condition": condition,
                "description": description,
                "word_accuracy": round(statistics.mean(r["word_accuracy"] for r in mine), 3),
                "worst_page_word_accuracy": round(min(r["word_accuracy"] for r in mine), 3),
                "word_recall": round(statistics.mean(r["word_recall"] for r in mine), 3),
                # Weighted by how many numbers each page has: a page with none says nothing.
                "number_recall": round(
                    sum(r["number_recall"] * r["numbers"] for r in mine)
                    / max(sum(r["numbers"] for r in mine), 1),
                    3,
                ),
                "seconds_per_page": round(statistics.median(r["seconds"] for r in mine), 1),
            }
        )
    return {
        "generated": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
        "scan_dpi": SCAN_DPI,
        "pages": [f"{n}#{p}" for n, p in PAGES],
        "words": sum(r["words"] for r in rows if r["condition"] == "clean"),
        "summary": summary,
        "rows": rows,
    }


def markdown(report: dict) -> str:
    lines = [
        "# OCR results",
        "",
        f"_Generated {report['generated']} with `python -m eval.ocr_eval`: {len(report['pages'])} sample "
        f"pages ({report['words']} words) scanned at {report['scan_dpi']} dpi with one kind of damage "
        "at a time, read by the app's own PDF reading (RapidOCR), and compared with each page's real "
        "text. A small set: a regression check, not a benchmark._",
        "",
        "| Scan | Word accuracy | Worst page | Word recall | Number recall | Seconds a page |",
        "|---|---|---|---|---|---|",
    ]
    for s in report["summary"]:
        lines.append(
            f"| {s['condition']}: {s['description'].lower()} | {s['word_accuracy']:.2f} | "
            f"{s['worst_page_word_accuracy']:.2f} | {s['word_recall']:.2f} | {s['number_recall']:.2f} | "
            f"{s['seconds_per_page']} |"
        )
    lines += [
        "",
        "Word accuracy is 1 minus the word error rate; recall counts the page's words (or its words "
        "with digits) found anywhere in the reading. Pages: " + ", ".join(report["pages"]) + ".",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.exit(main())
