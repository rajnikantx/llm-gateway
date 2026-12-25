"""Phase 1 tests: 5 provider adapters, schema translation, SSE streaming, and /v1 endpoints."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient

from gateway.config import Settings
from gateway.core.sse import StreamMetadata, replay_response_as_sse, stream_sse_chunks
from gateway.main import create_app
from gateway.providers.base import (
    CanonicalChatResponse,
    CanonicalStreamChunk,
    ChatCompletionChoice,
    ChatCompletionChunkChoice,
    ChatCompletionDelta,
    ChatMessage,
    UsageInfo,
)


@pytest.fixture
def provider_settings() -> Settings:
    return Settings(
        app_env="test",
        deploy_profile="lite",
        log_level="WARNING",
        auth_enabled=False,
        database_url="",
        redis_url="",
        openai_api_key="sk-test-openai-secret",
        anthropic_api_key="sk-ant-test-secret",
        gemini_api_key="AIza-test-gemini-secret",
        groq_api_key="gsk-test-groq-secret",
        local_llm_base_url="http://localhost:11434/v1",
        local_llm_api_key="local-secret",
    )


def _parse_sse_events(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in raw_text.splitlines():
        if line.startswith("data:"):
            data_part = line[len("data:") :].strip()
            if data_part and data_part != "[DONE]":
                events.append(json.loads(data_part))
    return events


@respx.mock
async def test_openai_json_tools_and_structured_output(provider_settings: Settings) -> None:
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-openai-1",
                "object": "chat.completion",
                "created": 1700000000,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_weather_1",
                                    "type": "function",
                                    "function": {
                                        "name": "get_weather",
                                        "arguments": '{"city":"Delhi"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 18, "completion_tokens": 12, "total_tokens": 30},
            },
        )
    )

    app = create_app(provider_settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac,
    ):
        resp = await ac.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "Weather in Delhi?"}],
                "tools": [
                    {
                        "type": "function",
                        "function": {
                            "name": "get_weather",
                            "description": "Get city weather",
                            "parameters": {
                                "type": "object",
                                "properties": {"city": {"type": "string"}},
                            },
                        },
                    }
                ],
                "response_format": {"type": "json_object"},
            },
        )

    assert route.called
    assert resp.status_code == 200
    assert resp.headers["X-Gateway-Provider"] == "openai"
    assert resp.headers["X-Gateway-Model"] == "gpt-4o-mini"
    assert resp.headers["X-Gateway-Cache-Status"] == "MISS"
    assert "X-Gateway-Latency-Ms" in resp.headers
    body = resp.json()
    assert body["choices"][0]["finish_reason"] == "tool_calls"
    assert body["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "get_weather"
    assert body["usage"]["total_tokens"] == 30


@respx.mock
async def test_openai_sse_streaming(provider_settings: Settings) -> None:
    sse_body = (
        'data: {"id":"cmpl-1","object":"chat.completion.chunk","created":1,"model":"gpt-4o-mini",'
        '"choices":[{"index":0,"delta":{"role":"assistant","content":"Hello "}}]}\n\n'
        'data: {"id":"cmpl-1","object":"chat.completion.chunk","created":1,"model":"gpt-4o-mini",'
        '"choices":[{"index":0,"delta":{"content":"world!"},"finish_reason":"stop"}]}\n\n'
        'data: {"id":"cmpl-1","object":"chat.completion.chunk","created":1,"model":"gpt-4o-mini",'
        '"choices":[],"usage":{"prompt_tokens":5,"completion_tokens":2,"total_tokens":7}}\n\n'
        "data: [DONE]\n\n"
    )
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            content=sse_body.encode(),
            headers={"content-type": "text/event-stream"},
        )
    )

    app = create_app(provider_settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac,
    ):
        resp = await ac.post(
            "/v1/chat/completions",
            json={
                "model": "openai/gpt-4o-mini",
                "messages": [{"role": "user", "content": "Hi"}],
                "stream": True,
            },
        )

    assert resp.status_code == 200
    assert resp.headers["X-Gateway-Provider"] == "openai"
    assert resp.headers["X-Accel-Buffering"] == "no"
    assert "data: [DONE]" in resp.text
    events = _parse_sse_events(resp.text)
    combined = "".join(
        c["delta"].get("content", "")
        for ev in events
        for c in ev.get("choices", [])
        if c.get("delta")
    )
    assert combined == "Hello world!"
    assert events[-1]["x_gateway"]["provider"] == "openai"
    assert events[-1]["usage"]["total_tokens"] == 7


@respx.mock
async def test_anthropic_json_schema_translation_and_tools(provider_settings: Settings) -> None:
    captured_payload: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_payload.update(json.loads(request.content.decode()))
        assert request.headers["x-api-key"] == "sk-ant-test-secret"
        assert request.headers["anthropic-version"] == "2023-06-01"
        return httpx.Response(
            200,
            json={
                "id": "msg_ant_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-3-5-sonnet-latest",
                "content": [
                    {"type": "text", "text": "Checking weather."},
                    {
                        "type": "tool_use",
                        "id": "toolu_01",
                        "name": "get_weather",
                        "input": {"city": "Mumbai"},
                    },
                ],
                "stop_reason": "tool_use",
                "usage": {"input_tokens": 22, "output_tokens": 14},
            },
        )

    respx.post("https://api.anthropic.com/v1/messages").mock(side_effect=_handler)

    app = create_app(provider_settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac,
    ):
        resp = await ac.post(
            "/v1/chat/completions",
            json={
                "model": "claude-3-5-sonnet-latest",
                "messages": [
                    {"role": "system", "content": "Be concise."},
                    {"role": "user", "content": "First user turn"},
                    {"role": "user", "content": "Second adjacent user turn"},
                ],
                "tools": [
                    {
                        "type": "function",
                        "function": {
                            "name": "get_weather",
                            "description": "Weather lookup",
                            "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
                        },
                    }
                ],
            },
        )

    assert resp.status_code == 200
    assert resp.headers["X-Gateway-Provider"] == "anthropic"
    assert captured_payload["system"] == "Be concise."
    assert captured_payload["max_tokens"] == 4096
    # Adjacent user messages merged into a single alternating user turn
    assert len(captured_payload["messages"]) == 1
    assert len(captured_payload["messages"][0]["content"]) == 2
    assert captured_payload["tools"][0]["input_schema"]["type"] == "object"

    body = resp.json()
    assert body["choices"][0]["finish_reason"] == "tool_calls"
    assert body["choices"][0]["message"]["content"] == "Checking weather."
    assert body["choices"][0]["message"]["tool_calls"][0]["id"] == "toolu_01"
    assert body["usage"] == {"prompt_tokens": 22, "completion_tokens": 14, "total_tokens": 36}


@respx.mock
async def test_anthropic_sse_state_machine_text_and_tool_delta(provider_settings: Settings) -> None:
    sse_body = (
        "event: message_start\n"
        'data: {"type":"message_start","message":{"id":"msg_sse_1","model":"claude-3-5-haiku-latest","usage":{"input_tokens":15}}}\n\n'
        "event: content_block_start\n"
        'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n'
        "event: content_block_delta\n"
        'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Hi "}}\n\n'
        "event: content_block_start\n"
        'data: {"type":"content_block_start","index":1,"content_block":{"type":"tool_use","id":"toolu_99","name":"lookup","input":{}}}\n\n'
        "event: content_block_delta\n"
        'data: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"{\\"id\\":1}"}}\n\n'
        "event: message_delta\n"
        'data: {"type":"message_delta","delta":{"stop_reason":"tool_use"},"usage":{"output_tokens":9}}\n\n'
        "event: message_stop\n"
        'data: {"type":"message_stop"}\n\n'
    )
    respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(
            200,
            content=sse_body.encode(),
            headers={"content-type": "text/event-stream"},
        )
    )

    app = create_app(provider_settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac,
    ):
        resp = await ac.post(
            "/v1/chat/completions",
            json={
                "model": "anthropic/claude-3-5-haiku-latest",
                "messages": [{"role": "user", "content": "Run lookup"}],
                "stream": True,
            },
        )

    assert resp.status_code == 200
    events = _parse_sse_events(resp.text)
    text_out = "".join(
        c["delta"].get("content", "")
        for ev in events
        for c in ev.get("choices", [])
        if c.get("delta")
    )
    tool_args = "".join(
        tc["function"].get("arguments", "")
        for ev in events
        for c in ev.get("choices", [])
        for tc in (c.get("delta", {}).get("tool_calls") or [])
        if tc.get("function")
    )
    finish_reasons = [
        c["finish_reason"] for ev in events for c in ev.get("choices", []) if c.get("finish_reason")
    ]
    assert text_out == "Hi "
    assert tool_args == '{"id":1}'
    assert finish_reasons == ["tool_calls"]
    assert events[-1]["usage"] == {"prompt_tokens": 15, "completion_tokens": 9, "total_tokens": 24}


@respx.mock
async def test_gemini_json_structured_output_sse_and_embeddings(provider_settings: Settings) -> None:
    captured_req: dict[str, Any] = {}

    def _gen_handler(request: httpx.Request) -> httpx.Response:
        captured_req.update(json.loads(request.content.decode()))
        assert request.headers["x-goog-api-key"] == "AIza-test-gemini-secret"
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [{"text": '{"answer": 42}'}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 10,
                    "candidatesTokenCount": 6,
                    "totalTokenCount": 16,
                },
            },
        )

    respx.post(
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent"
    ).mock(side_effect=_gen_handler)

    gemini_sse = (
        'data: {"candidates":[{"content":{"role":"model","parts":[{"text":"Streamed "}]}}]}\n\n'
        'data: {"candidates":[{"content":{"role":"model","parts":[{"text":"Gemini"}]},"finishReason":"STOP"}],'
        '"usageMetadata":{"promptTokenCount":4,"candidatesTokenCount":2,"totalTokenCount":6}}\n\n'
    )
    respx.post(
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:streamGenerateContent?alt=sse"
    ).mock(
        return_value=httpx.Response(
            200, content=gemini_sse.encode(), headers={"content-type": "text/event-stream"}
        )
    )

    respx.post(
        "https://generativelanguage.googleapis.com/v1beta/models/text-embedding-004:batchEmbedContents"
    ).mock(
        return_value=httpx.Response(
            200,
            json={"embeddings": [{"values": [0.1, 0.2, 0.3]}, {"values": [0.4, 0.5, 0.6]}]},
        )
    )

    app = create_app(provider_settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac,
    ):
        r_json = await ac.post(
            "/v1/chat/completions",
            json={
                "model": "gemini-2.0-flash",
                "messages": [
                    {"role": "system", "content": "Return JSON."},
                    {"role": "user", "content": "Life?"},
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "ans",
                        "schema": {
                            "$schema": "http://json-schema.org/draft-07/schema#",
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {"answer": {"type": "integer"}},
                        },
                    },
                },
            },
        )
        r_sse = await ac.post(
            "/v1/chat/completions",
            json={
                "model": "gemini/gemini-2.0-flash",
                "messages": [{"role": "user", "content": "Stream"}],
                "stream": True,
            },
        )
        r_emb = await ac.post(
            "/v1/embeddings",
            json={"model": "text-embedding-004", "input": ["alpha", "beta"]},
        )

    assert r_json.status_code == 200
    assert r_json.headers["X-Gateway-Provider"] == "gemini"
    assert r_json.json()["choices"][0]["message"]["content"] == '{"answer": 42}'
    # Unsupported schema keys must be stripped for Gemini
    gen_cfg = captured_req["generationConfig"]
    assert gen_cfg["responseMimeType"] == "application/json"
    assert "$schema" not in gen_cfg["responseSchema"]
    assert "additionalProperties" not in gen_cfg["responseSchema"]

    assert r_sse.status_code == 200
    sse_events = _parse_sse_events(r_sse.text)
    sse_text = "".join(
        c["delta"].get("content", "")
        for ev in sse_events
        for c in ev.get("choices", [])
        if c.get("delta")
    )
    assert sse_text == "Streamed Gemini"
    assert sse_events[-1]["usage"]["total_tokens"] == 6

    assert r_emb.status_code == 200
    assert r_emb.headers["X-Gateway-Provider"] == "gemini"
    assert len(r_emb.json()["data"]) == 2
    assert r_emb.json()["data"][1]["embedding"] == [0.4, 0.5, 0.6]


@respx.mock
async def test_groq_sse_x_groq_usage_and_local_adapter(provider_settings: Settings) -> None:
    groq_sse = (
        'data: {"id":"groq-1","object":"chat.completion.chunk","created":1,"model":"llama-3.1-8b-instant",'
        '"choices":[{"index":0,"delta":{"role":"assistant","content":"Fast!"}}]}\n\n'
        'data: {"id":"groq-1","object":"chat.completion.chunk","created":1,"model":"llama-3.1-8b-instant",'
        '"choices":[{"index":0,"delta":{},"finish_reason":"stop"}],'
        '"x_groq":{"usage":{"prompt_tokens":8,"completion_tokens":3,"total_tokens":11}}}\n\n'
        "data: [DONE]\n\n"
    )
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            200, content=groq_sse.encode(), headers={"content-type": "text/event-stream"}
        )
    )
    respx.post("http://localhost:11434/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "local-1",
                "object": "chat.completion",
                "created": 1,
                "model": "llama3.2",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Hello from vLLM"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 4, "completion_tokens": 4, "total_tokens": 8},
            },
        )
    )

    app = create_app(provider_settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac,
    ):
        r_groq = await ac.post(
            "/v1/chat/completions",
            json={
                "model": "llama-3.1-8b-instant",
                "messages": [{"role": "user", "content": "Go"}],
                "stream": True,
            },
        )
        r_local = await ac.post(
            "/v1/chat/completions",
            json={
                "model": "local/llama3.2",
                "messages": [{"role": "user", "content": "Local"}],
            },
        )

    assert r_groq.status_code == 200
    assert r_groq.headers["X-Gateway-Provider"] == "groq"
    groq_events = _parse_sse_events(r_groq.text)
    assert groq_events[-1]["usage"]["total_tokens"] == 11

    assert r_local.status_code == 200
    assert r_local.headers["X-Gateway-Provider"] == "local"
    assert r_local.json()["choices"][0]["message"]["content"] == "Hello from vLLM"


@respx.mock
async def test_upstream_auth_error_never_leaks_provider_key() -> None:
    single_provider_settings = Settings(
        app_env="test",
        deploy_profile="lite",
        log_level="WARNING",
        auth_enabled=False,
        openai_api_key="sk-test-openai-secret",
    )
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            401,
            json={"error": {"message": "Incorrect API key provided: sk-test-openai-secret"}},
        )
    )

    app = create_app(single_provider_settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac,
    ):
        app.state.redis.client = None
        resp = await ac.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "Hi"}]},
        )

    assert resp.status_code == 502
    assert "sk-test-openai-secret" not in resp.text
    assert resp.json()["error"]["code"] == "upstream_auth_error"


async def test_sse_disconnect_cancels_upstream_producer() -> None:
    cancelled = asyncio.Event()

    async def slow_upstream() -> AsyncIterator[CanonicalStreamChunk]:
        try:
            for i in range(100):
                await asyncio.sleep(0.01)
                yield CanonicalStreamChunk(
                    id="cmpl-cancel",
                    model="gpt-4o",
                    choices=[
                        ChatCompletionChunkChoice(
                            index=0, delta=ChatCompletionDelta(content=f"tok-{i} ")
                        )
                    ],
                )
        except asyncio.CancelledError:
            cancelled.set()
            raise

    fake_request = AsyncMock()
    # Return False for first chunk, then True to simulate client disconnect
    fake_request.is_disconnected = AsyncMock(side_effect=[False, True])

    meta = StreamMetadata(provider="openai", model="gpt-4o")
    out: list[bytes] = []
    async for frame in stream_sse_chunks(
        fake_request,
        slow_upstream(),
        meta=meta,
        keepalive_interval_s=5.0,
    ):
        out.append(frame)

    assert len(out) == 1
    assert cancelled.is_set()


async def test_sse_keepalive_and_cached_replay() -> None:
    async def delayed_upstream() -> AsyncIterator[CanonicalStreamChunk]:
        await asyncio.sleep(0.06)
        yield CanonicalStreamChunk(
            id="cmpl-ka",
            model="gpt-4o",
            choices=[ChatCompletionChunkChoice(index=0, delta=ChatCompletionDelta(content="ok"))],
        )

    fake_request = AsyncMock()
    fake_request.is_disconnected = AsyncMock(return_value=False)

    frames: list[bytes] = []
    async for frame in stream_sse_chunks(
        fake_request,
        delayed_upstream(),
        meta=StreamMetadata(provider="openai", model="gpt-4o"),
        keepalive_interval_s=0.02,
    ):
        frames.append(frame)

    assert b": keep-alive\n\n" in frames
    assert frames[-1] == b"data: [DONE]\n\n"

    cached = CanonicalChatResponse(
        id="chatcmpl-cached-1",
        model="gpt-4o-mini",
        choices=[
            ChatCompletionChoice(
                index=0,
                message=ChatMessage(role="assistant", content="Cached hello world!"),
                finish_reason="stop",
            )
        ],
        usage=UsageInfo(prompt_tokens=4, completion_tokens=3, total_tokens=7),
    )
    replay_bytes = b"".join(
        [
            f
            async for f in replay_response_as_sse(
                cached,
                meta=StreamMetadata(
                    provider="openai", model="gpt-4o-mini", cache_status="HIT_EXACT"
                ),
                chunk_size=6,
            )
        ]
    )
    replay_events = _parse_sse_events(replay_bytes.decode())
    reconstructed = "".join(
        c["delta"].get("content", "")
        for ev in replay_events
        for c in ev.get("choices", [])
        if c.get("delta")
    )
    assert reconstructed == "Cached hello world!"
    assert replay_events[-1]["x_gateway"]["cache_status"] == "HIT_EXACT"


async def test_list_models_endpoint(provider_settings: Settings) -> None:
    app = create_app(provider_settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac,
    ):
        resp = await ac.get("/v1/models")

    assert resp.status_code == 200
    body = resp.json()
    assert body["object"] == "list"
    model_ids = {m["id"] for m in body["data"]}
    assert "openai/gpt-4o" in model_ids
    assert "anthropic/claude-3-5-sonnet-latest" in model_ids
    assert "gemini/gemini-2.0-flash" in model_ids
    assert "groq/llama-3.1-8b-instant" in model_ids
    assert "local/llama3.2" in model_ids
