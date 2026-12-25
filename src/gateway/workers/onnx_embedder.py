"""FastEmbed ONNX (BAAI/bge-small-en-v1.5) 384-dim text embedder for worker processes."""

from __future__ import annotations

import math
from typing import Any

_EMBEDDER_INSTANCE: Any = None
DEFAULT_EMBED_MODEL = "BAAI/bge-small-en-v1.5"
EMBEDDING_DIM = 384


def _normalize_vector(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 0.0:
        return vec
    return [v / norm for v in vec]


def embed_text_sync(text: str, model_name: str = DEFAULT_EMBED_MODEL) -> list[float] | None:
    """Compute a unit-normalized 384-dim embedding inside a dedicated ML worker process."""
    global _EMBEDDER_INSTANCE
    try:
        if _EMBEDDER_INSTANCE is None:
            from fastembed import TextEmbedding

            _EMBEDDER_INSTANCE = TextEmbedding(model_name=model_name, threads=2)
        vectors = list(_EMBEDDER_INSTANCE.embed([text]))
        if not vectors:
            return None
        return _normalize_vector([float(x) for x in vectors[0]])
    except ImportError:
        return None
