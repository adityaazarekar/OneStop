"""Step 1 CLI: live ground-truth benchmark. Reports per-store, per-tier accuracy from REAL pages only.

  python scripts/live_benchmark.py --mode replay                       # CI-safe, saved snapshots, zero network
  python scripts/live_benchmark.py --mode live --providers local       # free local tier, real network
  python scripts/live_benchmark.py --mode live --providers local,alterlab --budget-microcents 2000

Live mode saves every successful raw fetch as a dated snapshot fixture. AlterLab is only used when listed in
--providers AND ALTERLAB_API_KEY exists; spend is hard-capped by --budget-microcents (1,000,000 = $1.00).
Never prints keys. Exits 2 (no numbers printed) when data/live_truth.jsonl is missing.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.config import settings  # noqa: E402
from app.fetch.alterlab import AlterLabProvider  # noqa: E402
from app.fetch.benchmark import (  # noqa: E402
    SnapshotStore, aggregate, load_truth, meets_support_gate, render_table, run_live, run_replay,
)
from app.fetch.providers import LocalProvider  # noqa: E402
from app.fetch.stores import InMemoryUsageStore  # noqa: E402
from app.scrapers.base_scraper import is_block_page  # noqa: E402

DEFAULT_TRUTH = REPO_ROOT / "data" / "live_truth.jsonl"
DEFAULT_SNAPS = REPO_ROOT / "backend" / "tests" / "fixtures" / "live_snapshots"
DEFAULT_REPORT = REPO_ROOT / "data" / "reports" / "live_benchmark_report.json"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--truth", type=Path, default=DEFAULT_TRUTH)
    ap.add_argument("--snapshots", type=Path, default=DEFAULT_SNAPS)
    ap.add_argument("--mode", choices=["replay", "live"], default="replay")
    ap.add_argument("--providers", default="local", help="comma list, priority order: local,alterlab")
    ap.add_argument("--budget-microcents", type=int, default=0, help="hard AlterLab cap for this run")
    ap.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    args = ap.parse_args()

    try:
        truth = load_truth(args.truth)
    except (FileNotFoundError, ValueError) as exc:
        print(f"UNMEASURED: {exc}", file=sys.stderr)
        return 2

    order = [p.strip() for p in args.providers.split(",") if p.strip()]
    snaps = SnapshotStore(args.snapshots)
    if args.mode == "replay":
        scores = run_replay(truth, snaps, order)
    else:
        providers: dict = {}
        for name in order:
            if name == "local":
                providers["local"] = LocalProvider(block_detector=is_block_page)
            elif name == "alterlab":
                if not settings.alterlab_api_key or args.budget_microcents <= 0:
                    print("alterlab skipped: needs ALTERLAB_API_KEY in .env and --budget-microcents > 0", file=sys.stderr)
                    continue
                providers["alterlab"] = AlterLabProvider(
                    InMemoryUsageStore(), enabled=True, daily_cap=args.budget_microcents, block_detector=is_block_page)
            else:
                print(f"unknown provider {name!r}", file=sys.stderr)
        scores = asyncio.run(run_live(truth, providers, snaps, [o for o in order if o in providers]))

    rows = aggregate(scores)
    print(render_table(rows))
    status = meets_support_gate(rows)
    print("\nsupport status (combined tier):", json.dumps(status, indent=2))
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps({"mode": args.mode, "n_truth": len(truth), "rows": rows, "status": status}, indent=2),
                           encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
