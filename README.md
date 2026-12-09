# LLM Gateway

An OpenAI-compatible multi-provider LLM API gateway built with **Python** and **FastAPI**.

## Features

- **Unified OpenAI API:** `/v1/chat/completions` (JSON and SSE streaming), `/v1/embeddings`, and `/v1/models` across OpenAI, Anthropic, Gemini, Groq, and local vLLM/Ollama models.
- **Auth & Multi-Tenancy:** Virtual API keys (`HMAC-SHA256` lookup in Redis), org/team scoping, and per-key model allowlists.
- **Rate Limiting & Budgets:** Redis Lua scripts for RPM, TPM (`tiktoken` estimate + post-response reconciliation), and daily/monthly spend limits.
- **Guardrails:** Pre-request secret scanning, PII redaction/vaulting (Presidio), prompt-injection checks (rules + local ONNX model), and post-response/SSE output checks (`BLOCK`, `REDACT`, `WARN`, `SHADOW`).
- **Two-Tier Cache:** Exact-match cache in Redis and semantic cache in PostgreSQL (`pgvector`), scoped per tenant and model.
- **Routing & Failover:** Direct, alias, weighted, latency, and cost routing with Redis-backed circuit breakers and fallback chains.
- **Observability & Admin UI:** Prometheus metrics, Grafana dashboards, OpenTelemetry traces, PostgreSQL audit logs, and a React/TypeScript dashboard.

## System Architecture (Python + FastAPI)

```text
┌─────────────────────────────────────────────────────────────────────────────────────────────┐
│                                    CLIENT LAYER                                             │
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐  ┌─────────────────┐  │
│  │   Web App   │  │  Mobile App │  │  Backend    │  │  AI Agents  │  │  CLI / SDKs     │  │
│  │  (React)    │  │  (Flutter)  │  │  Services   │  │ (LangChain) │  │ (OpenAI SDK)    │  │
│  └──────┬──────┘  └──────┬──────┘  └──────┬──────┘  └──────┬──────┘  └────────┬────────┘  │
│         │                │                │                │                  │           │
│         └────────────────┴────────────────┴────────────────┴──────────────────┘           │
│                                          │                                                 │
│                              HTTPS (JSON / SSE Streaming)                                  │
│                                          │                                                 │
└──────────────────────────────────────────┼─────────────────────────────────────────────────┘
                                           │
                                           ▼
┌─────────────────────────────────────────────────────────────────────────────────────────────┐
│                              ┌─────────────────────────┐                                    │
│                              │   EDGE / LOAD BALANCER  │                                    │
│                              │  (Nginx / Caddy / Envoy)│                                    │
│                              │  • TLS termination      │                                    │
│                              │  • HTTP/2 & size limits │                                    │
│                              │  • Request routing      │                                    │
│                              └────────────┬────────────┘                                    │
│                                           │                                                 │
│                              ┌────────────┴────────────┐                                    │
│                              ▼                         ▼                                    │
│                  ┌───────────────────────┐ ┌───────────────────────┐                        │
│                  │   Gateway Worker 1    │ │   Gateway Worker 2    │ ... (Horizontal Scale) │
│                  │ (FastAPI + uvloop)    │ │ (FastAPI + uvloop)    │                        │
│                  └───────────┬───────────┘ └───────────┬───────────┘                        │
└──────────────────────────────┼─────────────────────────┼────────────────────────────────────┘
                               │                         │
                               ▼                         ▼
┌─────────────────────────────────────────────────────────────────────────────────────────────┐
│                        LLM GATEWAY — SINGLE INSTANCE (Python + FastAPI)                     │
│                                                                                             │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         LAYER 1: INGRESS & PROTOCOL HANDLING                        │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │   FastAPI HTTP Server   │  │      SSE Handler        │  │   Control Plane API  │ │   │
│  │  │   (Uvicorn + uvloop)    │  │   (StreamingResponse)   │  │     (/admin/v1/*)    │ │   │
│  │  │ • /v1/chat/completions  │  │ • Async chunk streaming │  │ • Key & quota mgmt   │ │   │
│  │  │ • /v1/embeddings        │  │ • Disconnect detection  │  │ • Guardrail rules    │ │   │
│  │  │ • /v1/models · /metrics │  │ • Backpressure control  │  │ • Routing & health   │ │   │
│  │  │ • Pydantic v2 validate  │  │ • Request ID injection  │  │ • Test playground    │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         LAYER 2: IDENTITY, AUTH & TENANT ISOLATION                  │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │    VIRTUAL API KEYS     │  │     AUTH MIDDLEWARE     │  │   TENANT ISOLATOR    │ │   │
│  │  │ • Prefix: lgw_live_*    │  │ • Bearer key validation │  │ • org_id / team_id   │ │   │
│  │  │ • HMAC-SHA256 + pepper  │  │ • JWT (Admin UI only)   │  │ • Model allowlists   │ │   │
│  │  │ • Redis O(1) lookup     │  │ • RBAC & scope checks   │  │ • Guardrail policy   │ │   │
│  │  │ • Rotation & revocation │  │ • Hide upstream keys    │  │ • Billing tag        │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         LAYER 3: RATE LIMITING & BUDGETS                            │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │    RATE LIMIT ENGINE    │  │    TOKEN ESTIMATOR      │  │    COST ENFORCER     │ │   │
│  │  │ • Atomic Redis Lua      │  │ • tiktoken (OpenAI)     │  │ • Pre-flight budget  │ │   │
│  │  │ • Sliding Window (RPM)  │  │ • Provider estimators   │  │ • Daily / Monthly $  │ │   │
│  │  │ • Token Bucket (TPM)    │  │ • Pre-flight reserve +  │  │ • Soft alert (80%)   │ │   │
│  │  │                         │  │   post-flight reconcile │  │ • Hard stop (429)    │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         LAYER 4: INPUT GUARDRAILS (Python AI)                       │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │   SECRETS & PII GUARD   │  │  INJECTION & JAILBREAK  │  │  POLICY ENFORCEMENT  │ │   │
│  │  │ • Regex + entropy scan  │  │ • Fast heuristic rules  │  │ • Topic allow/deny   │ │   │
│  │  │   (AWS, JWT, keys, CC)  │  │ • Local ONNX DeBERTa    │  │ • Modes per tenant:  │ │   │
│  │  │ • Presidio NER PII      │  │   classifier (worker)   │  │   BLOCK (400/422)    │ │   │
│  │  │ • Reversible PII Vault  │  │                         │  │   REDACT (tokenize)  │ │   │
│  │  │   (<EMAIL_1>, <SSN_1>)  │  │                         │  │   WARN | SHADOW      │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         LAYER 5: TWO-TIER CACHE                                     │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │   TIER 1: EXACT CACHE   │  │ TIER 2: SEMANTIC CACHE  │  │   CACHE RULES        │ │   │
│  │  │ • Store: Redis (<5 ms)  │  │ • Store: pgvector HNSW  │  │ • Scoped by org_id + │ │   │
│  │  │ • Key: org + model +    │  │ • Embedder: FastEmbed   │  │   model + system     │ │   │
│  │  │   sha256(canonical_req) │  │   ONNX (bge-small-en)   │  │   prompt hash        │ │   │
│  │  │ • Cache-Control headers │  │ • Cosine sim >= 0.96    │  │ • Bypass on PII or   │ │   │
│  │  │ • Configurable TTL      │  │ • Async write-back      │  │   temp > 0.2         │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼ (on Cache Miss)                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                   LAYER 6: ROUTING ENGINE, CIRCUIT BREAKER & FAILOVER               │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │    ROUTING DECISION     │  │   CIRCUIT BREAKER       │  │   FALLBACK & FORMAT  │ │   │
│  │  │ • Direct / Alias        │  │ • Shared Redis state    │  │ • Ordered chains     │ │   │
│  │  │   (smart, fast, cheap)  │  │   across all workers    │  │ • Backoff + jitter   │ │   │
│  │  │ • Weighted (A/B)        │  │ • CLOSED → OPEN (5 err) │  │ • Pre-first-token    │ │   │
│  │  │ • Latency (TTFT EWMA)   │  │   → HALF-OPEN (30s)     │  │   failover           │ │   │
│  │  │ • Cost-optimized        │  │ • Health & error track  │  │ • OpenAI ↔ Anthropic │ │   │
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
│  │  │   & SSE chunk format    │  │ • Toxicity & policy     │  │   rehydration        │ │   │
│  │  │ • Token & USD cost      │  │ • Rolling-window SSE    │  │ • Async Redis +      │ │   │
│  │  │   reconciliation        │  │   chunk scanner         │  │   pgvector write-back│ │   │
│  │  │ • Hide provider details │  │ • content_filter stop   │  │                      │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                 LAYER 9: OBSERVABILITY, AUDIT LOGS & OUTPUT                         │   │
│  │  • Prometheus (/metrics) · OpenTelemetry spans · structlog JSON                     │   │
│  │  • Async PostgreSQL audit logs (redacted snippets only)                             │   │
│  │  • Headers: X-Gateway-Request-ID, X-Gateway-Provider, X-Gateway-Model,              │   │
│  │    X-Gateway-Cache-Status, X-Gateway-Guardrail-Status, X-Gateway-Fallback-Count,    │   │
│  │    X-Gateway-Latency-MS, X-Gateway-Cost-USD                                         │   │
│  └─────────────────────────────────────────────────────────────────────────────────────┘   │
└──────────────────────────────────────────────┬──────────────────────────────────────────────┘
                                               │
                                               ▼
┌─────────────────────────────────────────────────────────────────────────────────────────────┐
│                              EXTERNAL & SUPPORTING SERVICES                                 │
│  ┌────────────────────┐  ┌────────────────────────┐  ┌────────────────┐  ┌───────────────┐ │
│  │      REDIS 7       │  │ POSTGRESQL + PGVECTOR  │  │  OBSERVABILITY │  │  ADMIN UI     │ │
│  │ • Lua rate limits  │  │ • Orgs, teams & keys   │  │ • Prometheus   │  │ • React + TS  │ │
│  │ • API key cache    │  │ • Guardrail policies   │  │ • Grafana      │  │ • Cost charts │ │
│  │ • Circuit state    │  │ • Audit & cost logs    │  │ • OpenTelemetry│  │ • Key mgmt    │ │
│  │ • Exact cache      │  │ • Semantic vectors     │  │                │  │ • Playground  │ │
│  │ • Ephemeral vault  │  │   (HNSW index)         │  │                │  │               │ │
│  └────────────────────┘  └────────────────────────┘  └────────────────┘  └───────────────┘ │
└─────────────────────────────────────────────────────────────────────────────────────────────┘
```

## Stack

- **Backend & AI:** Python 3.12+, FastAPI, Uvicorn (`uvloop`), Pydantic v2, `httpx`, Presidio, ONNX Runtime, `tiktoken`, FastEmbed
- **Data & Cache:** Redis 7, PostgreSQL 16 + `pgvector`
- **Frontend:** React, TypeScript, Vite, Tailwind CSS
- **Observability & Testing:** Prometheus, Grafana, OpenTelemetry, `pytest`, `k6` / `Locust`
