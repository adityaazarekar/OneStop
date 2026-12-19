"""Step 1 live ground-truth benchmark core (`backend/app/fetch/benchmark.py`).

Measures per-store, per-tier accuracy of the REAL fetch + extraction stack against user-verified truth
(`data/live_truth.jsonl`, read-only, never used for training or tuning). Nothing here fabricates data: with no truth
file the loader raises, and callers report "unmeasured".

Outcomes per (url, tier):
  correct  - verified price == truth price exactly (Decimal) and the listing was not flagged needs_review
  wrong    - a verified price was produced but differs from truth
  abstain  - page fetched but no verified price (or needs_review)
  blocked  - fetch failed / block page / provider disabled-or-capped
Accuracy = correct / n (abstain and blocked count as not-correct). Precision-when-answered = correct / (correct+wrong).
"""
from __future__ import annotations

import hashlib
import json
import statistics
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, field_validator

from app.fetch.adapters import extract_tier_a_structured, extract_tier_b_adapter, lookup_adapter, reconcile_two_tiers
from app.fetch.contracts import FetchProvider, FetchResult
from app.fetch.guards import registrable_host

Outcome = Literal["correct", "wrong", "abstain", "blocked"]
PLACEHOLDER = "REPLACE_ME"


class TruthRecord(BaseModel):
    url: str
    truth_price: Decimal
    truth_in_stock: bool | None = None
    truth_seller: str | None = None
    truth_variant: dict[str, str] | None = None
    store: str | None = None
    pincode: str | None = None
    verified_at: str
    verified_by: str

    @field_validator("truth_price", mode="before")
    @classmethod
    def _price(cls, v: Any) -> Decimal:
        try:
            d = Decimal(str(v).replace(",", "").strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"truth_price not a decimal: {v!r}") from exc
        if d <= 0:
            raise ValueError("truth_price must be > 0")
        return d

    @property
    def store_key(self) -> str:
        if self.store:
            return self.store
        spec = lookup_adapter(self.url)
        return spec.retailer if spec else registrable_host(self.url)


def load_truth(path: Path) -> list[TruthRecord]:
    if not path.exists():
        raise FileNotFoundError(f"live truth file not found: {path} (no accuracy can be reported without it)")
    out: list[TruthRecord] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if PLACEHOLDER in line:
            raise ValueError(f"{path}:{n} still contains {PLACEHOLDER}; truth must be real, user-verified data")
        out.append(TruthRecord.model_validate(json.loads(line)))
    if not out:
        raise ValueError(f"{path} contains no records")
    return out


@dataclass(frozen=True)
class Observation:
    price: Decimal | None
    in_stock: str | None  # "in_stock" | "out_of_stock" | None (not verified)
    seller: str | None
    title: str | None
    method: str | None
    needs_review: bool


def extract_observation(html: str, url: str) -> Observation:
    """Our own deterministic extractors only (provenance preserved): Tier B adapter, Tier A JSON-LD, reconciled."""
    b = extract_tier_b_adapter(html, url)
    a = extract_tier_a_structured(html, url)
    primary = b if (b is not None and b.price.verified) else a
    if primary is None or not primary.price.verified:
        return Observation(None, None, None, None, None, False)
    secondary = a if primary is b else b
    if secondary is not None and secondary.price.verified:
        primary = reconcile_two_tiers(primary, secondary)
    return Observation(
        price=Decimal(str(primary.price.value)),
        in_stock=str(primary.in_stock.value) if primary.in_stock.verified and primary.in_stock.value else None,
        seller=str(primary.seller_name.value) if primary.seller_name.verified and primary.seller_name.value else None,
        title=str(primary.title.value) if primary.title.verified and primary.title.value else None,
        method=primary.tier_method,
        needs_review=primary.needs_review,
    )


def _norm(s: str | None) -> str:
    return " ".join((s or "").casefold().split())


@dataclass(frozen=True)
class RecordScore:
    url: str
    store: str
    tier: str
    outcome: Outcome
    price_observed: Decimal | None
    price_truth: Decimal
    stock_ok: bool | None
    seller_ok: bool | None
    variant_ok: bool | None
    latency_ms: float
    cost_microcents: int
    error: str | None = None


def score_record(truth: TruthRecord, tier: str, fetch: FetchResult | None, latency_ms: float = 0.0) -> RecordScore:
    base = dict(url=truth.url, store=truth.store_key, tier=tier, price_truth=truth.truth_price,
                latency_ms=latency_ms, cost_microcents=fetch.credits_used if fetch else 0)
    if fetch is None or not fetch.ok:
        return RecordScore(outcome="blocked", price_observed=None, stock_ok=None, seller_ok=None, variant_ok=None,
                           error=(fetch.error or ("blocked" if fetch and fetch.blocked else "no_fetch")) if fetch else "no_fetch",
                           **base)  # type: ignore[arg-type]
    obs = extract_observation(fetch.html or "", truth.url)
    if obs.price is None or obs.needs_review:
        return RecordScore(outcome="abstain", price_observed=obs.price, stock_ok=None, seller_ok=None,
                           variant_ok=None, **base)  # type: ignore[arg-type]
    stock_ok = None if truth.truth_in_stock is None or obs.in_stock is None else (
        (obs.in_stock == "in_stock") == truth.truth_in_stock)
    seller_ok = None if not truth.truth_seller else (_norm(obs.seller) == _norm(truth.truth_seller) if obs.seller else False)
    variant_ok = None if not truth.truth_variant else (
        bool(obs.title) and all(_norm(v) in _norm(obs.title) for v in truth.truth_variant.values()))
    outcome: Outcome = "correct" if obs.price == truth.truth_price else "wrong"
    return RecordScore(outcome=outcome, price_observed=obs.price, stock_ok=stock_ok, seller_ok=seller_ok,
                       variant_ok=variant_ok, **base)  # type: ignore[arg-type]


def _rate(vals: list[bool | None]) -> float | None:
    known = [v for v in vals if v is not None]
    return round(sum(known) / len(known), 4) if known else None


def aggregate(scores: list[RecordScore]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[RecordScore]] = defaultdict(list)
    for s in scores:
        groups[(s.store, s.tier)].append(s)
    rows: list[dict[str, Any]] = []
    for (store, tier), g in sorted(groups.items()):
        n = len(g)
        c = sum(1 for s in g if s.outcome == "correct")
        w = sum(1 for s in g if s.outcome == "wrong")
        a = sum(1 for s in g if s.outcome == "abstain")
        b = sum(1 for s in g if s.outcome == "blocked")
        lats = sorted(s.latency_ms for s in g)
        rows.append({
            "store": store, "tier": tier, "n": n, "correct": c, "wrong": w, "abstain": a, "blocked": b,
            "accuracy": round(c / n, 4), "precision_when_answered": round(c / (c + w), 4) if (c + w) else None,
            "abstain_rate": round(a / n, 4), "block_rate": round(b / n, 4),
            "p50_latency_ms": round(statistics.median(lats), 1) if lats else None,
            "p95_latency_ms": round(lats[min(len(lats) - 1, int(len(lats) * 0.95))], 1) if lats else None,
            "cost_microcents_total": sum(s.cost_microcents for s in g),
            "cost_microcents_per_lookup": round(sum(s.cost_microcents for s in g) / n, 1),
            "seller_accuracy": _rate([s.seller_ok for s in g]), "stock_accuracy": _rate([s.stock_ok for s in g]),
            "variant_accuracy": _rate([s.variant_ok for s in g]),
        })
    return rows


def render_table(rows: list[dict[str, Any]]) -> str:
    hdr = ["store", "tier", "n", "acc", "prec@ans", "abstain", "block", "p50ms", "p95ms", "µ¢/lookup", "seller", "stock", "variant"]
    f = lambda v: "-" if v is None else (f"{v:.2%}" if isinstance(v, float) and v <= 1.0 else str(v))  # noqa: E731
    lines = [" | ".join(hdr)]
    for r in rows:
        lines.append(" | ".join(map(str, [
            r["store"], r["tier"], r["n"], f(r["accuracy"]), f(r["precision_when_answered"]), f(r["abstain_rate"]),
            f(r["block_rate"]), r["p50_latency_ms"], r["p95_latency_ms"], r["cost_microcents_per_lookup"],
            f(r["seller_accuracy"]), f(r["stock_accuracy"]), f(r["variant_accuracy"])])))
    return "\n".join(lines)


class SnapshotStore:
    """Raw-HTML snapshot fixtures: <root>/<store>/<urlhash>__<provider>__<YYYY-MM-DD>.html (+ .json meta)."""

    def __init__(self, root: Path) -> None:
        self.root = root

    @staticmethod
    def _h(url: str) -> str:
        return hashlib.sha256(url.strip().encode()).hexdigest()[:16]

    def save(self, store: str, result: FetchResult) -> Path | None:
        if not result.ok:
            return None  # never snapshot failures/block pages as truth-bearing pages
        d = self.root / store
        d.mkdir(parents=True, exist_ok=True)
        stem = f"{self._h(result.url)}__{result.provider}__{result.fetched_at.date().isoformat()}"
        (d / f"{stem}.html").write_text(result.html or "", encoding="utf-8")
        (d / f"{stem}.json").write_text(json.dumps({
            "url": result.url, "provider": result.provider, "tier_used": result.tier_used,
            "fetched_at": result.fetched_at.isoformat(), "credits_used": result.credits_used,
            "status_code": result.status_code}), encoding="utf-8")
        return d / f"{stem}.html"

    def load(self, store: str, url: str) -> list[FetchResult]:
        d = self.root / store
        out: list[FetchResult] = []
        for meta_path in sorted(d.glob(f"{self._h(url)}__*.json")) if d.exists() else []:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            html = meta_path.with_suffix(".html").read_text(encoding="utf-8")
            out.append(FetchResult(url=url, provider=meta["provider"], html=html, status_code=meta.get("status_code", 200),
                                   tier_used=meta.get("tier_used"), credits_used=0,
                                   fetched_at=datetime.fromisoformat(meta["fetched_at"])))
        return out


def combined_from(per_provider: dict[str, tuple[FetchResult | None, float]], order: list[str]) -> tuple[FetchResult | None, float, int]:
    """Simulate the funnel from already-collected per-provider fetches: first provider in `order` whose page yields a
    verified, non-review price wins. Cost = credits of providers tried up to and including the winner."""
    spent, lat = 0, 0.0
    last: FetchResult | None = None
    for name in order:
        if name not in per_provider:
            continue
        res, ms = per_provider[name]
        lat += ms
        spent += res.credits_used if res else 0
        last = res
        if res is not None and res.ok:
            obs = extract_observation(res.html or "", res.url)
            if obs.price is not None and not obs.needs_review:
                return res, lat, spent
    return last, lat, spent


def run_replay(truth: list[TruthRecord], snaps: SnapshotStore, order: list[str]) -> list[RecordScore]:
    scores: list[RecordScore] = []
    for t in truth:
        per: dict[str, tuple[FetchResult | None, float]] = {}
        for r in snaps.load(t.store_key, t.url):
            per[r.provider] = (r, 0.0)
            scores.append(score_record(t, r.provider, r, 0.0))
        if not per:
            scores.append(score_record(t, "snapshot_missing", None))
            continue
        res, _, spent = combined_from(per, order)
        sc = score_record(t, "combined", res, 0.0)
        scores.append(RecordScore(**{**sc.__dict__, "cost_microcents": spent}))
    return scores


async def run_live(truth: list[TruthRecord], providers: dict[str, FetchProvider], snaps: SnapshotStore,
                   order: list[str]) -> list[RecordScore]:
    scores: list[RecordScore] = []
    for t in truth:
        per: dict[str, tuple[FetchResult | None, float]] = {}
        for name, prov in providers.items():
            t0 = time.perf_counter()
            res = await prov.fetch(t.url)  # one attempt, no retries
            ms = (time.perf_counter() - t0) * 1000.0
            per[name] = (res, ms)
            snaps.save(t.store_key, res)
            scores.append(score_record(t, name, res, ms))
        res, lat, spent = combined_from(per, order)
        sc = score_record(t, "combined", res, lat)
        scores.append(RecordScore(**{**sc.__dict__, "cost_microcents": spent}))
    return scores


def meets_support_gate(rows: list[dict[str, Any]], *, supported: float = 0.95, limited: float = 0.85) -> dict[str, str]:
    """Per-store status from the 'combined' tier only: supported (>=95%), limited_support (<85%), else below_target."""
    out: dict[str, str] = {}
    for r in rows:
        if r["tier"] != "combined":
            continue
        out[r["store"]] = "supported" if r["accuracy"] >= supported else ("limited_support" if r["accuracy"] < limited else "below_target")
    return out
