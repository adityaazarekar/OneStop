"""Step 3 Deterministic Consensus Resolver (`backend/app/pricing/consensus.py`).

Pure `Decimal` functions, zero I/O:
- Filters observations to `verified=True`, `value > 0`, `is_fresh(...)`, and `same_context(...)`.
- Groups observations by value within tolerance `max(Rs 10, 0.5%)`.
- Verdict rules:
  * `VERIFIED`: >= 2 DISTINCT `SourceFamily` values agree in the winning cluster AND no other cluster conflicts.
  * `CONFLICT`: >= 2 clusters exist beyond tolerance -> `value=None`, `conflicting_values` populated (`needs_review`).
  * `SINGLE_SOURCE`: 1 cluster, 1 `SourceFamily` -> `value=cluster_median`, `can_win=False` (`unconfirmed`).
  * `NO_FRESH_DATA`: 0 eligible observations -> `value=None`, `can_win=False`.
- Invariant: ONLY `status == VERIFIED` has `can_win == True`. `0` `SINGLE_SOURCE` or `CONFLICT` prices ever win.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from enum import StrEnum
from statistics import median

from pydantic import BaseModel, Field

from app.pricing.context import (
    PriceContext,
    PriceObservation,
    SourceFamily,
    format_as_of,
    is_fresh,
    same_context,
)

ABS_TOL_INR = Decimal("10.00")
REL_TOL = Decimal("0.005")
TWOPLACES = Decimal("0.01")


def _q2(val: Decimal) -> Decimal:
    return val.quantize(TWOPLACES, rounding=ROUND_HALF_UP)


def price_tolerance(v: Decimal) -> Decimal:
    return max(ABS_TOL_INR, v * REL_TOL)


def within_tolerance(a: Decimal, b: Decimal) -> bool:
    hi = max(a, b)
    return abs(a - b) <= price_tolerance(hi)


class ResolutionStatus(StrEnum):
    VERIFIED = "VERIFIED"
    SINGLE_SOURCE = "SINGLE_SOURCE"
    CONFLICT = "CONFLICT"
    NO_FRESH_DATA = "NO_FRESH_DATA"


class Resolution(BaseModel):
    status: ResolutionStatus
    value: Decimal | None
    agreeing_families: list[SourceFamily] = Field(default_factory=list)
    conflicting_values: list[Decimal] = Field(default_factory=list)
    observations: list[PriceObservation] = Field(default_factory=list)
    as_of: datetime | None = None
    as_of_display: str = "timestamp not verified"
    ui_badge: str = "Needs review"  # "Verified" | "Unconfirmed" | "Needs review"
    can_win: bool = False


def cluster_by_value(obs: list[PriceObservation]) -> list[list[PriceObservation]]:
    """Order-invariant clustering: sort observations by `(value, family.value, source_url)` first so permutation
    of input order can never alter cluster membership."""
    if not obs:
        return []
    ordered = sorted(obs, key=lambda o: (o.value, o.family.value, o.source_url, o.captured_at))
    clusters: list[list[PriceObservation]] = [[ordered[0]]]
    for item in ordered[1:]:
        anchor_med = _q2(Decimal(median(x.value for x in clusters[-1])))
        if within_tolerance(item.value, anchor_med) and within_tolerance(item.value, clusters[-1][0].value):
            clusters[-1].append(item)
        else:
            clusters.append([item])
    return clusters


def median_value(cluster: list[PriceObservation]) -> Decimal:
    return _q2(Decimal(median(o.value for o in cluster)))


def conflicts_with(best: list[PriceObservation], clusters: list[list[PriceObservation]]) -> bool:
    if len(clusters) <= 1:
        return False
    best_med = median_value(best)
    return any(c is not best and not within_tolerance(best_med, median_value(c)) for c in clusters)


def resolve(
    obs: list[PriceObservation],
    *,
    target_context: PriceContext | None = None,
    now: datetime | None = None,
    max_age_seconds: int = 3600,
) -> Resolution:
    """Pure deterministic multi-source price resolver."""
    ctx = target_context or (obs[0].context if obs else PriceContext())
    eligible = [
        o for o in obs
        if o.verified and o.value > 0 and is_fresh(o, now=now, max_age_seconds=max_age_seconds) and same_context(o, ctx)
    ]
    if not eligible:
        return Resolution(
            status=ResolutionStatus.NO_FRESH_DATA,
            value=None,
            ui_badge="Needs review",
            can_win=False,
        )

    clusters = cluster_by_value(eligible)
    # Deterministic tie-break: most distinct source families, then most observations, then lowest median price
    best = max(clusters, key=lambda c: (len({o.family for o in c}), len(c), -median_value(c)))
    fams = sorted({o.family for o in best}, key=lambda f: f.value)
    newest_ts = max(o.captured_at for o in best)

    if len(fams) >= 2 and not conflicts_with(best, clusters):
        val = median_value(best)
        return Resolution(
            status=ResolutionStatus.VERIFIED,
            value=val,
            agreeing_families=fams,
            observations=best,
            as_of=newest_ts,
            as_of_display=format_as_of(newest_ts, now=now),
            ui_badge="Verified",
            can_win=True,
        )

    if len(clusters) > 1:
        all_newest = max(o.captured_at for o in eligible)
        conflict_vals = sorted({median_value(c) for c in clusters})
        return Resolution(
            status=ResolutionStatus.CONFLICT,
            value=None,
            agreeing_families=[],
            conflicting_values=conflict_vals,
            observations=eligible,
            as_of=all_newest,
            as_of_display=format_as_of(all_newest, now=now),
            ui_badge="Needs review",
            can_win=False,
        )

    val = median_value(best)
    return Resolution(
        status=ResolutionStatus.SINGLE_SOURCE,
        value=val,
        agreeing_families=fams,
        observations=best,
        as_of=newest_ts,
        as_of_display=format_as_of(newest_ts, now=now),
        ui_badge="Unconfirmed",
        can_win=False,
    )
