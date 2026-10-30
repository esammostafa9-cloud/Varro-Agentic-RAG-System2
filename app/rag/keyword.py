"""BM25 keyword search over a workspace's chunks, to complement semantic search.

Semantic search can miss exact terms such as numbers, units and names; BM25 catches them.
The index is built lazily per workspace from the chunks stored in Chroma and dropped whenever
that workspace's documents change.
"""

import math
import re
import threading
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from langchain_core.documents import Document

from app.config import settings
from app.rag import vectorstore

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


@dataclass
class BM25Index:
    docs: list[Document]
    term_freqs: list[Counter]
    lengths: list[int]
    doc_freq: Counter
    avg_length: float
    code_documents: dict[str, set[str]]  # each code-like term (is_code): the documents that have it

    @classmethod
    def build(cls, docs: Iterable[Document]) -> "BM25Index":
        docs = list(docs)
        term_freqs = [Counter(tokenize(d.page_content)) for d in docs]
        lengths = [sum(tf.values()) for tf in term_freqs]
        doc_freq: Counter = Counter()
        code_documents: dict[str, set[str]] = {}
        for doc, tf in zip(docs, term_freqs, strict=True):
            doc_freq.update(tf.keys())
            for term in tf:
                if is_code(term):
                    code_documents.setdefault(term, set()).add(doc.metadata.get("document_id", ""))
        avg = (sum(lengths) / len(lengths)) if lengths else 0.0
        return cls(docs, term_freqs, lengths, doc_freq, avg, code_documents)

    def codes(self, query: str) -> frozenset[str]:
        """The question's terms that name one thing here: code-like, and in few documents."""
        return frozenset(
            term
            for term in tokenize(query)
            if is_code(term) and 0 < len(self.code_documents.get(term, ())) <= CODE_MAX_DOCUMENTS
        )

    def search(
        self, query: str, k: int, allowed: set[str] | None = None, excluded: frozenset[str] = frozenset()
    ) -> list[tuple[Document, float]]:
        terms = set(tokenize(query))
        n = len(self.docs)
        if not terms or not n:
            return []
        scored = []
        for doc, tf, length in zip(self.docs, self.term_freqs, self.lengths, strict=True):
            doc_id = doc.metadata.get("document_id")
            if (allowed is not None and doc_id not in allowed) or doc_id in excluded:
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
_generation = 0  # bumped by every invalidate()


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


def _index(workspace_id: str) -> BM25Index:
    key = (str(settings.chroma_dir), workspace_id)
    with _lock:
        index = _cache.get(key)
        generation = _generation
    if index is not None:
        return index
    # Build outside the lock so one large workspace doesn't stall every other search. If the
    # documents changed meanwhile, use this index once but don't cache it.
    index = BM25Index.build(vectorstore.workspace_chunks(workspace_id))
    with _lock:
        if _generation == generation:
            _cache[key] = index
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
