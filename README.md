# LLM Gateway

An OpenAI-compatible, multi-provider **LLM API Gateway** built with **Python** and **FastAPI** — giving teams one unified `/v1` endpoint across **OpenAI, Anthropic, Google Gemini, Groq, and Local (vLLM / Ollama)** with encrypted BYOK provider keys, scoped virtual keys, rate limits, USD budgets, two-tier semantic caching, guardrails, automatic failover, and a React Cloud Dashboard.

> **Live Cloud Deployment (`$0` Free Stack: Neon Postgres + Render):**
> - **SaaS Dashboard & Playground:** https://llm-gateway-ui-qsgc.onrender.com
> - **OpenAI-Compatible Data Plane (`base_url`):** `https://llm-gateway-api-zlm3.onrender.com/v1`
> - **Interactive Swagger API Docs:** https://llm-gateway-api-zlm3.onrender.com/docs
> - **Health Probe:** https://llm-gateway-api-zlm3.onrender.com/health/ready

---

## Table of Contents

1. [How It Works (Admin vs. Developer)](#how-it-works-admin-vs-developer)
2. [Dashboard Guide (All 7 Tabs)](#dashboard-guide-all-7-tabs)
3. [Developer Usage & Checking Stats](#developer-usage--checking-stats)
4. [Key Features](#key-features)
5. [System Architecture](#system-architecture)
6. [Architecture Decisions](#architecture-decisions)
7. [Quickstart & Deployment](#quickstart--deployment)
8. [Verification & Testing Commands](#verification--testing-commands)
9. [Targets (SLOs)](#targets-slos)
10. [Tech Stack](#tech-stack)
11. [Documentation & Project Plan](#documentation--project-plan)

---

## How It Works 

![How LLM Gateway Works](docs/how-it-works.jpg)

LLM Gateway separates **Control Plane management** (Web Dashboard for Admins) from **Data Plane inference** (`/v1/*` API for Developers & Apps):

| Role | Where They Work | What They Do | What They Can Access |
| :--- | :--- | :--- | :--- |
| **Admin (Workspace Owner)** | **React Web Dashboard** (Sign Up / Log In with Email + Password) | Connects real LLM provider API keys (**BYOK**, encrypted with AES-256-GCM), mints/revokes `lgw_live_*` virtual keys with RPM/TPM/USD limits, configures guardrails & routing, tests in **Live Playground**, and tracks total spend & audit logs. | Full access to **their own isolated workspace (`org_id`) only** — never other organizations. |
| **Developer / App** | **Their Own Code / Terminal / Postman** (does **not** log into the Dashboard) | Points any OpenAI SDK at `base_url` + their assigned `lgw_live_*` virtual key. | Only `/v1/chat/completions`, `/v1/embeddings`, `/v1/models`, and per-request telemetry headers (`X-Gateway-*`, `X-RateLimit-*`). Cannot view real provider keys or admin pages (`403 Forbidden`). |

### End-to-End Flow

```text
[1] Admin signs up on Web Dashboard (Email + Password)
       │  → Auto-creates isolated Workspace, default policies, and a Starter Virtual Key
       ▼
[2] Admin adds real provider keys in "Provider Keys (BYOK)"
       │  → Encrypted at rest (AES-256-GCM) in PostgreSQL; never exposed to clients
       ▼
[3] Admin mints scoped Virtual Keys ("lgw_live_*") in "Virtual Keys"
       │  → e.g. "dev-rahul" ($5/day, 60 RPM), "prod-chatbot" ($50/day, gpt-4o-mini only)
       ▼
[4] Developer sets base_url + lgw_live_* in their app (0 code rewrites)
       │  → Every call runs: Auth → Rate Limit/Budget → Guardrails → Cache → Routing/Failover → LLM
       ▼
[5] Stats & Visibility
       ├─ Developer sees per-request telemetry immediately in response headers (X-Gateway-*)
       └─ Admin sees cumulative 24h / 7d / 30d spend, per-key breakdown & full Audit Logs in Dashboard
```

---

## Dashboard Guide (All 7 Tabs)

The **React + TypeScript Dashboard** is for Workspace Admins (or solo builders managing their own projects):

| Tab | Purpose |
| :--- | :--- |
| **Overview** | Real-time spend, two-tier cache savings, P95 latency/TTFT, uptime, guardrail counts, **Usage & Spend by Virtual Key / Developer** table, and model breakdown (`24h` / `7d` / `30d`). |
| **Provider Keys (BYOK)** | Connect your own OpenAI, Anthropic, Gemini, Groq, or Local (Ollama/vLLM) API keys + optional custom base URLs. Stored AES-256-GCM encrypted; only `••••1234` hints are ever shown. |
| **Virtual Keys** | Mint, rotate (with grace window), or revoke scoped `lgw_live_*` virtual keys with RPM/TPM limits, daily USD caps, and model allowlists. Includes a copyable OpenAI SDK snippet and one-click **Test in Playground**. |
| **Live Playground** | Built-in browser testing lab (like Postman/ChatGPT) to test SSE streaming, exact/semantic cache hits, PII redaction, prompt-injection blocks, and inspect live `X-Gateway-*` headers without writing code. |
| **Routing & Health** | View live Redis-backed circuit breaker status (`CLOSED` / `OPEN` / `HALF_OPEN`) and EWMA TTFT latency per provider/model, reset circuits, and manage routing aliases (`fast`, `cheap`, `balanced`, `smart`). |
| **Guardrails** | Configure workspace policies for Secrets (`REDACT` / `BLOCK`), PII redaction + ephemeral vault rehydration, prompt-injection blocking, and output scanning. |
| **Audit Logs** | Searchable, redacted per-request history attributed by **Virtual Key / Developer**, filterable by Virtual Key, Provider, Cache Status, and Guardrail Action. |

---

## Developer Usage & Checking Stats

### 1. Drop-In OpenAI SDK Integration (Zero Code Rewrites)

Developers only need the gateway's `base_url` and their assigned `lgw_live_*` virtual key:

```python
from openai import OpenAI

client = OpenAI(
    base_url="https://your-gateway-url/v1",  # Gateway Data Plane
    api_key="lgw_live_9a4f...",              # Virtual API key (provider keys stay encrypted on server)
)

stream = client.chat.completions.create(
    model="fast",  # Or "gpt-4o", "claude-3-5-sonnet-latest", "gemini-2.0-flash", "cheap"
    messages=[{"role": "user", "content": "Explain Redis Lua scripts in 3 bullets."}],
    stream=True,
)
```

### 2. Per-Request Stats vs. Overall Cumulative Stats

| What You Want to See | Who Sees It & Where | Scope |
| :--- | :--- | :--- |
| **Cost, latency, cache hit, provider & guardrail action for a single call** | **Developer** (code / terminal / Postman via `X-Gateway-*` headers) or **Admin** (`Live Playground` telemetry panel) | **Per-Request** (that individual API call only) |
| **Remaining RPM / TPM quota in the current minute** | **Developer** (via `X-RateLimit-*` response headers) | **Current 1-minute window** |
| **Cumulative total spend, requests, cache savings & full request history** | **Admin** (`Overview` → *Usage & Spend by Virtual Key / Developer*, and `Audit Logs`) | **Overall Cumulative** (`24h` / `7d` / `30d`) |

### 3. Inspecting Per-Request Stats in Python (`with_raw_response`)

Every `/v1/chat/completions` and `/v1/embeddings` response automatically attaches `X-Gateway-*` and `X-RateLimit-*` headers:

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

### 4. Inspecting Per-Request Stats in Terminal (`curl -i`) or Postman

```bash
curl -i https://your-gateway-url/v1/chat/completions \
  -H "Authorization: Bearer lgw_live_9a4f..." \
  -H "Content-Type: application/json" \
  -d '{"model":"gpt-4o-mini","messages":[{"role":"user","content":"Hello"}]}'
```

- **Postman / Thunder Client:** Open the **Response → Headers** tab to see all `X-Gateway-*` and `X-RateLimit-*` headers.
- **SSE Streaming (`stream=True`):** Initial HTTP headers return `X-Gateway-Provider`, `X-Gateway-Model`, `X-Gateway-Cache-Status`, and `X-Gateway-Fallback-Count`; the final SSE chunk includes an `x_gateway` metadata object containing `ttft_ms`, `latency_ms`, `cost_usd`, and `partial`.
- **Allowed Models Check:** Developers can call `GET /v1/models` with their `lgw_live_*` key to list all models permitted for that key.

---

## Key Features

- **Unified OpenAI-Compatible REST API:** `/v1/chat/completions` (JSON, SSE streaming, function/tool calling, structured JSON outputs), `/v1/embeddings`, and `/v1/models` across OpenAI, Anthropic, Gemini, Groq, and local `vLLM`/`Ollama`.
- **Self-Serve SaaS Auth & Multi-Tenant Isolation:** Email + Password Sign Up / Log In (`PBKDF2-SHA256` + `HS256` JWT) automatically provisions an isolated organization, default policies, and a starter virtual key. Data-plane traffic uses `HMAC-SHA256` virtual API keys (`lgw_live_*`) with O(1) Redis lookups, instant rotation/revocation, and per-key model allowlists.
- **Encrypted Per-Org BYOK Provider Keys:** Each organization connects its own OpenAI, Anthropic, Gemini, Groq, or Local API keys (plus optional custom base URLs) directly in the Dashboard; keys are encrypted at rest with `AES-256-GCM` in PostgreSQL (`provider_credentials`) and cached with a short TTL + instant invalidation on updates.
- **Distributed Rate Limiting & USD Budgets:** Atomic Redis Lua scripts for sliding-window RPM, token-bucket TPM (`tiktoken` pre-flight estimate + post-response reconciliation), and daily/monthly USD spend caps (integer micro-dollars, `80%` soft alert, `100%` `429` cutoff).
- **Input & Output Guardrails:** Regex/entropy/Luhn secret scanning, Microsoft Presidio PII redaction + encrypted ephemeral vaulting/rehydration (`<EMAIL_1>`), local quantized ONNX Runtime DeBERTa prompt-injection detection, and rolling-window SSE output scanning.
- **Two-Tier & Semantic Caching:** Exact-match caching in Redis (`< 10 ms`, all turns) and single-turn vector similarity semantic caching in PostgreSQL (`pgvector` HNSW + `hnsw.iterative_scan` + FastEmbed, `< 35 ms`), strictly scoped per `(org_id, model, system_prompt_hash)`.
- **LLM Routing & Automatic Failover:** Direct, alias (`fast`, `cheap`, `balanced`, `smart`), EWMA TTFT latency, and cost routing with Redis-backed circuit breakers, pre-first-token SSE failover, and OpenAI ↔ Anthropic/Gemini schema translation.
- **Observability, Per-Key Analytics & Playground:** Multiprocess Prometheus metrics, Grafana dashboards, OpenTelemetry distributed tracing, async batched PostgreSQL audit/cost logs attributed by virtual key, and a React/TypeScript Admin Dashboard with an interactive Live Playground.
- **Flexible Deployment Profiles:** Environment-driven `DEPLOY_PROFILE=lite|full` supporting Render (initial live deployment) and zero-code-change migration to self-hosted Docker Compose + Caddy or Kubernetes.

---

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
│  │  │   (Uvicorn + uvloop)    │  │   (StreamingResponse)   │  │  (/auth, /admin/v1)  │ │   │
│  │  │ • /v1/chat/completions  │  │ • Bounded async buffers │  │ • Signup/Login (JWT) │ │   │
│  │  │ • /v1/embeddings        │  │ • Disconnect detection  │  │ • BYOK provider keys │ │   │
│  │  │ • /v1/models · /metrics │  │ • Keep-alive & replay   │  │ • Virtual keys & cap │ │   │
│  │  │ • Pydantic v2 validate  │  │ • Request ID injection  │  │ • Policies & logs    │ │   │
│  │  └─────────────────────────┘  └─────────────────────────┘  └──────────────────────┘ │   │
│  └──────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                             ▼                                              │
│  ┌─────────────────────────────────────────────────────────────────────────────────────┐   │
│  │                         LAYER 2: IDENTITY, AUTH & TENANT ISOLATION                  │   │
│  │  ┌─────────────────────────┐  ┌─────────────────────────┐  ┌──────────────────────┐ │   │
│  │  │  VIRTUAL KEYS & JWT     │  │   BYOK CREDENTIALS      │  │   TENANT ISOLATOR    │ │   │
│  │  │ • lgw_live_* (Data)     │  │ • Per-org AES-256-GCM   │  │ • org_id / team_id   │ │   │
│  │  │ • HS256 JWT (Dashboard) │  │   encrypted keys in DB  │  │ • Model allowlists   │ │   │
│  │  │ • HMAC-SHA256 + Redis   │  │ • 60s TTL cache + fast  │  │ • Guardrail policy   │ │   │
│  │  │ • Rotation & revocation │  │   invalidation          │  │ • Per-key billing    │ │   │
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
│  │  • Async batched PostgreSQL audit & cost logs (per-key attribution + redacted text) │   │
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
│  │ • Lua RPM/TPM/USD  │  │ • Users, orgs & keys   │  │ • Prometheus   │  │ • React + TS  │ │
│  │ • API key cache    │  │ • Encrypted BYOK keys  │  │ • Grafana      │  │ • BYOK setup  │ │
│  │ • Circuit state    │  │ • Guardrail policies   │  │ • OpenTelemetry│  │ • Playground  │ │
│  │ • Exact cache      │  │ • Audit & cost logs    │  │                │  │ • Per-key $$  │ │
│  │ • PII vault (TTL)  │  │ • Semantic vectors     │  │                │  │ • Health view │ │
│  └────────────────────┘  └────────────────────────┘  └────────────────┘  └───────────────┘ │
└─────────────────────────────────────────────────────────────────────────────────────────────┘
```

---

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
| **Observability** | Multiprocess Prometheus `/metrics`, OpenTelemetry traces, `structlog` JSON logs, and bounded async batched PostgreSQL audit logs (redacted snippets + per-key attribution). |
| **Deployment** | Stateless Docker container with `DEPLOY_PROFILE=lite\|full`: launch on **Render** (`render.yaml`, managed Postgres + Redis, free static React Dashboard) and migrate to **self-hosted Docker Compose + Caddy** on a VPS (or Kubernetes) with zero code changes. |

---

## Quickstart & Deployment

### Local Development

```bash
# 1. Start Postgres (pgvector), Redis 7, Prometheus, Grafana & OTel
docker compose up -d

# 2. Install backend & run database migrations
pip install -e ".[dev]"
cp .env.example .env
alembic upgrade head

# 3. Start FastAPI Gateway (Swagger docs at http://localhost:8000/docs)
uvicorn gateway.main:app --reload --port 8000

# 4. Start React SaaS Dashboard & Live Playground (http://localhost:5173)
#    Open http://localhost:5173 -> Create Account -> Add Provider Keys (BYOK) -> Mint Virtual Keys -> Test in Playground
npm --prefix frontend install
npm --prefix frontend run dev
```

### Deploy Forever-Free (`$0/mo`): Supabase + Render Blueprint

1. Create a free PostgreSQL project on **Supabase** (never expires after 30 days, includes `pgvector` natively) and copy its **Session Pooler URI** (port `5432`, `...pooler.supabase.com:5432/postgres`).
2. Push this repo to GitHub and create a **New Blueprint** in **Render** using [`render.yaml`](render.yaml) — paste the Supabase URI when prompted for `DATABASE_URL`.
3. Render automatically provisions Free Redis (`llm-gateway-redis`), the Dockerized FastAPI Gateway (`llm-gateway-api`, auto-runs `alembic upgrade head` on startup + auto-generates `GATEWAY_KEY_PEPPER`, `VAULT_ENCRYPTION_KEY`, `JWT_SECRET_KEY`), and the Free Static React Dashboard (`llm-gateway-ui`).

### Self-Hosted VPS (Docker Compose + Caddy Auto-HTTPS)

```bash
npm --prefix frontend ci && npm --prefix frontend run build
docker compose -f docker-compose.prod.yml run --rm gateway alembic upgrade head
docker compose -f docker-compose.prod.yml up -d --build
```

---

## Verification & Testing Commands

```bash
# Backend linting, strict static typing, and full unit test suite
ruff check src tests scripts alembic
mypy src
pytest tests/unit -v

# Frontend TypeScript check and production bundle build
npm --prefix frontend run build

# Optional zero-cost load & chaos benchmarking (mock upstream on :9001)
MOCK_FAULT_RATE=0.20 MOCK_LATENCY_MS=10 uvicorn scripts.mock_upstream_server:app --port 9001
k6 run -e BASE_URL=http://localhost:8000 -e API_KEY=lgw_live_xxx tests/load/k6_sse_streaming.js
k6 run -e BASE_URL=http://localhost:8000 -e API_KEY=lgw_live_xxx tests/load/k6_cache_hits.js
API_KEY=lgw_live_xxx locust -f tests/load/locust_chaos.py --host=http://localhost:8000 --headless -u 40 -r 10 -t 60s
```

---

## Targets (SLOs)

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
- **Replace** black-box AI billing with real-time per-team and per-virtual-key spend and latency tracking across `100%` of requests via Prometheus, Grafana, OpenTelemetry, and the React Admin Dashboard.

---

## Tech Stack

- **Backend & LLM:** Python 3.12+, FastAPI, Uvicorn (`uvloop`), Pydantic v2, `httpx` (HTTP/2), `orjson`, SQLAlchemy 2.0, Alembic, ONNX Runtime, FastEmbed, Microsoft Presidio, `vLLM`
- **Data & Vector Search:** Redis 7 (Lua scripts), PostgreSQL 16, `pgvector`
- **Observability:** Prometheus, Grafana, OpenTelemetry, `structlog`
- **Frontend:** React, TypeScript, Vite, Tailwind CSS
- **Testing & DevOps:** `pytest`, `k6`, `Locust`, Render (`render.yaml`), Docker Compose, Caddy, GitHub Actions

---

## Documentation & Project Plan

Full architecture specifications, tradeoffs, verification reports, and the phase-wise execution plan live in [`docs/`](docs/):

- **[Master Project Plan & Phase Roadmap (Phases 0–8)](docs/plan.md)** — SLO verification matrix, repository layout, and phase-by-phase deliverables & exit criteria.
- **[High-Level Design (HLD)](docs/hld.md)** — End-to-end sequence diagrams, SSE failover flows, process topology, security boundaries, and failure degradation modes.
- **[Low-Level Design (LLD)](docs/lld.md)** — PostgreSQL + `pgvector` schema, Redis keyspace & Lua scripts, 5-provider IR translation matrix, caching, guardrails + SSE rolling-window scanner, and API contracts.
- **[Architecture Decisions, Tradeoffs & Risks](docs/decisions-and-tradeoffs.md)** — Complete ADR log (`ADR-01` through `ADR-15`) and technical risk register.
- **[Deployment Architecture & Release Plan](docs/deployment.md)** — `DEPLOY_PROFILE=lite|full`, Stage 1 Render Blueprint, Stage 2 Docker Compose + Caddy VPS setup, Stage 3 Kubernetes scale-out, and CI/CD.
- **[SLO Verification & Benchmark Report](docs/slo-report.md)** — Automated test scorecard and reproducible `k6`/`Locust` load & chaos test commands.
