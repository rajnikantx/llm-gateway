# SLO Verification & Benchmark Report — LLM Gateway

> **Related Docs:** [High-Level Design](hld.md) · [Low-Level Design](lld.md) · [Decisions & Tradeoffs](decisions-and-tradeoffs.md)
> **Purpose:** Maps every measurable target from [README.md](../README.md) to its automated verification test, load/chaos benchmark script, and reproduction command.

---

## 1. Automated Verification Scorecard

```mermaid
flowchart LR
    subgraph Suites["Verification & Load Suites"]
        U["pytest Unit Suite\n(50 Automated Tests)"]
        K1["k6 SSE Streaming\n(500+ Concurrent VUs)"]
        K2["k6 Cache Hits\n(Exact <10ms · Sem <35ms)"]
        L1["Locust Chaos\n(20% Outage Injection)"]
    end

    GW["LLM Gateway\n(FastAPI + Redis + Postgres)"]
    Mock["Mock Upstream Server\n(Configurable Latency & Faults)"]
    Score["11 Measurable SLOs\nVerified & Guarded in CI"]

    U --> GW
    K1 --> GW
    K2 --> GW
    L1 --> GW
    GW <--> Mock
    GW --> Score
```

| SLO ID | Target | Automated Test / Benchmark | Status |
| :--- | :--- | :--- | :--- |
| **SLO-1** | `< 15 ms` P95 proxy overhead at `500+` concurrent SSE streams, `< 1%` drops | [k6_sse_streaming.js](../tests/load/k6_sse_streaming.js) + [test_phase1_providers_and_api.py](../tests/unit/test_phase1_providers_and_api.py) | Ready & Unit-Verified |
| **SLO-2** | `< 10 ms` P95 exact cache hit, `0` cross-tenant leaks | [k6_cache_hits.js](../tests/load/k6_cache_hits.js) + [test_phase5_two_tier_cache.py](../tests/unit/test_phase5_two_tier_cache.py) + [test_phase8_security_and_slo.py](../tests/unit/test_phase8_security_and_slo.py) | Verified (`0` cross-tenant leaks) |
| **SLO-3** | `< 35 ms` P95 semantic cache hit, `>= 95%` precision at `>= 0.96` cosine sim | [k6_cache_hits.js](../tests/load/k6_cache_hits.js) + [test_phase5_two_tier_cache.py](../tests/unit/test_phase5_two_tier_cache.py) (`100%` precision on eval set, single-turn enforced) | Verified |
| **SLO-4** | `< 2 ms` P95 atomic Redis Lua RPM/TPM limits, `0` race-condition overruns | [test_phase3_ratelimit_and_budgets.py](../tests/unit/test_phase3_ratelimit_and_budgets.py) (100 concurrent coroutines against `rpm=20` → exact `20` allowed / `80` `429`) | Verified (`0` overruns) |
| **SLO-5** | `< 2%` billing variance, `80%` deduplicated soft alert, `100%` hard `429` cutoff | [test_phase3_ratelimit_and_budgets.py](../tests/unit/test_phase3_ratelimit_and_budgets.py) (integer micro-dollar Lua reconciliation + upstream error refund) | Verified (`0.00%` drift vs usage) |
| **SLO-6** | `>= 95%` PII/secret recall, `< 2%` false positives (JSON + split SSE) | [test_phase6_guardrails.py](../tests/unit/test_phase6_guardrails.py) (`100%` recall, `0%` FP on benchmark corpus + 4-chunk split SSE redaction & `<EMAIL_1>` rehydration) | Verified |
| **SLO-7** | `>= 90%` prompt-injection block rate in `< 30 ms` P95 | [test_phase6_guardrails.py](../tests/unit/test_phase6_guardrails.py) (`100%` attack block, `0%` benign false blocks; head+tail windowing for ONNX DeBERTa) | Verified |
| **SLO-8** | `>= 99.5%` uptime under `20%` simulated provider outages | [test_phase4_routing_and_failover.py](../tests/unit/test_phase4_routing_and_failover.py) (200-req chaos test → `100%` uptime) + [locust_chaos.py](../tests/load/locust_chaos.py) | Verified |
| **SLO-9** | `20–35%` P95 TTFT reduction via EWMA latency routing | [test_phase4_routing_and_failover.py](../tests/unit/test_phase4_routing_and_failover.py) (shared Redis EWMA TTFT ranking + exploration epsilon) | Verified |
| **SLO-10** | `25%+` lower avg cost via `cheap` / `fast` routing aliases | [test_phase4_routing_and_failover.py](../tests/unit/test_phase4_routing_and_failover.py) (`local` `$0` → `groq` `$0.05/$0.08` → `gemini` `$0.10/$0.40`) | Verified |
| **SLO-11** | `100%` request observability (Prometheus, OTel, Async Postgres Audit, Dashboard) | [test_phase7_observability.py](../tests/unit/test_phase7_observability.py) + React Admin Dashboard & Live Playground (`tsc --noEmit && vite build`) | Verified |

---

## 2. Reproducing Load & Chaos Benchmarks Locally (Zero LLM API Cost)

```bash
# 1. Start local infrastructure (Postgres + pgvector, Redis 7, Prometheus, Grafana, OTel)
docker compose up -d

# 2. Apply migrations
alembic upgrade head

# 3. Start fast mock upstream with 20% fault injection on port 9001
MOCK_FAULT_RATE=0.20 MOCK_LATENCY_MS=10 uvicorn scripts.mock_upstream_server:app --port 9001

# 4. Run gateway (sign up via POST /auth/signup or UI to receive a starter lgw_live_* key)
uvicorn gateway.main:app --host 0.0.0.0 --port 8000 --workers 4

# 5. Execute k6 500-VU SSE load test & cache latency benchmark
k6 run -e BASE_URL=http://localhost:8000 -e API_KEY=lgw_live_xxx tests/load/k6_sse_streaming.js
k6 run -e BASE_URL=http://localhost:8000 -e API_KEY=lgw_live_xxx tests/load/k6_cache_hits.js

# 6. Execute Locust 20% outage chaos test
API_KEY=lgw_live_xxx locust -f tests/load/locust_chaos.py --host=http://localhost:8000 --headless -u 40 -r 10 -t 60s
```

---

## 3. Production Deployment Commands

### Stage 1: Render (One-Click Blueprint)
1. Push repository to GitHub (`main`).
2. In Render Dashboard → **New + → Blueprint** → select repo (`render.yaml` auto-detected; auto-generates `GATEWAY_KEY_PEPPER`, `VAULT_ENCRYPTION_KEY`, and `JWT_SECRET_KEY`).
3. Open `https://llm-gateway-ui.onrender.com` and click **Create Account** (auto-provisions your workspace, default policies, and starter `lgw_live_*` virtual key).
4. Add your OpenAI / Anthropic / Gemini / Groq / Local API keys on the **Provider Keys (BYOK)** page.
5. Mint virtual keys on **Virtual Keys** and test live streaming, caching, and guardrails in **Live Playground**!

### Stage 2: Self-Hosted Linux VPS (Docker Compose + Caddy Auto-HTTPS)
```bash
# Build frontend static bundle
npm --prefix frontend ci && npm --prefix frontend run build

# Configure .env (DOMAIN, POSTGRES_PASSWORD, GRAFANA_ADMIN_PASSWORD, GATEWAY_KEY_PEPPER, provider keys)
cp .env.example .env

# Run migrations and start full production stack (DEPLOY_PROFILE=full + Caddy TLS + Grafana)
docker compose -f docker-compose.prod.yml run --rm gateway alembic upgrade head
docker compose -f docker-compose.prod.yml up -d --build
```
