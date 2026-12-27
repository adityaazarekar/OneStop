"""
Universal Multi-Store Shopping Discovery Engine.

1. Queries self-hosted SearXNG (`/search?format=json`) + optional Serper Google Shopping API
   for normalized `Brand + Model + Exact Variant`.
2. Discovers matching listings across Indian & global stores (Amazon.in, Flipkart, Croma,
   Reliance Digital, Vijay Sales, Tata CLiQ, JioMart, Myntra, Ajio, Nykaa, official brand
   stores like LG/Samsung/Apple/Nike India, and smaller verified merchants).
3. Extracts structured live prices via `universal_scraper.extract_from_url` (respecting
   per-domain rate limits & 30-min circuit breaker), filters accessories & mismatched
   variants via RapidFuzz in `product_matcher.score_candidate_match`.
4. Caches results in Redis for 6 hours (`discover:{sha256}`).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import replace
from typing import Any
from urllib.parse import urlparse

import httpx
import redis.asyncio as aioredis

from app.config import settings
from app.discovery.google import STORE_LABELS, ask_google, compact, compares_prices, page_photos, read_shopping, same_shop
from app.discovery.domain_reputation import learned_status, refresh_snapshot
from app.discovery.quick_stores import added_words
from app.fetch.guards import is_shopper_only
from app.fetch.orchestrator import want_fresh
from app.matching.model_codes import codes_from_short_form, relation
from app.discovery.store_adapters import (
    AdapterOutcome,
    QueryBundle,
    build_query_bundle,
    run_direct_store_adapters,
)
from app.discovery.availability import Availability, check_availability

from app.discovery.variant_switch import pick_variant
from app.discovery.versions import apply, choose, named_lists, other_version, same_series
from app.matching.live_gate import USED_GOODS_SELLERS, gate_live_candidate, shopper_specs, title_variant_alignment
from app.matching.spec_builder import build_variant_spec
from app.matching.variant_comparison import BIG_SCREEN_INCHES, _extract_marketing_colour, compare_normalized_listings
from app.matching.shadow import log_shadow_decision
from app.matching import photos
from app.schemas.extraction import (
    ProductCard,
    ClientPayload,
    CompetitorQuote,
    ConfirmLink,
    DiscoverStoresResponse,
    StoreCheckStatus,
    StoreTerminalStatus,
)
from app.services.llm_parser import get_llm_parser
from app.services.product_identity import (
    _extract_core_alphanumeric_model_codes,
    _generations,
    extract_model_codes,
    induce_product_identity_sync,
    model_codes_match,
    other_version_of_line,
    sibling_model_tier,
)
from app.services.product_matcher import (
    _guess_category,
    _is_accessory,
    classify_store_candidate,
    extract_clean_brand,
    extract_variant_specs_from_title,
)
from app.services.rate_guard import extract_domain
from app.services.universal_scraper import (
    BLOCKED_NON_RETAILER_DOMAINS,
    detect_retailer_key,
    extract_from_url,
    is_blocked_non_retailer_domain,
    parse_price_decimal,
    payload_to_competitor_quote,
    shop_country,
)

logger = logging.getLogger(__name__)

DISCOVERY_CACHE_TTL_SECONDS = 6 * 60 * 60  # 6 hours
JUDGE_HEAD_START_SECONDS = 3.0
LIVE_CHECK_SECONDS = 6.0
LATE_CHECK_SECONDS = 5.0  # for what only refines results that are already on the page
SMALL_SHOP_GRACE_SECONDS = 3.0  # once the known stores have answered; the maker's own store gets twice this
INCOMPLETE_CACHE_TTL_SECONDS = 5 * 60  # a store could not be reached: it may answer soon
DISCOVERY_BUDGET_SECONDS = 40.0
# One slow store must not hold its progress chip until the whole budget runs out
PER_STORE_TIMEOUT_SECONDS = 25.0
CARD_FIRST_WAIT_SECONDS = 2.5  # searching with the right words is worth more than starting at once
# The page stops waiting here and shows what it has; slower stores still join when they finish
CARD_WAIT_SECONDS = 3.0  # longest an exact match waits for the product's own name
OWN_PAGE_WAIT_SECONDS = 4.0
RESULTS_READY_SECONDS = 8.0
MAX_BROWSER_STORES = 10
LISTING_PATH_RE = re.compile(r"/(?:collections?/[^/]+/?$|collections?/?$|c/|brands?/)")

NON_SHOPPING_HOSTS = BLOCKED_NON_RETAILER_DOMAINS

PREFERRED_SHOPPING_DOMAINS = (
    "amazon.in", "flipkart.com", "croma.com", "reliancedigital.in",
    "vijaysales.com", "tatacliq.com", "jiomart.com", "myntra.com",
    "ajio.com", "nykaa.com", "meesho.com", "snapdeal.com", "pepperfry.com",
    "lenskart.com", "boat-lifestyle.com", "lg.com", "samsung.com",
    "apple.com", "sony.co.in", "nike.com", "adidas.co.in", "puma.com",
    "oneplus.in", "mi.com", "realme.com", "dyson.in", "hp.com", "dell.com",
    "lenovo.com", "asus.com", "wakefit.co", "shoppersstop.com", "westside.com",
    "tirabeauty.com", "purplle.com", "firstcry.com", "decathlon.in",
    "poorvika.com", "sangeethamobiles.com", "lotmobiles.com", "kohinoorelectronics.com",
    "giriasindia.com", "bajajmall.in", "shopatsc.com", "imagineonline.store", "unicornstore.in",
    "aptronixindia.com", "maple.in", "inventstore.in", "iplanet.one", "treasures.in",
)

ECOMMERCE_URL_FOOTPRINT_RE = re.compile(
    r"(?:/products?/|/p/|/dp/|/gp/product/|/itm/|/buy(?:/|$)|/shop/|/store/|/item/)",
    re.I,
)

BLOCKED_URL_PATH_FRAGMENTS = (
    "/search", "/s?", "/category/", "/blog/", "/news/", "/review", "/reviews",
    "/compare", "/cart", "/login", "/price-history", "/coupon", "/deal",
    "/forum", "/topic/", "/article/", "/spec", "/specifications",
    "/unboxed/", "/editorial/", "/stories/", "/tag/", "/tags/",
)


def build_normalized_query(payload: ClientPayload) -> str:
    """
    Build clean `Brand + Core Model/Line` query via open-vocabulary `CanonicalProductIdentity`
    without duplicating brand or adding 'Generic'.
    """
    identity = induce_product_identity_sync(
        title=payload.title or "",
        brand=payload.brand,
        specs=payload.variant_specs,
        url=payload.url,
        listed_price=payload.listed_price,
    )
    if identity.core_model_query and len(identity.core_model_query) >= 3:
        return identity.core_model_query[:110]
    return (payload.title or "").strip()[:110]


# Storefronts for other countries quote other currencies (amazon.ae lists dirhams, not rupees)
HOME_ENDINGS = {"in", "co", "io", "ai", "me", "tv", "cc"}  # two letters, yet no other country's shops
MAX_GOOGLE_MERCHANTS = 12
INDIA_PATHS = {"nike.com": "/in/"}  # one address for all countries; the plain path is the American shop
USD_HOSTS = {"amazon.com", "ebay.com", "walmart.com", "target.com", "bestbuy.com", "aliexpress.com"}


def _is_foreign_store(host: str) -> bool:
    host = host.lower().removeprefix("www.")
    ending = host.rsplit(".", 1)[-1]
    return (len(ending) == 2 and ending not in HOME_ENDINGS) or host in USD_HOSTS


def _is_candidate_shopping_url(url: str, current_domain: str) -> bool:
    if not url or not url.startswith(("http://", "https://")):
        return False
    domain = extract_domain(url)
    host = urlparse(url).hostname or ""
    if not domain or domain == "unknown" or "." not in host or domain == current_domain or _is_foreign_store(host):
        return False
    if is_blocked_non_retailer_domain(url) or learned_status(url) == "deny":
        return False
    if not (urlparse(url).path or "").startswith(INDIA_PATHS.get(host.lower().removeprefix("www."), "")):
        return False
    low_url = url.lower()
    if "amazon.com/review" in low_url or "flipkart.com/reviews" in low_url:
        return False
    path = (urlparse(url).path or "").lower()
    if any(p in path for p in BLOCKED_URL_PATH_FRAGMENTS):
        return False
    # Homepages and listing pages never carry one product's price
    if path in ("", "/") or path.endswith("/s") or path.startswith("/q/") or LISTING_PATH_RE.search(path):
        return False
    return True


def _candidate_quality_score(
    cand: dict[str, Any], brand: str | None = None, model_codes: set[str] | None = None, query: str = ""
) -> tuple[int, float, int]:
    """
    Zero-Whitelist Universal Candidate Scoring (NO famous-site bias):
    Rewards:
      - Official brand domain match
      - Google Shopping / Serper merchant feed hits
      - Transactional product URL footprint (/products/, /product/, /p/, /dp/, /buy)
      - INR price / buy CTA signals in snippet
    """
    url = cand.get("url", "")
    dom = extract_domain(url)
    snippet = f"{cand.get('title', '')} {cand.get('snippet', '')}".lower()
    score = 0

    # A URL/title naming our model beats a sibling model on the same store
    if model_codes:
        cand_text = re.sub(r"[/_.\-\(\)]", " ", f"{cand.get('title', '')} {urlparse(url).path}")
        if model_codes_match(model_codes, extract_model_codes(cand_text)):
            score += 50

    # Same store often has several variants: prefer the URL whose title states our variant
    score += {"same": 200, "variant": 80, "pack": 40}.get(cand.get("_verdict") or "", 0)
    align = cand.get("_variant_align", 0)
    score += -60 if align < 0 else min(align, 3) * 30  # more than any bonus for where the link came from

    if brand and len(brand) >= 2:
        b_slug = re.sub(r"[^a-z0-9]", "", brand.lower())
        if b_slug and b_slug in dom.replace(".", ""):
            score += 35  # Official brand D2C store boost

    if cand.get("source") == "serper":
        score += 25
    if ECOMMERCE_URL_FOOTPRINT_RE.search(url):
        score += 20
    if "₹" in snippet or "rs." in snippet or "inr" in snippet:
        score += 12
    if any(k in snippet for k in ("add to cart", "buy now", "add to bag", "in stock", "authorized reseller", "official store")):
        score += 10

    if cand.get("_names_card"):
        score += 50

    # A sibling model (Pro, Neo...) is only worth a slot when the store offers nothing closer
    if query and sibling_model_tier(query, cand.get("title", "")):
        score -= 100
    # Several pages of one store sell the same product: the cheaper one is the one to show
    price = cand["_payload"].listed_price if cand.get("_payload") else None
    is_major_marketplace = 1 if dom in ("amazon.in", "flipkart.com") else 0
    return (-score, price or float("inf"), is_major_marketplace)


def extract_root_domain(url: str) -> str:
    """Extract registered root domain via `tldextract` (offline suffix list, zero network) or `extract_domain`."""
    try:
        import tldextract

        ext = tldextract.extract(url or "")
        if ext.domain and ext.suffix:
            return f"{ext.domain}.{ext.suffix}".lower()
    except Exception:
        pass
    return extract_domain(url)


_DEFAULT_STORES = "site:vijaysales.com OR site:tatacliq.com OR site:snapdeal.com"
_CATEGORY_STORES = {
    "fashion": "site:myntra.com OR site:ajio.com OR site:tatacliq.com",
    "beauty": "site:nykaa.com OR site:myntra.com OR site:purplle.com",
    "home": "site:pepperfry.com OR site:vijaysales.com OR site:tatacliq.com",
}


def build_store_lookup_queries(query: str, brand: str | None, model_codes: set[str]) -> list[tuple[str, str]]:
    """
    Short, plain queries. Engines that ignore long quoted/boolean queries (Bing returns
    brand homepages for them) still answer these with real product pages.
    """
    core = query.strip().replace('"', "")
    if model_codes:
        core = f"{brand or ''} {max(model_codes, key=len).upper()}".strip()
    return [
        ("searxng_plain", f"{query} price"),
        ("searxng_model", f"{core} buy price"),
        # Reliance Digital and JioMart are searched directly (discovery/store_search.py)
        ("searxng_stores_a", f"{core} site:amazon.in OR site:flipkart.com OR site:croma.com"),
        ("searxng_stores_b", f"{core} {_CATEGORY_STORES.get(_guess_category(query), _DEFAULT_STORES)}"),
    ]


def build_transactional_searxng_queries(query: str) -> list[tuple[str, str]]:
    """
    Stage 3 Open-Web Transactional SearXNG Fan-Out (4 parallel intent-targeted queries):
      1. Transactional Checkout Web Query
      2. Universal Storefront URL Pattern Query (Shopify, WooCommerce, Magento, BigCommerce, D2C)
      3. Brand Direct & Authorized Dealer Query
      4. Global / Cross-Border Query
    """
    q = query.strip().replace('"', "")
    return [
        (
            "searxng_checkout",
            f'"{q}" ("Add to Cart" OR "Buy Now" OR "Add to Bag") ("₹" OR "Rs.") -review -youtube -reddit -pricehistory -91mobiles -smartprix India',
        ),
        (
            "searxng_url_footprint",
            f'"{q}" (inurl:/products/ OR inurl:/product/ OR inurl:/p/ OR inurl:/dp/ OR inurl:/buy) India price',
        ),
        (
            "searxng_official_reseller",
            f'"{q}" ("official store" OR "authorized reseller" OR "buy online") India',
        ),
        (
            "searxng_global_buy",
            f'"{q}" buy online price India',
        ),
    ]


async def _query_searxng_single(
    client: httpx.AsyncClient,
    base_url: str,
    query_text: str,
    source_tag: str,
    max_results: int = 15,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    try:
        resp = await client.get(
            f"{base_url}/search",
            params={
                "q": query_text,
                "format": "json",
                "language": "en-IN",
                "safesearch": "2",
            },
            headers={"Accept": "application/json"},
        )
        if resp.status_code == 200:
            data = resp.json()
            for r in (data.get("results") or [])[:max_results]:
                results.append(
                    {
                        "url": r.get("url", ""),
                        "title": r.get("title", ""),
                        "snippet": r.get("content", ""),
                        "source": source_tag,
                    }
                )
        else:
            logger.warning("SearXNG returned HTTP %s for %s query '%s'", resp.status_code, source_tag, query_text[:80])
    except Exception as exc:
        logger.warning("SearXNG %s query failed: %s", source_tag, exc)
    return results


async def _query_searxng(
    query: str, max_results: int = 16, *, brand: str | None = None, model_codes: set[str] | None = None
) -> list[dict[str, Any]]:
    """Short store queries first. The long quoted ones run only when those find too little: every query
    counts against the engines' rate limits, and a blocked engine finds nothing for anyone."""
    base = (settings.searxng_url or "http://localhost:8080").rstrip("/")
    queries = build_store_lookup_queries(query, brand, model_codes or set())
    try:
        async with httpx.AsyncClient(timeout=9.0) as client:
            batches = await asyncio.gather(
                *[
                    _query_searxng_single(client, base, q_text, tag, max_results=max_results)
                    for tag, q_text in queries
                ],
                return_exceptions=True,
            )
            combined: list[dict[str, Any]] = []
            for b in batches:
                if isinstance(b, list):
                    combined.extend(b)
            # If the queries yielded very few usable store pages, run a clean broad fallback
            if sum(_is_candidate_shopping_url(h["url"], "") for h in combined) < 6:
                more = [("searxng_broad", f"{query} buy online India price")]
                more += build_transactional_searxng_queries(query)[:2]
                for extra in await asyncio.gather(
                    *[_query_searxng_single(client, base, q, tag, max_results=max_results) for tag, q in more]
                ):
                    combined.extend(extra)
            return combined
    except Exception as exc:
        logger.warning("SearXNG fan-out failed: %s", exc)
        return []


_DELIVERY_APP_KEYS = ("zepto", "blinkit", "instamart", "bigbasket")
_STATED_PRICE_RE = re.compile(r"\b(?:at|for|only|price|online)\s*:?\s*(?:is\s*)?(?:₹|Rs\.?|INR)\s*([0-9][0-9,]*)", re.I)


def sold_in_minutes(payload: ClientPayload, category: str) -> bool:
    """Worth looking for on 10-minute delivery apps."""
    return detect_retailer_key(payload.url or "") in _DELIVERY_APP_KEYS or (
        category in ("grocery", "beauty", "home", "other") and (payload.listed_price or 0) <= 5000)


def google_price(url: str, snippet: str) -> Any:
    """The price in a Google result. For a store we never open it must be stated as such ("at ₹205 on Zepto"):
    a loose number there is often the MRP or another pack."""
    if m := _STATED_PRICE_RE.search(snippet or ""):
        return parse_price_decimal(m.group(1))
    if is_shopper_only(url):
        return None
    m = re.search(r"(?:₹|Rs\.?|INR)\s*([0-9][0-9,]{2,7})", snippet or "")
    return parse_price_decimal(m.group(1)) if m else None


def with_maker(title: str, url: str, brand: str | None) -> str:
    """A maker's own shop leaves its name out of titles: "Chicken Curry Cut" on licious.in is "Licious Chicken Curry Cut"."""
    host = re.sub(r"[^a-z0-9]", "", (urlparse(url).hostname or "").lower())
    own = re.sub(r"[^a-z0-9]", "", (brand or "").lower())
    return f"{brand} {title}" if title and own and own in host and brand.lower() not in title.lower() else title


def line_of_maker(title: str, brand: str | None, hits: list[dict[str, Any]]) -> bool:
    """Is "VXE Dragonfly R1" made by ATK? Yes when two shops or more write "ATK VXE". Many shops leave the maker out."""
    if not brand or brand == "Unknown" or re.search(rf"\b{re.escape(brand)}\b", title or "", re.I):
        return False
    for line in re.findall(r"[A-Za-z][A-Za-z0-9]+", re.sub(r"^\s*buy\s+", "", title or "", flags=re.I))[:1]:
        written = re.compile(rf"\b{re.escape(brand)}\s+{re.escape(line)}\b", re.I)
        return len({extract_root_domain(h["url"]) for h in hits if written.search(h.get("title") or "")}) >= 2
    return False


def other_pack(title: str, wanted: str) -> str | None:
    """"combo" or "large pack" when the shopper's product is not sold as one."""
    m = re.search(r"\b(?:combo|(?:value|large|family|saver|jumbo|mega|super|economy|party|trial)\s+pack)\b", title or "", re.I)
    return m.group(0).lower() if m and m.group(0).lower() not in (wanted or "").lower() else None


def full_title(title: str, snippet: str) -> str:
    """Google cuts long titles ("... Skinless 450g ..."), which can hide that a page sells a combo. The snippet has the name in full."""
    start = re.sub(r"\s*(?:\.\.\.|…)\s*$", "", title or "")
    if start == title or len(start) < 12:
        return title
    name = re.search(rf"{re.escape(start)}.*?(?=\s+online\b|\s+at\s+(?:₹|Rs|best)|\s+by\s|[|:]|\. |\s*(?:\.\.\.|…)|$)", snippet or "", re.I)
    return name.group(0).strip() if name else title


def google_title(title: str) -> str:
    """"Buy Licious Curry Cut Online - Instamart" -> "Licious Curry Cut"."""
    title = re.sub(r"\s*[|\-–—]\s*(?:Instamart|Zepto|Blinkit|BigBasket|Swiggy)\s*$", "", title or "", flags=re.I)
    title = re.sub(r"^\s*(?:Buy|Order)\s+|\s*[-–|]\s*Buy\s+at\s+₹.*$", "", title, flags=re.I)
    return re.sub(r"\s+(?:Online(?:\s+at\s+.*)?|Price in India.*|\.\.\.)\s*$", "", title, flags=re.I).strip()


async def _query_serper_organic(
    payload: ClientPayload, query: str, qb: QueryBundle | None = None, on_hits=None
) -> list[dict[str, Any]]:
    """Google organic results via Serper using concise multi-query bundles (never raw 20-word marketing titles).
    `on_hits(hits)` receives each query's results as they arrive."""
    if not settings.serper_api_key:
        return []
    bundle = qb or build_query_bundle(payload)
    # Note: Free Serper accounts reject `site:... OR site:...` with HTTP 400 ("Query pattern not allowed").
    candidate_queries: list[str] = [
        f"{bundle.identifiers[0]} price India" if bundle.identifiers else f"{bundle.full_variant} buy online India",
        f"{bundle.model_and_spec} price India",
    ]
    if sold_in_minutes(payload, bundle.category):
        # Google lists the exact page and price on apps that let only shoppers in
        candidate_queries.insert(0, f"{bundle.model_and_spec} blinkit zepto instamart bigbasket price")
    candidate_queries.append(f"{bundle.full_variant} buy online India")

    queries = list(dict.fromkeys(q.strip() for q in candidate_queries if q.strip()))
    queries = queries[: max(0, settings.max_serper_credits_per_product - 1)]  # the last one finds merchants' own pages
    out: list[dict[str, Any]] = []

    async def one(q: str) -> None:
        found = await _google_pages(q)
        out.extend(found)
        if on_hits:
            on_hits(found)

    await asyncio.gather(*(one(q) for q in queries))
    return list({h["url"]: h for h in out if h["url"]}.values())


async def _google_pages(query: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for item in (await ask_google("search", query)).get("organic") or []:
        snippet, link = item.get("snippet") or "", item.get("link") or ""
        found.append({
            "url": link,
            "title": full_title(item.get("title") or "", snippet),
            "snippet": snippet,
            "price_hint": parse_price_decimal(item.get("price")) or google_price(link, snippet),
            "source": "serper",
        })
    # google.com/goto hides which shop it leads to
    return [h for h in found if h["url"] and "google.com/goto" not in h["url"] and not compares_prices(h["url"], h["title"], h["snippet"])]


async def _merchants_on_google(payload: ClientPayload, qb: QueryBundle, shops: str = "") -> list[dict[str, Any]]:
    """Every Indian merchant Google Shopping lists for this product, with its price: no list of stores needed."""
    answer = await ask_google("shopping", " ".join(filter(None, (
        qb.identifiers[0] if qb.identifiers else qb.model_and_spec, qb.category == "grocery" and payload.variant_specs.get("volume"), shops))))
    return [lead for lead in read_shopping(answer) if not is_blocked_non_retailer_domain(lead["merchant"]) and not any(u in compact(lead["merchant"]) for u in USED_GOODS_SELLERS)]


async def _query_serper_shopping(query: str, max_results: int = 30) -> list[dict[str, Any]]:
    """Angle 1 — Optional Google Shopping Graph via Serper API if SERPER_API_KEY is configured."""
    if not settings.serper_api_key:
        return []
    out: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                "https://google.serper.dev/shopping",
                headers={"X-API-KEY": settings.serper_api_key, "Content-Type": "application/json"},
                json={"q": query, "gl": "in", "hl": "en", "num": max_results},
            )
            if resp.status_code == 200:
                for item in (resp.json().get("shopping") or [])[:max_results]:
                    out.append(
                        {
                            "url": item.get("link", ""),
                            "title": item.get("title", ""),
                            "snippet": f"{item.get('source', '')} {item.get('price', '')}",
                            "price_hint": parse_price_decimal(item.get("price")),
                            "seller_hint": item.get("source"),
                            "source": "serper",
                        }
                    )
    except Exception as exc:
        logger.warning("Serper shopping query failed: %s", exc)
    return out


async def _get_redis() -> aioredis.Redis | None:
    try:
        return aioredis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=1.5, socket_timeout=1.5)
    except Exception:
        return None


_HARD_TITLE_CONFLICTS = ("Brand mismatch", "Core model mismatch", "Product type mismatch (accessory")


def title_conflicts(payload: ClientPayload, url: str, title: str) -> bool:
    """A search-result title may rule a page out only when it names a different brand, model, generation,
    tier or an accessory. Truncated marketing titles prove nothing else, so the page itself is checked."""
    if not title:
        return False
    if _generations(title) and _generations(title) != _generations(payload.title):
        return True
    if other_version_of_line(payload.title, title):
        return True
    target_codes = extract_model_codes(payload.title)
    if target_codes and model_codes_match(target_codes, _codes_in(urlparse(url).path, title)):
        return False
    d = classify_store_candidate(payload.title, title, target_brand=payload.brand,
                                 target_specs=payload.variant_specs, candidate_price=payload.listed_price or 1.0)
    if not d.accepted and (d.reject_reason or "").startswith(_HARD_TITLE_CONFLICTS):
        return True
    tier = extract_variant_specs_from_title(title).get("tier")
    return tier is not None and tier != extract_variant_specs_from_title(payload.title).get("tier")


_COMMON_WORDS = frozenset("the and for with from new buy online price india best off sale men women mens womens kids".split())


def shares_product_words(payload: ClientPayload, url: str, title: str) -> bool:
    """Blocked search engines answer with unrelated pages (dictionaries, news, adult sites). A real store page
    names the product, so its title and link must share whole words with it."""
    if not title:
        return True
    words = lambda s: {w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 1 and w not in _COMMON_WORDS}  # noqa: E731
    wanted = words(f"{payload.brand if payload.brand and payload.brand != 'Unknown' else ''} {payload.title}")
    if not wanted:
        return True
    shared = wanted & words(f"{title} {urlparse(url).path}")
    need = 2 if _extract_core_alphanumeric_model_codes(payload.title) else 3
    return len(shared) >= min(need, len(wanted))


def names_target_model(payload: ClientPayload, url: str, title: str) -> bool:
    """A hit whose title and link name none of the product's model numbers (S24, 141, BT3221) is not about it."""
    codes = _extract_core_alphanumeric_model_codes(payload.title)
    squash = lambda s: re.sub(r"[^a-z0-9]+", "", (s or "").lower())  # noqa: E731
    combined = f"{title} {urlparse(url).path}"
    text = squash(combined)
    if not codes or any(squash(c) in text for c in codes):
        return True
    # Allow same-brand sibling model in the same 2+ digit series (e.g. "OnePlus 13" when searching "OnePlus 13s")
    brand = (payload.brand or "").strip().lower()
    if brand and brand != "unknown" and brand in combined.lower():
        for c in codes:
            m = re.fullmatch(r"(\d{2,3})[a-z]", c)
            if m and re.search(rf"\b{m.group(1)}[a-z]?\b", combined.lower()):
                return True
    return False


def select_diverse_candidates(
    hits: list[dict[str, Any]],
    current_domain: str,
    *,
    brand: str | None = None,
    max_stores: int = 15,
    model_codes: set[str] | None = None,
    source_payload: ClientPayload | None = None,
    query: str = "",
) -> list[dict[str, Any]]:
    """
    Angle 3 & 4 — Filter blocked non-retailer domains, deduplicate by root domain via `tldextract`
    (keeping highest-scoring URL per merchant), exclude current tab's domain,
    and return up to `max_stores` (default 15) diverse unique merchants without famous-site whitelist bias.
    """
    cur_root = extract_root_domain(f"https://{current_domain}") if current_domain else ""
    best_by_domain: dict[str, dict[str, Any]] = {}
    for hit in hits:
        u = hit.get("url", "")
        if not _is_candidate_shopping_url(u, current_domain):
            continue
        dom = extract_root_domain(u) or extract_domain(u)
        if not dom or dom == cur_root:
            continue
        # Drop a conflicting hit before the one-page-per-store pick, so a store's right page is not lost to it
        if source_payload is not None and not hit.get("_verdict"):
            # A hit carrying the product's own name is judged by it, not by the marketing words of our title
            wanted = source_payload
            if hit.get("_names_card"):
                wanted = source_payload.model_copy(update={"title": hit["_names_card"]})
            title = hit.get("title") or ""
            if not names_target_model(wanted, u, title) or not shares_product_words(wanted, u, title):
                continue
            if title_conflicts(wanted, u, title):
                # Our model in another colour or size: its page usually links to ours (see pick_variant)
                if not hit.get("_payload") or sibling_model_tier(wanted.title, title):
                    continue
        if source_payload is not None and "_variant_align" not in hit:
            try:
                # The address finishes a title that a search engine cut short ("...-sky-blue-mobile-phone")
                address = re.sub(r"[^A-Za-z0-9]+", " ", urlparse(u).path)
                hit["_variant_align"] = title_variant_alignment(source_payload, u, f"{hit.get('title') or ''} {address}")
            except Exception:
                hit["_variant_align"] = 0
        if dom not in best_by_domain:
            best_by_domain[dom] = hit
        else:
            if _candidate_quality_score(hit, brand, model_codes, query) < _candidate_quality_score(
                best_by_domain[dom], brand, model_codes, query
            ):
                best_by_domain[dom] = hit

    ranked = sorted(best_by_domain.values(), key=lambda h: _candidate_quality_score(h, brand, model_codes, query))
    return ranked[:max_stores]


def store_label(url: str) -> str:
    """Human-readable store name for progress messages."""
    root = extract_root_domain(url)
    return STORE_LABELS.get(root) or root.split(".")[0].replace("-", " ").title()


def names_card(card: ProductCard | None, *texts: str | None) -> bool | None:
    """Do these texts carry every word of the product's own name ("Max Ninja 61")? None when it has no name."""
    name = card and (card.model_name or card.model_number)
    wanted = re.findall(r"[a-z0-9]+", (name or "").lower().replace("-", ""))
    if not wanted:
        return None
    text = " ".join(t or "" for t in texts).lower()
    words = re.findall(r"[a-z0-9]+", text)
    # "WH-1000XM5", "WH 1000XM5" and "WH1000XM5" are the same name
    known = {*words, *re.findall(r"[a-z0-9]+", text.replace("-", "")), *(a + b for a, b in zip(words, words[1:]))}
    return known.issuperset(wanted)


def strip_store_name(title: str, url: str) -> str:
    """Drop a trailing "| SHOP NAME" so the shop's own name is not read as a variant of the product."""
    shop = re.sub(r"[^a-z0-9]+", "", extract_root_domain(url).split(".")[0].lower())
    parts = re.split(r"(\s+[|\-–—]\s+)", title or "")
    while len(parts) > 1:
        last = re.sub(r"[^a-z0-9]+", "", parts[-1].lower())
        if last and last not in (shop, shop + "in", shop + "com"):
            break
        parts = parts[:-2]
    return "".join(parts)


def _codes_in(*texts: str | None) -> set[str]:
    """Model codes named in URL slugs, titles or SKUs."""
    return extract_model_codes(re.sub(r"[/_.\-\(\)\[\]]", " ", " ".join(t or "" for t in texts)))


async def _nothing() -> tuple[None, str]:
    return None, ""


async def _within(seconds: float, work, otherwise):
    try:
        return await asyncio.wait_for(work, seconds)
    except asyncio.TimeoutError:
        return otherwise


def _plausible(price: float | None, source: float | None, slack: float = 1.0) -> bool:
    """False when a price is far from the shopper's own: another currency, a monthly instalment or an accessory."""
    return not price or not source or 0.45 / slack <= price / source <= 2.25 * slack


def _with_live_stock(
    listed: ClientPayload, page: ClientPayload | None, avail: Availability | None, *, from_search: bool
) -> tuple[ClientPayload, bool, str | None]:
    """(payload, stock confirmed?, note). The product page beats the store's search index, and the store's own
    pincode check beats both. The page's price is what the shopper will see, so it wins too."""
    changes: dict[str, Any] = {}
    if page is not None:
        changes["in_stock"] = page.in_stock
        if page.listed_price:
            changes.update(listed_price=page.listed_price, mrp=page.mrp or listed.mrp)
        changes.update(raw_bank_offers=page.raw_bank_offers or listed.raw_bank_offers,
                       raw_live_offers=page.raw_live_offers or listed.raw_live_offers,
                       image_url=listed.image_url or page.image_url)
    note = None if page is None or page.in_stock else "The product page says it is out of stock"
    if avail is not None:
        changes["in_stock"] = avail.buyable and changes.get("in_stock", True)
        note = avail.note if not avail.buyable else note or avail.note
        changes["variant_specs"] = {**listed.variant_specs, "pincode_checked": True}
        if avail.buyable and avail.delivery:
            changes["delivery_estimate"] = avail.delivery
    confirmed = not from_search or page is not None or avail is not None
    return listed.model_copy(update=changes), confirmed, note or (None if confirmed else "Stock not confirmed on the product page")


async def _extract_store_page(url: str, *, allow_tier2: bool, redis_client) -> tuple[ClientPayload | None, str]:
    return await extract_from_url(url, allow_tier2=allow_tier2, require_transactional=True, redis_client=redis_client)


SPEC_KEYS = ("ram_gb", "storage_gb", "color", "size")


async def _fill_missing_specs(payload: ClientPayload, redis_client) -> None:
    """The opened page's title may leave out RAM or colour while its details state them. Fill only the gaps, in place."""
    missing = [k for k in SPEC_KEYS if not payload.variant_specs.get(k)]
    if not missing or not payload.url.startswith("http"):
        return
    page, _ = await _extract_store_page(payload.url, allow_tier2=False, redis_client=redis_client)
    if page is None:
        return
    page_specs = {"color": page.variant_specs.get("page_colour"), **extract_variant_specs_from_title(page.title), **(page.variant_specs or {})}
    ours = {**extract_variant_specs_from_title(payload.title), **payload.variant_specs}
    if any(ours.get(k) and page_specs.get(k) and str(ours[k]).lower() != str(page_specs[k]).lower() for k in SPEC_KEYS):
        return  # the server was shown another version of the page
    payload.variant_specs.update({k: page_specs[k] for k in missing if page_specs.get(k)})


async def discover_stores(
    payload: ClientPayload,
    *,
    max_stores: int = 25,
    on_quote_callback=None,
    redis_client: aioredis.Redis | None = None,
    progress_callback=None,
    fresh: bool = False,
) -> DiscoverStoresResponse:
    """
    4-Angle Universal Multi-Store Discovery Pipeline (6h Redis cache, bounded concurrency):
      1. Optional Google Shopping Graph (Serper, num=30)
      2. Parallel plain + intent-targeted SearXNG Fan-Out using `core_model_query` and model codes
      3. Strict Non-Store Domain Blocklist (zero famous-site whitelist)
      4. Deduplicate Current Page & Probe Up To 20-25 Diverse Unique Root Domains,
         dynamically bucketing into `exact_match`, `lesser_known_store`, or `variant_mismatch`.
    Calls `on_quote_callback(quote)` the millisecond each verified store resolves for real-time SSE streaming.
    `progress_callback(event, data)` reports which store is being checked and how it ended.
    `fresh` opens every store again instead of repeating a saved result.
    """
    query = build_normalized_query(payload)
    if len(query) < 3:
        return DiscoverStoresResponse(query=query, quotes=[], errors=["Product query too short"])

    async def _emit(event: str, data: dict[str, Any]) -> None:
        if progress_callback:
            try:
                await progress_callback(event, data)
            except Exception:
                pass

    async def _emit_quote(quote: CompetitorQuote) -> None:
        if on_quote_callback:
            try:
                await on_quote_callback(quote)
            except Exception:
                pass

    # Pincode is in the key: store-search prices depend on where the order is delivered
    key_src = "|".join((query.lower(), payload.retailer, payload.title.lower(), payload.pincode or ""))
    cache_key = f"discover:v48:{hashlib.sha256(key_src.encode()).hexdigest()}"
    r = redis_client or await _get_redis()
    want_fresh.set(fresh)
    if r is not None and not fresh:
        try:
            cached_raw = await r.get(cache_key)
            if cached_raw:
                cached = DiscoverStoresResponse.model_validate_json(cached_raw)
                cached.cached = True
                stores = [{"domain": compact(q.merchant), "label": q.merchant} if q.merchant else
                          {"domain": extract_root_domain(q.url), "label": store_label(q.url)} for q in cached.quotes]
                for st in cached.store_statuses:
                    if st.domain and all(s["domain"] != st.domain for s in stores):
                        stores.append({"domain": st.domain, "label": st.store_name})
                await _emit("stores_found", {"stores": stores, "cached": True})
                for q in cached.quotes:
                    await _emit_quote(q)
                status_by_dom = {st.domain: st for st in cached.store_statuses}
                for s in stores:
                    st_obj = status_by_dom.get(s["domain"])
                    await _emit(
                        "store_done",
                        {
                            **s,
                            "status": _ui_progress_status(st_obj.status if st_obj else "FOUND_EXACT"),
                            "terminal_status": st_obj.status if st_obj else "FOUND_EXACT",
                            "reason": st_obj.reason if st_obj else "",
                            "retryable": st_obj.retryable if st_obj else False,
                            "price": st_obj.listed_price if st_obj else None,
                        },
                    )
                for link in cached.confirm_links:
                    await _emit("confirm_link", link.model_dump())
                return cached
        except Exception:
            pass

    payload = payload.model_copy(update={
        "variant_specs": shopper_specs(payload.variant_specs, payload.title),
        "image_url": payload.image_url or (payload.variant_specs or {}).get("image_url")})  # the web page keeps it with the details
    own_page_task: asyncio.Task | None = None  # started only when a store states something our page left out
    await refresh_snapshot()  # learned allow/deny list, at most every few minutes
    current_domain = extract_domain(payload.url)
    clean_brand = extract_clean_brand(payload.brand, payload.title, domain=payload.url)
    target_codes = extract_model_codes(payload.title)
    my_colour = _extract_marketing_colour(payload.title, payload.variant_specs) or ""
    # The product's own name, read from the title by the model. Searches start without it.
    card_task = asyncio.create_task((await get_llm_parser()).product_card(payload.title or ""))

    await asyncio.wait({card_task}, timeout=CARD_FIRST_WAIT_SECONDS)

    def _card() -> ProductCard | None:
        done = card_task.done() and not card_task.cancelled() and not card_task.exception()
        return card_task.result() if done else None

    def _card_title() -> str:
        card = _card()
        name = (card.model_name or card.model_number or "") if card else ""
        return " ".join(dict.fromkeys(f"{clean_brand or ''} {name}".split())) if name else ""

    qb = build_query_bundle(payload, _card())
    payload.variant_specs["shelf"] = qb.category
    if str(payload.variant_specs.get("volume") or "").endswith("g") and qb.category not in ("grocery", "beauty", "home", "other"):
        if not extract_variant_specs_from_title(payload.title).get("volume"):
            payload.variant_specs.pop("volume")  # a lens aperture or the item's own weight, saved as a quantity
    await _emit("searching", {"message": f"Searching stores for {qb.full_variant or query}"})

    quotes: list[CompetitorQuote] = []
    other_models: list[tuple[CompetitorQuote, dict[str, str]]] = []  # shown only when nothing closer exists
    quote_by_domain: dict[str, CompetitorQuote] = {}
    confirm_links: list[ConfirmLink] = []
    status_by_domain: dict[str, StoreCheckStatus] = {}
    rejected_count = 0
    errors: list[str] = []

    unreached: set[str] = set()  # stores that did not answer or are left alone for now

    def _record_domain_status(
        domain: str,
        label: str,
        status: StoreTerminalStatus,
        reason: str,
        *,
        url: str | None = None,
        price: float | None = None,
        retryable: bool = False,
    ) -> None:
        prev = status_by_domain.get(domain)
        status_by_domain[domain] = StoreCheckStatus(
            store_id=prev.store_id if prev else detect_retailer_key(url or f"https://{domain}"),
            store_name=prev.store_name if prev else label,
            domain=domain,
            status=status,
            reason=reason,
            retryable=retryable,
            search_url=prev.search_url if prev else url,
            best_url=url or (prev.best_url if prev else None),
            listed_price=price,
            ms=prev.ms if prev else 0,
        )

    async def _evaluate_candidate(idx: int, cand: dict[str, Any], store: dict[str, str]) -> None:
        nonlocal rejected_count, own_page_task
        url = cand["url"]
        dom = store["domain"]
        earlier = quote_by_domain.get(dom)  # set when a better page of the same store is checked afterwards
        hit_title = with_maker(google_title(cand.get("title") or ""), url, clean_brand)
        url_codes = _codes_in(urlparse(url).path, hit_title)

        async def _done(
            status: str,
            terminal: StoreTerminalStatus,
            reason: str,
            price: float | None = None,
            *,
            retryable: bool = False,
        ) -> None:
            if earlier is not None and quote_by_domain.get(dom) is earlier:
                return  # the second page was no better, so the first result stands
            _record_domain_status(dom, store["label"], terminal, reason, url=url, price=price, retryable=retryable)
            await _emit(
                "store_done",
                {
                    **store,
                    "status": status,
                    "terminal_status": terminal,
                    "reason": reason,
                    "retryable": retryable,
                    "best_url": url,
                    "price": price,
                },
            )

        unread = ""  # why the store's own page could not be read, when only Google's result is shown
        if earlier is None:
            await _emit("store_checking", store)
        if cand.get("_payload") is not None:  # the store's own search already gave title, price and stock
            extracted, tier_info = cand["_payload"], "tier0_store_search"
        elif is_shopper_only(url):
            extracted, tier_info = None, "refused:shoppers_only"
        else:
            extracted, tier_info = await _extract_store_page(url, allow_tier2=idx < MAX_BROWSER_STORES, redis_client=r)
        # A page opens on one of its versions, often the cheapest. Judge the shopper's own, with its own price and link
        choice = None
        if extracted is not None and (sold := (extracted.variant_specs.get("versions") or {}).get("list")):
            choice = choose(payload, sold)
            if choice.version:
                extracted = apply(extracted, choice)
                url = extracted.url
            sold_lists[extracted.url.split("?")[0]] = (extracted.title, named_lists(sold))
        if extracted is not None and line_of_maker(extracted.title, clean_brand, combined):
            extracted = extracted.model_copy(update={"title": f"{clean_brand} {extracted.title}"[:300], "brand": clean_brand})

        # A title without a colour is no doubt when the page itself states one
        if extracted is not None and choice is None and (seen := extracted.variant_specs.get("page_colour")) and (
                _extract_marketing_colour(payload.title, payload.variant_specs) and not _extract_marketing_colour(extracted.title, extracted.variant_specs)):
            extracted = extracted.model_copy(update={"variant_specs": {**extracted.variant_specs, "color": seen}})

        if extracted is not None and str(extracted.variant_specs.get("volume") or "").endswith("g") and (
                extracted.variant_specs.get("ram_gb") or extracted.variant_specs.get("storage_gb")):
            extracted.variant_specs.pop("volume")  # what the laptop itself weighs
        if extracted is not None and not _plausible(extracted.listed_price, payload.listed_price, slack=2.5):
            extracted = extracted.model_copy(update={
                "listed_price": None, "mrp": None, "variant_specs": {**(extracted.variant_specs or {}), "price_unconfirmed": True}})
        unconfirmed_configurator = bool(
            extracted is not None and (extracted.variant_specs or {}).get("price_unconfirmed")
        )
        # The page cannot be read (its price needs a browser, or the store lets only shoppers in), but Google's
        # result names the product. Show it with Google's price, marked as such; it never wins.
        # Some shops title every page with their own name; Google's result still names the product
        if extracted is not None and hit_title and not shares_product_words(payload, "", extracted.title) and shares_product_words(payload, "", hit_title):
            extracted = extracted.model_copy(update={"title": google_title(hit_title)[:300]})
        hint_dec = cand.get("price_hint")
        hint_val = float(hint_dec) if hint_dec and float(hint_dec) > 0 else None
        if not _plausible(hint_val, payload.listed_price, slack=0.75):
            hint_val = None
        if (
            extracted is None
            and tier_info.startswith(("extraction_failed", "blocked:", "circuit_open:", "robots_disallowed", "refused:", "error:"))
            and hit_title
            and (hint_val or not tier_info.startswith("extraction_failed"))  # a page we did read, without any price, sells nothing
            and not title_conflicts(payload, url, hit_title)
            and shares_product_words(payload, url, hit_title)
        ):
            extracted = ClientPayload(
                retailer=detect_retailer_key(url),
                url=url,
                title=google_title(strip_store_name(hit_title, url))[:300],
                brand=clean_brand,
                listed_price=hint_val,
                pincode=payload.pincode,
                in_stock=True,
                variant_specs={
                    **extract_variant_specs_from_title(f"{hit_title} {cand.get('snippet') or ''} {urlparse(url).path}"),
                    "extraction_tier": "tier_lead_unconfirmed",
                    "price_unconfirmed": True,
                },
                source="server",
            )
            unconfirmed_configurator = True
            unread = tier_info
            if tier_info.startswith(("blocked:", "circuit_open:", "error:")):
                unreached.add(dom)
            tier_info = "tier_lead_unconfirmed"

        if not (
            extracted
            and (
                (extracted.listed_price and extracted.listed_price > 0)
                or not extracted.in_stock
                or unconfirmed_configurator
            )
        ):
            rejected_count += 1
            if tier_info.startswith("aggregator:"):
                await _done("not_a_store", "NOT_LISTED", "Page is an aggregator/directory, not a direct store")
            elif tier_info.startswith(("circuit_open:", "blocked:", "robots_disallowed")):
                errors.append(f"{extract_domain(url)}: {tier_info}")
                await _done("blocked", "BLOCKED", f"Couldn't check {store['label']} ({tier_info})", retryable=tier_info != "robots_disallowed")
            else:
                await _done("no_price", "PARSE_ERROR", f"Couldn't read price on {store['label']} ({tier_info})", retryable=True)
            return

        def _classify(title: str, wanted: str = payload.title):
            title = strip_store_name(title, url)
            return classify_store_candidate(
                wanted,
                title,
                target_brand=payload.brand,
                target_specs=payload.variant_specs,
                candidate_specs=extracted.variant_specs,
                candidate_price=extracted.listed_price or payload.listed_price,
                reference_median_price=payload.listed_price,
                in_stock=extracted.in_stock,
                retailer_key=extracted.retailer,
            )

        decision = _classify(extracted.title)
        if decision.bucket == "unverified":
            # Title has no model code (e.g. Croma): accept only if the page itself names our model
            page_codes = set(extracted.variant_specs.get("model_codes") or [])
            page_codes |= _codes_in(urlparse(extracted.url).path, extracted.title, extracted.sku) | url_codes
            if target_codes and model_codes_match(target_codes, page_codes):
                decision = _classify(f"{max(target_codes, key=len).upper()} {extracted.title}")
        by_name = False
        twin = any(b.startswith("Model: ") for b in decision.variant_diff_badges)
        if not twin and (not decision.accepted or decision.bucket in ("rejected", "variant_mismatch")):
            # Words around the name ("... Double Shot Keycaps, 1.5m Cable") can make our title look like another
            # product. Compare again by the name alone; that shows the store but never lets it win.
            await asyncio.wait({card_task}, timeout=CARD_WAIT_SECONDS)
            if _card_title() and names_card(_card(), extracted.title):
                again = _classify(extracted.title, _card_title())
                if again.accepted and again.bucket not in ("rejected", "variant_mismatch"):
                    decision, by_name = again, True
        # The rules misread many titles ("NU870 139.7 cm (55 inch)" names no television). When the model recognised the
        # product, show it as unconfirmed, unless the model numbers say otherwise. It still cannot win that way.
        if cand.get("_by_name") and not (_names_model({"title": extracted.title, "url": url}, qb, payload)
                                         and _plausible(extracted.listed_price, payload.listed_price)):
            cand.update(_verdict="", _by_name="")  # the page itself does not bear the name out
        if cand.get("_verdict") and (not decision.accepted or decision.bucket == "rejected") and relation(
                target_codes, set(extracted.variant_specs.get("model_codes") or []) | _codes_in(extracted.title) | url_codes) != "different":
            decision = decision.model_copy(update={"accepted": True, "bucket": "unverified", "reject_reason": "", "match_score": 70.0})
        asyncio.create_task(log_shadow_decision(
            payload, extracted,
            legacy_bucket=decision.bucket, legacy_accepted=decision.accepted, tier_info=tier_info,
        ))
        if not decision.accepted or decision.bucket == "rejected":
            rejected_count += 1
            await _done("not_same_model", "NOT_LISTED", decision.reject_reason or "Different product on this store")
            return
        # When target carries an explicit manufacturer model code (e.g. HL7713, WH1000XM5) and candidate never names it, keep unverified rather than exact
        if decision.bucket == "unverified" and target_codes:
            page_codes = set(extracted.variant_specs.get("model_codes") or []) | _codes_in(
                urlparse(extracted.url).path, extracted.title, extracted.sku
            ) | url_codes
            if not page_codes and not unconfirmed_configurator:
                pass  # gate_live_candidate below will mark unverified with specific unconfirmed attribute badges

        # Exact-variant gate: every variant attribute must be confirmed identical to be a match
        gate = gate_live_candidate(
            payload, extracted, legacy_bucket=decision.bucket, legacy_badges=decision.variant_diff_badges
        )
        if any("not stated on your page" in b for b in gate.badges):
            if own_page_task is None:
                own_page_task = asyncio.create_task(_fill_missing_specs(payload, r))
            await asyncio.wait({own_page_task}, timeout=OWN_PAGE_WAIT_SECONDS)
            gate = gate_live_candidate(
                payload, extracted, legacy_bucket=decision.bucket, legacy_badges=decision.variant_diff_badges
            )
        if gate.bucket == "rejected":
            rejected_count += 1
            await _done("not_same_model", "NOT_LISTED", "Different GTIN / product identity")
            return

        no_price = not extracted.listed_price or (extracted.variant_specs or {}).get("price_unconfirmed")
        if not extracted.listed_price and target_codes and not cand.get("_verdict") and not relation(
                target_codes, set(extracted.variant_specs.get("model_codes") or []) | _codes_in(extracted.title) | url_codes):
            rejected_count += 1  # a maker's page about the whole series
            await _done("not_same_model", "NOT_LISTED", "Page names no model and no price")
            return
        if no_price and any(re.search(r"^(?:Quantity|Pack): .+ \(you picked ", b) for b in gate.badges):
            rejected_count += 1  # another pack without a price cannot even be compared
            await _done("not_same_model", "NOT_LISTED", "Sells another pack")
            return
        if no_price and other_pack(f"{extracted.title} {hit_title}", payload.title):
            rejected_count += 1
            await _done("not_same_model", "NOT_LISTED", "Sells another pack")
            return
        if no_price and any(b.startswith("Different model") for b in compare_normalized_listings(payload, extracted).diff_chips):
            rejected_count += 1  # another model without a price (often a news page) helps nobody
            await _done("not_same_model", "NOT_LISTED", "Different model")
            return

        # This page opened on another variant: open the shopper's own one if the page lists it
        all_sizes_read = extracted.variant_specs.get("read_from_page")
        if gate.bucket not in ("exact_match", "lesser_known_store") and not cand.get("_switched") and not all_sizes_read and not (choice and choice.version):
            options = (extracted.variant_specs or {}).get("variant_options") or []
            if not options and cand.get("_payload") is not None:  # a search result does not list the other versions
                page, _ = await _extract_store_page(url, allow_tier2=False, redis_client=r)
                options = ((page.variant_specs or {}).get("variant_options") if page else None) or []
            wanted_url = pick_variant(payload, extracted.url, extracted.title, options)
            if wanted_url:
                before = quote_by_domain.get(dom)
                await _evaluate_candidate(
                    idx, {"url": wanted_url, "title": "", "source": cand.get("source", "searxng"), "_switched": True}, store)
                got = quote_by_domain.get(dom)
                if got is not None and got is not before and _quote_rank(got) >= 2:
                    return

        stock_confirmed, stock_note = True, None
        if extracted.in_stock:
            listed, live = cand.get("_payload"), None
            if listed is not None and listed.variant_specs.get("read_from_page"):
                listed = None  # already the store's own page, opened for this pincode
            # A store whose own search gave us the price is not lost because its page is slow just now
            page_check = _within(LIVE_CHECK_SECONDS, _extract_store_page(url, allow_tier2=False, redis_client=r), (None, "")) if listed is not None else _nothing()
            (live, _), avail = await asyncio.gather(
                page_check, check_availability(extracted.url, extracted.sku, payload.pincode))
            extracted, stock_confirmed, stock_note = _with_live_stock(extracted, live, avail, from_search=listed is not None)

        final_bucket = "unverified" if unconfirmed_configurator and gate.bucket in ("exact_match", "lesser_known_store") else gate.bucket
        badges = list(gate.badges)
        if final_bucket in ("exact_match", "lesser_known_store") and "same_barcode" not in gate.reasons:
            # A title whose search words hold no model ("Zebronics Mechanical Keyboard") waits for the name
            if not any(re.search(r"\d", w) for w in qb.core_model.split()):
                await asyncio.wait({card_task}, timeout=CARD_WAIT_SECONDS)
            card = _card()
            if by_name:
                final_bucket = "unverified"
                badges.append(f"Matched by model name ({card.model_name or card.model_number})")
            elif not relation(target_codes, set(extracted.variant_specs.get("model_codes") or []) | _codes_in(extracted.title)) == "same" and names_card(card, extracted.title, urlparse(extracted.url).path, hit_title, extracted.sku) is False:
                final_bucket = "unverified"
                badges.append(f"Model name not confirmed ({card.model_name or card.model_number})")
            elif (all_sizes_read or (qb.category in ("grocery", "beauty") and not cand.get("_verdict"))) and (
                    added := added_words(extracted.title, payload.title)):
                final_bucket = "unverified"
                badges.append(f"Name adds \"{' '.join(added)}\"")
        if choice and choice.missing:
            final_bucket = "variant_mismatch"
            badges = [f"{choice.missing[0]} not sold here", *(b for b in badges if not re.search(r"not confirmed|instead of", b))]
        elif choice and (doubts := [n for n in choice.open if not re.search(r"colou?r|shade", n, re.I) and not (qb.category == "fashion" and "size" in n.lower())]):
            final_bucket = "unverified" if final_bucket in ("exact_match", "lesser_known_store") else final_bucket
            badges += [f"{n} not confirmed on this page" for n in doubts[:2]]
        if tier_info == "tier0_shopify_json" and (home := await shop_country(extracted.url)) not in ("", "IN"):
            abroad = f"Ships from abroad ({home}), delivery and customs not included"
            final_bucket = "unverified" if final_bucket in ("exact_match", "lesser_known_store") else final_bucket
            badges.insert(0, "Ships from abroad, delivery and customs extra")
        else:
            abroad = ""
        if pack := other_pack(f"{extracted.title} {hit_title}", payload.title):
            final_bucket = "variant_mismatch"
            badges.insert(0, f"Sold as a {pack}")
        if final_bucket == "unverified" and not badges and (not unconfirmed_configurator or cand.get("_verdict") == "variant") and not (
                qb.category == "fashion" and _names_product({"title": extracted.title, "url": ""}, qb)):  # only its size is another
            badges.append("Name differs, check it is the same")
        if unconfirmed_configurator and not extracted.listed_price and "Open the store to see its price" not in badges:
            badges.append("Open the store to see its price")
        elif unconfirmed_configurator and extracted.listed_price and "Price seen in search results only" not in badges:
            badges.append("Price seen in search results only")

        if any(b.startswith("Quantity: ") for b in badges):
            badges = [b for b in badges if not re.fullmatch(r"[\d.]+(?:G|KG|ML|L)", b)]  # said twice

        from app.matching.variant_comparison import enrich_candidate_quote_comparison

        quote = payload_to_competitor_quote(
            extracted,
            match_score=decision.match_score,
            extraction_tier=tier_info,
            source=cand.get("source", "searxng"),
            store_bucket=final_bucket,
            variant_diff_badges=badges,
            variant_note=gate.variant_note,
            price_unconfirmed=unconfirmed_configurator,
        )
        quote = enrich_candidate_quote_comparison(payload, extracted, quote).model_copy(
            update={"stock_confirmed": stock_confirmed, "stock_note": stock_note,
                    "price_source": "google" if tier_info == "tier_lead_unconfirmed" else None,
                    "unit_price_label": _unit_price(extracted, qb.category)})
        if choice and choice.version and any(not re.search(r"colou?r|shade|size", n, re.I) for n in choice.settled):
            quote = quote.model_copy(update={"match_reasons": [*quote.match_reasons, "picked_version"]})
        if abroad:
            quote = quote.model_copy(update={"is_grey_import": True, "grey_import_reason": abroad})
        if _other_screen(quote):
            rejected_count += 1
            await _done("not_same_model", "NOT_LISTED", "Sells another screen size")
            return
        if _is_other_model(quote):
            rejected_count += 1
            other_models.append((quote, store))
            await _done("not_same_model", "NOT_LISTED", "Sells another model, not yours")
            return
        # Only the name is in doubt and the shop uses the very same photo: settled here, without asking the model
        if payload.image_url and quote.image_url and quote.store_bucket == "unverified" and photos.only_name_doubted(quote) and (
                await photos.is_same_photo(payload.image_url, quote.image_url)):
            quote = photos.with_photo(quote, photos.PhotoMatch(same_photo=True), qb.category)
        # Appended here (not after gather) so a slow store cannot discard the finished ones
        if earlier is not None:
            if _quote_rank(quote) <= _quote_rank(earlier):
                return
            quotes.remove(earlier)
        quotes.append(quote)
        quote_by_domain[dom] = quote
        await _emit_quote(quote)
        if unread and not quote.listed_price:  # shown to open by hand, but its price is unknown to us
            await _done("blocked", "BLOCKED", f"Couldn't check {store['label']} ({unread})", retryable=dom in unreached)
        elif not extracted.in_stock:
            await _done("out_of_stock", "OUT_OF_STOCK", stock_note or "Listed, but out of stock right now", quote.listed_price)
        elif quote.store_bucket in ("variant_mismatch", "unverified") or quote.price_unconfirmed:
            reason_txt = ", ".join(quote.variant_diff_badges[:2]) or "Closest variant match"
            await _done(
                "different_variant" if quote.store_bucket == "variant_mismatch" else "unconfirmed",
                "FOUND_CLOSE",
                reason_txt,
                None if quote.price_unconfirmed else quote.listed_price,
            )
        else:
            await _done("found", "FOUND_EXACT", "Exact variant verified in stock", quote.listed_price)

    async def _evaluate_with_timeout(idx: int, cand: dict[str, Any], store: dict[str, str]) -> None:
        try:
            await asyncio.wait_for(_evaluate_candidate(idx, cand, store), timeout=PER_STORE_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            if store["domain"] in quote_by_domain:
                return  # only the second page timed out
            _record_domain_status(store["domain"], store["label"], "TIMEOUT", f"Timed out checking {store['label']}", url=cand.get("url"), retryable=True)
            await _emit("store_done", {**store, "status": "timeout", "terminal_status": "TIMEOUT", "reason": f"Timed out checking {store['label']}", "retryable": True, "price": None})

    # Check each store as soon as any search names it, instead of waiting for the slowest search
    tasks: dict[asyncio.Task, tuple[dict[str, Any], dict[str, str]]] = {}
    started: dict[str, tuple[asyncio.Task, str]] = {}
    combined: list[dict[str, Any]] = []
    leads: list[dict[str, Any]] = []  # merchants in Google Shopping, with their prices
    sold_lists: dict[str, tuple[str, list[list[str]]]] = {}  # page -> its name and the versions it sells
    looks: dict[tuple[str, str], photos.PhotoMatch] = {}  # what the photo of a shop page shows, by Google Images
    look_titles: dict[tuple[str, str], dict[str, str]] = {}
    adapter_outcomes: dict[str, Any] = {}
    announced: list[dict[str, str]] = []

    wanted_words = set(re.findall(r"[a-z0-9]+", f"{payload.title} {qb.full_variant}".lower()))

    def _likeness(h: dict[str, Any]) -> float:
        """Closest titles first, so a store's right page is among the few that are judged."""
        words = set(re.findall(r"[a-z0-9]+", (h.get("title") or "").lower()))
        try:
            align = title_variant_alignment(payload, h.get("url", ""), h.get("title") or "")
        except Exception:
            align = 0
        # The model number counts most: a store's long title must not lose its place to five sibling models
        return -(len(words & wanted_words) / (len(words) + 4) + align * 0.5 + 2 * _names_numbers(h.get("title") or "", qb.core_model))

    async def _judge() -> None:
        """Mark every found listing as the same product, another version, or neither."""
        listed = []
        for h in _judgeable(combined, current_domain, _likeness):
            # Model numbers in both titles settle it without asking
            title = re.sub(r"[/_.()\[\]]", " ", h.get("title") or "")
            theirs = extract_model_codes(title) or codes_from_short_form(
                target_codes, title, extract_variant_specs_from_title(title).get("screen_size_inches"))
            by_code = relation(target_codes, theirs)
            if by_code == "same" and other_version_of_line(payload.title, title):
                by_code = "different"
            if "_verdict" not in h and not by_code and not _has_brand(h, clean_brand) and not line_of_maker(h.get("title") or "", clean_brand, combined):
                h["_verdict"] = ""
            elif by_code and "_verdict" not in h and not (h.get("_payload") and not _plausible(h["_payload"].listed_price, payload.listed_price)):
                h["_verdict"] = {"same": "same", "twin": "variant"}.get(by_code, "")
            elif "_verdict" not in h:
                listed.append(h)
        for h in combined:  # beyond each store's closest few
            if not any(h is x for x in listed):
                h.setdefault("_verdict", "")
        listed = listed[:40]
        if not listed:
            return
        details = [str(v) for v in (qb.full_variant.replace(qb.core_model, "").strip(), payload.variant_specs.get("volume")) if v]
        wanted = f"{payload.title}" + (f" ({', '.join(details)})" if details else "") + (
            f", ₹{payload.listed_price:,.0f}" if payload.listed_price else "")
        asked = asyncio.create_task((await get_llm_parser()).judge_listings(wanted, [_listing_line(h, clean_brand) for h in listed]))
        try:
            done, _ = await asyncio.wait({asked}, timeout=JUDGE_HEAD_START_SECONDS)
            if not done:  # a slow model must not hold up the pages that carry our model's name: the page rules check them anyway
                named = [h for h in listed if _names_model(h, qb, payload)]
                for h in named:
                    h["_verdict"] = h["_by_name"] = "same"
                _start(named)
                await _announce()
            found = await asked
        finally:
            asked.cancel()
        if found is None:
            unreached.add("the model that sorts listings")
        for i, h in enumerate(listed, 1):
            if found is not None:
                h.pop("_by_name", None)
                h["_verdict"] = {"S": "same", "V": "variant"}.get(found.root.get(str(i), "X"), "")
                if h["_verdict"] and other_pack(h.get("title") or "", payload.title):
                    h["_verdict"] = "pack"
            elif _names_model(h, qb, payload):  # no answer: go by the product's name
                h["_verdict"] = h["_by_name"] = "same"
            elif not _names_product(h, qb):
                h["_verdict"] = ""

    def _pick(limit: int, hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return select_diverse_candidates(
            [h for h in hits if h.get("_verdict") != ""],
            current_domain,
            brand=clean_brand,
            max_stores=limit,
            model_codes=target_codes,
            source_payload=payload,
            query=payload.title,
        )

    def _collect(hits: list[dict[str, Any]]) -> None:
        combined.extend(hits)
        if not any(payload.variant_specs.get(k) for k in ("volume", "unit_size")):
            # A delivery app's page often leaves the weight out of its title; Google's line about that page has it
            own = next((h for h in hits if _same_page(h.get("url"), payload.url)), None)
            stated = own and (re.search(r"net\s+(?:quantity|weight|qty)[^0-9]{0,6}(\d[\d.]*\s*\w+)", own.get("snippet") or "", re.I)
                              or re.search(r"\b(\d[\d.]*\s*(?:kg|g|ml|l))\s*₹", own.get("snippet") or "", re.I))  # "450 g ₹205 MRP ₹225"
            if stated and (weight := extract_variant_specs_from_title(stated.group(1)).get("volume")):
                payload.variant_specs["volume"] = weight

    def _certain(hit: dict[str, Any]) -> bool:
        """The rules alone confirm this title as the exact product, so its page can be opened at once."""
        title = hit.get("title") or ""
        found = hit.get("_payload") or ClientPayload(retailer=detect_retailer_key(hit.get("url", "")), url=hit.get("url", ""),
                                                      title=title, listed_price=payload.listed_price)
        decision = classify_store_candidate(
            payload.title, title, target_brand=payload.brand, target_specs=payload.variant_specs,
            candidate_specs=found.variant_specs, candidate_price=found.listed_price or payload.listed_price,
            reference_median_price=payload.listed_price, in_stock=True, retailer_key=found.retailer)
        if not title or decision.bucket not in ("exact_match", "lesser_known_store") or not _is_candidate_shopping_url(hit.get("url", ""), current_domain):
            return False
        # An extra word can be another product ("Tata Tea Chakra Gold"), unless the model number is the same
        if relation(target_codes, _codes_in(title)) != "same" and added_words(title, payload.title):
            return False
        return gate_live_candidate(payload, found, legacy_bucket=decision.bucket).bucket in ("exact_match", "lesser_known_store")

    def _plainly_ours(hit: dict[str, Any]) -> bool:
        """Maker, line, model number and every version detail the shopper picked are in the title, at a likely price."""
        details = [name for name in build_variant_spec(payload).attrs if name != "condition"]  # new goods seldom say so
        price = hit["_payload"].listed_price if hit.get("_payload") else hit.get("price_hint")
        return (bool(details) and _names_model(hit, qb, payload) and _plausible(float(price) if price else None, payload.listed_price)
                and title_variant_alignment(payload, hit.get("url", ""), hit.get("title") or "") >= len(details)
                and _is_candidate_shopping_url(hit.get("url", ""), current_domain) and not other_pack(hit.get("title") or "", payload.title))

    def _start(hits: list[dict[str, Any]]) -> None:
        if _card_title():
            for h in hits:
                if "_names_card" not in h:
                    h["_names_card"] = _card_title() if names_card(_card(), h.get("title"), h.get("url")) else ""
        for cand in _pick(max_stores, hits):
            dom = extract_root_domain(cand["url"])
            if dom in started or len(started) >= max_stores:
                continue
            store = {"domain": dom, "label": store_label(cand["url"])}
            task = asyncio.create_task(_evaluate_with_timeout(len(started), cand, store))
            started[dom] = (task, cand["url"])
            tasks[task] = (cand, store)
            announced.append(store)

    def _arrive(hits: list[dict[str, Any]]) -> None:
        _collect(hits)
        for h in hits:
            if "_verdict" not in h and _plainly_ours(h):
                h["_verdict"] = h["_by_name"] = "same"
        _start([h for h in hits if h.get("_by_name") or _certain(h)])  # the others wait until the model has sorted them

    async def _announce() -> None:
        if announced:
            batch, announced[:] = list(announced), []
            await _emit("stores_found", {"stores": batch})

    async def _second_look(first: asyncio.Task, idx: int, cand: dict[str, Any], store: dict[str, str]) -> None:
        """A later search named a better page of a store already being checked: use it unless the first was exact."""
        await asyncio.wait({first})
        got = quote_by_domain.get(store["domain"])
        if got is None or _quote_rank(got) < 3:
            await _evaluate_with_timeout(idx, cand, store)

    async def _results_ready() -> None:
        await asyncio.sleep(RESULTS_READY_SECONDS)
        while not quotes:
            await asyncio.sleep(0.25)
        await _emit("results_ready", {})

    ready_task = asyncio.create_task(_results_ready())
    arrived: asyncio.Queue[list[dict[str, Any]]] = asyncio.Queue()

    async def _source(coro) -> None:
        found = await coro
        if isinstance(found, tuple):  # direct store adapters: (bundle, hits, outcome per store)
            for dom, outcome in found[2].items():
                if outcome.hits or dom not in adapter_outcomes:
                    adapter_outcomes[dom] = outcome
            found = []  # already handed over store by store
        arrived.put_nowait(found)

    async def _search_by_name() -> list[dict[str, Any]]:
        """Search again by the product's own name when the first searches did not use it."""
        card = await card_task
        named = build_query_bundle(payload, card)
        if named == qb:
            return []
        core = named.core_model
        await asyncio.gather(
            _source(run_direct_store_adapters(
                payload, pincode=payload.pincode, exclude_domain=current_domain, qb=named, on_hits=arrived.put_nowait)),
            _source(_query_serper_organic(payload, core, qb=named, on_hits=arrived.put_nowait)),
        )
        return []

    async def _open_web() -> list[dict[str, Any]]:
        """Google through its API. Our own metasearch asks Google and Bing from the shopper's connection, which those
        dislike, so it runs only when the API gives nothing."""
        pages, listed = await asyncio.gather(
            _query_serper_organic(payload, query, qb=qb, on_hits=arrived.put_nowait), _merchants_on_google(payload, qb))
        # A price misread on the shopper's page would throw out every honest shop. Three shops that agree know better.
        known = sorted(x["price"] for x in listed if relation(target_codes, _codes_in(x["title"])) == "same" or (
            not target_codes and _names_product({"title": x["title"], "url": ""}, qb)))
        if len(known) >= 3 and payload.listed_price:
            middle = known[len(known) // 2]
            agree = sum(0.75 <= x / middle <= 1.33 for x in known)
            # Spare jars carry the mixer's number: a price that whole products also have is no misreading
            backed = sum(0.75 <= x["price"] / payload.listed_price <= 1.33 and not _is_accessory(x["title"]) for x in listed)
            if agree >= 3 and backed < 2 and not _plausible(payload.listed_price, middle):
                logger.warning("The page price %s is far from the usual %s for %s", payload.listed_price, middle, payload.title[:80])
                payload.listed_price = middle
        leads.extend(x for x in listed if _plausible(x["price"], payload.listed_price))
        listed = list(leads)
        # Google Shopping names the merchants but not their pages. One search with their names finds those.
        seen = [h["url"] for h in pages if _is_candidate_shopping_url(h["url"], current_domain)]
        missing = list(dict.fromkeys(
            lead["merchant"] for lead in sorted(listed, key=lambda x: not _names_product({"title": x["title"], "url": ""}, qb))
            if not any(same_shop(lead["merchant"], extract_root_domain(u)) for u in (*seen, payload.url))))[:6]
        if missing:
            pages += await _google_pages(f"{qb.identifiers[0] if qb.identifiers else qb.core_model} {' '.join(missing).lower()}")
        return pages or await _query_searxng(qb.core_model, max_results=20, brand=clean_brand, model_codes=target_codes)

    def _page_key(url: str) -> tuple[str, str]:
        return extract_root_domain(url), (urlparse(url).path or "").rstrip("/").lower()

    async def _look_at_pages() -> None:
        """Clothes and home goods are renamed by every shop, so what the page shows says more than its title."""
        if not payload.image_url or qb.category not in ("fashion", "home"):
            return
        found = [p for p in await page_photos(f"{qb.model_and_spec} price India") if _is_candidate_shopping_url(p["url"], current_domain)
                 and not compares_prices(p["url"], p["title"])]
        by_page: dict[tuple[str, str], list[str]] = {}
        for p in sorted(found, key=lambda p: not _names_product(p, qb)):
            if len(by_page.setdefault(_page_key(p["url"]), [])) < 2:
                by_page[_page_key(p["url"])].append(p["image"])
                look_titles.setdefault(_page_key(p["url"]), p)
        seen = await photos.compare(payload.image_url, [u for urls in by_page.values() for u in urls], payload.title, my_colour)
        looks.update({k: m for k, urls in by_page.items() if (m := photos.best([seen.get(u) for u in urls]))})

    async def _same_product_leads(leads: list[dict[str, Any]]) -> list[tuple[dict[str, Any], CompetitorQuote]]:
        """Merchants whose Google Shopping title is this product, by the same rules and the same judge as pages."""
        first: dict[str, dict[str, Any]] = {}
        unsure = []
        leads = [x for x in leads if not other_version_of_line(payload.title, x["title"])]  # it may look the same in a photo
        for lead in leads:
            hit = {"title": lead["title"], "url": ""}
            by_code = relation(target_codes, _codes_in(lead["title"]))
            if by_code not in (None, "same") or other_pack(lead["title"], payload.title):
                continue
            if by_code == "same":
                lead["same"] = True
            elif len(set(_hit_words(hit).split()) & set(re.findall(r"[a-z0-9]+", qb.core_model.lower()))) >= 2:
                unsure.append(lead)
        unsure = unsure[:30]
        if unsure:
            found = await (await get_llm_parser()).judge_listings(
                f"{payload.title}, ₹{payload.listed_price or 0:,.0f}", [f"{x['title']} ₹{x['price']:,.0f}" for x in unsure])
            for i, lead in enumerate(unsure, 1):
                lead["same"] = found.root.get(str(i)) == "S" if found is not None else _names_product({"title": lead["title"], "url": ""}, qb)
        likely = sorted((x for x in leads if x.get("image")), key=lambda x: not x.get("same"))
        seen_as = await photos.compare(payload.image_url, [x["image"] for x in likely], payload.title, my_colour) if payload.image_url and likely else {}
        for lead in leads:
            match = seen_as.get(lead.get("image") or "")
            # Google puts one catalogue picture on several shops, whatever colour each sells: a difference then proves nothing
            shared = len({compact(x["merchant"]) for x in leads if x.get("image") == lead.get("image")}) > 1
            match = lead["photo"] = None if match and shared and match.verdict != "same" else match
            # Shops rename clothes ("Black Cotton Regular Fit T-Shirt"); the very same photo is the same shirt
            named = {"title": lead["title"], "url": ""}
            if match and match.verdict == "same" and qb.category in ("fashion", "home") and _has_brand(named, clean_brand) and (
                    match.same_photo or _names_product(named, qb)):
                lead["same"] = lead["seen"] = True  # the photo settles it, whatever else the title says
        rank = {"same": 0, None: 1, "colour": 2, "design": 3}
        for lead in sorted((x for x in leads if x.get("same")), key=lambda x: rank[x["photo"].verdict if x["photo"] else None]):  # then cheapest first
            verdict = lead["photo"].verdict if lead["photo"] else None
            if verdict != "colour" and not (verdict == "design" and qb.category == "fashion"):
                first.setdefault(compact(lead["merchant"]), lead)
        out = []
        for lead in first.values():
            title = lead["title"] if not clean_brand or clean_brand.lower() in lead["title"].lower() else f"{clean_brand} {lead['title']}"
            found_p = ClientPayload(
                retailer=re.sub(r"[^a-z0-9]+", "_", lead["merchant"].lower()).strip("_"), url=lead["url"], title=title[:300], brand=clean_brand,
                listed_price=lead["price"], in_stock=True, delivery_estimate=lead["delivery"],
                variant_specs={**extract_variant_specs_from_title(title), "price_unconfirmed": True}, source="server")
            decision = classify_store_candidate(
                payload.title, title, target_brand=payload.brand, target_specs=payload.variant_specs, candidate_specs=found_p.variant_specs,
                candidate_price=found_p.listed_price, reference_median_price=payload.listed_price, in_stock=True, retailer_key=found_p.retailer)
            if not decision.accepted and not lead.get("seen"):
                continue
            gate = gate_live_candidate(payload, found_p, legacy_bucket=decision.bucket if decision.accepted else "unverified", legacy_badges=decision.variant_diff_badges)
            if gate.bucket in ("rejected", "variant_mismatch") and not (lead.get("seen") and gate.bucket != "rejected"):
                continue
            badges = [b for b in gate.badges if not b.startswith("The store does not say")]  # used goods were left out above
            # Google turned another currency into rupees: "₹11,086.84" at Play-Asia, with no word on delivery to India
            if lead["price"] % 1 and not lead["delivery"] and lead["merchant"] not in STORE_LABELS.values():
                badges.insert(0, "May ship from abroad")
            quote = payload_to_competitor_quote(
                found_p, match_score=decision.match_score, extraction_tier="google_shopping", source="serper", store_bucket="unverified",
                variant_diff_badges=badges, price_unconfirmed=True)
            quote = photos.with_photo(quote.model_copy(update={
                "price_source": "google", "merchant": lead["merchant"], "image_url": lead.get("image"), "unit_price_label": _unit_price(found_p, qb.category)}), lead["photo"], qb.category)
            if quote.store_bucket == "variant_mismatch":
                continue  # the photo agrees, yet the title states another size or model
            out.append((lead, quote))
        return out

    async def _show_leads(found: list[tuple[dict[str, Any], CompetitorQuote]], *, last: bool) -> None:
        """Add merchants we could not open ourselves. `last`: also those whose page turned out unreadable."""
        for lead, quote in found:
            name = lead["merchant"]
            # Its page kept the price from us, but Google Shopping has it
            for i, q in enumerate(quotes):
                if not q.listed_price and q.merchant is None and q.store_bucket == "unverified" and same_shop(name, extract_root_domain(q.url)):
                    pages = {urlparse(h["url"]).path for h in combined if h.get("_verdict") == "same" and extract_root_domain(h["url"]) == extract_root_domain(q.url)}
                    quotes[i] = photos.with_photo(q.model_copy(update={
                        "listed_price": quote.listed_price, "price_source": "google", "price_unconfirmed": True, "image_url": quote.image_url,
                        "url": q.url if len(pages) <= 1 else quote.url, "merchant": None if len(pages) <= 1 else name, "unit_price_label": quote.unit_price_label,
                        "variant_diff_badges": [*(b for b in q.variant_diff_badges if not b.startswith("Open the store")), "Price seen in search results only"],
                    }), lead["photo"], qb.category)
                    lead["shown"] = True
                    await _emit_quote(quotes[i])
            # It also sells the shopper's own version, not only the one whose page we opened
            for i, q in enumerate(quotes):
                if q.store_bucket == "variant_mismatch" and "photo_match" in quote.match_reasons and not lead.get("shown") and same_shop(name, q.merchant or extract_root_domain(q.url)):
                    quotes[i] = quote.model_copy(update={"retailer": q.retailer})
                    lead["shown"] = True
                    await _emit_quote(quotes[i])
            if lead.get("shown") or same_shop(name, extract_root_domain(payload.url)) or any(
                    same_shop(name, q.merchant or extract_root_domain(q.url)) for q in quotes):
                continue
            if not last and (any(same_shop(name, dom) for dom in started) or lead.get("photo") and _page_of(lead)):
                continue
            if sum(q.merchant is not None for q in quotes) >= MAX_GOOGLE_MERCHANTS:
                return
            lead["shown"] = True
            quotes.append(quote)
            store = {"domain": compact(name), "label": name}
            await _emit("stores_found", {"stores": [store]})
            await _emit_quote(quote)
            _record_domain_status(store["domain"], name, "FOUND_CLOSE", "Listed on Google Shopping", price=quote.listed_price)
            await _emit("store_done", {**store, "status": "listed", "terminal_status": "FOUND_CLOSE", "reason": "Listed on Google Shopping", "retryable": False, "price": quote.listed_price})

    def _page_of(lead: dict[str, Any]) -> dict[str, Any] | None:
        """Google Shopping lists the shop; a search result of that shop at the same price is its page."""
        return next((h for h in combined if same_shop(lead["merchant"], extract_root_domain(h["url"])) and h.get("price_hint")
                     and abs(float(h["price_hint"]) - lead["price"]) < 1 and not is_shopper_only(h["url"])), None)

    async def _open_same_photo(hit: dict[str, Any], title: str) -> None:
        """Shops give clothes their own names; the photo on the page says whether it is the same thing."""
        shop = extract_root_domain(hit["url"])
        if is_shopper_only(hit["url"]) or any(shop == extract_root_domain(q.url) and not q.price_unconfirmed and q.store_bucket != "variant_mismatch" for q in quotes):
            return
        page, _ = await _extract_store_page(hit["url"], allow_tier2=False, redis_client=r)
        if page is None or not page.image_url:
            return
        match = (await photos.compare(payload.image_url, [page.image_url], payload.title, my_colour)).get(page.image_url)
        if match and match.verdict == "same":
            await _evaluate_candidate(MAX_BROWSER_STORES, {**hit, "title": title, "_payload": page.model_copy(update={"title": title})},
                                      {"domain": shop, "label": store_label(hit["url"])})

    async def _wait_for_stores() -> tuple[set[asyncio.Task], set[asyncio.Task]]:
        """Every known store gets the whole budget. When two of them have answered with a price, a small shop with a slow
        page must not keep the shopper waiting."""
        known = {t for t, (_, s) in tasks.items() if s["domain"] in STORE_LABELS}
        if known:
            await asyncio.wait(known, timeout=DISCOVERY_BUDGET_SECONDS)
        if sum(bool(q.listed_price) and dom in STORE_LABELS for dom, q in quote_by_domain.items()) < 2:
            return await asyncio.wait(tasks, timeout=DISCOVERY_BUDGET_SECONDS)
        makers_own = {t for t, (_, s) in tasks.items() if clean_brand and compact(clean_brand) in compact(s["domain"])}
        await asyncio.wait(tasks, timeout=SMALL_SHOP_GRACE_SECONDS)
        if any(not t.done() for t in makers_own):
            await asyncio.wait(makers_own, timeout=SMALL_SHOP_GRACE_SECONDS)
        return {t for t in tasks if t.done()}, {t for t in tasks if not t.done()}

    searches = {
        asyncio.create_task(_source(c))
        for c in (
            _open_web(),
            run_direct_store_adapters(
                payload, pincode=payload.pincode, exclude_domain=current_domain, qb=qb, on_hits=arrived.put_nowait),
            _search_by_name(),
        )
    }
    side_work: asyncio.Future | None = None
    try:
        while searches or not arrived.empty():
            if arrived.empty():
                getter = asyncio.create_task(arrived.get())
                finished, _ = await asyncio.wait({getter, *searches}, return_when=asyncio.FIRST_COMPLETED)
                if getter in finished:
                    _arrive(getter.result())
                else:
                    getter.cancel()
                for s in finished - {getter}:
                    searches.discard(s)
                    if s.exception() is not None:
                        logger.warning("A store search failed: %s", s.exception())
            else:
                _arrive(arrived.get_nowait())
            await _announce()
        # Everything is in: let the model sort the rest, then open one page per store
        # (the photos of Google's listings are judged meanwhile: pages do not wait for them)
        side_work = asyncio.gather(_same_product_leads(leads), _look_at_pages())
        await _judge()
        _start(combined)
        await _announce()
        merchants, _ = await side_work
        await _show_leads(merchants, last=False)
    except BaseException:
        for t in filter(None, (*searches, *tasks, ready_task, card_task, own_page_task, side_work)):
            t.cancel()
        raise

    for i, cand in enumerate(_pick(max_stores, combined)):
        dom = extract_root_domain(cand["url"])
        first, first_url = started.get(dom, (None, ""))
        if first is not None and cand["url"] != first_url:
            store = {"domain": dom, "label": store_label(cand["url"])}
            tasks[asyncio.create_task(_second_look(first, i, cand, store))] = (cand, store)

    # Direct adapters that finished without a page to check (e.g. BLOCKED / NOT_LISTED)
    for dom, outcome in adapter_outcomes.items():
        if not dom or dom in started:
            continue
        st = outcome.to_check_status()
        if outcome.hits:  # its search showed products, none of them this one
            st = st.model_copy(update={"status": "NOT_LISTED", "reason": f"{st.store_name} does not list this product", "best_url": None, "listed_price": None})
        status_by_domain[dom] = st
        if st.status == "BLOCKED":
            errors.append(f"{dom}: {st.reason}")
        await _emit("stores_found", {"stores": [{"domain": dom, "label": st.store_name}]})
        await _emit(
            "store_done",
            {
                "domain": dom,
                "label": st.store_name,
                "status": _ui_progress_status(st.status),
                "terminal_status": st.status,
                "reason": st.reason,
                "retryable": st.retryable,
                "search_url": st.search_url,
                "price": None,
            },
        )
    if not started and not quotes:
        await _emit("stores_found", {"stores": []})

    if tasks:
        done, pending = await _wait_for_stores()
        for task in pending:
            task.cancel()
            cand_p, st_p = tasks[task]
            if st_p["domain"] in quote_by_domain:
                continue
            _record_domain_status(st_p["domain"], st_p["label"], "TIMEOUT", "Took too long to answer", url=cand_p.get("url"), retryable=st_p["domain"] in STORE_LABELS)
            await _emit("store_done", {**st_p, "status": "timeout", "terminal_status": "TIMEOUT", "reason": "Timed out", "retryable": True, "price": None})
        if pending:
            errors.append("Some stores took too long to answer")
        for task in done:
            if task.exception() is not None:
                cand_d, st_d = tasks[task]
                logger.warning("Store lookup for %s failed: %s", st_d["domain"], task.exception())
                _record_domain_status(st_d["domain"], st_d["label"], "PARSE_ERROR", f"Lookup error on {st_d['label']}", url=cand_d.get("url"), retryable=True)
                await _emit("store_done", {**st_d, "status": "blocked", "terminal_status": "PARSE_ERROR", "reason": f"Couldn't check {st_d['label']}", "retryable": True, "price": None})

    ready_task.cancel()
    # Real shops whose page kept the price from us: ask Google Shopping once more, by their names
    silent = [store_label(q.url) for q in quotes if not q.listed_price and q.merchant is None and not any(
        same_shop(lead["merchant"], extract_root_domain(q.url)) for lead, _ in merchants)][:4]
    if silent:
        again = [x for x in await _merchants_on_google(payload, qb, " ".join(silent)) if _plausible(x["price"], payload.listed_price)
                 and any(same_shop(x["merchant"], s) for s in silent)]
        merchants += await _within(LATE_CHECK_SECONDS, _same_product_leads(again), [])
    by_shop = {extract_root_domain(h["url"]): (h, lead["title"]) for lead, _ in merchants if lead.get("photo") and (h := _page_of(lead))}
    for k, m in looks.items():
        if m.same_photo or m.verdict == "same" and _names_product(look_titles[k], qb):
            hit = next((h for h in combined if _page_key(h["url"]) == k), look_titles[k])
            by_shop.setdefault(k[0], (hit, payload.title))
    for problem in await asyncio.gather(*(_open_same_photo(h, t) for h, t in list(by_shop.values())[:5]), return_exceptions=True):
        if isinstance(problem, Exception):
            logger.warning("A page with the same photo could not be read: %r", problem)
    # The photo on each opened page settles colour and design where the words did not
    open_photos = [q.image_url for q in quotes if q.image_url and q.merchant is None and "photo_match" not in q.match_reasons]
    if payload.image_url and open_photos:
        shown = await _within(LATE_CHECK_SECONDS, photos.compare(payload.image_url, open_photos, payload.title, my_colour), {})
    else:
        shown = {}
    if payload.image_url:
        ours = next((m.our_colour for m in (*shown.values(), *looks.values(), *(x.get("photo") for x in leads)) if m and m.our_colour), "")
        for i, q in enumerate(quotes):
            # Without a photo of its own, a colour written on the listing is held against the colour we can see
            match = photos.best([shown.get(q.image_url or ""), looks.get(_page_key(q.url))]) or (photos.PhotoMatch(colour=_extract_marketing_colour(q.title) or "", our_colour=ours)
                                                     if qb.category == "fashion" and not payload.variant_specs.get("color") else None)
            if match and "photo_match" not in q.match_reasons:
                checked = photos.with_photo(q, match, qb.category)
                if checked != q:
                    quotes[i] = checked
                    await _emit_quote(checked)
    await _show_leads(merchants, last=True)

    # One shop's list of versions tells what another shop's title means
    every = [values for _, lists in sold_lists.values() for values in lists]
    for i, q in enumerate(quotes):
        _, own = sold_lists.get((q.url or "").split("?")[0], ("", []))
        changed = q
        if other := other_version(payload.title, q.title, every):
            changed = q.model_copy(update={"store_bucket": "variant_mismatch", "variant_diff_badges": [f"{other}, another version", *(b for b in q.variant_diff_badges if not b.startswith("Name differs"))]})
        elif "Name differs, check it is the same" in q.variant_diff_badges and "picked_version" in q.match_reasons and same_series(q.title, own, payload.title, list(sold_lists.values())):
            left = [b for b in q.variant_diff_badges if not b.startswith("Name differs")]
            changed = q.model_copy(update={"variant_diff_badges": left, "store_bucket": q.store_bucket if left or q.price_unconfirmed else "exact_match"})
        if changed is not q:
            quotes[i] = changed
            await _emit_quote(changed)

    # Not naming the colour is only a doubt when the product comes in more than one
    if (colour := _only_colour(payload, combined)):
        for i, quote in enumerate(quotes):
            if quote.store_bucket == "unverified" and not quote.price_unconfirmed and quote.variant_diff_badges == ["Colour not confirmed on this page"]:
                quotes[i] = quote.model_copy(update={
                    "store_bucket": "exact_match", "variant_diff_badges": [], "match_reasons": [*quote.match_reasons, f"only sold in {colour}"]})
                await _emit_quote(quotes[i])

    # Nothing is the same product or close to it: the two nearest models are better than an empty page
    if not quotes and other_models:
        for quote, store in sorted(other_models, key=lambda q: _distance(payload, q[0]))[:2]:
            quotes.append(quote)
            await _emit_quote(quote)

    has_other_exact = any(q.store_bucket == "exact_match" and q.in_stock and not q.price_unconfirmed for q in quotes)
    has_close = any(q.store_bucket in ("variant_mismatch", "unverified") or not q.in_stock for q in quotes)
    closest_notice = (
        "Searched top Indian stores — couldn't find another in-stock listing for this exact variant. These are the closest matches found:"
        if (not has_other_exact and has_close)
        else None
    )

    response = DiscoverStoresResponse(
        query=query,
        queries_used=qb.ordered_queries(),
        quotes=quotes,
        store_statuses=list(status_by_domain.values()),
        confirm_links=confirm_links,
        closest_only_notice=closest_notice,
        rejected_count=rejected_count,
        cached=False,
        errors=errors,
    )

    incomplete = bool(unreached) or any(
        st.retryable and "extraction_failed" not in st.reason for st in response.store_statuses)
    if r is not None and (quotes or confirm_links):
        try:
            await r.set(cache_key, response.model_dump_json(), ex=INCOMPLETE_CACHE_TTL_SECONDS if incomplete else DISCOVERY_CACHE_TTL_SECONDS)
        except Exception:
            pass

    return response


def _only_colour(payload: ClientPayload, hits: list[dict[str, Any]]) -> str | None:
    """The shopper's colour, when other stores' listings of this product name it and none names another."""
    spec = build_variant_spec(payload).attrs.get("color")
    if spec is None or not spec.norm:
        return None
    named = {}
    for h in hits:
        if h.get("_verdict"):
            found = h.get("_payload") or ClientPayload(retailer="", url=h.get("url", ""), title=h.get("title") or "")
            colour = build_variant_spec(found).attrs.get("color")
            if colour is not None and colour.norm:
                named.setdefault(colour.norm, set()).add(extract_root_domain(h.get("url", "")))
    return spec.raw if set(named) == {spec.norm} else None


def _unit_price(p: ClientPayload, shelf: str | None) -> str | None:
    """"₹22 per 100 g", so packs of different sizes can be compared."""
    m = re.fullmatch(r"(\d+)(g|ml)", str((p.variant_specs or {}).get("volume") or extract_variant_specs_from_title(p.title).get("volume") or ""))
    if shelf not in ("grocery", "beauty") or not p.listed_price or not m or int(m.group(1)) < 10:
        return None
    return f"₹{p.listed_price / int(m.group(1)) * 100:,.0f} per 100 {m.group(2)}"


def _same_page(a: str | None, b: str | None) -> bool:
    x, y = urlparse(a or ""), urlparse(b or "")
    return bool(x.path.strip("/")) and extract_domain(a or "") == extract_domain(b or "") and x.path.rstrip("/") == y.path.rstrip("/")


def _is_other_model(quote: CompetitorQuote) -> bool:
    return any(b.startswith("Different model") or b.endswith(" model") for b in quote.variant_diff_badges) and not any(
        b.startswith("Model: ") for b in quote.variant_diff_badges)


def _other_screen(quote: CompetitorQuote) -> bool:
    """A 55 inch television is a different product from a 75 inch one, not a version of it."""
    sizes = [re.match(r"[\d.]+ inch instead of ([\d.]+) inch", b) for b in quote.variant_diff_badges]
    return any(m and float(m.group(1)) >= BIG_SCREEN_INCHES for m in sizes)


def _distance(payload: ClientPayload, quote: CompetitorQuote) -> tuple[int, float]:
    """Fewest differences first, then the nearest price."""
    return len(quote.variant_diff_badges), abs((quote.listed_price or 0) - (payload.listed_price or 0))


def _judgeable(hits: list[dict[str, Any]], current_domain: str, rank, per_store: int = 5) -> list[dict[str, Any]]:
    """Each store's first few product pages, one line per title."""
    out, count, seen = [], {}, set()
    for h in sorted(hits, key=rank):
        dom, title = extract_root_domain(h.get("url", "")), (h.get("title") or "").strip() or urlparse(h.get("url", "")).path  # the address names it too
        if not title or (dom, title.lower()) in seen or not _is_candidate_shopping_url(h.get("url", ""), current_domain):
            continue
        seen.add((dom, title.lower()))
        count[dom] = count.get(dom, 0) + 1
        if count[dom] <= per_store:
            out.append(h)
    return out


def _names_numbers(title: str, model: str) -> float:
    """Share of the model's words with a digit ("770NC", "S26") that the title names, also when split ("770 NC")."""
    numbers = {w for w in re.findall(r"[a-z0-9]+", model.lower()) if re.search(r"\d", w)}
    words = re.findall(r"[a-z0-9]+", title.lower())
    return len(numbers & {*words, *(a + b for a, b in zip(words, words[1:]))}) / len(numbers) if numbers else 0.0


def _hit_words(hit: dict[str, Any]) -> str:
    return re.sub(r"[^a-z0-9]+", " ", f"{hit.get('title') or ''} {urlparse(hit.get('url', '')).path} {urlparse(hit.get('url', '')).hostname}".lower())


def _has_brand(hit: dict[str, Any], brand: str | None) -> bool:
    """The maker's name is in the title, the address or the shop's own name ("beminimalist.co")."""
    text = _hit_words(hit).replace(" ", "")
    return not brand or brand == "Unknown" or all(w in text for w in re.findall(r"[a-z0-9]+", brand.lower()))


def _names_product(hit: dict[str, Any], qb: QueryBundle) -> bool:
    """Nearly every word of the product's name is there. "Air Max SC" is not "Air Max BIA"."""
    def tee(text: str) -> str:
        return re.sub(r"\b(?:t[\s-]*shirts?|tees?)\b", "tshirt", text.lower())
    wanted = set(re.findall(r"[a-z0-9]+", tee(qb.core_model)))
    return bool(wanted) and len(wanted & set(tee(_hit_words(hit)).split())) >= 0.85 * len(wanted)


_UNIT = r"(?:gb|tb|ml|l|ltr|litres?|kg|g|gm|w|watts?|v|mm|cm|inch|hz|mp|mah|pcs|star|ton)"


def _names_model(hit: dict[str, Any], qb: QueryBundle, payload: ClientPayload) -> bool:
    """The maker, line and model number are all there ("JBL Tune 770NC"), whatever else the store's title says,
    and nothing in it names another model or an accessory."""
    words = re.findall(r"[a-z0-9]+", qb.core_model.lower())
    number = lambda i, w: (re.search(r"\d", w) and re.search("[a-z]", w) and not re.fullmatch(rf"\d+{_UNIT}|[45]g", w)) or (  # noqa: E731
        i > 1 and w.isdigit() and not re.fullmatch(_UNIT, (words + [""])[i + 1]))  # "iPhone 17", not "Cooker 5 litre"
    at = next((i for i, w in enumerate(words) if i and number(i, w)), None)
    title = hit.get("title") or ""
    if re.search(r"\b(?:for|compatible with)\s+(?:\w+\s+){0,3}" + re.escape(words[at or 0]), title, re.I):
        return False  # "Ear pads for JBL Tune 770NC"
    return at is not None and set(words[: at + 1]) <= set(_hit_words(hit).split()) and not title_conflicts(
        payload, hit.get("url", ""), title)


def _listing_line(hit: dict[str, Any], brand: str | None = None) -> str:
    """The title, with the weight and price the search result states."""
    p = hit.get("_payload")
    price = p.listed_price if p else hit.get("price_hint")
    weight = "" if p else (extract_variant_specs_from_title(hit.get("snippet") or "").get("volume") or "")
    line = google_title(hit.get("title") or "")
    if not p:  # a cut-off title may hide the brand, which the address still has
        slug = max(urlparse(hit.get("url", "")).path.split("/"), key=lambda s: s.count("-"), default="").replace("-", " ")
        extra = [w for w in slug.split() if w.isalpha() and w.lower() not in line.lower()][:6]
        line += f" ({' '.join(extra)})" if extra else ""
    line = with_maker(line, hit.get("url", ""), brand)
    if weight and weight not in line.replace(" ", "").lower():
        line += f" [{weight}]"
    return line + (f" ₹{float(price):,.0f}" if price else "")


def _quote_rank(quote: CompetitorQuote) -> int:
    """How useful a store's result is: exact and buyable, exact, labelled variant, anything else."""
    if quote.store_bucket in ("exact_match", "lesser_known_store") and not quote.price_unconfirmed:
        return 3 if quote.in_stock else 2
    return 1 if quote.variant_note else 0


def _ui_progress_status(terminal: StoreTerminalStatus) -> str:
    return {
        "FOUND_EXACT": "found",
        "FOUND_CLOSE": "different_variant",
        "OUT_OF_STOCK": "out_of_stock",
        "NOT_LISTED": "not_same_model",
        "NOT_DELIVERABLE_TO_PINCODE": "no_price",
        "BLOCKED": "blocked",
        "TIMEOUT": "timeout",
        "PARSE_ERROR": "no_price",
    }.get(terminal, "no_price")
