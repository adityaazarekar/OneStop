"""Structural aggregator detection + learned allow/deny list. Offline; HTML fixtures are synthetic
pages built to mirror the structure of real price-comparison, affiliate-blog and shop pages."""
from __future__ import annotations

import asyncio
import json

import pytest

from app.discovery import domain_reputation as rep
from app.discovery.aggregator import detect_aggregator_page
from app.services import shopping_discovery as sd


def _jsonld(obj) -> str:
    return f'<script type="application/ld+json">{json.dumps(obj)}</script>'


COMPARISON_PAGE = "<html><body><h1>Apple iPhone 16 Pro 1TB price in India</h1>" + _jsonld({
    "@type": "Product", "name": "Apple iPhone 16 Pro 1TB",
    "offers": {"@type": "AggregateOffer", "offerCount": 4, "lowPrice": "182900", "highPrice": "189900",
               "offers": [
                   {"@type": "Offer", "price": "182900", "seller": {"name": "Amazon"}, "url": "https://www.amazon.in/dp/B0X"},
                   {"@type": "Offer", "price": "184900", "seller": {"name": "Flipkart"}, "url": "https://www.flipkart.com/p/itm1"},
                   {"@type": "Offer", "price": "184900", "seller": {"name": "Croma"}, "url": "https://www.croma.com/p/30001"},
               ]},
}) + """
<a href="https://pricesite.example/go/amazon?url=https%3A%2F%2Fwww.amazon.in%2Fdp%2FB0X">Go to Store</a>
<a href="https://pricesite.example/go/flipkart?url=x">Go to Store</a>
<a href="https://www.croma.com/p/30001?affid=abc">View Deal</a>
<a href="https://www.reliancedigital.in/p/49000">Buy on Reliance Digital</a>
<a href="/compare">Compare</a></body></html>"""

AFFILIATE_BLOG = """<html><body><article><h1>Best phones under 2 lakh</h1>
<p>Our review of the iPhone 16 Pro.</p>
<a class="btn" href="https://amzn.to/3abcd">Buy on Amazon</a>
<a class="btn" href="https://www.flipkart.com/apple-iphone/p/itm2?affid=blogger1">Buy on Flipkart</a>
<a class="btn" href="https://www.croma.com/apple/p/30002">Check price at Croma</a>
<a href="https://www.vijaysales.com/apple/p/1">Vijay Sales</a>
</article></body></html>"""

SHOP_PAGE = "<html><body>" + _jsonld({
    "@type": "Product", "name": "Apple iPhone 16 Pro 1TB Desert Titanium",
    "offers": {"@type": "Offer", "price": "184900", "priceCurrency": "INR", "availability": "https://schema.org/InStock"},
}) + """<h1>Apple iPhone 16 Pro 1TB</h1>
<form action="/cart/add" method="post"><button type="submit">Add to Cart</button></form>
<button>Buy Now</button><a href="https://www.instagram.com/shop">Instagram</a></body></html>"""

# Shopify themes emit AggregateOffer for variant price ranges; the store still sells it itself.
SHOPIFY_VARIANTS = "<html><body>" + _jsonld({
    "@type": "Product", "name": "Earbuds",
    "offers": {"@type": "AggregateOffer", "offerCount": 3, "lowPrice": "1999", "highPrice": "2499",
               "offers": [{"@type": "Offer", "price": "1999", "url": "https://shop.example.in/products/earbuds?variant=1"},
                          {"@type": "Offer", "price": "2499", "url": "https://shop.example.in/products/earbuds?variant=2"}]},
}) + '<button name="add" type="submit">Add to cart</button></body></html>'


def test_comparison_page_is_detected():
    v = detect_aggregator_page(COMPARISON_PAGE, "https://pricesite.example/apple-iphone-16-pro-1tb")
    assert v.is_aggregator, v
    assert any(s.startswith("multi_seller_aggregate_offer") for s in v.signals)
    assert any(s.startswith("go_to_store_buttons") for s in v.signals)


def test_affiliate_blog_is_detected():
    v = detect_aggregator_page(AFFILIATE_BLOG, "https://techblog.example/best-phones")
    assert v.is_aggregator, v


@pytest.mark.parametrize("html, url", [
    (SHOP_PAGE, "https://smallstore.example.in/products/iphone-16-pro-1tb"),
    (SHOPIFY_VARIANTS, "https://shop.example.in/products/earbuds"),
])
def test_genuine_shops_are_not_detected(html, url):
    v = detect_aggregator_page(html, url)
    assert not v.is_aggregator, v
    assert "first_party_cart" in v.signals


def test_learned_list_auto_denies_after_repeated_detections_and_human_allow_wins():
    store = rep.InMemoryDomainReputationStore()
    rep.set_store(store)
    try:
        v = detect_aggregator_page(COMPARISON_PAGE, "https://pricesite.example/x")
        url = "https://pricesite.example/apple-iphone-16-pro-1tb"
        asyncio.run(rep.record_aggregator_detection(url, v))
        assert rep.learned_status(url) == "pending"
        assert sd._is_candidate_shopping_url(url, "amazon.in")  # one sighting: page-level rejection only
        for _ in range(rep.AUTO_DENY_AFTER - 1):
            asyncio.run(rep.record_aggregator_detection(url, v))
        assert rep.learned_status(url) == "deny"
        assert not sd._is_candidate_shopping_url(url, "amazon.in")  # now skipped before any fetch

        asyncio.run(store.set_status("pricesite.example", "allow", note="false positive"))
        asyncio.run(rep.refresh_snapshot(force=True))
        assert rep.learned_status(url) == "allow"
        asyncio.run(rep.record_aggregator_detection(url, v))
        assert rep.learned_status(url) == "allow"  # detector never overrides a human decision
    finally:
        rep.set_store(None)


def test_unknown_status_rejected():
    with pytest.raises(ValueError):
        asyncio.run(rep.InMemoryDomainReputationStore().set_status("x.in", "maybe"))
