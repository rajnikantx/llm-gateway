# Deployment Architecture & Release Plan

> **Related Docs:** [Master Plan](plan.md) · [High-Level Design](hld.md) · [Low-Level Design](lld.md) · [Decisions & Tradeoffs](decisions-and-tradeoffs.md)

---

## 1. Progressive Deployment Strategy

```mermaid
flowchart LR
    S1["Stage 1: Forever-Free ($0)\nNeon Postgres + Render Free\n(API · UI · Redis · lite profile)"] -->|"Scale to Full ML & DevOps"| S2["Stage 2: Self-Hosted VPS\nDocker Compose + Caddy HTTPS\n(full profile · ONNX · Grafana)"]
    S2 -->|"Horizontal Multi-Node Scale"| S3["Stage 3: Cloud Kubernetes\nStateless API Pods + ML Pods\n(Managed HA Postgres & Redis)"]
```

Because the gateway is **stateless** (all shared state lives in PostgreSQL and Redis) and packaged in one standard multi-stage `Dockerfile`, the exact same codebase progresses seamlessly across three stages with **zero application code changes**:

| Stage | Target Platform | Primary Use Case | Infrastructure Ownership |
| :--- | :--- | :--- | :--- |
| **Stage 1 (Initial Live)** | **Render** (`render.yaml` Blueprint) | Fast live URL, zero-ops HTTPS, free React static dashboard, managed Postgres (`pgvector`) + Key Value (Redis) | Platform-managed |
| **Stage 2 (DevOps & Full SLOs)** | **Self-Hosted Docker Compose + Caddy** on a Linux VPS (`4 vCPU / 8 GB RAM`) | Full `DEPLOY_PROFILE=full` stack (local ONNX + Presidio + Prometheus + Grafana + OTel) at `< 0.5 ms` local DB/Redis RTT and ~$10–$25/mo | Self-managed |
| **Stage 3 (Cloud Scale-Out)** | **Kubernetes (EKS/GKE)** or **ECS Fargate** | Multi-replica horizontal auto-scaling, optional decoupled ML inference pods, managed HA databases | Cloud-native |

---

## 2. Deployment Profiles (`DEPLOY_PROFILE=lite|full`)

Render's Free/Starter tiers provide `512 MB` RAM, whereas local quantized INT8 ONNX DeBERTa + FastEmbed + Presidio NER in separate worker processes require `~1.5–2.0 GB` RAM. `src/gateway/config.py` handles this cleanly via a single environment toggle:

| Capability | `DEPLOY_PROFILE=lite` *(Render Free/Starter, 512 MB)* | `DEPLOY_PROFILE=full` *(Render Standard 2 GB+ / Local Docker / VPS Docker Compose)* |
| :--- | :--- | :--- |
| **Uvicorn Workers** | `1` worker | `2–4` workers (`--loop uvloop --http httptools`, `PROMETHEUS_MULTIPROC_DIR=/dev/shm/prom`) |
| **All 5 Providers, SSE & Failover** | Full (`httpx` HTTP/2, pre-first-token failover) | Full |
| **Auth, Lua Rate Limits & USD Budgets** | Full (`HMAC-SHA256`, Redis Lua RPM/TPM/USD) | Full |
| **Secrets & PII Guardrails** | Compiled regex + Luhn + entropy + regex PII + ephemeral vault | Full + Microsoft Presidio NER in `ProcessPoolExecutor` |
| **Prompt-Injection Guard** | Fast deterministic heuristic engine | Heuristic pre-filter + quantized INT8 ONNX DeBERTa in ML worker pool |
| **Two-Tier Cache** | Redis Exact Cache + optional upstream-embedding semantic cache | Redis Exact Cache + local FastEmbed ONNX (`bge-small-en-v1.5`) + `pgvector` HNSW |
| **Observability** | Built-in React Dashboard + `/metrics` + optional Grafana Cloud OTLP | Full bundled Prometheus + Grafana + OpenTelemetry Collector containers |

---

## 3. Stage 1: Render Deployment (`render.yaml`)

```mermaid
flowchart TD
    Admin["Admin Browser"] --> UI["Render Static Site\nReact Operations Console"]
    Dev["Developer App / SDK"] --> API["Render Docker Web Service\nFastAPI LLM Gateway"]
    UI -->|"HTTPS + HS256 JWT"| API
    API <--> Redis[("Render Key Value\nValkey 8 / Redis (Free)")]
    API <--> Neon[("Neon PostgreSQL 16 + pgvector\n(Free Forever · TLS)")]
    API <-->|"Decrypted BYOK Keys"| LLMs["OpenAI · Anthropic · Gemini · Groq · Local"]
```

### Services Provisioned
1. **`llm-gateway-api` (Render Web Service — Docker Runtime):**
   - Built from `Dockerfile` with `BUILD_INCLUDE_ML_MODELS=false` (`lite`) or `true` (`full` on Standard 2 GB+ tier).
   - **Pre-Deploy Migration:** `preDeployCommand: alembic upgrade head` (runs schema migrations safely before switching live traffic; never runs inside worker startup).
   - **Health Check Path:** `/health/ready` (ensures Redis + Postgres + ML pool are ready before receiving traffic).
   - **SSE Compatibility:** Sends `Cache-Control: no-cache`, `X-Accel-Buffering: no`, and `: keep-alive\n\n` every `15s` during slow upstream TTFT.
2. **`llm-gateway-ui` (Render Static Site — Free Tier):**
   - Root dir: `frontend`, build command: `npm ci && npm run build`, publish dir: `dist`.
   - Configured with `VITE_API_BASE_URL=https://llm-gateway-api.onrender.com` (backend enforces strict CORS allowlist).
   - Serves the full React Admin Dashboard + **Live Playground** tab directly in the browser.
3. **Render Managed PostgreSQL:**
   - Natively supports `CREATE EXTENSION vector;` (`pgvector`) via Alembic migration `0002`.
4. **Render Key Value (Redis-Compatible):**
   - Supports atomic Lua `EVALSHA`, ZSETs, Hashes, and TTLs over Render's private network.

### What Is Visible After Deploying on Render
- **Web Dashboard & Live Playground:** `https://llm-gateway-ui.onrender.com` — live cost charts, virtual key creation/budgets, routing & circuit health, guardrail toggles, audit logs, and an interactive browser Playground to test streaming, caching, PII redaction, and failover live.
- **Interactive API Docs (Swagger):** `https://llm-gateway-api.onrender.com/docs`
- **Data Plane Endpoint for Developers:** `https://llm-gateway-api.onrender.com/v1` (drop-in `base_url` for any OpenAI SDK).

---

## 4. Stage 2: Self-Hosted Docker Compose Production (`docker-compose.prod.yml`)

When migrating to a Linux VPS (`4 vCPU / 8 GB RAM`, e.g., Hetzner, DigitalOcean, AWS EC2) for DevOps practice and full-stack SLO benchmarking:

1. **Reverse Proxy & Automatic TLS (`infra/caddy/Caddyfile`):**
   - **Caddy** handles automatic Let's Encrypt HTTPS, HTTP/2 ingress, static serving of `frontend/dist`, and zero-buffering SSE reverse proxying (`flush_interval -1`, read timeout `>= 300s`) to `gateway:8000`.
2. **Gateway Container (`DEPLOY_PROFILE=full`):**
   - Multi-stage `Dockerfile` bakes quantized ONNX DeBERTa, FastEmbed (`bge-small-en-v1.5`), and spaCy `en_core_web_sm` weights into the image via `scripts/download_models.py` (no runtime HuggingFace downloads).
   - Runs as a non-root `gateway` user with `PROMETHEUS_MULTIPROC_DIR=/dev/shm/prom` (`tmpfs`).
3. **Stateful & Observability Containers (Private Docker Bridge Network):**
   - Only ports `80` and `443` are exposed publicly.
   - `postgres` (`pgvector/pgvector:pg16`), `redis` (`redis:7-alpine --appendonly yes`), `prometheus`, `grafana` (auto-provisioned dashboards), and `otel-collector` communicate over an internal network at `< 0.5 ms` RTT.
4. **Operational Hygiene:**
   - Pre-deploy step runs `docker compose run --rm gateway alembic upgrade head`.
   - Daily `pg_dump` backup cron to S3/R2 object storage + monthly `request_logs` partition maintenance.
   - Graceful `SIGTERM` shutdown drains active SSE streams (up to `60s`) and flushes the async audit log buffer.

---

## 5. Stage 3: Kubernetes / Cloud Scale-Out Path

When traffic outgrows a single node:
- Run **N stateless Gateway Pods** behind an L7 ALB/Ingress (SSE buffering disabled, idle timeout `>= 300s`).
- Optionally extract `src/gateway/workers/ml_pool.py` behind a thin gRPC/HTTP service (`ml-guardrails-svc`) so API pods stay lightweight (`~150 MB` RAM, scaling on active SSE streams) while ML pods autoscale independently on CPU/queue depth.
- Move to Managed Postgres (`pgvector`) + Managed Redis + Managed Grafana/OTel.

---

## 6. Secrets Management & CI/CD Pipeline

### Secrets (Never Committed or Baked into Images)
Injected strictly via Render Environment Groups, Docker Secrets, or Cloud Secret Managers:
- `GATEWAY_KEY_PEPPER` (HMAC-SHA256 virtual key pepper)
- `VAULT_ENCRYPTION_KEY` (AES-256-GCM encryption key for PII vault & BYOK provider credentials)
- `JWT_SECRET_KEY` (HS256 signing secret for SaaS Dashboard user sessions)
- `DATABASE_URL`, `REDIS_URL`
- Optional platform fallback keys: `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `LOCAL_LLM_BASE_URL` (organizations can configure their own encrypted BYOK keys in the Dashboard)

### GitHub Actions CI/CD (`.github/workflows/ci.yml`)
1. **Pull Request Checks:** `ruff check`, `mypy src`, `pytest` (unit + Testcontainers Redis/Postgres integration), frontend `tsc --noEmit` & `npm run build`.
2. **Release (`main` / tag):** Build & Trivy-scan multi-stage Docker image → push to GHCR → trigger Render deploy (Stage 1) or SSH rolling deploy on VPS (Stage 2) → run post-deploy `/health/ready` + smoke test.
