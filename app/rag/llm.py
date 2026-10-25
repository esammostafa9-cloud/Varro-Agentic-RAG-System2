"""Chat model providers: Groq (cloud) and Ollama (runs on this computer).

The active provider defaults to LLM_PROVIDER and can be switched at runtime from the UI;
the choice is stored in the app database.
"""

import time
from functools import lru_cache
from typing import Literal

import httpx
from langchain_core.language_models.chat_models import BaseChatModel

from app import db
from app.config import LLMProvider, settings
from app.errors import UnavailableError

PROVIDERS: tuple[LLMProvider, ...] = ("groq", "ollama")
Purpose = Literal["chat", "extract"]
_SETTING_KEY = "llm_provider"
_OLLAMA_CACHE_SECONDS = 5.0
_ollama_cache: dict[str, tuple[float, bool, str]] = {}


def provider_label(provider: str) -> str:
    return {"groq": "Groq (cloud)", "ollama": "Ollama (this computer)"}[provider]


def provider_model(provider: str) -> str:
    return settings.llm_model if provider == "groq" else settings.ollama_model


def active_provider() -> LLMProvider:
    stored = db.get_setting(_SETTING_KEY)
    return stored if stored in PROVIDERS else settings.llm_provider  # type: ignore[return-value]


def set_active_provider(provider: LLMProvider) -> None:
    ok, reason = provider_status(provider)
    if not ok:
        raise UnavailableError(reason)
    db.set_setting(_SETTING_KEY, provider)


def ollama_status() -> tuple[bool, str]:
    """Whether Ollama is reachable and has the configured model. Cached briefly."""
    key = f"{settings.ollama_base_url}|{settings.ollama_model}"
    cached = _ollama_cache.get(key)
    if cached and time.monotonic() - cached[0] < _OLLAMA_CACHE_SECONDS:
        return cached[1], cached[2]
    try:
        resp = httpx.get(f"{settings.ollama_base_url}/api/tags", timeout=1.5)
        resp.raise_for_status()
        names = {m.get("name", "") for m in resp.json().get("models", [])}
        wanted = settings.ollama_model
        if wanted in names or f"{wanted}:latest" in names:
            result = (True, "")
        else:
            result = (False, f"Model {wanted} isn't downloaded yet. Run: ollama pull {wanted}")
    except (httpx.HTTPError, ValueError):
        result = (False, f"Ollama isn't running at {settings.ollama_base_url}")
    _ollama_cache[key] = (time.monotonic(), *result)
    return result


def provider_status(provider: str) -> tuple[bool, str]:
    if provider == "groq":
        if settings.groq_configured:
            return True, ""
        return False, "No Groq API key. Add GROQ_API_KEY to your .env file and restart."
    if provider == "ollama":
        return ollama_status()
    return False, f"Unknown provider: {provider}"


def ensure_available(provider: str | None = None) -> LLMProvider:
    """Raise UnavailableError with a helpful message unless the provider can be used."""
    chosen = provider or active_provider()
    if chosen == "groq" and not settings.groq_configured:
        raise UnavailableError(
            "No language model is set up. Add GROQ_API_KEY to your .env file "
            "and restart, or switch to Ollama."
        )
    if chosen not in PROVIDERS:
        raise UnavailableError(f"Unknown provider: {chosen}")
    return chosen  # type: ignore[return-value]


# Drafting tasks extracts JSON. It needs room for 20 tasks, and GPT-OSS counts its reasoning
# against the same limit; low effort keeps the reply inside it and under Groq's free 8K tokens
# a minute. A configured LLM_MAX_TOKENS larger than this is kept.
EXTRACT_MAX_TOKENS = 3072
# Ollama's default context window is smaller than a prompt with 12 passages and silently cuts
# the start of a longer one off.
OLLAMA_CONTEXT = 8192


def build_chat_model(provider: str, purpose: Purpose = "chat") -> BaseChatModel:
    """A chat model for `provider`.

    "chat" answers questions. "extract" returns JSON: deterministic, with room for the reply,
    brief reasoning on GPT-OSS and JSON mode on Ollama.
    """
    extract = purpose == "extract"
    temperature = 0.0 if extract else settings.llm_temperature
    limit = max(EXTRACT_MAX_TOKENS, settings.llm_max_tokens) if extract else settings.llm_max_tokens
    if provider == "groq":
        from langchain_groq import ChatGroq

        if not settings.groq_configured:
            raise UnavailableError("GROQ_API_KEY is not set")
        # Only the GPT-OSS models take a reasoning effort; others would reject the request.
        reasoning = (
            {"reasoning_effort": "low"} if extract and settings.llm_model.startswith("openai/gpt-oss") else {}
        )
        return ChatGroq(
            api_key=settings.groq_api_key,
            model=settings.llm_model,
            temperature=temperature,
            max_tokens=limit,
            timeout=60,
            max_retries=2,
            **reasoning,
        )
    if provider == "ollama":
        from langchain_ollama import ChatOllama

        return ChatOllama(
            model=settings.ollama_model,
            base_url=settings.ollama_base_url,
            temperature=temperature,
            num_predict=limit,
            num_ctx=OLLAMA_CONTEXT,
            format="json" if extract else None,
            # Per-read timeout. Without one a stalled model pins a server thread forever,
            # and Stop can't free it. Generous enough for a cold model load.
            client_kwargs={"timeout": 180},
        )
    raise UnavailableError(f"Unknown provider: {provider}")


@lru_cache(maxsize=2 * len(PROVIDERS))
def _cached_model(provider: str, purpose: Purpose) -> BaseChatModel:
    return build_chat_model(provider, purpose)


def get_chat_model(provider: str | None = None, *, purpose: Purpose = "chat") -> BaseChatModel:
    """The chat model for `provider` (or the active one). Raises UnavailableError if not set up."""
    return _cached_model(ensure_available(provider), purpose)
