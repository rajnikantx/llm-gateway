"""Atomic Redis Lua rate limiter (RPM, TPM) and hierarchical micro-dollar USD budget enforcer."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gateway.api.errors import BudgetExceededError, GatewayError, RateLimitError
from gateway.config import Settings
from gateway.core.context import TenantContext
from gateway.core.redis_client import RedisManager
from gateway.observability.logging import get_logger
from gateway.providers.pricing import usd_to_micros
from gateway.ratelimit.budgets import SoftAlertDispatcher

logger = get_logger(__name__)

_LUA_DIR = Path(__file__).parent / "lua"
_CHECK_AND_RESERVE_SCRIPT = (_LUA_DIR / "check_and_reserve.lua").read_text(encoding="utf-8")
_RECONCILE_SCRIPT = (_LUA_DIR / "reconcile.lua").read_text(encoding="utf-8")


@dataclass(frozen=True)
class ReservedScope:
    """Single Redis scope reserved during pre-flight check."""

    scope_type: str
    scope_id: str
    rpm_key: str
    tpm_key: str
    daily_key: str
    monthly_key: str
    tpm_limit: int


@dataclass
class RateLimitReservation:
    """Tracks pre-flight reserved tokens & micro-dollar spend for post-flight reconciliation."""

    scopes: list[ReservedScope] = field(default_factory=list)
    est_tokens: int = 0
    est_cost_micros: int = 0
    rpm_limit: int = 0
    rpm_remaining: int = 0
    tpm_limit: int = 0
    tpm_remaining: int = 0
    bypassed: bool = False
    reconciled: bool = False

    def rate_limit_headers(self) -> dict[str, str]:
        if self.bypassed:
            return {}
        headers: dict[str, str] = {}
        if self.rpm_limit > 0:
            headers["X-RateLimit-Limit-Requests"] = str(self.rpm_limit)
            headers["X-RateLimit-Remaining-Requests"] = str(max(0, self.rpm_remaining))
        if self.tpm_limit > 0:
            headers["X-RateLimit-Limit-Tokens"] = str(self.tpm_limit)
            headers["X-RateLimit-Remaining-Tokens"] = str(max(0, self.tpm_remaining))
        return headers


class DistributedRateLimiter:
    """Enforces atomic RPM, TPM, and Daily/Monthly USD caps via Redis Lua scripts."""

    def __init__(
        self,
        settings: Settings,
        redis: RedisManager,
        alerts: SoftAlertDispatcher,
    ) -> None:
        self._settings = settings
        self._redis = redis
        self._alerts = alerts
        self._cached_client_id: int | None = None
        self._check_script: Any = None
        self._reconcile_script: Any = None

    def _get_scripts(self) -> tuple[Any, Any] | None:
        client = self._redis.client
        if client is None:
            return None
        if self._cached_client_id != id(client) or self._check_script is None:
            self._check_script = client.register_script(_CHECK_AND_RESERVE_SCRIPT)
            self._reconcile_script = client.register_script(_RECONCILE_SCRIPT)
            self._cached_client_id = id(client)
        return self._check_script, self._reconcile_script

    def _build_scopes(
        self,
        tenant: TenantContext,
        day_str: str,
        month_str: str,
    ) -> list[tuple[ReservedScope, int, int, int, int]]:
        """Build ordered list of (scope, rpm_limit, tpm_limit, daily_cap_micros, monthly_cap_micros)."""
        result: list[tuple[ReservedScope, int, int, int, int]] = []

        # 1. Key-level scope (RPM + TPM + key USD budgets)
        key_scope = ReservedScope(
            scope_type="key",
            scope_id=tenant.key_id,
            rpm_key=f"lgw:rl:rpm:key:{tenant.key_id}",
            tpm_key=f"lgw:rl:tpm:key:{tenant.key_id}",
            daily_key=f"lgw:budget:day:key:{tenant.key_id}:{day_str}",
            monthly_key=f"lgw:budget:mon:key:{tenant.key_id}:{month_str}",
            tpm_limit=tenant.tpm_limit,
        )
        result.append(
            (
                key_scope,
                tenant.rpm_limit,
                tenant.tpm_limit,
                usd_to_micros(tenant.daily_budget_usd),
                usd_to_micros(tenant.monthly_budget_usd),
            )
        )

        # 2. Team-level USD budget scope (if team has a budget cap)
        team_daily = usd_to_micros(tenant.team_daily_budget_usd)
        team_monthly = usd_to_micros(tenant.team_monthly_budget_usd)
        if tenant.team_id and (team_daily > 0 or team_monthly > 0):
            team_scope = ReservedScope(
                scope_type="team",
                scope_id=tenant.team_id,
                rpm_key=f"lgw:rl:rpm:team:{tenant.team_id}",
                tpm_key=f"lgw:rl:tpm:team:{tenant.team_id}",
                daily_key=f"lgw:budget:day:team:{tenant.team_id}:{day_str}",
                monthly_key=f"lgw:budget:mon:team:{tenant.team_id}:{month_str}",
                tpm_limit=0,
            )
            result.append((team_scope, 0, 0, team_daily, team_monthly))

        # 3. Org-level USD budget scope (if org has a budget cap)
        org_daily = usd_to_micros(tenant.org_daily_budget_usd)
        org_monthly = usd_to_micros(tenant.org_monthly_budget_usd)
        if org_daily > 0 or org_monthly > 0:
            org_scope = ReservedScope(
                scope_type="org",
                scope_id=tenant.org_id,
                rpm_key=f"lgw:rl:rpm:org:{tenant.org_id}",
                tpm_key=f"lgw:rl:tpm:org:{tenant.org_id}",
                daily_key=f"lgw:budget:day:org:{tenant.org_id}:{day_str}",
                monthly_key=f"lgw:budget:mon:org:{tenant.org_id}:{month_str}",
                tpm_limit=0,
            )
            result.append((org_scope, 0, 0, org_daily, org_monthly))

        return result

    async def check_and_reserve(
        self,
        tenant: TenantContext,
        *,
        request_id: str,
        est_tokens: int,
        est_cost_micros: int,
    ) -> RateLimitReservation:
        """Atomically enforce RPM, TPM, and USD caps across Key -> Team -> Org scopes."""
        if not self._settings.auth_enabled:
            return RateLimitReservation(bypassed=True)

        scripts = self._get_scripts()
        if scripts is None:
            return self._handle_redis_unavailable("Redis client not initialized")

        check_script, _ = scripts
        now = datetime.now(UTC)
        now_ms = int(time.time() * 1000)
        day_str = now.strftime("%Y%m%d")
        month_str = now.strftime("%Y%m")

        scopes = self._build_scopes(tenant, day_str, month_str)
        reserved: list[ReservedScope] = []
        rpm_remaining = tenant.rpm_limit
        tpm_remaining = tenant.tpm_limit
        pending_alerts: list[tuple[str, str, str, str]] = []

        try:
            for scope, rpm_lim, tpm_lim, daily_cap, monthly_cap in scopes:
                res = await check_script(
                    keys=[scope.rpm_key, scope.tpm_key, scope.daily_key, scope.monthly_key],
                    args=[
                        now_ms,
                        request_id,
                        rpm_lim,
                        tpm_lim,
                        est_tokens,
                        daily_cap,
                        monthly_cap,
                        est_cost_micros,
                    ],
                )
                allowed = int(res[0])
                reason = str(res[1])
                used_rpm = int(res[2])
                rem_tokens = int(res[3])
                retry_ms = int(res[4])
                daily_soft = int(res[5])
                monthly_soft = int(res[6])

                if allowed == 0:
                    # Roll back any lower scopes already committed before raising 429
                    if reserved:
                        rollback = RateLimitReservation(
                            scopes=reserved,
                            est_tokens=est_tokens,
                            est_cost_micros=est_cost_micros,
                        )
                        await self.reconcile(rollback, actual_tokens=0, actual_cost_micros=0)

                    retry_sec = max(1, math.ceil(retry_ms / 1000.0)) if retry_ms > 0 else None
                    if reason == "RPM_EXCEEDED":
                        raise RateLimitError(
                            f"Requests per minute limit ({rpm_lim}) exceeded.",
                            code="rpm_limit_exceeded",
                            retry_after_seconds=retry_sec,
                            extra_headers={
                                "X-RateLimit-Limit-Requests": str(rpm_lim),
                                "X-RateLimit-Remaining-Requests": "0",
                            },
                        )
                    if reason == "TPM_EXCEEDED":
                        raise RateLimitError(
                            f"Tokens per minute limit ({tpm_lim}) exceeded.",
                            code="tpm_limit_exceeded",
                            retry_after_seconds=retry_sec,
                            extra_headers={
                                "X-RateLimit-Limit-Tokens": str(tpm_lim),
                                "X-RateLimit-Remaining-Tokens": str(max(0, rem_tokens)),
                            },
                        )
                    if reason == "DAILY_BUDGET_EXCEEDED":
                        raise BudgetExceededError(
                            f"Daily USD spend budget exceeded for {scope.scope_type} scope."
                        )
                    raise BudgetExceededError(
                        f"Monthly USD spend budget exceeded for {scope.scope_type} scope."
                    )

                reserved.append(scope)
                if scope.scope_type == "key":
                    rpm_remaining = max(0, rpm_lim - used_rpm) if rpm_lim > 0 else 0
                    tpm_remaining = max(0, rem_tokens)
                if daily_soft == 1:
                    pending_alerts.append((scope.scope_type, scope.scope_id, "daily", day_str))
                if monthly_soft == 1:
                    pending_alerts.append((scope.scope_type, scope.scope_id, "monthly", month_str))
        except (RateLimitError, BudgetExceededError):
            raise
        except Exception as exc:
            return self._handle_redis_unavailable(str(exc))

        for scope_type, scope_id, period, period_key in pending_alerts:
            await self._alerts.maybe_notify(
                scope_type=scope_type,
                scope_id=scope_id,
                period="daily" if period == "daily" else "monthly",
                period_key=period_key,
                org_id=tenant.org_id,
            )

        return RateLimitReservation(
            scopes=reserved,
            est_tokens=est_tokens,
            est_cost_micros=est_cost_micros,
            rpm_limit=tenant.rpm_limit,
            rpm_remaining=rpm_remaining,
            tpm_limit=tenant.tpm_limit,
            tpm_remaining=tpm_remaining,
        )

    async def reconcile(
        self,
        reservation: RateLimitReservation,
        *,
        actual_tokens: int,
        actual_cost_micros: int,
    ) -> None:
        """Idempotently adjust reserved TPM & USD counters with actual post-flight usage."""
        if reservation.bypassed or reservation.reconciled or not reservation.scopes:
            return
        reservation.reconciled = True

        scripts = self._get_scripts()
        if scripts is None:
            return
        _, reconcile_script = scripts
        now_ms = int(time.time() * 1000)

        for scope in reservation.scopes:
            try:
                await reconcile_script(
                    keys=[scope.tpm_key, scope.daily_key, scope.monthly_key],
                    args=[
                        now_ms,
                        scope.tpm_limit,
                        reservation.est_tokens,
                        max(0, actual_tokens),
                        reservation.est_cost_micros,
                        max(0, actual_cost_micros),
                    ],
                )
            except Exception as exc:
                logger.warning(
                    "ratelimit_reconcile_failed",
                    scope_type=scope.scope_type,
                    scope_id=scope.scope_id,
                    error=str(exc),
                )

    def _handle_redis_unavailable(self, reason: str) -> RateLimitReservation:
        if self._settings.redis_failure_mode == "fail_closed":
            logger.error("redis_unavailable_fail_closed", reason=reason)
            raise GatewayError(
                "Rate limiting service temporarily unavailable.",
                status_code=503,
                error_type="service_unavailable",
                code="ratelimit_backend_unavailable",
            )
        logger.warning("redis_unavailable_fail_open", reason=reason)
        return RateLimitReservation(bypassed=True)
