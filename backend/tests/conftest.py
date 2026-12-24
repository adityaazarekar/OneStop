"""Suite-wide guards. Unit tests never touch the network: robots.txt lookups are switched off here
and tested directly against an injected fetcher in test_fetch_resilience.py."""
import openai  # noqa: F401  (loading it takes a second, which would count against the timing tests)
import pytest

import app.main  # noqa: F401  (same reason)

from app.config import settings
from app.fetch import guards


@pytest.fixture(autouse=True)
def _no_live_robots_lookup(monkeypatch):
    monkeypatch.setattr(settings, "respect_robots_txt", False)


@pytest.fixture(autouse=True)
def _no_live_store_search(monkeypatch):
    """discover_stores also searches stores' own catalogs; tests that need it call store_search/store_adapters directly."""
    from app.discovery.store_adapters import build_query_bundle
    from app.services import shopping_discovery

    async def nothing(query, pincode):
        return []

    async def nothing_adapters(payload, **_):
        return build_query_bundle(payload), [], {}

    async def no_redis():
        return None

    # The real cache would hand a second run the first run's answer
    monkeypatch.setattr(shopping_discovery, "_get_redis", no_redis)
    monkeypatch.setattr(shopping_discovery, "run_direct_store_adapters", nothing_adapters)


@pytest.fixture(autouse=True)
def _no_live_apis(monkeypatch):
    """No stock check and no LLM call leaves the machine. Tests that need an LLM reply patch `_call` themselves."""
    from app.discovery import availability, gift_cards, google
    from app.services import llm_parser, quick_commerce_engine

    async def nothing(*_, **__):
        return None

    async def offline(self, *_, **__):
        raise llm_parser.LLMParserError("unit tests are offline")

    async def no_page(url):
        return ""

    async def under_cap():
        return False

    monkeypatch.setattr(google, "_read", nothing)  # no test reads or writes the real cache
    monkeypatch.setattr(google, "_write", nothing)
    monkeypatch.setattr(google, "_over_cap", under_cap)
    monkeypatch.setattr(settings, "serper_api_key", "")  # paid: no test may spend a credit
    monkeypatch.setattr(availability, "_request", nothing)
    monkeypatch.setattr(gift_cards, "_download", no_page)
    monkeypatch.setattr(gift_cards, "_cache", {})
    monkeypatch.setattr(quick_commerce_engine, "_look_up_pincode", nothing)
    monkeypatch.setattr(llm_parser.LLMParser, "_call", offline)


@pytest.fixture(autouse=True)
def _no_live_dns(monkeypatch):
    monkeypatch.setattr(guards, "_resolve_ips", lambda host: ["93.184.216.34"])


@pytest.fixture(autouse=True)
def fetch_engine(monkeypatch):
    """The fetch engine with every tier offline and no Redis. Tests set `fetch_engine._fetchers[Tier.X]`."""
    from app.fetch import orchestrator
    from app.fetch.browser_pool import BrowserPool
    from app.fetch.domain_memory import DomainMemory
    from app.fetch.proxies import ProxyPoolManager
    from app.services import rate_guard

    async def no_redis():
        return None

    async def offline(url, proxy, kind):
        raise ConnectionError("unit tests are offline")

    monkeypatch.setattr(rate_guard, "_get_redis", no_redis)
    monkeypatch.setattr(rate_guard, "_MEMORY_CB", {})
    monkeypatch.setattr(rate_guard, "_visits", {})
    monkeypatch.setattr(rate_guard, "MIN_GAP_SECONDS", 0)
    engine = orchestrator.FetchOrchestrator(
        memory=DomainMemory(None, mean_gap_s=0), proxies=ProxyPoolManager(), browser=BrowserPool(),
        fetchers={t: offline for t in orchestrator.Tier}, cache_ttl_s=0,
    )
    monkeypatch.setattr(orchestrator, "_ORCH", engine)
    return engine
