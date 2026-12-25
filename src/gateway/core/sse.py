"""Bounded async SSE streaming engine with backpressure, keep-alive, and disconnect cancellation."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import orjson
from fastapi import Request

from gateway.guardrails.stream_scanner import RollingStreamGuardrail
from gateway.providers.base import (
    CanonicalChatResponse,
    CanonicalStreamChunk,
    ChatCompletionChunkChoice,
    ChatCompletionDelta,
    ProviderCallError,
    UsageInfo,
)

_STREAM_END = object()


@dataclass
class StreamMetadata:
    """Gateway metadata attached to the final SSE chunk."""

    provider: str
    model: str
    cache_status: str = "MISS"
    fallback_count: int = 0
    started_at_monotonic: float = 0.0
    ttft_ms: int | None = None
    cost_usd: float = 0.0


def format_sse_data(payload: dict[str, Any]) -> bytes:
    """Serialize a dict as a single OpenAI SSE data frame using orjson."""
    return b"data: " + orjson.dumps(payload) + b"\n\n"


def format_sse_error(
    message: str,
    *,
    error_type: str = "upstream_stream_interrupted",
    code: str = "stream_error",
    partial: bool = True,
) -> bytes:
    """Serialize a structured mid-stream SSE error frame."""
    payload = {
        "error": {
            "message": message,
            "type": error_type,
            "code": code,
            "partial": partial,
        }
    }
    return b"event: error\ndata: " + orjson.dumps(payload) + b"\n\n"


async def stream_sse_chunks(
    request: Request,
    chunk_iter: AsyncIterator[CanonicalStreamChunk],
    *,
    meta: StreamMetadata,
    first_chunk: CanonicalStreamChunk | None = None,
    queue_maxsize: int = 64,
    keepalive_interval_s: float = 15.0,
    on_complete: Callable[[UsageInfo | None, bool], Awaitable[float | None]] | None = None,
    collected_text_parts: list[str] | None = None,
    stream_guardrail: RollingStreamGuardrail | None = None,
) -> AsyncIterator[bytes]:
    """Stream CanonicalStreamChunk items via a bounded queue with client-disconnect cancellation."""
    queue: asyncio.Queue[CanonicalStreamChunk | Exception | object] = asyncio.Queue(
        maxsize=queue_maxsize
    )

    async def _producer() -> None:
        try:
            async for chunk in chunk_iter:
                await queue.put(chunk)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await queue.put(exc)
        finally:
            with contextlib.suppress(asyncio.CancelledError):
                await queue.put(_STREAM_END)

    producer_task = asyncio.create_task(_producer())
    start_ts = meta.started_at_monotonic or time.perf_counter()
    last_usage: UsageInfo | None = None
    last_id: str | None = None
    emitted_any = False

    def _process_and_serialize_chunk(chunk: CanonicalStreamChunk) -> tuple[bytes | None, str | None]:
        nonlocal last_usage, last_id, emitted_any
        last_id = chunk.id
        if chunk.usage is not None:
            last_usage = chunk.usage
        if not emitted_any:
            emitted_any = True
            if meta.ttft_ms is None:
                meta.ttft_ms = int((time.perf_counter() - start_ts) * 1000)

        out_chunk = chunk
        if stream_guardrail is not None and chunk.choices:
            new_choices: list[ChatCompletionChunkChoice] = []
            for choice in chunk.choices:
                if choice.delta.content is not None:
                    scan = stream_guardrail.process_delta(choice.delta.content)
                    if scan.blocked:
                        return None, scan.block_reason or "Output blocked by guardrail policy."
                    if scan.emit_text:
                        new_choices.append(
                            choice.model_copy(
                                update={"delta": choice.delta.model_copy(update={"content": scan.emit_text})}
                            )
                        )
                    elif choice.delta.role or choice.delta.tool_calls or choice.finish_reason:
                        new_choices.append(
                            choice.model_copy(
                                update={"delta": choice.delta.model_copy(update={"content": None})}
                            )
                        )
                else:
                    new_choices.append(choice)
            if not new_choices:
                return None, None
            out_chunk = chunk.model_copy(update={"choices": new_choices})

        if collected_text_parts is not None:
            for choice in out_chunk.choices:
                if choice.delta.content:
                    collected_text_parts.append(choice.delta.content)
        return format_sse_data(out_chunk.model_dump(exclude_none=True, mode="json")), None

    stream_completed_cleanly = False
    completed_notified = False

    async def _finalize(partial: bool) -> None:
        nonlocal completed_notified
        if completed_notified or on_complete is None:
            return
        completed_notified = True
        resolved_cost = await on_complete(last_usage, partial)
        if resolved_cost is not None:
            meta.cost_usd = resolved_cost

    try:
        if first_chunk is not None:
            if await request.is_disconnected():
                return
            frame, block_reason = _process_and_serialize_chunk(first_chunk)
            if block_reason is not None:
                await _finalize(partial=True)
                yield format_sse_error(
                    block_reason,
                    error_type="guardrail_violation",
                    code="output_guardrail_blocked",
                    partial=emitted_any,
                )
                return
            if frame is not None:
                yield frame

        while True:
            if await request.is_disconnected():
                return

            try:
                item = await asyncio.wait_for(queue.get(), timeout=keepalive_interval_s)
            except TimeoutError:
                if await request.is_disconnected():
                    return
                yield b": keep-alive\n\n"
                continue

            if item is _STREAM_END:
                break

            if isinstance(item, Exception):
                if stream_guardrail is not None:
                    flushed = stream_guardrail.flush()
                    if not flushed.blocked and flushed.emit_text:
                        tail_chunk = CanonicalStreamChunk(
                            id=last_id or "chatcmpl-gateway",
                            model=meta.model,
                            choices=[
                                ChatCompletionChunkChoice(
                                    index=0,
                                    delta=ChatCompletionDelta(content=flushed.emit_text),
                                )
                            ],
                        )
                        yield format_sse_data(tail_chunk.model_dump(exclude_none=True, mode="json"))
                await _finalize(partial=emitted_any)
                err_msg = (
                    item.message
                    if isinstance(item, ProviderCallError)
                    else "Upstream stream interrupted unexpectedly."
                )
                yield format_sse_error(err_msg, partial=emitted_any)
                return

            assert isinstance(item, CanonicalStreamChunk)
            frame, block_reason = _process_and_serialize_chunk(item)
            if block_reason is not None:
                await _finalize(partial=True)
                yield format_sse_error(
                    block_reason,
                    error_type="guardrail_violation",
                    code="output_guardrail_blocked",
                    partial=emitted_any,
                )
                return
            if frame is not None:
                yield frame

        if stream_guardrail is not None:
            flushed = stream_guardrail.flush()
            if flushed.blocked:
                await _finalize(partial=True)
                yield format_sse_error(
                    flushed.block_reason or "Output blocked by guardrail policy.",
                    error_type="guardrail_violation",
                    code="output_guardrail_blocked",
                    partial=emitted_any,
                )
                return
            if flushed.emit_text:
                if collected_text_parts is not None:
                    collected_text_parts.append(flushed.emit_text)
                tail_chunk = CanonicalStreamChunk(
                    id=last_id or "chatcmpl-gateway",
                    model=meta.model,
                    choices=[
                        ChatCompletionChunkChoice(
                            index=0,
                            delta=ChatCompletionDelta(content=flushed.emit_text),
                        )
                    ],
                )
                yield format_sse_data(tail_chunk.model_dump(exclude_none=True, mode="json"))

        stream_completed_cleanly = True
        await _finalize(partial=False)
        latency_ms = int((time.perf_counter() - start_ts) * 1000)
        final_chunk = CanonicalStreamChunk(
            id=last_id or "chatcmpl-gateway",
            model=meta.model,
            choices=[],
            usage=last_usage,
            x_gateway={
                "provider": meta.provider,
                "model": meta.model,
                "cache_status": meta.cache_status,
                "fallback_count": meta.fallback_count,
                "latency_ms": latency_ms,
                "ttft_ms": meta.ttft_ms,
                "cost_usd": meta.cost_usd,
                "partial": False,
            },
        )
        yield format_sse_data(final_chunk.model_dump(exclude_none=True, mode="json"))
        yield b"data: [DONE]\n\n"
    finally:
        if not producer_task.done():
            producer_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await producer_task
        if not stream_completed_cleanly:
            with contextlib.suppress(Exception):
                await _finalize(partial=emitted_any)


async def replay_response_as_sse(
    response: CanonicalChatResponse,
    *,
    meta: StreamMetadata,
    chunk_size: int = 48,
) -> AsyncIterator[bytes]:
    """Replay a cached CanonicalChatResponse as standard OpenAI SSE chunks."""
    start_ts = meta.started_at_monotonic or time.perf_counter()
    choice = response.choices[0] if response.choices else None
    text = choice.message.text_content() if choice else ""
    tool_calls = choice.message.tool_calls if choice else None

    yield format_sse_data(
        CanonicalStreamChunk(
            id=response.id,
            created=response.created,
            model=response.model,
            choices=[
                ChatCompletionChunkChoice(
                    index=0,
                    delta=ChatCompletionDelta(role="assistant"),
                )
            ],
        ).model_dump(exclude_none=True, mode="json")
    )

    for idx in range(0, len(text), chunk_size):
        piece = text[idx : idx + chunk_size]
        yield format_sse_data(
            CanonicalStreamChunk(
                id=response.id,
                created=response.created,
                model=response.model,
                choices=[
                    ChatCompletionChunkChoice(
                        index=0,
                        delta=ChatCompletionDelta(content=piece),
                    )
                ],
            ).model_dump(exclude_none=True, mode="json")
        )

    if tool_calls:
        from gateway.providers.base import DeltaToolCall, DeltaToolCallFunction

        yield format_sse_data(
            CanonicalStreamChunk(
                id=response.id,
                created=response.created,
                model=response.model,
                choices=[
                    ChatCompletionChunkChoice(
                        index=0,
                        delta=ChatCompletionDelta(
                            tool_calls=[
                                DeltaToolCall(
                                    index=i,
                                    id=tc.id,
                                    type="function",
                                    function=DeltaToolCallFunction(
                                        name=tc.function.name,
                                        arguments=tc.function.arguments,
                                    ),
                                )
                                for i, tc in enumerate(tool_calls)
                            ]
                        ),
                    )
                ],
            ).model_dump(exclude_none=True, mode="json")
        )

    yield format_sse_data(
        CanonicalStreamChunk(
            id=response.id,
            created=response.created,
            model=response.model,
            choices=[
                ChatCompletionChunkChoice(
                    index=0,
                    delta=ChatCompletionDelta(),
                    finish_reason=choice.finish_reason if choice else "stop",
                )
            ],
        ).model_dump(exclude_none=True, mode="json")
    )

    latency_ms = int((time.perf_counter() - start_ts) * 1000)
    yield format_sse_data(
        CanonicalStreamChunk(
            id=response.id,
            created=response.created,
            model=response.model,
            choices=[],
            usage=response.usage,
            x_gateway={
                "provider": meta.provider,
                "model": meta.model,
                "cache_status": meta.cache_status,
                "fallback_count": meta.fallback_count,
                "latency_ms": latency_ms,
                "ttft_ms": latency_ms,
                "cost_usd": 0.0,
                "partial": False,
            },
        ).model_dump(exclude_none=True, mode="json")
    )
    yield b"data: [DONE]\n\n"
