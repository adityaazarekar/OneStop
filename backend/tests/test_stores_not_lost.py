"""A store must not disappear because of our own limits, an unusual page or a short network fault."""
from __future__ import annotations

import pytest

from app.fetch import robots
from app.fetch.orchestrator import FetchOrchestrator, Tier, want_fresh
from app.fetch.validator import Outcome, validate
from app.services import rate_guard

PHARMACY = "https://www.amazon.in/Cetaphil-Cleanser/dp/B0HHJ48MLQ"
FILL = "x" * 130_000


def test_amazon_pharmacy_page_is_a_real_page_and_a_decoy_is_not():
    offer = '<script type="application/ld+json">{"offers":{"@type":"Offer","asin":"%s","price":695}}</script>'
    assert validate(200, offer % "B0HHJ48MLQ" + FILL, PHARMACY) is Outcome.SUCCESS
    assert validate(200, offer % "B000000000" + FILL, PHARMACY) is Outcome.SOFT_BAN  # another product's price
    assert validate(200, FILL, PHARMACY) is Outcome.SOFT_BAN


@pytest.mark.asyncio
async def test_a_pasted_link_still_opens_after_our_own_checks_used_the_hour(monkeypatch):
    monkeypatch.setattr(rate_guard, "MAX_VISITS_PER_HOUR", 1)
    monkeypatch.setattr(rate_guard, "SHOPPER_EXTRA_VISITS", 1)
    monkeypatch.setattr(rate_guard, "MIN_GAP_SECONDS", 0.0)
    url = "https://pasted.example.com/p"
    assert [await rate_guard.may_visit(url) for _ in range(2)] == [True, False]
    token = rate_guard.asked_by_shopper.set(True)
    try:
        assert [await rate_guard.may_visit(url) for _ in range(2)] == [True, False]  # the extra visits end too
        await rate_guard.note_refusal(url, 403)
        monkeypatch.setattr(rate_guard, "MAX_VISITS_PER_HOUR", 99)
        assert not await rate_guard.may_visit(url)  # a refusal counts for everyone
    finally:
        rate_guard.asked_by_shopper.reset(token)


@pytest.mark.asyncio
async def test_a_network_fault_is_not_taken_for_a_robots_rule(monkeypatch):
    async def down(_url):
        raise OSError("no network")

    async def rules(_url):
        return 200, "User-agent: *\nDisallow: /"

    monkeypatch.setattr("app.config.settings.respect_robots_txt", True)
    monkeypatch.setattr(robots, "_policy", robots.RobotsPolicy(down))
    with pytest.raises(robots.SitePausedError):
        await robots.ensure_allowed("https://down.example.com/p")
    monkeypatch.setattr(robots, "_policy", robots.RobotsPolicy(rules))
    with pytest.raises(robots.RobotsDisallowedError) as e:
        await robots.ensure_allowed("https://closed.example.com/p")
    assert not isinstance(e.value, robots.SitePausedError)


class _Redis:
    def __init__(self):
        self.d = {}

    async def get(self, k):
        return self.d.get(k)

    async def set(self, k, v, ex=None):
        self.d[k] = v


@pytest.mark.asyncio
async def test_a_page_read_moments_ago_costs_no_visit_unless_checked_again(monkeypatch):
    visits = []

    async def http(url, proxy, kind):
        visits.append(url)
        return 200, url, "<html>" + FILL, None

    async def allowed(url):
        return None

    r = _Redis()

    async def redis():
        return r

    monkeypatch.setattr("app.fetch.orchestrator.ensure_allowed", allowed)
    orch = FetchOrchestrator(fetchers={Tier.HTTP: http}, cache_ttl_s=60)
    monkeypatch.setattr(orch.memory, "redis", redis)
    url = "https://cached.example.com/p"
    await orch.keep(await orch.fetch(url))
    assert (await orch.fetch(url)).from_cache and len(visits) == 1
    assert (await orch.cached_html(url) or "").startswith("<html>")
    token = want_fresh.set(True)
    try:
        assert not (await orch.fetch(url)).from_cache and len(visits) == 2
    finally:
        want_fresh.reset(token)


@pytest.mark.parametrize("title, brand, listing, ours", [
    ("JBL Tune 770NC Bluetooth Headphone with Adaptive Noise Cancellation (Pure Bass Sound, Over Ear, Black)", "JBL", "JBL Tune 770NC Bluetooth Headset ( Black )", True),
    ("JBL Tune 770NC Bluetooth Headphone with Adaptive Noise Cancellation (Pure Bass Sound, Over Ear, Black)", "JBL", "JBL Live 770NC Wireless Over Ear, Black", False),
    ("JBL Tune 770NC Bluetooth Headphone with Adaptive Noise Cancellation (Pure Bass Sound, Over Ear, Black)", "JBL", "JBL Tune 780NC Wireless", False),
    ("JBL Tune 770NC Bluetooth Headphone with Adaptive Noise Cancellation (Pure Bass Sound, Over Ear, Black)", "JBL", "Hard Case for JBL Tune 770NC", False),
    ("JBL Tune 770NC Bluetooth Headphone with Adaptive Noise Cancellation (Pure Bass Sound, Over Ear, Black)", "JBL", "Replacement Ear Pads for JBL Tune 770NC Headphones", False),
    ("SAMSUNG Galaxy S26 5G (12GB RAM, 256GB, Black)", "Samsung", "Samsung Galaxy S26 5G 256 GB, 12 GB RAM with AI Phone", True),
    ("SAMSUNG Galaxy S26 5G (12GB RAM, 256GB, Black)", "Samsung", "Samsung Galaxy S26 Ultra 5G 256 GB", False),
    ("Apple iPhone 17 (256GB, White)", "Apple", "Apple iPhone 17 Pro 256 GB", False),
    ("Prestige Popular Pressure Cooker 5 Litre", "Prestige", "Prestige Svachh Pressure Cooker 5 Litre", False),
])
def test_without_the_model_a_page_counts_by_maker_line_and_number(title, brand, listing, ours):
    from app.schemas.extraction import ClientPayload
    from app.services.shopping_discovery import _names_model, build_query_bundle

    p = ClientPayload(retailer="croma", url="https://www.croma.com/x/p/1", title=title, brand=brand, listed_price=5000)
    assert _names_model({"title": listing, "url": "https://shop.example.in/p/1"}, build_query_bundle(p), p) is ours
