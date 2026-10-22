"""PDF ingestion: load, validate page count, chunk with metadata."""
from pathlib import Path
from typing import List

from langchain.text_splitter import RecursiveCharacterTextSplitter
from langchain_community.document_loaders import PyPDFLoader
from langchain_core.documents import Document


def load_and_chunk_pdf(
    pdf_path: Path,
    document_id: str,
    display_name: str,
    chunk_size: int = 1000,
    chunk_overlap: int = 150,
) -> List[Document]:
    """
    Load a PDF and split it into chunks with rich metadata.
    Each chunk carries: document_id, source (display name), page number.
    """
    loader = PyPDFLoader(str(pdf_path))
    pages = loader.load()

    if not pages:
        raise ValueError("PDF contains no readable text — may be scanned or empty")

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        length_function=len,
        separators=["\n\n", "\n", ". ", " ", ""],
    )

    chunks = splitter.split_documents(pages)

    for chunk in chunks:
        chunk.metadata["document_id"] = document_id
        chunk.metadata["source"] = display_name
        if "page" not in chunk.metadata and "page_label" in chunk.metadata:
            try:
                chunk.metadata["page"] = int(chunk.metadata["page_label"])
            except (ValueError, TypeError):
                pass

    return chunks
