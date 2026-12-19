---
last_mapped_commit: 63b3bd69b25cb6ecf10b1e3d3f3efb484923a6c6
last_mapped_at: 2026-11-30
---
# Coding Conventions

**Analysis Date:** 2026-11-30

## Naming Patterns

**Files:**
- Python modules: `snake_case.py` (e.g. `comparator.py`, `spec_builder.py`).
- Test files: `test_<feature>.py` (e.g. `test_m1_matching_comparator.py`).
- JavaScript / TypeScript: `camelCase.js` for library files (`dom_extractor.js`), `PascalCase.tsx` for React UI components (`Dashboard.tsx`).

**Functions:**
- Python: `snake_case()` (e.g. `decide()`, `normalize_color()`, `build_spec_from_payload()`).
- JavaScript / TypeScript: `camelCase()` (e.g. `extractSelectedVariantAttrs()`).

**Variables:**
- `snake_case` in Python; `camelCase` in JS/TS.
- Constants: `UPPER_SNAKE_CASE` (e.g. `GOLDEN_PATH`, `REPORT_PATH`, `COLOR_ALIASES`).

**Types & Classes:**
- `PascalCase` in both Python and TypeScript (e.g. `VariantSpec`, `MatchDecision`, `Bucket`, `Verdict`).

## Code Style

**Python:**
- Fully typed with Python 3.11 annotations and `from __future__ import annotations`.
- Pydantic v2 `BaseModel` and `StrEnum` for contract definitions.
- Strict functional isolation: `comparator.py` and `normalize.py` have zero I/O and zero database dependencies.

**Linting & Quality:**
- Enforced formatting: 4 spaces indent, double quotes, no trailing whitespace.
- Zero mock / fake data invariant strictly adhered to.

## Import Organization

**Order:**
1. Future imports (`from __future__ import annotations`).
2. Standard library modules (`import json`, `import time`, `from pathlib import Path`).
3. Third-party dependencies (`import pytest`, `from pydantic import BaseModel`, `import pint`).
4. Internal application imports (`from app.matching.contracts import ...`).

## Error Handling

**Patterns:**
- Deterministic match engine uses typed verdicts (`MATCH`, `MISMATCH`, `UNKNOWN`) rather than raising exceptions for business mismatches.
- Unselected or ambiguous variant attributes emit explicit `UNKNOWN` values rather than falling back to parent product defaults.
- Span grounding errors immediately degrade attribute evidence confidence or revert to `UNKNOWN`.

## Logging

**Framework:**
- Python standard library `logging` via `logging.getLogger("app")`.

**Patterns:**
- Timing middleware logs all HTTP requests: `logger.info("HTTP %s %s -> %d (%.1fms)", ...)`.
- Critical mismatch decisions log exact differing attributes and values for forensic review.

## Byte Parity Invariant

**Cross-Boundary Synchronization:**
- `shared/dom_extractor.js` is the source of truth for in-browser extraction.
- `extension/dom_extractor.js` must be synchronized on every edit and verified byte-identical:
  ```powershell
  fc.exe /b shared\dom_extractor.js extension\dom_extractor.js
  ```

---

*Convention analysis: 2026-11-30*
