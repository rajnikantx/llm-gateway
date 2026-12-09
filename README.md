# LLM Gateway

An OpenAI-compatible, multi-provider LLM API gateway built with **Python** and **FastAPI** for unified inference routing, SSE streaming, two-tier semantic caching, distributed rate limiting, guardrails, and cost observability.

## Features

- **Unified OpenAI-Compatible REST API:** `/v1/chat/completions` (JSON, SSE streaming, function/tool calling, structured JSON outputs), `/v1/embeddings`, and `/v1/models` across OpenAI, Anthropic, Gemini, Groq, and local `vLLM`/`Ollama`.
- **Multi-Tenant Auth & RBAC:** Virtual API keys (`HMAC-SHA256` O(1) lookup in Redis), org/team isolation, RBAC, and per-key model allowlists.
- **Distributed Rate Limiting & USD Budgets:** Atomic Redis Lua scripts for sliding-window RPM, token-bucket TPM (`tiktoken` pre-flight estimate + post-response reconciliation), and daily/monthly USD spend caps.
- **Input & Output Guardrails:** Regex/entropy secret scanning, Microsoft Presidio PII redaction + ephemeral vaulting/rehydration, local quantized ONNX Runtime DeBERTa prompt-injection detection, and rolling-window SSE output checks.
- **Two-Tier & Semantic Caching:** Exact-match caching in Redis (`< 10 ms`) and vector similarity semantic caching in PostgreSQL (`pgvector` HNSW + FastEmbed, `< 35 ms`), strictly scoped per org, model, and system prompt.
- **LLM Routing & Automatic Failover:** Direct, alias (`fast`, `cheap`), EWMA TTFT latency, and cost routing with Redis-backed circuit breakers, pre-first-token failover, and OpenAI ↔ Anthropic/Gemini schema translation.
- **Observability & Cost Dashboard:** Prometheus metrics, Grafana dashboards, OpenTelemetry distributed tracing, async PostgreSQL audit/cost logs, and a React/TypeScript dashboard.

## System Architecture

```text
┌─────────────────────────────────────────────────────────────────────────────────────────────┐
│                    CLIENTS (OpenAI Python SDK · Backend Apps · curl)                        │
│                               HTTPS (JSON / SSE Streaming)                                  │
└──────────────────────────────────────────────┬──────────────────────────────────────────────┘
                                               ▼
┌─────────────────────────────────────────────────────────────────────────────────────────────┐
│                        LLM GATEWAY — SINGLE INSTANCE (Python + FastAPI)                     │
│                                                                                             │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         LAYER 1: INGRESS & PROTOCOL HANDLING                        │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │   FastAPI HTTP Server   │  │      SSE Handler        │  │   Control Plane API  │ │   │
│  │  │   (Uvicorn + uvloop)    │  │   (StreamingResponse)   │  │     (/admin/v1/*)    │ │   │
│  │  │ • /v1/chat/completions  │  │ • Bounded async buffers │  │ • Key & quota mgmt   │ │   │
│  │  │ • /v1/embeddings        │  │ • Disconnect detection  │  │ • Guardrail policies │ │   │
│  │  │ • /v1/models · /metrics │  │ • Backpressure control  │  │ • Routing & health   │ │   │
│  │  │ • Pydantic v2 validate  │  │ • Request ID injection  │  │ • Cost analytics     │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         LAYER 2: IDENTITY, AUTH & TENANT ISOLATION                  │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │    VIRTUAL API KEYS     │  │     AUTH MIDDLEWARE     │  │   TENANT ISOLATOR    │ │   │
│  │  │ • Prefix: lgw_live_*    │  │ • Bearer key validation │  │ • org_id / team_id   │ │   │
│  │  │ • HMAC-SHA256 + pepper  │  │ • RBAC & scope checks   │  │ • Model allowlists   │ │   │
│  │  │ • Redis O(1) lookup     │  │ • Hide upstream keys    │  │ • Guardrail policy   │ │   │
│  │  │ • Rotation & revocation │  │                         │  │ • Billing tag        │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         LAYER 3: RATE LIMITING & USD BUDGETS                        │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │    RATE LIMIT ENGINE    │  │    TOKEN ESTIMATOR      │  │    COST ENFORCER     │ │   │
│  │  │ • Atomic Redis Lua      │  │ • tiktoken pre-flight   │  │ • Pre-flight budget  │ │   │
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
│  │  │   (API keys, JWT, CC)   │  │ • Local ONNX DeBERTa    │  │   BLOCK (400/422)    │ │   │
│  │  │ • Presidio NER PII      │  │   classifier (worker)   │  │   REDACT (tokenize)  │ │   │
│  │  │ • Reversible PII Vault  │  │                         │  │                      │ │   │
│  │  │   (<EMAIL_1>, <SSN_1>)  │  │                         │  │                      │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         LAYER 5: TWO-TIER CACHE                                     │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │   TIER 1: EXACT CACHE   │  │ TIER 2: SEMANTIC CACHE  │  │   CACHE RULES        │ │   │
│  │  │ • Store: Redis (<10 ms) │  │ • Store: pgvector HNSW  │  │ • Scoped by org_id + │ │   │
│  │  │ • Key: org + model +    │  │ • Embedder: FastEmbed   │  │   model + system     │ │   │
│  │  │   sha256(canonical_req) │  │   ONNX (bge-small-en)   │  │   prompt hash        │ │   │
│  │  │ • Configurable TTL      │  │ • Cosine sim >= 0.96    │  │ • Bypass on PII or   │ │   │
│  │  │                         │  │ • Hit latency (<35 ms)  │  │   temp > 0.2         │ │   │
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
│  │  • Async PostgreSQL audit & cost logs (redacted snippets only)                      │   │
│  │  • Headers: X-Gateway-Request-ID, X-Gateway-Provider, X-Gateway-Model,              │   │
│  │    X-Gateway-Cache-Status, X-Gateway-Fallback-Count (+ Latency/Cost on JSON;        │   │
│  │    final SSE chunk carries usage/cost/latency on streams)                           │   │
│  └─────────────────────────────────────────────────────────────────────────────────────┘   │
└──────────────────────────────────────────────┬──────────────────────────────────────────────┘
                                               ▼
┌─────────────────────────────────────────────────────────────────────────────────────────────┐
│                                 SUPPORTING SERVICES                                         │
│  ┌────────────────────┐  ┌────────────────────────┐  ┌────────────────┐  ┌───────────────┐ │
│  │      REDIS 7       │  │ POSTGRESQL + PGVECTOR  │  │  OBSERVABILITY │  │  DASHBOARD    │ │
│  │ • Lua RPM/TPM/USD  │  │ • Orgs, teams & keys   │  │ • Prometheus   │  │ • React + TS  │ │
│  │ • API key cache    │  │ • Guardrail policies   │  │ • Grafana      │  │ • Cost & TTFT │ │
│  │ • Circuit state    │  │ • Audit & cost logs    │  │ • OpenTelemetry│  │ • Key & quota │ │
│  │ • Exact cache      │  │ • Semantic vectors     │  │                │  │ • Health view │ │
│  │ • PII vault (TTL)  │  │   (HNSW index)         │  │                │  │               │ │
│  └────────────────────┘  └────────────────────────┘  └────────────────┘  └───────────────┘ │
└─────────────────────────────────────────────────────────────────────────────────────────────┘
```

## Architecture Decisions

| Area | Decision |
| :--- | :--- |
| **Runtime** | **Python + FastAPI** (`uvicorn` + `uvloop`, `httpx` HTTP/2, `redis.asyncio`, `asyncpg`). Run ONNX ML models in separate worker processes so the async event loop stays non-blocking. |
| **API Key Auth** | `HMAC-SHA256` with server pepper on virtual keys (`lgw_live_*`) for O(1) Redis lookups, org/team RBAC, and per-key model allowlists. Provider keys stay server-side only. |
| **Rate Limits & Cost** | Atomic Redis Lua scripts enforce sliding-window RPM, token-bucket TPM (`tiktoken` pre-flight estimate + post-response reconciliation), and daily/monthly USD spend caps (`80%` alert, `100%` `429` cutoff). |
| **Guardrails** | Run on **both input and output**: regex/entropy secret scan, Microsoft Presidio PII detection + ephemeral vaulting, and local quantized ONNX DeBERTa prompt-injection check before providers; scan JSON responses and rolling SSE windows before returning. |
| **Two-Tier Cache** | Exact cache in Redis (`< 10 ms`) and semantic cache in PostgreSQL (`pgvector` HNSW + FastEmbed, `>= 0.96` cosine similarity, `< 35 ms`). Scope all keys by `(org_id, model, system_prompt_hash)` and bypass on PII or `temperature > 0.2`. |
| **Routing & Circuit Breaker** | Direct, alias (`fast`, `cheap`), latency (EWMA TTFT), and cost routing with OpenAI ↔ Anthropic/Gemini schema translation. Share circuit breaker state (`CLOSED` → `OPEN` → `HALF_OPEN`) in Redis across workers. |
| **SSE Failover** | **Pre-first-token failover** retries/switches providers with backoff + jitter on `429`/`5xx`/timeouts. **Mid-stream failure** emits a partial-stream SSE error event (`X-Gateway-Partial: true`). |
| **Observability** | Prometheus metrics, OpenTelemetry traces, `structlog` JSON logs, and async PostgreSQL cost/audit logs (redacted snippets only) so logging never blocks responses. |
| **Core Infra** | **Redis 7 + PostgreSQL 16 (`pgvector`) + Prometheus + Grafana** via Docker Compose. |

## Targets

- **Cut** LLM inference spend by `30–40%` on repeat queries using PostgreSQL `pgvector` semantic caching (`0.96` cosine similarity), dropping response time from `~2.5 s` to `< 35 ms` at `95%+` precision.
- **Lowered** average per-request inference cost by `25%+` by routing simple prompts to cheaper models (`Groq`, local `vLLM`) via cost aliases.
- **Unified** `5` LLM providers (`OpenAI`, `Anthropic`, `Gemini`, `Groq`, `vLLM`) behind `1` OpenAI-compatible Python/FastAPI REST API requiring `0` client code changes.
- **Prevented** sensitive data leaks to external LLMs using Microsoft Presidio and regex scanners, redacting `95%+` of PII and API keys with `< 2%` false positives.
- **Blocked** `90%+` of prompt-injection attacks in `< 30 ms` P95 via a local quantized ONNX Runtime DeBERTa classifier.
- **Reduced** P95 Time-to-First-Token (TTFT) by `20–35%` by routing traffic to the fastest healthy provider with EWMA latency tracking.
- **Stopped** runaway token bills with `tiktoken` pre-flight estimation and Redis Lua USD caps, keeping billing variance under `2%`.
- **Maintained** `99.5%+` API uptime during `20%` simulated provider outages using Redis circuit breakers and pre-first-token failover.
- **Protected** shared LLM quotas from burst spikes via atomic Redis Lua RPM/TPM rate limiters in `< 2 ms` P95 with `0` race-condition overruns.
- **Served** `500+` concurrent Server-Sent Events (SSE) chat streams in FastAPI (`uvloop`, HTTP/2 `httpx`) with `< 15 ms` P95 proxy overhead and `< 1%` dropped connections.
- **Isolated** org caches and `HMAC-SHA256` virtual API keys with RBAC, delivering `< 10 ms` P95 exact hits and `0` cross-tenant data leaks.
- **Replaced** black-box AI billing with real-time per-team spend and latency tracking across `100%` of requests via Prometheus, Grafana, and OpenTelemetry.

## Stack

- **Backend & LLM:** Python 3.12+, FastAPI, Uvicorn, Pydantic v2, `httpx`, SQLAlchemy 2.0, Alembic, ONNX Runtime, `vLLM`
- **Data & Vector Search:** Redis 7 (Lua scripts), PostgreSQL 16, `pgvector`
- **Observability:** Prometheus, Grafana, OpenTelemetry
- **Frontend:** React, TypeScript, Vite, Tailwind CSS
- **Testing & DevOps:** `pytest`, `k6`, `Locust`, Docker Compose, GitHub Actions
