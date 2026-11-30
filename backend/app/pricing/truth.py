"""Phase 2 price truth: per exact-match cluster robust outlier detection (median + MAD, Decimal math).

An outlier is `needs_review` and may not win `lowest_verified_price` unless independently confirmed by a
second fetch tier or a cart-level check (`confirmed=True`). Clusters smaller than 3 cannot establish a
robust center, so no listing is flagged as an outlier and no listing is marked `cluster_confirmed`.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from statistics import median

MAD_SCALE = Decimal("1.4826")  # makes MAD consistent with std-dev for normal data
DEFAULT_Z = Decimal("3.5")
MIN_REL_BAND = Decimal("0.05")  # never flag within 5% of median (MAD can collapse to 0)


@dataclass(frozen=True)
class PricePoint:
    key: str
    price: Decimal
    confirmed: bool = False  # second tier or cart-level agreement


@dataclass(frozen=True)
class PriceTruthVerdict:
    key: str
    price: Decimal
    status: str  # "ok" | "needs_review" | "insufficient_cluster"
    median: Decimal | None
    mad: Decimal | None
    can_win: bool


def assess_cluster(points: list[PricePoint], z: Decimal = DEFAULT_Z) -> list[PriceTruthVerdict]:
    valid = [p for p in points if p.price > 0]
    if len(valid) < 3:
        return [PriceTruthVerdict(p.key, p.price, "insufficient_cluster", None, None, p.price > 0) for p in points]
    med = Decimal(median(p.price for p in valid))
    mad = Decimal(median(abs(p.price - med) for p in valid))
    robust_sigma = mad * MAD_SCALE
    out: list[PriceTruthVerdict] = []
    for p in points:
        if p.price <= 0:
            out.append(PriceTruthVerdict(p.key, p.price, "needs_review", med, mad, False))
            continue
        dev = abs(p.price - med)
        is_outlier = dev > med * MIN_REL_BAND and (robust_sigma == 0 or dev / robust_sigma > z)
        if is_outlier and not p.confirmed:
            out.append(PriceTruthVerdict(p.key, p.price, "needs_review", med, mad, False))
        else:
            out.append(PriceTruthVerdict(p.key, p.price, "ok", med, mad, True))
    return out


CART_TOLERANCE_INR = Decimal("100.00")


@dataclass(frozen=True)
class CartCheckSample:
    url: str
    displayed_price: Decimal
    checkout_price: Decimal


def is_cart_agreed(displayed_price: Decimal, checkout_price: Decimal, tolerance: Decimal = CART_TOLERANCE_INR) -> bool:
    """True when displayed PDP price and real cart checkout price agree within Rs 100."""
    if displayed_price <= 0 or checkout_price <= 0:
        return False
    return abs(displayed_price - checkout_price) <= tolerance


def evaluate_cart_agreement(samples: list[CartCheckSample], tolerance: Decimal = CART_TOLERANCE_INR) -> dict[str, Decimal | int | float]:
    """Compute cart agreement rate across checkout samples (gate: >= 0.90 within Rs 100)."""
    if not samples:
        return {"total": 0, "agreed": 0, "agreement_rate": 0.0, "max_abs_diff_inr": Decimal("0.00")}
    agreed = sum(1 for s in samples if is_cart_agreed(s.displayed_price, s.checkout_price, tolerance))
    max_diff = max(abs(s.displayed_price - s.checkout_price) for s in samples)
    return {
        "total": len(samples),
        "agreed": agreed,
        "agreement_rate": round(agreed / len(samples), 4),
        "max_abs_diff_inr": max_diff.quantize(Decimal("0.01")),
    }
