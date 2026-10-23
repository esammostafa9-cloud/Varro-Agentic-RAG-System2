"""BM25 keyword search over a workspace's chunks, to complement semantic search.

Semantic search can miss exact terms such as numbers, units and names; BM25 catches them.
The index is built lazily per workspace from the chunks stored in Chroma and dropped whenever
that workspace's documents change.
"""

import math
import re
import threading
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from langchain_core.documents import Document

from app.config import settings
from app.rag import vectorstore

# Words, and numbers that keep their separators ("6.8", "1,240").
_TOKEN = re.compile(r"[a-z0-9]+(?:[.,][0-9]+)*")
STOPWORDS = frozenset(
    (  # noqa: SIM905 - a word list reads better as one string than 60 literals
        "a an and are as at be but by can did do does for from had has have how i if in into is it its "
        "me my no not of on or our so than that the their them then there these they this to was we "
        "were what when where which who whom why will with you your"
    ).split()
)
K1 = 1.5
B = 0.75


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in STOPWORDS]


@dataclass
class BM25Index:
    docs: list[Document]
    term_freqs: list[Counter]
    lengths: list[int]
    doc_freq: Counter
    avg_length: float

    @classmethod
    def build(cls, docs: Iterable[Document]) -> "BM25Index":
        docs = list(docs)
        term_freqs = [Counter(tokenize(d.page_content)) for d in docs]
        lengths = [sum(tf.values()) for tf in term_freqs]
        doc_freq: Counter = Counter()
        for tf in term_freqs:
            doc_freq.update(tf.keys())
        avg = (sum(lengths) / len(lengths)) if lengths else 0.0
        return cls(docs, term_freqs, lengths, doc_freq, avg)

    def search(self, query: str, k: int, allowed: set[str] | None = None) -> list[tuple[Document, float]]:
        terms = set(tokenize(query))
        n = len(self.docs)
        if not terms or not n:
            return []
        scored = []
        for doc, tf, length in zip(self.docs, self.term_freqs, self.lengths, strict=True):
            if allowed is not None and doc.metadata.get("document_id") not in allowed:
                continue
            score = 0.0
            for term in terms:
                f = tf.get(term)
                if not f:
                    continue
                df = self.doc_freq[term]
                idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
                norm = 1 - B + B * (length / self.avg_length if self.avg_length else 1)
                score += idf * f * (K1 + 1) / (f + K1 * norm)
            if score > 0:
                scored.append((doc, score))
        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored[:k]


_cache: dict[tuple[str, str], BM25Index] = {}
_lock = threading.Lock()


def invalidate(workspace_id: str | None = None) -> None:
    """Forget cached indexes (one workspace, or all)."""
    with _lock:
        if workspace_id is None:
            _cache.clear()
        else:
            for key in [key for key in _cache if key[1] == workspace_id]:
                del _cache[key]


def _index(workspace_id: str) -> BM25Index:
    key = (str(settings.chroma_dir), workspace_id)
    with _lock:
        index = _cache.get(key)
        if index is None:
            index = BM25Index.build(vectorstore.workspace_chunks(workspace_id))
            _cache[key] = index
        return index


def search(
    query: str,
    workspace_id: str,
    document_ids: Sequence[str] | None,
    k: int,
) -> list[tuple[Document, float]]:
    allowed = set(document_ids) if document_ids else None
    return _index(workspace_id).search(query, k, allowed)
