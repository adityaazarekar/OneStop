---
last_mapped_commit: 63b3bd69b25cb6ecf10b1e3d3f3efb484923a6c6
last_mapped_at: 2026-11-30
---
# Codebase Structure

**Analysis Date:** 2026-11-30

## Directory Layout

```text
OneStop/
├── backend/                  # FastAPI ASGI service & matching engine
│   ├── alembic/              # Alembic migrations (001 through 004)
│   ├── app/
│   │   ├── api/              # REST routes (v1 endpoints)
│   │   ├── db/               # Async engine and session management
│   │   ├── discovery/        # Serper Shopping discovery client
│   │   ├── matching/         # Core exact-variant matching engine
│   │   ├── models/           # SQLAlchemy ORM models
│   │   ├── scrapers/         # Retailer scrapers (Amazon, Flipkart)
│   │   └── services/         # Scrapers, LLM parser, product matcher
│   ├── tests/                # Test suites & golden evaluation harness
│   │   ├── eval/             # M3 golden set (206 pairs) & eval runner
│   │   └── fixtures/         # Recorded HTML & SERP replay payloads
│   └── requirements.txt      # Python dependencies
├── frontend/                 # Next.js 15 Web Dashboard
│   ├── src/app/              # Next.js App Router (dashboard, components)
│   ├── package.json          # Node dependencies
│   └── tailwind.config.ts    # Tailwind styling config
├── extension/                # Chrome MV3 Extension
│   ├── manifest.json         # Extension manifest v3
│   ├── background.js         # Service worker
│   ├── content.js            # Content script
│   └── dom_extractor.js      # In-page product & swatch extractor
├── shared/                   # Shared scripts (byte-identical to extension/)
│   └── dom_extractor.js      # Canonical DOM extractor
├── scripts/                  # Development & evaluation tooling
│   ├── dev-env.ps1           # Toolchain environment loader
│   ├── label.py              # Golden set labeling and inspection CLI
│   ├── mine_pairs.py         # M7 synthetic pair miner
│   └── auto_label.py         # M7 dual-model consensus labeler
├── .toolchain/               # Isolated caches (pip, tmp, hf, playwright)
├── docker-compose.yml        # Docker Compose configuration (TimescaleDB, Redis, SearXNG)
└── .env                      # Local environment secrets (uncommitted)
```

## Directory Purposes

**`backend/app/matching/`:**
- Purpose: Deterministic exact-variant comparison, unit normalization, isotonic router, and ML distillation.
- Key files: `contracts.py`, `comparator.py`, `normalize.py`, `spec_builder.py`, `router.py`, `distill.py`.

**`backend/tests/eval/`:**
- Purpose: Golden evaluation dataset and benchmark runner comparing legacy matcher with new comparator.
- Key files: `golden.jsonl`, `harness.py`, `test_eval_harness.py`, `latest_eval_report.json`.

**`shared/`:**
- Purpose: Canonical cross-boundary scripts.
- Key file: `shared/dom_extractor.js` (must remain byte-identical to `extension/dom_extractor.js`).

## Key File Locations

**Entry Points:**
- Backend: `backend/app/main.py`
- Frontend: `frontend/src/app/page.tsx`
- Extension: `extension/manifest.json`

**Configuration:**
- Backend: `backend/app/config.py`
- Root Secrets: `.env`
- Dev Environment: `scripts/dev-env.ps1`
- Docker: `docker-compose.yml`

**Core Logic:**
- Matching decision: `backend/app/matching/comparator.py::decide()`
- Spec normalization: `backend/app/matching/normalize.py`
- Serper client: `backend/app/discovery/serper_client.py`

**Testing:**
- Test suite: `backend/tests/` (128 passing tests)
- Configuration: `backend/pytest.ini`

## Naming Conventions

**Files:**
- Python: `snake_case.py`
- TypeScript / React: `PascalCase.tsx` for components, `camelCase.ts` for utilities
- Test files: `test_<module>.py`

**Directories:**
- Lowercase kebab-case or snake_case (`backend/app/matching`, `scripts/`)

## Where to Add New Code

**New Variant Attribute / Normalization:**
- Primary code: `backend/app/matching/normalize.py`
- Schema contracts: `backend/app/matching/contracts.py`
- Tests: `backend/tests/test_m1_matching_comparator.py`

**New Retailer Scraper:**
- Primary code: `backend/app/scrapers/<retailer>.py`
- DOM Extractor: `shared/dom_extractor.js` (then sync to `extension/dom_extractor.js`)
- Tests: `backend/tests/test_m2_selected_variant_capture.py`

**New API Endpoint:**
- Primary code: `backend/app/api/v1/routes.py`
- Integration tests: `backend/tests/test_m6_api_traces_feedback.py`

---

*Structure analysis: 2026-11-30*
