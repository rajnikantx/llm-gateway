"""Server-side upstream provider credential resolution (BYOK-ready seam)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from gateway.config import Settings
from gateway.providers.base import ProviderCallError


@dataclass(frozen=True)
class ProviderCredential:
    """Resolved upstream endpoint credentials (never exposed to clients)."""

    api_key: str
    base_url: str


class CredentialResolver(Protocol):
    """Protocol for resolving provider credentials (env vars now; optional BYOK later)."""

    def resolve(self, provider: str, *, org_id: str | None = None) -> ProviderCredential: ...

    def is_configured(self, provider: str, *, org_id: str | None = None) -> bool: ...


class EnvCredentialResolver:
    """Resolves upstream provider API keys and base URLs from Settings."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def resolve(self, provider: str, *, org_id: str | None = None) -> ProviderCredential:
        _ = org_id  # Reserved for future per-org BYOK lookup
        s = self._settings
        mapping: dict[str, tuple[str | None, str]] = {
            "openai": (s.openai_api_key, s.openai_base_url),
            "anthropic": (s.anthropic_api_key, s.anthropic_base_url),
            "gemini": (s.gemini_api_key, s.gemini_base_url),
            "groq": (s.groq_api_key, s.groq_base_url),
            "local": (s.local_llm_api_key, s.local_llm_base_url),
        }
        if provider not in mapping:
            raise ProviderCallError(
                f"Unknown upstream provider '{provider}'.",
                provider=provider,
                status_code=400,
                code="unknown_provider",
                retryable=False,
            )

        api_key, base_url = mapping[provider]
        if not api_key:
            raise ProviderCallError(
                f"Provider '{provider}' is not configured on the gateway.",
                provider=provider,
                status_code=503,
                code="provider_not_configured",
                retryable=True,
            )
        return ProviderCredential(api_key=api_key, base_url=base_url.rstrip("/"))

    def is_configured(self, provider: str, *, org_id: str | None = None) -> bool:
        try:
            self.resolve(provider, org_id=org_id)
            return True
        except ProviderCallError:
            return False
