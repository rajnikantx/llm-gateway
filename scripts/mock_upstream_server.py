"""Fast fault-injecting mock OpenAI-compatible upstream server for k6 & Locust benchmarks.

Usage:
    uvicorn scripts.mock_upstream_server:app --port 9001
    MOCK_FAULT_RATE=0.20 MOCK_LATENCY_MS=15 uvicorn scripts.mock_upstream_server:app --port 9001
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI(title="Mock LLM Upstream (Fault Injector)")

FAULT_RATE = float(os.environ.get("MOCK_FAULT_RATE", "0.0"))
LATENCY_MS = float(os.environ.get("MOCK_LATENCY_MS", "5.0"))


@app.post("/v1/chat/completions")
async def mock_chat(payload: dict[str, Any]) -> Any:
    if LATENCY_MS > 0:
        await asyncio.sleep(LATENCY_MS / 1000.0)

    if FAULT_RATE > 0 and random.random() < FAULT_RATE:
        return JSONResponse(
            status_code=503,
            content={"error": {"message": "Simulated upstream 503 outage", "type": "server_error"}},
        )

    model = str(payload.get("model", "mock-model"))
    cid = f"chatcmpl-mock-{uuid.uuid4().hex[:8]}"
    now = int(time.time())

    if payload.get("stream"):

        async def _gen() -> AsyncIterator[bytes]:
            for tok in ("Hello ", "from ", "fast ", "mock ", "upstream!"):
                chunk = {
                    "id": cid,
                    "object": "chat.completion.chunk",
                    "created": now,
                    "model": model,
                    "choices": [{"index": 0, "delta": {"content": tok}}],
                }
                yield f"data: {json.dumps(chunk)}\n\n".encode()
            done_chunk = {
                "id": cid,
                "object": "chat.completion.chunk",
                "created": now,
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
            }
            yield f"data: {json.dumps(done_chunk)}\n\n".encode()
            yield b"data: [DONE]\n\n"

        return StreamingResponse(_gen(), media_type="text/event-stream")

    return {
        "id": cid,
        "object": "chat.completion",
        "created": now,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "Hello from fast mock upstream!"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
    }
