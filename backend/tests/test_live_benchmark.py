"""Step 1 tests (`backend/tests/test_live_benchmark.py`).

NOTE: HTML below is synthetic and exists ONLY to unit-test scoring/aggregation LOGIC. None of these numbers are
accuracy measurements. Real accuracy comes solely from `scripts/live_benchmark.py` on `data/live_truth.jsonl`.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from app.fetch.benchmark import (
    SnapshotStore, TruthRecord, aggregate, combined_from, load_truth, meets_support_gate,
    render_table, run_live, run_replay, score_record,
)
from app.fetch.contracts import FetchResult

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
URL = "https://www.croma.com/apple-iphone-15-black/p/300652"


def page(price: str, *, stock_out: bool = False) -> str:
    return (f"<html><h1 class='pd-title'>Apple iPhone 15 (Black, 128GB)</h1>"
            f"<div data-price='{price}'>Rs {price}</div>"
            f"{'<p>Out of stock</p>' if stock_out else '<button data-cart-btn=1>Add to Cart</button>'}</html>")


def truth(price: str = "68,599.00", **kw) -> TruthRecord:
    return TruthRecord(url=URL, truth_price=price, verified_at="2026-11-30T10:00:00+05:30", verified_by="tester", **kw)


def fetched(html: str | None, provider="local", **kw) -> FetchResult:
    return FetchResult(url=URL, provider=provider, html=html, status_code=200, **kw)


def test_load_truth_missing_and_placeholder_refused(tmp_path):
    with pytest.raises(FileNotFoundError, match="no accuracy can be reported"):
        load_truth(tmp_path / "nope.jsonl")
    f = tmp_path / "t.jsonl"
    f.write_text('{"url": "u", "truth_price": "REPLACE_ME"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="REPLACE_ME"):
        load_truth(f)
    f.write_text("# comment only\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no records"):
        load_truth(f)


def test_cli_without_truth_prints_no_numbers_and_exits_2(tmp_path):
    r = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "live_benchmark.py"), "--truth", str(tmp_path / "x.jsonl")],
                       capture_output=True, text=True, cwd=REPO_ROOT)
    assert r.returncode == 2
    assert "UNMEASURED" in r.stderr and "accuracy" not in r.stdout.lower()


def test_score_outcomes_exact_decimal_compare():
    t = truth(truth_variant={"color": "Black", "storage": "128GB"}, truth_in_stock=True)
    ok = score_record(t, "local", fetched(page("68599.00")))
    assert (ok.outcome, ok.stock_ok, ok.variant_ok) == ("correct", True, True)
    assert score_record(t, "local", fetched(page("68500.00"))).outcome == "wrong"      # Rs 99 off is still wrong
    assert score_record(t, "local", fetched("<html>no price</html>")).outcome == "abstain"
    blocked = score_record(t, "local", FetchResult(url=URL, provider="local", status_code=403, blocked=True, error="blocked"))
    assert blocked.outcome == "blocked"
    assert score_record(t, "alterlab", None).outcome == "blocked"
    oos = score_record(t, "local", fetched(page("68599.00", stock_out=True)))
    assert oos.stock_ok is False


def test_aggregate_math_and_support_gate():
    t = truth()
    scores = [score_record(t, "combined", fetched(page("68599.00"))) for _ in range(19)]
    scores.append(score_record(t, "combined", fetched(page("1.00"))))
    rows = aggregate(scores)
    assert rows[0]["n"] == 20 and rows[0]["accuracy"] == 0.95 and rows[0]["precision_when_answered"] == 0.95
    assert meets_support_gate(rows) == {"croma": "supported"}
    bad = aggregate([score_record(t, "combined", None)] * 5 + [score_record(t, "combined", fetched(page("68599")))] * 5)
    assert meets_support_gate(bad) == {"croma": "limited_support"}
    assert "croma | combined | 20" in render_table(rows)


def test_snapshot_roundtrip_skips_failures_and_replay_combined_cost(tmp_path):
    snaps = SnapshotStore(tmp_path)
    assert snaps.save("croma", FetchResult(url=URL, provider="local", status_code=403, blocked=True, error="x")) is None
    snaps.save("croma", fetched(page("68599.00"), "alterlab", credits_used=200, tier_used="1",
                                fetched_at=datetime(2026, 11, 30, tzinfo=timezone.utc)))
    saved = list((tmp_path / "croma").glob("*alterlab__2026-11-30.html"))
    assert len(saved) == 1
    scores = run_replay([truth()], snaps, ["local", "alterlab"])
    by_tier = {s.tier: s for s in scores}
    assert by_tier["alterlab"].outcome == "correct" and by_tier["combined"].outcome == "correct"
    assert by_tier["combined"].cost_microcents == 0  # replay never re-spends
    assert run_replay([truth()], SnapshotStore(tmp_path / "empty"), ["local"])[0].tier == "snapshot_missing"


def test_combined_falls_through_blocked_local_to_alterlab_and_sums_cost():
    per = {"local": (FetchResult(url=URL, provider="local", blocked=True, error="blocked"), 120.0),
           "alterlab": (fetched(page("68599.00"), "alterlab", credits_used=200), 900.0)}
    res, lat, spent = combined_from(per, ["local", "alterlab"])
    assert res is not None and res.provider == "alterlab" and spent == 200 and lat == 1020.0


@pytest.mark.asyncio
async def test_run_live_one_attempt_per_provider_and_saves_snapshot(tmp_path):
    class P:
        name = "local"
        calls = 0

        async def fetch(self, url):
            P.calls += 1
            return fetched(page("68599.00"))

    scores = await run_live([truth()], {"local": P()}, SnapshotStore(tmp_path), ["local"])
    assert P.calls == 1 and {s.tier for s in scores} == {"local", "combined"}
    assert list((tmp_path / "croma").glob("*.html"))


def test_live_truth_replay_gate_runs_only_on_real_data():
    """CI gate on REAL data. Skipped (not passed) until data/live_truth.jsonl and real snapshots exist."""
    tp = REPO_ROOT / "data" / "live_truth.jsonl"
    if not tp.exists():
        pytest.skip("UNMEASURED: data/live_truth.jsonl absent - no live accuracy can be asserted")
    rows = aggregate(run_replay(load_truth(tp), SnapshotStore(REPO_ROOT / "backend/tests/fixtures/live_snapshots"),
                                ["local", "alterlab", "extension"]))
    status = meets_support_gate(rows)
    assert status, "truth present but no replayable snapshots: run scripts/live_benchmark.py --mode live first"
    assert all(v != "limited_support" for v in status.values()), status
