"""In-house fetch engine: a short cache, then the cheapest tier that returns a real page, stepping up only
when a tier is blocked or returns an empty shell.

Tiers: 1 a fast browser-like request (Chrome TLS fingerprint), 2 a cookie-keeping session pinned to the
store with a warm-up visit, 3 the pooled stealth browser, 4 the paid service (off unless ALTERLAB_ENABLED
and the store's routing allow it, and only after a free tier was blocked). Each store remembers the
tier that last worked, so later pages start there. robots.txt and the private-network guard apply to all."""
from __future__ import annotations

import json
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import IntEnum
from urllib.parse import urlparse

from app.config import settings
from app.fetch.browser_pool import BrowserPool
from app.fetch.blood import BloodBrowserError
from app.fetch.domain_memory import DomainMemory
from app.fetch.guards import ServerFetchRefused, check_server_fetch, follow_checked_async, server_fetch_refusal
from app.fetch.proxies import ProxyPoolManager, _label
from app.fetch.robots import ensure_allowed
from app.fetch.stores import url_hash
from app.fetch.validator import BLOCKED, Outcome, validate
from app.services.rate_guard import (
    _get_redis,
    breaker_ttl_seconds,
    extract_domain,
    is_circuit_open,
    parse_retry_after,
    trip_circuit_breaker,
)

logger = logging.getLogger(__name__)

HEADERS = {"Accept-Language": "en-IN,en;q=0.9"}
SESSION_MAX_AGE_S = 1800


class Tier(IntEnum):
    HTTP = 1
    SESSION = 2
    BROWSER = 3
    PAID = 4


@dataclass
class Page:
    url: str
    tier: Tier | None
    outcome: Outcome
    status: int = 0
    final_url: str = ""
    body: str = ""
    error: str | None = None
    ms: float = 0.0
    retry_after: float | None = None
    from_cache: bool = False
    fetched_at: float = field(default_factory=time.time)

    @property
    def ok(self) -> bool:
        return self.outcome is Outcome.SUCCESS

    @property
    def failure(self) -> str:
        """Why no usable page came back, in the labels callers already use."""
        if self.error and self.error.startswith(("refused", "circuit_open")):
            return self.error
        if self.outcome is Outcome.CHALLENGE_REQUIRED:
            return "blocked:challenge"
        if self.outcome in (Outcome.SOFT_BAN, Outcome.RATE_LIMITED):
            return f"blocked:{self.status}"
        if self.outcome is Outcome.NETWORK_ERROR:
            return f"error:{self.error or self.status}"
        return "extraction_failed"


want_fresh: ContextVar[bool] = ContextVar("want_fresh", default=False)  # "Check again": open the pages anew

# (url, proxy or None, kind) -> (status, final_url, body, Retry-After header)
TierFetcher = Callable[[str, str | None, str], Awaitable[tuple[int, str, str, str | None]]]


def paid_allowed(url: str) -> bool:
    from app.fetch.routing import resolve_domain_policy

    return settings.alterlab_enabled and resolve_domain_policy(url).alterlab_enabled


class FetchOrchestrator:
    def __init__(self, *, memory: DomainMemory | None = None, proxies: ProxyPoolManager | None = None,
                 browser: BrowserPool | None = None, fetchers: dict[Tier, TierFetcher] | None = None,
                 cache_ttl_s: int | None = None, http_timeout: float = 12.0, max_sessions: int = 64) -> None:
        self.memory = memory or DomainMemory(_get_redis)
        self.proxies = proxies or ProxyPoolManager.from_settings()
        self.browser = browser or BrowserPool(size=settings.browser_pool_size)
        self.blood = BrowserPool(size=settings.browser_pool_size, blood=True)
        self._cache_ttl = settings.fetch_cache_ttl_s if cache_ttl_s is None else cache_ttl_s
        self._timeout = http_timeout
        self._max_sessions = max_sessions
        self._sessions: OrderedDict[tuple[str, str | None], tuple[object, str, float]] = OrderedDict()
        self._fetchers: dict[Tier, TierFetcher] = {
            Tier.HTTP: self._http, Tier.SESSION: self._session, Tier.BROWSER: self._browser, Tier.PAID: self._paid,
            **(fetchers or {}),
        }

    async def fetch(self, url: str, *, after: Tier | None = None, use_browser: bool = True,
                    kind: str = "html") -> Page:
        """The first usable page. `after` asks for a stronger tier than one whose page could not be parsed.
        Raises RobotsDisallowedError when robots.txt forbids the address."""
        if reason := server_fetch_refusal(url):
            return Page(url, None, Outcome.NETWORK_ERROR, error=f"refused:{reason}")
        if after is None and (hit := await self._cached(url, kind)) is not None:
            return hit  # no request is made, so it does not count as a visit
        await ensure_allowed(url)
        domain = extract_domain(url)
        is_open, why = await is_circuit_open(domain)
        if is_open:
            return Page(url, None, Outcome.RATE_LIMITED, error=f"circuit_open:{why}")
        if after is not None:
            await self.memory.record(domain, after.name.lower(), "extract_failed")
            # a page read but not parsed needs JavaScript run, which only the browser does
            start = Tier.BROWSER if after < Tier.BROWSER else Tier.PAID
        else:
            start = Tier(min(await self.memory.remembered_tier(domain) or Tier.HTTP, Tier.BROWSER))
            if start is Tier.BROWSER and (not use_browser or kind == "json"):
                start = Tier.SESSION

        last: Page | None = None
        for tier in Tier:
            if tier < start or (tier is Tier.BROWSER and (not use_browser or kind == "json")):
                continue
            if tier is not Tier.PAID and last is not None and last.outcome in BLOCKED:
                continue  # refused once: coming back as another browser is how a connection gets banned
            if tier is Tier.SESSION and last is not None and last.outcome is Outcome.PARSE_EMPTY:
                continue  # an empty shell stays empty without a browser
            # paid only for a page a free tier could not get past, never for one that was read but not parsed
            if tier is Tier.PAID and (last is None or last.outcome not in BLOCKED or not paid_allowed(url)):
                continue
            name = tier.name.lower()
            candidates = [None] if tier is Tier.PAID else \
                self.proxies.candidates(domain, name, sticky_key=domain if tier is Tier.SESSION else None)[:2]
            if last is not None and candidates:
                await self.memory.record(domain, last.tier.name.lower(), "escalated")
            for proxy in candidates:
                page = await self._attempt(tier, url, domain, proxy, kind)
                last = page
                if page.ok or page.outcome in BLOCKED or page.outcome in (Outcome.RATE_LIMITED, Outcome.PARSE_EMPTY) \
                        or (page.error or "").startswith("refused"):
                    break
                if tier is Tier.SESSION:
                    await self._drop_session(url, proxy)  # a blocked session starts fresh next time
            if last is None or last.tier is not tier:
                continue
            if last.ok or (last.error or "").startswith("refused"):
                return last
            if last.outcome is Outcome.RATE_LIMITED:
                await trip_circuit_breaker(domain, "HTTP 429", ttl_seconds=breaker_ttl_seconds(429, last.retry_after))
                return last
        if last is not None and last.outcome in BLOCKED and kind == "html":
            # every tier we may use was blocked: leave the store alone instead of hammering it
            await trip_circuit_breaker(
                domain, f"{last.tier.name.lower()} {last.outcome.value}",
                ttl_seconds=breaker_ttl_seconds(last.status if last.status in (429, 503) else None, None),
            )
        if (last and last.tier is Tier.BROWSER and kind == "html" and use_browser
                and last.outcome in (Outcome.NETWORK_ERROR, Outcome.PARSE_EMPTY)
                and last.status not in (404, 410, 503)):
            await ensure_allowed(url)
            if not (await is_circuit_open(domain))[0]:
                logger.info("Blood Browser fallback for %s after %s", domain, last.outcome.value)
                last = await self._attempt(Tier.BROWSER, url, domain, proxy, kind, blood=True)
                if last.outcome in BLOCKED or last.outcome is Outcome.RATE_LIMITED:
                    await trip_circuit_breaker(domain, "Blood Browser " + last.outcome.value,
                                               ttl_seconds=breaker_ttl_seconds(last.status, last.retry_after))
        return last or Page(url, None, Outcome.NETWORK_ERROR, error="no_tier_available")

    async def _attempt(self, tier: Tier, url: str, domain: str, proxy: str | None, kind: str, *, blood: bool = False) -> Page:
        status, final, body, retry_after, err = 0, url, "", None, None
        t0 = time.perf_counter()
        try:
            async with self.memory.slot(domain):
                if blood:
                    status, final, body = await self.blood.fetch(url, proxy)
                else:
                    status, final, body, retry_after = await self._fetchers[tier](url, proxy, kind)
        except BloodBrowserError:
            logger.exception("Blood Browser failed for %s", domain)
            raise
        except ServerFetchRefused as exc:
            err = f"refused:{exc}"
        except Exception as exc:  # network layer: classify, never raise
            err = type(exc).__name__
        ms = (time.perf_counter() - t0) * 1000
        outcome = validate(status, body, final, kind=kind, error=err)
        name = tier.name.lower()
        await self.memory.record(domain, name, outcome.value, ms, len(body))
        if tier is not Tier.PAID:
            self.proxies.report(proxy, domain, name, outcome, ms)
        logger.info(json.dumps({"event": "fetch", "domain": domain, "tier": name, "proxy": _label(proxy),
                                "outcome": outcome.value, "status": status, "ms": round(ms), "bytes": len(body)}))
        return Page(url, tier, outcome, status=status, final_url=final or url, body=body or "", error=err, ms=ms,
                    retry_after=parse_retry_after(retry_after))

    async def confirm(self, page: Page) -> None:
        """The caller read real data from this page: remember its tier for the store and cache the page."""
        if page.tier is None or page.from_cache:
            return
        await self.memory.remember_tier(extract_domain(page.url), min(page.tier, Tier.BROWSER))
        await self.keep(page)

    async def keep(self, page: Page) -> None:
        """Cache a page that was read, so the next step (offers, missing details) does not visit the store again."""
        if self._cache_ttl > 0 and (r := await self.memory.redis()) is not None:
            with suppress(Exception):
                await r.set(f"fetchcache:{url_hash(page.url)}", json.dumps({
                    "tier": int(page.tier), "status": page.status, "final_url": page.final_url,
                    "body": page.body, "fetched_at": page.fetched_at}), ex=self._cache_ttl)

    async def note_parser_drift(self, page: Page) -> None:
        """A real page that no parser could read: the store's layout probably changed."""
        domain = extract_domain(page.url)
        if page.tier is not None:
            await self.memory.record(domain, page.tier.name.lower(), "parser_drift")
        logger.warning(json.dumps({"event": "parser_drift", "domain": domain, "url": page.url,
                                   "tier": page.tier.name.lower() if page.tier else None}))

    async def cached_html(self, url: str) -> str | None:
        page = await self._cached(url, "html")
        return page.body if page else None

    async def _cached(self, url: str, kind: str) -> Page | None:
        if want_fresh.get() or self._cache_ttl <= 0 or kind != "html" or (r := await self.memory.redis()) is None:
            return None
        try:
            raw = await r.get(f"fetchcache:{url_hash(url)}")
            d = json.loads(raw) if raw else None
        except Exception:
            return None
        if not d:
            return None
        return Page(url, Tier(d["tier"]), Outcome.SUCCESS, status=d["status"], final_url=d["final_url"],
                    body=d["body"], from_cache=True, fetched_at=d["fetched_at"])

    # ── tiers ──
    async def _http(self, url: str, proxy: str | None, kind: str) -> tuple[int, str, str, str | None]:
        from curl_cffi.requests import AsyncSession

        check_server_fetch(url)
        async with AsyncSession(impersonate="chrome", proxy=proxy, headers=HEADERS) as s:
            r, final = await follow_checked_async(
                lambda u: s.get(u, timeout=self._timeout, allow_redirects=False), url)
        return r.status_code, final, r.text or "", r.headers.get("retry-after")

    async def _session(self, url: str, proxy: str | None, kind: str) -> tuple[int, str, str, str | None]:
        from curl_cffi.requests import AsyncSession

        check_server_fetch(url)
        p = urlparse(url)
        key, home = (p.netloc, proxy), f"{p.scheme}://{p.netloc}/"
        entry = self._sessions.get(key)
        if entry is None or time.time() - entry[2] > SESSION_MAX_AGE_S:
            await self._drop_session(url, proxy)
            s = AsyncSession(impersonate="chrome", proxy=proxy, headers=HEADERS)
            with suppress(Exception):  # warm-up visit picks up the store's cookies; a failure here is not fatal
                await ensure_allowed(home)
                await follow_checked_async(lambda u: s.get(u, timeout=self._timeout, allow_redirects=False), home)
            entry = self._sessions[key] = (s, home, time.time())
            while len(self._sessions) > self._max_sessions:
                _, (old, _, _) = self._sessions.popitem(last=False)
                with suppress(Exception):
                    await old.close()
        self._sessions.move_to_end(key)
        s = entry[0]
        r, final = await follow_checked_async(
            lambda u: s.get(u, timeout=self._timeout, allow_redirects=False, headers={"Referer": home}), url)
        return r.status_code, final, r.text or "", r.headers.get("retry-after")

    async def _drop_session(self, url: str, proxy: str | None) -> None:
        entry = self._sessions.pop((urlparse(url).netloc, proxy), None)
        if entry is not None:
            with suppress(Exception):
                await entry[0].close()

    async def _browser(self, url: str, proxy: str | None, kind: str) -> tuple[int, str, str, str | None]:
        status, final, html = await self.browser.fetch(url, proxy)
        return status, final, html, None

    async def _paid(self, url: str, proxy: str | None, kind: str) -> tuple[int, str, str, str | None]:
        """One AlterLab request. Daily caps, cache and usage logging live in RoutedFetchFunnel."""
        from app.db.session import async_session_factory
        from app.fetch.alterlab import AlterLabProvider
        from app.fetch.routing import RoutedFetchFunnel
        from app.fetch.stores import DbUsageStore
        from app.scrapers.base_scraper import is_block_page

        async with async_session_factory() as db:  # database down: no usage record, so no paid call
            usage = DbUsageStore(db)
            outcome = await RoutedFetchFunnel({"alterlab": AlterLabProvider(usage, block_detector=is_block_page)},
                                              usage).fetch(url)
        res = outcome.result
        if res is None or not res.ok:
            return (res.status_code if res else 0), url, "", None
        return 200, url, res.html or "", None

    async def stats(self) -> dict:
        return {"domains": await self.memory.snapshot(), "proxies": self.proxies.snapshot(),
                "browser": self.browser.snapshot(), "open_sessions": len(self._sessions)}

    async def close(self) -> None:
        for s, _, _ in list(self._sessions.values()):
            with suppress(Exception):
                await s.close()
        self._sessions.clear()
        await self.browser.close()
        await self.blood.close()


_ORCH: FetchOrchestrator | None = None


def get_orchestrator() -> FetchOrchestrator:
    global _ORCH
    if _ORCH is None:
        _ORCH = FetchOrchestrator()
    return _ORCH


async def close_orchestrator() -> None:
    global _ORCH
    if _ORCH is not None:
        await _ORCH.close()
        _ORCH = None
