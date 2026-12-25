"""Quantized ONNX Runtime DeBERTa prompt-injection classifier with head+tail windowing."""

from __future__ import annotations

import math
from typing import Any

DEFAULT_INJECTION_MODEL = "ProtectAI/deberta-v3-base-prompt-injection-v2"
_ONNX_SESSION: Any = None
_TOKENIZER: Any = None


def _split_head_tail_windows(text: str, max_chars: int = 1200) -> list[str]:
    """Split long prompts into head + tail windows so suffix injections aren't truncated."""
    if len(text) <= max_chars:
        return [text]
    half = max_chars // 2
    return [text[:half], text[-half:]]


def _softmax_positive(logits: list[float]) -> float:
    if len(logits) < 2:
        return 0.0
    m = max(logits)
    exps = [math.exp(v - m) for v in logits]
    denom = sum(exps)
    return exps[1] / denom if denom > 0 else 0.0


def classify_injection_onnx_sync(
    text: str,
    model_path: str | None = None,
) -> float | None:
    """Run quantized ONNX DeBERTa prompt-injection scoring inside an ML worker process.

    Returns probability in [0.0, 1.0] or None when optional ONNX runtime/model is absent.
    """
    global _ONNX_SESSION, _TOKENIZER
    if not text:
        return 0.0
    try:
        import onnxruntime as ort
        from transformers import AutoTokenizer
    except ImportError:
        return None

    try:
        if _ONNX_SESSION is None:
            if not model_path:
                return None
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            opts.inter_op_num_threads = 1
            _ONNX_SESSION = ort.InferenceSession(
                model_path, sess_options=opts, providers=["CPUExecutionProvider"]
            )
            _TOKENIZER = AutoTokenizer.from_pretrained(DEFAULT_INJECTION_MODEL)

        max_prob = 0.0
        for window in _split_head_tail_windows(text):
            encoded = _TOKENIZER(
                window,
                return_tensors="np",
                truncation=True,
                max_length=512,
                padding=True,
            )
            ort_inputs = {
                k: v for k, v in encoded.items() if k in {i.name for i in _ONNX_SESSION.get_inputs()}
            }
            outputs = _ONNX_SESSION.run(None, ort_inputs)
            logits = [float(x) for x in outputs[0][0]]
            max_prob = max(max_prob, _softmax_positive(logits))
        return max_prob
    except Exception:
        return None
