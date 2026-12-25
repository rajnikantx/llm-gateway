# LLM Gateway

An OpenAI-compatible, multi-provider LLM API gateway built with **Python** and **FastAPI** for unified inference routing, SSE streaming, two-tier semantic caching, distributed rate limiting, guardrails, and real-time cost observability.

## How It Works (Drop-In Usage)

Developers and teams sign up directly in the React Cloud Dashboard (Email + Password), save their own LLM provider API keys (**Encrypted BYOK** with AES-256-GCM), and mint scoped virtual keys (`lgw_live_*`). Apps route requests through the gateway with **zero code rewrites**—simply set `base_url` and `api_key` in any OpenAI SDK:

```python
from openai import OpenAI

client = OpenAI(
    base_url="https://your-gateway-url/v1",  # Gateway Data Plane
    api_key="lgw_live_9a4f...",              # Virtual API key (upstream keys stay server-side)
)

stream = client.chat.completions.create(
    model="fast",  # Or "gpt-4o", "claude-3-5-sonnet", "gemini-2.0-flash", "cheap"
    messages=[{"role": "user", "content": "Explain Redis Lua scripts in 3 bullets."}],
    stream=True,
)
```

Operators manage virtual keys, rate limits, USD budgets, guardrail policies, routing aliases, and live analytics—and test streaming/caching/guardrails interactively—via the **React + TypeScript Admin Dashboard & Live Playground**.

### Admin vs. Developer Roles

- **Admin (Workspace Owner):** Signs up / logs into the **React Dashboard** (Email + Password) to add encrypted BYOK provider keys, mint/rotate/revoke `lgw_live_*` virtual keys, configure guardrails and routing, test prompts in the **Live Playground**, and inspect per-key spend & audit logs (**Overview** & **Audit Logs**).
- **Developer / Application:** Does **not** log into the Dashboard. Simply uses `base_url` + their scoped `lgw_live_*` virtual key in any OpenAI SDK or HTTP client, and receives real-time per-request stats automatically in the response headers (and final SSE chunk for streams).

### Inspecting Per-Request Stats as a Developer

Every `/v1/chat/completions` and `/v1/embeddings` response automatically includes `X-Gateway-*` and `X-RateLimit-*` headers so developers can inspect provider routing, cache hits, latency, cost, and remaining quota directly from their code, terminal, or Postman:

```python
raw = client.chat.completions.with_raw_response.create(
    model="gpt-4o-mini",
    messages=[{"role": "user", "content": "Explain Redis Lua scripts in 2 bullets."}],
)

print("Provider:", raw.headers.get("X-Gateway-Provider"))
print("Model:", raw.headers.get("X-Gateway-Model"))
print("Cache:", raw.headers.get("X-Gateway-Cache-Status"))        # HIT_EXACT | HIT_SEMANTIC | MISS | BYPASS
print("Latency (ms):", raw.headers.get("X-Gateway-Latency-Ms"))
print("Cost (USD):", raw.headers.get("X-Gateway-Cost-USD"))
print("Tokens:", raw.headers.get("X-Gateway-Tokens-Total"))
print("Fallbacks:", raw.headers.get("X-Gateway-Fallback-Count"))
print("Guardrail:", raw.headers.get("X-Gateway-Guardrail-Action")) # REDACTED | BLOCKED (if triggered)
print("RPM Left:", raw.headers.get("X-RateLimit-Remaining-Requests"))
```

Or from the terminal with `curl -i`:

```bash
curl -i https://your-gateway-url/v1/chat/completions \
  -H "Authorization: Bearer lgw_live_9a4f..." \
  -H "Content-Type: application/json" \
  -d '{"model":"gpt-4o-mini","messages":[{"role":"user","content":"Hello"}]}'
```

For streaming (`stream=True`), the initial HTTP headers report `X-Gateway-Provider`, `X-Gateway-Model`, `X-Gateway-Cache-Status`, and `X-Gateway-Fallback-Count`, while the final SSE chunk includes an `x_gateway` metadata object with `ttft_ms`, `latency_ms`, `cost_usd`, and `partial`.

## Features

- **Unified OpenAI-Compatible REST API:** `/v1/chat/completions` (JSON, SSE streaming, function/tool calling, structured JSON outputs), `/v1/embeddings`, and `/v1/models` across OpenAI, Anthropic, Gemini, Groq, and local `vLLM`/`Ollama`.
- **Self-Serve SaaS Auth & Multi-Tenant Virtual Keys:** Email + Password Sign Up / Log In (`PBKDF2-SHA256` + `HS256` JWT) automatically provisions an organization, default policies, and a starter virtual key. Data-plane traffic uses `HMAC-SHA256` virtual API keys (`lgw_live_*`) with O(1) Redis lookups, org/team isolation, instant rotation/revocation, and per-key model allowlists.
- **Encrypted Per-Org BYOK Provider Keys:** Each organization connects its own OpenAI, Anthropic, Gemini, Groq, or Local API keys (plus optional custom base URLs) directly in the Dashboard; keys are encrypted at rest with `AES-256-GCM` in PostgreSQL (`provider_credentials`) and cached with a short TTL + instant invalidation on updates.
- **Distributed Rate Limiting & USD Budgets:** Atomic Redis Lua scripts for sliding-window RPM, token-bucket TPM (`tiktoken` pre-flight estimate + post-response reconciliation), and daily/monthly USD spend caps (integer micro-dollars, `80%` soft alert, `100%` `429` cutoff).
- **Input & Output Guardrails:** Regex/entropy/Luhn secret scanning, Microsoft Presidio PII redaction + encrypted ephemeral vaulting/rehydration (`<EMAIL_1>`), local quantized ONNX Runtime DeBERTa prompt-injection detection, and rolling-window SSE output scanning.
- **Two-Tier & Semantic Caching:** Exact-match caching in Redis (`< 10 ms`, all turns) and single-turn vector similarity semantic caching in PostgreSQL (`pgvector` HNSW + `hnsw.iterative_scan` + FastEmbed, `< 35 ms`), strictly scoped per `(org_id, model, system_prompt_hash)`.
- **LLM Routing & Automatic Failover:** Direct, alias (`fast`, `cheap`), EWMA TTFT latency, and cost routing with Redis-backed circuit breakers, pre-first-token SSE failover, and OpenAI ↔ Anthropic/Gemini schema translation.
- **Observability, Cost Dashboard & Playground:** Multiprocess Prometheus metrics, Grafana dashboards, OpenTelemetry distributed tracing, async batched PostgreSQL audit/cost logs, and a React/TypeScript Admin Dashboard with an interactive Live Playground.
- **Flexible Deployment Profiles:** Environment-driven `DEPLOY_PROFILE=lite|full` supporting Render (initial live deployment) and zero-code-change migration to self-hosted Docker Compose + Caddy or Kubernetes.

## System Architecture

```text
┌─────────────────────────────────────────────────────────────────────────────────────────────┐
│              CLIENTS (OpenAI Python/JS SDK · Backend Apps · Live Playground · curl)         │
│                               HTTPS (JSON / SSE Streaming)                                  │
└──────────────────────────────────────────────┬──────────────────────────────────────────────┘
                                               ▼
┌─────────────────────────────────────────────────────────────────────────────────────────────┐
│                        LLM GATEWAY — STATELESS INSTANCE (Python + FastAPI)                  │
│                                                                                             │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         LAYER 1: INGRESS & PROTOCOL HANDLING                        │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │   FastAPI HTTP Server   │  │      SSE Handler        │  │   Control Plane API  │ │   │
│  │  │   (Uvicorn + uvloop)    │  │   (StreamingResponse)   │  │     (/admin/v1/*)    │ │   │
│  │  │ • /v1/chat/completions  │  │ • Bounded async buffers │  │ • Key & quota mgmt   │ │   │
│  │  │ • /v1/embeddings        │  │ • Disconnect detection  │  │ • Guardrail policies │ │   │
│  │  │ • /v1/models · /metrics │  │ • Keep-alive & replay   │  │ • Routing & health   │ │   │
│  │  │ • Pydantic v2 validate  │  │ • Request ID injection  │  │ • Cost analytics     │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         LAYER 2: IDENTITY, AUTH & TENANT ISOLATION                  │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │    VIRTUAL API KEYS     │  │     AUTH MIDDLEWARE     │  │   TENANT ISOLATOR    │ │   │
│  │  │ • lgw_live_* / admin_*  │  │ • Bearer key validation │  │ • org_id / team_id   │ │   │
│  │  │ • HMAC-SHA256 + pepper  │  │ • Unified RBAC & scopes │  │ • Model allowlists   │ │   │
│  │  │ • Redis O(1) lookup     │  │ • Hide upstream keys    │  │ • Guardrail policy   │ │   │
│  │  │ • Rotation & revocation │  │   (CredentialResolver)  │  │ • Billing tag        │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         LAYER 3: RATE LIMITING & USD BUDGETS                        │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │    RATE LIMIT ENGINE    │  │    TOKEN ESTIMATOR      │  │    COST ENFORCER     │ │   │
│  │  │ • Atomic Redis Lua      │  │ • tiktoken pre-flight   │  │ • Micro-dollar caps  │ │   │
│  │  │ • Sliding Window (RPM)  │  │   token estimate        │  │ • Daily / Monthly $  │ │   │
│  │  │ • Token Bucket (TPM)    │  │ • Post-flight reconcile │  │ • Soft alert (80%)   │ │   │
│  │  │                         │  │                         │  │ • Hard stop (429)    │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         LAYER 4: INPUT GUARDRAILS                                   │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │   SECRETS & PII GUARD   │  │  INJECTION & JAILBREAK  │  │  POLICY ENFORCEMENT  │ │   │
│  │  │ • Regex + entropy scan  │  │ • Fast heuristic rules  │  │ • Modes per tenant:  │ │   │
│  │  │   (API keys, JWT, CC)   │  │ • Local ONNX DeBERTa    │  │   OFF / LOG_ONLY     │ │   │
│  │  │ • Presidio NER PII      │  │   classifier (worker    │  │   REDACT (tokenize)  │ │   │
│  │  │ • Reversible PII Vault  │  │   process pool)         │  │   BLOCK (400/422)    │ │   │
│  │  │   (<EMAIL_1>, <SSN_1>)  │  │                         │  │                      │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         LAYER 5: TWO-TIER CACHE                                     │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │   TIER 1: EXACT CACHE   │  │ TIER 2: SEMANTIC CACHE  │  │   CACHE RULES        │ │   │
│  │  │ • Store: Redis (<10 ms) │  │ • Store: pgvector HNSW  │  │ • Scoped by org_id + │ │   │
│  │  │ • All turns supported   │  │ • Single-turn only      │  │   model + system     │ │   │
│  │  │ • Key: org + model +    │  │ • FastEmbed ONNX        │  │   prompt hash        │ │   │
│  │  │   sha256(canonical_req) │  │ • Cosine sim >= 0.96    │  │ • Bypass on PII or   │ │   │
│  │  │ • Configurable TTL      │  │ • Hit latency (<35 ms)  │  │   temp > 0.2         │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼ (Cache Miss; Cache Hit jumps to Layer 9)     │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                   LAYER 6: ROUTING ENGINE, CIRCUIT BREAKER & FAILOVER               │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │    ROUTING DECISION     │  │   CIRCUIT BREAKER       │  │   FALLBACK & FORMAT  │ │   │
│  │  │ • Direct / Alias        │  │ • Shared Redis state    │  │ • Ordered chains     │ │   │
│  │  │   (fast, cheap)         │  │   across all workers    │  │ • Backoff + jitter   │ │   │
│  │  │ • Latency (TTFT EWMA)   │  │ • CLOSED → OPEN (5 err) │  │ • Pre-first-token    │ │   │
│  │  │ • Cost-optimized        │  │   → HALF-OPEN (30s)     │  │   failover           │ │   │
│  │  │                         │  │ • Health & error track  │  │ • OpenAI ↔ Anthropic │ │   │
│  │  │                         │  │                         │  │   / Gemini schema map│ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                   LAYER 7: ASYNC PROVIDER ADAPTERS (httpx HTTP/2)                   │   │
│  │  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐  ┌───────────┐ │   │
│  │  │   OPENAI    │  │  ANTHROPIC  │  │   GEMINI    │  │    GROQ     │  │   LOCAL   │ │   │
│  │  │   ADAPTER   │  │   ADAPTER   │  │   ADAPTER   │  │   ADAPTER   │  │  ADAPTER  │ │   │
│  │  │ Native JSON │  │ Messages +  │  │ Contents +  │  │ REST +      │  │ vLLM /    │ │   │
│  │  │ & SSE pass  │  │ SSE bridge  │  │ SSE bridge  │  │ Streaming   │  │ Ollama    │ │   │
│  │  └─────────────┘  └─────────────┘  └─────────────┘  └─────────────┘  └───────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                LAYER 8: OUTPUT GUARDRAILS, REHYDRATION & NORMALIZATION              │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │   RESPONSE NORMALIZER   │  │   OUTPUT GUARDRAILS     │  │  VAULT & CACHE WRITE │ │   │
│  │  │ • Unify to OpenAI JSON  │  │ • Secrets & PII leak    │  │ • Optional PII       │ │   │
│  │  │   & SSE chunk format    │  │   scan (JSON + SSE)     │  │   rehydration        │ │   │
│  │  │ • Token & USD cost      │  │ • Rolling-window SSE    │  │ • Async Redis +      │ │   │
│  │  │   reconciliation        │  │   chunk scanner         │  │   pgvector write-back│ │   │
│  │  │ • Hide provider details │  │ • BLOCK / REDACT        │  │                      │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                 LAYER 9: OBSERVABILITY, AUDIT LOGS & OUTPUT                         │   │
│  │  • Prometheus (/metrics) · OpenTelemetry traces · structlog JSON                    │   │
│  │  • Async batched PostgreSQL audit & cost logs (redacted snippets only)              │   │
│  │  • Headers: X-Gateway-Request-ID, X-Gateway-Provider, X-Gateway-Model,              │   │
│  │    X-Gateway-Cache-Status, X-Gateway-Fallback-Count (+ Latency/Cost on JSON;        │   │
│  │    final SSE chunk carries usage/cost/latency/partial on streams)                   │   │
│  └─────────────────────────────────────────────────────────────────────────────────────┘   │
└──────────────────────────────────────────────┬──────────────────────────────────────────────┘
                                               ▼
┌─────────────────────────────────────────────────────────────────────────────────────────────┐
│                                 SUPPORTING SERVICES                                         │
│  ┌────────────────────┐  ┌────────────────────────┐  ┌────────────────┐  ┌───────────────┐ │
│  │      REDIS 7       │  │ POSTGRESQL + PGVECTOR  │  │  OBSERVABILITY │  │   DASHBOARD   │ │
│  │ • Lua RPM/TPM/USD  │  │ • Orgs, teams & keys   │  │ • Prometheus   │  │ • React + TS  │ │
│  │ • API key cache    │  │ • Guardrail policies   │  │ • Grafana      │  │ • Playground  │ │
│  │ • Circuit state    │  │ • Audit & cost logs    │  │ • OpenTelemetry│  │ • Cost & TTFT │ │
│  │ • Exact cache      │  │ • Semantic vectors     │  │                │  │ • Key & quota │ │
│  │ • PII vault (TTL)  │  │   (HNSW index)         │  │                │  │ • Health view │ │
│  └────────────────────┘  └────────────────────────┘  └────────────────┘  └───────────────┘ │
└─────────────────────────────────────────────────────────────────────────────────────────────┘
```

## Architecture Decisions

| Area | Decision |
| :--- | :--- |
| **Runtime** | **Python 3.12+ + FastAPI** (`uvicorn` + `uvloop`, `httpx` HTTP/2, `orjson`, `redis.asyncio`, `asyncpg`). Run ONNX ML & Presidio in a separate `ProcessPoolExecutor` so the async event loop stays non-blocking. |
| **Auth & RBAC** | Self-serve SaaS Sign Up / Log In (`PBKDF2-SHA256` + `HS256` JWT) for the Dashboard & Control Plane (`/auth/*`, `/admin/v1/*`), plus `HMAC-SHA256` + server pepper virtual keys (`lgw_live_*`) with O(1) Redis lookups, org/team RBAC, and model allowlists for Data Plane (`/v1/*`). |
| **Provider Credentials** | Per-organization **BYOK** encrypted at rest with `AES-256-GCM` in PostgreSQL (`provider_credentials`) via `ByokCredentialResolver` (60s TTL cache + instant invalidation), with optional platform environment-variable fallback. |
| **Rate Limits & Cost** | Atomic Redis Lua scripts enforce sliding-window RPM, token-bucket TPM (`tiktoken` pre-flight estimate + post-response reconciliation), and integer micro-dollar daily/monthly USD caps (`80%` soft alert, `100%` `429` cutoff). |
| **Guardrails** | Run on **both input and output**: regex/entropy/Luhn secret scan, Presidio PII + encrypted ephemeral vault, and local quantized ONNX DeBERTa prompt-injection check before providers; scan JSON and rolling-window SSE buffers (`64–128` chars) before returning. |
| **Two-Tier Cache** | Tier-1 exact cache in Redis (`< 10 ms`, all turns) and Tier-2 semantic cache in PostgreSQL (`pgvector` HNSW + `hnsw.iterative_scan` + FastEmbed, `>= 0.96` cosine sim, `< 35 ms`, **single-turn only** to preserve `>= 95%` precision). Scoped by `(org_id, model, system_prompt_hash)` and bypassed on PII or `temperature > 0.2`. |
| **Routing & Circuit Breaker** | Canonical OpenAI-superset IR translating to Anthropic/Gemini/Groq/local adapters. Direct, alias (`fast`, `cheap`), EWMA TTFT latency, and cost routing backed by shared Redis circuit breakers (`CLOSED` → `OPEN` → `HALF_OPEN`). |
| **SSE Failover** | **Pre-first-token failover** pulls the first valid chunk before committing HTTP `200` headers, retrying/switching providers with backoff + jitter. **Mid-stream failure** emits a clean SSE error event (`partial: true`). |
| **Observability** | Multiprocess Prometheus `/metrics`, OpenTelemetry traces, `structlog` JSON logs, and bounded async batched PostgreSQL audit logs (redacted snippets only). |
| **Deployment** | Stateless Docker container with `DEPLOY_PROFILE=lite\|full`: launch on **Render** (`render.yaml`, managed Postgres + Redis, free static React Dashboard) and migrate to **self-hosted Docker Compose + Caddy** on a VPS (or Kubernetes) with zero code changes. |

## Documentation & Project Plan

Full architecture specifications, tradeoffs, verification reports, and the phase-wise execution plan live in [`docs/`](docs/):

- **[Master Project Plan & Phase Roadmap (Phases 0–8)](docs/plan.md)** — SLO verification matrix, repository layout, and phase-by-phase deliverables & exit criteria.
- **[High-Level Design (HLD)](docs/hld.md)** — End-to-end sequence diagrams, SSE failover flows, process topology, security boundaries, and failure degradation modes.
- **[Low-Level Design (LLD)](docs/lld.md)** — PostgreSQL + `pgvector` schema, Redis keyspace & Lua scripts, 5-provider IR translation matrix, caching, guardrails + SSE rolling-window scanner, and API contracts.
- **[Architecture Decisions, Tradeoffs & Risks](docs/decisions-and-tradeoffs.md)** — Complete ADR log (`ADR-01` through `ADR-15`) and technical risk register.
- **[Deployment Architecture & Release Plan](docs/deployment.md)** — `DEPLOY_PROFILE=lite|full`, Stage 1 Render Blueprint, Stage 2 Docker Compose + Caddy VPS setup, Stage 3 Kubernetes scale-out, and CI/CD.
- **[SLO Verification & Benchmark Report](docs/slo-report.md)** — Automated test scorecard and reproducible `k6`/`Locust` load & chaos test commands.

## Quickstart

### Local Development
```bash
# 1. Start Postgres (pgvector), Redis 7, Prometheus, Grafana & OTel
docker compose up -d

# 2. Install backend & run database migrations
pip install -e ".[dev]"
cp .env.example .env
alembic upgrade head

# 3. Start FastAPI Gateway (http://localhost:8000/docs)
uvicorn gateway.main:app --reload --port 8000

# 4. Start React SaaS Dashboard & Live Playground (http://localhost:5173)
#    Open http://localhost:5173 -> Create Account -> Add Provider Keys (BYOK) -> Mint Virtual Keys -> Test in Playground!
npm --prefix frontend install
npm --prefix frontend run dev
```

### Deploy on Render (Zero-Ops Blueprint)
Push to GitHub and create a **Blueprint** in Render using [`render.yaml`](render.yaml) — provisions Managed PostgreSQL (`pgvector`), Render Key Value (Redis), the Dockerized FastAPI Gateway (`alembic upgrade head` pre-deploy), and the free static React Dashboard + Live Playground.

### Self-Hosted VPS (Docker Compose + Caddy Auto-HTTPS)
```bash
npm --prefix frontend ci && npm --prefix frontend run build
docker compose -f docker-compose.prod.yml run --rm gateway alembic upgrade head
docker compose -f docker-compose.prod.yml up -d --build
```

## Targets

- **Cut** LLM inference spend by `30–40%` on repeat queries using PostgreSQL `pgvector` semantic caching (`0.96` cosine similarity), dropping response time from `~2.5 s` to `< 35 ms` at `95%+` precision.
- **Lower** average per-request inference cost by `25%+` by routing simple prompts to cheaper models (`Groq`, local `vLLM`) via cost aliases.
- **Unify** `5` LLM providers (`OpenAI`, `Anthropic`, `Gemini`, `Groq`, `vLLM`) behind `1` OpenAI-compatible Python/FastAPI REST API requiring `0` client code changes.
- **Prevent** sensitive data leaks to external LLMs using Microsoft Presidio and regex scanners, redacting `95%+` of PII and API keys with `< 2%` false positives.
- **Block** `90%+` of prompt-injection attacks in `< 30 ms` P95 via a local quantized ONNX Runtime DeBERTa classifier.
- **Reduce** P95 Time-to-First-Token (TTFT) by `20–35%` by routing traffic to the fastest healthy provider with EWMA latency tracking.
- **Stop** runaway token bills with `tiktoken` pre-flight estimation and Redis Lua USD caps, keeping billing variance under `2%`.
- **Maintain** `99.5%+` API uptime during `20%` simulated provider outages using Redis circuit breakers and pre-first-token failover.
- **Protect** shared LLM quotas from burst spikes via atomic Redis Lua RPM/TPM rate limiters in `< 2 ms` P95 with `0` race-condition overruns.
- **Serve** `500+` concurrent Server-Sent Events (SSE) chat streams in FastAPI (`uvloop`, HTTP/2 `httpx`) with `< 15 ms` P95 proxy overhead and `< 1%` dropped connections.
- **Isolate** org caches and `HMAC-SHA256` virtual API keys with RBAC, delivering `< 10 ms` P95 exact hits and `0` cross-tenant data leaks.
- **Replace** black-box AI billing with real-time per-team spend and latency tracking across `100%` of requests via Prometheus, Grafana, OpenTelemetry, and the React Admin Dashboard.

## Stack

- **Backend & LLM:** Python 3.12+, FastAPI, Uvicorn (`uvloop`), Pydantic v2, `httpx` (HTTP/2), `orjson`, SQLAlchemy 2.0, Alembic, ONNX Runtime, FastEmbed, Microsoft Presidio, `vLLM`
- **Data & Vector Search:** Redis 7 (Lua scripts), PostgreSQL 16, `pgvector`
- **Observability:** Prometheus, Grafana, OpenTelemetry, `structlog`
- **Frontend:** React, TypeScript, Vite, Tailwind CSS
- **Testing & DevOps:** `pytest`, `k6`, `Locust`, Render (`render.yaml`), Docker Compose, Caddy, GitHub Actions
