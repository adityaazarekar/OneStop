---
last_mapped_commit: 63b3bd69b25cb6ecf10b1e3d3f3efb484923a6c6
last_mapped_at: 2026-11-30
---
# Codebase Concerns

**Analysis Date:** 2026-11-30

## Tech Debt

**Dual DOM Extractor Synchronization:**
- Issue: `shared/dom_extractor.js` and `extension/dom_extractor.js` must be kept byte-identical manually.
- Files: `shared/dom_extractor.js`, `extension/dom_extractor.js`
- Impact: If a developer updates `shared/` without copying to `extension/`, the browser extension runs outdated extraction logic.
- Fix approach: Add a git pre-commit hook or automated build step that copies `shared/dom_extractor.js` directly to `extension/dom_extractor.js`.

**PostgreSQL Port Binding on Windows:**
- Issue: Windows host has PostgreSQL mapped to port `5433` (container port 5432) in `docker-compose.yml` to prevent collision with local PostgreSQL installations.
- Files: `docker-compose.yml`, `.env`, `backend/alembic.ini`
- Impact: Tools assuming default port `5432` fail to connect without reading `.env`.
- Fix approach: Maintain explicit port documentation in README and use `DATABASE_URL` everywhere.

## Known Bugs & Edge Cases

**GTIN Collision on Marketplaces:**
- Symptoms: Same barcode reused across different product variants by sellers.
- Files: `backend/app/matching/comparator.py`, `backend/app/matching/distill.py`
- Mitigation: Name-similarity collision guardrail (`gtin_collision_suspect`) prevents barcode matches from achieving `EXACT` if core model names conflict.

**Unselected Multi-Variant Ambiguity:**
- Symptoms: When user lands on multi-variant PDP (e.g. Myntra size grid) without selecting size, default parent variant attributes might be assumed.
- Files: `shared/dom_extractor.js`, `backend/app/matching/spec_builder.py`
- Current mitigation: Explicitly emits `UNKNOWN` attribute rather than parent default to protect exact precision.

## Security Considerations

**API Key Exposure:**
- Risk: Leaking `OPENROUTER_API_KEY` or `SERPER_API_KEY` in git commits.
- Files: `.env`, `docker-compose.yml`
- Current mitigation: `.env` is listed in `.gitignore` and `SERP_MODE=replay` is used in all test environments.
- Recommendation: Add secret scanning in CI pipeline.

## Performance Bottlenecks

**Stage 1 Matching Latency Budget:**
- Budget: $< 500\text{ ms}$ warm p95.
- Current Benchmark: $0.057\text{ ms}$ for pure comparator; $\sim 40\text{ ms}$ for full HTTP endpoint including DB decision trace insert.
- Monitoring: Response header `X-Process-Time-Ms` logged on every request.

---

*Concerns analysis: 2026-11-30*
