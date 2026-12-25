"""Native OpenAI HTTP/2 provider adapter."""

from __future__ import annotations

from gateway.providers.openai_compat import OpenAICompatibleAdapter


class OpenAIAdapter(OpenAICompatibleAdapter):
    """OpenAI REST + SSE adapter (native OpenAI schema pass-through)."""

    provider_name = "openai"
    default_models = (
        "gpt-4o",
        "gpt-4o-mini",
        "gpt-4.1",
        "gpt-4.1-mini",
        "o3-mini",
        "text-embedding-3-small",
        "text-embedding-3-large",
    )
    inject_stream_usage = True
