"""Phase 7 Operations, Adapter Drift Alerts & Nightly Regression Gate (`backend/app/ops/metrics.py`).

Tracks per-adapter metrics (success rate, p50/p95 latency, unverified rate, block rate), emits drift alerts,
and runs the automated golden + held-out + long-tail regression gate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel


class AdapterSnapshot(BaseModel):
    adapter: str
    total_calls: int
    success_rate: float
    unverified_rate: float
    block_rate: float
    p50_latency_ms: float
    p95_latency_ms: float


class DriftAlert(BaseModel):
    adapter: str
    kind: str  # "low_success_rate" | "high_unverified_rate" | "high_block_rate"
    measured: float
    threshold: float
    message: str


@dataclass
class _AdapterBucket:
    total: int = 0
    successes: int = 0
    unverified: int = 0
    blocked: int = 0
    latencies_ms: list[float] = field(default_factory=list)


class AdapterMetricsRegistry:
    def __init__(self) -> None:
        self._buckets: dict[str, _AdapterBucket] = {}

    def record(self, adapter: str, *, success: bool, unverified: bool, blocked: bool, latency_ms: float) -> None:
        b = self._buckets.setdefault(adapter, _AdapterBucket())
        b.total += 1
        if success:
            b.successes += 1
        if unverified:
            b.unverified += 1
        if blocked:
            b.blocked += 1
        b.latencies_ms.append(float(latency_ms))

    def snapshot(self, adapter: str) -> AdapterSnapshot:
        b = self._buckets.get(adapter, _AdapterBucket())
        if b.total == 0:
            return AdapterSnapshot(
                adapter=adapter, total_calls=0, success_rate=1.0, unverified_rate=0.0,
                block_rate=0.0, p50_latency_ms=0.0, p95_latency_ms=0.0,
            )
        lats = sorted(b.latencies_ms)
        p50 = lats[int(len(lats) * 0.50)]
        p95 = lats[min(len(lats) - 1, int(len(lats) * 0.95))]
        return AdapterSnapshot(
            adapter=adapter,
            total_calls=b.total,
            success_rate=round(b.successes / b.total, 4),
            unverified_rate=round(b.unverified / b.total, 4),
            block_rate=round(b.blocked / b.total, 4),
            p50_latency_ms=round(p50, 2),
            p95_latency_ms=round(p95, 2),
        )

    def all_snapshots(self) -> list[AdapterSnapshot]:
        return [self.snapshot(k) for k in sorted(self._buckets.keys())]

    def check_drift_alerts(
        self,
        *,
        min_calls: int = 5,
        min_success_rate: float = 0.85,
        max_unverified_rate: float = 0.20,
        max_block_rate: float = 0.15,
    ) -> list[DriftAlert]:
        alerts: list[DriftAlert] = []
        for snap in self.all_snapshots():
            if snap.total_calls < min_calls:
                continue
            if snap.success_rate < min_success_rate:
                alerts.append(DriftAlert(
                    adapter=snap.adapter, kind="low_success_rate",
                    measured=snap.success_rate, threshold=min_success_rate,
                    message=f"{snap.adapter} success_rate {snap.success_rate:.2%} < {min_success_rate:.2%}",
                ))
            if snap.unverified_rate > max_unverified_rate:
                alerts.append(DriftAlert(
                    adapter=snap.adapter, kind="high_unverified_rate",
                    measured=snap.unverified_rate, threshold=max_unverified_rate,
                    message=f"{snap.adapter} unverified_rate {snap.unverified_rate:.2%} > {max_unverified_rate:.2%}",
                ))
            if snap.block_rate > max_block_rate:
                alerts.append(DriftAlert(
                    adapter=snap.adapter, kind="high_block_rate",
                    measured=snap.block_rate, threshold=max_block_rate,
                    message=f"{snap.adapter} block_rate {snap.block_rate:.2%} > {max_block_rate:.2%}",
                ))
        return alerts


class RegressionGateError(RuntimeError):
    pass


def _live_truth_status() -> dict[str, Any]:
    """Replay saved real-page snapshots against data/live_truth.jsonl. Unmeasured (never passed) when absent."""
    from pathlib import Path

    from app.fetch.benchmark import SnapshotStore, aggregate, load_truth, meets_support_gate, run_replay

    root = Path(__file__).resolve().parents[3]
    try:
        truth = load_truth(root / "data" / "live_truth.jsonl")
    except (FileNotFoundError, ValueError) as exc:
        return {"status": "unmeasured", "reason": str(exc)}
    rows = aggregate(run_replay(truth, SnapshotStore(root / "backend" / "tests" / "fixtures" / "live_snapshots"),
                                ["local", "alterlab", "extension"]))
    return {"status": "measured", "support": meets_support_gate(rows), "rows": rows}


def run_nightly_regression_gate() -> dict[str, Any]:
    """Run M3 golden set + Phase 0 held-out & long-tail evaluations and enforce all acceptance floors."""
    from scripts.audit_leakage import build_report
    from tests.eval.harness import run_full_eval_comparison

    m3 = run_full_eval_comparison(save_report=False)["new_comparator"]
    p0 = build_report()
    ho = p0["held_out_metrics"]
    lt = p0["long_tail_metrics"]

    failures: list[str] = []
    if m3["exact_precision"] < 0.99 or m3["exact_fp"] > 0:
        failures.append(f"M3 golden exact_precision={m3['exact_precision']} fp={m3['exact_fp']}")
    if ho["exact_precision"] < 0.99 or ho["exact_recall"] < 0.85:
        failures.append(f"Held-out precision={ho['exact_precision']} recall={ho['exact_recall']}")
    if ho["coverage_ge_3_exact_stores"] < 0.80:
        failures.append(f"Held-out >=3 exact store coverage={ho['coverage_ge_3_exact_stores']}")
    if lt["exact_precision"] < 0.99 or lt["exact_recall"] < 0.85:
        failures.append(f"Long-tail precision={lt['exact_precision']} recall={lt['exact_recall']}")
    for pair_key, ov in p0["train_vs_eval_overlap"].items():
        if any(ov[f] > 0 for f in ("families", "gtins", "urls", "titles", "near_duplicate_titles")):
            failures.append(f"Train/eval leakage in {pair_key}: {ov}")

    live = _live_truth_status()
    if live.get("status") == "measured":
        bad_stores = {s: st for s, st in (live.get("support") or {}).items() if st != "supported"}
        if bad_stores:
            failures.append(f"Live-truth snapshot regression: {bad_stores}")

    if failures:
        raise RegressionGateError("; ".join(failures))

    return {
        "status": "passed_synthetic_only",
        "accuracy_claim": "Synthetic sets measure consistency only; per-store accuracy comes strictly from live_truth",
        "live_truth": live,
        "m3_golden_precision": m3["exact_precision"],
        "m3_golden_recall": m3["exact_recall"],
        "held_out_precision": ho["exact_precision"],
        "held_out_recall": ho["exact_recall"],
        "held_out_coverage_ge3": ho["coverage_ge_3_exact_stores"],
        "long_tail_precision": lt["exact_precision"],
        "long_tail_recall": lt["exact_recall"],
        "long_tail_coverage_ge3": lt["coverage_ge_3_exact_stores"],
    }

