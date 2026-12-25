# LLM Gateway — Master Project Plan & Phase-Wise Roadmap

> **Overview:** Master execution roadmap, measurable SLO verification matrix, repository layout, and documentation index for building the **LLM Gateway** described in [README.md](../README.md).

---

## Documentation Index

| Document | Scope |
| :--- | :--- |
| **[plan.md](plan.md)** *(this file)* | Executive summary, target SLO matrix, repository structure, and phase-wise implementation roadmap (Phases 0–8) |
| **[hld.md](hld.md)** | High-Level Design: 9-layer request lifecycle, SSE failover flows, process/concurrency topology, multi-tenant isolation, and degradation modes |
| **[lld.md](lld.md)** | Low-Level Design: PostgreSQL + `pgvector` schema, Redis keyspace & atomic Lua scripts, Canonical IR & 5-provider translation, caching, guardrails + SSE rolling-window scanner, API contracts, and observability |
| **[decisions-and-tradeoffs.md](decisions-and-tradeoffs.md)** | Architecture Decision Records (ADR-01 to ADR-15) and Technical Risk Register with mitigations |
| **[deployment.md](deployment.md)** | Deployment & Release Plan: `DEPLOY_PROFILE=lite\|full`, Stage 1 Render Blueprint (`render.yaml`), Stage 2 Docker Compose + Caddy VPS, Stage 3 Kubernetes/Cloud scale-out, and CI/CD |

---

## 1. Executive Summary & Target SLO Matrix

The LLM Gateway is a stateless, OpenAI-compatible **Python 3.12+ / FastAPI** API gateway backed by **Redis 7**, **PostgreSQL 16 (`pgvector`)**, **Prometheus**, **Grafana**, **OpenTelemetry**, and a **React + TypeScript** Admin Dashboard (with an interactive Live Playground). Clients switch only `base_url` and `api_key` (`lgw_live_*`) in any OpenAI SDK to route across **OpenAI, Anthropic, Gemini, Groq, and local vLLM/Ollama** with zero client code changes.

Every phase below is gated against these measurable targets:

| ID | Target Metric | Threshold | Primary Layer(s) | Verification Method | Target Phase |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **SLO-1** | Proxy overhead (non-ML, cache miss) | `< 15 ms` P95 at `500+` concurrent SSE streams, `< 1%` drops | L1, L7 | `k6` SSE load test against mock fast upstream | Phase 1, 8 |
| **SLO-2** | Exact cache hit latency | `< 10 ms` P95, `0` cross-tenant leaks | L2, L5 | Integration + `k6` exact-hit benchmark + tenant-isolation tests | Phase 5, 8 |
| **SLO-3** | Semantic cache hit latency & precision | `< 35 ms` P95, `>= 95%` precision at `>= 0.96` cosine sim, `30–40%` spend reduction on repeat queries | L5 | Paraphrase benchmark dataset (labeled positives/negatives) | Phase 5, 8 |
| **SLO-4** | Atomic RPM/TPM/USD rate limiter | `< 2 ms` P95, `0` race-condition overruns | L3 | 100-coroutine parallel burst test hitting exact limit | Phase 3 |
| **SLO-5** | Cost estimation & billing accuracy | `< 2%` variance vs upstream invoice; hard stop at `100%`, soft alert at `80%` | L3, L8 | Golden token/cost reconciliation test suite across all 5 providers | Phase 3, 8 |
| **SLO-6** | PII & secret redaction | `>= 95%` recall, `< 2%` false positive rate | L4, L8 | Labeled synthetic PII/secret benchmark corpus (JSON + split SSE) | Phase 6 |
| **SLO-7** | Prompt-injection detection | `>= 90%` block rate in `< 30 ms` P95 | L4 | Curated injection + benign eval dataset via ONNX worker | Phase 6 |
| **SLO-8** | Availability under provider outages | `>= 99.5%` success under `20%` simulated provider failures | L6 | Fault-injected mock providers + Locust/k6 chaos suite | Phase 4, 8 |
| **SLO-9** | EWMA latency routing improvement | `20–35%` P95 TTFT reduction across heterogeneous upstreams | L6 | Multi-provider mock latency benchmark | Phase 4, 8 |
| **SLO-10** | Cost alias savings | `25%+` lower avg per-request cost using `cheap`/`fast` routing policies | L6 | Workload replay comparing direct flagship vs alias routing | Phase 4, 8 |
| **SLO-11** | Full observability coverage | `100%` requests traced, metered & logged asynchronously with redacted snippets | L9 | End-to-end audit reconciliation + Prometheus/OTel verification | Phase 7 |

---

## 2. Repository & Project Structure

```text
llm-gateway/
├── README.md
├── docs/
│   ├── plan.md                            # Master project plan & phase roadmap
│   ├── hld.md                             # High-Level Design
│   ├── lld.md                             # Low-Level Design
│   ├── decisions-and-tradeoffs.md         # ADRs (01–15) & Risk Register
│   └── deployment.md                      # Render -> Docker Compose -> K8s deployment plan
├── pyproject.toml                         # Python 3.12+, dependencies, ruff, mypy, pytest
├── alembic.ini
├── render.yaml                            # Stage 1 Render Blueprint (Web Service, Static Site, DB, Redis)
├── docker-compose.yml                     # Local dev stack (Postgres+pgvector, Redis, Prometheus, Grafana, OTel)
├── docker-compose.prod.yml                # Stage 2 VPS production stack (+ Caddy auto-HTTPS)
├── Dockerfile                             # Multi-stage Python 3.12-slim + optional baked ONNX/spaCy models
├── .env.example
├── .github/
│   └── workflows/
│       └── ci.yml                         # ruff, mypy, pytest, frontend build, container scan
├── alembic/
│   ├── env.py
│   └── versions/                          # SQLAlchemy/Alembic migrations
├── src/
│   └── gateway/
│       ├── __init__.py
│       ├── main.py                        # FastAPI app factory & lifespan hooks
│       ├── config.py                      # Pydantic v2 BaseSettings + DEPLOY_PROFILE (lite|full)
│       ├── dependencies.py                # FastAPI DI helpers
│       ├── api/
│       │   ├── v1/
│       │   │   ├── chat.py                # POST /v1/chat/completions
│       │   │   ├── embeddings.py          # POST /v1/embeddings
│       │   │   └── models.py              # GET /v1/models
│       │   ├── admin/
│       │   │   ├── orgs.py                # /admin/v1/orgs & teams
│       │   │   ├── keys.py                # /admin/v1/keys (create, rotate, revoke)
│       │   │   ├── policies.py            # /admin/v1/guardrails & routing policies
│       │   │   ├── analytics.py           # /admin/v1/analytics & /admin/v1/logs
│       │   │   └── health.py              # /admin/v1/providers/health & circuit resets
│       │   ├── health.py                  # /health/live, /health/ready
│       │   └── errors.py                  # OpenAI-compatible error envelope & handlers
│       ├── core/
│       │   ├── pipeline.py                # End-to-end Layer 2 -> Layer 9 orchestrator
│       │   ├── context.py                 # RequestContext & immutable TenantContext
│       │   └── sse.py                     # Bounded async SSE queue, disconnect cancel, keep-alive, replay
│       ├── auth/
│       │   ├── crypto.py                  # HMAC-SHA256 + pepper, lgw_live_* / lgw_admin_* generator
│       │   ├── key_store.py               # Redis O(1) lookup + Postgres fallback + instant invalidation
│       │   └── middleware.py              # Bearer auth, RBAC, scope & model allowlist checks
│       ├── ratelimit/
│       │   ├── estimator.py               # tiktoken pre-flight token estimator + pricing lookup
│       │   ├── limiter.py                 # Async Redis Lua invoker (pre-flight & reconcile)
│       │   ├── budgets.py                 # Deduplicated 80% soft alert & 100% hard 429 cutoff
│       │   └── lua/
│       │       ├── check_and_reserve.lua  # Atomic RPM + TPM + USD micro-dollar pre-flight
│       │       ├── reconcile.lua          # Atomic post-flight TPM + USD adjustment
│       │       └── circuit_breaker.lua    # Shared CB transitions + EWMA TTFT update
│       ├── guardrails/
│       │   ├── engine.py                  # Input & output policy runner (OFF/LOG_ONLY/REDACT/BLOCK)
│       │   ├── secrets.py                 # Compiled regex + Luhn + Shannon entropy scanner
│       │   ├── pii.py                     # Presidio NER (full) / Regex PII (lite) detector
│       │   ├── vault.py                   # Encrypted ephemeral reversible PII vault (<EMAIL_1>)
│       │   ├── injection.py               # Heuristic rules + quantized ONNX DeBERTa client
│       │   └── stream_scanner.py          # Rolling-window overlap SSE scanner & rehydrator
│       ├── cache/
│       │   ├── canonical.py               # Deterministic request canonicalization & SHA-256
│       │   ├── exact.py                   # Tier-1 Redis exact cache (all turns)
│       │   ├── semantic.py                # Tier-2 pgvector HNSW cache (single-turn only)
│       │   └── manager.py                 # Two-tier coordinator, bypass rules, async write-back
│       ├── routing/
│       │   ├── router.py                  # Direct, alias, EWMA latency, cost router
│       │   ├── circuit_breaker.py         # Redis-backed CLOSED/OPEN/HALF_OPEN manager
│       │   └── failover.py                # Backoff + jitter + pre-first-token SSE failover
│       ├── providers/
│       │   ├── base.py                    # BaseProviderAdapter protocol & Canonical IR models
│       │   ├── credentials.py             # CredentialResolver (env vars now; BYOK-ready interface)
│       │   ├── registry.py                # Provider registry & httpx HTTP/2 pool manager
│       │   ├── pricing.py                 # Versioned per-model token pricing catalog
│       │   ├── openai_adapter.py
│       │   ├── anthropic_adapter.py       # Messages API + tool_use + SSE state machine
│       │   ├── gemini_adapter.py          # generateContent + functionCall + SSE state machine
│       │   ├── groq_adapter.py
│       │   └── local_adapter.py           # vLLM / Ollama OpenAI-compatible adapter
│       ├── workers/
│       │   ├── ml_pool.py                 # ProcessPoolExecutor manager for ONNX + Presidio
│       │   ├── onnx_deberta.py            # Quantized INT8 DeBERTa prompt-injection runner
│       │   └── onnx_embedder.py           # FastEmbed bge-small-en-v1.5 runner
│       ├── db/
│       │   ├── session.py                 # AsyncEngine (asyncpg) & sessionmaker
│       │   ├── models.py                  # SQLAlchemy 2.0 ORM models + pgvector columns
│       │   └── repositories/              # Repository layer per aggregate
│       └── observability/
│           ├── metrics.py                 # Multiprocess-safe Prometheus metrics
│           ├── tracing.py                 # OpenTelemetry SDK + per-layer spans
│           ├── logging.py                 # structlog JSON + contextvars
│           └── audit_writer.py            # Bounded async batch writer to PostgreSQL
├── frontend/                              # React + TypeScript + Vite + Tailwind Admin Dashboard
│   ├── package.json
│   ├── vite.config.ts
│   └── src/
│       ├── api/                           # Typed /admin/v1/* & /v1/* playground client
│       ├── pages/                         # Overview, Playground, Keys, Routing & Health, Guardrails, Logs
│       └── components/
├── infra/
│   ├── caddy/
│   │   └── Caddyfile                      # Auto-HTTPS + zero-buffer SSE reverse proxy
│   ├── prometheus/
│   │   └── prometheus.yml
│   ├── grafana/
│   │   ├── provisioning/
│   │   └── dashboards/                    # Pre-built JSON dashboards
│   └── otel/
│       └── otel-collector-config.yml
├── scripts/
│   ├── download_models.py                 # Pre-fetch ONNX DeBERTa, FastEmbed & spaCy weights
│   └── seed_dev.py                        # Seed org, team, admin/dev keys, policies & pricing
└── tests/
    ├── unit/                              # Pure unit tests (adapters, Lua, stream scanner, canonicalizer)
    ├── integration/                       # Testcontainers (Redis 7 + Postgres/pgvector) + mock providers
    ├── benchmarks/                        # Guardrail accuracy, semantic cache precision, Lua concurrency
    └── load/
        ├── k6_sse_streaming.js            # 500+ concurrent SSE streams + overhead measurement
        ├── k6_cache_hits.js               # Exact & semantic cache latency test
        └── locust_chaos.py                # 20% upstream fault injection & failover verification
```

---

## 3. Phase-Wise Implementation Roadmap

```mermaid
flowchart LR
    P0["Phase 0\nFoundation & CI"] --> P1["Phase 1\n5 Providers & SSE"]
    P1 --> P2["Phase 2\nAuth & Virtual Keys"]
    P2 --> P3["Phase 3\nLua Limits & Budgets"]
    P3 --> P4["Phase 4\nRouting & Failover"]
    P4 --> P5["Phase 5\nTwo-Tier Cache"]
    P5 --> P6["Phase 6\nInput/Out Guardrails"]
    P6 --> P7["Phase 7\nObservability & UI"]
    P7 --> P8["Phase 8\nLoad/Chaos & Cloud"]
    P8 --> M2["Model 2 SaaS\nJWT + BYOK Live"]
```

Each phase delivers a runnable, verified vertical slice. No phase begins until the previous phase's exit criteria pass.

---

### Phase 0: Foundation, Repo Scaffolding & Local Infrastructure
**Goal:** Establish a reproducible development, container, and CI environment with all supporting services running cleanly.

**Deliverables:**
- `pyproject.toml` with Python 3.12+, FastAPI, Uvicorn, Pydantic v2, `httpx[http2]`, `orjson`, `redis`, `sqlalchemy[asyncio]`, `asyncpg`, `alembic`, `pgvector`, `structlog`, `tiktoken`, `ruff`, `mypy`, `pytest`, `pytest-asyncio`.
- `docker-compose.yml` running `postgres` (`pgvector/pgvector:pg16`), `redis` (`redis:7-alpine` with AOF), `prometheus`, `grafana`, and `otel-collector` with healthchecks.
- `src/gateway/config.py` (typed Pydantic settings with `DEPLOY_PROFILE=lite|full`) and `.env.example`.
- `src/gateway/main.py` (FastAPI app factory, `ORJSONResponse`, lifespan startup/shutdown hooks for Redis, Postgres, and `httpx` pools).
- `src/gateway/api/health.py` (`/health/live`, `/health/ready`) and `src/gateway/api/errors.py` (unified OpenAI error envelope).
- `src/gateway/observability/logging.py` (`structlog` JSON + `X-Gateway-Request-ID` middleware).
- Multi-stage `Dockerfile`, initial `render.yaml`, and `.github/workflows/ci.yml` (`ruff`, `mypy`, `pytest`).

**Exit Criteria:**
- `docker compose up -d` starts all infrastructure containers healthy.
- `GET /health/live` and `GET /health/ready` return `200 OK` with dependency checks.
- `ruff check`, `mypy src`, and baseline `pytest` pass with 0 errors.

---

### Phase 1: Core OpenAI-Compatible Proxy, 5 Provider Adapters & SSE Streaming
**Goal:** Achieve full OpenAI SDK drop-in compatibility (`base_url` + `api_key` swap) across all 5 providers for JSON, SSE streaming, tool calling, structured outputs, and embeddings.

**Deliverables:**
- `src/gateway/providers/base.py`: Canonical IR Pydantic v2 models (`CanonicalChatRequest`, `CanonicalChatResponse`, `CanonicalStreamChunk`, `CanonicalEmbeddingRequest/Response`, `ToolDefinition`, `ToolCall`).
- `src/gateway/providers/credentials.py`: `CredentialResolver` protocol with environment-variable implementation (decoupled for future per-org BYOK).
- `src/gateway/providers/registry.py`: Provider registry managing persistent `httpx.AsyncClient(http2=True)` pools with tuned connection limits and timeouts.
- 5 Provider Adapters:
  1. `openai_adapter.py` (native pass-through + `stream_options: {"include_usage": true}`)
  2. `anthropic_adapter.py` (Messages API, system extraction, `tool_use`/`tool_result` mapping, full SSE state machine)
  3. `gemini_adapter.py` (`generateContent`/`streamGenerateContent?alt=sse`, `functionCall`/`functionResponse`, `responseSchema`, SSE translation)
  4. `groq_adapter.py` (OpenAI-compatible + Groq usage/header handling)
  5. `local_adapter.py` (`vLLM` / `Ollama` OpenAI-compatible adapter with configurable `base_url`)
- `src/gateway/core/sse.py`: Bounded `asyncio.Queue(maxsize=64)` SSE handler with `request.is_disconnected()` cancellation, `: keep-alive\n\n` heartbeats, and `X-Accel-Buffering: no`.
- Endpoints: `POST /v1/chat/completions`, `POST /v1/embeddings`, `GET /v1/models`.

**Exit Criteria:**
- Official `openai` Python SDK works unmodified against `http://localhost:8000/v1` across all 5 adapters (JSON, SSE streaming, early-disconnect cancellation, tool calling, structured JSON outputs, embeddings).
- Unit tests cover 100% of Anthropic and Gemini SSE state-machine edge cases.

---

### Phase 2: Multi-Tenant Auth, Virtual API Keys & Control Plane Foundation
**Goal:** Enforce multi-tenant isolation, `HMAC-SHA256` virtual API keys (`lgw_live_*` and `lgw_admin_*`), RBAC, and model allowlists with O(1) Redis lookups.

**Deliverables:**
- Alembic migration `0001_core_tenant_schema.py`: `organizations`, `teams`, `api_keys`, `guardrail_policies`, `routing_policies`, `model_catalog`.
- `src/gateway/auth/crypto.py`: Cryptographic `lgw_live_*` / `lgw_admin_*` key generator + `HMAC-SHA256(pepper, raw_key)` hashing.
- `src/gateway/auth/key_store.py`: Redis `O(1)` lookup (`TTL 300s`) with PostgreSQL read-through fallback and immediate Redis `DEL` on revocation/update.
- `src/gateway/auth/middleware.py`: Extracts Bearer token, validates active/expiry state, attaches immutable `TenantContext`, enforces RBAC (`super_admin`, `org_admin`, `team_admin`, `developer`, `readonly`), endpoint scopes, and `allowed_models`.
- Control Plane CRUD endpoints: `/admin/v1/orgs`, `/admin/v1/orgs/{id}/teams`, `/admin/v1/keys` (create returning raw key once, rotate with grace period, instant revoke).
- `scripts/seed_dev.py`: Seeds sample org, team, admin/dev virtual keys, default policies, and `model_catalog` pricing.

**Exit Criteria:**
- Virtual key lookup P95 `< 2 ms` via Redis cache.
- Revoked key is rejected (`401`) on the very next request; rotated old key works during grace window and fails after expiry.
- Cross-org admin requests and disallowed model requests return `403`.
- Upstream provider keys never leak in any response, header, or error payload.

---

### Phase 3: Distributed Rate Limiting, Token Estimation & USD Budget Enforcement
**Goal:** Guarantee zero race-condition RPM/TPM/USD enforcement across concurrent workers with `< 2%` billing variance.

**Deliverables:**
- `src/gateway/providers/pricing.py`: Cached `model_catalog` pricing lookup returning micro-dollars per input/output token.
- `src/gateway/ratelimit/estimator.py`: `tiktoken` pre-flight prompt token estimator + bounded output token reservation.
- `src/gateway/ratelimit/lua/check_and_reserve.lua` & `reconcile.lua`: Pre-loaded via `SCRIPT LOAD` (`EVALSHA`).
- `src/gateway/ratelimit/limiter.py` & `budgets.py`: Hierarchical Key/Team/Org enforcement, standard `X-RateLimit-*` and `Retry-After` headers, deduplicated `80%` soft alert webhook, and hard `429` cutoff at `100%`.
- Post-flight reconciliation wired into JSON completions, SSE completions, early disconnects, cache hits, and guardrail blocks.

**Exit Criteria:**
- Concurrency burst test: 100 concurrent tasks hitting RPM=20 yield **exactly 20 successes and 80 `429`s** (0 overruns); same for TPM and daily USD cap with Lua P95 `< 2 ms`.
- Billing reconciliation across all 5 providers maintains `< 2%` variance.
- Soft alert fires exactly once at `80%` per billing period.

---

### Phase 4: Routing Engine, Shared Redis Circuit Breakers & Pre-First-Token Failover
**Goal:** Deliver direct, alias (`fast`, `cheap`), EWMA TTFT latency, and cost routing with shared Redis circuit breakers achieving `>= 99.5%` uptime under `20%` provider outages.

**Deliverables:**
- `src/gateway/ratelimit/lua/circuit_breaker.lua`: Shared Redis `CLOSED -> OPEN (5 retryable failures) -> HALF_OPEN (30s cooldown, single probe) -> CLOSED` state machine + EWMA TTFT (`alpha = 0.2`).
- `src/gateway/routing/circuit_breaker.py`: Retryable (`429`/`5xx`/timeouts) vs non-retryable (`400`/`422`) error classifier.
- `src/gateway/routing/router.py`: Direct, alias, latency (with 5% exploration epsilon), and cost-optimized routing with capability filtering (`tools`, `json_schema`, `context_window`).
- `src/gateway/routing/failover.py`: Exponential backoff + full jitter, **pre-first-token SSE failover** (pulls first chunk before committing HTTP `200` headers), and mid-stream partial error event (`partial: true`).
- Control Plane endpoints: `/admin/v1/routing/policies`, `/admin/v1/providers/health`, `/admin/v1/providers/{provider}/{model}/circuit/reset`.

**Exit Criteria:**
- Multi-worker circuit breaker test confirms state synchronization across workers and single-probe recovery.
- Client `400` errors never trip circuits or trigger failover.
- Pre-first-token SSE failover silently switches providers with `X-Gateway-Fallback-Count: 1`; mid-stream cuts emit clean partial SSE error events.
- `20%` injected upstream failure chaos test achieves `>= 99.5%` success; EWMA latency routing demonstrates `20–35%` P95 TTFT reduction.

---

### Phase 5: Two-Tier Caching (Redis Exact + pgvector Semantic Cache)
**Goal:** Cut inference spend and latency via tenant-isolated Exact (`< 10 ms`, all turns) and Semantic (`< 35 ms`, single-turn, `>= 95%` precision) caching.

**Deliverables:**
- Alembic migration `0002_semantic_cache.py`: `vector` extension, `semantic_cache` table (`vector(384)`), HNSW cosine index, and `(org_id, model, system_prompt_hash, expires_at)` composite index.
- `src/gateway/workers/ml_pool.py` & `onnx_embedder.py`: `ProcessPoolExecutor` preloading FastEmbed ONNX (`BAAI/bge-small-en-v1.5`) for `DEPLOY_PROFILE=full` (with optional upstream embedding adapter in `lite`).
- `src/gateway/cache/canonical.py`, `exact.py`, `semantic.py`, `manager.py`:
  - Strict `(org_id, model, system_prompt_hash)` scoping.
  - `SET LOCAL hnsw.iterative_scan = relaxed_order` on `pgvector` lookups (`>= 0.96` cosine similarity).
  - Bypass on `temperature > 0.2`, PII detected, `n > 1`, or `no-cache` header.
  - Cached JSON-to-SSE chunk replay when `stream=true`, async write-back, and TPM/USD reservation refund on hit.
- Control Plane endpoint: `POST /admin/v1/cache/invalidate`.

**Exit Criteria:**
- Exact cache P95 `< 10 ms`; Semantic cache P95 `< 35 ms`.
- Cross-tenant and cross-system-prompt isolation tests confirm `0` false leaks.
- Paraphrase benchmark achieves `>= 95%` precision at `0.96` threshold; single-turn restriction prevents multi-turn follow-up false hits.
- Cached SSE replay parses identically in the official OpenAI SDK.

---

### Phase 6: Input & Output Guardrails, PII Vault & Prompt-Injection Detection
**Goal:** Redact/block secrets & PII (`>= 95%` recall, `< 2%` FP) and block prompt-injection attacks (`>= 90%` in `< 30 ms` P95) across JSON and SSE without blocking the event loop.

**Deliverables:**
- `src/gateway/guardrails/secrets.py`: Compiled regex + Luhn + Shannon entropy secret scanner.
- `src/gateway/guardrails/pii.py` & `vault.py`: Presidio NER (in ML worker pool for `full` profile; regex PII for `lite`) + AES-GCM ephemeral PII vault (`<EMAIL_1>`, `<SSN_1>`) with post-request cleanup.
- `src/gateway/workers/onnx_deberta.py` & `guardrails/injection.py`: Fast heuristic pre-filter + quantized INT8 ONNX DeBERTa (`ProtectAI/deberta-v3-base-prompt-injection-v2`) with head+tail 512-token windowing.
- `src/gateway/guardrails/stream_scanner.py`: Rolling-window overlap SSE buffer (`64–128` char holdback) catching split-chunk secrets/PII and rehydrating split `<ENTITY_N>` tokens seamlessly.
- `src/gateway/guardrails/engine.py` & `/admin/v1/guardrails/policies` CRUD.

**Exit Criteria:**
- PII & secret benchmark achieves `>= 95%` recall and `< 2%` false positives.
- Split-chunk SSE tests prove secrets and placeholders split across 4 arbitrary chunks are caught/rehydrated 100% of the time.
- Prompt-injection eval dataset achieves `>= 90%` block rate in `< 30 ms` P95 without degrading concurrent SSE latency.
- PII-detected requests never write to exact cache, semantic cache, or unredacted audit logs.

---

### Phase 7: Observability, Async Audit Logging & React Admin Dashboard (+ Playground)
**Goal:** Deliver real-time per-team cost, cache savings, latency, guardrail, and provider health visibility via Prometheus/Grafana/OTel and a full React + TypeScript web UI.

**Deliverables:**
- Alembic migration `0003_request_logs_partitioned.py`: Range-partitioned `request_logs` table.
- `src/gateway/observability/metrics.py` (multiprocess Prometheus `/metrics`), `tracing.py` (OTel OTLP spans L1–L9), `audit_writer.py` (bounded async `asyncpg` batch writer with graceful `SIGTERM` flush).
- Provisioned Grafana dashboards (`infra/grafana/dashboards/`): *Gateway Overview & SLOs*, *Cost & Cache Savings*, *Providers & Guardrails*.
- Control Plane Analytics endpoints: `/admin/v1/analytics/summary`, `/admin/v1/logs`.
- `frontend/` (**React + TypeScript + Vite + Tailwind CSS**) authenticated via `lgw_admin_*` key:
  - **Overview:** KPI cards (Spend, Cache Savings $, P95 TTFT, RPM, Uptime) + time-series charts.
  - **Live Playground:** Interactive browser chat tester calling `/v1/chat/completions` (SSE streaming) and displaying live badges for `Provider`, `Model`, `Cache Status`, `Latency/TTFT`, `Cost USD`, `Fallback Count`, and `Guardrail Actions`.
  - **Virtual Keys & Quotas:** Create/copy-once modal, rotate, revoke, edit RPM/TPM/USD budgets & model allowlists.
  - **Routing & Provider Health:** Live circuit breaker badges (`CLOSED`/`OPEN`/`HALF_OPEN`), EWMA TTFT table, circuit reset, alias/fallback editor.
  - **Guardrails & Audit Logs:** Policy editor (`BLOCK`/`REDACT`/`LOG_ONLY`) and searchable redacted audit log explorer.

**Exit Criteria:**
- `100%` of requests appear in Prometheus, OTel traces, and `request_logs` with zero synchronous latency regression.
- Grafana auto-provisions all 3 dashboards on `docker compose up`.
- React Dashboard passes `tsc --noEmit` and `npm run build`, and every page (including Live Playground) works end-to-end.

---

### Phase 8: Load Testing, Chaos Engineering, Security Hardening & Production Deployment
**Goal:** Empirically validate all 11 SLOs under concurrency and fault injection, harden security, and deploy live on Render (with VPS Docker Compose ready).

**Deliverables:**
- `tests/load/k6_sse_streaming.js` (`500+` concurrent SSE streams, `< 15 ms` P95 proxy overhead, `< 1%` drops).
- `tests/load/k6_cache_hits.js` (Exact `< 10 ms`, Semantic `< 35 ms`).
- `tests/load/locust_chaos.py` (`20%` upstream outages, `>= 99.5%` uptime).
- Security hardening: request size limits (`10 MB`), strict dashboard CORS, admin rate limits, cross-tenant penetration tests, non-root `Dockerfile`, `docker-compose.prod.yml` + `infra/caddy/Caddyfile`, and verified `render.yaml` deployment.
- Final SLO Benchmark Report recording measured numbers vs Section 1 targets.

**Exit Criteria:**
- All 11 SLOs pass against the Dockerized production stack with reproducible test commands.
- Live Render deployment (API + Static React Dashboard + Managed Postgres/Redis) passes smoke tests; CI pipeline green on `main`.
