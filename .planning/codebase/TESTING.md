---
last_mapped_commit: 63b3bd69b25cb6ecf10b1e3d3f3efb484923a6c6
last_mapped_at: 2026-11-30
---
# Testing Patterns

**Analysis Date:** 2026-11-30

## Test Framework

**Runner:**
- `pytest` 8.4.2
- Configuration: `backend/pytest.ini`

**Assertion Libraries & Extensions:**
- Standard Python `assert`
- `hypothesis` 6.170 (property-based generative fuzzing for normalizers and Pint conversions)
- `pytest-asyncio` 0.26 (async endpoint & database testing)
- `pytest-cov` 7.1.0 (coverage metrics)

**Run Commands:**
```powershell
# Always dot-source dev-env first:
. .\scripts\dev-env.ps1
Set-Location backend

# Run all 128 tests:
pytest

# Run golden evaluation harness:
pytest -m eval -v

# Run direct harness evaluation script:
python tests/eval/harness.py

# Run specific milestone tests:
pytest tests/test_m1_matching_comparator.py
```

## Test File Organization

**Location:**
- Dedicated `backend/tests/` directory with fixtures in `backend/tests/fixtures/` and eval suite in `backend/tests/eval/`.

**Structure:**
```text
backend/tests/
├── eval/
│   ├── golden.jsonl                 # 72 products, 206 labeled pairs across 7 slices
│   ├── harness.py                   # Eval comparator & metrics calculation
│   ├── latest_eval_report.json      # Stamped benchmark report
│   └── test_eval_harness.py         # CI-gated pytest suite (floors: precision >= 0.99)
├── fixtures/
│   ├── serp_replay.json             # Recorded Serper Shopping responses
│   └── variants/                    # HTML & JSON multi-variant fixtures
├── test_m1_matching_comparator.py   # M1 deterministic comparator & Hypothesis properties
├── test_m2_selected_variant_capture.py # M2 variant capture & DOM extraction
├── test_m4_serper_and_span_pdp.py   # M4 Serper replay & span verification
├── test_m5_retrieval_router_agent.py# M5 RRF retrieval & Three-Band Router
├── test_m6_api_traces_feedback.py   # M6 API integration & latency verification
└── test_m7_m8_label_factory_and_distill.py # M7/M8 consensus labels & distilled matcher
```

## Test Structure

**Parametrized Comparator Test Pattern:**
```python
@pytest.mark.parametrize("src_case, cand_case, expected_bucket", [
    (case_black_128, case_black_128, Bucket.EXACT),
    (case_black_128, case_blue_128, Bucket.VARIANT),
    (case_black_128, case_black_256, Bucket.VARIANT),
])
def test_comparator_decisions(src_case, cand_case, expected_bucket):
    decision = decide(src_case, cand_case)
    assert decision.bucket == expected_bucket
```

**Hypothesis Property Test Pattern:**
```python
@given(st.integers(min_value=1, max_value=2048))
def test_storage_normalization_idempotence(val):
    raw = f"{val} GB"
    norm1 = normalize_quantity(raw, AttrKind.QUANTITY)
    norm2 = normalize_quantity(norm1.norm, AttrKind.QUANTITY)
    assert norm1.norm == norm2.norm
```

## Mocking & Network Policy

**Zero Network Policy:**
- Unit and evaluation tests NEVER make live network calls.
- Serper queries run in replay mode (`SERP_MODE=replay`) backed by `backend/tests/fixtures/serp_replay.json`.
- LLM calls in CI are tested with recorded span-grounded fixtures or mocked clients.

## Coverage & Quality Floors

**CI Floors:**
- Exact Precision: $\ge 0.99$ (0 false exacts allowed across all slices).
- Exact Recall: $\ge 0.80$.
- Hallucinated Span Rate: $== 0.0$ (verbatim substring guarantee).
- Stage-1 p95 Latency: $< 500\text{ ms}$ (actual benchmark: $0.057\text{ ms}$).

---

*Testing analysis: 2026-11-30*
