"""Step 6 Serper Shopping as Cross-Source (`backend/app/discovery/serp_source.py`).

Parses `{price, source, link, title}` from Serper Shopping responses into `SourceFamily.SERP` observations
for both discovery and Step 3 multi-source consensus:
- Handles 2026 Serper `/shopping` responses where `link` is `None` or a `google.com/search?ibp=oshop...` hub URL
  by mapping merchant `source` strings to canonical store keys.
- Filters out refurbished/pre-owned merchants (`Cashify`, `Budli`, `2GUD`, `Sahivalue`) when target condition is `new`.
- Verifies exact-variant identity via `decide(target_spec, serp_cand_spec)` == `Bucket.EXACT` before emitting a
  consensus observation, so a wrong-storage or wrong-color SERP card never enters price consensus.
- Preserves exact `captured_at` timestamp from `SerpCache` so result age is tracked and enforced.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from app.fetch.guards import registrable_host
from app.matching.comparator import decide
from app.matching.contracts import Bucket, VariantSpec
from app.matching.spec_builder import build_variant_spec
from app.pricing.context import PriceContext, PriceObservation, SourceFamily
from app.schemas.extraction import ClientPayload

_PRICE_NUM_RE = re.compile(r"[^\d.]")
_REFURB_MERCHANTS = ("cashify", "budli", "sahivalue", "2gud", "xtracover", "yaantra", "fonezone")

_MERCHANT_NAME_TO_STORE: dict[str, str] = {
    "amazon.in": "amazon_in",
    "amazon": "amazon_in",
    "flipkart": "flipkart",
    "flipkart.com": "flipkart",
    "croma": "croma",
    "croma.com": "croma",
    "reliance digital": "reliance_digital",
    "reliancedigital.in": "reliance_digital",
    "vijay sales": "vijaysales",
    "vijaysales.com": "vijaysales",
    "tata cliq": "tatacliq",
    "tatacliq.com": "tatacliq",
    "myntra": "myntra",
    "myntra.com": "myntra",
    "nykaa": "nykaa",
    "jiomart": "jiomart",
    "meesho": "meesho",
}


def normalize_serp_store(source_name: str | None, link: str | None) -> str | None:
    src = " ".join((source_name or "").strip().casefold().split())
    for k, canonical in _MERCHANT_NAME_TO_STORE.items():
        if src == k or src.startswith(k + " ") or src.startswith(k + " -"):
            return canonical
    if link and "google." not in link.lower():
        host = registrable_host(link)
        if host in _MERCHANT_NAME_TO_STORE:
            return _MERCHANT_NAME_TO_STORE[host]
        return host or None
    return src.replace(" ", "_") if src else None


def parse_serp_price_inr(raw_price: str | float | int | None) -> Decimal | None:
    if raw_price is None:
        return None
    s = str(raw_price).strip()
    # Reject foreign-currency SERP cards (e.g. AED / USD / SAR from cross-border aggregators)
    if any(sym in s for sym in ("$", "AED", "SAR", "USD", "EUR", "£")):
        return None
    cleaned = _PRICE_NUM_RE.sub("", s.replace(",", ""))
    if not cleaned:
        return None
    try:
        d = Decimal(cleaned).quantize(Decimal("0.01"))
        return d if d > 0 else None
    except InvalidOperation:
        return None


def extract_serp_observations(
    shopping_items: list[dict[str, Any]],
    target_spec: VariantSpec,
    *,
    captured_at: datetime | None = None,
    target_context: PriceContext | None = None,
) -> dict[str, list[PriceObservation]]:
    """Return `{store_key: [PriceObservation(family=SERP), ...]}` for SERP items that deterministically
    match `target_spec` as `Bucket.EXACT`."""
    ts = captured_at or datetime.now(timezone.utc)
    ctx = target_context or PriceContext()
    by_store: dict[str, list[PriceObservation]] = {}

    for item in shopping_items:
        src_name = str(item.get("source") or "").strip()
        link = item.get("link")
        title = str(item.get("title") or "").strip()
        if not title or not src_name:
            continue
        if ctx.condition.casefold() == "new" and any(m in src_name.casefold() or m in title.casefold() for m in _REFURB_MERCHANTS):
            continue

        price = parse_serp_price_inr(item.get("price"))
        if price is None:
            continue

        store_key = normalize_serp_store(src_name, link)
        if not store_key:
            continue

        pseudo_url = link if (isinstance(link, str) and link.startswith("http") and "google." not in link) else f"https://serp.local/{store_key}"
        cand_payload = ClientPayload(
            retailer=store_key,
            url=pseudo_url,
            title=title,
            brand=target_spec.brand,
            listed_price=float(price),
            in_stock=True,
        )
        cand_spec = build_variant_spec(cand_payload)
        dec = decide(target_spec, cand_spec)
        if dec.bucket != Bucket.EXACT:
            continue

        obs_ctx = PriceContext(
            pincode=ctx.pincode,
            seller=src_name,
            condition=ctx.condition,
            selected_variant=dict(ctx.selected_variant),
            currency="INR",
        )
        by_store.setdefault(store_key, []).append(
            PriceObservation(
                value=price,
                source_url=str(link or pseudo_url),
                captured_at=ts,
                family=SourceFamily.SERP,
                method="serper_shopping_exact",
                context=obs_ctx,
                verified=True,
            )
        )
    return by_store
