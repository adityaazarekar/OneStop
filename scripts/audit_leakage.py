"""Phase 0a & 0b: Audit train/eval leakage and evaluate held-out & long-tail datasets.

Usage: python scripts/audit_leakage.py [--strict]
`--strict` exits 1 if `mined_pairs.jsonl` shares any product family, GTIN, URL, title, or near-duplicate title
with `golden.jsonl`, `human_audit_300.jsonl`, `held_out_eval.jsonl`, or `long_tail_eval.jsonl`.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.matching.comparator import decide  # noqa: E402
from app.matching.contracts import Bucket, VariantSpec  # noqa: E402
from app.matching.split import family_key, overlap_report  # noqa: E402

EVAL = REPO_ROOT / "backend" / "tests" / "eval"


def _load(name: str) -> list[dict[str, Any]]:
    p = EVAL / name
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def evaluate_eval_slice(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute exact_precision, exact_recall, false_exact_count, and >=3 exact store coverage per query."""
    tp = fp = fn = 0
    true_exact_stores_by_pid: dict[str, int] = collections.defaultdict(int)
    all_pids: set[str] = set()

    for r in rows:
        pid = r.get("product_id") or r["pair_id"].split("_")[1]
        all_pids.add(pid)
        src = VariantSpec.model_validate(r["source_spec"])
        cand = VariantSpec.model_validate(r["cand_spec"])
        dec = decide(src, cand)
        pred_exact = dec.bucket == Bucket.EXACT
        true_exact = bool(r.get("is_exact", r.get("expected_bucket") == Bucket.EXACT.value))

        if pred_exact and true_exact:
            tp += 1
            true_exact_stores_by_pid[pid] += 1
        elif pred_exact and not true_exact:
            fp += 1
        elif not pred_exact and true_exact:
            fn += 1

    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    queries_ge3 = sum(1 for pid in all_pids if true_exact_stores_by_pid[pid] >= 3)
    coverage_ge3 = queries_ge3 / len(all_pids) if all_pids else 0.0

    return {
        "total_pairs": len(rows),
        "unique_queries": len(all_pids),
        "exact_tp": tp,
        "exact_fp": fp,
        "exact_fn": fn,
        "exact_precision": round(precision, 4),
        "exact_recall": round(recall, 4),
        "coverage_ge_3_exact_stores": round(coverage_ge3, 4),
    }


def build_report() -> dict[str, Any]:
    golden = _load("golden.jsonl")
    mined = _load("mined_pairs.jsonl")
    audit = _load("human_audit_300.jsonl")
    held_out = _load("held_out_eval.jsonl")
    long_tail = _load("long_tail_eval.jsonl")

    return {
        "families": {
            "train_pool": len({family_key(r["source_spec"]) for r in mined}),
            "golden": len({family_key(r["source_spec"]) for r in golden}),
            "audit_300": len({family_key(r["source_spec"]) for r in audit}),
            "held_out_eval": len({family_key(r["source_spec"]) for r in held_out}),
            "long_tail_eval": len({family_key(r["source_spec"]) for r in long_tail}),
        },
        "train_vs_eval_overlap": {
            "train_vs_golden": overlap_report(mined, golden),
            "train_vs_audit_300": overlap_report(mined, audit),
            "train_vs_held_out": overlap_report(mined, held_out),
            "train_vs_long_tail": overlap_report(mined, long_tail),
            "golden_vs_held_out": overlap_report(golden, held_out),
            "golden_vs_long_tail": overlap_report(golden, long_tail),
            "held_out_vs_long_tail": overlap_report(held_out, long_tail),
        },
        "held_out_metrics": evaluate_eval_slice(held_out),
        "long_tail_metrics": evaluate_eval_slice(long_tail),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--strict", action="store_true")
    args = ap.parse_args()
    rep = build_report()
    print(json.dumps(rep, indent=2))
    if args.strict:
        bad = [
            k for k, v in rep["train_vs_eval_overlap"].items()
            if any(v[f] > 0 for f in ("families", "gtins", "urls", "titles", "near_duplicate_titles"))
        ]
        if bad:
            print("LEAKAGE DETECTED:", bad, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
