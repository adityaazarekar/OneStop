---
last_mapped_commit: 63b3bd69b25cb6ecf10b1e3d3f3efb484923a6c6
last_mapped_at: 2026-11-30
---
# Technology Stack

**Analysis Date:** 2026-11-30

## Languages

**Primary:**
- Python 3.11 - Backend service (`backend/`), exact-variant matching comparator, Serper candidate discovery, scraping engine, and async database models.
- TypeScript / JavaScript (ES2022) - Next.js 15 dashboard (`frontend/`), Chrome MV3 extension (`extension/`), and shared DOM extraction scripts (`shared/dom_extractor.js`).

**Secondary:**
- SQL (PostgreSQL dialect) - Migrations and relational queries (`backend/alembic/`, `backend/app/models/`).
- PowerShell (`.ps1`) - Local development environment orchestration (`scripts/dev-env.ps1`).

## Runtime

**Environment:**
- Python 3.11.15 in local virtual environment (`backend/.venv/Scripts/python.exe`).
- Node.js 20+ (`frontend/node_modules/`).
- Docker Compose v2 for local services (`docker-compose.yml`).

**Package Manager:**
- Python: `pip` (lock/requirements: `backend/requirements.txt`).
- Node.js: `npm` (lockfile: `frontend/package-lock.json`).

## Frameworks

**Core:**
- FastAPI 0.115 (`backend/app/main.py`) - High-performance async ASGI REST API.
- Next.js 15.0.3 (`frontend/src/app/`) - React 19 app router frontend dashboard.
- SQLAlchemy 2.0 (`backend/app/db/session.py`) - Async ORM using `asyncpg`.
- Alembic (`backend/alembic/`) - Database migration framework.
- Pydantic v2 (`backend/app/matching/contracts.py`) - Type validation and strict data modeling.

**Testing:**
- `pytest` 8.4.2 (`backend/pytest.ini`) - Test discovery and runner.
- `hypothesis` 6.170 - Property-based testing for normalizers and numeric unit conversions.
- `pytest-asyncio` 0.26 - Async test execution.
- `pytest-cov` 7.1.0 - Code coverage reporting.

**Build/Dev:**
- `uvicorn` 0.34 - ASGI server with reload support.
- TailwindCSS 3.4 (`frontend/tailwind.config.ts`) - Utility-first styling.
- Toolchain Isolation (`scripts/dev-env.ps1`) - Redirects pip cache, tmp, playwright, and huggingface caches into `.toolchain/`.

## Key Dependencies

**Critical:**
- `pint` 0.24 - Physical unit normalization (storage, volume, weight, length).
- `webcolors` 24.11 - CSS3 color space parsing and CIELAB Delta-E color distance calculation.
- `rapidfuzz` 3.12 - Fast C++ token-set string matching for core product model identification.
- `instructor` 1.7.2 - Structured LLM output parsing via OpenRouter.
- `scrapling` & `extruct` - Resilient scraping and microdata/JSON-LD extraction.

**Infrastructure:**
- `asyncpg` - Async PostgreSQL client driver.
- `redis` 7 - Cache and message broker.
- `httpx` - Async HTTP client for external APIs (Serper, OpenRouter).

## Configuration

**Environment:**
- Configured via root `.env` loaded into typed Pydantic settings (`backend/app/config.py`).
- Key variables: `DATABASE_URL`, `REDIS_URL`, `SEARXNG_URL`, `OPENROUTER_API_KEY`, `SERPER_API_KEY`, `SERP_MODE`.

**Build:**
- Frontend: `frontend/next.config.ts`, `frontend/tsconfig.json`.
- Backend: `backend/pytest.ini`, `backend/alembic.ini`.

## Platform Requirements

**Development:**
- Windows 11 with PowerShell 7+ or Windows PowerShell 5.1.
- Docker Desktop with WSL2 backend.
- Local port bindings: 8000 (FastAPI), 3000 (Next.js), 5433 (PostgreSQL), 6379 (Redis), 8080 (SearXNG).

**Production:**
- Linux container runtime (Docker / Kubernetes).

---

*Stack analysis: 2026-11-30*
