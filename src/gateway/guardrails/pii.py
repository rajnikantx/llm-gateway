"""PII detection combining high-precision regex scanners with optional Presidio NER worker."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from gateway.guardrails.secrets import luhn_valid
from gateway.guardrails.vault import EphemeralPiiVault
from gateway.workers.ml_pool import MLWorkerPool

_PRESIDIO_ANALYZER: Any = None


@dataclass(frozen=True)
class PiiEntity:
    entity_type: str
    start: int
    end: int
    value: str
    score: float = 1.0


_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SSN_RE = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")
# Structured phone format (requires country code, parens, or separators so random integers aren't flagged)
_PHONE_RE = re.compile(
    r"(?<!\w)(?:\+\d{1,3}[\s.-]?)?(?:\(\d{3}\)[\s.-]?|\d{3}[\s.-])\d{3}[\s.-]\d{4}(?!\w)"
)
_IPV4_RE = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\b"
)
_CC_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")


def detect_pii_presidio_sync(text: str, entities: list[str]) -> list[dict[str, Any]]:
    """Top-level picklable worker function running Microsoft Presidio NER (full profile)."""
    global _PRESIDIO_ANALYZER
    try:
        if _PRESIDIO_ANALYZER is None:
            from presidio_analyzer import AnalyzerEngine

            _PRESIDIO_ANALYZER = AnalyzerEngine()
        results = _PRESIDIO_ANALYZER.analyze(text=text, entities=entities, language="en")
        return [
            {
                "entity_type": str(r.entity_type),
                "start": int(r.start),
                "end": int(r.end),
                "score": float(r.score),
            }
            for r in results
            if float(r.score) >= 0.6
        ]
    except ImportError:
        return []


def scan_pii_regex(text: str, *, allowed_entities: set[str] | None = None) -> list[PiiEntity]:
    """Fast, zero-ML, high-precision regex PII scanner."""
    if not text:
        return []

    def _want(etype: str) -> bool:
        return allowed_entities is None or etype in allowed_entities

    found: list[PiiEntity] = []

    if _want("EMAIL_ADDRESS"):
        for m in _EMAIL_RE.finditer(text):
            found.append(PiiEntity("EMAIL_ADDRESS", m.start(), m.end(), m.group(0), 0.99))

    if _want("US_SSN"):
        for m in _SSN_RE.finditer(text):
            found.append(PiiEntity("US_SSN", m.start(), m.end(), m.group(0), 0.98))

    if _want("PHONE_NUMBER"):
        for m in _PHONE_RE.finditer(text):
            found.append(PiiEntity("PHONE_NUMBER", m.start(), m.end(), m.group(0), 0.92))

    if _want("IP_ADDRESS"):
        for m in _IPV4_RE.finditer(text):
            found.append(PiiEntity("IP_ADDRESS", m.start(), m.end(), m.group(0), 0.90))

    if _want("CREDIT_CARD"):
        for m in _CC_RE.finditer(text):
            raw = m.group(0).strip(" -")
            digits = re.sub(r"[ -]", "", raw)
            if luhn_valid(digits):
                adj_start = text.find(raw, m.start(), m.end())
                if adj_start >= 0:
                    found.append(
                        PiiEntity("CREDIT_CARD", adj_start, adj_start + len(raw), raw, 0.99)
                    )

    return _merge_pii_spans(found)


def _merge_pii_spans(items: list[PiiEntity]) -> list[PiiEntity]:
    if not items:
        return []
    ordered = sorted(items, key=lambda e: (e.start, -e.score, -(e.end - e.start)))
    merged: list[PiiEntity] = []
    for item in ordered:
        if not merged or item.start >= merged[-1].end:
            merged.append(item)
    return merged


class PiiDetector:
    """Combines regex PII detection with optional Presidio NER via MLWorkerPool."""

    def __init__(self, ml_pool: MLWorkerPool | None = None) -> None:
        self._ml_pool = ml_pool

    async def detect(
        self,
        text: str,
        *,
        entities: list[str] | None = None,
        use_presidio: bool = False,
    ) -> list[PiiEntity]:
        allowed = set(entities) if entities else None
        found = scan_pii_regex(text, allowed_entities=allowed)

        if use_presidio and self._ml_pool is not None and text:
            target_entities = entities or [
                "EMAIL_ADDRESS",
                "PHONE_NUMBER",
                "US_SSN",
                "CREDIT_CARD",
                "PERSON",
            ]
            presidio_raw = await self._ml_pool.detect_pii_presidio(text, target_entities)
            if presidio_raw:
                for item in presidio_raw:
                    start = int(item["start"])
                    end = int(item["end"])
                    found.append(
                        PiiEntity(
                            entity_type=str(item["entity_type"]),
                            start=start,
                            end=end,
                            value=text[start:end],
                            score=float(item.get("score", 0.75)),
                        )
                    )
                found = _merge_pii_spans(found)

        return found


def tokenize_pii(
    text: str,
    entities: list[PiiEntity],
    vault: EphemeralPiiVault,
) -> str:
    """Replace detected PII spans with deterministic vault placeholders (<EMAIL_1>)."""
    if not entities:
        return text
    pieces: list[str] = []
    cursor = 0
    for ent in entities:
        pieces.append(text[cursor : ent.start])
        pieces.append(vault.tokenize(ent.entity_type, ent.value))
        cursor = ent.end
    pieces.append(text[cursor:])
    return "".join(pieces)
