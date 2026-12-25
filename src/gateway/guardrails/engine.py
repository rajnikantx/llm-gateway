"""Per-tenant Input & Output Guardrail Orchestrator (Layer 4 & Layer 8)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from gateway.api.errors import GuardrailViolationError
from gateway.config import Settings
from gateway.core.context import TenantContext
from gateway.core.redis_client import RedisManager
from gateway.db.models import GuardrailPolicy
from gateway.db.session import DatabaseManager
from gateway.guardrails.injection import PromptInjectionDetector
from gateway.guardrails.pii import PiiDetector, scan_pii_regex, tokenize_pii
from gateway.guardrails.secrets import redact_secrets, scan_secrets
from gateway.guardrails.stream_scanner import RollingStreamGuardrail
from gateway.guardrails.vault import EphemeralPiiVault
from gateway.providers.base import (
    CanonicalChatRequest,
    CanonicalChatResponse,
    ChatCompletionChoice,
    ChatMessage,
    ToolCall,
    ToolCallFunction,
)
from gateway.workers.ml_pool import MLWorkerPool

GuardMode = Literal["OFF", "LOG_ONLY", "REDACT", "BLOCK"]
InjectionMode = Literal["OFF", "LOG_ONLY", "BLOCK"]


class EffectiveGuardrailPolicy(BaseModel):
    """Resolved per-request guardrail policy."""

    secrets_mode: GuardMode = "REDACT"
    pii_mode: GuardMode = "REDACT"
    pii_entities: list[str] = Field(
        default_factory=lambda: ["EMAIL_ADDRESS", "PHONE_NUMBER", "US_SSN", "CREDIT_CARD", "PERSON"]
    )
    rehydrate_pii: bool = False
    injection_mode: InjectionMode = "BLOCK"
    injection_threshold: float = 0.85
    output_scan_enabled: bool = True
    on_ml_error: Literal["FAIL_OPEN", "FAIL_CLOSED"] = "FAIL_OPEN"


@dataclass
class InputGuardrailResult:
    sanitized_request: CanonicalChatRequest
    policy: EffectiveGuardrailPolicy
    vault: EphemeralPiiVault
    pii_or_secret_detected: bool = False
    action: str | None = None  # None | REDACTED | FLAGGED
    reasons: list[str] = field(default_factory=list)


@dataclass
class OutputGuardrailResult:
    sanitized_response: CanonicalChatResponse
    action: str | None = None  # None | REDACTED | FLAGGED
    reasons: list[str] = field(default_factory=list)


class GuardrailEngine:
    """Runs input & output guardrails enforcing per-tenant BLOCK/REDACT/LOG_ONLY policies."""

    def __init__(
        self,
        settings: Settings,
        db: DatabaseManager,
        redis: RedisManager,
        ml_pool: MLWorkerPool | None = None,
    ) -> None:
        self._settings = settings
        self._db = db
        self._redis = redis
        self.pii_detector = PiiDetector(ml_pool)
        self.injection_detector = PromptInjectionDetector(ml_pool)

    async def load_policy(self, tenant: TenantContext) -> EffectiveGuardrailPolicy:
        """Load tenant's GuardrailPolicy from PostgreSQL if assigned, else return balanced default."""
        if not tenant.guardrail_policy_id or self._db.session_factory is None:
            return EffectiveGuardrailPolicy()
        try:
            policy_uuid = uuid.UUID(tenant.guardrail_policy_id)
            async with self._db.session_factory() as session:
                row = await session.get(GuardrailPolicy, policy_uuid)
            if row is None:
                return EffectiveGuardrailPolicy()
            return EffectiveGuardrailPolicy(
                secrets_mode=row.secrets_mode,
                pii_mode=row.pii_mode,
                pii_entities=list(row.pii_entities or []),
                rehydrate_pii=row.rehydrate_pii,
                injection_mode=row.injection_mode,
                injection_threshold=row.injection_threshold,
                output_scan_enabled=row.output_scan_enabled,
                on_ml_error=row.on_ml_error,
            )
        except Exception:
            return EffectiveGuardrailPolicy()

    async def inspect_input(
        self,
        req: CanonicalChatRequest,
        *,
        tenant: TenantContext,
        request_id: str,
        policy: EffectiveGuardrailPolicy | None = None,
    ) -> InputGuardrailResult:
        """Run Layer 4 input guardrails: secrets, PII vaulting, and prompt-injection detection."""
        active = policy or await self.load_policy(tenant)
        vault = EphemeralPiiVault(
            request_id=request_id,
            encryption_key=self._settings.vault_encryption_key,
            redis=self._redis,
        )

        reasons: list[str] = []
        action: str | None = None
        pii_or_secret_detected = False

        # 1. Prompt-Injection check across user/tool messages
        if active.injection_mode != "OFF":
            user_text = "\n".join(
                m.text_content() for m in req.messages if m.role in ("user", "tool") and m.text_content()
            )
            inj = await self.injection_detector.scan(
                user_text,
                threshold=active.injection_threshold,
                use_onnx=bool(self._settings.enable_onnx_injection),
                on_ml_error=active.on_ml_error,
            )
            if inj.is_injection:
                reasons.append(f"prompt_injection:{','.join(inj.matched_rules) or 'classifier'}")
                if active.injection_mode == "BLOCK":
                    raise GuardrailViolationError(
                        "Request blocked by prompt-injection guardrail policy.",
                        code="prompt_injection_detected",
                    )
                action = "FLAGGED"

        # 2. Secrets & PII scan/redact per message
        new_messages: list[ChatMessage] = []
        for msg in req.messages:
            if not isinstance(msg.content, str) or not msg.content:
                new_messages.append(msg)
                continue

            current_text = msg.content

            if active.secrets_mode != "OFF":
                sec_matches = scan_secrets(current_text)
                if sec_matches:
                    pii_or_secret_detected = True
                    cats = sorted({m.category for m in sec_matches})
                    reasons.extend(f"secret:{c}" for c in cats)
                    if active.secrets_mode == "BLOCK":
                        await vault.destroy()
                        raise GuardrailViolationError(
                            f"Request blocked: sensitive secret detected ({cats[0]}).",
                            code="secret_detected",
                        )
                    if active.secrets_mode == "REDACT":
                        current_text, _ = redact_secrets(current_text)
                        action = "REDACTED"
                    elif action is None:
                        action = "FLAGGED"

            if active.pii_mode != "OFF":
                pii_entities = await self.pii_detector.detect(
                    current_text,
                    entities=active.pii_entities,
                    use_presidio=bool(self._settings.enable_presidio_pii),
                )
                if pii_entities:
                    pii_or_secret_detected = True
                    cats = sorted({e.entity_type for e in pii_entities})
                    reasons.extend(f"pii:{c}" for c in cats)
                    if active.pii_mode == "BLOCK":
                        await vault.destroy()
                        raise GuardrailViolationError(
                            f"Request blocked: PII detected ({cats[0]}).",
                            code="pii_detected",
                        )
                    if active.pii_mode == "REDACT":
                        current_text = tokenize_pii(current_text, pii_entities, vault)
                        action = "REDACTED"
                    elif action is None:
                        action = "FLAGGED"

            if current_text != msg.content:
                new_messages.append(msg.model_copy(update={"content": current_text}))
            else:
                new_messages.append(msg)

        if vault.has_entries:
            await vault.persist()

        sanitized_req = (
            req.model_copy(update={"messages": new_messages})
            if action == "REDACTED"
            else req
        )
        return InputGuardrailResult(
            sanitized_request=sanitized_req,
            policy=active,
            vault=vault,
            pii_or_secret_detected=pii_or_secret_detected,
            action=action,
            reasons=reasons,
        )

    def inspect_output_json(
        self,
        resp: CanonicalChatResponse,
        *,
        policy: EffectiveGuardrailPolicy,
        vault: EphemeralPiiVault,
    ) -> OutputGuardrailResult:
        """Run Layer 8 output guardrails & optional PII rehydration on JSON completion."""
        reasons: list[str] = []
        action: str | None = None
        new_choices: list[ChatCompletionChoice] = []

        def _clean_text(text: str) -> str:
            nonlocal action
            out = text
            if policy.output_scan_enabled:
                if policy.secrets_mode != "OFF":
                    sec = scan_secrets(out)
                    if sec:
                        cats = sorted({m.category for m in sec})
                        reasons.extend(f"output_secret:{c}" for c in cats)
                        if policy.secrets_mode == "BLOCK":
                            raise GuardrailViolationError(
                                f"Response blocked: secret detected in model output ({cats[0]}).",
                                code="output_secret_blocked",
                            )
                        if policy.secrets_mode == "REDACT":
                            out, _ = redact_secrets(out)
                            action = "REDACTED"
                        elif action is None:
                            action = "FLAGGED"

                if policy.pii_mode != "OFF":
                    pii = scan_pii_regex(out, allowed_entities=set(policy.pii_entities))
                    if pii:
                        cats = sorted({e.entity_type for e in pii})
                        reasons.extend(f"output_pii:{c}" for c in cats)
                        if policy.pii_mode == "BLOCK":
                            raise GuardrailViolationError(
                                f"Response blocked: PII detected in model output ({cats[0]}).",
                                code="output_pii_blocked",
                            )
                        if policy.pii_mode == "REDACT":
                            pieces: list[str] = []
                            cur = 0
                            for ent in pii:
                                pieces.append(out[cur : ent.start])
                                pieces.append(f"[REDACTED_{ent.entity_type}]")
                                cur = ent.end
                            pieces.append(out[cur:])
                            out = "".join(pieces)
                            action = "REDACTED"
                        elif action is None:
                            action = "FLAGGED"

            if policy.rehydrate_pii and vault.has_entries:
                out = vault.rehydrate(out)
            return out

        for choice in resp.choices:
            msg = choice.message
            new_content = _clean_text(msg.content) if isinstance(msg.content, str) else msg.content
            new_tools: list[ToolCall] | None = None
            if msg.tool_calls:
                new_tools = [
                    ToolCall(
                        id=tc.id,
                        type=tc.type,
                        function=ToolCallFunction(
                            name=tc.function.name,
                            arguments=_clean_text(tc.function.arguments),
                        ),
                    )
                    for tc in msg.tool_calls
                ]
            new_msg = msg.model_copy(update={"content": new_content, "tool_calls": new_tools})
            new_choices.append(choice.model_copy(update={"message": new_msg}))

        return OutputGuardrailResult(
            sanitized_response=resp.model_copy(update={"choices": new_choices}),
            action=action,
            reasons=reasons,
        )

    def create_stream_scanner(
        self,
        *,
        policy: EffectiveGuardrailPolicy,
        vault: EphemeralPiiVault,
    ) -> RollingStreamGuardrail:
        """Create a per-stream RollingStreamGuardrail for SSE output scanning & rehydration."""
        return RollingStreamGuardrail(
            secrets_mode=policy.secrets_mode,
            pii_mode=policy.pii_mode,
            pii_entities=policy.pii_entities,
            output_scan_enabled=policy.output_scan_enabled,
            rehydrate_pii=policy.rehydrate_pii,
            vault=vault,
        )
