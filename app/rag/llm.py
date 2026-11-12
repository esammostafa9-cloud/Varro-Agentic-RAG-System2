"""Chat model providers: Groq (cloud), any OpenAI-compatible endpoint, and Ollama (this computer).

Each provider's key, model and address come from Settings when saved there (the key encrypted),
otherwise from the environment. The active provider defaults to LLM_PROVIDER and can be switched
at runtime; every choice is stored in the app database.

A key is bound to the address it was saved (or set) for: changing a provider's address never
sends an existing key to the new one. Every address is checked before the server connects to it
(see `security.resolve_model_endpoint`).
"""

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlparse

import httpx
from langchain_core.language_models.chat_models import BaseChatModel

from app import crypto, db
from app.config import LLMProvider, check_base_url, settings
from app.errors import UnavailableError, ValidationError
from app.rag.web import _pinned_request
from app.security import origin, resolve_model_endpoint
from app.services import usage

PROVIDERS: tuple[LLMProvider, ...] = ("groq", "openai", "ollama")
Purpose = Literal["chat", "extract", "agent"]
KeySource = Literal["saved", "environment"]
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
_SETTING_KEY = "llm_provider"
_OLLAMA_CACHE_SECONDS = 5.0
_ollama_cache: dict[str, tuple[float, bool, str]] = {}
_LIST_TIMEOUT = 8.0
_MAX_LIST_BYTES = 2_000_000  # a model list is a few KB; anything larger is not one
_MAX_MODELS = 500
MAX_MODEL_NAME = 200

_LABELS = {"groq": "Groq", "openai": "OpenAI-compatible", "ollama": "Ollama (this computer)"}


@dataclass(frozen=True)
class ProviderConfig:
    provider: LLMProvider
    model: str
    base_url: str
    api_key: str | None = field(repr=False)  # never leaves the server, nor a log line
    key_source: KeySource | None


def provider_label(provider: str) -> str:
    return _LABELS[provider]


def _saved(provider: str) -> dict:
    raw = db.get_setting(f"provider.{provider}")
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _text(saved: dict, key: str) -> str:
    value = saved.get(key)
    return value if isinstance(value, str) else ""


def _env_base(provider: str) -> str:
    bases = {"groq": GROQ_BASE_URL, "openai": settings.openai_base_url, "ollama": settings.ollama_base_url}
    return bases[provider]


def trusted_origins() -> frozenset[str]:
    """Addresses set by whoever runs the server (.env), as opposed to typed in Settings."""
    return frozenset(origin(_env_base(p)) for p in PROVIDERS)


def _key_for(provider: str, base: str, saved: dict) -> tuple[str | None, KeySource | None]:
    """The key that may be sent to `base`: one saved for that address, or the environment's key
    when `base` is the environment's address. Never a key bound to another address."""
    if provider == "ollama":
        return None, None
    token = _text(saved, "api_key")
    if token and _text(saved, "key_origin") == origin(base):
        key = crypto.decrypt(token)
        if key:
            return key, "saved"
    env_key = {"groq": settings.groq_api_key, "openai": settings.openai_api_key}[provider]
    if env_key is not None and env_key.get_secret_value() and origin(base) == origin(_env_base(provider)):
        return env_key.get_secret_value(), "environment"
    return None, None


def config(provider: str) -> ProviderConfig:
    """The provider's effective settings: what was saved in Settings, else the environment."""
    if provider not in PROVIDERS:
        raise UnavailableError(f"Unknown provider: {provider}")
    saved = _saved(provider)
    model = _text(saved, "model")
    base = GROQ_BASE_URL if provider == "groq" else _text(saved, "base_url") or _env_base(provider)
    key, source = _key_for(provider, base, saved)
    defaults = {"groq": settings.llm_model, "openai": settings.openai_model, "ollama": settings.ollama_model}
    return ProviderConfig(provider, model or defaults[provider], base, key, source)  # type: ignore[arg-type]


def check_endpoint(cfg: ProviderConfig) -> str:
    """Whether the server may connect to this provider's address; returns the checked IP."""
    return resolve_model_endpoint(cfg.base_url, sends_key=cfg.provider != "ollama", trusted=trusted_origins())


def provider_model(provider: str) -> str:
    return config(provider).model


def active_provider() -> LLMProvider:
    stored = db.get_setting(_SETTING_KEY)
    return stored if stored in PROVIDERS else settings.llm_provider  # type: ignore[return-value]


def set_active_provider(provider: LLMProvider) -> None:
    ok, reason = provider_status(provider)
    if not ok:
        raise UnavailableError(reason)
    db.set_setting(_SETTING_KEY, provider)


def ollama_status() -> tuple[bool, str]:
    """Whether Ollama is reachable and has the chosen model. Cached briefly."""
    cfg = config("ollama")
    key = f"{cfg.base_url}|{cfg.model}"
    cached = _ollama_cache.get(key)
    if cached and time.monotonic() - cached[0] < _OLLAMA_CACHE_SECONDS:
        return cached[1], cached[2]
    try:
        check_endpoint(cfg)
        resp = httpx.get(f"{cfg.base_url}/api/tags", timeout=1.5)
        resp.raise_for_status()
        names = {m.get("name", "") for m in resp.json().get("models", [])}
        if cfg.model in names or f"{cfg.model}:latest" in names:
            result = (True, "")
        else:
            result = (False, f"Model {cfg.model} isn't downloaded yet. Run: ollama pull {cfg.model}")
    except ValidationError as exc:
        result = (False, exc.detail)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, AttributeError):
        result = (False, f"Ollama isn't running at {cfg.base_url}")
    _ollama_cache[key] = (time.monotonic(), *result)
    return result


def provider_status(provider: str) -> tuple[bool, str]:
    if provider == "groq":
        if config("groq").api_key:
            return True, ""
        return False, "No Groq API key. Add one in Settings (or GROQ_API_KEY in .env)."
    if provider == "openai":
        cfg = config("openai")
        if not cfg.api_key:
            return False, "No API key for this address yet. Add the key and choose a model in Settings."
        if not cfg.model:
            return False, "Choose a model in Settings."
        return True, ""
    if provider == "ollama":
        return ollama_status()
    return False, f"Unknown provider: {provider}"


def ensure_available(provider: str | None = None) -> LLMProvider:
    """Raise UnavailableError with a helpful message unless the provider can be used."""
    chosen = provider or active_provider()
    if chosen not in PROVIDERS:
        raise UnavailableError(f"Unknown provider: {chosen}")
    if chosen == "groq" and not config("groq").api_key:
        raise UnavailableError(
            "No language model is set up. Add a Groq API key in Settings (or GROQ_API_KEY in .env), "
            "or switch to another provider."
        )
    if chosen == "openai":
        ok, reason = provider_status("openai")
        if not ok:
            raise UnavailableError(reason)
    return chosen  # type: ignore[return-value]


# ---------- Listing models and testing a connection ----------


def _host(url: str) -> str:
    return urlparse(url).hostname or url


def _get(url: str, headers: dict[str, str], ip: str) -> httpx.Response:
    """GET `url` from the already-checked `ip` (a second DNS answer could point elsewhere),
    following no redirect: an address that answers elsewhere is not the one that was typed."""
    with httpx.Client(timeout=_LIST_TIMEOUT, follow_redirects=False) as client:
        request = _pinned_request(client, url, ip)
        request.headers.update(headers)
        return client.send(request)


def list_models(cfg: ProviderConfig) -> list[str]:
    """The models the provider offers. Costs no tokens, so it doubles as a test of the key.

    Raises ValidationError with a plain reason. The server's reply is never passed on: the
    address is typed by a person, and its pages must not be readable through this app.
    """
    if cfg.provider == "ollama":
        url, headers = f"{cfg.base_url}/api/tags", {}
    else:
        if not cfg.api_key:
            raise ValidationError("Enter an API key first.")
        url, headers = f"{cfg.base_url}/models", {"Authorization": f"Bearer {cfg.api_key}"}
    host = _host(cfg.base_url)
    ip = check_endpoint(cfg)
    try:
        resp = _get(url, headers, ip)
    except (httpx.HTTPError, httpx.InvalidURL):
        # One message for refused, unreachable and slow: the difference would map the network.
        raise ValidationError(f"Could not get an answer from {host}. Check the address.") from None
    if resp.status_code in (401, 403):
        raise ValidationError("The API key was rejected.")
    if resp.status_code == 404:
        hint = " Check that it ends in /v1." if cfg.provider == "openai" else ""
        raise ValidationError(f"No model list at that address.{hint}")
    if resp.status_code >= 300 or len(resp.content) > _MAX_LIST_BYTES:
        raise ValidationError("That address didn't answer like a model API.")
    try:
        data = resp.json()
        items = data["models"] if cfg.provider == "ollama" else data["data"]
        names = [str(m["name"] if cfg.provider == "ollama" else m["id"]) for m in items]
    except (ValueError, KeyError, TypeError):
        raise ValidationError("That address didn't answer like a model API.") from None
    clean = sorted({n.strip() for n in names if n.strip() and len(n.strip()) <= MAX_MODEL_NAME})
    return clean[:_MAX_MODELS]


_save_lock = threading.Lock()


def save_provider(
    provider: str,
    *,
    api_key: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    activate: bool = False,
) -> list[str]:
    """Test the new settings against the provider, then store them (the key encrypted).

    Fields left as None keep their current value. Returns the provider's models. Nothing is
    stored unless the test passes, so a mistyped key never replaces a working one.
    """
    if provider not in PROVIDERS:
        raise ValidationError(f"Unknown provider: {provider}")
    if provider == "ollama" and api_key:
        raise ValidationError("Ollama takes no API key.")
    current = config(provider)
    if base_url is not None and provider != "groq":
        try:
            base_url = check_base_url(base_url)
        except ValueError as exc:
            raise ValidationError(str(exc)) from None
    new_base = base_url if base_url is not None and provider != "groq" else current.base_url
    if api_key:
        key: str | None = api_key.strip()
    else:
        # Without a new key, only a key already bound to this address may be used.
        key = _key_for(provider, new_base, _saved(provider))[0]
        if provider != "ollama" and key is None and current.api_key is not None:
            raise ValidationError(
                "Paste the API key again: a key is only sent to the address it was saved for."
            )
    candidate = ProviderConfig(
        current.provider,
        (model if model is not None else current.model).strip(),
        new_base,
        key,
        current.key_source,
    )
    models = list_models(candidate)
    offered = candidate.model in models or f"{candidate.model}:latest" in models
    if candidate.model and models and not offered:
        raise ValidationError(f"{candidate.model} isn't offered at this address. Choose one from the list.")

    with _save_lock:
        saved = _saved(provider)
        if candidate.model:
            saved["model"] = candidate.model
        if base_url is not None and provider != "groq":
            saved["base_url"] = candidate.base_url
        if api_key:
            saved["api_key"] = crypto.encrypt(candidate.api_key or "")
            saved["key_origin"] = origin(candidate.base_url)
        db.set_setting(f"provider.{provider}", json.dumps(saved))
        _forget_models()
    if activate:
        set_active_provider(provider)  # type: ignore[arg-type]
    return models


def forget_key(provider: str) -> None:
    """Remove a key saved in Settings; a key from the environment, if any, applies again."""
    if provider not in ("groq", "openai"):
        raise ValidationError("This provider has no API key.")
    with _save_lock:
        saved = _saved(provider)
        saved.pop("api_key", None)
        saved.pop("key_origin", None)
        db.set_setting(f"provider.{provider}", json.dumps(saved))
        _forget_models()


def remote_models(provider: str) -> list[str]:
    """The models offered with the saved settings, for the model menu in Settings."""
    return list_models(config(provider))


# ---------- Building chat models ----------

# Drafting tasks extracts JSON. It needs room for 20 tasks, and GPT-OSS counts its reasoning
# against the same limit; low effort keeps the reply inside it and under Groq's free 8K tokens
# a minute. A configured LLM_MAX_TOKENS larger than this is kept.
EXTRACT_MAX_TOKENS = 3072
# An agent round reasons, then writes tool calls (a whole plan's drafts in one draft_tasks) or the
# answer, all within one limit. At the chat limit GPT-OSS ran out mid-reasoning and returned
# nothing, which read as "the documents don't say". A larger LLM_MAX_TOKENS is kept.
AGENT_MAX_TOKENS = 4096
# Ollama's default context window is smaller than a prompt with 12 passages and silently cuts
# the start of a longer one off.
OLLAMA_CONTEXT = 8192


def _usable(cfg: ProviderConfig) -> None:
    """Refuse to build a client for an address the server may not connect to."""
    try:
        check_endpoint(cfg)
    except ValidationError as exc:
        raise UnavailableError(exc.detail) from None


def build_chat_model(provider: str, purpose: Purpose = "chat") -> BaseChatModel:
    """A chat model for `provider`, with its current settings.

    "chat" answers questions. "extract" returns JSON: deterministic, with room for the reply,
    brief reasoning on GPT-OSS and JSON mode on Ollama. "agent" runs Agent mode's tool rounds,
    with room to reason and then call the tools.
    """
    cfg = config(provider)
    extract = purpose == "extract"
    temperature = 0.0 if extract else settings.llm_temperature
    limit = settings.llm_max_tokens
    if extract:
        limit = max(EXTRACT_MAX_TOKENS, limit)
    elif purpose == "agent":
        limit = max(AGENT_MAX_TOKENS, limit)
    if provider == "groq":
        from langchain_groq import ChatGroq

        if not cfg.api_key:
            raise UnavailableError("GROQ_API_KEY is not set")
        # Only the GPT-OSS models take a reasoning effort; others would reject the request.
        reasoning = {"reasoning_effort": "low"} if extract and cfg.model.startswith("openai/gpt-oss") else {}
        return ChatGroq(
            api_key=cfg.api_key,
            model=cfg.model,
            temperature=temperature,
            max_tokens=limit,
            timeout=60,
            max_retries=2,
            callbacks=[usage.Recorder(provider, cfg.model)],
            **reasoning,
        )
    if provider == "openai":
        from langchain_openai import ChatOpenAI

        if not cfg.api_key or not cfg.model:
            raise UnavailableError("The OpenAI-compatible provider isn't set up yet")
        _usable(cfg)
        return ChatOpenAI(
            api_key=cfg.api_key,
            base_url=cfg.base_url,
            model=cfg.model,
            temperature=temperature,
            max_tokens=limit,
            timeout=60,
            max_retries=2,
            # A redirect would carry the prompt, passages included, to another host.
            http_client=httpx.Client(timeout=60, follow_redirects=False),
        )
    if provider == "ollama":
        from langchain_ollama import ChatOllama

        _usable(cfg)
        return ChatOllama(
            model=cfg.model,
            base_url=cfg.base_url,
            temperature=temperature,
            num_predict=limit,
            num_ctx=OLLAMA_CONTEXT,
            format="json" if extract else None,
            # Per-read timeout. Without one a stalled model pins a server thread forever,
            # and Stop can't free it. Generous enough for a cold model load.
            client_kwargs={"timeout": 180},
            callbacks=[usage.Recorder(provider, cfg.model)],
        )
    raise UnavailableError(f"Unknown provider: {provider}")


# Built models are reused until a setting that shapes them changes.
_models: dict[tuple[str, str], BaseChatModel] = {}
_models_lock = threading.Lock()


def _forget_models() -> None:
    with _models_lock:
        _models.clear()


def forget_models() -> None:
    """Rebuild chat models on next use (a setting such as the temperature changed)."""
    _forget_models()


def get_chat_model(provider: str | None = None, *, purpose: Purpose = "chat") -> BaseChatModel:
    """The chat model for `provider` (or the active one). Raises UnavailableError if not set up."""
    chosen = ensure_available(provider)
    with _models_lock:
        model = _models.get((chosen, purpose))
        if model is None:
            model = _models[(chosen, purpose)] = build_chat_model(chosen, purpose)
        return model
