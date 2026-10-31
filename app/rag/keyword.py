"""BM25 keyword search over a workspace's chunks, to complement semantic search.

Semantic search can miss exact terms such as numbers, units and names; BM25 catches them.
The index is built lazily per workspace from the chunks stored in Chroma. When a document
changes, only its chunks are read again and swapped in (document_changed).
"""

import heapq
import logging
import math
import re
import threading
import unicodedata
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable, Sequence

from langchain_core.documents import Document

from app.config import settings
from app.rag import vectorstore

logger = logging.getLogger(__name__)
# Words in any script, and numbers with their separators ("6.8", "1,240"). Thousands
# separators are then dropped so "1,240" and "1240" match; other comma runs are lists.
_TOKEN = re.compile(r"[^\W_]+(?:[.,][0-9]+)*")
_THOUSANDS = re.compile(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?")
STOPWORDS = frozenset(
    (  # noqa: SIM905 - a word list reads better as one string than 60 literals
        "a an and are as at be but by can did do does for from had has have how i if in into is it its "
        "me my no not of on or our so than that the their them then there these they this to was we "
        "were what when where which who whom why will with you your"
    ).split()
)
K1 = 1.5
B = 0.75
# A term with a digit in it that only a few documents contain names one thing: a code, a reference,
# an id ("00042", "ab12", "2024" in a small library). Semantic search blurs these ("Site 00042" and
# "Site 00142" read alike), so retrieval puts the passages that contain them first.
CODE_MAX_DOCUMENTS = 3
MAX_CACHED = 8  # workspaces whose index stays in memory; the one searched longest ago goes first


def is_code(term: str) -> bool:
    """A term that could name one thing: has a digit, and is not a bare one- or two-digit number."""
    return any(c.isdigit() for c in term) and (len(term) > 2 or not term.isdigit())


def tokenize(text: str) -> list[str]:
    tokens = []
    for token in _TOKEN.findall(unicodedata.normalize("NFKC", text).casefold()):
        if "," in token:
            if _THOUSANDS.fullmatch(token):
                token = token.replace(",", "")
            else:
                tokens.extend(part for part in token.split(",") if part not in STOPWORDS)
                continue
        if token not in STOPWORDS:
            tokens.append(token)
    return tokens


class BM25Index:
    """BM25 over a workspace's chunks, as an inverted index: each term lists the chunks that hold
    it, so a search reads only the chunks that share a word with the question. A document's
    chunks can be swapped in place, so a change costs that document, not the whole workspace.
    Every read and change holds the index's own lock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._chunks: dict[int, tuple[Document, tuple[str, ...], int]] = {}  # id: chunk, terms, length
        self._by_document: dict[str, list[int]] = {}
        self._postings: dict[str, dict[int, int]] = {}  # term: {chunk id: times it occurs there}
        self._code_documents: dict[str, Counter] = {}  # code-like term (is_code): {document: chunks}
        self._total_length = 0
        self._next_id = 0

    @classmethod
    def build(cls, docs: Iterable[Document]) -> "BM25Index":
        index = cls()
        index._add(docs)
        return index

    def _add(self, docs: Iterable[Document]) -> None:
        for doc in docs:
            tf = Counter(tokenize(doc.page_content))
            chunk_id = self._next_id
            self._next_id += 1
            document_id = doc.metadata.get("document_id", "")
            length = sum(tf.values())
            self._chunks[chunk_id] = (doc, tuple(tf), length)
            self._by_document.setdefault(document_id, []).append(chunk_id)
            self._total_length += length
            for term, f in tf.items():
                self._postings.setdefault(term, {})[chunk_id] = f
                if is_code(term):
                    self._code_documents.setdefault(term, Counter())[document_id] += 1

    def _remove(self, document_id: str) -> None:
        for chunk_id in self._by_document.pop(document_id, ()):
            _, terms, length = self._chunks.pop(chunk_id)
            self._total_length -= length
            for term in terms:
                posting = self._postings[term]
                del posting[chunk_id]
                if not posting:
                    del self._postings[term]
                if is_code(term):
                    holders = self._code_documents[term]
                    holders[document_id] -= 1
                    if holders[document_id] <= 0:
                        del holders[document_id]
                    if not holders:
                        del self._code_documents[term]

    def replace_document(self, document_id: str, read_chunks: Callable[[], list[Document]]) -> None:
        """Swap one document's chunks for what `read_chunks` returns now (none: it is gone). The
        read happens under the lock, so of two changes to one document the later read wins, and
        before anything is removed, so a failed read leaves the index as it was."""
        with self._lock:
            chunks = read_chunks()
            self._remove(document_id)
            self._add(chunks)

    def codes(self, query: str) -> frozenset[str]:
        """The question's terms that name one thing here: code-like, and in few documents."""
        with self._lock:
            return frozenset(
                term
                for term in tokenize(query)
                if is_code(term) and 0 < len(self._code_documents.get(term, ())) <= CODE_MAX_DOCUMENTS
            )

    def search(
        self, query: str, k: int, allowed: set[str] | None = None, excluded: frozenset[str] = frozenset()
    ) -> list[tuple[Document, float]]:
        terms = set(tokenize(query))
        with self._lock:
            n = len(self._chunks)
            if not terms or not n:
                return []
            avg_length = self._total_length / n
            scores: dict[int, float] = {}
            for term in terms:
                posting = self._postings.get(term)
                if not posting:
                    continue
                df = len(posting)
                idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
                for chunk_id, f in posting.items():
                    norm = 1 - B + B * (self._chunks[chunk_id][2] / avg_length if avg_length else 1)
                    scores[chunk_id] = scores.get(chunk_id, 0.0) + idf * f * (K1 + 1) / (f + K1 * norm)
            hits = []
            for chunk_id, score in scores.items():
                doc = self._chunks[chunk_id][0]
                doc_id = doc.metadata.get("document_id")
                if score > 0 and (allowed is None or doc_id in allowed) and doc_id not in excluded:
                    hits.append((score, -chunk_id, doc))
        # Highest first; equal scores keep the order the chunks were added in.
        return [(doc, score) for score, _, doc in heapq.nlargest(k, hits, key=lambda hit: hit[:2])]


_cache: OrderedDict[tuple[str, str], BM25Index] = OrderedDict()
_lock = threading.Lock()
_generation = 0  # bumped by every change, so a build that overlapped one isn't cached


def invalidate(workspace_id: str | None = None) -> None:
    """Forget cached indexes (one workspace, or all)."""
    global _generation
    with _lock:
        _generation += 1
        if workspace_id is None:
            _cache.clear()
        else:
            for key in [key for key in _cache if key[1] == workspace_id]:
                del _cache[key]


def document_changed(workspace_id: str, document_id: str) -> None:
    """A document's chunks were added, replaced or removed. A cached index takes the change in
    place, reading only that document's chunks; an index being built right now isn't cached.

    Never raises: callers run it on their success, failure and deletion paths. If the chunks
    can't be read, the workspace's index is dropped and rebuilt on the next search."""
    global _generation
    key = (str(settings.chroma_dir), workspace_id)
    with _lock:
        _generation += 1
        index = _cache.get(key)
    if index is None:
        return
    try:
        index.replace_document(
            document_id,
            lambda: [
                chunk
                for chunk in vectorstore.document_chunks(document_id)
                if chunk.metadata.get("workspace_id") == workspace_id
            ],
        )
    except Exception as exc:
        logger.warning("Could not update the keyword index for %s (%s)", document_id, type(exc).__name__)
        invalidate(workspace_id)


def _index(workspace_id: str) -> BM25Index:
    key = (str(settings.chroma_dir), workspace_id)
    with _lock:
        index = _cache.get(key)
        generation = _generation
        if index is not None:
            _cache.move_to_end(key)
            return index
    # Build outside the lock so one large workspace doesn't stall every other search. If the
    # documents changed meanwhile, use this index once but don't cache it.
    index = BM25Index.build(vectorstore.workspace_chunks(workspace_id))
    with _lock:
        if _generation == generation:
            _cache[key] = index
            while len(_cache) > MAX_CACHED:
                _cache.popitem(last=False)
    return index


def codes(query: str, workspace_id: str) -> frozenset[str]:
    """The question's codes, references and ids that only a few documents in the workspace contain."""
    return _index(workspace_id).codes(query)


def search(
    query: str,
    workspace_id: str,
    document_ids: Sequence[str] | None,
    k: int,
) -> list[tuple[Document, float]]:
    if isinstance(document_ids, vectorstore.Excluding):
        return _index(workspace_id).search(query, k, excluded=document_ids)
    allowed = set(document_ids) if document_ids else None
    return _index(workspace_id).search(query, k, allowed)
