"""Cryptographic virtual API key generation and HMAC-SHA256 hashing."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Literal

KeyKind = Literal["live", "admin"]

_PREFIX_MAP: dict[KeyKind, str] = {
    "live": "lgw_live_",
    "admin": "lgw_admin_",
}


def generate_virtual_key(kind: KeyKind = "live") -> tuple[str, str]:
    """Generate a high-entropy virtual key and its safe display prefix.

    Returns:
        (raw_key, key_prefix) where raw_key is shown once to the caller.
    """
    prefix = _PREFIX_MAP[kind]
    token = secrets.token_urlsafe(32)
    raw_key = f"{prefix}{token}"
    display_prefix = raw_key[: len(prefix) + 8]
    return raw_key, display_prefix


def hash_virtual_key(raw_key: str, pepper: str) -> str:
    """Compute hex-encoded HMAC-SHA256 digest using the server-side pepper."""
    return hmac.new(
        pepper.encode("utf-8"),
        raw_key.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify_virtual_key_hash(raw_key: str, expected_hash: str, pepper: str) -> bool:
    """Constant-time verification of a raw virtual key against its stored digest."""
    computed = hash_virtual_key(raw_key, pepper)
    return hmac.compare_digest(computed, expected_hash)
