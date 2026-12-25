"""Groq HTTP/2 provider adapter with x_groq usage normalization."""

from __future__ import annotations

from typing import Any

from gateway.providers.base import (
    CanonicalEmbeddingRequest,
    CanonicalEmbeddingResponse,
    ProviderCallError,
    UsageInfo,
)
from gateway.providers.openai_compat import OpenAICompatibleAdapter


class GroqAdapter(OpenAICompatibleAdapter):
    """Groq OpenAI-compatible adapter with SSE x_groq.usage normalization."""

    provider_name = "groq"
    default_models = (
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
        "mixtral-8x7b-32768",
    )
    inject_stream_usage = True

    def _extract_chunk_usage(self, raw_chunk: dict[str, Any]) -> UsageInfo | None:
        direct = super()._extract_chunk_usage(raw_chunk)
        if direct is not None:
            return direct
        x_groq = raw_chunk.get("x_groq")
        if isinstance(x_groq, dict) and isinstance(x_groq.get("usage"), dict):
            return UsageInfo.model_validate(x_groq["usage"])
        return None

    async def embeddings(
        self,
        req: CanonicalEmbeddingRequest,
        *,
        upstream_model: str,
        org_id: str | None = None,
    ) -> CanonicalEmbeddingResponse:
        _ = org_id
        raise ProviderCallError(
            "Provider 'groq' does not support /v1/embeddings.",
            provider=self.provider_name,
            status_code=400,
            code="unsupported_operation",
            retryable=False,
        )
