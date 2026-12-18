"""Fixes for the Phase 0 review findings. No network, no database."""
import uuid
from types import SimpleNamespace

import pytest

from app.schemas.extraction import ClientPayload, ListingSnapshot
from app.services.product_matcher import extract_variant_specs_from_title, match_or_create
from app.services.store_ranker import rank_stores_fairly


# ── Finding 1: title merge and listings saved before the change ──


class _Catalog:
    """Fake session holding one saved product (and optionally one saved listing)."""

    def __init__(self, title, specs, listing=None):
        self.product = SimpleNamespace(id=uuid.uuid4(), brand="Apple", model_name=title, category="phone",
                                       variant_specs=specs, mpn_or_ean=None)
        self.listing = listing

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        if "similarity(" in sql:
            row = {"id": self.product.id, "brand": "Apple", "model_name": self.product.model_name,
                   "mpn_or_ean": None, "variant_specs": self.product.variant_specs, "category": "phone", "sim": 0.9}
            return SimpleNamespace(mappings=lambda: [row])
        found = self.listing if "FROM retailer_listings" in sql else (
            self.product if "FROM canonical_products" in sql else None)
        return SimpleNamespace(scalar_one=lambda: found, scalar_one_or_none=lambda: found)

    def add(self, obj):
        pass

    async def flush(self):
        pass


async def _merges(saved_title, saved_specs, new_title, new_specs):
    # Saved rows hold what the matcher itself read from their title, plus the page's specs.
    session = _Catalog(saved_title, {**extract_variant_specs_from_title(saved_title), **saved_specs})
    payload = ClientPayload(retailer="croma", url="https://www.croma.com/p/1", title=new_title, listed_price=1000,
                            variant_specs=new_specs)
    product, _, _ = await match_or_create(session, payload, None)
    return product.id == session.product.id


BASE = {"storage_gb": 256, "color": "Silver"}


@pytest.mark.asyncio
@pytest.mark.parametrize("saved,new", [
    ("Apple iPhone 17 Pro 256GB Silver", "Apple iPhone 17 Pro Max 256GB Silver"),
    ("Apple iPhone 17 Pro Max 256GB Silver", "Apple iPhone 17 Pro 256GB Silver"),
    ("Samsung Galaxy S24 256GB Silver", "Samsung Galaxy S24+ 256GB Silver"),
    ("Apple iPhone 17 256GB Silver", "Apple iPhone 17 256GB Silver Case"),
    ("Samsung Galaxy S24 256GB Silver", "Samsung Galaxy S24 FE 256GB Silver"),
    ("Sony WH-1000XM4 Headphones", "Sony WH-1000XM5 Headphones"),
])
async def test_different_words_never_merge(saved, new):
    assert not await _merges(saved, dict(BASE), new, dict(BASE))


@pytest.mark.asyncio
@pytest.mark.parametrize("key,a,b", [
    ("storage_gb", 256, 512), ("ram_gb", 8, 12), ("size", "UK 8", "UK 9"), ("color", "Silver", "Blue"),
    ("pack_quantity", 1, 2), ("storage_gb", 256, None), ("ram_gb", None, 8), ("size", "UK 8", None),
    ("color", None, "Blue"), ("pack_quantity", None, 2),
])
async def test_conflicting_or_one_sided_attribute_never_merges(key, a, b):
    title = "Acme Runner Edition"
    saved = {key: a} if a is not None else {}
    new = {key: b} if b is not None else {}
    assert not await _merges(title, saved, title, new)


@pytest.mark.asyncio
async def test_same_words_and_attributes_merge_across_spacing_and_case():
    assert await _merges("Apple iPhone 17 Pro (256 GB, Silver)", dict(BASE),
                         "apple iphone 17 pro 256GB silver", dict(BASE))


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_title,expected", [
    ("Apple iPhone 17 Pro 256GB Silver", 1.0),
    ("Apple iPhone 17 Pro Max 256GB Silver", 0.0),
])
async def test_reopening_a_saved_sku_only_reconfirms_a_matching_product(saved_title, expected):
    listing = SimpleNamespace(canonical_product_id=None, match_confidence=0.0, listing_url="", current_listed_price=1,
                              current_mrp=None, in_stock=True, seller_name=None, seller_rating=None,
                              last_checked_at=None)
    session = _Catalog(saved_title, dict(BASE), listing)
    listing.canonical_product_id = session.product.id
    payload = ClientPayload(retailer="croma", sku="SKU123", url="https://www.croma.com/p/1", listed_price=1000,
                            title="Apple iPhone 17 Pro 256GB Silver", variant_specs=dict(BASE))
    _, _, confidence = await match_or_create(session, payload, None)
    assert confidence == expected


def test_unconfirmed_current_listing_cannot_win():
    snap = ListingSnapshot(retailer="croma", listing_url="https://www.croma.com/p/1", listed_price=1000,
                           match_confidence=0.99)
    rows = rank_stores_fairly(
        current_retailer="croma", current_listed_price=1000, current_checkout_cash_price=1000,
        current_best_user_card_net_price=1000, current_url="https://www.croma.com/p/1", current_seller=None,
        current_peace_of_mind=None, competitors=[], existing_listings=[snap], current_confirmed=False,
    )
    assert rows[0].store_bucket == "unverified"
    assert not any(r.is_overall_winner for r in rows)


def test_migration_unverifies_saved_listings_and_can_be_undone(monkeypatch):
    import importlib.util
    import sqlite3
    from pathlib import Path

    path = Path(__file__).parents[1] / "alembic" / "versions" / "008_unverify_legacy_listings.py"
    spec = importlib.util.spec_from_file_location("m008", path)
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE retailer_listings (id INTEGER, match_confidence FLOAT)")
    db.executemany("INSERT INTO retailer_listings VALUES (?, ?)", [(1, 1.0), (2, 0.7), (3, None)])
    db.execute("CREATE TABLE bank_offer_rules (id INTEGER)")
    monkeypatch.setattr(mig.op, "drop_table", lambda t: db.execute(f"DROP TABLE {t}"))
    monkeypatch.setattr(mig.op, "add_column", lambda t, c: db.execute(f"ALTER TABLE {t} ADD COLUMN {c.name} FLOAT"))
    monkeypatch.setattr(mig.op, "drop_column", lambda t, c: db.execute(f"ALTER TABLE {t} DROP COLUMN {c}"))
    monkeypatch.setattr(mig.op, "execute", db.execute)

    def read():
        return [r[0] for r in db.execute("SELECT match_confidence FROM retailer_listings ORDER BY id")]

    mig.upgrade()
    assert read() == [0.0, 0.0, 0.0]
    mig.downgrade()
    assert read() == [1.0, 0.7, None]


# ── Finding 2: nothing about trust, warranty, returns, delivery or fees is made up ──


@pytest.mark.asyncio
async def test_trust_score_is_empty_without_evidence():
    from app.services.seller_forensics import compute_trust_score

    class NoSellers:
        async def execute(self, _stmt):
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))

    report = await compute_trust_score(NoSellers(), seller_name="Some Seller", retailer="croma")
    assert report.trust_score is None
    rated = await compute_trust_score(NoSellers(), seller_name="Some Seller", retailer="croma", seller_rating=4.6)
    assert rated.trust_score is not None


def test_seller_report_without_ratings_states_nothing():
    from app.schemas.extraction import DynamicSellerInfo
    from app.services.seller_forensics import analyze_dynamic_sellers

    report = analyze_dynamic_sellers(
        sellers=[DynamicSellerInfo(seller_name="Acme Retail", price=100)], review_signals=None,
        retailer="croma", current_price=100, current_mrp=None,
    )
    item = report.sellers[0]
    assert (item.peace_of_mind_score, item.verdict) == (None, "Not enough data")
    assert item.return_policy == "Not stated" and "warranty" not in item.risk_assessment.lower()
    empty = analyze_dynamic_sellers(sellers=[], review_signals=None, retailer="croma", current_price=100,
                                    current_mrp=None)
    assert empty.sellers == [] and empty.recommended_seller == ""


def test_quick_commerce_adds_only_stated_fees_and_no_default_eta():
    from app.services.quick_commerce_engine import build_qc_quote_from_payload, compute_qc_checkout_payable

    assert compute_qc_checkout_payable("blinkit", 120.0) == (0.0, 0.0, 0.0, 0.0, 120.0)
    quote = build_qc_quote_from_payload(ClientPayload(retailer="blinkit", url="https://blinkit.com/p/1",
                                                      title="Milk 1 L", listed_price=70), pincode="411001")
    assert (quote.eta_minutes_label, quote.total_payable_inr) == ("Delivery not stated", 70.0)


def test_unknown_seller_is_not_called_official():
    from app.services.product_matcher import sanitize_seller_name

    assert sanitize_seller_name(None, "https://www.nike.com/in/t/x", "nike_official") is None
    assert sanitize_seller_name(None, "https://smallshop.in/p/x", "generic") is None


def test_no_default_claims_remain_in_the_source():
    import re
    from pathlib import Path

    root = Path(__file__).parents[2]
    banned = re.compile(
        r"""Manufacturer Warranty|brand warranty|Standard (Platform )?Replacement|7-14 Days|7-Day Replacement|"""
        r"""["']7 Days Replacement|Official (/ [A-Za-z]+ )?(Seller|Partner|Listing)|Official Direct Store|"""
        r"""["']Official / Direct|["']Verified Store["']|["']1[02] mins["']|["']2-4 days["']|"""
        r"""default_(eta|handling_fee)|small_cart_(fee|threshold)["']|trust_score (or|=) *[0-9]|"""
        r"""else 70\b|listed_price \* 0\.08|10-min(?!ute| Quick)"""
    )
    files = [p for d, ext in (("backend/app", "*.py"), ("frontend/src", "*.ts*"), ("extension", "*.js"))
             for p in (root / d).rglob(ext)]
    hits = []
    for path in files:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = re.split(r"\s#\s|^\s*#|\s//\s|^\s*//", line)[0]
            if banned.search(code):
                hits.append(f"{path.relative_to(root)}:{number}: {code.strip()[:90]}")
    assert not hits, "\n".join(hits)


# ── Finding 3: stores the server must not read are offered as "open to confirm" ──


@pytest.mark.asyncio
async def test_amazon_and_flipkart_hits_become_unpriced_confirm_links(monkeypatch):
    from app.services import shopping_discovery as sd

    title = "Apple iPhone 17 Pro 256GB Silver"
    hits = [{"url": "https://www.amazon.in/dp/B0ABCDEFGH", "title": title, "price": 1.0},
            {"url": "https://www.flipkart.com/apple-iphone-17-pro/p/itm123", "title": title}]
    fetched, events = [], []

    async def nothing(*a, **k):
        return None

    async def searx(*a, **k):
        return hits

    async def empty(*a, **k):
        return []

    async def extract(url, **k):
        fetched.append(url)
        return None, "no_price"

    async def progress(event, data):
        events.append((event, data))

    monkeypatch.setattr(sd, "_get_redis", nothing)
    monkeypatch.setattr(sd, "refresh_snapshot", nothing)
    monkeypatch.setattr(sd, "_query_searxng", searx)
    monkeypatch.setattr(sd, "_query_serper_organic", empty)
    monkeypatch.setattr(sd, "extract_from_url", extract)

    response = await sd.discover_stores(
        ClientPayload(retailer="croma", url="https://www.croma.com/p/1", title=title, listed_price=100000),
        progress_callback=progress,
    )

    assert fetched == [] and response.quotes == []
    assert {link.url for link in response.confirm_links} == {h["url"] for h in hits}
    assert all("price" not in link.model_dump() for link in response.confirm_links)
    assert sum(1 for e, _ in events if e == "confirm_link") == 2
    assert all(d["price"] is None for e, d in events if e == "store_done")


# ── Finding 4: no fetcher follows a redirect before checking it ──

PRIVATE = "http://127.0.0.1:6379/"
PUBLIC = "https://store.example.com/p/1"


class _Site:
    """A public page that redirects to a private address. Records every URL actually requested."""

    def __init__(self):
        self.requested = []

    def get(self, url, follows):
        self.requested.append(url)
        if url != PUBLIC:
            return SimpleNamespace(status=200, status_code=200, headers={}, url=url, text="private", html_content="private")
        if follows:  # a real client would now request the target itself
            return self.get(PRIVATE, follows)
        return SimpleNamespace(status=302, status_code=302, headers={"location": PRIVATE}, url=url, text="",
                               html_content="")


def _curl_session(site):
    class Session:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, **kw):
            return site.get(url, kw.get("allow_redirects", True))

    return Session


@pytest.mark.asyncio
async def test_local_provider_checks_each_redirect(monkeypatch):
    from app.fetch.providers import LocalProvider

    site = _Site()
    monkeypatch.setattr("curl_cffi.requests.AsyncSession", _curl_session(site))
    result = await LocalProvider().fetch(PUBLIC)
    assert PRIVATE not in site.requested and site.requested == [PUBLIC]
    assert result.html is None and result.error.startswith("refused:")


@pytest.mark.asyncio
async def test_base_scraper_checks_each_redirect(monkeypatch):
    from app.fetch.guards import ServerFetchRefused
    from app.scrapers import base_scraper
    from app.scrapers.generic import GenericScraper

    site = _Site()
    scraper = GenericScraper()

    async def session(*a, **k):
        return _curl_session(site)()

    async def no_wait(*a, **k):
        return None

    async def no_redis():
        raise ConnectionError

    monkeypatch.setattr(base_scraper, "get_redis", no_redis)
    monkeypatch.setattr(base_scraper, "acquire_domain_rate_limit", no_wait)
    monkeypatch.setattr(base_scraper.settings, "scraper_mode", "live")
    monkeypatch.setattr(scraper, "_get_or_create_session", session)
    with pytest.raises(ServerFetchRefused):
        await scraper._fetch_curl_cffi(PUBLIC, impersonate="chrome")
    assert site.requested == [PUBLIC]


@pytest.mark.parametrize("fetch", ["tier0", "tier1", "terms"])
def test_scrapling_fetches_check_each_redirect(monkeypatch, fetch):
    from scrapling.fetchers import Fetcher

    from app.services import live_terms_engine, universal_scraper

    site = _Site()
    monkeypatch.setattr(Fetcher, "get", lambda url, **kw: site.get(url, kw.get("follow_redirects", True) is not False))
    call = {"tier0": universal_scraper._tier0_json_sync, "tier1": universal_scraper._tier1_fetch_sync,
            "terms": live_terms_engine._fast_http_tc_text_sync}[fetch]
    result = call(PUBLIC)
    assert site.requested == [PUBLIC]
    assert "private" not in str(result)


class _Route:
    def __init__(self, url, site, navigation=True):
        self.request = SimpleNamespace(url=url, is_navigation_request=lambda: navigation)
        self.site, self.outcome = site, None

    async def fetch(self, url, max_redirects):
        return self.site.get(url, max_redirects != 0)

    async def fulfill(self, response):
        self.outcome = "fulfilled"

    async def continue_(self):
        self.outcome = "continued"

    async def abort(self):
        self.outcome = "aborted"


class _SyncRoute(_Route):
    def fetch(self, url, max_redirects):
        return self.site.get(url, max_redirects != 0)

    def fulfill(self, response):
        self.outcome = "fulfilled"

    def continue_(self):
        self.outcome = "continued"

    def abort(self):
        self.outcome = "aborted"


@pytest.mark.asyncio
@pytest.mark.parametrize("url,navigation,outcome", [
    (PUBLIC, True, "aborted"), (PRIVATE, False, "aborted"), ("https://cdn.example.com/a.js", False, "continued"),
    ("data:text/plain,x", False, "continued"),
])
async def test_browser_requests_are_checked(url, navigation, outcome):
    from app.fetch.guards import guard_browser_route, guard_browser_route_sync

    site = _Site()
    route, sync_route = _Route(url, site, navigation), _SyncRoute(url, site, navigation)
    await guard_browser_route(route)
    guard_browser_route_sync(sync_route)
    assert (route.outcome, sync_route.outcome) == (outcome, outcome)
    assert PRIVATE not in site.requested


@pytest.mark.asyncio
async def test_every_browser_fetch_installs_the_guard(monkeypatch):
    import crawl4ai
    import playwright.async_api
    import scrapling.fetchers

    from app.fetch import guards
    from app.scrapers.generic import GenericScraper
    from app.services import live_terms_engine, universal_scraper

    installed = {}

    class Stop(Exception):
        pass

    class Context:
        async def route(self, pattern, handler):
            installed["playwright"] = handler

        async def new_page(self):
            raise Stop

    class Browser:
        async def new_context(self, **k):
            return Context()

        async def close(self):
            pass

    class Playwright:
        async def __aenter__(self):
            async def launch(**k):
                return Browser()

            return SimpleNamespace(chromium=SimpleNamespace(launch=launch))

        async def __aexit__(self, *a):
            return False

    class Session:
        def __init__(self, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def fetch(self, url, **kw):
            page = SimpleNamespace(route=lambda pattern, handler: installed.__setitem__("stealth", handler))
            kw["page_setup"](page)
            return SimpleNamespace(status=200, url=url, html_content="")

    class Crawler:
        def __init__(self, **k):
            self.crawler_strategy = SimpleNamespace(set_hook=lambda name, fn: installed.__setitem__(name, fn))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def arun(self, **k):
            return None

    monkeypatch.setattr(playwright.async_api, "async_playwright", Playwright)
    monkeypatch.setattr(scrapling.fetchers, "StealthySession", Session)
    monkeypatch.setattr(crawl4ai, "AsyncWebCrawler", Crawler)
    monkeypatch.setattr(live_terms_engine, "_fast_http_tc_text_sync", lambda *a, **k: "")

    with pytest.raises(Stop):
        await GenericScraper()._fetch_playwright(PUBLIC)
    await universal_scraper._tier2_stealthy_fetch(PUBLIC)
    await live_terms_engine._crawl_fit_markdown(PUBLIC)

    assert installed["playwright"] is guards.guard_browser_route
    assert installed["stealth"] is guards.guard_browser_route_sync

    async def route(pattern, handler):
        installed["crawl4ai"] = handler

    await installed["on_page_context_created"](object(), context=SimpleNamespace(route=route))
    assert installed["crawl4ai"] is guards.guard_browser_route


# ── Finding 5: nothing a model reads changes a price until the user approves it (no approval screen yet) ──

OFFER = "HDFC Bank: flat Rs 1,500 off on orders above Rs 5,000"


@pytest.mark.asyncio
async def test_bank_offers_are_never_read_by_a_model(monkeypatch):
    from app.config import settings
    from app.services import llm_parser

    parser = llm_parser.LLMParser(redis_client=None)
    asked = []

    async def fake_call(*a, **k):
        asked.append(a)
        return llm_parser.BankOfferRuleList(offers=[llm_parser.BankOfferRule(bank_name="HDFC", discount_flat=5000)])

    async def cached(*a, **k):
        return await fake_call()

    monkeypatch.setattr(settings, "openrouter_api_key", "test-key")
    monkeypatch.setattr(parser, "_client", object())
    monkeypatch.setattr(parser, "_call", fake_call)
    monkeypatch.setattr(parser, "_get_cached", cached)
    offers = await parser.parse_bank_offers([OFFER])
    assert asked == []
    assert [o.discount_flat for o in offers] == [o.discount_flat for o in llm_parser._deterministic_bank_offers([OFFER])]


@pytest.mark.asyncio
async def test_card_terms_are_never_read_by_a_model(monkeypatch):
    import instructor

    from app.config import settings
    from app.services import live_terms_engine as lte

    built = []
    monkeypatch.setattr(settings, "openrouter_api_key", "test-key")
    monkeypatch.setattr(instructor, "from_openai", lambda *a, **k: built.append(1))

    async def urls(*a, **k):
        return ["https://bank.example.com/terms"]

    async def page(*a, **k):
        return "Cardholders may receive benefits as the bank decides from time to time. " * 5

    async def no_redis():
        return None

    monkeypatch.setattr(lte, "_discover_tc_urls", urls)
    monkeypatch.setattr(lte, "_crawl_fit_markdown", page)
    monkeypatch.setattr(lte, "_get_redis", no_redis)
    rule = await lte.get_or_verify_rule(route_kind="card", method_name="HDFC Millennia", method_type="credit_card",
                                        retailer="croma", search_query="x")
    assert built == []
    assert rule.verification_status == "no_verified_offer" and rule.instant_discount_inr == 0


def test_card_terms_cached_before_this_change_are_not_reused():
    from app.services.live_terms_engine import _route_cache_key

    import hashlib

    old = "tc_cache:" + hashlib.sha256(b"v2|card|hdfc millennia|croma").hexdigest()
    assert _route_cache_key("card", "HDFC Millennia", "croma") != old


@pytest.mark.asyncio
async def test_stored_graph_rules_of_unknown_origin_are_ignored(monkeypatch):
    import uuid
    from datetime import datetime, timezone

    from app.services import kg_service

    class Session:
        async def execute(self, *a, **k):
            return SimpleNamespace(scalar_one_or_none=lambda: SimpleNamespace(id=uuid.uuid4()))

    def edge(**extra):
        return SimpleNamespace(relation="EARNS_ON", last_verified_at=datetime.now(timezone.utc), source_url=None,
                               attributes_json={"instant_discount_inr": 5000, "verification_status": "live_tc_verified",
                                                **extra})

    async def load(edges):
        async def active(*a, **k):
            return edges

        monkeypatch.setattr(kg_service, "query_active_edges", active)
        return await kg_service.load_verified_rule_from_kg(Session(), method_name="HDFC", method_type="credit_card",
                                                           retailer="croma")

    assert await load([edge()]) is None
    assert (await load([edge(read_by="rules")])).instant_discount_inr == 5000


def test_migration_sets_aside_saved_offers_and_can_be_undone(monkeypatch):
    import importlib.util
    import sqlite3
    from pathlib import Path

    path = Path(__file__).parents[1] / "alembic" / "versions" / "008_unverify_legacy_listings.py"
    spec = importlib.util.spec_from_file_location("m008b", path)
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE retailer_listings (id INTEGER, match_confidence FLOAT)")
    db.execute("CREATE TABLE bank_offer_rules (id INTEGER, discount_flat FLOAT)")
    db.execute("INSERT INTO bank_offer_rules VALUES (1, 5000)")
    monkeypatch.setattr(mig.op, "add_column", lambda t, c: db.execute(f"ALTER TABLE {t} ADD COLUMN {c.name} FLOAT"))
    monkeypatch.setattr(mig.op, "drop_column", lambda t, c: db.execute(f"ALTER TABLE {t} DROP COLUMN {c}"))
    monkeypatch.setattr(mig.op, "drop_table", lambda t: db.execute(f"DROP TABLE {t}"))
    monkeypatch.setattr(mig.op, "execute", db.execute)

    def read():
        return db.execute("SELECT id, discount_flat FROM bank_offer_rules").fetchall()

    mig.upgrade()
    assert read() == []
    mig.downgrade()
    assert read() == [(1, 5000.0)]


# ── Finding 8: every fetcher itself refuses a refused address, without sending a request ──

REFUSED = ["https://www.amazon.in/dp/B0TEST", "https://www.flipkart.com/p/x", "http://127.0.0.1:6379/",
           "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd",
           "https://amzn.in/d/abc", "https://fkrt.it/abc"]


@pytest.fixture
def network(monkeypatch):
    """Record every attempt to reach the network through any client the fetchers use."""
    import crawl4ai
    import curl_cffi.requests
    import httpx
    import playwright.async_api
    import scrapling.fetchers

    sent = []

    def sends(name):
        def record(*a, **k):
            sent.append(name)
            raise AssertionError(f"{name} reached the network")

        return record

    for target, attr in [(scrapling.fetchers.Fetcher, "get"), (scrapling.fetchers, "StealthySession"),
                         (crawl4ai, "AsyncWebCrawler"), (playwright.async_api, "async_playwright"),
                         (curl_cffi.requests, "AsyncSession")]:
        monkeypatch.setattr(target, attr, sends(attr))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", sends("httpx-async"))
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", sends("httpx"))
    return sent


@pytest.mark.asyncio
@pytest.mark.parametrize("url", REFUSED)
async def test_every_fetcher_refuses(network, monkeypatch, url):
    from app.fetch import robots
    from app.fetch.alterlab import AlterLabProvider
    from app.fetch.guards import ServerFetchRefused
    from app.fetch.providers import LocalProvider
    from app.fetch.stores import InMemoryUsageStore
    from app.scrapers import base_scraper
    from app.scrapers.generic import GenericScraper
    from app.services import live_terms_engine, universal_scraper

    async def no_redis():
        raise ConnectionError

    monkeypatch.setattr(base_scraper, "get_redis", no_redis)
    monkeypatch.setattr(base_scraper.settings, "scraper_mode", "live")

    local = await LocalProvider().fetch(url)
    assert local.html is None and local.error.startswith("refused:")
    paid = await AlterLabProvider(InMemoryUsageStore(), api_key="k", enabled=True).fetch(url)
    assert paid.html is None and paid.error.startswith("refused:")
    with pytest.raises(ServerFetchRefused):
        await GenericScraper().fetch_page(url)
    assert universal_scraper._tier0_json_sync(url) == (0, None)
    assert universal_scraper._tier1_fetch_sync(url)[2] == ""
    assert (await universal_scraper._tier2_stealthy_fetch(url))[2] == ""
    assert (await universal_scraper.extract_from_url(url))[0] is None
    assert live_terms_engine._fast_http_tc_text_sync(url) == ""
    assert await live_terms_engine._crawl_fit_markdown(url) == ""
    with pytest.raises(Exception):
        await robots._default_fetcher(url)
    assert network == []


@pytest.mark.asyncio
async def test_discovery_searches_google_organic_for_store_pages(monkeypatch):
    """SearXNG's engines get suspended and Serper /shopping gives google.com links, so neither names a store page.
    Organic results do. The query keeps the variant, and the credit cap holds."""
    import httpx
    from app.services import shopping_discovery as sd

    sent = []

    class Resp:
        status_code = 200

        def json(self):
            return {"organic": [
                {"link": "https://www.croma.com/samsung-galaxy-s24-5g-8gb-ram-256gb-onyx-black-/p/303849", "title": "Buy SAMSUNG Galaxy S24", "snippet": "₹74,999"},
                {"link": "https://www.sathyamobiles.com/product/samsung-galaxy-s24-256gb", "title": "Galaxy S24 256GB"},
            ]}

    async def post(self, url, **kw):
        sent.append((url, kw["json"]["q"]))
        return Resp()

    monkeypatch.setattr(sd.settings, "serper_api_key", "k")
    monkeypatch.setattr(sd.settings, "max_serper_credits_per_product", 2)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    p = ClientPayload(retailer="croma", url="https://www.croma.com/x/p/1", listed_price=74999,
                      title="Samsung Galaxy S24 5G (Onyx Black, 8GB RAM, 256GB Storage)")
    hits = await sd._query_serper_organic(p, "Samsung Galaxy S24 5G")
    assert {u for u, _ in sent} == {"https://google.serper.dev/search"} and len(sent) == 2
    assert any("256GB" in q for _, q in sent)
    assert [h["source"] for h in hits] == ["serper"] * 2 and hits[0]["url"].startswith("https://www.croma.com/")
