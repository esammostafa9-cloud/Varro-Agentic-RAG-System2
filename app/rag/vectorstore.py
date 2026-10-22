"""Persistent Chroma vector store. One collection; chunks are scoped by workspace and document."""

import os

os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

from collections.abc import Sequence
from functools import lru_cache

from langchain_chroma import Chroma
from langchain_core.documents import Document

from app.config import settings
from app.rag import embeddings

COLLECTION_NAME = "sentinel_chunks"
NO_PAGE = 0  # Chroma metadata cannot hold None; 0 means "this source has no pages".


@lru_cache(maxsize=4)
def _open(persist_directory: str) -> Chroma:
    return Chroma(
        collection_name=COLLECTION_NAME,
        embedding_function=embeddings.get_embeddings(),
        persist_directory=persist_directory,
        collection_metadata={"hnsw:space": "cosine"},
    )


def get_store() -> Chroma:
    return _open(str(settings.chroma_dir))


def reset() -> None:
    """Forget open stores (used when the data folder changes, e.g. in tests)."""
    _open.cache_clear()


def chunk_id(document_id: str, index: int) -> str:
    return f"{document_id}-{index}"


def add_chunks(
    *,
    workspace_id: str,
    document_id: str,
    filename: str,
    kind: str,
    chunks: Sequence,
) -> None:
    """Embed and store chunks. `chunks` are ingestion.Chunk objects."""
    if not chunks:
        return
    get_store().add_texts(
        texts=[c.text for c in chunks],
        metadatas=[
            {
                "workspace_id": workspace_id,
                "document_id": document_id,
                "filename": filename,
                "kind": kind,
                "page": c.page if c.page else NO_PAGE,
                "chunk_index": c.index,
                "start": c.start,
            }
            for c in chunks
        ],
        ids=[chunk_id(document_id, c.index) for c in chunks],
    )


def _filter(workspace_id: str, document_ids: Sequence[str] | None) -> dict:
    if document_ids:
        return {
            "$and": [
                {"workspace_id": workspace_id},
                {"document_id": {"$in": list(document_ids)}},
            ]
        }
    return {"workspace_id": workspace_id}


def search(
    query: str,
    workspace_id: str,
    document_ids: Sequence[str] | None,
    k: int,
) -> list[tuple[Document, float]]:
    """Top-k chunks for the query within one workspace (optionally a subset of its documents)."""
    return get_store().similarity_search_with_score(query, k=k, filter=_filter(workspace_id, document_ids))


def get_chunk(document_id: str, index: int) -> Document | None:
    result = get_store().get(ids=[chunk_id(document_id, index)], include=["documents", "metadatas"])
    if not result["ids"]:
        return None
    return Document(page_content=result["documents"][0], metadata=result["metadatas"][0])


def document_chunks(document_id: str, limit: int | None = None) -> list[Document]:
    """All chunks of one document, in reading order."""
    result = get_store().get(where={"document_id": document_id}, include=["documents", "metadatas"])
    docs = [
        Document(page_content=text, metadata=meta)
        for text, meta in zip(result["documents"], result["metadatas"], strict=True)
    ]
    docs.sort(key=lambda d: d.metadata.get("chunk_index", 0))
    return docs[:limit] if limit else docs


def delete_document(document_id: str) -> None:
    store = get_store()
    ids = store.get(where={"document_id": document_id}, include=[])["ids"]
    if ids:
        store.delete(ids=ids)
