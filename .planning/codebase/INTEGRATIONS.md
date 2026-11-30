---
last_mapped_commit: 63b3bd69b25cb6ecf10b1e3d3f3efb484923a6c6
last_mapped_at: 2026-11-30
---
# External Integrations

**Analysis Date:** 2026-11-30

## APIs & External Services

**Search & Discovery:**
- Serper Shopping API (`backend/app/discovery/serper_client.py`)
  - Purpose: Multi-retailer candidate discovery for exact product queries.
  - Auth: `SERPER_API_KEY`
  - Replay Mode: Replays from `backend/tests/fixtures/serp_replay.json` when `SERP_MODE=replay`.

**AI & LLMs:**
- OpenRouter API (`backend/app/services/llm_parser.py`, `backend/app/matching/llm_extractor.py`)
  - Models: `google/gemini-2.5-flash`, `meta-llama/llama-3.3-70b-instruct`.
  - Auth: `OPENROUTER_API_KEY`
  - Purpose: Span-grounded attribute extraction, ambiguous candidate adjudication (Stage C Escalation Agent), and consensus synthetic labeling.

**Meta Search:**
- SearXNG (`http://localhost:8080`)
  - Container: `onestop-searxng-1`
  - Purpose: Local meta-search fallback for price discovery.

## Data Storage

**Databases:**
- PostgreSQL 16 with TimescaleDB extension
  - Connection: `DATABASE_URL` (`postgresql+asyncpg://onestop:onestop_dev@localhost:5433/onestop`)
  - Container: `onestop-db-1`
  - Client: Async SQLAlchemy 2.0 with `asyncpg`
  - Migrations: Managed by Alembic (`001_initial` through `004_matching_tables`).

**Caching & State:**
- Redis 7 Alpine
  - Connection: `REDIS_URL` (`redis://localhost:6379/0`)
  - Container: `onestop-redis-1`
  - Client: `redis.asyncio`
  - Purpose: Rate limiting, scraper session caching, SERP response caching (`serp_cache` table fallback).

**File Storage:**
- Local filesystem only (`backend/tests/fixtures/`, `.toolchain/`).

## Authentication & Identity

**Auth Provider:**
- Custom JWT / API Key validation (`app_secret_key` in `backend/app/config.py`).
- Anonymous session tracking supported for Chrome Extension payloads.

## Monitoring & Observability

**Error Tracking & Logging:**
- Structured Python logging (`logging.getLogger("app")`) with elapsed timing middleware (`X-Process-Time-Ms`).
- Database Decision Traces (`backend/app/models/matching.py::DecisionTrace`) storing full input specs, candidates, diffs, confidence, and timestamps.
- Review Queue (`ReviewQueueItem`) capturing user feedback ("Wrong variant?" button).

## CI/CD & Deployment

**Hosting & Containers:**
- Containerized local stack (`docker-compose.yml`).
- Docker Compose services: `db` (TimescaleDB), `redis` (Redis 7), `searxng`.

**CI Pipeline:**
- Offline test replay (`SERP_MODE=replay`) enforcing zero network calls in CI via pytest.

## Environment Configuration

**Required env vars:**
- `DATABASE_URL`: Async PostgreSQL connection string.
- `REDIS_URL`: Redis URI.
- `SERPER_API_KEY`: API key for Google Shopping results via Serper.
- `OPENROUTER_API_KEY`: API key for Gemini / Llama LLM calls.
- `APP_SECRET_KEY`: Secret key for session encryption.
- `SERP_MODE`: `live` for production querying, `replay` for testing and deterministic evaluation.

**Secrets location:**
- Stored exclusively in local uncommitted `.env` file (configured in `.gitignore`).

## Webhooks & Callbacks

**Incoming:**
- `POST /api/v1/matching/stage1`: Low-latency deterministic matching (<500ms budget, warm p95 ~5ms).
- `POST /api/v1/matching/feedback`: User report of variant/price discrepancy.
- `GET /api/v1/matching/traces`: Inspection of past matching decisions.

**Outgoing:**
- None.

---

*Integration audit: 2026-11-30*
