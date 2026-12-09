# Fast-llm-Gateway

**English** | [简体中文](README.zh-CN.md)

An OpenAI-compatible LLM gateway built with FastAPI + Pydantic: unify multiple OpenAI-compatible providers behind one API, with model aliases, retry, fallback, streaming, four-layer call validation, and full audit persistence.

## Features

- **OpenAI Compatible API** — Dual-form endpoints `/v1/chat/completions` and `/v1/responses` (streaming & non-streaming) with capability-gated structured output in both forms (`response_format` / `text.format`), built on FastAPI + Pydantic
- **Protocol Bridging** — Client contract decoupled from upstream protocol: native-first dispatch with automatic Chat↔Responses translation, so one client contract reaches every configured model
- **Multi-Provider Configuration** — Declare multiple OpenAI-compatible providers in `config/config.yaml`; API keys are injected via environment variables
- **Model Aliases** — Stable public aliases mapped to concrete provider/models internally; upstream switches are transparent to clients
- **Retry & Fallback** — Layer-aware retry policy (exponential backoff, respects Retry-After) with multi-provider fallback chains and alias-level budgets
- **Four-Layer Call Validation** — Transport (DNS/timeout/connection) → Provider (429/5xx/auth) → Protocol (missing choices/unknown events) → Semantic (JSON Schema + declarative business rules)
- **Streaming** — SSE forwarding with TTFT measurement, first-chunk gate, a three-state terminal machine, and first-class reasoning passthrough (`delta.reasoning_content` / responses reasoning item)
- **Prompt Templates** — Files as the single source of truth; name+version+hash immutability; sandboxed rendering with context-budget enforcement
- **Audit & Metrics** — PostgreSQL-persisted nine-dimension traces, per-attempt records, frozen cost snapshots, unified front-door rejection audit (REJECTED), and Prometheus metrics
- **Auth & Rate Limiting** — API key authentication (hashed storage + admin issuance API) with four-layer admission control (global/tenant/provider/TPM)
- **Idempotency** — `Idempotency-Key` support for non-streaming requests; single-flight with in-memory/PG dual-mode storage
- **Health & Admin** — `/health`, `/health/providers`, circuit-breaker state machine + active probing, `/admin/keys` issuance

## Tech Stack

FastAPI · Pydantic · httpx (async) · PostgreSQL (SQLAlchemy 2.0 async + asyncpg) · Alembic

## Quick Start (Development Environment)

Run all commands from the **repository root** (where `alembic.ini` lives):

```bash
# 1. Create a virtual environment and install dependencies
python -m venv .venv
pip install -e ".[dev,tiktoken,storage]"

# 2. Start PostgreSQL (Docker — auto-creates the fast_llm_gateway database on first boot)
docker compose -f deploy/docker-compose.yml up -d
#   Using an existing/external PostgreSQL instead? Alembic never creates databases —
#   create the empty database yourself BEFORE running migrations:
#   psql -U postgres -c "CREATE DATABASE fast_llm_gateway;"

# 3. Set environment variables
cp .env.example .env   # then fill in values, or export them directly:
#   PowerShell: $env:DATABASE_URL = "postgresql+asyncpg://user:password@localhost:5432/fast_llm_gateway"
#   bash:       export DATABASE_URL="postgresql+asyncpg://user:password@localhost:5432/fast_llm_gateway"
#   Optional:   GATEWAY_ADMIN_KEY (unset → /admin/keys closed), provider keys per api_key_env in config.yaml

# 4. Edit config/config.yaml to configure providers and model aliases

# 5. Run migrations (creates the five tables; must run BEFORE starting the app)
alembic upgrade head

# 6. Start the application
uvicorn fast_llm_gateway.main:app --reload
```

**Verify:**

```bash
pytest tests/ -q                    # 246 tests, fully offline
curl http://localhost:8000/health   # {"status": "ok"}
```

> **Order matters:** `alembic upgrade head` must run before the app starts (the app only consumes existing tables).
> **No database?** Skip steps 2/3/5 — without `DATABASE_URL` the gateway runs in degraded mode (audit skipped, env-based auth, in-memory idempotency), ideal for pure local debugging.

## Usage Example

```bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer <your-gateway-api-key>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "agent-default-kimi",
    "messages": [{"role": "user", "content": "Hello"}],
    "stream": true
  }'
```

The `model` field takes an alias defined in `config.yaml`; routing, retry, and fallback are handled automatically by the gateway.

**Getting `<your-gateway-api-key>`** — issue one via the admin API (plaintext is returned **once**; only the sha256 hash is stored):

```bash
curl -X POST http://localhost:8000/admin/keys \
  -H "X-Admin-Key: <GATEWAY_ADMIN_KEY>" \
  -H "Content-Type: application/json" \
  -d '{"name": "my-app", "rate_limit": 60}'
```

Then use the returned plaintext key as `Authorization: Bearer <key>`. In dev mode (no `DATABASE_URL`), any key listed in the `GATEWAY_API_KEYS` environment variable works instead.

## Project Structure

```
src/fast_llm_gateway/
├── api/          # OpenAI-compatible routes & admin APIs (dual-form inbound/outbound translation)
├── schemas/      # Pydantic request/response models
├── core/         # Configuration loading & logging
├── providers/    # Provider abstraction & registry (error normalization)
├── gateway/      # Routing, retry, fallback, stream gate, health state machine & probing
├── validation/   # L4 business-rules engine (regex/enum/closed_enum/business_rule)
├── prompts/      # Prompt templates, variables & versioning (immutable contracts)
├── middleware/   # Authentication & rate limiting
├── audit/        # Call auditing (traces/cost/metrics)
└── storage/      # PostgreSQL persistence & migrations
```

See [docs/architecture.md](docs/architecture.md) for the full design.

## Execution Flow

Full lifecycle of a `POST /v1/chat/completions` / `POST /v1/responses` call:

```mermaid
flowchart TD
    A[Client<br>curl / SDK / Harness] --> B[request_id middleware]
    B --> C{AuthMiddleware<br>api_keys table / env dual-mode}
    C -->|401| ERR[Unified error body]
    C --> D[Idempotency check<br>memory / PG dual-mode]
    D --> E[L1 syntax → L2 vocabulary → Prompt expansion<br>inbound normalizer]
    E --> F[Router 4 steps<br>candidates → capability → circuit policy → scoring]
    F --> G[route_decisions persisted]
    F --> H[4-layer admission<br>global/tenant/provider/TPM]
    H -->|429| ERR
    H --> I[Fallback×Retry loop<br>alias-level budgets]
    I --> J[Adapter dynamic streaming<br>L1/L2/L3 error normalization]
    J --> K[gate_stream first-chunk gate + TTFT]
    K --> L[Outbound encoding<br>chat to_sse / responses to_responses_sse]
    L --> M[L4-a Structured Schema validation + bounded repair]
    M --> N[L4-b SemanticValidator business rules<br>audit_only record / truncate 422]
    N --> O[Terminal machine completed / failed / rejected]
    O --> P[call_records 9-dim + call_attempts per-hop<br>PostgreSQL 5 tables / repo=None fallback]
    Q[HealthProber active probing<br>circuit-open only, GET /models, off by default] -.->|record_probe closes circuit| F
```

Full-color version (lane colors + rejection branches + admin surface): [docs/gateway-flow.html](docs/gateway-flow.html) (open in a browser).

## Storage & Key Issuance

**Environment variables (env only, never in config.yaml):**

| Variable | Description |
|---|---|
| `DATABASE_URL` | PostgreSQL DSN (`postgresql+asyncpg://...`). When set: audit writes, DB-mode API key auth, PG idempotency. When absent: automatic fallback (audit skipped, env-based auth, in-memory idempotency) |
| `GATEWAY_ADMIN_KEY` | Bootstrap key for admin issuance API (`X-Admin-Key` header); when unset, `/admin/keys` is closed (404) |

**`.env` auto-loading:** the app entrypoint and Alembic CLI both auto-read the repo-root `.env` via python-dotenv. Precedence chain: **real environment variables > `.env` file > code defaults** (`.env` is a fallback; real env vars are authoritative — production secrets can never be overridden by a local file). `.env` is excluded by `.gitignore` and secrets never enter the repo; in production, inject real environment variables from the deploy platform instead.

**Migrations:**

```bash
alembic upgrade head          # Create 5 tables: call_records / call_attempts / route_decisions / api_keys / idempotency_keys
alembic upgrade head --sql    # Generate DDL offline (no live database required)
```

**Manual smoke test with real PostgreSQL:**

```bash
# 1. Run migrations
DATABASE_URL=postgresql+asyncpg://user:password@localhost:5432/fast_llm_gateway alembic upgrade head

# 2. Start the gateway (DATABASE_URL + GATEWAY_ADMIN_KEY configured)
uvicorn fast_llm_gateway.main:app

# 3. Issue a caller key (plaintext returned once only; only sha256 hash is stored)
curl -X POST http://localhost:8000/admin/keys \
  -H "X-Admin-Key: <GATEWAY_ADMIN_KEY>" -H "Content-Type: application/json" \
  -d '{"name": "smoke", "rate_limit": 60}'

# 4. Call with the issued key (DB-mode auth + per-tenant RPM in effect)
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer gw-<plaintext-from-previous-step>" \
  -H "Content-Type: application/json" \
  -d '{"model": "<alias>", "messages": [{"role": "user", "content": "hi"}]}'

# 5. Verify persistence: call_records / route_decisions / idempotency_keys (call twice with an Idempotency-Key)
```

## Documentation

- [Architecture](docs/architecture.md) — Request flow, four-layer validation, configuration & data model design
- [Assertion Registry](docs/test-assertions.md) — 246 registered test assertions (coverage tracking & management)

## Status

All feature domains are complete: dual-form API (Chat/Responses, streaming & non-streaming, with idempotency), protocol bridging with dual-form structured output, four-layer call validation (including the business-rules engine), Prompt behavioral contracts, observability (nine-dimension traces + per-attempt records + front-door rejection audit + metrics), storage persistence (5 tables + Alembic + dual-mode), auth/rate-limiting/key issuance, and health state machine + active probing. 246 tests pass fully offline.
