"""Google Gemini adapter translating Canonical OpenAI IR <-> Gemini REST/SSE API."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx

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
    EmbeddingData,
    EmbeddingUsage,
    ProviderCallError,
    ToolCall,
    ToolCallFunction,
    UsageInfo,
)
from gateway.providers.credentials import CredentialResolver
from gateway.providers.openai_compat import classify_upstream_http_error

_GEMINI_FINISH_MAP: dict[str, str] = {
    "STOP": "stop",
    "MAX_TOKENS": "length",
    "SAFETY": "content_filter",
    "RECITATION": "content_filter",
    "BLOCKLIST": "content_filter",
}
_UNSUPPORTED_GEMINI_SCHEMA_KEYS = {"$schema", "additionalProperties", "strict", "title"}


def _sanitize_gemini_schema(schema: Any) -> Any:
    """Recursively remove JSON Schema keys rejected by Gemini responseSchema."""
    if isinstance(schema, dict):
        return {
            k: _sanitize_gemini_schema(v)
            for k, v in schema.items()
            if k not in _UNSUPPORTED_GEMINI_SCHEMA_KEYS
        }
    if isinstance(schema, list):
        return [_sanitize_gemini_schema(item) for item in schema]
    return schema


class GeminiAdapter:
    """Translates Canonical OpenAI IR <-> Google Gemini generateContent / SSE / embed API."""

    provider_name = "gemini"
    default_models = (
        "gemini-2.5-pro",
        "gemini-2.5-flash",
        "gemini-2.0-flash",
        "text-embedding-004",
    )

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        credentials: CredentialResolver,
    ) -> None:
        self._http = http_client
        self._credentials = credentials

    def supported_models(self) -> list[str]:
        return list(self.default_models)

    def _build_payload(self, req: CanonicalChatRequest) -> dict[str, Any]:
        system_parts: list[dict[str, str]] = []
        contents: list[dict[str, Any]] = []
        tool_call_names: dict[str, str] = {}

        for msg in req.messages:
            if msg.role in ("system", "developer"):
                text = msg.text_content()
                if text:
                    system_parts.append({"text": text})
                continue

            if msg.role == "assistant":
                parts: list[dict[str, Any]] = []
                text = msg.text_content()
                if text:
                    parts.append({"text": text})
                if msg.tool_calls:
                    for tc in msg.tool_calls:
                        tool_call_names[tc.id] = tc.function.name
                        try:
                            args_obj = json.loads(tc.function.arguments)
                        except ValueError:
                            args_obj = {"raw": tc.function.arguments}
                        parts.append({"functionCall": {"name": tc.function.name, "args": args_obj}})
                contents.append({"role": "model", "parts": parts or [{"text": ""}]})
                continue

            if msg.role == "tool":
                fn_name = msg.name or tool_call_names.get(msg.tool_call_id or "", "tool")
                raw_text = msg.text_content()
                try:
                    resp_obj: Any = json.loads(raw_text)
                    if not isinstance(resp_obj, dict):
                        resp_obj = {"result": resp_obj}
                except ValueError:
                    resp_obj = {"result": raw_text}
                contents.append(
                    {
                        "role": "user",
                        "parts": [{"functionResponse": {"name": fn_name, "response": resp_obj}}],
                    }
                )
                continue

            contents.append({"role": "user", "parts": [{"text": msg.text_content()}]})

        gen_config: dict[str, Any] = {}
        if req.temperature is not None:
            gen_config["temperature"] = req.temperature
        if req.top_p is not None:
            gen_config["topP"] = req.top_p
        max_toks = req.effective_max_tokens()
        if max_toks is not None:
            gen_config["maxOutputTokens"] = max_toks
        if req.stop is not None:
            gen_config["stopSequences"] = [req.stop] if isinstance(req.stop, str) else list(req.stop)

        if req.response_format is not None and req.response_format.type in ("json_object", "json_schema"):
            gen_config["responseMimeType"] = "application/json"
            if req.response_format.type == "json_schema" and req.response_format.json_schema:
                inner = req.response_format.json_schema.get("schema", req.response_format.json_schema)
                gen_config["responseSchema"] = _sanitize_gemini_schema(inner)

        payload: dict[str, Any] = {"contents": contents}
        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}
        if gen_config:
            payload["generationConfig"] = gen_config
        if req.tools:
            payload["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": t.function.name,
                            "description": t.function.description or "",
                            "parameters": _sanitize_gemini_schema(
                                t.function.parameters or {"type": "object", "properties": {}}
                            ),
                        }
                        for t in req.tools
                    ]
                }
            ]
        return payload

    def _parse_usage(self, data: dict[str, Any]) -> UsageInfo | None:
        meta = data.get("usageMetadata")
        if not isinstance(meta, dict):
            return None
        prompt_t = int(meta.get("promptTokenCount", 0))
        comp_t = int(meta.get("candidatesTokenCount", 0))
        total_t = int(meta.get("totalTokenCount", prompt_t + comp_t))
        return UsageInfo(prompt_tokens=prompt_t, completion_tokens=comp_t, total_tokens=total_t)

    async def chat_completions(
        self,
        req: CanonicalChatRequest,
        *,
        upstream_model: str,
        org_id: str | None = None,
    ) -> CanonicalChatResponse:
        cred = self._credentials.resolve(self.provider_name, org_id=org_id)
        payload = self._build_payload(req)
        url = f"{cred.base_url}/v1beta/models/{upstream_model}:generateContent"
        headers = {"x-goog-api-key": cred.api_key, "Content-Type": "application/json"}

        try:
            response = await self._http.post(url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise ProviderCallError(
                "Upstream provider 'gemini' timed out.",
                provider=self.provider_name,
                status_code=504,
                code="upstream_timeout",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderCallError(
                "Network error contacting provider 'gemini'.",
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
        candidates = data.get("candidates") or []
        first = candidates[0] if candidates else {}
        parts = (first.get("content") or {}).get("parts") or []

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for part in parts:
            if "text" in part and isinstance(part["text"], str):
                text_parts.append(part["text"])
            elif "functionCall" in part and isinstance(part["functionCall"], dict):
                fc = part["functionCall"]
                tool_calls.append(
                    ToolCall(
                        id=f"call_{uuid.uuid4().hex[:12]}",
                        function=ToolCallFunction(
                            name=str(fc.get("name", "")),
                            arguments=json.dumps(fc.get("args", {})),
                        ),
                    )
                )

        raw_finish = str(first.get("finishReason", "STOP"))
        finish_reason = "tool_calls" if tool_calls else _GEMINI_FINISH_MAP.get(raw_finish, "stop")

        assistant_msg = ChatMessage(
            role="assistant",
            content="".join(text_parts) if text_parts else (None if tool_calls else ""),
            tool_calls=tool_calls or None,
        )
        return CanonicalChatResponse(
            model=upstream_model,
            choices=[ChatCompletionChoice(index=0, message=assistant_msg, finish_reason=finish_reason)],
            usage=self._parse_usage(data) or UsageInfo(),
        )

    async def chat_completions_stream(
        self,
        req: CanonicalChatRequest,
        *,
        upstream_model: str,
        org_id: str | None = None,
    ) -> AsyncIterator[CanonicalStreamChunk]:
        cred = self._credentials.resolve(self.provider_name, org_id=org_id)
        payload = self._build_payload(req)
        url = f"{cred.base_url}/v1beta/models/{upstream_model}:streamGenerateContent?alt=sse"
        headers = {
            "x-goog-api-key": cred.api_key,
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }

        chunk_id = f"chatcmpl-{uuid.uuid4().hex}"
        created = int(time.time())
        sent_role = False
        tool_index = 0
        last_usage: UsageInfo | None = None

        try:
            async with self._http.stream("POST", url, json=payload, headers=headers) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    raise classify_upstream_http_error(
                        self.provider_name, response.status_code, body
                    )

                async for line in response.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[len("data:") :].strip()
                    if not data_str or data_str == "[DONE]":
                        break

                    event_data = json.loads(data_str)
                    parsed_usage = self._parse_usage(event_data)
                    if parsed_usage is not None:
                        last_usage = parsed_usage

                    candidates = event_data.get("candidates") or []
                    if not candidates:
                        continue
                    first = candidates[0]
                    parts = (first.get("content") or {}).get("parts") or []

                    text_buf: list[str] = []
                    delta_tools: list[DeltaToolCall] = []
                    for part in parts:
                        if isinstance(part.get("text"), str):
                            text_buf.append(part["text"])
                        elif isinstance(part.get("functionCall"), dict):
                            fc = part["functionCall"]
                            delta_tools.append(
                                DeltaToolCall(
                                    index=tool_index,
                                    id=f"call_{uuid.uuid4().hex[:12]}",
                                    type="function",
                                    function=DeltaToolCallFunction(
                                        name=str(fc.get("name", "")),
                                        arguments=json.dumps(fc.get("args", {})),
                                    ),
                                )
                            )
                            tool_index += 1

                    raw_finish = first.get("finishReason")
                    finish_reason: str | None = None
                    if raw_finish:
                        finish_reason = (
                            "tool_calls"
                            if delta_tools
                            else _GEMINI_FINISH_MAP.get(str(raw_finish), "stop")
                        )

                    role_val: Any = None
                    if not sent_role:
                        sent_role = True
                        role_val = "assistant"

                    yield CanonicalStreamChunk(
                        id=chunk_id,
                        created=created,
                        model=upstream_model,
                        choices=[
                            ChatCompletionChunkChoice(
                                index=0,
                                delta=ChatCompletionDelta(
                                    role=role_val,
                                    content="".join(text_buf) or None,
                                    tool_calls=delta_tools or None,
                                ),
                                finish_reason=finish_reason,
                            )
                        ],
                    )

                if last_usage is not None:
                    yield CanonicalStreamChunk(
                        id=chunk_id,
                        created=created,
                        model=upstream_model,
                        choices=[],
                        usage=last_usage,
                    )
        except ProviderCallError:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderCallError(
                "Upstream stream from 'gemini' timed out.",
                provider=self.provider_name,
                status_code=504,
                code="upstream_timeout",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderCallError(
                "Upstream stream error from 'gemini'.",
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
        inputs = req.input_list()
        url = f"{cred.base_url}/v1beta/models/{upstream_model}:batchEmbedContents"
        headers = {"x-goog-api-key": cred.api_key, "Content-Type": "application/json"}
        payload = {
            "requests": [
                {
                    "model": f"models/{upstream_model}",
                    "content": {"parts": [{"text": text}]},
                    **(
                        {"outputDimensionality": req.dimensions}
                        if req.dimensions is not None
                        else {}
                    ),
                }
                for text in inputs
            ]
        }

        try:
            response = await self._http.post(url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise ProviderCallError(
                "Embedding request to 'gemini' timed out.",
                provider=self.provider_name,
                status_code=504,
                code="upstream_timeout",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderCallError(
                "Network error contacting 'gemini' embeddings.",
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
        raw_embeddings = data.get("embeddings") or []
        items = [
            EmbeddingData(index=idx, embedding=list(item.get("values") or []))
            for idx, item in enumerate(raw_embeddings)
        ]
        return CanonicalEmbeddingResponse(
            data=items,
            model=upstream_model,
            usage=EmbeddingUsage(prompt_tokens=0, total_tokens=0),
        )
