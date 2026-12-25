"""Redis-backed shared Circuit Breaker (CLOSED -> OPEN -> HALF_OPEN) and EWMA TTFT tracker."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gateway.core.redis_client import RedisManager
from gateway.observability.logging import get_logger
from gateway.providers.base import ProviderCallError

logger = get_logger(__name__)

_CB_LUA_PATH = Path(__file__).resolve().parent.parent / "ratelimit" / "lua" / "circuit_breaker.lua"
_CB_SCRIPT_SOURCE = _CB_LUA_PATH.read_text(encoding="utf-8")


@dataclass(frozen=True)
class ProviderHealthSnapshot:
    """Live circuit breaker state and EWMA latency metrics for a provider/model."""

    provider: str
    model: str
    state: str
    fail_count: int
    opened_at_ms: int
    ewma_ttft_ms: float | None
    samples: int


@dataclass
class _LocalCircuitState:
    state: str = "CLOSED"
    fail_count: int = 0
    opened_at_ms: int = 0
    half_open_inflight: int = 0
    ewma_ms: float | None = None
    samples: int = 0


def is_retryable_error(exc: Exception) -> bool:
    """Return True if an upstream failure should trip the circuit breaker and trigger failover."""
    if isinstance(exc, ProviderCallError):
        return exc.retryable
    return False


class SharedCircuitBreaker:
    """Coordinates provider health across all workers via Redis Lua with local fallback."""

    def __init__(
        self,
        redis: RedisManager,
        *,
        failure_threshold: int = 5,
        cooldown_ms: int = 30_000,
        ewma_alpha: float = 0.2,
    ) -> None:
        self._redis = redis
        self._failure_threshold = failure_threshold
        self._cooldown_ms = cooldown_ms
        self._ewma_alpha = ewma_alpha
        self._cached_client_id: int | None = None
        self._script: Any = None
        self._local: dict[tuple[str, str], _LocalCircuitState] = {}
        self._redis_backoff_until: float = 0.0

    def _redis_available(self) -> bool:
        return self._redis.client is not None and time.monotonic() >= self._redis_backoff_until

    def _mark_redis_down(self, exc: Exception, op: str) -> None:
        self._redis_backoff_until = time.monotonic() + 10.0
        logger.warning(f"cb_redis_{op}_failed_using_local", error=str(exc))

    @staticmethod
    def _keys(provider: str, model: str) -> tuple[str, str]:
        return f"lgw:cb:{provider}:{model}", f"lgw:ewma:ttft:{provider}:{model}"

    def _get_script(self) -> Any | None:
        if not self._redis_available():
            return None
        client = self._redis.client
        assert client is not None
        if self._cached_client_id != id(client) or self._script is None:
            self._script = client.register_script(_CB_SCRIPT_SOURCE)
            self._cached_client_id = id(client)
        return self._script

    async def allow_request(
        self,
        provider: str,
        model: str,
        *,
        now_ms: int | None = None,
    ) -> bool:
        ts = now_ms if now_ms is not None else int(time.time() * 1000)
        script = self._get_script()
        if script is not None:
            try:
                cb_key, ewma_key = self._keys(provider, model)
                res = await script(
                    keys=[cb_key, ewma_key],
                    args=["allow", ts, self._failure_threshold, self._cooldown_ms, -1, self._ewma_alpha],
                )
                return int(res[0]) == 1
            except Exception as exc:
                self._mark_redis_down(exc, "allow")

        return self._local_allow(provider, model, ts)

    async def record_success(
        self,
        provider: str,
        model: str,
        *,
        ttft_ms: float | None = None,
        now_ms: int | None = None,
    ) -> None:
        ts = now_ms if now_ms is not None else int(time.time() * 1000)
        ttft_arg = ttft_ms if ttft_ms is not None else -1.0
        script = self._get_script()
        if script is not None:
            try:
                cb_key, ewma_key = self._keys(provider, model)
                await script(
                    keys=[cb_key, ewma_key],
                    args=[
                        "success",
                        ts,
                        self._failure_threshold,
                        self._cooldown_ms,
                        ttft_arg,
                        self._ewma_alpha,
                    ],
                )
                return
            except Exception as exc:
                self._mark_redis_down(exc, "success")

        self._local_success(provider, model, ttft_ms)

    async def record_failure(
        self,
        provider: str,
        model: str,
        *,
        now_ms: int | None = None,
    ) -> str:
        ts = now_ms if now_ms is not None else int(time.time() * 1000)
        script = self._get_script()
        if script is not None:
            try:
                cb_key, ewma_key = self._keys(provider, model)
                res = await script(
                    keys=[cb_key, ewma_key],
                    args=["failure", ts, self._failure_threshold, self._cooldown_ms, -1, self._ewma_alpha],
                )
                new_state = str(res[1])
                if new_state == "OPEN":
                    logger.warning(
                        "circuit_breaker_opened",
                        provider=provider,
                        model=model,
                        fail_count=int(res[2]),
                    )
                return new_state
            except Exception as exc:
                self._mark_redis_down(exc, "failure")

        return self._local_failure(provider, model, ts)

    async def reset(self, provider: str, model: str) -> None:
        ts = int(time.time() * 1000)
        self._local.pop((provider, model), None)
        script = self._get_script()
        if script is not None:
            try:
                cb_key, ewma_key = self._keys(provider, model)
                await script(
                    keys=[cb_key, ewma_key],
                    args=["reset", ts, self._failure_threshold, self._cooldown_ms, -1, self._ewma_alpha],
                )
            except Exception as exc:
                self._mark_redis_down(exc, "reset")

    async def get_status(self, provider: str, model: str) -> ProviderHealthSnapshot:
        if self._redis_available():
            client = self._redis.client
            assert client is not None
            try:
                cb_key, ewma_key = self._keys(provider, model)
                cb_raw = await client.hmget(cb_key, ["state", "fail_count", "opened_at_ms"])
                ewma_raw = await client.hmget(ewma_key, ["ewma_ms", "samples"])
                state = str(cb_raw[0]) if cb_raw[0] else "CLOSED"
                fail_count = int(cb_raw[1]) if cb_raw[1] else 0
                opened_at = int(cb_raw[2]) if cb_raw[2] else 0
                ewma_ms = float(ewma_raw[0]) if ewma_raw[0] is not None else None
                samples = int(ewma_raw[1]) if ewma_raw[1] else 0
                return ProviderHealthSnapshot(
                    provider=provider,
                    model=model,
                    state=state,
                    fail_count=fail_count,
                    opened_at_ms=opened_at,
                    ewma_ttft_ms=ewma_ms,
                    samples=samples,
                )
            except Exception as exc:
                self._mark_redis_down(exc, "status")

        local = self._local.get((provider, model), _LocalCircuitState())
        return ProviderHealthSnapshot(
            provider=provider,
            model=model,
            state=local.state,
            fail_count=local.fail_count,
            opened_at_ms=local.opened_at_ms,
            ewma_ttft_ms=local.ewma_ms,
            samples=local.samples,
        )

    async def get_ewma_ttft(self, provider: str, model: str) -> float | None:
        snap = await self.get_status(provider, model)
        return snap.ewma_ttft_ms

    # --- Local in-memory fallback when Redis is unavailable ---
    def _local_allow(self, provider: str, model: str, now_ms: int) -> bool:
        st = self._local.setdefault((provider, model), _LocalCircuitState())
        if st.state == "CLOSED":
            return True
        if st.state == "OPEN":
            if (now_ms - st.opened_at_ms) >= self._cooldown_ms:
                st.state = "HALF_OPEN"
                st.half_open_inflight = 1
                return True
            return False
        if st.state == "HALF_OPEN" and st.half_open_inflight == 0:
            st.half_open_inflight = 1
            return True
        return False

    def _local_success(self, provider: str, model: str, ttft_ms: float | None) -> None:
        st = self._local.setdefault((provider, model), _LocalCircuitState())
        st.state = "CLOSED"
        st.fail_count = 0
        st.opened_at_ms = 0
        st.half_open_inflight = 0
        if ttft_ms is not None:
            st.samples += 1
            st.ewma_ms = (
                ttft_ms
                if st.ewma_ms is None
                else round(self._ewma_alpha * ttft_ms + (1.0 - self._ewma_alpha) * st.ewma_ms, 2)
            )

    def _local_failure(self, provider: str, model: str, now_ms: int) -> str:
        st = self._local.setdefault((provider, model), _LocalCircuitState())
        st.fail_count += 1
        st.half_open_inflight = 0
        if st.state == "HALF_OPEN" or st.fail_count >= self._failure_threshold:
            st.state = "OPEN"
            st.opened_at_ms = now_ms
        return st.state
