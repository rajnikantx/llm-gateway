"""Pre-fetch ONNX model weights (FastEmbed & DeBERTa) for container builds or offline dev."""

from __future__ import annotations

from gateway.workers.onnx_embedder import DEFAULT_EMBED_MODEL, embed_text_sync


def main() -> None:
    print(f"Downloading / verifying FastEmbed ONNX model: {DEFAULT_EMBED_MODEL}...")
    vec = embed_text_sync("warmup semantic cache model")
    if vec is None:
        print("Skipped FastEmbed (install optional extras with `pip install '.[ml]'`).")
    else:
        print(f"FastEmbed ready (embedding_dim={len(vec)}).")


if __name__ == "__main__":
    main()
