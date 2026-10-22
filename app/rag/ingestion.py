"""Turn a stored file into page texts, then into overlapping chunks with page and offset metadata."""

from dataclasses import dataclass
from pathlib import Path

import docx2txt
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.config import settings
from app.errors import ValidationError
from app.rag import pdf


@dataclass(frozen=True)
class PageText:
    number: int  # 1-based page number; 0 when the source has no pages
    text: str


@dataclass(frozen=True)
class ParsedDocument:
    pages: list[PageText]
    page_count: int | None


@dataclass(frozen=True)
class Chunk:
    index: int
    page: int  # 0 when the source has no pages
    start: int  # character offset of the chunk within its page text
    text: str


def parse(kind: str, path: Path) -> ParsedDocument:
    if kind == "pdf":
        texts = pdf.extract_pages(path)
        if not any(t.strip() for t in texts):
            raise ValidationError(
                "This PDF has no selectable text (it may be a scanned image). "
                "Scanned PDFs need OCR, which isn't supported yet."
            )
        return ParsedDocument(
            pages=[PageText(i + 1, t) for i, t in enumerate(texts)],
            page_count=len(texts),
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
