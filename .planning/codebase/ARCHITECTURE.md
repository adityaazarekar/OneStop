---
last_mapped_commit: 63b3bd69b25cb6ecf10b1e3d3f3efb484923a6c6
last_mapped_at: 2026-11-30
---
<!-- refreshed: 2026-11-30 -->
# Architecture

**Analysis Date:** 2026-11-30

## System Overview

```text
┌───────────────────────────────────────────────────────────────────────────┐
│                              Client Layer                                 │
├─────────────────────────────────────┬─────────────────────────────────────┤
│  Chrome MV3 Extension               │  Next.js 15 Web Dashboard           │
│  `extension/dom_extractor.js`       │  `frontend/src/app/`                │
└──────────────────┬──────────────────┴──────────────────┬──────────────────┘
                   │                                     │
                   ▼                                     ▼
┌───────────────────────────────────────────────────────────────────────────┐
│                        FastAPI REST API (Port 8000)                       │
│                        `backend/app/main.py`                              │
├───────────────────────────────────────────────────────────────────────────┤
│  Routes: `/api/v1/matching/stage1`, `/feedback`, `/traces`, `/health`     │
│  Winner Guardrail: Only verified EXACT matches win lowest_verified_price  │
└─────────────────────────────────────┬─────────────────────────────────────┘
                                      │
                                      ▼
┌───────────────────────────────────────────────────────────────────────────┐
│                     Exact-Variant Matching Pipeline                       │
│                     `backend/app/matching/`                               │
├──────────────────────────┬────────────────────────────┬───────────────────┤
│  Spec Builder            │  Normalizer (Pint/Colors)  │  Comparator       │
│  `spec_builder.py`       │  `normalize.py`            │  `comparator.py`  │
├──────────────────────────┼────────────────────────────┼───────────────────┤
│  Three-Band Router       │  Stage C Escalation Agent  │  Distilled Model  │
│  `router.py`             │  `router.py` (LLM Judge)   │  `distill.py`     │
└──────────────────────────┴──────────────┬─────────────┴───────────────────┘
                                          │
                                          ▼
┌───────────────────────────────────────────────────────────────────────────┐
│                       Data & Infrastructure Layer                         │
├──────────────────────────────┬─────────────────────────────┬──────────────┤
│  TimescaleDB / Postgres 16   │  Redis 7                    │  SearXNG     │
│  `backend/app/models/`       │  (Session Cache & Queue)    │  (Port 8080) │
│  (Port 5433)                 │  (Port 6379)                │              │
└──────────────────────────────┴─────────────────────────────┴──────────────┘
```

## Component Responsibilities

| Component | Responsibility | File |
|---|---|---|
| DOM Extractor | In-page extraction of product title, price, selected swatches, and twisters | `shared/dom_extractor.js` |
| Spec Builder | Construct typed `VariantSpec` with strict source precedence hierarchy | `backend/app/matching/spec_builder.py` |
| Unit & Color Normalizer | Pure unit conversions (Pint), color CIELAB distance, size standard parsing | `backend/app/matching/normalize.py` |
| Deterministic Comparator | Pure 0-I/O comparison of two `VariantSpec` instances returning `MatchDecision` | `backend/app/matching/comparator.py` |
| Three-Band Router | Routes ambiguous pairs to HIGH, LOW, or MEDIUM band with isotonic calibration | `backend/app/matching/router.py` |
| Stage C Escalation Agent | LLM Judge with 4-round Serper search budget and verbatim quote verification | `backend/app/matching/router.py` |
| Serper Client | Candidate discovery across Google Shopping with lead gating and replay fixture | `backend/app/discovery/serper_client.py` |
| Decision Trace Store | Auditing and persistence of matching decisions, diffs, and review queue | `backend/app/models/matching.py` |

## Pattern Overview

**Overall:** Layered Service Architecture with Pure Deterministic Core and Asymmetric LLM Escalation.

**Key Characteristics:**
- **Zero Mock / Zero Fake Data:** Unknown attributes remain UNKNOWN and are displayed as such.
- **Asymmetric Trust:** Deterministic MISMATCH is final and cannot be overridden by any model or LLM.
- **Precision Over Recall:** A wrong variant marked as `exact_match` is treated as a P0 bug.
- **Verbatim Span Grounding:** LLM extraction is only accepted if every extracted attribute value is a verbatim substring of the raw webpage text.

## Layers

**Client Layer (`extension/`, `frontend/`):**
- Purpose: Captures the active product listing in Chrome and renders comparative price analytics in Next.js.
- Location: `extension/`, `frontend/src/`
- Depends on: Backend API endpoints (`/api/v1/matching/stage1`).

**API Layer (`backend/app/api/`):**
- Purpose: Validates requests, measures execution time, applies winner guardrails, and records decision traces.
- Location: `backend/app/api/v1/routes.py`
- Used by: Chrome Extension and Dashboard.

**Matching & Intelligence Layer (`backend/app/matching/`):**
- Purpose: Multi-stage matching from fast deterministic Stage 1 (<10ms) to Stage 2 RRF retrieval and Stage C LLM escalation.
- Location: `backend/app/matching/`
- Contains: Pure functional comparisons, unit normalization, ML distilled models.

**Persistence Layer (`backend/app/models/`, `backend/app/db/`):**
- Purpose: Async PostgreSQL models with Alembic migrations.
- Location: `backend/app/models/`, `backend/alembic/versions/`

## Data Flow

### Primary Request Path (`POST /api/v1/matching/stage1`)

1. User visits PDP on Amazon/Flipkart/Myntra -> `dom_extractor.js` runs in Chrome context.
2. Extension sends source spec and candidates to `POST /api/v1/matching/stage1` (`backend/app/api/v1/routes.py:165`).
3. `spec_builder.build_spec_from_payload()` constructs `VariantSpec` with verified evidence.
4. `decide(source_spec, candidate_spec)` runs in `comparator.py` (<1ms per pair).
5. Only candidates with `bucket == EXACT` and `in_stock == True` qualify for `lowest_verified_price`.
6. Full decision payload is logged asynchronously to `decision_traces` table.
7. Result is returned with `stage1_latency_ms` header.

## Key Abstractions

**`VariantSpec` (`backend/app/matching/contracts.py`):**
- Standardized product representation including `core_model`, `gtin`, `brand`, and open-vocabulary normalized `attrs`.

**`MatchDecision` (`backend/app/matching/contracts.py`):**
- Structured comparison verdict containing `bucket` (`EXACT`, `UNVERIFIED`, `VARIANT`, `REJECTED`), `confidence`, `diffs`, and `reasons`.

## Architectural Constraints

- **Single Precedence Hierarchy:** `DOM_SELECTED > URL_PARAM > JSONLD > HYDRATION > TITLE_PARSE > LLM_SPAN`.
- **GTIN Collision Guardrail:** GTIN equality with conflicting model/attributes triggers `gtin_collision_suspect` and is never allowed to auto-accept as `EXACT`.
- **No Network in Unit Tests:** All test suites replay from recorded fixtures (`SERP_MODE=replay`).

---

*Architecture analysis: 2026-11-30*
