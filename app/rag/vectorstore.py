"""Persistent Chroma vector store. One collection, multi-document via metadata."""
from functools import lru_cache
from typing import List

from langchain_chroma import Chroma
from langchain_core.documents import Document

from app.config import settings
from app.rag.embeddings import get_embeddings


COLLECTION_NAME = "rag_documents"


@lru_cache(maxsize=1)
def get_vectorstore() -> Chroma:
    """Singleton vector store, persisted to disk."""
    return Chroma(
        collection_name=COLLECTION_NAME,
        embedding_function=get_embeddings(),
        persist_directory=str(settings.chroma_dir),
    )


def add_documents(chunks: List[Document]) -> int:
    """Add chunks to the vector store. Returns number added."""
    if not chunks:
        return 0
    vs = get_vectorstore()
    vs.add_documents(chunks)
    return len(chunks)


def list_documents() -> List[dict]:
    """Return a list of unique documents in the store with their chunk counts."""
    vs = get_vectorstore()
    try:
        all_data = vs.get()
        metadatas = all_data.get("metadatas", []) or []

        seen: dict[str, dict] = {}
        for m in metadatas:
            if not m:
                continue
            doc_id = m.get("document_id")
            if not doc_id:
                continue
            if doc_id not in seen:
                seen[doc_id] = {
                    "document_id": doc_id,
                    "filename": m.get("source", "unknown"),
                    "chunks": 0,
                }
            seen[doc_id]["chunks"] += 1

        return list(seen.values())
    except Exception:
        return []


def delete_document(document_id: str) -> int:
    """Delete all chunks for a given document_id. Returns count deleted."""
    vs = get_vectorstore()
    try:
        all_data = vs.get(where={"document_id": document_id})
        ids = all_data.get("ids", []) or []
        if ids:
            vs.delete(ids=ids)
        return len(ids)
    except Exception:
        return 0
