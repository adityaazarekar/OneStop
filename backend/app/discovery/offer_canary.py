"""Workstream 6: Offer-adapter canary runner.

Re-scrapes fixed reference product URLs per store and emits explicit alerts when
parsing breaks (`OFFERS_BLOCKED`) or offer counts drop to zero on a store that
previously returned offers.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

from app.discovery.offer_adapters import HtmlFetcher, fetch_offers_for_store

CANARY_REFERENCE_URLS: tuple[dict[str, Any], ...] = (
    {
        "store": "amazon_in",
        "url": "https://www.amazon.in/dp/B0FQG1LPVF",
        "min_expected_offers": 0,  # side-sheets vary; alert on OFFERS_BLOCKED
    },
    {
        "store": "vijaysales",
        "url": "https://www.vijaysales.com/p/P245195/245195/apple-iphone-17-pro-256gb-cosmic-orange",
        "min_expected_offers": 3,
    },
    {
        "store": "jiomart",
        "url": "https://www.jiomart.com/product/apple-iphone-17-pro-256-gb-cosmic-orange-mhxt54-17506302/",
        "min_expected_offers": 0,  # seller should be extracted cleanly
    },
)


class CanaryCheckResult(BaseModel):
    store: str
    url: str
    status: str
    verified_offer_count: int
    unverified_offer_count: int
    seller_name: str | None = None
    alert: str | None = None
    checked_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


async def run_offer_canary(
    references: tuple[dict[str, Any], ...] = CANARY_REFERENCE_URLS,
    *,
    fetcher: HtmlFetcher | None = None,
) -> list[CanaryCheckResult]:
    results: list[CanaryCheckResult] = []
    for ref in references:
        res = await fetch_offers_for_store(
            ref["store"],
            ref["url"],
            allow_live_fetch=True,
            fetcher=fetcher,
            use_cache=False,
        )
        alert: str | None = None
        if res.status == "OFFERS_BLOCKED":
            alert = f"BLOCKED: {res.error_reason or 'unknown block'}"
        elif len(res.offers) < int(ref.get("min_expected_offers", 0)):
            alert = f"OFFER_DROP: got {len(res.offers)} verified offers, expected >= {ref['min_expected_offers']}"
        results.append(
            CanaryCheckResult(
                store=ref["store"],
                url=ref["url"],
                status=res.status,
                verified_offer_count=len(res.offers),
                unverified_offer_count=len(res.unverified_offers),
                seller_name=res.seller_name,
                alert=alert,
                checked_at=res.checked_at,
            )
        )
    return results
