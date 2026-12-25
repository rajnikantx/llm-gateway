"""Pre-flight token estimation powered by tiktoken with resilient offline fallback."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

import tiktoken

from gateway.providers.base import CanonicalChatRequest, CanonicalEmbeddingRequest


@dataclass(frozen=True)
class TokenEstimate:
    """Pre-flight token reservation breakdown."""

    prompt_tokens: int
    reserved_output_tokens: int

    @property
    def total_reserved_tokens(self) -> int:
        return self.prompt_tokens + self.reserved_output_tokens


class TokenEstimator:
    """Fast pre-flight token estimator for chat completions and embeddings."""

    def __init__(
        self,
        *,
        default_output_reserve: int = 512,
        max_output_reserve: int = 2048,
    ) -> None:
        self._default_output_reserve = default_output_reserve
        self._max_output_reserve = max_output_reserve
        self._encoders: dict[str, Any] = {}
        self._tiktoken_offline = False

    def _get_encoder(self, model_name: str) -> Any | None:
        if self._tiktoken_offline:
            return None
        encoding_name = "o200k_base" if model_name.startswith(("gpt-4o", "gpt-4.1", "o1", "o3", "o4")) else "cl100k_base"
        cached = self._encoders.get(encoding_name)
        if cached is not None:
            return cached
        try:
            enc = tiktoken.get_encoding(encoding_name)
            self._encoders[encoding_name] = enc
            return enc
        except Exception:
            # Airgapped environment without cached BPE file -> deterministic fallback
            self._tiktoken_offline = True
            return None

    def count_text_tokens(self, text: str, *, model_name: str = "gpt-4o") -> int:
        if not text:
            return 0
        enc = self._get_encoder(model_name)
        if enc is not None:
            return len(enc.encode(text, disallowed_special=()))
        # Conservative char-based fallback (~3.8 chars/token)
        return max(1, math.ceil(len(text) / 3.8))

    def estimate_chat_request(
        self,
        req: CanonicalChatRequest,
        *,
        model_name: str | None = None,
    ) -> TokenEstimate:
        target_model = model_name or req.model
        prompt_tokens = 3  # Assistant reply priming tokens

        for msg in req.messages:
            prompt_tokens += 4  # Message framing overhead
            prompt_tokens += self.count_text_tokens(msg.role, model_name=target_model)
            prompt_tokens += self.count_text_tokens(msg.text_content(), model_name=target_model)
            if msg.name:
                prompt_tokens += self.count_text_tokens(msg.name, model_name=target_model)
            if msg.tool_calls:
                for tc in msg.tool_calls:
                    prompt_tokens += 4
                    prompt_tokens += self.count_text_tokens(tc.function.name, model_name=target_model)
                    prompt_tokens += self.count_text_tokens(
                        tc.function.arguments, model_name=target_model
                    )

        if req.tools:
            tools_blob = json.dumps([t.model_dump(exclude_none=True) for t in req.tools])
            prompt_tokens += self.count_text_tokens(tools_blob, model_name=target_model)

        if req.response_format and req.response_format.json_schema:
            schema_blob = json.dumps(req.response_format.json_schema)
            prompt_tokens += self.count_text_tokens(schema_blob, model_name=target_model)

        requested_max = req.effective_max_tokens()
        if requested_max is not None:
            reserved_output = min(requested_max, self._max_output_reserve)
        else:
            reserved_output = self._default_output_reserve

        return TokenEstimate(
            prompt_tokens=max(1, prompt_tokens),
            reserved_output_tokens=max(0, reserved_output),
        )

    def estimate_embedding_request(
        self,
        req: CanonicalEmbeddingRequest,
        *,
        model_name: str | None = None,
    ) -> TokenEstimate:
        target_model = model_name or req.model
        total = sum(
            max(1, self.count_text_tokens(text, model_name=target_model))
            for text in req.input_list()
        )
        return TokenEstimate(prompt_tokens=max(1, total), reserved_output_tokens=0)
