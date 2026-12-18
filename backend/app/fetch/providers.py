"""FetchProviders for RoutedFetchFunnel: the fetch engine, and a plain curl_cffi request for benchmarks."""
from __future__ import annotations

from collections.abc import Callable

from app.fetch.guards import ServerFetchRefused, follow_checked_async, server_fetch_refusal
from app.config import settings
from app.fetch.contracts import FetchResult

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


class EngineProvider:
    """The in-house fetch engine (every free tier, and the paid one when allowed) as a FetchProvider."""

    name = "local"

    async def fetch(self, url: str) -> FetchResult:
        from app.fetch.orchestrator import get_orchestrator
        from app.fetch.robots import RobotsDisallowedError
        from app.fetch.validator import BLOCKED

        try:
            page = await get_orchestrator().fetch(url)
        except RobotsDisallowedError:
            return FetchResult(url=url, provider=self.name, error="robots_disallowed")
        return FetchResult(url=url, provider=self.name, html=page.body or None, status_code=page.status,
                           tier_used=page.tier.name.lower() if page.tier else None,
                           blocked=page.outcome in BLOCKED, error=None if page.ok else page.failure)
