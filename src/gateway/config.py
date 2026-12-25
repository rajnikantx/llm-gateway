"""Typed application configuration with deployment profile support."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def normalize_async_database_url(url: str) -> str:
    """Normalize Render/Supabase postgres:// URLs into asyncpg-compatible SQLAlchemy URLs."""
    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://") :]

    if url.startswith("postgresql+asyncpg://"):
        parts = urlsplit(url)
        query_items = parse_qsl(parts.query, keep_blank_values=True)
        normalized_query: list[tuple[str, str]] = []
        has_ssl = False
        for key, val in query_items:
            lowered = key.lower()
            if lowered == "sslmode":
                # asyncpg expects `ssl=` instead of psycopg2's `sslmode=`
                has_ssl = True
                if val.lower() != "disable":
                    normalized_query.append(("ssl", "require"))
            elif lowered == "channel_binding":
                # asyncpg does not support libpq's channel_binding query param
                continue
            else:
                if lowered == "ssl":
                    has_ssl = True
                normalized_query.append((key, val))

        host = (parts.hostname or "").lower()
        if not has_ssl and (
            host.endswith("supabase.co")
            or host.endswith("supabase.com")
            or host.endswith("neon.tech")
        ):
            normalized_query.append(("ssl", "require"))

        url = urlunsplit(
            (parts.scheme, parts.netloc, parts.path, urlencode(normalized_query), parts.fragment)
        )
    return url


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and optional .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Core runtime
    app_name: str = "llm-gateway"
    app_env: Literal["development", "staging", "production", "test"] = "development"
    deploy_profile: Literal["lite", "full"] = "lite"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["json", "console"] = "json"
    host: str = "0.0.0.0"
    port: int = 8000
    cors_allow_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:3000",
        ]
    )
    cors_allow_origin_regex: str | None = None

    # Data stores
    database_url: str = "postgresql+asyncpg://gateway:gateway@localhost:5432/llm_gateway"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    redis_url: str = "redis://localhost:6379/0"
    redis_failure_mode: Literal["fail_open", "fail_closed"] = "fail_open"

    # Security secrets
    auth_enabled: bool = True
    gateway_key_pepper: str = "dev-only-change-me-pepper-32-bytes-min"
    vault_encryption_key: str = "dev-only-change-me-32-byte-url-safe-key"
    jwt_secret_key: str = "dev-only-change-me-jwt-secret-32-bytes-min"
    jwt_expiry_hours: int = 24
    google_client_id: str | None = None
    api_key_cache_ttl_seconds: int = 300

    # Upstream provider credentials (resolved server-side only)
    openai_api_key: str | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    anthropic_api_key: str | None = None
    anthropic_base_url: str = "https://api.anthropic.com"
    anthropic_api_version: str = "2023-06-01"
    gemini_api_key: str | None = None
    gemini_base_url: str = "https://generativelanguage.googleapis.com"
    groq_api_key: str | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    local_llm_base_url: str = "http://localhost:11434/v1"
    local_llm_api_key: str = "local"

    # HTTP timeouts & bounds
    upstream_connect_timeout_seconds: float = 5.0
    upstream_read_timeout_seconds: float = 60.0
    max_request_body_bytes: int = 10 * 1024 * 1024  # 10 MB

    # Feature flags (auto-tuned by deploy_profile unless explicitly overridden)
    enable_onnx_injection: bool | None = None
    enable_presidio_pii: bool | None = None
    enable_local_embedder: bool | None = None
    ml_workers: int = 2
    ml_call_timeout_ms: int = 150

    @field_validator("cors_allow_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("["):
                import json

                return json.loads(stripped)
            return [origin.strip() for origin in stripped.split(",") if origin.strip()]
        return value

    @field_validator("database_url", mode="after")
    @classmethod
    def _normalize_db_url(cls, value: str) -> str:
        return normalize_async_database_url(value)

    @model_validator(mode="after")
    def _apply_profile_defaults(self) -> Settings:
        is_full = self.deploy_profile == "full"
        if self.enable_onnx_injection is None:
            self.enable_onnx_injection = is_full
        if self.enable_presidio_pii is None:
            self.enable_presidio_pii = is_full
        if self.enable_local_embedder is None:
            self.enable_local_embedder = is_full
        if not is_full:
            self.ml_workers = 0
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()
