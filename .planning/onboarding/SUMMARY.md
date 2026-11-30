# Onboarding Summary

**Onboarding Date:** 2026-11-30

## Repository State

OneStop is a brownfield India-first shopping decision engine and price intelligence platform. All core exact-variant matching algorithms (Milestones M1 through M8) have been built, verified with 100% test pass rate across 128 tests and 206 golden evaluation pairs, committed, and pushed to remote branch `v5`.

## Planning Artifacts Created

- `.planning/codebase/STACK.md`: Languages (Python 3.11, TypeScript), frameworks (FastAPI, Next.js 15, SQLAlchemy 2, Pint, Webcolors).
- `.planning/codebase/INTEGRATIONS.md`: External APIs (Serper Shopping, OpenRouter Gemini/Llama), PostgreSQL 16 (TimescaleDB), Redis 7, SearXNG.
- `.planning/codebase/ARCHITECTURE.md`: Extension, API layer, Exact-Variant Matching Pipeline, Winner Guardrail, and persistence.
- `.planning/codebase/STRUCTURE.md`: Directory layouts, key entry points, and convention guides.
- `.planning/codebase/CONVENTIONS.md`: Typing standards, error handling patterns, and DOM extractor byte-parity rule.
- `.planning/codebase/TESTING.md`: Pytest, Hypothesis property tests, and zero-network eval harness.
- `.planning/codebase/CONCERNS.md`: Marketplace GTIN collisions, Windows host port 5433 mapping, and Serper API quota.
- `.planning/PROJECT.md`: Project charter, core value, and business goals.
- `.planning/REQUIREMENTS.md`: Functional, performance, and traceability requirements.
- `.planning/ROADMAP.md`: Milestones v1.0 through v6.0.
- `.planning/STATE.md`: Active position, completed milestones, and verification status.
- `.planning/config.json`: GSD workflow configuration.

## Next Commands

To plan new feature development or begin milestone v6.0:
```text
/gsd-plan-phase
/gsd-progress
```

---

*Onboarding completed: 2026-11-30*
