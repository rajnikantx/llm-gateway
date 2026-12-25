# LLM Gateway

[![CI](https://github.com/rajnikantx/llm-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/rajnikantx/llm-gateway/actions/workflows/ci.yml)
![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-Async%20HTTP%2F2-009688?logo=fastapi&logoColor=white)
![PostgreSQL + pgvector](https://img.shields.io/badge/PostgreSQL%2016-pgvector%20HNSW-4169E1?logo=postgresql&logoColor=white)
![Redis Lua](https://img.shields.io/badge/Redis%207-Atomic%20Lua-DC382D?logo=redis&logoColor=white)
![React + TypeScript](https://img.shields.io/badge/React%20%2B%20TypeScript-Operations%20Console-61DAFB?logo=react&logoColor=black)

A production-grade, **OpenAI-compatible Multi-Provider LLM API Gateway** built with **Python (FastAPI)**, **Redis (Lua)**, **PostgreSQL (`pgvector`)**, and a **React + TypeScript Operations Console**.

Applications swap only `base_url` and `api_key` in any OpenAI SDK to route across **OpenAI, Anthropic, Google Gemini, Groq, and local vLLM/Ollama** — gaining encrypted BYOK credential isolation, scoped virtual keys, atomic RPM/TPM/USD budgets, two-tier semantic caching, bidirectional PII/prompt-injection guardrails, and pre-first-token SSE failover with **zero client code changes**.

> **Live Cloud Deployment (`$0/mo` Stack — Neon PostgreSQL + Render):**
> - **SaaS Operations Console & Live Playground:** https://llm-gateway-ui-qsgc.onrender.com
> - **OpenAI-Compatible Data Plane (`base_url`):** `https://llm-gateway-api-zlm3.onrender.com/v1`
> - **Interactive Swagger API Docs:** https://llm-gateway-api-zlm3.onrender.com/docs
> - **Health & Readiness Probe:** https://llm-gateway-api-zlm3.onrender.com/health/ready

---

## The Problem Solved

Teams integrating LLMs in production run into five recurring infrastructure bottlenecks:
1. **Provider Lock-In & Outages:** Every LLM vendor exposes different APIs, streaming formats, and failure modes.
2. **Credential Sprawl:** Sharing raw OpenAI/Anthropic API keys across developers and microservices prevents per-app accountability and safe revocation.
3. **Runaway Inference Costs:** Repeated prompts, high-cost flagship models, and unthrottled bursts silently blow up monthly spend.
4. **Data Leakage & Prompt Injection:** Raw prompts can leak customer PII, internal secrets, or fall victim to jailbreak payloads before reaching external vendors.
5. **Zero Visibility:** Raw vendor invoices show one lump sum without per-key latency, cache savings, or redacted audit trails.

**LLM Gateway** centralizes all five behind a single stateless proxy layer and a self-serve multi-tenant Operations Console.

---

## Visual Overview & System Architecture

### End-to-End Workflow & Key Swap

![How LLM Gateway Works](docs/images/how-it-works.jpg)

### Request Pipeline & Infrastructure Architecture

![LLM Gateway — System Architecture](docs/images/system-architecture.png)

---

## Engineering Highlights & Verified SLOs

| Capability | Architectural Implementation | Target / Verified Benchmark |
| :--- | :--- | :--- |
| **Unified 5-Provider Proxy & SSE** | Canonical OpenAI-superset IR translating to **OpenAI, Anthropic, Gemini, Groq, and local vLLM/Ollama** over persistent `httpx` HTTP/2 pools (`uvloop` + `orjson`, bounded SSE queues). | **`< 15 ms` P95** proxy overhead at **`500+` concurrent SSE streams** (`< 1%` drops), **`0`** client code rewrites |
| **Two-Tier & Semantic Caching** | Tier-1 **Redis Exact Cache** (all turns) + Tier-2 **PostgreSQL `pgvector` HNSW** (`FastEmbed` 384-d + `hnsw.iterative_scan`, single-turn, `>= 0.96` cosine sim), strictly `(org_id, model, sys_hash)` scoped. | **`< 10 ms` P95** exact hit · **`< 35 ms` P95** semantic hit (`>= 95%` precision) · **`30–40%`** spend reduction · **`0`** cross-tenant leaks |
| **Atomic Rate Limits & USD Caps** | Single-RTT **Redis Lua (`EVALSHA`)** sliding-window RPM, token-bucket TPM (`tiktoken` pre-flight estimate + post-flight reconcile), and integer micro-dollar daily/monthly USD caps (`80%` alert, `100%` `429`). | **`< 2 ms` P95** Lua execution · **`0`** race-condition overruns · **`< 2%`** billing variance |
| **Bidirectional Guardrails** | Regex/Luhn/entropy secret scanner, **Microsoft Presidio PII** + `AES-256-GCM` ephemeral vault (`<EMAIL_1>`), **quantized INT8 ONNX DeBERTa** prompt-injection classifier in an isolated `ProcessPoolExecutor`, and `64–128` char **rolling-window SSE output scanner**. | **`>= 95%`** PII/secret recall (`< 2%` FP) · **`>= 90%`** prompt-injection block rate in **`< 30 ms` P95** |
| **Intelligent Routing & Failover** | Direct, cost-alias (`fast`, `cheap`, `balanced`), and **EWMA TTFT** latency routing backed by **shared Redis circuit breakers** (`CLOSED` → `OPEN` → `HALF_OPEN`) and **pre-first-token SSE failover**. | **`>= 99.5%`** availability under **`20%`** provider outages · **`20–35%`** P95 TTFT reduction · **`25%+`** alias cost savings |
| **Multi-Tenant SaaS Auth & BYOK** | Self-serve Email/Password (`PBKDF2-SHA256` + `HS256` JWT) Admin Console, **`AES-256-GCM`** encrypted per-org BYOK provider credentials, and **`HMAC-SHA256`** scoped virtual keys (`lgw_live_*`) with O(1) Redis lookups & instant revocation. | Strict **`org_id`** tenant isolation · Instant key rotation/revocation · Raw provider keys never leave server |
| **Observability & Operations Console** | Multiprocess **Prometheus** `/metrics`, **OpenTelemetry** per-layer spans, **Grafana** dashboards, non-blocking batched **PostgreSQL** audit logs, and a **React + TypeScript** Dashboard (Dark/Light themes, 7 tabs + **Live Playground**). | **`100%`** request attribution by virtual key · **`< 0.1 ms`** async audit enqueue overhead |

---

## Drop-In Integration

Any OpenAI SDK works out of the box — point `base_url` to the gateway and pass a scoped `lgw_live_*` virtual key:

```python
from openai import OpenAI

client = OpenAI(
    base_url="https://llm-gateway-api-zlm3.onrender.com/v1",
    api_key="lgw_live_9a4f...",  # Scoped virtual key; real provider keys stay encrypted on server
)

stream = client.chat.completions.create(
    model="fast",  # Supports aliases ("fast", "cheap") or direct models ("gpt-4o", "claude-3-5-sonnet-latest", "gemini-2.0-flash")
    messages=[{"role": "user", "content": "Explain Redis Lua scripts in 3 bullets."}],
    stream=True,
)
```

<details>
<summary><strong>Inspecting Per-Request Telemetry Headers &amp; Quotas (Python &amp; curl)</strong></summary>

Every `/v1/chat/completions` and `/v1/embeddings` response attaches `X-Gateway-*` and `X-RateLimit-*` telemetry headers (and final SSE chunks include an `x_gateway` usage/latency payload):

```python
raw = client.chat.completions.with_raw_response.create(
    model="gpt-4o-mini",
    messages=[{"role": "user", "content": "Explain Redis Lua scripts in 2 bullets."}],
)

print("Provider:     ", raw.headers.get("X-Gateway-Provider"))
print("Model:        ", raw.headers.get("X-Gateway-Model"))
print("Cache Status: ", raw.headers.get("X-Gateway-Cache-Status"))       # HIT_EXACT | HIT_SEMANTIC | MISS | BYPASS
print("Latency (ms): ", raw.headers.get("X-Gateway-Latency-Ms"))
print("Cost (USD):   ", raw.headers.get("X-Gateway-Cost-USD"))
print("Tokens:       ", raw.headers.get("X-Gateway-Tokens-Total"))
print("Fallbacks:    ", raw.headers.get("X-Gateway-Fallback-Count"))
print("Guardrail:    ", raw.headers.get("X-Gateway-Guardrail-Action"))   # REDACTED | BLOCKED (if triggered)
print("RPM Remaining:", raw.headers.get("X-RateLimit-Remaining-Requests"))
print("TPM Remaining:", raw.headers.get("X-RateLimit-Remaining-Tokens"))
```

```bash
curl -i https://llm-gateway-api-zlm3.onrender.com/v1/chat/completions \
  -H "Authorization: Bearer lgw_live_9a4f..." \
  -H "Content-Type: application/json" \
  -d '{"model":"gpt-4o-mini","messages":[{"role":"user","content":"Hello"}]}'
```

</details>

---

## Tech Stack

| Layer | Technologies |
| :--- | :--- |
| **Backend & Proxy** | Python 3.12+, FastAPI, Uvicorn (`uvloop`), Pydantic v2, `httpx` (HTTP/2), `orjson`, SQLAlchemy 2.0, Alembic |
| **ML & Guardrails** | ONNX Runtime (INT8 DeBERTa), FastEmbed (`bge-small-en-v1.5`), Microsoft Presidio, `tiktoken`, `ProcessPoolExecutor` |
| **Data & State** | PostgreSQL 16 (`pgvector` HNSW, monthly range partitions), Redis 7 / Valkey (atomic Lua scripts) |
| **Frontend Console** | React, TypeScript, Vite, Tailwind CSS, Recharts (Overview, Provider Keys, Virtual Keys, Playground, Routing, Guardrails, Audit Logs) |
| **Observability** | Prometheus (multiprocess), Grafana, OpenTelemetry (OTLP), `structlog` JSON |
| **Testing & DevOps** | `pytest` (50 unit/integration tests), `ruff`, `mypy`, `k6`, `Locust`, Docker Compose, Caddy, Render, Neon, GitHub Actions CI |

---

## Quickstart & Verification

### 1. Local Development

```bash
# Start Postgres (pgvector), Redis 7, Prometheus, Grafana & OTel
docker compose up -d

# Install backend & apply database migrations
pip install -e ".[dev]"
cp .env.example .env
alembic upgrade head

# Run FastAPI Gateway (:8000) and React Operations Console (:5173)
uvicorn gateway.main:app --reload --port 8000
npm --prefix frontend install && npm --prefix frontend run dev
```

### 2. Production Deployment

- **Cloud (`$0/mo`):** Provision a free **Neon** (or Supabase) PostgreSQL 16 database and deploy [`render.yaml`](render.yaml) as a Render Blueprint (auto-provisions Redis, Dockerized FastAPI with auto-migrations, and Static React Console).
- **Self-Hosted VPS (Docker Compose + Caddy Auto-HTTPS):**
  ```bash
  npm --prefix frontend ci && npm --prefix frontend run build
  docker compose -f docker-compose.prod.yml run --rm gateway alembic upgrade head
  docker compose -f docker-compose.prod.yml up -d --build
  ```

### 3. Automated Quality, Load & Chaos Tests

```bash
# Static analysis, strict typing, 50 automated unit tests & frontend build
ruff check src tests scripts alembic
mypy src
pytest tests/unit -v
npm --prefix frontend run build

# Load & chaos benchmarking (zero-cost mock upstream on :9001)
MOCK_FAULT_RATE=0.20 MOCK_LATENCY_MS=10 uvicorn scripts.mock_upstream_server:app --port 9001
k6 run -e BASE_URL=http://localhost:8000 -e API_KEY=lgw_live_xxx tests/load/k6_sse_streaming.js
k6 run -e BASE_URL=http://localhost:8000 -e API_KEY=lgw_live_xxx tests/load/k6_cache_hits.js
API_KEY=lgw_live_xxx locust -f tests/load/locust_chaos.py --host=http://localhost:8000 --headless -u 40 -r 10 -t 60s
```

---

## Engineering Documentation

In-depth system design, native Mermaid diagrams, tradeoffs, and verification scorecards live in [`docs/`](docs/):

- **[High-Level Design (HLD)](docs/hld.md)** — 9-layer request lifecycle sequence diagrams, SSE failover flows, process topology, tenant isolation, and failure degradation modes.
- **[Low-Level Design (LLD)](docs/lld.md)** — Repository & folder structure, PostgreSQL + `pgvector` ER schema, Redis keyspace & atomic Lua scripts, 5-provider IR translation, two-tier caching, and rolling-window SSE guardrails.
- **[Architecture Decisions & Tradeoffs (ADRs)](docs/decisions-and-tradeoffs.md)** — `ADR-01` through `ADR-15` (why every core design decision was made + tradeoffs) and technical risk register.
- **[SLO Verification & Benchmark Report](docs/slo-report.md)** — Full 11-SLO automated scorecard and reproducible load/chaos testing commands.
