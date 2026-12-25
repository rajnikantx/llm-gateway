"""Shared HTTP/2 adapter logic for OpenAI-compatible providers (OpenAI, Groq, vLLM/Ollama)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from gateway.providers.base import (
    CanonicalChatRequest,
    CanonicalChatResponse,
    CanonicalEmbeddingRequest,
    CanonicalEmbeddingResponse,
    CanonicalStreamChunk,
    ProviderCallError,
    UsageInfo,
)
from gateway.providers.credentials import CredentialResolver


def classify_upstream_http_error(
    provider: str,
    status_code: int,
    raw_body: str,
) -> ProviderCallError:
    """Map upstream HTTP errors into sanitized ProviderCallError with retryability."""
    safe_message = _extract_safe_error_message(raw_body)

    if status_code in (401, 403):
        # Never leak raw upstream auth details or keys; trip CB & alert ops.
        return ProviderCallError(
            f"Upstream provider '{provider}' rejected gateway credentials.",
            provider=provider,
            status_code=502,
            code="upstream_auth_error",
            retryable=True,
        )
    if status_code == 429:
        return ProviderCallError(
            f"Upstream provider '{provider}' rate limited the request.",
            provider=provider,
            status_code=429,
            code="upstream_rate_limited",
            retryable=True,
        )
    if status_code >= 500:
        return ProviderCallError(
            f"Upstream provider '{provider}' returned server error ({status_code}).",
            provider=provider,
            status_code=502,
            code="upstream_server_error",
            retryable=True,
        )
    # 400 / 404 / 422 client-side validation or context errors -> non-retryable
    return ProviderCallError(
        safe_message or f"Upstream provider '{provider}' rejected the request ({status_code}).",
        provider=provider,
        status_code=status_code,
        code="upstream_bad_request",
        retryable=False,
    )


def _extract_safe_error_message(raw_body: str) -> str | None:
    try:
        parsed = json.loads(raw_body)
    except ValueError:
        return None
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict):
            err_msg = err.get("message")
            if isinstance(err_msg, str):
                return err_msg[:500]
        top_msg = parsed.get("message")
        if isinstance(top_msg, str):
            return top_msg[:500]
    return None


class OpenAICompatibleAdapter:
    """Reusable HTTP/2 adapter for providers speaking the OpenAI REST + SSE schema."""

    provider_name: str = "openai"
    default_models: tuple[str, ...] = ()
    inject_stream_usage: bool = True

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        credentials: CredentialResolver,
    ) -> None:
        self._http = http_client
        self._credentials = credentials

    def supported_models(self) -> list[str]:
        return list(self.default_models)

    def _build_chat_payload(
        self,
        req: CanonicalChatRequest,
        *,
        upstream_model: str,
        stream: bool,
    ) -> dict[str, Any]:
        payload = req.model_dump(exclude_none=True, mode="json")
        payload["model"] = upstream_model
        payload["stream"] = stream
        if stream and self.inject_stream_usage:
            stream_opts = dict(payload.get("stream_options") or {})
            stream_opts["include_usage"] = True
            payload["stream_options"] = stream_opts
        elif not stream:
            payload.pop("stream_options", None)
        return payload

    def _extract_chunk_usage(self, raw_chunk: dict[str, Any]) -> UsageInfo | None:
        usage = raw_chunk.get("usage")
        if isinstance(usage, dict):
            return UsageInfo.model_validate(usage)
        return None

    async def chat_completions(
        self,
        req: CanonicalChatRequest,
        *,
        upstream_model: str,
        org_id: str | None = None,
    ) -> CanonicalChatResponse:
        cred = self._credentials.resolve(self.provider_name, org_id=org_id)
        payload = self._build_chat_payload(req, upstream_model=upstream_model, stream=False)
        headers = {
            "Authorization": f"Bearer {cred.api_key}",
            "Content-Type": "application/json",
        }
        try:
            response = await self._http.post(
                f"{cred.base_url}/chat/completions",
                json=payload,
                headers=headers,
            )
        except httpx.TimeoutException as exc:
            raise ProviderCallError(
                f"Upstream provider '{self.provider_name}' timed out.",
                provider=self.provider_name,
                status_code=504,
                code="upstream_timeout",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderCallError(
                f"Network error contacting provider '{self.provider_name}'.",
                provider=self.provider_name,
                status_code=502,
                code="upstream_connection_error",
                retryable=True,
            ) from exc

        if response.status_code >= 400:
            raise classify_upstream_http_error(
                self.provider_name, response.status_code, response.text
            )

        data = response.json()
        return CanonicalChatResponse.model_validate(data)

    async def chat_completions_stream(
        self,
        req: CanonicalChatRequest,
        *,
        upstream_model: str,
        org_id: str | None = None,
    ) -> AsyncIterator[CanonicalStreamChunk]:
        cred = self._credentials.resolve(self.provider_name, org_id=org_id)
        payload = self._build_chat_payload(req, upstream_model=upstream_model, stream=True)
        headers = {
            "Authorization": f"Bearer {cred.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        try:
            async with self._http.stream(
                "POST",
                f"{cred.base_url}/chat/completions",
                json=payload,
                headers=headers,
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    raise classify_upstream_http_error(
                        self.provider_name, response.status_code, body
                    )

                async for line in response.aiter_lines():
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    data_str = line[len("data:") :].strip()
                    if not data_str or data_str == "[DONE]":
                        break
                    raw_chunk = json.loads(data_str)
                    extra_usage = self._extract_chunk_usage(raw_chunk)
                    if extra_usage is not None and not raw_chunk.get("usage"):
                        raw_chunk["usage"] = extra_usage.model_dump()
                    yield CanonicalStreamChunk.model_validate(raw_chunk)
        except ProviderCallError:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderCallError(
                f"Upstream stream from '{self.provider_name}' timed out.",
                provider=self.provider_name,
                status_code=504,
                code="upstream_timeout",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderCallError(
                f"Upstream stream error from '{self.provider_name}'.",
                provider=self.provider_name,
                status_code=502,
                code="upstream_stream_error",
                retryable=True,
            ) from exc

    async def embeddings(
        self,
        req: CanonicalEmbeddingRequest,
        *,
        upstream_model: str,
        org_id: str | None = None,
    ) -> CanonicalEmbeddingResponse:
        cred = self._credentials.resolve(self.provider_name, org_id=org_id)
        payload = req.model_dump(exclude_none=True, mode="json")
        payload["model"] = upstream_model
        headers = {
            "Authorization": f"Bearer {cred.api_key}",
            "Content-Type": "application/json",
        }
        try:
            response = await self._http.post(
                f"{cred.base_url}/embeddings",
                json=payload,
                headers=headers,
            )
        except httpx.TimeoutException as exc:
            raise ProviderCallError(
                f"Embedding request to '{self.provider_name}' timed out.",
                provider=self.provider_name,
                status_code=504,
                code="upstream_timeout",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderCallError(
                f"Network error contacting '{self.provider_name}' embeddings.",
                provider=self.provider_name,
                status_code=502,
                code="upstream_connection_error",
                retryable=True,
            ) from exc

        if response.status_code >= 400:
            raise classify_upstream_http_error(
                self.provider_name, response.status_code, response.text
            )
        return CanonicalEmbeddingResponse.model_validate(response.json())
