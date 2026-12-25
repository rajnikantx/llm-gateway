"""Deterministic request canonicalization, hashing, and cache eligibility rules."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import orjson

from gateway.providers.base import CanonicalChatRequest

_WHITESPACE_RE = re.compile(r"\s+")


def _normalize_text(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text.strip())


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class CacheEligibility:
    """Computed cacheability decision and scoped hashes for a chat request."""

    eligible: bool
    semantic_eligible: bool
    bypass_reason: str | None
    system_prompt_hash: str
    request_hash: str
    single_turn_prompt: str | None


def evaluate_cacheability(
    req: CanonicalChatRequest,
    *,
    headers: Mapping[str, str],
    pii_detected: bool = False,
) -> CacheEligibility:
    """Evaluate exact & semantic cache eligibility and compute deterministic hashes."""
    # Compute system prompt + tool/response_format scope hash first (always deterministic)
    system_parts = [
        _normalize_text(m.text_content())
        for m in req.messages
        if m.role in ("system", "developer")
    ]
    scope_blob: dict[str, Any] = {
        "system": system_parts,
        "response_format": (
            req.response_format.model_dump(exclude_none=True, mode="json")
            if req.response_format is not None
            else None
        ),
        "tools": (
            [t.model_dump(exclude_none=True, mode="json") for t in req.tools]
            if req.tools
            else None
        ),
        "tool_choice": req.tool_choice,
    }
    sys_hash = _sha256_bytes(orjson.dumps(scope_blob, option=orjson.OPT_SORT_KEYS))

    canonical_req: dict[str, Any] = {
        "model": req.model.strip(),
        "messages": [
            {
                "role": m.role,
                "content": _normalize_text(m.text_content()) if isinstance(m.content, str) else m.content,
                "name": m.name,
                "tool_call_id": m.tool_call_id,
                "tool_calls": (
                    [tc.model_dump(mode="json") for tc in m.tool_calls] if m.tool_calls else None
                ),
            }
            for m in req.messages
        ],
        "temperature": req.temperature,
        "top_p": req.top_p,
        "max_tokens": req.effective_max_tokens(),
        "stop": req.stop,
        "seed": req.seed,
        "response_format": scope_blob["response_format"],
        "tools": scope_blob["tools"],
        "tool_choice": req.tool_choice,
    }
    req_hash = _sha256_bytes(orjson.dumps(canonical_req, option=orjson.OPT_SORT_KEYS))

    # Extract single-turn user prompt (ADR-14: Tier-2 semantic cache is single-turn only)
    non_system = [m for m in req.messages if m.role not in ("system", "developer")]
    single_turn_prompt: str | None = None
    if len(non_system) == 1 and non_system[0].role == "user":
        normalized_user = _normalize_text(non_system[0].text_content())
        if normalized_user:
            single_turn_prompt = normalized_user

    # Check bypass gates
    lowered_headers = {k.lower(): v.lower() for k, v in headers.items()}
    cache_control = lowered_headers.get("cache-control", "")
    gw_cache_hdr = lowered_headers.get("x-gateway-cache", "").strip()

    if pii_detected:
        return CacheEligibility(
            eligible=False,
            semantic_eligible=False,
            bypass_reason="pii_detected",
            system_prompt_hash=sys_hash,
            request_hash=req_hash,
            single_turn_prompt=None,
        )

    if "no-cache" in cache_control or "no-store" in cache_control or gw_cache_hdr == "bypass":
        return CacheEligibility(
            eligible=False,
            semantic_eligible=False,
            bypass_reason="client_bypass",
            system_prompt_hash=sys_hash,
            request_hash=req_hash,
            single_turn_prompt=None,
        )

    if req.n != 1:
        return CacheEligibility(
            eligible=False,
            semantic_eligible=False,
            bypass_reason="multi_choice",
            system_prompt_hash=sys_hash,
            request_hash=req_hash,
            single_turn_prompt=None,
        )

    if req.temperature is not None and req.temperature > 0.2 and gw_cache_hdr != "force":
        return CacheEligibility(
            eligible=False,
            semantic_eligible=False,
            bypass_reason="high_temperature",
            system_prompt_hash=sys_hash,
            request_hash=req_hash,
            single_turn_prompt=None,
        )

    return CacheEligibility(
        eligible=True,
        semantic_eligible=single_turn_prompt is not None,
        bypass_reason=None,
        system_prompt_hash=sys_hash,
        request_hash=req_hash,
        single_turn_prompt=single_turn_prompt,
    )
