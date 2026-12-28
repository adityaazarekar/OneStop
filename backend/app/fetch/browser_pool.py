"""One long-lived Blood Browser CDP connection with reusable contexts.

Runs on its own thread and event loop, so it works whatever loop the web server uses on Windows.
Images, fonts, media and trackers are never downloaded. No captcha solving."""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
from contextlib import suppress
from typing import Any
from urllib.parse import urlparse

from app.fetch.guards import check_server_fetch, guard_browser_route
from app.fetch.blood import BloodBrowserError, connect_blood

logger = logging.getLogger(__name__)

_SKIP_TYPES = frozenset({"image", "font", "media"})
_TRACKERS = (
    "google-analytics.com", "googletagmanager.com", "doubleclick.net", "googlesyndication.com",
    "adservice.google", "facebook.net", "connect.facebook", "hotjar.com", "clarity.ms", "segment.io",
    "mixpanel.com", "nr-data.net", "newrelic.com", "criteo", "taboola", "outbrain", "branch.io",
    "moengage", "clevertap", "webengage", "bat.bing.com", "analytics.tiktok.com",
)


def _stealth_settings() -> tuple[list[str], list[str], str | None]:
    """Launch flags, flags to drop, and a normal (not "HeadlessChrome") user agent."""
    try:  # Scrapling's tested stealth settings; its module layout may change between versions
        from scrapling.engines._browsers._config_tools import __default_useragent__ as ua
        from scrapling.engines.constants import DEFAULT_ARGS, HARMFUL_ARGS, STEALTH_ARGS

        return [*DEFAULT_ARGS, *STEALTH_ARGS], list(HARMFUL_ARGS), ua
    except Exception:
        return ["--no-first-run", "--disable-blink-features=AutomationControlled"], ["--enable-automation"], None


def _proxy_option(proxy: str | None) -> dict[str, str] | None:
    if not proxy:
        return None
    p = urlparse(proxy)
    opt = {"server": f"{p.scheme}://{p.hostname}:{p.port}"}
    if p.username:
        opt |= {"username": p.username, "password": p.password or ""}
    return opt


class BrowserPool:
    def __init__(self, size: int = 2, pages_per_context: int = 25, page_timeout_ms: int = 20_000, *, blood: bool = False) -> None:
        self._blood = blood
        self._size = size
        self._ppc = pages_per_context
        self._timeout_ms = page_timeout_ms
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()
        self._pw: Any = None
        self._browser: Any = None
        self._ua: str | None = None
        self._sem: asyncio.Semaphore | None = None
        self._contexts: dict[str | None, list] = {}  # proxy -> [context, pages served, pages open]
        self.stats = {"pages": 0, "blocked_requests": 0, "contexts_recycled": 0, "launches": 0, "timeouts": 0}

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._start_lock:
            if self._loop is None:
                # Playwright starts a driver subprocess, which needs the Proactor loop on Windows
                loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
                self._thread = threading.Thread(target=loop.run_forever, name="browser-pool", daemon=True)
                self._thread.start()
                self._loop = loop
            return self._loop

    async def fetch(self, url: str, proxy: str | None = None) -> tuple[int, str, str]:
        check_server_fetch(url)  # before any browser starts; redirects are checked by the route guard
        fut = asyncio.run_coroutine_threadsafe(self._fetch(url, proxy), self._ensure_loop())
        try:
            return await asyncio.wrap_future(fut)
        except Exception as exc:
            if not self._blood:
                raise
            raise BloodBrowserError(f"Blood Browser page load failed: {exc}") from exc

    async def _fetch(self, url: str, proxy: str | None) -> tuple[int, str, str]:
        if self._sem is None:
            self._sem = asyncio.Semaphore(self._size)
        async with self._sem:
            entry = await self._context(proxy)
            entry[2] += 1
            page = await entry[0].new_page()
            try:
                # hard ceiling so a hung page can never hold a pool slot
                return await asyncio.wait_for(self._load(page, url), self._timeout_ms / 1000 + 10)
            except asyncio.TimeoutError:
                self.stats["timeouts"] += 1
                raise
            finally:
                entry[2] -= 1
                with suppress(Exception):
                    await page.close()

    async def _load(self, page: Any, url: str) -> tuple[int, str, str]:
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=self._timeout_ms,
                               referer="https://www.google.com/")
        if resp and resp.ok:
            # Background analytics can stay busy after the selected offer is ready.
            async def offer_ready():
                handle = await page.wait_for_function("""() => {
                    const price = document.querySelector('[itemprop="price"], [data-testid="product-price"], .a-price .a-offscreen');
                    const buy = document.querySelector('#add-to-cart-button, [data-testid="add-to-cart"], button[name="add"]');
                    return Boolean(document.readyState === 'complete' && price && /[1-9]/.test(price.content || price.textContent)
                        && buy && buy.getClientRects().length && !buy.disabled);
                }""", timeout=5000, polling=200)
                await handle.dispose()

            waits = {asyncio.create_task(offer_ready()),
                     asyncio.create_task(page.wait_for_load_state("networkidle", timeout=5000))}
            try:
                for completed in asyncio.as_completed(waits):
                    try:
                        await completed
                        break
                    except Exception:
                        continue
            finally:
                for task in waits:
                    task.cancel()
                await asyncio.gather(*waits, return_exceptions=True)
        self.stats["pages"] += 1
        return (resp.status if resp else 0), page.url, await page.content()

    async def _context(self, proxy: str | None) -> list:
        if self._browser is None or not self._browser.is_connected():
            await self._launch()
        entry = self._contexts.get(proxy)
        if entry is not None and entry[1] >= self._ppc and entry[2] == 0:
            with suppress(Exception):
                await entry[0].close()
            self.stats["contexts_recycled"] += 1
            entry = None
        if entry is None:
            ctx = await self._browser.new_context(
                locale="en-IN", viewport={"width": 1920, "height": 1080},
                **({} if self._blood else {"timezone_id": "Asia/Kolkata"}),
                screen={"width": 1920, "height": 1080}, color_scheme="dark", user_agent=self._ua,
                extra_http_headers={"Accept-Language": "en-IN,en;q=0.9"}, proxy=_proxy_option(proxy),
            )
            await ctx.route("**/*", self._route)
            entry = self._contexts[proxy] = [ctx, 0, 0]
        entry[1] += 1
        return entry

    async def _route(self, route: Any) -> None:
        req = route.request
        if req.resource_type in _SKIP_TYPES or any(t in req.url for t in _TRACKERS):
            self.stats["blocked_requests"] += 1
            await route.abort()
            return
        await guard_browser_route(route)

    async def _launch(self) -> None:
        if self._blood:
            from playwright.async_api import async_playwright
        else:
            from patchright.async_api import async_playwright

        if self._pw is None:
            self._pw = await async_playwright().start()
        args, ignore, self._ua = _stealth_settings()
        try:
            if self._blood:
                self._browser = await connect_blood(self._pw)
            else:
                self._browser = await self._pw.chromium.launch(
                    headless=True, channel="chromium", args=args, ignore_default_args=ignore)
        except BaseException:
            await self._shutdown()
            raise
        self._contexts.clear()
        self.stats["launches"] += 1

    async def _shutdown(self) -> None:
        for ctx, _, _ in list(self._contexts.values()):
            with suppress(Exception):
                await ctx.close()
        self._contexts.clear()
        with suppress(Exception):
            if self._browser is not None:
                await self._browser.close()
        with suppress(Exception):
            if self._pw is not None:
                await self._pw.stop()
        self._browser = self._pw = None

    async def close(self) -> None:
        loop, thread = self._loop, self._thread
        if loop is None:
            return
        with suppress(Exception):
            await asyncio.wait_for(asyncio.wrap_future(asyncio.run_coroutine_threadsafe(self._shutdown(), loop)), 15)
        loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(5)
        self._loop = self._thread = None
        self._sem = None

    def snapshot(self) -> dict[str, Any]:
        return {**self.stats, "size": self._size, "open_contexts": len(self._contexts),
                "running": self._browser is not None}
