# High-Level Design (HLD) — LLM Gateway

> **Related Docs:** [Master Plan](plan.md) · [Low-Level Design](lld.md) · [Decisions & Tradeoffs](decisions-and-tradeoffs.md) · [Deployment Plan](deployment.md)

---

## 1. Architectural Philosophy

The LLM Gateway operates as a **transparent, OpenAI-compatible reverse proxy (Data Plane)** paired with a **multi-tenant Control Plane & React Admin Dashboard**. Clients route traffic through the gateway simply by changing `base_url` and `api_key` (`lgw_live_*`) in any OpenAI SDK—requiring zero client code rewrites.

Three architectural principles govern the entire design:
1. **Event-Loop Purity:** FastAPI / Uvicorn (`uvloop`) workers handle *only* non-blocking I/O. All CPU-bound ML inference (ONNX DeBERTa, FastEmbed, Presidio NER) runs in isolated OS worker processes so concurrent SSE streams never stall.
2. **Hot-Path vs. System-of-Record Split:** Redis 7 serves every sub-2ms hot-path check (API key cache, atomic Lua rate limits/USD budgets, exact cache, circuit breakers, EWMA latency, ephemeral PII vault). PostgreSQL 16 + `pgvector` serves durable CRUD, Tier-2 semantic vector search, and asynchronous batched audit/cost logs.
3. **Stateless Gateway Replicas:** Because all shared runtime state lives in Redis and PostgreSQL, the gateway scales horizontally from a single Render container or VPS to multi-replica Kubernetes pods with zero sticky sessions.

---

## 2. End-to-End Request Lifecycle

### 2.1 Standard Request Flow (Cache Miss vs. Cache Hit vs. Guardrail Block)

```mermaid
sequenceDiagram
    autonumber
    participant C as Client (OpenAI SDK / Playground)
    participant L1 as L1: FastAPI / SSE
    participant L2 as L2: Auth & Tenant
    participant L3 as L3: Redis Lua Limits
    participant L4 as L4: Input Guardrails (ONNX/Presidio)
    participant L5 as L5: Exact + Semantic Cache
    participant L6 as L6-L7: Router + CB + Provider
    participant L8 as L8: Output Guard + Rehydrate
    participant L9 as L9: Metrics + Async Audit

    C->>L1: POST /v1/chat/completions (Bearer lgw_live_*)
    L1->>L2: Validate Pydantic v2 + inject X-Gateway-Request-ID
    L2->>L2: HMAC-SHA256(key, pepper) -> Redis O(1) lookup -> TenantContext + Model Allowlist
    L2->>L3: Pre-flight tiktoken estimate + atomic Lua (RPM, TPM, USD cap)
    alt Limit or Budget Exceeded
        L3-->>C: 429 Too Many Requests (OpenAI error + Retry-After)
    end
    L3->>L4: Secrets regex/entropy + PII guard + Prompt-injection classifier
    alt Policy == BLOCK and Violation Found
        L4->>L3: Refund reserved TPM/USD (reconcile 0 usage)
        L4-->>C: 400/422 Policy Violation (sanitized)
    else Policy == REDACT
        L4->>L4: Tokenize PII into Ephemeral Vault (<EMAIL_1>), set cache_bypass=true
    end
    L4->>L5: Check Tier-1 Redis Exact -> Tier-2 pgvector Semantic (single-turn, cacheable)
    alt Cache Hit (Exact or Semantic)
        L5->>L3: Refund reserved TPM/USD (provider cost = $0)
        L5->>L9: Emit metrics, OTel trace, async audit log
        L5-->>C: 200 JSON (or replayed SSE) + X-Gateway-Cache-Status: HIT_*
    else Cache Miss
        L5->>L6: Select candidate chain (Direct/Alias/EWMA/Cost) filtering OPEN circuits
        L6->>L6: Translate Canonical IR -> Provider schema; execute with pre-first-token failover
        L6->>L8: Stream/JSON response -> Normalize to OpenAI format
        L8->>L8: Output secret/PII scan (rolling window on SSE) + optional vault rehydration
        L8->>L3: Post-flight Lua reconcile (actual tokens & actual USD)
        L8-->>L5: Async write-back to Redis + pgvector (if cacheable & unredacted)
        L8->>L9: Async batch audit log + Prometheus + OTel span close
        L8-->>C: 200 JSON / SSE chunks + X-Gateway-* headers
    end
```

### 2.2 Streaming (SSE) Pre-First-Token Failover vs. Mid-Stream Failure

```mermaid
flowchart TD
    A[Router selects ordered candidates P1, P2, P3] --> B[Open HTTP/2 stream to current candidate]
    B --> C{HTTP 200 & First\nValid Chunk Received?}
    C -- "Timeout / 429 / 5xx before first chunk" --> D[Record failure in Redis Circuit Breaker]
    D --> E{More candidates or\nretries remaining?}
    E -- Yes --> F[Backoff + Full Jitter\nIncrement X-Gateway-Fallback-Count]
    F --> B
    E -- No --> G[Return HTTP 502/503/504 OpenAI JSON Error]
    C -- "First chunk received" --> H[Update EWMA TTFT in Redis\nCommit HTTP 200 + X-Gateway-* Headers]
    H --> I[Pipe chunks through Rolling-Window Output Guardrail & Rehydrator]
    I --> J{Mid-stream Upstream Error\nor Disconnect?}
    J -- No --> K[Flush trailing buffer + final usage/cost chunk + data: DONE]
    J -- Yes --> L[Record failure in Redis CB\nEmit SSE error event with partial=true\nReconcile partial tokens & close stream]
```

---

## 3. Process & Concurrency Topology

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                     CONTAINER / HOST: LLM GATEWAY                       │
│                                                                         │
│  ┌──────────────────────────┐    ┌──────────────────────────┐           │
│  │  Uvicorn Worker 1        │    │  Uvicorn Worker N        │           │
│  │  (uvloop event loop)     │    │  (uvloop event loop)     │           │
│  │ • FastAPI + Pydantic v2  │    │ • FastAPI + Pydantic v2  │           │
│  │ • httpx HTTP/2 pools     │    │ • httpx HTTP/2 pools     │           │
│  │ • redis.asyncio pool     │    │ • redis.asyncio pool     │           │
│  │ • asyncpg pool           │    │ • asyncpg pool           │           │
│  │ • Async Audit Batcher    │    │ • Async Audit Batcher    │           │
│  └────────────┬─────────────┘    └────────────┬─────────────┘           │
│               └───────────────┬───────────────┘                         │
│                               ▼ IPC (Bounded asyncio.Semaphore + Timeout)
│  ┌───────────────────────────────────────────────────────────────────┐  │
│  │   ML INFERENCE WORKER POOL (Separate Processes — full profile)    │  │
│  │  • Quantized INT8 ONNX DeBERTa (prompt-injection classification)  │  │
│  │  • FastEmbed ONNX bge-small-en-v1.5 (384-d semantic embeddings)   │  │
│  │  • Microsoft Presidio + spaCy NER (PII detection)                 │  │
│  │  • Pinned ORT_INTRA_OP_NUM_THREADS to prevent CPU starvation      │  │
│  └───────────────────────────────────────────────────────────────────┘  │
└──────────────────────────┬─────────────────────────┬────────────────────┘
                           ▼                         ▼
                  ┌─────────────────┐       ┌────────────────────────┐
                  │     Redis 7     │       │ PostgreSQL 16+pgvector │
                  │ (Hot-Path State)│       │  (System of Record)    │
                  └─────────────────┘       └────────────────────────┘
```

**Sizing Guidelines:**
- **API Workers (`DEPLOY_PROFILE=full`):** `min(4, cpu_cores)` Uvicorn workers with `--loop uvloop --http httptools` inside Linux containers (graceful `asyncio` fallback on Windows local dev). `DEPLOY_PROFILE=lite` runs `1` worker to stay within `512 MB` RAM on Render Starter/Free.
- **ML Worker Processes (`full` profile):** Dedicated `ProcessPoolExecutor` (`ML_WORKERS=2` default) with `ORT_INTRA_OP_NUM_THREADS=2` and a `150 ms` per-call timeout + bounded semaphore so burst ML traffic never starves HTTP/SSE workers.

---

## 4. Multi-Tenant Security & Isolation Boundaries

1. **Zero Upstream Credential Exposure:** Upstream provider API keys (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`) are resolved exclusively server-side through `CredentialResolver` (environment variables initially; interface supports future encrypted per-org BYOK). They never appear in logs, error envelopes, or headers.
2. **Cryptographic Virtual Keys:** Raw keys (`lgw_live_<32_urlsafe_bytes>` for data plane, `lgw_admin_<32_urlsafe_bytes>` for control plane) are returned **once** upon creation. Only `key_prefix` and `HMAC-SHA256(GATEWAY_KEY_PEPPER, raw_key)` are stored in PostgreSQL and cached in Redis.
3. **Structural Tenant Scoping:**
   - Tier-1 Exact Cache keys include `{org_id}:{model}:{system_prompt_hash}:{req_hash}`.
   - Tier-2 Semantic Cache SQL queries enforce `WHERE org_id = $1 AND model = $2 AND system_prompt_hash = $3`.
   - Rate-limit and USD budget keys namespace by `key_id`, `team_id`, and `org_id`.
   - Control Plane `/admin/v1/*` routes enforce RBAC (`super_admin`, `org_admin`, `team_admin`) so an `org_admin` can never query or mutate another organization's keys, policies, or logs.
4. **Zero PII Leakage into Durable Stores:** Any request triggering PII or secret detection unconditionally sets `cache_bypass = true`. Ephemeral PII vault mappings are AES-GCM encrypted, scoped to `request_id`, and deleted immediately upon response completion. Audit logs store only redacted, truncated snippets.

---

## 5. Degradation & Failure Modes

| Dependency Failure | Default Behavior | Configurable Override | Engineering Rationale |
| :--- | :--- | :--- | :--- |
| **Redis unavailable** | **Auth:** Read-through fallback to PostgreSQL. **Rate Limits:** Configurable `FAIL_OPEN` (availability priority with local emergency limiter + critical alert) or `FAIL_CLOSED` (strict billing protection). **Exact Cache:** Bypass. **Circuit Breaker:** Local in-memory fallback. | `REDIS_FAILURE_MODE=fail_open\|fail_closed` | Prevents transient Redis blips from causing total gateway downtime while supporting strict financial controls when required. |
| **PostgreSQL unavailable** | **Auth:** Serve from Redis key cache (`300s` TTL). **Semantic Cache:** Bypass gracefully. **Audit Logs:** Hold in bounded in-memory ring buffer (`10,000` events) and spill to structured stdout JSON so no billing events are lost. | `AUDIT_BUFFER_MAX_SIZE` | Keeps the data plane serving inference traffic during PostgreSQL maintenance or failover. |
| **ML Worker timeout / crash** | **FastEmbed:** Bypass semantic cache and proceed to provider. **DeBERTa / Presidio:** Honor tenant policy `on_ml_error` (`FAIL_CLOSED` -> `503` for regulated tenants; `FAIL_OPEN` -> log + heuristic fallback). Supervisor restarts dead worker process. | Per-policy `on_ml_error` | Prevents silent guardrail bypass for high-security tenants while avoiding cascading outages for standard tenants. |
| **Upstream Provider outage** | Trip shared Redis Circuit Breaker after 5 consecutive retryable failures; transparently route to the next healthy candidate in fallback chain. | Per-routing-policy `fallback_chains` | Delivers `>= 99.5%` API uptime during `20%` simulated provider failures. |
