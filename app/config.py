"""Application configuration — all settings from environment variables, validated."""
from pathlib import Path
from typing import List
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Validated app settings. Fails fast at startup if anything is missing."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Required
    groq_api_key: str = Field(..., min_length=10, description="Groq API key")

    # Environment
    environment: str = Field(default="development")
    allowed_origins: str = Field(default="http://localhost:8000,http://127.0.0.1:8000")

    # Models
    llm_model: str = Field(default="llama-3.3-70b-versatile")
    embedding_model: str = Field(default="BAAI/bge-small-en-v1.5")

    # Limits
    max_upload_size_mb: int = Field(default=20, ge=1, le=100)
    rate_limit_per_minute: int = Field(default=30, ge=1, le=1000)

    # Paths
    base_dir: Path = Field(default_factory=lambda: Path(__file__).resolve().parent.parent)

    @property
    def upload_dir(self) -> Path:
        d = self.base_dir / "data" / "uploads"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def chroma_dir(self) -> Path:
        d = self.base_dir / "data" / "chroma_db"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def static_dir(self) -> Path:
        return self.base_dir / "static"

    @property
    def is_production(self) -> bool:
        return self.environment.lower() == "production"

    @property
    def cors_origins(self) -> List[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024

    @field_validator("environment")
    @classmethod
    def validate_environment(cls, v: str) -> str:
        v = v.lower()
        if v not in ("development", "production"):
            raise ValueError("environment must be 'development' or 'production'")
        return v


# Singleton — fails at import time if .env is missing required values
settings = Settings()
