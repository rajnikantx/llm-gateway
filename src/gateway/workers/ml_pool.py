"""Dedicated ProcessPoolExecutor managing CPU-bound ONNX & Presidio inference."""

from __future__ import annotations

import asyncio
from concurrent.futures import ProcessPoolExecutor
from typing import Any

from gateway.config import Settings
from gateway.observability.logging import get_logger
from gateway.workers.onnx_deberta import classify_injection_onnx_sync
from gateway.workers.onnx_embedder import embed_text_sync

logger = get_logger(__name__)


class MLWorkerPool:
    """Offloads CPU-bound ONNX & Presidio calls to isolated OS processes with strict timeouts."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._executor: ProcessPoolExecutor | None = None
        self._semaphore = asyncio.Semaphore(max(1, settings.ml_workers * 4))
        self._timeout_s = max(0.05, settings.ml_call_timeout_ms / 1000.0)

    def start(self) -> None:
        if self._settings.ml_workers > 0 and self._executor is None:
            self._executor = ProcessPoolExecutor(max_workers=self._settings.ml_workers)
            logger.info("ml_worker_pool_started", workers=self._settings.ml_workers)

    def shutdown(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None
            logger.info("ml_worker_pool_stopped")

    async def run_in_worker(self, fn: Any, *args: Any) -> Any:
        """Execute a top-level picklable function inside the ML worker pool with timeout."""
        if self._executor is None:
            return None
        loop = asyncio.get_running_loop()
        async with self._semaphore:
            return await asyncio.wait_for(
                loop.run_in_executor(self._executor, fn, *args),
                timeout=self._timeout_s,
            )

    async def embed_text(self, text: str) -> list[float] | None:
        """Compute a 384-dim semantic embedding when local embedder is enabled."""
        if not self._settings.enable_local_embedder:
            return None
        if self._executor is None:
            self.start()
        try:
            result = await self.run_in_worker(embed_text_sync, text)
            if isinstance(result, list):
                return [float(x) for x in result]
            return None
        except TimeoutError:
            logger.warning("ml_embed_timeout", timeout_ms=self._settings.ml_call_timeout_ms)
            return None
        except Exception as exc:
            logger.warning("ml_embed_failed", error=str(exc))
            return None

    async def classify_injection(self, text: str) -> float | None:
        """Run quantized ONNX DeBERTa prompt-injection classification in worker pool."""
        if not self._settings.enable_onnx_injection:
            return None
        if self._executor is None:
            self.start()
        result = await self.run_in_worker(classify_injection_onnx_sync, text)
        return float(result) if isinstance(result, (int, float)) else None

    async def detect_pii_presidio(
        self, text: str, entities: list[str]
    ) -> list[dict[str, Any]] | None:
        """Run Microsoft Presidio NER PII analysis inside worker pool."""
        if not self._settings.enable_presidio_pii:
            return None
        if self._executor is None:
            self.start()
        from gateway.guardrails.pii import detect_pii_presidio_sync

        try:
            result = await self.run_in_worker(detect_pii_presidio_sync, text, entities)
            return result if isinstance(result, list) else None
        except TimeoutError:
            logger.warning("ml_presidio_timeout", timeout_ms=self._settings.ml_call_timeout_ms)
            return None
        except Exception as exc:
            logger.warning("ml_presidio_failed", error=str(exc))
            return None
