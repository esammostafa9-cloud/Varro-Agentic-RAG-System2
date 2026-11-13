"""Cross-encoder reranking of the fused candidates.

Semantic and keyword search score the question and each passage separately. A cross-encoder
reads the question and the passage together, so it orders the final few passages better
(README, "Evaluation", has the measurements and how the model was chosen).

The default model (BAAI/bge-reranker-base, about 1.1 GB) takes well under a second per question
on a laptop CPU, and a few tens of milliseconds on a GPU (DEVICE); RERANK_MODEL can switch to the
smaller MiniLM cross-encoder.
If it can't be loaded, for example offline before its first download, retrieval keeps the
fused order and tries again later instead of failing the question.
"""

import logging
import threading
import time
from collections.abc import Sequence

from langchain_core.documents import Document

from app.config import settings

logger = logging.getLogger(__name__)

RETRY_AFTER_SECONDS = 600

_model = None
_unavailable_until = 0.0
_lock = threading.Lock()


def load_model():
    from sentence_transformers import CrossEncoder

    from app.rag.embeddings import MODEL_REVISIONS, device

    revision = MODEL_REVISIONS.get(settings.rerank_model)
    return CrossEncoder(settings.rerank_model, device=device(), revision=revision)


def get_model():
    """The cross-encoder, loaded once; None while it is unavailable."""
    global _model, _unavailable_until
    with _lock:
        if _model is None and time.monotonic() >= _unavailable_until:
            try:
                _model = load_model()
            except Exception as exc:
                _unavailable_until = time.monotonic() + RETRY_AFTER_SECONDS
                logger.warning(
                    "Reranking unavailable (%s); using the fused order for the next %d minutes",
                    type(exc).__name__,
                    RETRY_AFTER_SECONDS // 60,
                )
        return _model


def reset() -> None:
    """Forget the loaded model and any back-off (used by tests)."""
    global _model, _unavailable_until
    with _lock:
        _model = None
        _unavailable_until = 0.0


def rerank(query: str, docs: Sequence[Document], k: int) -> list[Document]:
    """The k passages the cross-encoder rates most relevant, best first."""
    docs = list(docs)
    model = get_model() if len(docs) > 1 else None
    if model is None:
        return docs[:k]
    try:
        scores = model.predict([(query, doc.page_content) for doc in docs])
    except Exception as exc:
        logger.warning("Reranking failed (%s); using the fused order", type(exc).__name__)
        return docs[:k]
    order = sorted(range(len(docs)), key=lambda i: float(scores[i]), reverse=True)
    return [docs[i] for i in order[:k]]
