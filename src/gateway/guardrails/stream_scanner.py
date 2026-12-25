"""Rolling-window overlap SSE output guardrail & PII placeholder rehydrator."""

from __future__ import annotations

import re
from dataclasses import dataclass

from gateway.guardrails.pii import scan_pii_regex
from gateway.guardrails.secrets import redact_secrets, scan_secrets
from gateway.guardrails.vault import EphemeralPiiVault

# Triggers dynamic holdback expansion up to MAX_HOLD_CHARS when seen near the tail
_PARTIAL_BOUNDARY_RE = re.compile(
    r"(?:<[A-Z0-9_]*|sk-[A-Za-z0-9_-]*|sk_(?:live|test)_[A-Za-z0-9]*|"
    r"AKIA[0-9A-Z]*|ASIA[0-9A-Z]*|gh[pousr]_[A-Za-z0-9]*|eyJ[A-Za-z0-9._-]*|"
    r"lgw_(?:live|admin)_[A-Za-z0-9_-]*|AIza[0-9A-Za-z_-]*|-----BEGIN[A-Z0-9 ]*)$"
)


@dataclass(frozen=True)
class StreamScanOutput:
    """Result returned for every SSE text delta or final stream flush."""

    emit_text: str
    blocked: bool = False
    block_reason: str | None = None
    triggered_categories: tuple[str, ...] = ()


class RollingStreamGuardrail:
    """Holds a trailing overlap window (64-128 chars) so split-chunk secrets & placeholders are caught."""

    def __init__(
        self,
        *,
        secrets_mode: str = "REDACT",
        pii_mode: str = "REDACT",
        pii_entities: list[str] | None = None,
        output_scan_enabled: bool = True,
        rehydrate_pii: bool = False,
        vault: EphemeralPiiVault | None = None,
        hold_chars: int = 64,
        max_hold_chars: int = 128,
    ) -> None:
        self._secrets_mode = secrets_mode
        self._pii_mode = pii_mode
        self._pii_entities = set(pii_entities) if pii_entities else None
        self._output_scan_enabled = output_scan_enabled
        self._rehydrate_pii = rehydrate_pii
        self._vault = vault
        self._hold_chars = hold_chars
        self._max_hold_chars = max_hold_chars
        self._pending: str = ""
        self.events: list[str] = []

    def _scan_and_transform(self, text: str) -> tuple[str, bool, str | None, list[str]]:
        if not text:
            return "", False, None, []

        triggered: list[str] = []
        current = text

        if self._output_scan_enabled:
            # 1. Secret scan
            if self._secrets_mode != "OFF":
                secret_matches = scan_secrets(current)
                if secret_matches:
                    cats = [m.category for m in secret_matches]
                    triggered.extend(cats)
                    if self._secrets_mode == "BLOCK":
                        return "", True, f"Output blocked due to secret leak ({cats[0]}).", triggered
                    if self._secrets_mode == "REDACT":
                        current, _ = redact_secrets(current)

            # 2. PII scan on model output (before rehydrating legitimate user vault tokens!)
            if self._pii_mode != "OFF":
                pii_matches = scan_pii_regex(current, allowed_entities=self._pii_entities)
                if pii_matches:
                    cats = [e.entity_type for e in pii_matches]
                    triggered.extend(cats)
                    if self._pii_mode == "BLOCK":
                        return "", True, f"Output blocked due to PII leak ({cats[0]}).", triggered
                    if self._pii_mode == "REDACT":
                        pieces: list[str] = []
                        cursor = 0
                        for ent in pii_matches:
                            pieces.append(current[cursor : ent.start])
                            pieces.append(f"[REDACTED_{ent.entity_type}]")
                            cursor = ent.end
                        pieces.append(current[cursor:])
                        current = "".join(pieces)

        # 3. Optional PII rehydration for legitimate user-owned <ENTITY_N> placeholders
        if self._rehydrate_pii and self._vault is not None and self._vault.has_entries:
            current = self._vault.rehydrate(current)

        return current, False, None, triggered

    def _compute_holdback(self, buf: str) -> int:
        if not self._output_scan_enabled and not (
            self._rehydrate_pii and self._vault is not None and self._vault.has_entries
        ):
            return 0
        hold = self._hold_chars
        if _PARTIAL_BOUNDARY_RE.search(buf):
            hold = self._max_hold_chars
        # Never split inside an unclosed '<ENTITY_...' placeholder
        last_lt = buf.rfind("<")
        if last_lt >= 0 and ">" not in buf[last_lt:]:
            hold = max(hold, len(buf) - last_lt)
        return min(len(buf), hold)

    def process_delta(self, delta: str) -> StreamScanOutput:
        """Ingest one SSE text delta, scan overlap window, and emit only the verified safe prefix."""
        if not delta:
            return StreamScanOutput(emit_text="")

        self._pending += delta
        hold = self._compute_holdback(self._pending)
        if len(self._pending) <= hold:
            # Wait for more characters before emitting so split tokens stay whole
            # Still run immediate BLOCK check on complete secrets already in buffer
            if self._output_scan_enabled and self._secrets_mode == "BLOCK":
                matches = scan_secrets(self._pending)
                if matches:
                    self._pending = ""
                    cat = matches[0].category
                    self.events.append(f"output_block:{cat}")
                    return StreamScanOutput(
                        emit_text="",
                        blocked=True,
                        block_reason=f"Output blocked due to secret leak ({cat}).",
                        triggered_categories=(cat,),
                    )
            return StreamScanOutput(emit_text="")

        # Scan full pending buffer so matches spanning the split boundary are caught cleanly
        transformed, blocked, reason, triggered = self._scan_and_transform(self._pending)
        if triggered:
            self.events.extend(triggered)
        if blocked:
            self._pending = ""
            return StreamScanOutput(
                emit_text="",
                blocked=True,
                block_reason=reason,
                triggered_categories=tuple(triggered),
            )

        post_hold = self._compute_holdback(transformed)
        if len(transformed) <= post_hold:
            self._pending = transformed
            return StreamScanOutput(emit_text="", triggered_categories=tuple(triggered))

        split_at = len(transformed) - post_hold
        emit_now = transformed[:split_at]
        self._pending = transformed[split_at:]
        return StreamScanOutput(emit_text=emit_now, triggered_categories=tuple(triggered))

    def flush(self) -> StreamScanOutput:
        """Scan, rehydrate, and flush any remaining trailing buffer on stream [DONE]."""
        if not self._pending:
            return StreamScanOutput(emit_text="")
        remaining = self._pending
        self._pending = ""
        transformed, blocked, reason, triggered = self._scan_and_transform(remaining)
        if triggered:
            self.events.extend(triggered)
        if blocked:
            return StreamScanOutput(
                emit_text="",
                blocked=True,
                block_reason=reason,
                triggered_categories=tuple(triggered),
            )
        return StreamScanOutput(emit_text=transformed, triggered_categories=tuple(triggered))
