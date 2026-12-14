"""Fetch guards: per-domain limiter, circuit breaker, and raw-text span verification."""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import time
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from urllib.parse import urljoin, urlparse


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


class ServerFetchRefused(ValueError):
    """The server must not request this URL."""


# Store terms forbid automated reading. Only the extension reads these, from pages the user opened.
NO_SERVER_FETCH_DOMAINS = ("amazon.in", "amazon.com", "amzn.in", "amzn.to", "flipkart.com", "fkrt.it", "fkrt.cc")


def _resolve_ips(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, None)]


def extension_only(url: str) -> bool:
    """A store whose terms forbid server reading; the user opens it and the extension reads it."""
    host = (urlparse((url or "").strip()).hostname or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in NO_SERVER_FETCH_DOMAINS)


def server_fetch_refusal(url: str) -> str | None:
    """Reason the server must not request `url`, or None when it may."""
    try:
        check_server_fetch(url)
    except ServerFetchRefused as exc:
        return str(exc)
    return None


def check_server_fetch(url: str) -> None:
    """Raise ServerFetchRefused for non-http, private-network and terms-restricted targets."""
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in ("http", "https") or not host:
        raise ServerFetchRefused("only public http(s) URLs can be fetched")
    if extension_only(url):
        raise ServerFetchRefused(f"{host} is read only through the browser extension")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise ServerFetchRefused("private host")
    try:
        ips = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            ips = [ipaddress.ip_address(ip) for ip in _resolve_ips(host)]
        except (OSError, ValueError) as exc:
            raise ServerFetchRefused(f"cannot resolve {host}") from exc
    # shortcut: resolves once, so DNS rebinding between check and connect is possible; pin the IP if exposed.
    if not ips or not all(ip.is_global for ip in ips):
        raise ServerFetchRefused("private network address")


def guard_request(request) -> None:
    """httpx request hook: checks every hop, redirects included."""
    check_server_fetch(str(request.url))


async def guard_request_async(request) -> None:
    check_server_fetch(str(request.url))


REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_REDIRECTS = 5


def _redirect_target(response, url: str) -> str | None:
    status = getattr(response, "status_code", None) or getattr(response, "status", None)
    if status not in REDIRECT_STATUSES:
        return None
    headers = {str(k).lower(): v for k, v in dict(getattr(response, "headers", None) or {}).items()}
    location = headers.get("location")
    return urljoin(url, location) if location else None


def follow_checked(get, url: str):
    """Follow redirects one hop at a time, checking each target before it is requested.

    `get(url)` must NOT follow redirects itself. Returns (response, final_url)."""
    for _ in range(MAX_REDIRECTS + 1):
        check_server_fetch(url)
        response = get(url)
        target = _redirect_target(response, url)
        if target is None:
            return response, url
        url = target
    raise ServerFetchRefused("too many redirects")


async def follow_checked_async(get, url: str):
    for _ in range(MAX_REDIRECTS + 1):
        check_server_fetch(url)
        response = await get(url)
        target = _redirect_target(response, url)
        if target is None:
            return response, url
        url = target
    raise ServerFetchRefused("too many redirects")


def _is_web(url: str) -> bool:
    return url.split(":", 1)[0].lower() in ("http", "https")


async def guard_browser_route(route) -> None:
    """Playwright route handler. Browsers do not re-route redirect hops, so pages are followed here."""
    url = route.request.url
    if not _is_web(url):
        await route.continue_()
        return
    try:
        if route.request.is_navigation_request():
            response, _ = await follow_checked_async(lambda u: route.fetch(url=u, max_redirects=0), url)
            await route.fulfill(response=response)
        else:
            # shortcut: a subresource redirect is not re-checked; its body never reaches us as page content.
            check_server_fetch(url)
            await route.continue_()
    except Exception:
        await route.abort()


def guard_browser_route_sync(route) -> None:
    url = route.request.url
    if not _is_web(url):
        route.continue_()
        return
    try:
        if route.request.is_navigation_request():
            response, _ = follow_checked(lambda u: route.fetch(url=u, max_redirects=0), url)
            route.fulfill(response=response)
        else:
            check_server_fetch(url)
            route.continue_()
    except Exception:
        route.abort()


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
