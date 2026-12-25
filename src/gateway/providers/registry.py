"""Provider registry resolving model identifiers to concrete provider adapters."""

from __future__ import annotations

import httpx

from gateway.api.errors import BadRequestError
from gateway.config import Settings
from gateway.providers.anthropic_adapter import AnthropicAdapter
from gateway.providers.base import BaseProviderAdapter, ModelInfo, ModelListResponse
from gateway.providers.credentials import CredentialResolver, EnvCredentialResolver
from gateway.providers.gemini_adapter import GeminiAdapter
from gateway.providers.groq_adapter import GroqAdapter
from gateway.providers.local_adapter import LocalAdapter
from gateway.providers.openai_adapter import OpenAIAdapter

_MODEL_PREFIX_RULES: tuple[tuple[str, str], ...] = (
    ("gpt-", "openai"),
    ("o1", "openai"),
    ("o3", "openai"),
    ("o4", "openai"),
    ("text-embedding-3", "openai"),
    ("text-embedding-ada", "openai"),
    ("claude-", "anthropic"),
    ("gemini-", "gemini"),
    ("text-embedding-004", "gemini"),
    ("llama-3", "groq"),
    ("mixtral-", "groq"),
    ("gemma2-", "groq"),
    ("qwen", "local"),
    ("nomic-", "local"),
)


class ProviderRegistry:
    """Holds all configured provider adapters and resolves canonical model names."""

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        settings: Settings,
        credentials: CredentialResolver | None = None,
    ) -> None:
        resolver = credentials or EnvCredentialResolver(settings)
        self._credentials = resolver
        self._adapters: dict[str, BaseProviderAdapter] = {
            "openai": OpenAIAdapter(http_client, resolver),
            "anthropic": AnthropicAdapter(http_client, resolver, settings),
            "gemini": GeminiAdapter(http_client, resolver),
            "groq": GroqAdapter(http_client, resolver),
            "local": LocalAdapter(http_client, resolver),
        }

    def is_provider_configured(self, provider: str, *, org_id: str | None = None) -> bool:
        return self._credentials.is_configured(provider, org_id=org_id)

    async def preload_org_credentials(self, org_id: str) -> None:
        await self._credentials.preload_org(org_id)

    def get_adapter(self, provider: str) -> BaseProviderAdapter:
        adapter = self._adapters.get(provider)
        if adapter is None:
            raise BadRequestError(
                f"Unsupported provider '{provider}'.",
                code="unsupported_provider",
                param="model",
            )
        return adapter

    def resolve_model(self, requested_model: str) -> tuple[BaseProviderAdapter, str]:
        """Resolve 'provider/model' or bare model name to (adapter, upstream_model)."""
        cleaned = requested_model.strip()
        if not cleaned:
            raise BadRequestError("Model must not be empty.", code="invalid_model", param="model")

        if "/" in cleaned:
            provider, upstream_model = cleaned.split("/", 1)
            if not upstream_model:
                raise BadRequestError(
                    f"Invalid model identifier '{requested_model}'.",
                    code="invalid_model",
                    param="model",
                )
            return self.get_adapter(provider.lower()), upstream_model

        lowered = cleaned.lower()
        for prefix, provider in _MODEL_PREFIX_RULES:
            if lowered.startswith(prefix):
                return self.get_adapter(provider), cleaned

        raise BadRequestError(
            f"Unable to resolve provider for model '{requested_model}'. "
            "Use 'provider/model' (e.g. 'local/llama3.2') or a recognized model name.",
            code="unknown_model",
            param="model",
        )

    def list_models(self, allowed_models: set[str] | None = None) -> ModelListResponse:
        """Build an OpenAI-compatible model catalog across all registered adapters."""
        items: list[ModelInfo] = []
        for provider_name, adapter in self._adapters.items():
            for model_name in adapter.supported_models():
                qualified = f"{provider_name}/{model_name}"
                if allowed_models is not None and (
                    model_name not in allowed_models and qualified not in allowed_models
                ):
                    continue
                items.append(ModelInfo(id=qualified, owned_by=provider_name))
        return ModelListResponse(data=items)
