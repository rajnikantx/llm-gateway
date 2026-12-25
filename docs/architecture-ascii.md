# LLM Gateway — Detailed Text Architecture Reference (9-Layer ASCII)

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
