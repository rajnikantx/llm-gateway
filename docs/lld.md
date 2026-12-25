# Low-Level Design (LLD) — LLM Gateway

> **Related Docs:** [High-Level Design](hld.md) · [Decisions & Tradeoffs](decisions-and-tradeoffs.md) · [SLO Report](slo-report.md)

---

## 1. Repository & Folder Structure

```text
llm-gateway/
├── README.md
├── docs/
│   ├── hld.md                             # High-Level Design & request lifecycle flows
│   ├── lld.md                             # Low-Level Design (schema, Lua, IR, guardrails, APIs)
│   ├── decisions-and-tradeoffs.md         # ADRs (01–15) & Technical Risk Register
│   ├── slo-report.md                      # SLO verification scorecard & load/chaos commands
│   └── images/
│       ├── how-it-works.jpg               # Workflow & key-swap overview diagram
│       └── system-architecture.png        # End-to-end system architecture diagram
├── pyproject.toml                         # Python 3.12+, dependencies, ruff, mypy, pytest
├── alembic.ini
├── render.yaml                            # Render Blueprint (Web Service, Static Site, Redis)
├── docker-compose.yml                     # Local dev stack (Postgres+pgvector, Redis, Prometheus, Grafana, OTel)
├── docker-compose.prod.yml                # Self-hosted VPS production stack (+ Caddy auto-HTTPS)
├── Dockerfile                             # Multi-stage Python 3.12-slim + optional baked ONNX/spaCy models
├── .env.example
├── .github/
│   └── workflows/
│       └── ci.yml                         # ruff, mypy, pytest, frontend tsc & Vite build
├── alembic/
│   ├── env.py
│   └── versions/
│       ├── 0001_core_tenant_schema.py     # Organizations, teams, api_keys, policies, model_catalog
│       ├── 0002_semantic_cache.py         # pgvector extension & HNSW semantic_cache table
│       ├── 0003_request_logs_partitioned.py # Monthly range-partitioned audit & cost logs
│       └── 0004_saas_users_and_byok.py    # SaaS users & AES-256-GCM encrypted BYOK credentials
├── src/
│   └── gateway/
│       ├── main.py                        # FastAPI app factory & lifespan hooks
│       ├── config.py                      # Pydantic v2 settings, DEPLOY_PROFILE & asyncpg URL normalization
│       ├── api/
│       │   ├── auth_routes.py             # /auth/signup, /auth/login, /auth/me (PBKDF2 + HS256 JWT)
│       │   ├── health.py                  # /health/live, /health/ready
│       │   ├── errors.py                  # OpenAI-compatible error envelope & handlers
│       │   ├── security.py                # Request size limits & admin rate-limit guard
│       │   ├── v1/
│       │   │   ├── chat.py                # POST /v1/chat/completions (JSON + SSE streaming)
│       │   │   ├── embeddings.py          # POST /v1/embeddings
│       │   │   └── models.py              # GET /v1/models
│       │   └── admin/
│       │       ├── orgs.py                # /admin/v1/orgs & teams
│       │       ├── keys.py                # /admin/v1/keys (mint, rotate, revoke)
│       │       ├── providers.py           # /admin/v1/providers/credentials (encrypted BYOK CRUD)
│       │       ├── routing.py             # /admin/v1/routing/policies
│       │       ├── guardrails.py          # /admin/v1/guardrails/policies
│       │       ├── cache.py               # /admin/v1/cache/invalidate
│       │       ├── analytics.py           # /admin/v1/analytics/summary & /admin/v1/logs
│       │       └── health.py              # /admin/v1/providers/health & circuit resets
│       ├── core/
│       │   ├── context.py                 # RequestContext & immutable TenantContext
│       │   ├── redis_client.py            # Async Redis/Valkey wrapper & Lua script loader
│       │   └── sse.py                     # Bounded async SSE queue, disconnect cancel, keep-alive, replay
│       ├── auth/
│       │   ├── crypto.py                  # HMAC-SHA256 + pepper, lgw_live_* / lgw_admin_* generator
│       │   ├── jwt_auth.py                # PBKDF2-SHA256 password hashing & HS256 JWT tokens
│       │   ├── key_store.py               # Redis O(1) lookup + Postgres fallback + instant invalidation
│       │   └── middleware.py              # Bearer virtual-key & JWT auth, RBAC, model allowlists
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
│       │   ├── vault.py                   # AES-256-GCM ephemeral reversible PII vault (<EMAIL_1>)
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
│       │   ├── credentials.py             # Per-org AES-256-GCM ByokCredentialResolver (+ env fallback)
│       │   ├── registry.py                # Provider registry & httpx HTTP/2 pool manager
│       │   ├── pricing.py                 # Versioned per-model token pricing catalog
│       │   ├── openai_compat.py           # Shared OpenAI-compatible streaming/JSON helpers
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
│       │   └── models.py                  # SQLAlchemy 2.0 ORM models + pgvector columns
│       └── observability/
│           ├── metrics.py                 # Multiprocess-safe Prometheus metrics
│           ├── tracing.py                 # OpenTelemetry SDK + per-layer spans
│           ├── logging.py                 # structlog JSON + contextvars
│           └── audit_writer.py            # Bounded async batch writer to PostgreSQL
├── frontend/                              # React + TypeScript + Vite + Tailwind Operations Console
│   ├── public/favicon.svg                 # Custom geometric SVG gateway logo
│   └── src/
│       ├── App.tsx                        # Sidebar layout, theme toggle (Dark/Light), auth gate
│       ├── api/client.ts                  # Typed /auth/*, /admin/v1/* & /v1/* playground client
│       └── pages/                         # Auth, Overview, ProviderKeys, Keys, Playground, Routing, Guardrails, Logs
├── infra/
│   ├── caddy/Caddyfile                    # Auto-HTTPS + zero-buffer SSE reverse proxy
│   ├── prometheus/                        # Local & production Prometheus scrape configs
│   ├── grafana/                           # Provisioning & pre-built JSON dashboards
│   └── otel/otel-collector-config.yml
├── scripts/
│   ├── download_models.py                 # Pre-fetch ONNX DeBERTa, FastEmbed & spaCy weights
│   └── mock_upstream_server.py            # Configurable fault/latency upstream for load & chaos tests
└── tests/
    ├── unit/                              # 50 automated unit tests covering Phases 0–9 (SaaS + BYOK)
    └── load/                              # k6 SSE streaming, k6 cache hits, Locust chaos suite
```

---

## 2. PostgreSQL 16 + `pgvector` Data Model

All primary keys use `UUID`. Timestamps are UTC `TIMESTAMPTZ`. Monetary amounts use `NUMERIC(14, 8)` in PostgreSQL and integer **micro-dollars** (`$1 = 1_000_000`) in Redis to prevent floating-point drift.

```mermaid
erDiagram
    organizations ||--o{ users : "has"
    organizations ||--o{ teams : "contains"
    organizations ||--o{ provider_credentials : "encrypts BYOK"
    organizations ||--o{ guardrail_policies : "defines"
    organizations ||--o{ routing_policies : "defines"
    organizations ||--o{ api_keys : "issues"
    organizations ||--o{ semantic_cache : "scopes"
    organizations ||--o{ request_logs : "audits"
    teams ||--o{ api_keys : "groups"
    guardrail_policies ||--o{ api_keys : "protects"
    routing_policies ||--o{ api_keys : "routes"
    api_keys ||--o{ request_logs : "attributes"

    organizations {
        uuid id PK
        text name UK
        numeric daily_budget_usd
        numeric monthly_budget_usd
    }
    users {
        uuid id PK
        uuid org_id FK
        text email UK
        text password_hash
        string role
    }
    provider_credentials {
        uuid id PK
        uuid org_id FK
        string provider
        text encrypted_api_key
        string key_hint
    }
    api_keys {
        uuid id PK
        uuid org_id FK
        string key_prefix
        string key_hash UK
        int rpm_limit
        int tpm_limit
        numeric daily_budget_usd
    }
    semantic_cache {
        uuid id PK
        uuid org_id
        text model
        vector prompt_embedding
        jsonb response_payload
    }
    request_logs {
        uuid id PK
        uuid org_id
        uuid api_key_id
        string resolved_provider
        string cache_status
        numeric cost_usd
        int latency_ms
    }
```

```sql
CREATE EXTENSION IF NOT EXISTS vector;

-- 1. Organizations & Teams
CREATE TABLE organizations (
    id                 UUID PRIMARY KEY,
    name               TEXT NOT NULL UNIQUE,
    monthly_budget_usd NUMERIC(12, 4),
    daily_budget_usd   NUMERIC(12, 4),
    alert_webhook_url  TEXT,
    store_log_previews BOOLEAN NOT NULL DEFAULT TRUE,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE teams (
    id                          UUID PRIMARY KEY,
    org_id                      UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name                        TEXT NOT NULL,
    monthly_budget_usd          NUMERIC(12, 4),
    daily_budget_usd            NUMERIC(12, 4),
    default_guardrail_policy_id UUID,
    default_routing_policy_id   UUID,
    created_at                  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (org_id, name)
);

-- 2. Guardrail & Routing Policies
CREATE TABLE guardrail_policies (
    id                  UUID PRIMARY KEY,
    org_id              UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name                TEXT NOT NULL,
    secrets_mode        TEXT NOT NULL DEFAULT 'REDACT',    -- OFF | LOG_ONLY | REDACT | BLOCK
    pii_mode            TEXT NOT NULL DEFAULT 'REDACT',    -- OFF | LOG_ONLY | REDACT | BLOCK
    pii_entities        TEXT[] NOT NULL DEFAULT ARRAY['EMAIL_ADDRESS','PHONE_NUMBER','US_SSN','CREDIT_CARD','PERSON'],
    rehydrate_pii       BOOLEAN NOT NULL DEFAULT FALSE,
    injection_mode      TEXT NOT NULL DEFAULT 'BLOCK',     -- OFF | LOG_ONLY | BLOCK
    injection_threshold REAL NOT NULL DEFAULT 0.85,
    output_scan_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    on_ml_error         TEXT NOT NULL DEFAULT 'FAIL_OPEN', -- FAIL_OPEN | FAIL_CLOSED
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE routing_policies (
    id              UUID PRIMARY KEY,
    org_id          UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name            TEXT NOT NULL,
    strategy        TEXT NOT NULL DEFAULT 'direct',    -- direct | alias | latency | cost
    aliases         JSONB NOT NULL DEFAULT '{}'::jsonb,
    fallback_chains JSONB NOT NULL DEFAULT '{}'::jsonb,
    max_retries     INT NOT NULL DEFAULT 2,
    timeout_ms      INT NOT NULL DEFAULT 30000,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 3. Virtual API Keys (Data Plane: lgw_live_* | Control Plane: lgw_admin_*)
CREATE TABLE api_keys (
    id                  UUID PRIMARY KEY,
    org_id              UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    team_id             UUID REFERENCES teams(id) ON DELETE SET NULL,
    name                TEXT NOT NULL,
    key_prefix          TEXT NOT NULL,                      -- e.g. 'lgw_live_9a4f' or 'lgw_admin_3c1b'
    key_hash            TEXT NOT NULL UNIQUE,               -- hex(HMAC-SHA256(pepper, raw_key))
    role                TEXT NOT NULL DEFAULT 'developer',  -- super_admin | org_admin | team_admin | developer | readonly
    scopes              TEXT[] NOT NULL DEFAULT ARRAY['chat','embeddings','models'],
    allowed_models      TEXT[],                             -- NULL = all models permitted
    rpm_limit           INT NOT NULL DEFAULT 60,
    tpm_limit           INT NOT NULL DEFAULT 100000,
    daily_budget_usd    NUMERIC(12, 4),
    monthly_budget_usd  NUMERIC(12, 4),
    guardrail_policy_id UUID REFERENCES guardrail_policies(id) ON DELETE SET NULL,
    routing_policy_id   UUID REFERENCES routing_policies(id) ON DELETE SET NULL,
    billing_tag         TEXT,
    is_active           BOOLEAN NOT NULL DEFAULT TRUE,
    expires_at          TIMESTAMPTZ,                        -- dual-active rotation grace window
    revoked_at          TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_api_keys_org_team ON api_keys (org_id, team_id);

-- 4. Versioned Model Pricing & Capabilities Catalog
CREATE TABLE model_catalog (
    id                     UUID PRIMARY KEY,
    provider               TEXT NOT NULL,                   -- openai | anthropic | gemini | groq | local
    model_name             TEXT NOT NULL,                   -- upstream model ID
    canonical_name         TEXT NOT NULL,                   -- gateway canonical ID
    input_cost_per_1m_usd  NUMERIC(12, 6) NOT NULL,
    output_cost_per_1m_usd NUMERIC(12, 6) NOT NULL,
    context_window         INT NOT NULL,
    supports_tools         BOOLEAN NOT NULL DEFAULT TRUE,
    supports_json_schema   BOOLEAN NOT NULL DEFAULT TRUE,
    supports_streaming     BOOLEAN NOT NULL DEFAULT TRUE,
    is_enabled             BOOLEAN NOT NULL DEFAULT TRUE,
    effective_from         TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (provider, model_name, effective_from)
);

-- 5. Tier-2 Semantic Cache (Single-Turn Only, pgvector HNSW)
CREATE TABLE semantic_cache (
    id                 UUID PRIMARY KEY,
    org_id             UUID NOT NULL,
    model              TEXT NOT NULL,
    system_prompt_hash CHAR(64) NOT NULL,
    prompt_embedding   vector(384) NOT NULL,                -- FastEmbed BAAI/bge-small-en-v1.5
    prompt_preview     TEXT,                                -- redacted/truncated for debugging
    response_payload   JSONB NOT NULL,                      -- canonical OpenAI JSON response
    prompt_tokens      INT NOT NULL DEFAULT 0,
    completion_tokens  INT NOT NULL DEFAULT 0,
    hit_count          INT NOT NULL DEFAULT 0,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at         TIMESTAMPTZ NOT NULL
);

CREATE INDEX idx_semantic_cache_hnsw
    ON semantic_cache USING hnsw (prompt_embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);
CREATE INDEX idx_semantic_cache_scope
    ON semantic_cache (org_id, model, system_prompt_hash, expires_at);

-- 6. Audit & Cost Logs (Monthly Range-Partitioned)
CREATE TABLE request_logs (
    id                 UUID NOT NULL,
    request_id         TEXT NOT NULL,
    org_id             UUID NOT NULL,
    team_id            UUID,
    api_key_id         UUID NOT NULL,
    billing_tag        TEXT,
    endpoint           TEXT NOT NULL,                       -- /v1/chat/completions | /v1/embeddings
    requested_model    TEXT NOT NULL,
    resolved_provider  TEXT,
    resolved_model     TEXT,
    is_stream          BOOLEAN NOT NULL DEFAULT FALSE,
    status_code        INT NOT NULL,
    cache_status       TEXT NOT NULL DEFAULT 'MISS',        -- MISS | HIT_EXACT | HIT_SEMANTIC | BYPASS
    fallback_count     INT NOT NULL DEFAULT 0,
    is_partial         BOOLEAN NOT NULL DEFAULT FALSE,
    guardrail_action   TEXT,                                -- NULL | BLOCKED | REDACTED | FLAGGED
    guardrail_reasons  JSONB,
    prompt_tokens      INT NOT NULL DEFAULT 0,
    completion_tokens  INT NOT NULL DEFAULT 0,
    total_tokens       INT NOT NULL DEFAULT 0,
    cost_usd           NUMERIC(14, 8) NOT NULL DEFAULT 0,
    saved_cost_usd     NUMERIC(14, 8) NOT NULL DEFAULT 0,
    latency_ms         INT NOT NULL,
    ttft_ms            INT,
    redacted_prompt    TEXT,                                -- redacted & truncated only
    redacted_response  TEXT,                                -- redacted & truncated only
    error_code         TEXT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (id, created_at)
) PARTITION BY RANGE (created_at);

CREATE INDEX idx_request_logs_org_time ON request_logs (org_id, created_at DESC);
CREATE INDEX idx_request_logs_team_time ON request_logs (team_id, created_at DESC);
CREATE INDEX idx_request_logs_model_time ON request_logs (resolved_provider, resolved_model, created_at DESC);
```

> **pgvector Filtered-Search Correctness:** To avoid recall drop when filtering an HNSW index by `org_id`, `model`, and `system_prompt_hash`, every semantic lookup runs on **pgvector >= 0.8.0** inside a transaction executing `SET LOCAL hnsw.iterative_scan = relaxed_order; SET LOCAL hnsw.ef_search = 64;`.

---

## 3. Redis Keyspace & Atomic Lua Scripts

### 3.1 Keyspace Specification

| Domain | Key Pattern | Redis Type | Value / Fields | TTL |
| :--- | :--- | :--- | :--- | :--- |
| **Virtual Key Cache** | `lgw:key:{key_hash}` | String (JSON) | Serialized `TenantContext` + limits + policy IDs | `300s` (actively deleted on revoke/update) |
| **RPM Sliding Window** | `lgw:rl:rpm:{scope_id}` | ZSET | Member = `{request_id}`, Score = `now_ms` | `65s` |
| **TPM Token Bucket** | `lgw:rl:tpm:{scope_id}` | Hash | `tokens` (float), `last_refill_ms` (int) | `120s` |
| **Daily USD Spend** | `lgw:budget:day:{scope_id}:{YYYYMMDD}` | String (Int) | Spend in **micro-dollars** (`$1 = 1_000_000`) | `48h` |
| **Monthly USD Spend** | `lgw:budget:mon:{scope_id}:{YYYYMM}` | String (Int) | Spend in **micro-dollars** | `35d` |
| **Soft Alert Dedup** | `lgw:alert:80:{scope_id}:{period}` | String | `"1"` | Period TTL |
| **Exact Response Cache** | `lgw:cache:exact:{org_id}:{model}:{sys_hash}:{req_hash}` | String (compressed JSON) | Canonical OpenAI response + usage | Configurable (default `3600s`) |
| **Circuit Breaker State** | `lgw:cb:{provider}:{model}` | Hash | `state`, `fail_count`, `opened_at_ms`, `half_open_inflight` | `3600s` |
| **EWMA TTFT Tracker** | `lgw:ewma:ttft:{provider}:{model}` | Hash | `ewma_ms` (float), `samples` (int), `updated_at_ms` | `3600s` |
| **Ephemeral PII Vault** | `lgw:vault:{request_id}` | String (AES-GCM JSON) | `{"<EMAIL_1>": "alice@corp.com"}` | `300s` (explicitly `DEL` post-request) |

### 3.2 Atomic Lua Script 1: `check_and_reserve.lua` (Pre-Flight RPM + TPM + USD)

Executes in a **single Redis RTT** (`< 2 ms` P95) with zero race conditions:

```lua
-- KEYS[1] = rpm_zset_key
-- KEYS[2] = tpm_bucket_key
-- KEYS[3] = daily_usd_key
-- KEYS[4] = monthly_usd_key
-- ARGV = {now_ms, request_id, rpm_limit, tpm_limit, est_tokens,
--         daily_cap_micros, monthly_cap_micros, est_cost_micros}

-- 1. Sliding-Window RPM check (window = 60,000 ms)
redis.call("ZREMRANGEBYSCORE", KEYS[1], 0, now_ms - 60000)
local current_rpm = redis.call("ZCARD", KEYS[1])
if rpm_limit > 0 and current_rpm >= rpm_limit then
    local oldest = redis.call("ZRANGE", KEYS[1], 0, 0, "WITHSCORES")
    local retry_ms = oldest[2] and (tonumber(oldest[2]) + 60000 - now_ms) or 1000
    return {0, "RPM_EXCEEDED", current_rpm, 0, math.max(retry_ms, 100)}
end

-- 2. Token-Bucket TPM check (refill rate = tpm_limit / 60000 tokens per ms)
local bucket = redis.call("HMGET", KEYS[2], "tokens", "last_refill_ms")
local tokens = tonumber(bucket[1]) or tpm_limit
local last_ms = tonumber(bucket[2]) or now_ms
local elapsed = math.max(0, now_ms - last_ms)
local refilled = math.min(tpm_limit, tokens + (elapsed * tpm_limit / 60000.0))
if tpm_limit > 0 and refilled < est_tokens then
    local deficit = est_tokens - refilled
    local retry_ms = math.ceil(deficit * 60000.0 / tpm_limit)
    return {0, "TPM_EXCEEDED", current_rpm, math.floor(refilled), math.max(retry_ms, 100)}
end

-- 3. Daily & Monthly USD Budget check (integer micro-dollars)
local daily_spent = tonumber(redis.call("GET", KEYS[3]) or "0")
local monthly_spent = tonumber(redis.call("GET", KEYS[4]) or "0")
if daily_cap_micros > 0 and (daily_spent + est_cost_micros) > daily_cap_micros then
    return {0, "DAILY_BUDGET_EXCEEDED", current_rpm, math.floor(refilled), 0}
end
if monthly_cap_micros > 0 and (monthly_spent + est_cost_micros) > monthly_cap_micros then
    return {0, "MONTHLY_BUDGET_EXCEEDED", current_rpm, math.floor(refilled), 0}
end

-- 4. Commit all reservations atomically
redis.call("ZADD", KEYS[1], now_ms, request_id)
redis.call("PEXPIRE", KEYS[1], 65000)

local new_tokens = refilled - est_tokens
redis.call("HSET", KEYS[2], "tokens", new_tokens, "last_refill_ms", now_ms)
redis.call("PEXPIRE", KEYS[2], 120000)

local new_daily = redis.call("INCRBY", KEYS[3], est_cost_micros)
if redis.call("TTL", KEYS[3]) < 0 then redis.call("EXPIRE", KEYS[3], 172800) end

local new_monthly = redis.call("INCRBY", KEYS[4], est_cost_micros)
if redis.call("TTL", KEYS[4]) < 0 then redis.call("EXPIRE", KEYS[4], 3024000) end

local daily_soft = (daily_cap_micros > 0 and (new_daily * 100 >= daily_cap_micros * 80)) and 1 or 0
local monthly_soft = (monthly_cap_micros > 0 and (new_monthly * 100 >= monthly_cap_micros * 80)) and 1 or 0

return {1, "OK", current_rpm + 1, math.floor(new_tokens), 0, daily_soft, monthly_soft}
```

### 3.3 Atomic Lua Script 2: `reconcile.lua` (Post-Flight Adjustment)

On completion, cache hit, guardrail block, or early stream disconnect:
- Computes `token_delta = est_tokens - actual_tokens` (refunds unused tokens back to bucket capped at `tpm_limit`, or deducts overrun).
- Computes `cost_delta_micros = actual_cost_micros - est_cost_micros` and atomically adjusts daily and monthly spend keys (clamped `>= 0`).

---

## 4. Canonical IR & 5-Provider Schema Translation

All ingress requests are validated into a typed **OpenAI-Superset Canonical Intermediate Representation (IR)** (`CanonicalChatRequest`, `CanonicalChatResponse`, `CanonicalStreamChunk`). Each adapter translates only between Canonical IR and its upstream protocol:

| Feature | OpenAI / Groq / vLLM (Native) | Anthropic Messages (`/v1/messages`) | Google Gemini (`generateContent` / `streamGenerateContent`) |
| :--- | :--- | :--- | :--- |
| **System Prompt** | `role: "system"` / `"developer"` | Extracted & joined into top-level `system` | Extracted into `systemInstruction.parts` |
| **Roles & Tool Results** | `user`, `assistant`, `tool` | `user`, `assistant` (adjacent same-role merged; `tool` mapped to `user` with `tool_result` block) | `user`, `model` (`tool` mapped to `user` part with `functionResponse`) |
| **Tool Definitions** | `tools: [{type: "function", function: {...}}]` | `tools: [{name, description, input_schema}]` | `tools: [{functionDeclarations: [{name, description, parameters}]}]` |
| **Tool Calls (Output)** | `choices[0].message.tool_calls` | `{type: "tool_use", id, name, input}` -> OpenAI `tool_calls` | `{functionCall: {name, args}}` -> synthetic `call_<uuid>` ID + JSON-stringified `arguments` |
| **Structured JSON Output** | `response_format: {type: "json_schema" \| "json_object"}` | Forced tool schema or native structured output header | `generationConfig.responseMimeType = "application/json"` + `responseSchema` (unsupported JSON Schema keys stripped) |
| **Max Tokens** | Optional `max_tokens` / `max_completion_tokens` | **Required** `max_tokens` (gateway injects safe model default, e.g. `4096`) | `generationConfig.maxOutputTokens` |
| **SSE Streaming** | OpenAI `chat.completion.chunk` + `data: [DONE]` | Event state machine (`message_start` -> `content_block_start` -> `content_block_delta` -> `message_delta` -> `message_stop`) | `?alt=sse` JSON chunks (`candidates[0].content.parts[]` -> OpenAI deltas + final `usageMetadata`) |
| **Finish Reasons** | `stop`, `length`, `tool_calls`, `content_filter` | `end_turn`->`stop`, `max_tokens`->`length`, `tool_use`->`tool_calls` | `STOP`->`stop`, `MAX_TOKENS`->`length`, `SAFETY`/`RECITATION`->`content_filter` |

```python
class BaseProviderAdapter(Protocol):
    provider_name: str
    async def chat_completions(self, req: CanonicalChatRequest) -> CanonicalChatResponse: ...
    async def chat_completions_stream(self, req: CanonicalChatRequest) -> AsyncIterator[CanonicalStreamChunk]: ...
    async def embeddings(self, req: CanonicalEmbeddingRequest) -> CanonicalEmbeddingResponse: ...
    async def health_check(self) -> bool: ...
```

Upstream API keys are supplied via `CredentialResolver` (`providers/credentials.py`)—reading from server environment variables initially while keeping the adapter layer decoupled for future encrypted per-org BYOK.

---

## 5. Routing Engine, Circuit Breaker & SSE Failover

### Routing Strategies
1. **Direct (`provider/model` or `model`):** Routes to the requested model with optional tenant fallback chain.
2. **Alias (`fast`, `cheap`, `balanced`, `local`):** Expands from tenant `routing_policies.aliases` (or global defaults) into an ordered candidate list.
3. **Latency (`EWMA TTFT`):** Ranks healthy, capability-compatible candidates ascending by Redis `ewma_ms` (`ewma_new = 0.2 * observed_ttft + 0.8 * ewma_old`), reserving `5%` exploration traffic for unmeasured/stale healthy candidates.
4. **Cost-Optimized:** Ranks healthy, capability-compatible candidates ascending by estimated USD request cost.

### Shared Redis Circuit Breaker (`circuit_breaker.lua`)

```mermaid
stateDiagram-v2
    [*] --> CLOSED
    CLOSED --> CLOSED : Success (update EWMA TTFT)
    CLOSED --> CLOSED : Client 400/422 (never trips)
    CLOSED --> OPEN : 5 consecutive retryable failures (429 / 5xx / timeout)
    OPEN --> HALF_OPEN : 30s cooldown elapsed (1 probe allowed)
    HALF_OPEN --> CLOSED : Probe succeeds (reset fail_count = 0)
    HALF_OPEN --> OPEN : Probe fails (restart 30s cooldown)
```

- `CLOSED` -> `OPEN` after `5` consecutive **retryable** failures (`429`, `500`, `502`, `503`, `504`, connect/read/pool timeouts, upstream `401`/`403` bad provider key).
- Client `400`/`422`/context-length errors **never** trip the circuit breaker or trigger failover.
- `OPEN` -> `HALF_OPEN` after `30,000 ms` cooldown; Redis enforces `half_open_inflight == 0` so exactly **one** probe request tests recovery across all workers.

### Pre-First-Token SSE Failover
Because HTTP status codes and headers cannot change after body bytes are flushed:
1. The failover executor opens the upstream stream and **awaits the first valid `CanonicalStreamChunk`** before returning `StreamingResponse`.
2. Any error before that first chunk triggers exponential backoff + full jitter and switches to the next candidate silently (`X-Gateway-Fallback-Count` incremented).
3. Once the first chunk arrives, HTTP `200` + accurate `X-Gateway-*` headers are committed and streaming begins immediately.
4. If the upstream drops **mid-stream**, the gateway records the CB failure, emits `event: error\ndata: {"error": {"type": "upstream_stream_interrupted", "partial": true}}\n\n`, reconciles partial tokens, and closes cleanly.

---

## 6. Two-Tier Caching Internals

```mermaid
flowchart TD
    Req["Incoming Sanitized Request"] --> Gate{"Cache Eligible?\ntemp <= 0.2 · n = 1 · No PII · No bypass"}
    Gate -- "No" --> Bypass["BYPASS -> Forward to Routing Engine"]
    Gate -- "Yes" --> T1["Tier-1: Redis Exact Lookup (< 10 ms)\norg_id + model + sys_hash + req_sha256"]
    T1 -- "Hit" --> Hit1["Return Cached Response ($0)\nRefund Reserved TPM/USD"]
    T1 -- "Miss" --> Turn{"Single-Turn Prompt?"}
    Turn -- "No (Multi-Turn)" --> Miss["MISS -> Forward to Routing Engine"]
    Turn -- "Yes" --> T2["Tier-2: pgvector HNSW Cosine Search (< 35 ms)\nSimilarity >= 0.96 · org_id Scoped"]
    T2 -- "Hit" --> Hit2["Promote to Redis + Return ($0)\nReplay SSE if stream=true"]
    T2 -- "Miss" --> Miss
```

### Cacheability Gate
A request is eligible for cache lookup/write **only if all** hold:
- `temperature <= 0.2` (bypass when `temperature > 0.2`)
- `n == 1`
- No PII or secrets detected on input (`guardrail_pii_detected == False`)
- No `Cache-Control: no-cache` or `X-Gateway-Cache: bypass` header

### Tier-1 Exact Cache (Redis, `< 10 ms` P95 — All Turns)
- Canonicalizes `{model, messages, temperature, top_p, max_tokens, response_format, tools, tool_choice, stop}` with sorted keys -> `SHA-256`.
- Key: `lgw:cache:exact:{org_id}:{model}:{system_prompt_hash}:{req_sha256}`.

### Tier-2 Semantic Cache (`pgvector` HNSW, `< 35 ms` P95 — Single-Turn Only)
- **Single-Turn Rule:** Applies only to single-turn prompts (optional `system` message + exactly `1` `user` message) to eliminate contextual false hits on short multi-turn follow-ups (`"yes"`, `"explain more"`) and guarantee `>= 95%` precision.
- Generates a normalized 384-dim `float32` embedding via FastEmbed ONNX (`BAAI/bge-small-en-v1.5`) in the ML worker pool (`full` profile).
- Executes scoped HNSW query (`similarity >= 0.96`) with `SET LOCAL hnsw.iterative_scan = relaxed_order;`.
- On hit: promotes key into Tier-1 Redis, refunds reserved TPM/USD, records `saved_cost_usd`, and—if `stream=true`—replays the cached response as standard OpenAI SSE chunks.

---

## 7. Input & Output Guardrails + SSE Rolling-Window Scanner

```mermaid
sequenceDiagram
    participant Dev as Developer App
    participant In as Input Guardrails
    participant Vault as AES-GCM PII Vault (Redis)
    participant LLM as Upstream LLM Provider
    participant Out as Rolling-Window SSE Scanner

    Dev->>In: Prompt with alice@corp.com + SSN
    In->>Vault: Store encrypted mapping (<EMAIL_1>, <SSN_1>)
    In->>LLM: Sanitized prompt with placeholders only
    LLM-->>Out: Streaming chunks (may split <EM + AIL_1>)
    Out->>Out: Hold 64-128 char overlap window & scan secrets
    Out->>Vault: Optional PII Rehydration (if policy enabled)
    Out-->>Dev: Clean, safe SSE stream
    Out->>Vault: Destroy ephemeral vault immediately
```

### Input Pipeline (Layer 4)
1. **Secrets & Entropy (`< 1 ms`, in-process):** Compiled regexes (OpenAI, Anthropic, AWS, GitHub, Stripe, JWT, PEM keys, Luhn-validated credit cards) + Shannon entropy (`H >= 4.5` on 24+ char tokens near secret keywords).
2. **PII Detection & Ephemeral Vault:** Microsoft Presidio NER in the ML worker pool (`full` profile; regex PII in `lite`). In `REDACT` mode, replaces unique entities with deterministic placeholders (`<EMAIL_1>`, `<SSN_1>`) stored in an AES-GCM encrypted request-scoped vault and sets `cache_bypass = True`.
3. **Prompt-Injection Detection (`< 30 ms` P95):** Fast heuristic pre-filter + quantized INT8 ONNX Runtime DeBERTa (`ProtectAI/deberta-v3-base-prompt-injection-v2`) running on head+tail 512-token windows (`first 256 + last 256` tokens) so suffix-injection attacks cannot bypass token limits.

### Output Pipeline & SSE Rolling-Window Buffer (Layer 8)
To prevent secrets (`"sk-pr"` + `"oj-98a..."`) or vault placeholders (`"<EM"` + `"AIL_1>"`) split across SSE chunks from escaping:
- Maintain `pending_buffer: str` with a `HOLD_CHARS = 64` tail holdback (dynamically extended up to `128` chars when an unfinished `<` or known secret prefix appears near the tail).
- On each incoming delta: append -> scan `pending_buffer` (redact or abort stream on `BLOCK`) -> rehydrate complete `<ENTITY_N>` placeholders if `rehydrate_pii=true` -> emit `pending_buffer[:-HOLD_CHARS]` -> retain tail.
- On `[DONE]`: scan, rehydrate, and flush the remaining tail before emitting final usage metadata and `data: [DONE]`.

---

## 8. HTTP API Contracts

### Data Plane (`/v1/*` — Auth: `Bearer lgw_live_*`)
- `POST /v1/chat/completions` — JSON, SSE streaming, tool calling, structured outputs.
- `POST /v1/embeddings` — Embeddings across OpenAI, Gemini, local vLLM/Ollama.
- `GET /v1/models` — Permitted models from `TenantContext.allowed_models` + aliases.

**Response Headers:**
- Always: `X-Gateway-Request-ID`, `X-Gateway-Provider`, `X-Gateway-Model`, `X-Gateway-Cache-Status`, `X-Gateway-Fallback-Count`, `X-RateLimit-*`.
- JSON: `X-Gateway-Latency-Ms`, `X-Gateway-Cost-USD`.
- SSE: `Cache-Control: no-cache`, `X-Accel-Buffering: no`; final chunk before `data: [DONE]` carries `usage` + `x_gateway: {cost_usd, latency_ms, ttft_ms, cache_status, fallback_count, partial}`.

### Control Plane (`/admin/v1/*` — Auth: `Bearer lgw_admin_*` + RBAC)
- `POST/GET/PATCH /admin/v1/orgs`, `/admin/v1/orgs/{id}/teams`
- `POST/GET /admin/v1/keys`, `POST /admin/v1/keys/{id}/rotate`, `DELETE /admin/v1/keys/{id}`
- `POST/GET/PATCH /admin/v1/guardrails/policies`, `/admin/v1/routing/policies`
- `GET /admin/v1/providers/health`, `POST /admin/v1/providers/{provider}/{model}/circuit/reset`
- `GET /admin/v1/analytics/summary`, `GET /admin/v1/logs`, `POST /admin/v1/cache/invalidate`

---

## 9. Observability & Async Audit Pipeline

- **Prometheus (`/metrics`, multiprocess via `PROMETHEUS_MULTIPROC_DIR=/dev/shm/prom`):**
  - `gateway_requests_total`, `gateway_request_duration_seconds`, `gateway_ttft_seconds`, `gateway_proxy_overhead_seconds{stage}`, `gateway_tokens_total`, `gateway_cost_usd_total`, `gateway_cache_savings_usd_total`, `gateway_guardrail_events_total`, `gateway_circuit_breaker_state`, `gateway_active_sse_streams`.
- **OpenTelemetry:** Auto-instrumentation for FastAPI, `httpx`, `redis`, `asyncpg` + explicit child spans per layer (`L2.auth` .. `L8.output_guardrails`), exported via OTLP.
- **Structured Logs:** `structlog` JSON bound via `contextvars` (`request_id`, `trace_id`, `org_id`, `team_id`).
- **Async Audit Batch Writer (`audit_writer.py`):** Non-blocking `queue.put_nowait()` (`< 0.05 ms`), flushed in batches every `500 ms` or `200` rows via `asyncpg` bulk insert, with guaranteed drain on `SIGTERM`.
