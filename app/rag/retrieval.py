"""Find the passages for a question.

Modes: "dense" (semantic search only), "keyword" (BM25 only) or "hybrid" (both, merged with
Reciprocal Rank Fusion). Hybrid is the default: semantic search understands paraphrases,
keyword search pins down exact terms, and RRF combines rankings without tuning score scales.
With reranking on (the default), a cross-encoder then picks the final passages from a wider pool.

Neither semantic search nor the cross-encoder tells "Site 00042" from "Site 00142", so in hybrid
mode the passages containing every code the question names (keyword.codes) come first.
"""

from collections.abc import Sequence

from langchain_core.documents import Document

from app.config import settings
from app.rag import keyword, reranker, vectorstore

RRF_K = 60  # standard constant from Cormack et al. (2009)
RERANK_POOL = 12  # candidates the cross-encoder chooses from
MAX_PASSAGES = 8  # most passages sent to the model for one multi-part question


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


def codes_first(docs: Sequence[Document], codes: frozenset[str]) -> list[Document]:
    """The passages containing every one of the question's codes, then the rest, each in order."""
    if not codes:
        return list(docs)
    named = [codes <= set(keyword.tokenize(doc.page_content)) for doc in docs]
    return [d for d, n in zip(docs, named, strict=True) if n] + [
        d for d, n in zip(docs, named, strict=True) if not n
    ]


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
    # Fuse every candidate before cutting to n, so a passage only keyword search found (the one
    # naming the code asked about) can still come first.
    fused = reciprocal_rank_fusion([dense, sparse], len(dense) + len(sparse))
    return codes_first(fused, keyword.codes(query, workspace_id))[:n]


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
    ranked = reranker.rerank(query, pool, len(pool))
    if mode == "hybrid":
        ranked = codes_first(ranked, keyword.codes(query, workspace_id))
    return ranked[:k]


def retrieve_many(
    queries: Sequence[str],
    workspace_id: str,
    document_ids: Sequence[str] | None,
    k: int,
    rerank: bool | None = None,
) -> list[Document]:
    """Search each sub-question, then take turns so every part's best passages are included.

    One query is a plain search. Each extra query adds room for two more passages, up to
    MAX_PASSAGES (but never fewer than k), and a passage found by two queries appears once.
    """
    if len(queries) == 1:
        return retrieve(queries[0], workspace_id, document_ids, k, rerank=rerank)
    results = [retrieve(query, workspace_id, document_ids, k, rerank=rerank) for query in queries]
    budget = max(k, min(MAX_PASSAGES, k + 2 * (len(queries) - 1)))
    merged: list[Document] = []
    seen: set[tuple[str, int]] = set()
    for rank in range(max(len(hits) for hits in results)):
        for hits in results:
            if rank < len(hits) and _key(hits[rank]) not in seen:
                seen.add(_key(hits[rank]))
                merged.append(hits[rank])
    return merged[:budget]
