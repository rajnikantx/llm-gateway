"""Local vLLM / Ollama OpenAI-compatible provider adapter."""

from __future__ import annotations

from gateway.providers.openai_compat import OpenAICompatibleAdapter


class LocalAdapter(OpenAICompatibleAdapter):
    """Adapter for self-hosted vLLM or Ollama OpenAI-compatible servers."""

    provider_name = "local"
    default_models = (
        "llama3.2",
        "qwen2.5:7b",
        "nomic-embed-text",
    )
    inject_stream_usage = False
