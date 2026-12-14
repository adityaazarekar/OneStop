"""Concrete FetchProviders (local curl_cffi, extension payload, stub) and the tiered FetchFunnel."""
from __future__ import annotations

from collections.abc import Callable

from app.fetch.guards import ServerFetchRefused, follow_checked_async, server_fetch_refusal
from app.config import settings
from app.fetch.contracts import FetchAttempt, FetchProvider, FetchResult, FunnelOutcome
from app.fetch.guards import CircuitBreaker, DomainLimiter
from app.fetch.stores import FetchCacheStore

BlockDetector = Callable[[str, str, str], bool]


class LocalProvider:
    """Tier C-lite: curl_cffi with Chrome TLS impersonation from the server IP."""

    name = "local"

    def __init__(self, block_detector: BlockDetector | None = None, timeout: float = 20.0) -> None:
        self._is_block = block_detector
        self._timeout = timeout

    async def fetch(self, url: str) -> FetchResult:
        if reason := server_fetch_refusal(url):
            return FetchResult(url=url, provider=self.name, error=f"refused:{reason}")

        from curl_cffi.requests import AsyncSession  # lazy: keeps import-time light

        proxies = {"http": settings.scraper_proxy_url, "https": settings.scraper_proxy_url} if settings.scraper_proxy_url else None
        try:
            async with AsyncSession(impersonate="chrome", proxies=proxies) as s:
                r, final_url = await follow_checked_async(
                    lambda u: s.get(u, timeout=self._timeout, allow_redirects=False), url
                )
        except ServerFetchRefused as exc:
            return FetchResult(url=url, provider=self.name, error=f"refused:{exc}")
        except Exception as exc:  # network layer: classify, never raise
            return FetchResult(url=url, provider=self.name, error=f"network:{type(exc).__name__}")
        html = r.text or ""
        blocked = r.status_code in (403, 429, 503) or (self._is_block is not None and self._is_block(html, "", url))
        return FetchResult(url=url, provider=self.name, html=html or None, status_code=r.status_code,
                           blocked=blocked, error=None if html else "empty_body")


class ExtensionPayloadProvider:
    """Tier D: HTML captured by the MV3 extension from the user's own IP/session (passed in, never fetched)."""

    name = "extension"

    def __init__(self, html_by_url: dict[str, str]) -> None:
        self._h = html_by_url

    async def fetch(self, url: str) -> FetchResult:
        html = self._h.get(url)
        if not html:
            return FetchResult(url=url, provider=self.name, error="no_extension_payload")
        return FetchResult(url=url, provider=self.name, html=html, status_code=200)


class StubProvider:
    """Placeholder slot for a future provider (e.g. Zyte). Always reports not_configured; spends nothing."""

    def __init__(self, name: str = "stub") -> None:
        self.name = name

    async def fetch(self, url: str) -> FetchResult:
        return FetchResult(url=url, provider=self.name, error="not_configured")


class FetchFunnel:
    """Tries providers in configured order; first ok result wins. Failures are never cached."""

    def __init__(
        self,
        providers: list[FetchProvider],
        cache: FetchCacheStore | None = None,
        limiter: DomainLimiter | None = None,
        breaker: CircuitBreaker | None = None,
        cache_ttl_s: int = 900,
    ) -> None:
        self._providers = providers
        self._cache = cache
        self._limiter = limiter or DomainLimiter()
        self._breaker = breaker or CircuitBreaker()
        self._ttl = cache_ttl_s

    async def fetch(self, url: str) -> FunnelOutcome:
        attempts: list[FetchAttempt] = []
        if self._cache is not None:
            hit = await self._cache.get(url, self._ttl)
            if hit is not None:
                attempts.append(FetchAttempt(provider=hit.provider, ok=True, blocked=False, error=None,
                                             status_code=hit.status_code, tier_used=hit.tier_used,
                                             credits_used=0, skipped_reason="cache_hit"))
                return FunnelOutcome(url=url, result=hit, attempts=attempts, total_credits_used=0)

        total = 0
        for p in self._providers:
            if not self._breaker.allow(p.name, url):
                attempts.append(FetchAttempt(provider=p.name, ok=False, blocked=False, error=None, status_code=0,
                                             tier_used=None, credits_used=0, skipped_reason="circuit_open"))
                continue
            async with self._limiter.acquire(url):
                res = await p.fetch(url)
            total += res.credits_used
            # config-level skips (disabled / no key / cap / not configured) are not provider health signals
            health_neutral = res.error in {"disabled", "no_api_key", "daily_cap_reached", "not_configured", "no_extension_payload"}
            if not health_neutral:
                self._breaker.record(p.name, url, res.ok)
            attempts.append(FetchAttempt(provider=p.name, ok=res.ok, blocked=res.blocked, error=res.error,
                                         status_code=res.status_code, tier_used=res.tier_used,
                                         credits_used=res.credits_used))
            if res.ok:
                if self._cache is not None:
                    await self._cache.put(res)
                return FunnelOutcome(url=url, result=res, attempts=attempts, total_credits_used=total)
        return FunnelOutcome(url=url, result=None, attempts=attempts, total_credits_used=total)
