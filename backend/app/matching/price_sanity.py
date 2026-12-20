"""Workstream 5: Matching Cleanup, Price Sanity & Comparability Guardrails.

Rules:
- Only show "vs exact" savings delta when a listing is genuinely comparable:
  same model, same storage/RAM capacity, and same condition (e.g. differing only
  in colour). Different model, storage, condition, or unconfirmed specs -> `is_comparable=False`
  and `price_delta_vs_exact=None`.
- Price sanity vs median of verified exact listings: >25% below median and not
  clearly refurbished/open-box/pre-loved -> `unusually_low_price=True` with warning,
  demoted below clean close matches.
- Long-tail unverified shops (search-snippet prices or unconfirmed storage & colour)
  are marked `is_long_tail=True` so the UI can collapse them cleanly under
  "Other stores we couldn't verify (N)".
"""
from __future__ import annotations

import re
from decimal import Decimal
from statistics import median
from typing import Any

from app.schemas.extraction import StoreRankingChoice

_NON_COMPARABLE_RE = re.compile(
    r"(?:different\s+model|standard\s+model|\bstorage\s+instead\s+of|\bram\s+instead\s+of|"
    r"pre-?loved|refurbished|open\s*box|used\s+instead|condition\s+not\s+confirmed|"
    r"storage\s+and\s+colou?r\s+not\s+confirmed|storage\s+not\s+confirmed|"
    r"ram\s+not\s+confirmed|size\s+.*\s+instead\s+of|size\s+not\s+confirmed|"
    r"price\s+from\s+search\s+snippet|check\s+live\s+price)",
    flags=re.I,
)

_USED_COND_RE = re.compile(r"\b(?:refurbished|pre-?loved|open\s*box|second\s*hand|renewed|unboxed)\b", flags=re.I)

_LONG_TAIL_BADGE_RE = re.compile(
    r"(?:price\s+from\s+search\s+snippet|check\s+live\s+price|storage\s+and\s+colou?r\s+not\s+confirmed|"
    r"variant\s+not\s+confirmed)",
    flags=re.I,
)

UNUSUALLY_LOW_WARNING = "Price looks unusually low — may be a different item or unreliable seller"


def is_listing_comparable(
    badges: list[str] | None,
    *,
    title_spec_conflict: bool = False,
    is_grey_import: bool = False,
    price_unconfirmed: bool = False,
) -> bool:
    """True only when same model, capacity, and condition (e.g. differs only in colour)."""
    if title_spec_conflict or is_grey_import or price_unconfirmed:
        return False
    for b in badges or []:
        if _NON_COMPARABLE_RE.search(b or ""):
            return False
    return True


def check_price_sanity(
    listed_price: float | Decimal | None,
    verified_exact_prices: list[float | Decimal],
    *,
    badges: list[str] | None = None,
    title: str = "",
) -> tuple[bool, str | None]:
    """Flag listings >25% below verified exact median when not clearly refurbished/open-box."""
    if not listed_price or float(listed_price) <= 0:
        return False, None
    clean_exacts = [float(p) for p in verified_exact_prices if p and float(p) > 0]
    if not clean_exacts:
        return False, None
    med = Decimal(str(median(clean_exacts)))
    price_dec = Decimal(str(listed_price))
    if price_dec >= med * Decimal("0.75"):
        return False, None

    haystack = f"{title or ''} {' '.join(badges or [])}"
    if _USED_COND_RE.search(haystack):
        return False, None
    return True, UNUSUALLY_LOW_WARNING


def is_long_tail_unverified(
    store_bucket: str,
    price_unconfirmed: bool,
    badges: list[str] | None,
) -> bool:
    if store_bucket == "exact_match":
        return False
    if price_unconfirmed:
        return True
    joined = " ".join(badges or [])
    return bool(_LONG_TAIL_BADGE_RE.search(joined))


def apply_sanity_and_comparability(stores: list[StoreRankingChoice]) -> list[StoreRankingChoice]:
    """Annotate every `StoreRankingChoice` with comparability, price sanity & long-tail flags."""
    if not stores:
        return stores

    exact_prices = [
        float(s.listed_price)
        for s in stores
        if s.store_bucket == "exact_match" and s.in_stock and s.listed_price > 0 and not s.price_unconfirmed
    ]
    baseline_exact = min(exact_prices) if exact_prices else None

    out: list[StoreRankingChoice] = []
    for s in stores:
        if s.store_bucket == "exact_match":
            out.append(
                s.model_copy(
                    update={
                        "is_comparable": True,
                        "unusually_low_price": False,
                        "price_sanity_warning": None,
                        "is_long_tail": False,
                    }
                )
            )
            continue

        comparable = is_listing_comparable(
            s.variant_diff_badges,
            title_spec_conflict=s.title_spec_conflict,
            is_grey_import=s.is_grey_import,
            price_unconfirmed=s.price_unconfirmed,
        )
        unusually_low, warning = check_price_sanity(
            s.listed_price,
            exact_prices,
            badges=s.variant_diff_badges,
            title=s.title,
        )
        long_tail = is_long_tail_unverified(s.store_bucket, s.price_unconfirmed, s.variant_diff_badges)

        # Never display misleading savings vs a non-comparable or suspiciously cheap listing
        delta: float | None = None
        if comparable and not unusually_low and baseline_exact and s.listed_price > 0 and not s.price_unconfirmed:
            delta = round(float(s.listed_price) - baseline_exact, 2)

        out.append(
            s.model_copy(
                update={
                    "is_comparable": comparable,
                    "unusually_low_price": unusually_low,
                    "price_sanity_warning": warning,
                    "is_long_tail": long_tail,
                    "price_delta_vs_exact": delta,
                }
            )
        )

    # Keep exact matches first (preserving their order); sort non-exact: comparable -> non-suspicious -> non-long-tail -> stock -> price
    exacts = [s for s in out if s.store_bucket == "exact_match"]
    others = [s for s in out if s.store_bucket != "exact_match"]
    others.sort(
        key=lambda s: (
            not s.in_stock,
            s.unusually_low_price,
            s.is_long_tail,
            not s.is_comparable,
            len(s.variant_diff_badges),
            s.listed_price if s.listed_price > 0 else 10**9,
        )
    )
    return exacts + others
