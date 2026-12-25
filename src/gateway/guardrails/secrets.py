"""Compiled regex, Luhn credit-card, and Shannon-entropy secret scanner (< 1 ms)."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class SecretMatch:
    category: str
    start: int
    end: int
    value: str


_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("PEM_PRIVATE_KEY", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z0-9 ]*PRIVATE KEY-----")),
    ("ANTHROPIC_API_KEY", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("OPENAI_API_KEY", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}\b")),
    ("AWS_ACCESS_KEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GITHUB_TOKEN", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("STRIPE_SECRET_KEY", re.compile(r"\bsk_(?:live|test)_[A-Za-z0-9]{16,}\b")),
    ("GATEWAY_VIRTUAL_KEY", re.compile(r"\blgw_(?:live|admin)_[A-Za-z0-9_-]{16,}\b")),
    ("GOOGLE_API_KEY", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    (
        "JWT_TOKEN",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    ),
)

_CREDIT_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_ENTROPY_ASSIGN_RE = re.compile(
    r"(?i)(?:api[_-]?key|secret|token|password|passwd|bearer|access[_-]?key)\s*[:=]\s*['\"]?([A-Za-z0-9+/=_-]{24,})['\"]?"
)


def luhn_valid(digits: str) -> bool:
    """Validate candidate credit card digit string via the Luhn checksum."""
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    # Reject trivial repeating sequences like 0000000000000000
    if len(set(digits)) == 1:
        return False
    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        n = ord(ch) - 48
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def shannon_entropy(value: str) -> float:
    """Compute Shannon entropy (bits per character) of a string."""
    if not value:
        return 0.0
    counts: dict[str, int] = {}
    for ch in value:
        counts[ch] = counts.get(ch, 0) + 1
    length = len(value)
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def _merge_overlapping(matches: list[SecretMatch]) -> list[SecretMatch]:
    if not matches:
        return []
    ordered = sorted(matches, key=lambda m: (m.start, -(m.end - m.start)))
    merged: list[SecretMatch] = []
    for item in ordered:
        if not merged or item.start >= merged[-1].end:
            merged.append(item)
    return merged


def scan_secrets(text: str) -> list[SecretMatch]:
    """Scan text for API keys, JWTs, PEM keys, Luhn-valid credit cards, and high-entropy secrets."""
    if not text:
        return []

    found: list[SecretMatch] = []

    for category, pattern in _SECRET_PATTERNS:
        for m in pattern.finditer(text):
            found.append(SecretMatch(category=category, start=m.start(), end=m.end(), value=m.group(0)))

    for m in _CREDIT_CARD_RE.finditer(text):
        raw = m.group(0).strip(" -")
        digits = re.sub(r"[ -]", "", raw)
        if luhn_valid(digits):
            # Adjust exact start/end excluding trailing delimiter
            adj_start = text.find(raw, m.start(), m.end())
            if adj_start >= 0:
                found.append(
                    SecretMatch(
                        category="CREDIT_CARD",
                        start=adj_start,
                        end=adj_start + len(raw),
                        value=raw,
                    )
                )

    for m in _ENTROPY_ASSIGN_RE.finditer(text):
        candidate = m.group(1)
        if shannon_entropy(candidate) >= 4.2:
            found.append(
                SecretMatch(
                    category="HIGH_ENTROPY_SECRET",
                    start=m.start(1),
                    end=m.end(1),
                    value=candidate,
                )
            )

    return _merge_overlapping(found)


def redact_secrets(text: str) -> tuple[str, list[SecretMatch]]:
    """Replace all detected secrets with category-tagged redaction placeholders."""
    matches = scan_secrets(text)
    if not matches:
        return text, []

    pieces: list[str] = []
    cursor = 0
    for m in matches:
        pieces.append(text[cursor : m.start])
        pieces.append(f"[REDACTED_{m.category}]")
        cursor = m.end
    pieces.append(text[cursor:])
    return "".join(pieces), matches
