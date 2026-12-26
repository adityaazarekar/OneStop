"""robots.txt policy (RFC 9309) for every store page we fetch.

- 2xx: parse and obey the rules for our user agent (falls back to `*`).
- 4xx (incl. 401/403 from WAFs): robots.txt is "unavailable", so all paths are allowed (RFC 9309 2.3.1.3).
- 5xx / network error: "unreachable", so assume complete disallow, but only for ERROR_TTL_S, then retry.
Results are cached per origin for ROBOTS_TTL_S (RFC 9309 asks for at most 24 h).
Checked for the 8 main Indian stores on 2026-12-12: their product-page paths are allowed for `*`.
"""
from __future__ import annotations

import asyncio
import time
import urllib.robotparser
from collections.abc import Awaitable, Callable
from urllib.parse import urlparse

ROBOTS_TTL_S = 24 * 60 * 60
ERROR_TTL_S = 120
USER_AGENT = "*"

RobotsFetcher = Callable[[str], Awaitable[tuple[int, str]]]


class RobotsDisallowedError(Exception):
    def __init__(self, url: str) -> None:
        self.url = url
        super().__init__(f"robots.txt disallows {url}")


async def _default_fetcher(robots_url: str) -> tuple[int, str]:
    import httpx

    from app.fetch.guards import guard_request_async

    async with httpx.AsyncClient(timeout=5.0, follow_redirects=True, event_hooks={"request": [guard_request_async]}, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    }) as client:
        r = await client.get(robots_url)
        return r.status_code, r.text


class SitePausedError(RobotsDisallowedError):
    """The site refused us lately, had enough visits this hour, or cannot be reached. Do not ask it now; later is fine."""


class RobotsPolicy:
    def __init__(self, fetcher: RobotsFetcher | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self._fetch = fetcher or _default_fetcher
        self._clock = clock
        # origin -> (expires_at, parser | True (allow all) | False (disallow all))
        self._cache: dict[str, tuple[float, urllib.robotparser.RobotFileParser | bool]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def _rules(self, origin: str):
        hit = self._cache.get(origin)
        if hit and hit[0] > self._clock():
            return hit[1]
        async with self._locks.setdefault(origin, asyncio.Lock()):
            hit = self._cache.get(origin)
            if hit and hit[0] > self._clock():
                return hit[1]
            try:
                status, body = await self._fetch(f"{origin}/robots.txt")
            except Exception:
                status, body = 0, ""
            if 200 <= status < 300:
                parser = urllib.robotparser.RobotFileParser()
                parser.parse(body.splitlines())
                rules, ttl = parser, ROBOTS_TTL_S
            elif 400 <= status < 500:
                rules, ttl = True, ROBOTS_TTL_S
            else:
                rules, ttl = False, ERROR_TTL_S
            self._cache[origin] = (self._clock() + ttl, rules)
            return rules

    async def allowed(self, url: str) -> bool:
        p = urlparse(url)
        if p.scheme not in ("http", "https") or not p.netloc:
            return False
        rules = await self._rules(f"{p.scheme}://{p.netloc}")
        if isinstance(rules, bool):
            return rules
        return rules.can_fetch(USER_AGENT, url)

    def unreachable(self, url: str) -> bool:
        """True when robots.txt could not be read just now, which is a fault on the way and not a rule of the site."""
        p = urlparse(url)
        return self._cache.get(f"{p.scheme}://{p.netloc}", (0.0, True))[1] is False


_policy = RobotsPolicy()


async def ensure_allowed(url: str) -> None:
    """The gate before every store request. Raises SitePausedError while the site is left alone, and
    RobotsDisallowedError when robots.txt forbids `url` (skipped when that setting is off)."""
    from app.config import settings
    from app.services.rate_guard import may_visit

    if not await may_visit(url):
        raise SitePausedError(url)

    if settings.respect_robots_txt and not await _policy.allowed(url):
        if _policy.unreachable(url):
            raise SitePausedError(url)
        raise RobotsDisallowedError(url)
