"""Local embeddings — runs on this machine (GPU or CPU), no API, no rate limits."""

import logging
from functools import lru_cache

from langchain_huggingface import HuggingFaceEmbeddings

from app.config import settings

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def device() -> str:
    """Where the local models run (DEVICE): "cuda" when asked for or found, otherwise "cpu"."""
    import torch

    found = torch.cuda.is_available()
    if settings.device == "cuda" and not found:
        logger.warning("DEVICE=cuda, but PyTorch finds no CUDA GPU; using the CPU")
    chosen = "cuda" if found and settings.device != "cpu" else "cpu"
    logger.info("Local models run on the %s", "GPU" if chosen == "cuda" else "CPU")
    return chosen


@lru_cache(maxsize=1)
def get_embeddings() -> HuggingFaceEmbeddings:
    """Singleton embeddings model. Lazy-loaded on first use."""
    return HuggingFaceEmbeddings(
        model_name=settings.embedding_model,
        model_kwargs={"device": device()},
        encode_kwargs={"normalize_embeddings": True},
    )
