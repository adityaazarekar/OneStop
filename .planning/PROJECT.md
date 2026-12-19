# OneStop — Price Intelligence Platform

## What This Is

India-first shopping decision engine comprising a Chrome MV3 extension, a high-performance FastAPI backend with PostgreSQL 16 + TimescaleDB and Redis 7, and a Next.js 15 analytics dashboard. OneStop accurately discovers cross-store product listings (Amazon.in, Flipkart, Croma, Vijay Sales, Myntra) and provides exact-variant price intelligence with unit math.

## Core Value

Exact-variant accuracy: A cross-store listing is accepted as an exact match if and only if core model, color, size, storage/RAM, pack quantity, and condition are all verified identical to the source product listing.

## Business Context

- **Customer:** Indian online shoppers seeking the lowest verified price across trusted e-commerce platforms.
- **Revenue model:** Affiliate partnerships, price-drop alerts, and premium buyer intelligence.
- **Success metric:** Zero false-exact variant matches ($0$ false positives) with sub-second Stage 1 latency (<500ms p95).
- **Strategy notes:** Precision over recall; deterministic mismatch overrides all probabilistic or LLM predictions.

## Requirements

### Validated

- [x] **M1 Contracts & Deterministic Comparator:** Strict Pydantic v2 schemas, `pint` physical unit conversions, CIELAB color $\Delta E < 5$, and pure 0-I/O `decide()`.
- [x] **M2 Selected Variant Capture:** In-browser twister/swatch extraction emitting verified attributes with strict precedence hierarchy.
- [x] **M3 Golden Eval Suite:** 72 products, 206 labeled pairs across 7 slices (single-attr flip, pack trap, Hinglish, GTIN collision) with CI-gated floors.
- [x] **M4 Serper Candidate Generation:** Discovery client with replay fixtures (`SERP_MODE=replay`) and verbatim substring grounding.
- [x] **M5 Hybrid Retrieval & Three-Band Router:** 3-channel retrieval (GTIN + BM25 + Dense) with RRF fusion and calibrated Stage C LLM escalation agent.
- [x] **M6 API Integration & Traces:** Fast Stage 1 endpoint with Winner Guardrail and full audit logging (`decision_traces`, `review_queue`).
- [x] **M7 Consensus Label Factory:** 3,200 mined pairs with dual-family consensus labeling and 300-pair held-out human audit set.
- [x] **M8 Distilled Matcher:** Small cross-encoder scoring model with barcode dropout ($p=0.3$) and GTIN collision guardrails.

### Active

- [ ] **Production Deployment & Monitoring:** End-to-end integration containerization, canary validation, and live price monitoring.

### Out of Scope

- UI redesign — frozen to maintain focus on precision matching engine.
- Warranty Vault & Exchange Calculator — deferred to future milestones.
- Quick-Commerce & B2B platforms — India marketplace consumer focus first.

## Context

- Operating System: Windows 11 with Docker Desktop WSL2 backend.
- Database: TimescaleDB PostgreSQL 16 running on host port `5433` (`docker-compose.yml`).
- Cache: Redis 7 on host port `6379`.
- Meta Search: SearXNG on host port `8080`.

## Constraints

- Zero fake/mock data policy: Unknown stays unknown.
- Tests never make live network calls; offline replay from recorded fixtures (`SERP_MODE=replay`).
- Asymmetric trust: LLMs can never override a deterministic mismatch.

---

*Project initialized: 2026-11-30*
