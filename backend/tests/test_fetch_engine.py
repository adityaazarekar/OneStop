"""The in-house fetch engine: block detection, tier escalation, breaker, per-store memory, proxies, browser pool."""
import json
from types import SimpleNamespace

import pytest

from app.fetch.robots import SitePausedError
from app.fetch.orchestrator import Tier
from app.fetch.proxies import ProxyPoolManager
from app.fetch.validator import Outcome, validate

URL = "https://shop.example.in/p/phone-x1"
REAL = "<html><body><h1>Phone X1</h1>" + "<p>specs</p>" * 100 + "</body></html>"


def answer(status, body="", calls=None, retry_after=None):
    async def fetcher(url, proxy, kind):
        if calls is not None:
            calls.append((url, proxy))
        return status, url, body, retry_after
    return fetcher


@pytest.mark.parametrize("status,body,url,expected", [
    (200, REAL, URL, Outcome.SUCCESS),
    (429, "", URL, Outcome.RATE_LIMITED),
    (403, "", URL, Outcome.SOFT_BAN),
    (503, "<title>Just a moment...</title>", URL, Outcome.CHALLENGE_REQUIRED),
    (200, "<html>tiny</html>", URL, Outcome.PARSE_EMPTY),
    (200, "<html><body>Enter the characters you see below" + "x" * 900, URL, Outcome.CHALLENGE_REQUIRED),
    (200, "<html><head><title>Access Denied</title></head>" + "x" * 900, URL, Outcome.SOFT_BAN),
    (200, "<html><head><title>Sign in</title></head>" + "x" * 900, URL, Outcome.SOFT_BAN),
    (200, "<html>" + "x" * 900 + "please solve this captcha</html>", URL, Outcome.CHALLENGE_REQUIRED),
    (200, "<html>" + "x" * 130_000 + "captcha</html>", URL, Outcome.SUCCESS),  # big JS bundles mention captcha
    (200, REAL, "https://www.amazon.in/dp/B0TEST1234", Outcome.SOFT_BAN),  # Amazon page without its title
    (0, "", URL, Outcome.NETWORK_ERROR),
], ids=lambda v: v.value if isinstance(v, Outcome) else str(v)[:20])
def test_soft_bans_are_caught_even_with_status_200(status, body, url, expected):
    assert validate(status, body, url) is expected


def test_json_endpoints_are_checked_as_json():
    assert validate(200, '{"a": 1}', URL, kind="json") is Outcome.SUCCESS
    assert validate(200, "<html>not json</html>", URL, kind="json") is Outcome.PARSE_EMPTY


@pytest.mark.asyncio
async def test_escalates_only_past_failing_tiers_then_remembers_the_winner(fetch_engine):
    calls = {t: [] for t in Tier}
    fetch_engine._fetchers.update({Tier.HTTP: answer(500, calls=calls[Tier.HTTP]),
                                   Tier.SESSION: answer(200, REAL, calls=calls[Tier.SESSION]),
                                   Tier.BROWSER: answer(200, REAL, calls=calls[Tier.BROWSER])})
    page = await fetch_engine.fetch(URL)
    assert page.ok and page.tier is Tier.SESSION and not calls[Tier.BROWSER]
    await fetch_engine.confirm(page)

    page2 = await fetch_engine.fetch(URL.replace("x1", "x2"))
    assert page2.tier is Tier.SESSION and len(calls[Tier.HTTP]) == 1  # the store now starts at its winning tier
    stats = await fetch_engine.memory.snapshot()
    assert stats["shop.example.in"]["http"]["network_error"] == 1 and stats["shop.example.in"]["http"]["escalated"] == 1


@pytest.mark.asyncio
async def test_remembered_tier_is_forgotten_after_a_while(fetch_engine, monkeypatch):
    from app.fetch import domain_memory

    await fetch_engine.memory.remember_tier("shop.example.in", Tier.BROWSER)
    assert await fetch_engine.memory.remembered_tier("shop.example.in") == Tier.BROWSER
    monkeypatch.setattr(domain_memory, "TIER_MEMORY_TTL_S", -1)
    assert await fetch_engine.memory.remembered_tier("shop.example.in") is None


@pytest.mark.asyncio
async def test_unparsed_page_goes_to_the_browser_not_the_session(fetch_engine):
    calls = []
    fetch_engine._fetchers.update({Tier.SESSION: answer(200, REAL, calls=calls), Tier.BROWSER: answer(200, REAL)})
    page = await fetch_engine.fetch(URL, after=Tier.HTTP)
    assert page.tier is Tier.BROWSER and not calls


@pytest.mark.asyncio
async def test_rate_limit_trips_the_breaker_and_stops(fetch_engine):
    calls = []
    fetch_engine._fetchers.update({Tier.HTTP: answer(429, calls=calls, retry_after="120"),
                                   Tier.SESSION: answer(200, REAL, calls=calls)})
    page = await fetch_engine.fetch(URL)
    assert page.outcome is Outcome.RATE_LIMITED and len(calls) == 1
    with pytest.raises(SitePausedError):
        await fetch_engine.fetch(URL)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_one_refusal_and_the_store_is_left_alone(fetch_engine):
    calls = []
    for t in (Tier.HTTP, Tier.SESSION, Tier.BROWSER):
        fetch_engine._fetchers[t] = answer(403, calls=calls)
    page = await fetch_engine.fetch(URL)
    assert page.failure == "blocked:403" and len(calls) == 1  # no second try as another browser
    with pytest.raises(SitePausedError):
        await fetch_engine.fetch(URL)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_a_refusal_is_not_retried_through_a_proxy(fetch_engine):
    fetch_engine.proxies = ProxyPoolManager({"datacenter": ["http://u:p@10.9.9.9:8000"]})
    seen = []

    async def http(url, proxy, kind):
        seen.append(proxy)
        return (403, url, "", None) if proxy is None else (200, url, REAL, None)

    fetch_engine._fetchers[Tier.HTTP] = http
    page = await fetch_engine.fetch(URL)
    assert not page.ok and seen == [None]
    assert fetch_engine.proxies.candidates("shop.example.in", "http") == ["http://u:p@10.9.9.9:8000"]
    snap = fetch_engine.proxies.snapshot()
    assert "u:p" not in json.dumps(snap) and snap["direct"]["cooling_down_for"] == ["shop.example.in/http"]


def test_sticky_session_keeps_its_proxy_until_blocked():
    pm = ProxyPoolManager({"datacenter": ["http://10.0.0.1:1"], "residential": ["http://10.0.0.2:2"]})
    first = pm.candidates("s.in", "session", sticky_key="s.in")[0]
    assert pm.candidates("s.in", "session", sticky_key="s.in")[0] == first
    pm.report(first, "s.in", "session", Outcome.SOFT_BAN)
    assert pm.candidates("s.in", "session", sticky_key="s.in")[0] != first


def test_proxy_pools_load_from_settings(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "proxy_pools_json", '{"residential": ["http://10.0.0.3:3"], "bogus": ["x"]}')
    monkeypatch.setattr(settings, "scraper_proxy_url", "")
    assert ProxyPoolManager.from_settings().candidates("s.in", "http") == [None, "http://10.0.0.3:3"]


@pytest.mark.asyncio
async def test_parser_drift_is_counted(fetch_engine):
    from app.services.universal_scraper import extract_from_url

    fetch_engine._fetchers.update({Tier.HTTP: answer(200, REAL), Tier.BROWSER: answer(200, REAL)})
    assert await extract_from_url(URL) == (None, "extraction_failed")
    stats = (await fetch_engine.memory.snapshot())["shop.example.in"]
    assert stats["browser"]["parser_drift"] == 1 and stats["http"]["extract_failed"] == 1


def test_embedded_next_data_is_read_before_the_dom():
    from app.services.universal_scraper import parse_html_to_payload

    state = {"props": {"pageProps": {"product": {"name": "Acme Kettle 1.5 L", "brand": "Acme",
                                                 "sellingPrice": 1299, "mrp": 1999}}}}
    html = (f'<html><head><script id="__NEXT_DATA__" type="application/json">{json.dumps(state)}</script></head>'
            "<body><h1>Acme Kettle 1.5 L</h1><span>₹1,299</span><button>Add to Cart</button>"
            + "<p>x</p>" * 50 + "</body></html>")
    p = parse_html_to_payload(html, "https://kettles.example.in/p/acme-kettle")
    assert p.listed_price == 1299.0 and p.mrp == 1999.0


@pytest.mark.asyncio
async def test_browser_skips_images_and_trackers_and_guards_the_rest(monkeypatch):
    from app.fetch import browser_pool

    guarded = []

    async def guard(route):
        guarded.append(route.request.url)

    monkeypatch.setattr(browser_pool, "guard_browser_route", guard)
    pool = browser_pool.BrowserPool()

    def route(url, kind):
        r = SimpleNamespace(request=SimpleNamespace(url=url, resource_type=kind), aborted=False)

        async def abort():
            r.aborted = True
        r.abort = abort
        return r

    img, tracker, page = (route("https://cdn.x.in/a.jpg", "image"),
                          route("https://www.google-analytics.com/collect", "xhr"), route(URL, "document"))
    for r in (img, tracker, page):
        await pool._route(r)
    assert img.aborted and tracker.aborted and not page.aborted and guarded == [URL]
    assert pool.stats["blocked_requests"] == 2


@pytest.mark.asyncio
async def test_requests_to_one_store_are_spaced(monkeypatch):
    from app.fetch import domain_memory

    slept = []

    async def fake_sleep(s):
        slept.append(s)

    monkeypatch.setattr(domain_memory.asyncio, "sleep", fake_sleep)
    mem = domain_memory.DomainMemory(None, mean_gap_s=1.5, clock=lambda: 100.0)
    for _ in range(3):
        async with mem.slot("shop.example.in"):
            pass
    assert len(slept) == 2 and all(0.5 <= s <= 8.0 for s in slept) and slept[1] > slept[0]
