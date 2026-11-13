"""Application settings, loaded from environment variables (and .env) and validated at startup."""

from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent

LLMProvider = Literal["groq", "ollama"]
RetrievalMode = Literal["hybrid", "dense", "keyword"]

# Values copied from .env.example that mean "not filled in yet".
_PLACEHOLDER_KEYS = {"", "your_groq_api_key_here", "changeme"}
MIN_PASSWORD_LENGTH = 12


def check_base_url(url: str) -> str:
    """A model endpoint's address: http(s), a host, and no credentials (it is shown in the UI)."""
    url = url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("The address must start with http:// or https:// and name a host")
    if parsed.username or parsed.password:
        raise ValueError("The address must not contain a username or password")
    if parsed.query or parsed.fragment:
        raise ValueError("The address must not contain a query or fragment")
    if not url.isprintable() or any(c.isspace() for c in url):
        raise ValueError("The address must not contain spaces")
    try:
        parsed.port  # noqa: B018 - raises on a port that isn't a number in range
    except ValueError:
        raise ValueError("The port in the address isn't valid") from None
    return url.rstrip("/")


MIN_SECRET_KEY_LENGTH = 32


class Settings(BaseSettings):
    """Validated settings. Secrets are SecretStr so they never appear in logs or reprs."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Language model
    llm_provider: LLMProvider = "groq"
    groq_api_key: SecretStr | None = None
    llm_model: str = "openai/gpt-oss-120b"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1:8b"
    llm_temperature: float = Field(default=0.2, ge=0.0, le=1.0)
    llm_max_tokens: int = Field(default=1024, ge=64, le=8192)

    # Embeddings
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    # Where the embedding and reranking models run: "auto" uses an NVIDIA GPU when PyTorch was
    # installed with CUDA and one is present, otherwise the CPU.
    device: Literal["auto", "cuda", "cpu"] = "auto"

    # Server
    environment: str = "development"
    # Password for every page and API call (HTTP Basic; any user name). Required in production,
    # because there are no accounts: without it anyone who finds the URL could read everything.
    app_password: SecretStr | None = None
    # Accounts and sign-in, for several people sharing this server. Off: one person uses the app
    # (on their own computer, or everyone who knows APP_PASSWORD) and is its admin, with no sign-in.
    team_mode: bool = False
    # Encrypts API keys saved from Settings. Without it a key file is created in DATA_DIR.
    secret_key: SecretStr | None = None
    # In production, model addresses typed in Settings may not point at the server's own network
    # (SSRF), except these host names (comma separated), e.g. an Ollama on the same machine.
    allowed_model_hosts: str = ""
    allowed_origins: str = "http://localhost:8000,http://127.0.0.1:8000"
    # Host headers the app answers to. Blocks DNS-rebinding attacks from other websites.
    allowed_hosts: str = "localhost,127.0.0.1,[::1]"
    rate_limit_per_minute: int = Field(default=30, ge=1, le=1000)

    # Ingestion and retrieval
    max_upload_size_mb: int = Field(default=20, ge=1, le=100)
    max_chunks_per_document: int = Field(default=3000, ge=1)
    # Read scanned PDF pages with OCR when the optional package is installed (requirements-ocr.txt).
    ocr_enabled: bool = True
    max_ocr_pages: int = Field(default=50, ge=1, le=500)
    chunk_size: int = Field(default=1000, ge=200, le=4000)
    chunk_overlap: int = Field(default=150, ge=0, le=1000)
    retrieval_k: int = Field(default=4, ge=1, le=12)
    # hybrid = semantic + keyword (BM25) merged with reciprocal rank fusion
    retrieval_mode: RetrievalMode = "hybrid"
    # Split multi-part questions into up to 3 searches (one short extra model call when needed).
    query_planning: bool = True
    # When an answer refuses or names a missing part, search once more (differently ranked)
    # and answer again if that finds new passages.
    research: bool = True
    # Re-order the candidates with a cross-encoder (downloaded once, about 1.1 GB). The smaller
    # cross-encoder/ms-marco-MiniLM-L6-v2 (about 90 MB) is faster but ranked worse in eval/.
    rerank: bool = True
    rerank_model: str = "BAAI/bge-reranker-base"
    history_turns: int = Field(default=5, ge=0, le=20)
    # Write a summary and three suggested questions for each new document (one model call each).
    auto_summaries: bool = True
    # Each person may choose which set-up model answers them. Off: everyone uses the default (an
    # admin who keeps answers on a local model for confidentiality turns this off).
    people_choose_models: bool = True

    # Storage. DATA_DIR lets you keep data outside a synced folder such as OneDrive.
    data_dir: Path = BASE_DIR / "data"
    static_dir: Path = BASE_DIR / "static"

    @field_validator("environment")
    @classmethod
    def _validate_environment(cls, v: str) -> str:
        v = v.lower()
        if v not in ("development", "production"):
            raise ValueError("environment must be 'development' or 'production'")
        return v

    @field_validator("groq_api_key", mode="before")
    @classmethod
    def _drop_placeholder_key(cls, v):
        if v is None:
            return None
        raw = v.get_secret_value() if isinstance(v, SecretStr) else str(v)
        return None if raw.strip() in _PLACEHOLDER_KEYS else raw.strip()

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _removed_provider(cls, v):
        # The OpenAI-compatible provider was removed; an old .env that chose it gets Groq.
        return "groq" if str(v).strip().lower() == "openai" else v

    @field_validator("ollama_base_url")
    @classmethod
    def _validate_base_url(cls, v: str) -> str:
        return check_base_url(v)

    @field_validator("secret_key", mode="before")
    @classmethod
    def _drop_placeholder_secret(cls, v):
        if v is None:
            return None
        raw = v.get_secret_value() if isinstance(v, SecretStr) else str(v)
        return None if raw.strip() in _PLACEHOLDER_KEYS else raw.strip()

    @field_validator("secret_key")
    @classmethod
    def _long_secret_key(cls, v: SecretStr | None) -> SecretStr | None:
        if v is not None and len(v.get_secret_value()) < MIN_SECRET_KEY_LENGTH:
            raise ValueError(f"SECRET_KEY must be at least {MIN_SECRET_KEY_LENGTH} characters")
        return v

    @field_validator("app_password", mode="before")
    @classmethod
    def _drop_placeholder_password(cls, v):
        if v is None:
            return None
        raw = v.get_secret_value() if isinstance(v, SecretStr) else str(v)
        return None if raw.strip() in _PLACEHOLDER_KEYS else raw

    @model_validator(mode="after")
    def _deployments_need_a_password(self) -> "Settings":
        # Fail closed: a production deployment with no password would be open to the internet.
        if self.environment == "production":
            if self.app_password is None:
                raise ValueError("APP_PASSWORD must be set when ENVIRONMENT=production")
            if len(self.app_password.get_secret_value()) < MIN_PASSWORD_LENGTH:
                raise ValueError(f"APP_PASSWORD must be at least {MIN_PASSWORD_LENGTH} characters")
        return self

    @property
    def groq_configured(self) -> bool:
        return self.groq_api_key is not None and bool(self.groq_api_key.get_secret_value())

    @property
    def model_hosts_allowed(self) -> frozenset[str]:
        return frozenset(h.strip().lower() for h in self.allowed_model_hosts.split(",") if h.strip())

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def trusted_hosts(self) -> list[str]:
        return [h.strip() for h in self.allowed_hosts.split(",") if h.strip()]

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024

    @property
    def upload_dir(self) -> Path:
        d = self.data_dir / "uploads"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def chroma_dir(self) -> Path:
        d = self.data_dir / "chroma_db"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def db_path(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        # Named after the app's earlier name (Sentinel): renaming it would orphan existing databases.
        return self.data_dir / "sentinel.db"


settings = Settings()


def require_data_dir(expected: Path) -> None:
    """For scripts that point the app at a data folder of their own (the evaluations, the demo):
    stop unless the app really uses it. DATA_DIR only counts when it is set before the app is
    first imported; set later, the script would write its test people, documents and tasks
    into the real data folder, and the evaluations delete drafts as they go."""
    if settings.data_dir.resolve() != Path(expected).resolve():
        raise SystemExit(
            f"Stopping: the app is using {settings.data_dir}, not {expected}. "
            "It was imported before DATA_DIR was set; nothing was written."
        )
