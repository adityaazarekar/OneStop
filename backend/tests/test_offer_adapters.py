"""Tests for Workstream 6: per-store offer adapters, status model, caching & canary."""
from __future__ import annotations

import pytest

from app.discovery.offer_adapters import (
    clear_offer_adapter_cache,
    fetch_offers_for_store,
)
from app.discovery.offer_canary import run_offer_canary


@pytest.mark.asyncio
async def test_vijaysales_adapter_reads_hub_and_splits_teasers():
    clear_offer_adapter_cache()

    async def fake_fetch(url: str) -> tuple[int, str]:
        if "bank-offers" in url:
            html = (
                "<html><body>"
                "<p>Get Upto Rs 15,000 Instant Discount on ICICI Bank Credit Cards EMI</p>"
                "<h3>HDFC Bank Credit / Debit Card – EMI Transactions 6 Month's & Above Tenure</h3>"
                "<li>₹ 3,500 Instant Discount on HDFC Bank EMI Transactions Made on ₹ 1,00,000 to ₹ 1,49,999.</li>"
                "</body></html>" + (" " * 450)
            )
            return 200, html
        return 200, '<html><body>&#34;bankLogoText&#34;:&#34;HDFC Bank Credit Card&#34;' + (" " * 450) + "</body></html>"

    res = await fetch_offers_for_store(
        "vijaysales",
        "https://www.vijaysales.com/p/P245195/245195/apple-iphone-17-pro-256gb-cosmic-orange",
        fetcher=fake_fetch,
    )
    assert res.status == "OFFERS_PARTIAL"
    assert len(res.offers) == 1
    assert len(res.unverified_offers) == 1
    assert any("HDFC Bank Credit Card" in n for n in res.pdp_notes)


@pytest.mark.asyncio
async def test_jiomart_adapter_extracts_seller_without_faking_offers():
    clear_offer_adapter_cache()

    async def fake_fetch(_url: str) -> tuple[int, str]:
        return 200, '{"seller-name":"Reliance Retail Ltd.","seller-type":"1p","promotion_offers":{},"coupons":{}}' + (" " * 450)

    res = await fetch_offers_for_store(
        "jiomart",
        "https://www.jiomart.com/product/apple-iphone-17-pro-256-gb-cosmic-orange",
        fetcher=fake_fetch,
    )
    assert res.status == "NO_OFFERS_FOUND"
    assert res.seller_name == "Reliance Retail Ltd."
    assert res.offers == []


@pytest.mark.asyncio
async def test_blocked_store_never_reports_no_offers():
    clear_offer_adapter_cache()

    async def fake_403(_url: str) -> tuple[int, str]:
        return 403, "Access denied"

    res = await fetch_offers_for_store(
        "flipkart",
        "https://www.flipkart.com/apple-iphone-17-pro",
        fetcher=fake_403,
    )
    assert res.status == "OFFERS_BLOCKED"
    assert res.error_reason and "403" in res.error_reason


@pytest.mark.asyncio
async def test_canary_alerts_on_offer_drop_and_block():
    async def fake_fetch(url: str) -> tuple[int, str]:
        if "vijaysales" in url:
            return 200, "<html><body>No bank offers today</body></html>" + (" " * 450)
        return 403, "blocked"

    results = await run_offer_canary(
        references=(
            {"store": "vijaysales", "url": "https://www.vijaysales.com/p/1", "min_expected_offers": 2},
            {"store": "amazon_in", "url": "https://www.amazon.in/dp/X", "min_expected_offers": 0},
        ),
        fetcher=fake_fetch,
    )
    assert results[0].alert and "OFFER_DROP" in results[0].alert
    assert results[1].alert and "BLOCKED" in results[1].alert
