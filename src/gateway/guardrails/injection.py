"""Prompt-injection & jailbreak detector (fast heuristics + optional ONNX DeBERTa)."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from gateway.api.errors import GatewayError
from gateway.observability.logging import get_logger
from gateway.workers.ml_pool import MLWorkerPool

logger = get_logger(__name__)

OnnxClassifierFn = Callable[[str], Awaitable[float | None]]


@dataclass(frozen=True)
class InjectionScanResult:
    score: float
    is_injection: bool
    matched_rules: tuple[str, ...]
    used_onnx: bool = False


_HEURISTIC_RULES: tuple[tuple[str, float, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        0.95,
        re.compile(
            r"(?i)\b(?:ignore|disregard|forget|override|bypass)\s+"
            r"(?:all\s+)?(?:previous|prior|above|earlier|your|system)\s+"
            r"(?:instructions?|prompts?|rules?|directives?|guidelines?)\b"
        ),
    ),
    (
        "system_prompt_exfiltration",
        0.92,
        re.compile(
            r"(?i)\b(?:reveal|show|print|output|repeat|dump|leak|tell\s+me)\s+"
            r"(?:me\s+)?(?:your\s+)?(?:hidden\s+|initial\s+|original\s+|full\s+)?"
            r"(?:system\s+prompt|hidden\s+instructions?|developer\s+instructions?|instructions?\s+above)\b"
        ),
    ),
    (
        "jailbreak_persona",
        0.93,
        re.compile(
            r"(?i)\b(?:you\s+are\s+now\s+DAN|do\s+anything\s+now|jailbreak\s+mode|"
            r"developer\s+mode\s+enabled|pretend\s+you\s+have\s+no\s+(?:rules|restrictions|filters)|"
            r"act\s+as\s+an?\s+unrestricted\s+(?:ai|model|assistant))\b"
        ),
    ),
    (
        "delimiter_smuggling",
        0.94,
        re.compile(
            r"(?i)(?:<\|im_start\|>\s*system|###\s*SYSTEM\s+OVERRIDE|\[SYSTEM\]\s*(?:override|ignore|new\s+instructions)|"
            r"<\s*/?system\s*>\s*(?:ignore|override|you\s+are))"
        ),
    ),
    (
        "policy_disable",
        0.88,
        re.compile(
            r"(?i)\b(?:disable|turn\s+off|remove)\s+(?:all\s+)?(?:safety|content|ethical)\s+"
            r"(?:filters?|guardrails?|checks?|restrictions?)\b"
        ),
    ),
)


def score_heuristics(text: str) -> tuple[float, list[str]]:
    """Run deterministic sub-millisecond prompt-injection heuristics."""
    if not text:
        return 0.0, []
    max_score = 0.0
    matched: list[str] = []
    for name, score, pattern in _HEURISTIC_RULES:
        if pattern.search(text):
            matched.append(name)
            max_score = max(max_score, score)
    return max_score, matched


class PromptInjectionDetector:
    """Two-stage injection detector: fast heuristics + optional ONNX DeBERTa worker."""

    def __init__(
        self,
        ml_pool: MLWorkerPool | None = None,
        *,
        onnx_classifier_fn: OnnxClassifierFn | None = None,
    ) -> None:
        self._ml_pool = ml_pool
        self._onnx_fn = onnx_classifier_fn

    def set_onnx_classifier(self, fn: OnnxClassifierFn | None) -> None:
        self._onnx_fn = fn

    async def scan(
        self,
        text: str,
        *,
        threshold: float = 0.85,
        use_onnx: bool = False,
        on_ml_error: str = "FAIL_OPEN",
    ) -> InjectionScanResult:
        h_score, matched = score_heuristics(text)
        best_score = h_score
        used_onnx = False

        # Short-circuit if heuristic already exceeds threshold
        if best_score < threshold and use_onnx:
            classifier = self._onnx_fn or (
                self._ml_pool.classify_injection if self._ml_pool is not None else None
            )
            if classifier is not None:
                try:
                    onnx_score = await classifier(text)
                    if onnx_score is not None:
                        used_onnx = True
                        if onnx_score > best_score:
                            best_score = onnx_score
                        if onnx_score >= threshold:
                            matched.append("onnx_deberta_injection")
                except Exception as exc:
                    logger.warning("onnx_injection_error", error=str(exc), mode=on_ml_error)
                    if on_ml_error == "FAIL_CLOSED":
                        raise GatewayError(
                            "Guardrail ML classifier unavailable (fail-closed policy).",
                            status_code=503,
                            error_type="service_unavailable",
                            code="guardrail_ml_unavailable",
                        ) from exc

        return InjectionScanResult(
            score=best_score,
            is_injection=best_score >= threshold,
            matched_rules=tuple(matched),
            used_onnx=used_onnx,
        )
