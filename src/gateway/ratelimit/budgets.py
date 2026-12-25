"""Deduplicated 80% soft budget alert dispatcher."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import httpx

from gateway.core.redis_client import RedisManager
from gateway.observability.logging import get_logger

logger = get_logger(__name__)

BudgetPeriod = Literal["daily", "monthly"]


@dataclass(frozen=True)
class BudgetAlertEvent:
    scope_type: str
    scope_id: str
    period: BudgetPeriod
    period_key: str
    org_id: str
    triggered_at: str


class SoftAlertDispatcher:
    """Fires a single deduplicated alert per scope & billing period when spend hits 80%."""

    def __init__(
        self,
        redis: RedisManager,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._redis = redis
        self._http = http_client
        self.emitted_events: list[BudgetAlertEvent] = []  # Useful for audit & tests
        self._background_tasks: set[asyncio.Task[None]] = set()

    async def maybe_notify(
        self,
        *,
        scope_type: str,
        scope_id: str,
        period: BudgetPeriod,
        period_key: str,
        org_id: str,
        webhook_url: str | None = None,
    ) -> bool:
        """Emit a soft 80% alert once per (scope, period_key). Returns True if newly triggered."""
        dedup_key = f"lgw:alert:80:{scope_type}:{scope_id}:{period_key}"
        ttl_seconds = 172800 if period == "daily" else 3024000

        if self._redis.client is not None:
            try:
                claimed = await self._redis.client.set(dedup_key, "1", nx=True, ex=ttl_seconds)
                if not claimed:
                    return False
            except Exception as exc:
                logger.warning("soft_alert_dedup_failed", error=str(exc))
                return False

        event = BudgetAlertEvent(
            scope_type=scope_type,
            scope_id=scope_id,
            period=period,
            period_key=period_key,
            org_id=org_id,
            triggered_at=datetime.now(UTC).isoformat(),
        )
        self.emitted_events.append(event)
        logger.warning(
            "budget_soft_alert_80_pct",
            scope_type=scope_type,
            scope_id=scope_id,
            period=period,
            period_key=period_key,
            org_id=org_id,
        )

        if webhook_url and self._http is not None:
            task = asyncio.create_task(self._send_webhook(webhook_url, event))
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)

        return True

    async def _send_webhook(self, url: str, event: BudgetAlertEvent) -> None:
        assert self._http is not None
        try:
            await self._http.post(
                url,
                json={
                    "event": "budget.threshold_80",
                    "scope_type": event.scope_type,
                    "scope_id": event.scope_id,
                    "period": event.period,
                    "period_key": event.period_key,
                    "org_id": event.org_id,
                    "triggered_at": event.triggered_at,
                },
                timeout=5.0,
            )
        except Exception as exc:
            logger.warning("budget_webhook_delivery_failed", url=url, error=str(exc))
