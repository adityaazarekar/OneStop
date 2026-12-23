"""Fetch resilience: robots.txt, Retry-After, 429 handling, challenge-page detection. Offline."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import AsyncMock, patch

import pytest

from app.fetch.guards import looks_like_challenge_page
from app.fetch.robots import RobotsPolicy
from app.scrapers.base_scraper import BaseScraper, ScraperBlockedError, is_block_page
from app.services.rate_guard import breaker_ttl_seconds, parse_retry_after

ROBOTS = "User-agent: *\nDisallow: /search\nDisallow: /checkout\nAllow: /\n"


def _policy(status: int, body: str = "", calls: list | None = None) -> RobotsPolicy:
    async def fetch(url):
        if calls is not None:
            calls.append(url)
        if status < 0:
            raise OSError("unreachable")
        return status, body
    return RobotsPolicy(fetcher=fetch)


def test_robots_rules_are_obeyed_and_cached_per_origin():
    calls: list = []
    p = _policy(200, ROBOTS, calls)
    assert asyncio.run(p.allowed("https://shop.example.in/products/x"))
    assert not asyncio.run(p.allowed("https://shop.example.in/search?q=x"))
    assert len(calls) == 1


@pytest.mark.parametrize("status, expected", [(404, True), (403, True), (500, False), (-1, False)])
def test_robots_unavailable_allows_unreachable_disallows(status, expected):
    assert asyncio.run(_policy(status).allowed("https://shop.example.in/products/x")) is expected


def test_retry_after_parsing_and_breaker_ttl():
    now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
    assert parse_retry_after("120") == 120.0
    assert parse_retry_after(format_datetime(now + timedelta(seconds=90)), now=now) == 90.0
    assert parse_retry_after("soon") is None and parse_retry_after(None) is None
    assert breaker_ttl_seconds(429, 5) == 60  # floor
    assert breaker_ttl_seconds(429, 10**6) == 24 * 3600  # cap
    assert breaker_ttl_seconds(429, None) == 3600
    assert breaker_ttl_seconds(403, None) == 2 * 3600


def test_challenge_pages_are_blocks_but_normal_cloudflare_pages_are_not():
    cf = "<html><head><title>Just a moment...</title></head><body><script>window._cf_chl_opt={}</script></body></html>"
    normal = '<html><head><script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script></head><body>' + "x" * 30000 + "</body></html>"
    assert looks_like_challenge_page(cf) and is_block_page(cf)
    assert not looks_like_challenge_page(normal)


@pytest.mark.asyncio
async def test_429_stops_immediately_and_honours_retry_after():
    class S(BaseScraper):
        retailer = "croma"

        async def extract_product(self, url):
            return await self.fetch_page(url)

        async def search_products(self, query):
            return []

    s = S()
    attempts = []

    async def rate_limited(url, impersonate="chrome", force_fresh_session=False):
        attempts.append(impersonate)
        raise ScraperBlockedError(url, 429, retry_after=120.0)

    fake_redis = AsyncMock()
    fake_redis.get = AsyncMock(return_value=None)
    trip = AsyncMock()
    pw = AsyncMock()
    with (
        patch("app.scrapers.base_scraper.get_redis", return_value=fake_redis),
        patch("app.scrapers.base_scraper.is_circuit_open", new=AsyncMock(return_value=(False, ""))),
        patch("app.scrapers.base_scraper.trip_circuit_breaker", new=trip),
        patch("app.scrapers.base_scraper._async_jitter", new=AsyncMock()),
        patch.object(s, "_fetch_curl_cffi", side_effect=rate_limited),
        patch.object(s, "_fetch_playwright", new=pw),
    ):
        with pytest.raises(ScraperBlockedError):
            await s.fetch_page("https://www.croma.com/p/1")
    assert len(attempts) == 1  # no fingerprint rotation
    pw.assert_not_called()  # no browser escalation
    assert trip.await_args.kwargs["ttl_seconds"] == 120
