"""Persistent Chroma vector store. One collection; chunks are scoped by workspace and document."""

import gc
import logging
from collections.abc import Sequence
from functools import lru_cache

from chromadb.config import Settings as ChromaSettings
from langchain_chroma import Chroma
from langchain_core.documents import Document

from app.config import settings
from app.rag import embeddings

# Named after the app's earlier name (Sentinel): renaming it would orphan every indexed passage.
COLLECTION_NAME = "sentinel_chunks"
NO_PAGE = 0  # Chroma metadata cannot hold None; 0 means "this source has no pages".

# With telemetry off, Chroma still calls its analytics client, which errors harmlessly on the
# installed posthog version. Nothing is sent; this only keeps that noise out of the logs.
logging.getLogger("chromadb.telemetry.product.posthog").setLevel(logging.CRITICAL)


@lru_cache(maxsize=4)
def _open(persist_directory: str) -> Chroma:
    return Chroma(
        collection_name=COLLECTION_NAME,
        embedding_function=embeddings.get_embeddings(),
        persist_directory=persist_directory,
        collection_metadata={"hnsw:space": "cosine"},
        # Set explicitly so no environment variable can turn usage telemetry back on. Passing
        # settings means persistence must be spelled out too, or Chroma falls back to memory.
        client_settings=ChromaSettings(
            anonymized_telemetry=False,
            is_persistent=True,
            persist_directory=persist_directory,
        ),
    )


def get_store() -> Chroma:
    return _open(str(settings.chroma_dir))


def reset() -> None:
    """Forget and close open stores (when the data folder changes: tests, the evaluation).

    Chroma keeps every client in a process-wide cache that holds its index files open, and the
    files stay memory-mapped until their objects are collected; without both, each data folder
    used leaves four files open (Windows then runs out after a few hundred)."""
    from chromadb.api.client import SharedSystemClient

    _open.cache_clear()
    SharedSystemClient.clear_system_cache()
    gc.collect()


def chunk_id(document_id: str, index: int) -> str:
    return f"{document_id}-{index}"


def embed_chunks(chunks: Sequence) -> list[list[float]]:
    """The slow part of storing chunks, done on its own so no lock is held meanwhile."""
    return get_store().embeddings.embed_documents([c.text for c in chunks])


def add_chunks(
    *,
    workspace_id: str,
    document_id: str,
    filename: str,
    kind: str,
    chunks: Sequence,
    vectors: Sequence[Sequence[float]] | None = None,
    marked: bool = False,
) -> None:
    """Store chunks (ingestion.Chunk objects), embedding them unless `vectors` are given.
    `marked` passages are flagged wherever they are shown (a note saved from a flagged turn)."""
    if not chunks:
        return
    if vectors is None:
        vectors = embed_chunks(chunks)
    # What `add_texts` does after embedding; called directly so the vectors can come first.
    get_store()._collection.upsert(
        ids=[chunk_id(document_id, c.index) for c in chunks],
        embeddings=[list(v) for v in vectors],
        documents=[c.text for c in chunks],
        metadatas=[
            {
                "workspace_id": workspace_id,
                "document_id": document_id,
                "filename": filename,
                "kind": kind,
                "page": c.page if c.page else NO_PAGE,
                "chunk_index": c.index,
                "start": c.start,
                "marked": 1 if marked else 0,
            }
            for c in chunks
        ],
    )


class Excluding(frozenset):
    """A search scope given as the documents to leave out: with thousands of documents, leaving
    out a few is a short list where naming all the others is not. Empty means every document."""


def _filter(workspace_id: str, document_ids: Sequence[str] | None) -> dict:
    if isinstance(document_ids, Excluding):
        if not document_ids:
            return {"workspace_id": workspace_id}
        return {"$and": [{"workspace_id": workspace_id}, {"document_id": {"$nin": list(document_ids)}}]}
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
    store = get_store()
    # Never ask for more results than the collection holds (Chroma warns on every such query).
    k = min(k, store._collection.count())
    if k <= 0:
        return []
    return store.similarity_search_with_score(query, k=k, filter=_filter(workspace_id, document_ids))


def get_chunk(document_id: str, index: int) -> Document | None:
    result = get_store().get(ids=[chunk_id(document_id, index)], include=["documents", "metadatas"])
    if not result["ids"]:
        return None
    return Document(page_content=result["documents"][0], metadata=result["metadatas"][0])


def workspace_chunks(workspace_id: str) -> list[Document]:
    """Every chunk in one workspace (used to build the keyword index)."""
    result = get_store().get(where={"workspace_id": workspace_id}, include=["documents", "metadatas"])
    return [
        Document(page_content=text, metadata=meta)
        for text, meta in zip(result["documents"], result["metadatas"], strict=True)
    ]


def document_centroids(workspace_id: str) -> dict[str, list[float]]:
    """Each document's average passage embedding, normalised: a fingerprint of what it is about.

    Read from the stored embeddings, so it needs no model call.
    """
    import numpy as np

    result = get_store().get(where={"workspace_id": workspace_id}, include=["embeddings", "metadatas"])
    groups: dict[str, list] = {}
    for vector, meta in zip(result["embeddings"], result["metadatas"], strict=True):
        groups.setdefault(meta["document_id"], []).append(vector)
    centroids = {}
    for doc_id, vectors in groups.items():
        mean = np.asarray(vectors, dtype=np.float32).mean(axis=0)
        norm = float(np.linalg.norm(mean))
        if norm > 0:
            centroids[doc_id] = (mean / norm).tolist()
    return centroids


def document_chunks(document_id: str, limit: int | None = None) -> list[Document]:
    """All chunks of one document, in reading order."""
    result = get_store().get(where={"document_id": document_id}, include=["documents", "metadatas"])
    docs = [
        Document(page_content=text, metadata=meta)
        for text, meta in zip(result["documents"], result["metadatas"], strict=True)
    ]
    docs.sort(key=lambda d: d.metadata.get("chunk_index", 0))
    return docs[:limit] if limit else docs


def document_chunk_range(document_id: str, start: int, count: int) -> list[Document]:
    """Chunks `start` to `start + count - 1` of one document, in reading order."""
    if count <= 0:
        return []
    where = {
        "$and": [
            {"document_id": document_id},
            {"chunk_index": {"$gte": start}},
            {"chunk_index": {"$lt": start + count}},
        ]
    }
    result = get_store().get(where=where, include=["documents", "metadatas"])
    docs = [
        Document(page_content=text, metadata=meta)
        for text, meta in zip(result["documents"], result["metadatas"], strict=True)
    ]
    docs.sort(key=lambda d: d.metadata.get("chunk_index", 0))
    return docs


def delete_document(document_id: str) -> None:
    store = get_store()
    ids = store.get(where={"document_id": document_id}, include=[])["ids"]
    if ids:
        store.delete(ids=ids)
