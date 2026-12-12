"""Fetch guards: per-domain limiter, circuit breaker, and raw-text span verification."""
from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse


# Interstitial / challenge pages served with HTTP 200 by common WAFs. Real pages never contain these.
# (Cloudflare injects /cdn-cgi/challenge-platform/ scripts into normal pages, so that path is NOT a marker.)
WAF_CHALLENGE_MARKERS = (
    "<title>just a moment...</title>",
    "cf_chl_opt",
    "attention required! | cloudflare",
    "px-captcha",
    "_incapsula_resource",
    "captcha-delivery.com",  # DataDome
    "pardon our interruption",  # Imperva / Distil
    "/_sec/cp_challenge",  # Akamai
    "request unsuccessful. incapsula",
)


def looks_like_challenge_page(html: str | None, scan_chars: int = 30_000) -> bool:
    """True when the start of the page is a WAF challenge, captcha or interstitial."""
    if not html:
        return False
    head = html[:scan_chars].lower()
    return any(m in head for m in WAF_CHALLENGE_MARKERS)


def registrable_host(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


class DomainLimiter:
    """Bounds concurrency per domain and enforces a minimum interval between request starts."""

    def __init__(self, max_concurrent: int = 2, min_interval_s: float = 0.5,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._max = max_concurrent
        self._min_interval = min_interval_s
        self._clock = clock
        self._sems: dict[str, asyncio.Semaphore] = {}
        self._last_start: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def __aenter__(self):  # pragma: no cover - use acquire()
        raise TypeError("use `async with limiter.acquire(url)`")

    def acquire(self, url: str) -> "_Slot":
        return _Slot(self, registrable_host(url))


class _Slot:
    def __init__(self, limiter: DomainLimiter, host: str) -> None:
        self._l = limiter
        self._host = host

    async def __aenter__(self) -> None:
        l = self._l
        sem = l._sems.setdefault(self._host, asyncio.Semaphore(l._max))
        lock = l._locks.setdefault(self._host, asyncio.Lock())
        await sem.acquire()
        async with lock:
            wait = l._last_start.get(self._host, 0.0) + l._min_interval - l._clock()
            if wait > 0:
                await asyncio.sleep(wait)
            l._last_start[self._host] = l._clock()

    async def __aexit__(self, *exc) -> None:
        self._l._sems[self._host].release()


class CircuitBreaker:
    """Opens per (provider, domain) after `threshold` consecutive failures; half-opens after cooldown."""

    def __init__(self, threshold: int = 3, cooldown_s: float = 300.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._threshold = threshold
        self._cooldown = cooldown_s
        self._clock = clock
        self._fails: dict[tuple[str, str], int] = {}
        self._opened_at: dict[tuple[str, str], float] = {}

    def allow(self, provider: str, url: str) -> bool:
        key = (provider, registrable_host(url))
        opened = self._opened_at.get(key)
        if opened is None:
            return True
        if self._clock() - opened >= self._cooldown:
            del self._opened_at[key]
            self._fails[key] = self._threshold - 1  # one probe allowed; next failure re-opens
            return True
        return False

    def record(self, provider: str, url: str, ok: bool) -> None:
        key = (provider, registrable_host(url))
        if ok:
            self._fails.pop(key, None)
            self._opened_at.pop(key, None)
            return
        self._fails[key] = self._fails.get(key, 0) + 1
        if self._fails[key] >= self._threshold:
            self._opened_at[key] = self._clock()


_NON_DIGIT = re.compile(r"[^\d.]")


def _price_surface_forms(price: Decimal) -> set[str]:
    """Every plain-text rendering a retailer could use for `price` (Indian/Western grouping, .00 optional)."""
    q = price.quantize(Decimal("0.01"))
    whole, _, frac = f"{q:.2f}".partition(".")
    forms = {whole, f"{whole}.{frac}"}
    if frac == "00":
        forms.add(whole)
    # Western grouping 1,234,567
    forms.add(f"{int(whole):,}")
    forms.add(f"{int(whole):,}.{frac}")
    # Indian grouping 12,34,567
    s = whole
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        ind = ",".join(parts + [tail])
        forms.add(ind)
        forms.add(f"{ind}.{frac}")
    return forms


def price_in_page_text(price: Decimal | str | float, html: str) -> bool:
    """True only if `price` appears verbatim in the raw page text (span verification for untrusted extractors)."""
    try:
        p = Decimal(str(price))
    except (InvalidOperation, ValueError):
        return False
    if p <= 0:
        return False
    for form in _price_surface_forms(p):
        if re.search(rf"(?<![\d,.]){re.escape(form)}(?![\d]|,\d)", html):
            return True
    return False


def compare_tier_prices(a: Decimal | None, b: Decimal | None, tol: Decimal = Decimal("0.005")) -> str:
    """'agree' | 'disagree' | 'insufficient' for the same listing read through two different tiers."""
    if a is None or b is None or a <= 0 or b <= 0:
        return "insufficient"
    return "agree" if abs(a - b) / max(a, b) <= tol else "disagree"
