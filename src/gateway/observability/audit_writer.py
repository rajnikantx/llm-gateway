"""Non-blocking bounded async batch writer for redacted PostgreSQL request_logs."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from gateway.db.models import RequestLog
from gateway.db.session import DatabaseManager
from gateway.observability.logging import get_logger

logger = get_logger(__name__)

_MAX_PREVIEW_CHARS = 500


@dataclass(frozen=True)
class AuditEvent:
    """Redacted per-request audit & cost record persisted asynchronously."""

    request_id: str
    org_id: str
    api_key_id: str
    endpoint: str
    requested_model: str
    status_code: int
    latency_ms: int
    team_id: str | None = None
    billing_tag: str | None = None
    resolved_provider: str | None = None
    resolved_model: str | None = None
    is_stream: bool = False
    cache_status: str = "MISS"
    fallback_count: int = 0
    is_partial: bool = False
    guardrail_action: str | None = None
    guardrail_reasons: list[str] | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    saved_cost_usd: Decimal = Decimal("0")
    ttft_ms: int | None = None
    redacted_prompt: str | None = None
    redacted_response: str | None = None
    error_code: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


def _truncate(text: str | None) -> str | None:
    if not text:
        return None
    return text[:_MAX_PREVIEW_CHARS]


class AsyncAuditWriter:
    """Buffers audit events in a bounded queue and flushes batches to PostgreSQL."""

    def __init__(
        self,
        db: DatabaseManager,
        *,
        max_queue_size: int = 10_000,
        batch_size: int = 200,
        flush_interval_s: float = 0.5,
    ) -> None:
        self._db = db
        self._queue: asyncio.Queue[AuditEvent] = asyncio.Queue(maxsize=max_queue_size)
        self._batch_size = batch_size
        self._flush_interval_s = flush_interval_s
        self._flush_lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._stopped = False

    def start(self) -> None:
        if self._task is None:
            self._stopped = False
            self._task = asyncio.create_task(self._flush_loop())

    def enqueue(self, event: AuditEvent) -> None:
        """Non-blocking O(1) enqueue (< 0.05 ms). Spills to structured logs if queue is full."""
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            logger.warning(
                "audit_queue_full_spilling_to_stdout",
                request_id=event.request_id,
                org_id=event.org_id,
                cost_usd=str(event.cost_usd),
                status_code=event.status_code,
            )

    async def flush_now(self) -> int:
        """Wait for any in-flight batch and flush all queued events to PostgreSQL."""
        written = 0
        async with self._flush_lock:
            batch: list[AuditEvent] = []
            while not self._queue.empty():
                try:
                    batch.append(self._queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            if batch:
                try:
                    await self._write_batch(batch)
                    written = len(batch)
                finally:
                    for _ in batch:
                        self._queue.task_done()
        await self._queue.join()
        return written

    async def stop(self) -> None:
        """Gracefully stop background loop and drain all remaining events."""
        self._stopped = True
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self.flush_now()

    async def _flush_loop(self) -> None:
        while not self._stopped:
            batch: list[AuditEvent] = []
            try:
                first = await asyncio.wait_for(self._queue.get(), timeout=self._flush_interval_s)
                batch.append(first)
                while len(batch) < self._batch_size and not self._queue.empty():
                    batch.append(self._queue.get_nowait())
            except TimeoutError:
                continue
            except asyncio.CancelledError:
                break

            if batch:
                try:
                    async with self._flush_lock:
                        while len(batch) < self._batch_size and not self._queue.empty():
                            try:
                                batch.append(self._queue.get_nowait())
                            except asyncio.QueueEmpty:
                                break
                        await self._write_batch(batch)
                finally:
                    for _ in batch:
                        self._queue.task_done()

    async def _write_batch(self, batch: list[AuditEvent]) -> None:
        if self._db.session_factory is None:
            return
        rows: list[RequestLog] = []
        for ev in batch:
            try:
                org_uuid = uuid.UUID(ev.org_id)
                key_uuid = uuid.UUID(ev.api_key_id)
                team_uuid = uuid.UUID(ev.team_id) if ev.team_id else None
            except ValueError:
                continue
            rows.append(
                RequestLog(
                    request_id=ev.request_id,
                    org_id=org_uuid,
                    team_id=team_uuid,
                    api_key_id=key_uuid,
                    billing_tag=ev.billing_tag,
                    endpoint=ev.endpoint,
                    requested_model=ev.requested_model,
                    resolved_provider=ev.resolved_provider,
                    resolved_model=ev.resolved_model,
                    is_stream=ev.is_stream,
                    status_code=ev.status_code,
                    cache_status=ev.cache_status,
                    fallback_count=ev.fallback_count,
                    is_partial=ev.is_partial,
                    guardrail_action=ev.guardrail_action,
                    guardrail_reasons=ev.guardrail_reasons,
                    prompt_tokens=ev.prompt_tokens,
                    completion_tokens=ev.completion_tokens,
                    total_tokens=ev.total_tokens,
                    cost_usd=ev.cost_usd,
                    saved_cost_usd=ev.saved_cost_usd,
                    latency_ms=ev.latency_ms,
                    ttft_ms=ev.ttft_ms,
                    redacted_prompt=_truncate(ev.redacted_prompt),
                    redacted_response=_truncate(ev.redacted_response),
                    error_code=ev.error_code,
                    created_at=ev.created_at,
                )
            )
        if not rows:
            return
        try:
            async with self._db.session_factory() as session:
                session.add_all(rows)
                await session.commit()
        except Exception as exc:
            logger.warning(
                "audit_batch_db_write_failed_spilling",
                batch_size=len(rows),
                error=str(exc),
            )
