"""Find the passages for a question.

Modes: "dense" (semantic search only), "keyword" (BM25 only) or "hybrid" (both, merged with
Reciprocal Rank Fusion). Hybrid is the default: semantic search understands paraphrases,
keyword search pins down exact terms, and RRF combines rankings without tuning score scales.
With reranking on (the default), a cross-encoder then picks the final passages from a wider pool.
"""

from collections.abc import Sequence

from langchain_core.documents import Document

from app.config import settings
from app.rag import keyword, reranker, vectorstore

RRF_K = 60  # standard constant from Cormack et al. (2009)
RERANK_POOL = 12  # candidates the cross-encoder chooses from


def _key(doc: Document) -> tuple[str, int]:
    return doc.metadata.get("document_id", ""), int(doc.metadata.get("chunk_index", 0))


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[Document]], k: int, rrf_k: int = RRF_K
) -> list[Document]:
    """Merge rankings: each appearance adds 1 / (rrf_k + rank). Ties keep first-seen order."""
    scores: dict[tuple[str, int], float] = {}
    first: dict[tuple[str, int], Document] = {}
    for ranking in rankings:
        for rank, doc in enumerate(ranking, start=1):
            key = _key(doc)
            scores[key] = scores.get(key, 0.0) + 1.0 / (rrf_k + rank)
            first.setdefault(key, doc)
    ordered = sorted(scores, key=lambda key: scores[key], reverse=True)
    return [first[key] for key in ordered[:k]]


def _search(
    query: str, workspace_id: str, document_ids: Sequence[str] | None, n: int, mode: str
) -> list[Document]:
    if mode == "dense":
        return [doc for doc, _ in vectorstore.search(query, workspace_id, document_ids, n)]
    if mode == "keyword":
        return [doc for doc, _ in keyword.search(query, workspace_id, document_ids, n)]
    candidates = max(n * 3, 12)
    dense = [doc for doc, _ in vectorstore.search(query, workspace_id, document_ids, candidates)]
    sparse = [doc for doc, _ in keyword.search(query, workspace_id, document_ids, candidates)]
    return reciprocal_rank_fusion([dense, sparse], n)


def retrieve(
    query: str,
    workspace_id: str,
    document_ids: Sequence[str] | None,
    k: int,
    mode: str | None = None,
    rerank: bool | None = None,
) -> list[Document]:
    mode = mode or settings.retrieval_mode
    if not (settings.rerank if rerank is None else rerank):
        return _search(query, workspace_id, document_ids, k, mode)
    pool = _search(query, workspace_id, document_ids, max(k * 3, RERANK_POOL), mode)
    return reranker.rerank(query, pool, k)
