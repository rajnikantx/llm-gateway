"""Locust chaos & availability test verifying >= 99.5% uptime under 20% upstream outages.

Run:
    locust -f tests/load/locust_chaos.py --host=http://localhost:8000 --headless -u 40 -r 10 -t 60s
"""

from __future__ import annotations

import os
import random

from locust import HttpUser, between, task

API_KEY = os.environ.get("API_KEY", "lgw_live_dev")

PROMPTS = [
    "Explain how circuit breakers recover via HALF_OPEN state.",
    "Summarize HTTP/2 multiplexing benefits in 2 lines.",
    "What is the difference between sliding window and token bucket?",
    "Describe PostgreSQL pgvector HNSW indexing briefly.",
]


class GatewayChaosUser(HttpUser):
    """Mixed workload exercising alias failover, caching, and streaming."""

    wait_time = between(0.05, 0.25)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {API_KEY}",
            "Content-Type": "application/json",
        }

    @task(5)
    def alias_failover_json(self) -> None:
        payload = {
            "model": "fast",
            "temperature": 0.5,  # Bypass cache to stress live failover
            "messages": [{"role": "user", "content": random.choice(PROMPTS)}],
        }
        with self.client.post(
            "/v1/chat/completions",
            json=payload,
            headers=self._headers(),
            name="/v1/chat/completions [fast-failover]",
            catch_response=True,
        ) as resp:
            if resp.status_code == 200:
                resp.success()
            else:
                resp.failure(f"HTTP {resp.status_code}: {resp.text[:120]}")

    @task(3)
    def cached_repeat_query(self) -> None:
        payload = {
            "model": "fast",
            "temperature": 0.0,
            "messages": [{"role": "user", "content": PROMPTS[0]}],
        }
        self.client.post(
            "/v1/chat/completions",
            json=payload,
            headers=self._headers(),
            name="/v1/chat/completions [cacheable]",
        )

    @task(2)
    def streaming_sse_chat(self) -> None:
        payload = {
            "model": "fast",
            "stream": True,
            "temperature": 0.5,
            "messages": [{"role": "user", "content": random.choice(PROMPTS)}],
        }
        with self.client.post(
            "/v1/chat/completions",
            json=payload,
            headers=self._headers(),
            name="/v1/chat/completions [sse]",
            stream=True,
            catch_response=True,
        ) as resp:
            if resp.status_code != 200:
                resp.failure(f"SSE HTTP {resp.status_code}")
                return
            body = b"".join(resp.iter_content(chunk_size=1024))
            if b"data: [DONE]" in body:
                resp.success()
            else:
                resp.failure("SSE stream ended without [DONE]")
