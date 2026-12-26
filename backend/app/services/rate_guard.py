"""
Shared Browser Concurrency & Anti-Ban Rate Guard.

Enforces:
1. Global asyncio.Semaphore(2) shared across Scrapling StealthySession & Crawl4AI
   so headless Chromium instances never overload RAM or cause timeouts.
2. Per-domain aiolimiter.AsyncLimiter (max 1 request / 2.5 seconds per domain).
3. Redis per-domain circuit breaker (hours, not minutes: a refused visitor who keeps knocking gets banned) (`cb:{domain}`) with automatic
   in-memory fallback when Redis is unreachable (e.g. unit tests).
4. Tenacity retry wrapper that retries transient network/5xx errors while
   explicitly EXCLUDING HTTP 403 / 429 (which instead trip the circuit breaker).
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import TypeVar
from urllib.parse import urlparse

import redis.asyncio as aioredis
from aiolimiter import AsyncLimiter
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
    wait_random,
)

from app.config import settings

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Shared across ALL headless browser engines (Scrapling StealthySession + Crawl4AI)
BROWSER_SEMAPHORE = asyncio.Semaphore(2)

# Per-domain rate limiters: max 1 request per 2.5 seconds per domain
_DOMAIN_LIMITERS: dict[str, AsyncLimiter] = {}

# How long a site that refused us is left alone
CIRCUIT_BREAKER_TTL_SECONDS = 2 * 60 * 60
MAX_BREAKER_TTL_SECONDS = 24 * 60 * 60
MAX_VISITS_PER_HOUR = 80  # per site; a comparison needs one to four
SHOPPER_EXTRA_VISITS = 40  # on top, only for a link a shopper pastes: our own checks must not lock them out
MIN_GAP_SECONDS = 1.0       # between two visits to one site
asked_by_shopper: ContextVar[bool] = ContextVar("asked_by_shopper", default=False)
_visits: dict[str, list[float]] = {}  # planned times, so waiting visits queue up

# In-memory fallback circuit breaker when Redis is unavailable
_MEMORY_CB: dict[str, tuple[float, str]] = {}

_redis_client: aioredis.Redis | None = None


class RateLimitOrBlockedError(Exception):
    """Raised on HTTP 403 / 429 / 503 / CAPTCHA — MUST NOT be retried."""

    def __init__(self, domain: str, status_code: int | None = None, reason: str = "Blocked", retry_after: float | None = None):
        self.domain = domain
        self.status_code = status_code
        self.reason = reason
        self.retry_after = retry_after
        super().__init__(f"[{domain}] {reason} (status={status_code})")


MIN_BREAKER_TTL_SECONDS = 60


def parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    """Seconds to wait from a Retry-After header (delta-seconds or HTTP-date); None when absent/invalid."""
    if not value:
        return None
    v = str(value).strip()
    if v.isdigit():
        return float(v)
    try:
        when = parsedate_to_datetime(v)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - (now or datetime.now(timezone.utc))).total_seconds())


def breaker_ttl_seconds(status_code: int | None, retry_after: float | None) -> int:
    """How long to leave a domain alone after a block: the server's Retry-After when it gives one
    (bounded to [60 s, 24 h]); 1 h for 429/503 without it; 2 h for 403 / captcha."""
    if retry_after is not None:
        return int(min(MAX_BREAKER_TTL_SECONDS, max(MIN_BREAKER_TTL_SECONDS, retry_after)))
    if status_code in (429, 503):
        return 60 * 60
    return CIRCUIT_BREAKER_TTL_SECONDS


class CircuitOpenError(Exception):
    """Raised when a domain's 30-minute circuit breaker is currently open."""

    def __init__(self, domain: str, reason: str = "Circuit breaker active"):
        self.domain = domain
        self.reason = reason
        super().__init__(f"[{domain}] skipped: {reason}")


def extract_domain(url: str) -> str:
    """Normalize a URL to its lowercase registrable hostname (without leading www.)."""
    try:
        host = (urlparse(url).hostname or "").lower().strip()
        if host.startswith("www."):
            host = host[4:]
        return host or "unknown"
    except Exception:
        return "unknown"


def get_domain_limiter(domain: str) -> AsyncLimiter:
    """Return the per-domain AsyncLimiter (1 req / 2.0s)."""
    d = domain.lower().strip()
    limiter = _DOMAIN_LIMITERS.get(d)
    if limiter is None:
        limiter = AsyncLimiter(max_rate=1, time_period=2.0)
        _DOMAIN_LIMITERS[d] = limiter
    return limiter


async def acquire_domain_rate_limit(
    domain: str,
    interval_seconds: float = 2.0,
    redis_client: aioredis.Redis | None = None,
) -> None:
    """
    Cross-worker Redis per-domain rate limiter (~1 req / interval_seconds).
    Uses atomic `SET rate_limit:{domain} 1 PX <ms> NX` across workers, with
    automatic fallback to the per-process AsyncLimiter if Redis is unreachable.
    """
    d = domain.lower().strip()
    # Jitter so parallel workers never hit a store in lock-step
    px_ms = max(200, int(interval_seconds * 1000 * random.uniform(1.0, 1.4)))
    key = f"rate_limit:{d}"
    r = redis_client or await _get_redis()
    if r is not None:
        try:
            for _ in range(15):
                acquired = await r.set(key, "1", px=px_ms, nx=True)
                if acquired:
                    return
                pttl = await r.pttl(key)
                wait_s = min(interval_seconds, max(0.05, (pttl / 1000.0) if pttl and pttl > 0 else 0.25))
                await asyncio.sleep(wait_s)
            return
        except Exception:
            pass

    limiter = get_domain_limiter(d)
    async with limiter:
        return


async def _get_redis() -> aioredis.Redis | None:
    global _redis_client
    if _redis_client is None:
        try:
            _redis_client = aioredis.from_url(
                settings.redis_url,
                decode_responses=True,
                socket_connect_timeout=1.5,
                socket_timeout=1.5,
            )
        except Exception:
            return None
    return _redis_client


async def is_circuit_open(domain: str, redis_client: aioredis.Redis | None = None) -> tuple[bool, str]:
    """Check whether `cb:{domain}` is tripped in Redis (or in-memory fallback)."""
    d = domain.lower().strip()
    key = f"cb:{d}"
    r = redis_client or await _get_redis()
    if r is not None:
        try:
            val = await r.get(key)
            if val:
                return True, str(val)
            return False, ""
        except Exception:
            pass

    entry = _MEMORY_CB.get(d)
    if entry:
        expires_at, reason = entry
        if time.time() < expires_at:
            return True, reason
        _MEMORY_CB.pop(d, None)
    return False, ""


async def trip_circuit_breaker(
    domain: str,
    reason: str = "HTTP 403/429",
    ttl_seconds: int = CIRCUIT_BREAKER_TTL_SECONDS,
    redis_client: aioredis.Redis | None = None,
) -> None:
    """Open `cb:{domain}` for 30 minutes to protect user IP/reputation."""
    d = domain.lower().strip()
    key = f"cb:{d}"
    _MEMORY_CB[d] = (time.time() + ttl_seconds, reason)
    logger.warning("Circuit breaker tripped for %s (%ds): %s", d, ttl_seconds, reason)
    r = redis_client or await _get_redis()
    if r is not None:
        try:
            await r.set(key, reason, ex=ttl_seconds)
        except Exception:
            pass


async def may_visit(url: str) -> bool:
    """Waits for this site's turn. False while the site is paused or has had its visits for this hour."""
    domain = extract_domain(url)
    if (await is_circuit_open(domain))[0]:
        return False
    now = time.monotonic()
    recent = [t for t in _visits.get(domain, []) if now - t < 3600]
    if len(recent) >= MAX_VISITS_PER_HOUR + (SHOPPER_EXTRA_VISITS if asked_by_shopper.get() else 0):
        logger.warning("%s had %d visits this hour; waiting", domain, len(recent))
        return False
    turn = max(now, recent[-1] + MIN_GAP_SECONDS * random.uniform(1, 1.5)) if recent else now
    _visits[domain] = [*recent, turn]
    if turn > now:
        await asyncio.sleep(turn - now)
    return True


async def note_refusal(url: str, status_code: int | None, retry_after: str | None = None) -> None:
    """Call when a site answers 403, 429, 503 or a bot check: nothing asks it again until the pause ends."""
    await trip_circuit_breaker(extract_domain(url), f"refused ({status_code})",
                               ttl_seconds=breaker_ttl_seconds(status_code, parse_retry_after(retry_after)))


def _is_retryable_exception(exc: BaseException) -> bool:
    """Retry transient network/5xx errors ONLY; never retry 403/429/CircuitOpen."""
    from app.fetch.robots import RobotsDisallowedError

    if isinstance(exc, (RateLimitOrBlockedError, CircuitOpenError, RobotsDisallowedError, asyncio.CancelledError)):
        return False
    status = getattr(exc, "status_code", None)
    if status is None and hasattr(exc, "response"):
        status = getattr(exc.response, "status_code", None)
    if status in (401, 403, 404, 429):
        return False
    return True


async def guarded_domain_call(
    url_or_domain: str,
    coro_factory: Callable[[], Awaitable[T]],
    *,
    use_browser_semaphore: bool = False,
    max_attempts: int = 2,
    redis_client: aioredis.Redis | None = None,
) -> T:
    """
    Execute an async network or browser call under:
    - Redis 30-min circuit breaker check (`cb:{domain}`)
    - Per-domain AsyncLimiter (1 req / 2.5s)
    - Optional global BROWSER_SEMAPHORE(2)
    - Tenacity retry excluding 403/429 (which trip the circuit breaker immediately)
    """
    domain = extract_domain(url_or_domain) if "://" in url_or_domain else url_or_domain.lower().strip()

    is_open, reason = await is_circuit_open(domain, redis_client=redis_client)
    if is_open:
        raise CircuitOpenError(domain, reason)
    if "://" in url_or_domain:
        from app.fetch.robots import ensure_allowed

        await ensure_allowed(url_or_domain)  # raises RobotsDisallowedError (not retried)

    limiter = get_domain_limiter(domain)

    async def _run_once() -> T:
        async with limiter:
            if use_browser_semaphore:
                async with BROWSER_SEMAPHORE:
                    return await coro_factory()
            return await coro_factory()

    try:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(max_attempts),
            wait=wait_exponential(multiplier=0.5, min=0.5, max=2.0) + wait_random(0, 0.5),
            retry=retry_if_exception(_is_retryable_exception),
            reraise=True,
        ):
            with attempt:
                try:
                    return await _run_once()
                except RateLimitOrBlockedError as blocked:
                    await trip_circuit_breaker(
                        domain, blocked.reason,
                        ttl_seconds=breaker_ttl_seconds(blocked.status_code, blocked.retry_after),
                        redis_client=redis_client,
                    )
                    raise
    except RateLimitOrBlockedError:
        raise
