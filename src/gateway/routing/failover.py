"""Ordered failover executor with backoff+jitter and pre-first-token SSE switching."""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass

from gateway.api.errors import UpstreamProviderError
from gateway.observability.logging import get_logger
from gateway.providers.base import (
    CanonicalChatRequest,
    CanonicalChatResponse,
    CanonicalStreamChunk,
    ProviderCallError,
)
from gateway.routing.circuit_breaker import SharedCircuitBreaker, is_retryable_error
from gateway.routing.router import RouteCandidate

logger = get_logger(__name__)


@dataclass
class JsonExecutionResult:
    response: CanonicalChatResponse
    candidate: RouteCandidate
    fallback_count: int
    latency_ms: int


@dataclass
class StreamExecutionResult:
    candidate: RouteCandidate
    first_chunk: CanonicalStreamChunk | None
    chunk_iter: AsyncIterator[CanonicalStreamChunk]
    fallback_count: int
    ttft_ms: int


class FailoverExecutor:
    """Executes provider calls across ordered candidates with shared CB and pre-first-token failover."""

    def __init__(
        self,
        circuit_breaker: SharedCircuitBreaker,
        *,
        backoff_base_seconds: float = 0.05,
        backoff_cap_seconds: float = 1.5,
    ) -> None:
        self._cb = circuit_breaker
        self._backoff_base = backoff_base_seconds
        self._backoff_cap = backoff_cap_seconds

    async def _sleep_jitter(self, attempt: int) -> None:
        if self._backoff_base <= 0:
            return
        ceiling = min(self._backoff_cap, self._backoff_base * (2**attempt))
        await asyncio.sleep(random.uniform(0.0, ceiling))

    async def execute_json(
        self,
        req: CanonicalChatRequest,
        candidates: list[RouteCandidate],
        *,
        max_retries_per_candidate: int = 1,
        org_id: str | None = None,
    ) -> JsonExecutionResult:
        """Execute non-streaming chat completion with circuit filtering and ordered failover."""
        last_error: Exception | None = None
        fallback_count = 0
        tried_any = False

        for idx, cand in enumerate(candidates):
            allowed = await self._cb.allow_request(cand.provider, cand.upstream_model)
            if not allowed:
                logger.info(
                    "skipping_open_circuit_candidate",
                    provider=cand.provider,
                    model=cand.upstream_model,
                )
                if idx > 0 or len(candidates) > 1:
                    fallback_count += 1
                continue

            tried_any = True
            attempts = max(1, max_retries_per_candidate)
            for attempt in range(attempts):
                started = time.perf_counter()
                try:
                    response = await cand.adapter.chat_completions(
                        req, upstream_model=cand.upstream_model, org_id=org_id
                    )
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    await self._cb.record_success(
                        cand.provider, cand.upstream_model, ttft_ms=float(latency_ms)
                    )
                    return JsonExecutionResult(
                        response=response,
                        candidate=cand,
                        fallback_count=fallback_count,
                        latency_ms=latency_ms,
                    )
                except Exception as exc:
                    if not is_retryable_error(exc):
                        # Client 4xx must NEVER trip CB or fail over
                        raise
                    last_error = exc
                    await self._cb.record_failure(cand.provider, cand.upstream_model)
                    if attempt + 1 < attempts:
                        await self._sleep_jitter(attempt)
                    else:
                        if idx + 1 < len(candidates):
                            fallback_count += 1
                            await self._sleep_jitter(0)

        if not tried_any:
            raise UpstreamProviderError(
                "All candidate providers have open circuit breakers.",
                status_code=503,
                code="all_circuits_open",
            )
        if isinstance(last_error, ProviderCallError):
            raise last_error
        raise UpstreamProviderError(
            "All provider candidates failed to fulfill the request.",
            status_code=503,
            code="all_providers_failed",
        )

    async def execute_stream(
        self,
        req: CanonicalChatRequest,
        candidates: list[RouteCandidate],
        *,
        max_retries_per_candidate: int = 1,
        org_id: str | None = None,
    ) -> StreamExecutionResult:
        """Execute streaming chat completion with pre-first-token silent failover.

        Pulls the first valid CanonicalStreamChunk BEFORE returning so HTTP 200
        headers are never committed until a healthy provider begins streaming.
        """
        last_error: Exception | None = None
        fallback_count = 0
        tried_any = False

        for idx, cand in enumerate(candidates):
            allowed = await self._cb.allow_request(cand.provider, cand.upstream_model)
            if not allowed:
                logger.info(
                    "skipping_open_circuit_stream_candidate",
                    provider=cand.provider,
                    model=cand.upstream_model,
                )
                if idx > 0 or len(candidates) > 1:
                    fallback_count += 1
                continue

            tried_any = True
            attempts = max(1, max_retries_per_candidate)
            for attempt in range(attempts):
                started = time.perf_counter()
                try:
                    chunk_iter = cand.adapter.chat_completions_stream(
                        req, upstream_model=cand.upstream_model, org_id=org_id
                    )
                    first_chunk = await anext(chunk_iter, None)
                    ttft_ms = int((time.perf_counter() - started) * 1000)
                    await self._cb.record_success(
                        cand.provider, cand.upstream_model, ttft_ms=float(ttft_ms)
                    )
                    return StreamExecutionResult(
                        candidate=cand,
                        first_chunk=first_chunk,
                        chunk_iter=chunk_iter,
                        fallback_count=fallback_count,
                        ttft_ms=ttft_ms,
                    )
                except Exception as exc:
                    if not is_retryable_error(exc):
                        raise
                    last_error = exc
                    await self._cb.record_failure(cand.provider, cand.upstream_model)
                    if attempt + 1 < attempts:
                        await self._sleep_jitter(attempt)
                    else:
                        if idx + 1 < len(candidates):
                            fallback_count += 1
                            await self._sleep_jitter(0)

        if not tried_any:
            raise UpstreamProviderError(
                "All candidate providers have open circuit breakers.",
                status_code=503,
                code="all_circuits_open",
            )
        if isinstance(last_error, ProviderCallError):
            raise last_error
        raise UpstreamProviderError(
            "All provider candidates failed before emitting the first stream token.",
            status_code=503,
            code="all_providers_failed",
        )
