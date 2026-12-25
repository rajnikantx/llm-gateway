"""Anthropic Messages API adapter with full OpenAI <-> Anthropic schema & SSE state machine."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx

from gateway.config import Settings
from gateway.providers.base import (
    CanonicalChatRequest,
    CanonicalChatResponse,
    CanonicalEmbeddingRequest,
    CanonicalEmbeddingResponse,
    CanonicalStreamChunk,
    ChatCompletionChoice,
    ChatCompletionChunkChoice,
    ChatCompletionDelta,
    ChatMessage,
    DeltaToolCall,
    DeltaToolCallFunction,
    ProviderCallError,
    ToolCall,
    ToolCallFunction,
    UsageInfo,
)
from gateway.providers.credentials import CredentialResolver
from gateway.providers.openai_compat import classify_upstream_http_error

_ANTHROPIC_FINISH_MAP: dict[str, str] = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
}
_DEFAULT_ANTHROPIC_MAX_TOKENS = 4096


class AnthropicAdapter:
    """Translates Canonical OpenAI IR <-> Anthropic Messages API (JSON + SSE)."""

    provider_name = "anthropic"
    default_models = (
        "claude-3-7-sonnet-latest",
        "claude-3-5-sonnet-latest",
        "claude-3-5-haiku-latest",
    )

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        credentials: CredentialResolver,
        settings: Settings,
    ) -> None:
        self._http = http_client
        self._credentials = credentials
        self._api_version = settings.anthropic_api_version

    def supported_models(self) -> list[str]:
        return list(self.default_models)

    def _build_payload(
        self,
        req: CanonicalChatRequest,
        *,
        upstream_model: str,
        stream: bool,
    ) -> dict[str, Any]:
        system_parts: list[str] = []
        raw_messages: list[dict[str, Any]] = []

        for msg in req.messages:
            if msg.role in ("system", "developer"):
                text = msg.text_content()
                if text:
                    system_parts.append(text)
                continue

            if msg.role == "tool":
                block = {
                    "type": "tool_result",
                    "tool_use_id": msg.tool_call_id or "tool_call_unknown",
                    "content": msg.text_content(),
                }
                raw_messages.append({"role": "user", "content": [block]})
                continue

            if msg.role == "assistant":
                blocks: list[dict[str, Any]] = []
                text = msg.text_content()
                if text:
                    blocks.append({"type": "text", "text": text})
                if msg.tool_calls:
                    for tc in msg.tool_calls:
                        try:
                            parsed_args = json.loads(tc.function.arguments)
                        except ValueError:
                            parsed_args = {"raw": tc.function.arguments}
                        blocks.append(
                            {
                                "type": "tool_use",
                                "id": tc.id,
                                "name": tc.function.name,
                                "input": parsed_args,
                            }
                        )
                raw_messages.append({"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]})
                continue

            # Standard user message
            raw_messages.append({"role": "user", "content": [{"type": "text", "text": msg.text_content()}]})

        # Anthropic requires strict alternating user/assistant turns; merge adjacent same-role turns.
        merged_messages: list[dict[str, Any]] = []
        for entry in raw_messages:
            if merged_messages and merged_messages[-1]["role"] == entry["role"]:
                merged_messages[-1]["content"].extend(entry["content"])
            else:
                merged_messages.append(entry)

        if req.response_format is not None and req.response_format.type in ("json_object", "json_schema"):
            if req.response_format.type == "json_schema" and req.response_format.json_schema:
                schema_str = json.dumps(req.response_format.json_schema)
                system_parts.append(
                    f"Respond ONLY with valid JSON conforming to this schema: {schema_str}"
                )
            else:
                system_parts.append("Respond ONLY with a valid JSON object.")

        payload: dict[str, Any] = {
            "model": upstream_model,
            "messages": merged_messages,
            "max_tokens": req.effective_max_tokens() or _DEFAULT_ANTHROPIC_MAX_TOKENS,
            "stream": stream,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if req.temperature is not None:
            payload["temperature"] = min(req.temperature, 1.0)
        if req.top_p is not None:
            payload["top_p"] = req.top_p
        if req.stop is not None:
            payload["stop_sequences"] = [req.stop] if isinstance(req.stop, str) else list(req.stop)

        if req.tools:
            payload["tools"] = [
                {
                    "name": t.function.name,
                    "description": t.function.description or "",
                    "input_schema": t.function.parameters or {"type": "object", "properties": {}},
                }
                for t in req.tools
            ]
            if isinstance(req.tool_choice, str):
                if req.tool_choice == "auto":
                    payload["tool_choice"] = {"type": "auto"}
                elif req.tool_choice == "required":
                    payload["tool_choice"] = {"type": "any"}
            elif isinstance(req.tool_choice, dict):
                fn = req.tool_choice.get("function")
                if isinstance(fn, dict) and isinstance(fn.get("name"), str):
                    payload["tool_choice"] = {"type": "tool", "name": fn["name"]}

        return payload

    def _headers(self, api_key: str) -> dict[str, str]:
        return {
            "x-api-key": api_key,
            "anthropic-version": self._api_version,
            "Content-Type": "application/json",
        }

    async def chat_completions(
        self,
        req: CanonicalChatRequest,
        *,
        upstream_model: str,
        org_id: str | None = None,
    ) -> CanonicalChatResponse:
        cred = self._credentials.resolve(self.provider_name, org_id=org_id)
        payload = self._build_payload(req, upstream_model=upstream_model, stream=False)

        try:
            response = await self._http.post(
                f"{cred.base_url}/v1/messages",
                json=payload,
                headers=self._headers(cred.api_key),
            )
        except httpx.TimeoutException as exc:
            raise ProviderCallError(
                "Upstream provider 'anthropic' timed out.",
                provider=self.provider_name,
                status_code=504,
                code="upstream_timeout",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderCallError(
                "Network error contacting provider 'anthropic'.",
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
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []

        for block in data.get("content", []):
            block_type = block.get("type")
            if block_type == "text":
                text_parts.append(str(block.get("text", "")))
            elif block_type == "tool_use":
                tool_calls.append(
                    ToolCall(
                        id=str(block.get("id") or f"call_{uuid.uuid4().hex[:12]}"),
                        function=ToolCallFunction(
                            name=str(block.get("name", "")),
                            arguments=json.dumps(block.get("input", {})),
                        ),
                    )
                )

        usage_raw = data.get("usage") or {}
        prompt_tokens = int(usage_raw.get("input_tokens", 0))
        completion_tokens = int(usage_raw.get("output_tokens", 0))
        stop_reason = data.get("stop_reason")
        finish_reason = _ANTHROPIC_FINISH_MAP.get(str(stop_reason), "stop")

        assistant_msg = ChatMessage(
            role="assistant",
            content="".join(text_parts) if text_parts else (None if tool_calls else ""),
            tool_calls=tool_calls or None,
        )
        return CanonicalChatResponse(
            id=str(data.get("id") or f"chatcmpl-{uuid.uuid4().hex}"),
            model=str(data.get("model") or upstream_model),
            choices=[ChatCompletionChoice(index=0, message=assistant_msg, finish_reason=finish_reason)],
            usage=UsageInfo(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
            ),
        )

    async def chat_completions_stream(
        self,
        req: CanonicalChatRequest,
        *,
        upstream_model: str,
        org_id: str | None = None,
    ) -> AsyncIterator[CanonicalStreamChunk]:
        cred = self._credentials.resolve(self.provider_name, org_id=org_id)
        payload = self._build_payload(req, upstream_model=upstream_model, stream=True)
        headers = self._headers(cred.api_key)
        headers["Accept"] = "text/event-stream"

        chunk_id = f"chatcmpl-{uuid.uuid4().hex}"
        created = int(time.time())
        resolved_model = upstream_model
        input_tokens = 0
        output_tokens = 0
        tool_index_by_block: dict[int, int] = {}
        next_tool_index = 0
        sent_role = False

        try:
            async with self._http.stream(
                "POST",
                f"{cred.base_url}/v1/messages",
                json=payload,
                headers=headers,
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    raise classify_upstream_http_error(
                        self.provider_name, response.status_code, body
                    )

                current_event: str | None = None
                async for line in response.aiter_lines():
                    if not line:
                        current_event = None
                        continue
                    if line.startswith("event:"):
                        current_event = line[len("event:") :].strip()
                        continue
                    if not line.startswith("data:"):
                        continue

                    data_str = line[len("data:") :].strip()
                    if not data_str:
                        continue
                    event_data = json.loads(data_str)
                    event_type = current_event or str(event_data.get("type", ""))

                    if event_type == "message_start":
                        msg_obj = event_data.get("message") or {}
                        chunk_id = str(msg_obj.get("id") or chunk_id)
                        resolved_model = str(msg_obj.get("model") or resolved_model)
                        usage_obj = msg_obj.get("usage") or {}
                        input_tokens = int(usage_obj.get("input_tokens", 0))
                        if not sent_role:
                            sent_role = True
                            yield CanonicalStreamChunk(
                                id=chunk_id,
                                created=created,
                                model=resolved_model,
                                choices=[
                                    ChatCompletionChunkChoice(
                                        index=0,
                                        delta=ChatCompletionDelta(role="assistant"),
                                    )
                                ],
                            )

                    elif event_type == "content_block_start":
                        block_idx = int(event_data.get("index", 0))
                        block = event_data.get("content_block") or {}
                        if block.get("type") == "tool_use":
                            t_idx = next_tool_index
                            next_tool_index += 1
                            tool_index_by_block[block_idx] = t_idx
                            yield CanonicalStreamChunk(
                                id=chunk_id,
                                created=created,
                                model=resolved_model,
                                choices=[
                                    ChatCompletionChunkChoice(
                                        index=0,
                                        delta=ChatCompletionDelta(
                                            tool_calls=[
                                                DeltaToolCall(
                                                    index=t_idx,
                                                    id=str(block.get("id") or f"call_{uuid.uuid4().hex[:12]}"),
                                                    type="function",
                                                    function=DeltaToolCallFunction(
                                                        name=str(block.get("name", "")),
                                                        arguments="",
                                                    ),
                                                )
                                            ]
                                        ),
                                    )
                                ],
                            )

                    elif event_type == "content_block_delta":
                        block_idx = int(event_data.get("index", 0))
                        delta_obj = event_data.get("delta") or {}
                        delta_type = delta_obj.get("type")
                        if delta_type == "text_delta":
                            text = str(delta_obj.get("text", ""))
                            if text:
                                yield CanonicalStreamChunk(
                                    id=chunk_id,
                                    created=created,
                                    model=resolved_model,
                                    choices=[
                                        ChatCompletionChunkChoice(
                                            index=0,
                                            delta=ChatCompletionDelta(content=text),
                                        )
                                    ],
                                )
                        elif delta_type == "input_json_delta":
                            partial_json = str(delta_obj.get("partial_json", ""))
                            t_idx = tool_index_by_block.get(block_idx, 0)
                            yield CanonicalStreamChunk(
                                id=chunk_id,
                                created=created,
                                model=resolved_model,
                                choices=[
                                    ChatCompletionChunkChoice(
                                        index=0,
                                        delta=ChatCompletionDelta(
                                            tool_calls=[
                                                DeltaToolCall(
                                                    index=t_idx,
                                                    function=DeltaToolCallFunction(arguments=partial_json),
                                                )
                                            ]
                                        ),
                                    )
                                ],
                            )

                    elif event_type == "message_delta":
                        delta_obj = event_data.get("delta") or {}
                        usage_obj = event_data.get("usage") or {}
                        if "output_tokens" in usage_obj:
                            output_tokens = int(usage_obj["output_tokens"])
                        stop_reason = delta_obj.get("stop_reason")
                        if stop_reason:
                            yield CanonicalStreamChunk(
                                id=chunk_id,
                                created=created,
                                model=resolved_model,
                                choices=[
                                    ChatCompletionChunkChoice(
                                        index=0,
                                        delta=ChatCompletionDelta(),
                                        finish_reason=_ANTHROPIC_FINISH_MAP.get(str(stop_reason), "stop"),
                                    )
                                ],
                            )

                    elif event_type == "message_stop":
                        yield CanonicalStreamChunk(
                            id=chunk_id,
                            created=created,
                            model=resolved_model,
                            choices=[],
                            usage=UsageInfo(
                                prompt_tokens=input_tokens,
                                completion_tokens=output_tokens,
                                total_tokens=input_tokens + output_tokens,
                            ),
                        )
                        break

                    elif event_type == "error":
                        err_obj = event_data.get("error") or {}
                        err_type = str(err_obj.get("type", ""))
                        retryable = err_type in ("overloaded_error", "rate_limit_error", "api_error")
                        raise ProviderCallError(
                            str(err_obj.get("message") or "Anthropic stream error."),
                            provider=self.provider_name,
                            status_code=503 if retryable else 400,
                            code=err_type or "anthropic_stream_error",
                            retryable=retryable,
                        )
        except ProviderCallError:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderCallError(
                "Upstream stream from 'anthropic' timed out.",
                provider=self.provider_name,
                status_code=504,
                code="upstream_timeout",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderCallError(
                "Upstream stream error from 'anthropic'.",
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
        _ = org_id
        raise ProviderCallError(
            "Provider 'anthropic' does not support /v1/embeddings.",
            provider=self.provider_name,
            status_code=400,
            code="unsupported_operation",
            retryable=False,
        )
