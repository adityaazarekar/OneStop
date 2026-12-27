"""
Base scraper infrastructure: curl_cffi + Redis cache + Playwright fallback.

NO mock/fake data. If a live fetch fails, returns a clear error.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import re
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import redis.asyncio as aioredis
from bs4 import BeautifulSoup
from curl_cffi.requests import AsyncSession

from app.fetch.guards import (
    check_server_fetch,
    follow_checked_async,
    guard_browser_route,
    guard_request_async,
    server_fetch_refusal,
)
from app.config import settings
from app.schemas.extraction import ClientPayload, ScraperResult, SearchHit
from app.fetch.validator import BLOCKED, Outcome, validate
from app.fetch.robots import ensure_allowed
from app.services.rate_guard import (
    acquire_domain_rate_limit,
    breaker_ttl_seconds,
    extract_domain,
    is_circuit_open,
    parse_retry_after,
    trip_circuit_breaker,
)

logger = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 6 * 60 * 60  # 6 hours
PAYLOAD_CACHE_TTL_SECONDS = 30 * 60  # 30 minutes
IMPERSONATION_PROFILES = ["chrome", "chrome124", "safari180", "edge101"]
_FIXTURES_DIR = Path(__file__).resolve().parent.parent.parent / "tests" / "fixtures"


def is_block_page(html: str | None, retailer: str = "", url: str = "") -> bool:  # noqa: ARG001
    """True for a captcha, bot wall, decoy or too-small page, even when HTTP status is 200."""
    if not html or len(html.encode("utf-8", errors="ignore")) < 20_000:
        return True
    return validate(200, html, url) is not Outcome.SUCCESS

# ───────────────────────────────────────────
# Error hierarchy
# ───────────────────────────────────────────

class ScraperError(Exception):
    """Base scraper error."""


class ScraperBlockedError(ScraperError):
    """Raised when the site returns a captcha, 403, or 503."""

    def __init__(self, url: str, status: int = 0, retry_after: float | None = None):
        self.url = url
        self.status = status
        self.retry_after = retry_after
        super().__init__(
            f"Live fetch blocked (HTTP {status}) for {url}. "
            "Use the Chrome Extension or Android App to extract from your residential IP."
        )


class ScraperParseError(ScraperError):
    """Page fetched but required data could not be parsed from the HTML."""


class ScraperNetworkError(ScraperError):
    """Connection-level failure (timeout, DNS, etc.)."""


# ───────────────────────────────────────────
# Utilities
# ───────────────────────────────────────────

RETAILER_PATTERNS: dict[str, str] = {
    "amazon_in": r"(?:www\.)?(?:amazon\.in|amzn\.in|amzn\.to)",
    "flipkart": r"(?:www\.)?(?:flipkart\.com|fkrt\.cc|fkrt\.it)",
    "croma": r"(?:www\.)?croma\.com",
    "reliance_digital": r"(?:www\.)?reliancedigital\.in",
    "vijaysales": r"(?:www\.)?vijaysales\.com",
    "tatacliq": r"(?:www\.)?tatacliq\.com",
    "jiomart": r"(?:www\.)?jiomart\.com",
}


_CANONICAL_PRODUCT_RE = re.compile(
    r"(?:amazon\.in/(?:.+/)?(?:dp|gp/product)/[A-Z0-9]{10}|flipkart\.com/.+/p/[a-zA-Z0-9]+)",
    re.I,
)
_SHORTENER_DOMAINS = (
    "amzn.in",
    "amzn.to",
    "dl.flipkart.com",
    "fkrt.cc",
    "fkrt.it",
    "bit.ly",
    "t.co",
    "tinyurl.com",
)


async def resolve_url_redirects(url: str, timeout: float = 3.0) -> str:
    """Fast redirect resolver: skips canonical Amazon/Flipkart URLs; only resolves shorteners with 3s timeout + HEAD."""
    if _CANONICAL_PRODUCT_RE.search(url or ""):
        return url

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not any(host == sd or host.endswith("." + sd) for sd in _SHORTENER_DOMAINS) or server_fetch_refusal(url):
        return url

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    try:
        import httpx

        async with httpx.AsyncClient(
            follow_redirects=True, timeout=timeout, event_hooks={"request": [guard_request_async]}
        ) as client:
            resp = await client.head(url, headers=headers)
            if resp.status_code in (405, 403, 400):
                async with client.stream("GET", url, headers=headers) as stream_resp:
                    return str(stream_resp.url)
            return str(resp.url)
    except Exception as exc:
        logger.warning("Could not unshorten %s: %s", url, exc)
        return url


def detect_retailer(url: str) -> str | None:
    """Return retailer key from a product URL, or None."""
    host = urlparse(url).hostname or ""
    for key, pattern in RETAILER_PATTERNS.items():
        if re.search(pattern, host):
            return key
    return None


def parse_indian_price(text: str | None) -> float | None:
    """Extract a numeric price from Indian-formatted text like '₹79,900.00'."""
    if not text:
        return None
    cleaned = re.sub(r"[^\d.]", "", text.replace(",", ""))
    try:
        return float(cleaned) if cleaned else None
    except ValueError:
        return None


async def _async_jitter(low: float = 0.3, high: float = 0.8) -> None:
    await asyncio.sleep(random.uniform(low, high))


def _cache_key(url: str) -> str:
    return f"page:{hashlib.sha256(url.encode()).hexdigest()}"


def _payload_cache_key(url: str) -> str:
    return f"parsed_payload:{hashlib.sha256(url.encode()).hexdigest()}"


# ───────────────────────────────────────────
# Long-lived per-retailer curl_cffi Session Pool
# ───────────────────────────────────────────

# Maps (retailer, loop_id) -> {"session": AsyncSession, "profile": str, "warmed": bool}
_SESSION_POOL: dict[tuple[str, int], dict] = {}
_RETAILER_SEMAPHORES: dict[tuple[str, int], asyncio.Semaphore] = {}
_RETAILER_LOCKS: dict[tuple[str, int], asyncio.Lock] = {}


def _get_retailer_semaphore(retailer: str) -> asyncio.Semaphore:
    loop_id = id(asyncio.get_running_loop())
    key = (retailer or "generic", loop_id)
    sem = _RETAILER_SEMAPHORES.get(key)
    if sem is None:
        sem = asyncio.Semaphore(2)
        _RETAILER_SEMAPHORES[key] = sem
    return sem


def _get_retailer_lock(retailer: str) -> asyncio.Lock:
    loop_id = id(asyncio.get_running_loop())
    key = (retailer or "generic", loop_id)
    lk = _RETAILER_LOCKS.get(key)
    if lk is None:
        lk = asyncio.Lock()
        _RETAILER_LOCKS[key] = lk
    return lk


def _proxy_dict() -> dict[str, str] | None:
    proxy_url = (getattr(settings, "scraper_proxy_url", "") or "").strip()
    if not proxy_url:
        return None
    return {"http": proxy_url, "https": proxy_url}


async def close_scraper_sessions() -> None:
    """Close all pooled curl_cffi AsyncSessions (called on FastAPI shutdown)."""
    entries = list(_SESSION_POOL.values())
    _SESSION_POOL.clear()
    _RETAILER_SEMAPHORES.clear()
    _RETAILER_LOCKS.clear()
    for entry in entries:
        sess = entry.get("session")
        if sess is not None:
            try:
                await sess.close()
            except Exception:
                pass


# ───────────────────────────────────────────
# Redis singleton
# ───────────────────────────────────────────

_redis_pool: aioredis.Redis | None = None


async def get_redis() -> aioredis.Redis:
    global _redis_pool
    if _redis_pool is None:
        _redis_pool = aioredis.from_url(
            settings.redis_url, decode_responses=True
        )
    return _redis_pool


# ───────────────────────────────────────────
# Base scraper
# ───────────────────────────────────────────

class BaseScraper(ABC):
    """
    Abstract base for per-retailer scrapers.

    Fetch order:
      1. Redis page cache (6h TTL)
      2. curl_cffi with Chrome TLS impersonation
      3. Playwright headless fallback
      4. Clear error — never fake data
    """

    retailer: str = ""

    # ── Fetch pipeline ──────────────────────

    def _load_mock_fixture(self) -> str:
        """Load offline HTML fixture when SCRAPER_MODE=mock."""
        candidates = [
            _FIXTURES_DIR / f"{self.retailer}_product.html",
            _FIXTURES_DIR / f"{self.retailer.replace('_in', '')}_product.html",
            _FIXTURES_DIR / "generic_product.html",
        ]
        for path in candidates:
            if path.is_file():
                return path.read_text(encoding="utf-8", errors="ignore")
        raise ScraperNetworkError(
            f"SCRAPER_MODE=mock enabled but no fixture found for retailer '{self.retailer}' in {_FIXTURES_DIR}"
        )

    async def get_cached_payload(self, url: str) -> ClientPayload | None:
        """Return 30-min cached parsed ClientPayload for canonical URL if available."""
        if settings.scraper_mode == "mock":
            return None
        try:
            redis = await get_redis()
            raw = await redis.get(_payload_cache_key(url))
            if raw:
                return ClientPayload.model_validate_json(raw)
        except Exception as exc:
            logger.debug("Parsed payload cache get skipped for %s: %s", url, exc)
        return None

    async def cache_payload(self, url: str, payload: ClientPayload) -> None:
        """Store parsed ClientPayload for 30 minutes (only on valid parse)."""
        if settings.scraper_mode == "mock" or not payload or not payload.title:
            return
        try:
            redis = await get_redis()
            await redis.set(
                _payload_cache_key(url),
                payload.model_dump_json(),
                ex=PAYLOAD_CACHE_TTL_SECONDS,
            )
        except Exception as exc:
            logger.debug("Parsed payload cache set skipped for %s: %s", url, exc)

    async def cache_page(self, url: str, html: str) -> None:
        """Persist HTML in 6-hour Redis cache ONLY if it is not a block page."""
        if not html or is_block_page(html, self.retailer, url):
            return
        try:
            redis = await get_redis()
            await redis.set(_cache_key(url), html, ex=CACHE_TTL_SECONDS)
        except Exception as exc:
            logger.debug("Redis cache set skipped for %s: %s", url, exc)

    async def _warmup_session(self, session: AsyncSession) -> None:  # noqa: ARG002
        """Optional per-retailer session warm-up hook (overridden by AmazonInScraper)."""
        return None

    async def _get_or_create_session(
        self,
        impersonate: str = "chrome",
        *,
        force_new: bool = False,
    ) -> AsyncSession:
        """Return a long-lived per-retailer AsyncSession for the current event loop."""
        loop_id = id(asyncio.get_running_loop())
        pool_key = (self.retailer or "generic", loop_id)
        async with _get_retailer_lock(self.retailer or "generic"):
            existing = _SESSION_POOL.get(pool_key)
            if existing and not force_new and existing.get("profile") == impersonate:
                return existing["session"]
            if existing and existing.get("session") is not None:
                try:
                    await existing["session"].close()
                except Exception:
                    pass
                _SESSION_POOL.pop(pool_key, None)

            proxies = _proxy_dict()
            sess = AsyncSession(impersonate=impersonate, proxies=proxies) if proxies else AsyncSession(impersonate=impersonate)
            await self._warmup_session(sess)
            _SESSION_POOL[pool_key] = {"session": sess, "profile": impersonate, "warmed": True}
            return sess

    async def _discard_pooled_session(self) -> None:
        loop_id = id(asyncio.get_running_loop())
        pool_key = (self.retailer or "generic", loop_id)
        existing = _SESSION_POOL.pop(pool_key, None)
        if existing and existing.get("session") is not None:
            try:
                await existing["session"].close()
            except Exception:
                pass

    async def fetch_page(self, url: str, *, auto_cache: bool = False) -> str:
        """Return HTML string for *url*, using mock/cache → rate-limited rotating curl_cffi → Playwright."""
        if settings.scraper_mode == "mock":
            return self._load_mock_fixture()

        check_server_fetch(url)
        key = _cache_key(url)
        try:
            redis = await get_redis()
            cached = await redis.get(key)
            if cached and not is_block_page(cached, self.retailer, url):
                logger.debug("Cache hit for %s", url)
                return cached
        except Exception as exc:
            logger.debug("Redis cache get skipped for %s: %s", url, exc)

        domain = extract_domain(url)
        cb_open, cb_reason = await is_circuit_open(domain)
        if cb_open:
            raise ScraperBlockedError(url, 429)
        await ensure_allowed(url)  # robots.txt; raises RobotsDisallowedError

        # 2. One visit; a second only for a network fault. After a refusal the store is left alone: coming back
        # with another fingerprint or a browser is how a connection gets banned.
        html: str | None = None
        for attempt in range(2):
            try:
                html = await self._fetch_curl_cffi(url, impersonate=IMPERSONATION_PROFILES[0], force_fresh_session=attempt > 0)
                break
            except ScraperBlockedError as exc:
                await self._discard_pooled_session()
                await trip_circuit_breaker(domain, f"HTTP {exc.status}", ttl_seconds=breaker_ttl_seconds(exc.status, exc.retry_after))
                raise
            except Exception as exc:
                logger.warning("curl_cffi error for %s: %s", url, exc)
                if attempt:
                    raise ScraperBlockedError(url) from exc
                await _async_jitter(0.3, 0.8)
        if is_block_page(html, self.retailer, url):
            await self._discard_pooled_session()
            if validate(200, html, url) in BLOCKED:  # an empty or cut-off page is a fault, not a refusal
                await trip_circuit_breaker(domain, "Bot check")
            raise ScraperBlockedError(url, 200)

        from app.fetch.orchestrator import Page, Tier, get_orchestrator

        await get_orchestrator().keep(Page(url, Tier.HTTP, Outcome.SUCCESS, status=200, final_url=url, body=html))
        if auto_cache:
            await self.cache_page(url, html)
        return html

    async def _fetch_curl_cffi(
        self,
        url: str,
        impersonate: str = "chrome",
        *,
        force_fresh_session: bool = False,
    ) -> str:
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-IN,en;q=0.9,hi;q=0.8",
            "Accept-Encoding": "gzip, deflate, br",
        }
        domain = extract_domain(url)
        await acquire_domain_rate_limit(domain, interval_seconds=2.0)

        sem = _get_retailer_semaphore(self.retailer or "generic")
        async with sem:
            session = await self._get_or_create_session(impersonate, force_new=force_fresh_session)
            resp, _ = await follow_checked_async(
                lambda u: session.get(u, headers=headers, timeout=20, allow_redirects=False), url
            )
            if resp.status_code in (403, 429, 503):
                raise ScraperBlockedError(url, resp.status_code, parse_retry_after(resp.headers.get("retry-after")))
            if resp.status_code >= 400:
                raise ScraperNetworkError(
                    f"HTTP {resp.status_code} for {url}"
                )
            return resp.text

    async def _fetch_playwright(self, url: str) -> str:
        from playwright.async_api import TimeoutError as PlaywrightTimeout

        try:
            return await self._render_page(url, blood=False)
        except PlaywrightTimeout:
            await ensure_allowed(url)
            return await self._render_page(url, blood=True)

    async def _render_page(self, url: str, *, blood: bool) -> str:
        from app.fetch.blood import blood_context

        proxy_url = (getattr(settings, "scraper_proxy_url", "") or "").strip()
        async with blood_context(
            blood=blood,
            proxy={"server": proxy_url} if proxy_url else None,
            locale="en-IN",
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        ) as ctx:
            await ctx.route("**/*", guard_browser_route)
            page = await ctx.new_page()
            try:
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=25000)
                if resp and resp.status in (403, 429, 503):
                    raise ScraperBlockedError(url, resp.status)
                # Wait for dynamic price content
                await page.wait_for_timeout(2000)
                html = await page.content()
                return html
            finally:
                await page.close()

    def _soup(self, html: str) -> BeautifulSoup:
        return BeautifulSoup(html, "lxml")

    def _tree(self, html: str):
        from selectolax.lexbor import LexborHTMLParser

        return LexborHTMLParser(html)

    # ── Abstract interface ──────────────────

    @abstractmethod
    async def extract_product(self, url: str) -> ScraperResult:
        """Fetch and parse a single product page into a ScraperResult."""

    async def scrape(self, url: str) -> ScraperResult:
        """Alias for extract_product."""
        return await self.extract_product(url)

    @abstractmethod
    async def search_products(self, query: str) -> list[SearchHit]:
        """Search this retailer by model name / MPN and return hits."""

