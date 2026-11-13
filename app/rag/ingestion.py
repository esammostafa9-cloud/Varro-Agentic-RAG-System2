"""Turn a stored file into page texts, then into overlapping chunks with page and offset metadata."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import docx2txt
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.config import settings
from app.errors import ValidationError
from app.rag import ocr, pdf


@dataclass(frozen=True)
class PageText:
    number: int  # 1-based page number; 0 when the source has no pages
    text: str


@dataclass(frozen=True)
class ParsedDocument:
    pages: list[PageText]
    page_count: int | None
    # Pages whose text came from OCR (no text layer), with where each line sits on the page.
    ocr_lines: Mapping[int, tuple[ocr.OcrLine, ...]] = field(default_factory=dict)

    @property
    def ocr_pages(self) -> tuple[int, ...]:
        return tuple(self.ocr_lines)


@dataclass(frozen=True)
class Chunk:
    index: int
    page: int  # 0 when the source has no pages
    start: int  # character offset of the chunk within its page text
    text: str


def parse(kind: str, path: Path) -> ParsedDocument:
    if kind == "pdf":
        texts = pdf.extract_pages(path)
        scanned = [i + 1 for i, t in enumerate(texts) if not t.strip()]
        if len(scanned) < len(texts):
            # It has a text layer elsewhere: empty pages are mostly figures, so read the first
            # ones up to the cap rather than refuse the document.
            scanned = scanned[: settings.max_ocr_pages]
        read = _ocr_pages(path, scanned, texts) if scanned and ocr.available() else {}
        if not any(t.strip() for t in texts):
            hint = (
                "OCR found no readable text either."
                if read
                else "To read scanned PDFs, install OCR support: pip install -r requirements-ocr.txt"
            )
            raise ValidationError(f"This PDF has no selectable text (it may be a scanned image). {hint}")
        return ParsedDocument(
            pages=[PageText(i + 1, t) for i, t in enumerate(texts)],
            page_count=len(texts),
            ocr_lines=read,
        )
    if kind == "docx":
        try:
            text = docx2txt.process(str(path)) or ""
        except Exception as exc:
            raise ValidationError("This Word document could not be read") from exc
        return ParsedDocument(pages=[PageText(0, _normalise(text))], page_count=None)
    if kind in ("txt", "md", "url"):
        text = path.read_text(encoding="utf-8-sig")
        return ParsedDocument(pages=[PageText(0, _normalise(text))], page_count=None)
    raise ValidationError(f"Unsupported document kind: {kind}")


def _ocr_pages(path: Path, pages: list[int], texts: list[str]) -> dict[int, tuple[ocr.OcrLine, ...]]:
    """Fill in `texts` for pages without a text layer; returns each read page's line layout."""
    if len(pages) > settings.max_ocr_pages:
        raise ValidationError(
            f"This PDF has {len(pages)} scanned pages; OCR is limited to {settings.max_ocr_pages} "
            "pages per document. Try splitting it."
        )
    layouts = {}
    for number, image in zip(pages, pdf.render_for_ocr(path, pages), strict=True):
        page = ocr.read_image(image)
        texts[number - 1] = page.text  # already normalised, so the line offsets still match
        layouts[number] = page.lines
    return layouts


def _normalise(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def chunk(
    parsed: ParsedDocument,
    chunk_size: int | None = None,
    overlap: int | None = None,
) -> list[Chunk]:
    size = chunk_size or settings.chunk_size
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=size,
        chunk_overlap=min(overlap if overlap is not None else settings.chunk_overlap, size // 2),
        separators=["\n\n", "\n", ". ", " ", ""],
        add_start_index=True,
    )
    chunks: list[Chunk] = []
    for page in parsed.pages:
        if not page.text.strip():
            continue
        for doc in splitter.create_documents([page.text]):
            text = doc.page_content
            if not text.strip():
                continue
            chunks.append(
                Chunk(
                    index=len(chunks),
                    page=page.number,
                    start=int(doc.metadata.get("start_index", 0)),
                    text=text,
                )
            )
    return chunks
