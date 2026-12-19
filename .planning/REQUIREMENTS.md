# Requirements

## Overview

OneStop exact-variant matching engine requirements across functional, performance, security, and verification dimensions.

## Functional Requirements

- **FR-1 Exact-Variant Verification:** Match decisions must evaluate core model, color, size, storage/RAM, pack quantity, unit size, and item condition.
- **FR-2 Precedence Hierarchy:** Source evidence selection must adhere to: `DOM_SELECTED > URL_PARAM > JSONLD > HYDRATION > TITLE_PARSE > LLM_SPAN`.
- **FR-3 Winner Guardrail:** Only candidates classified as `exact_match` and `in_stock == True` with `listed_price > 0` are eligible to win `lowest_verified_price`.
- **FR-4 Collision Guardrail:** GTIN agreement with conflicting product names or core attributes triggers `gtin_collision_suspect` and is capped to `unverified`.
- **FR-5 Verbatim Span Grounding:** Any attribute value derived from an LLM must be grounded by a verbatim substring verified present in raw page text (`span in page_text`).

## Performance Requirements

- **PR-1 Stage 1 Latency:** Cold response $< 500\text{ ms}$; warm p95 $< 100\text{ ms}$ (actual benchmark: $0.057\text{ ms}$ comparator, $\sim 40\text{ ms}$ HTTP).
- **PR-2 Zero Network Unit Tests:** 100% of unit tests replay from offline fixtures without touching the external network.
- **PR-3 Precision Floor:** Exact-bucket precision must exceed $0.99$ ($1.0000$ achieved on 206 golden test pairs).

## Traceability & Auditing

- **TR-1 Decision Traces:** All matching requests are persisted to PostgreSQL `decision_traces` with full input specs, candidates, diffs, and confidence.
- **TR-2 Feedback Queue:** User-reported variant/price discrepancies are saved to `review_queue` for continuous human review.

---

*Requirements baseline: 2026-11-30*
