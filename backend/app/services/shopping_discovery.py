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
from app.discovery.domain_reputation import learned_status, refresh_snapshot
from app.discovery.quick_stores import added_words
from app.discovery.store_adapters import (
    AdapterOutcome,
    QueryBundle,
    REGIONAL_AND_CATEGORY_STORES,
    build_query_bundle,
    run_direct_store_adapters,
)
from app.discovery.availability import Availability, check_availability
from app.discovery.store_search import search_stores
from app.discovery.variant_switch import pick_variant
from app.matching.live_gate import gate_live_candidate, title_variant_alignment
from app.matching.variant_comparison import compare_normalized_listings
from app.matching.shadow import log_shadow_decision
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
    sibling_model_tier,
)
from app.services.product_matcher import (
    _guess_category,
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
)

logger = logging.getLogger(__name__)

DISCOVERY_CACHE_TTL_SECONDS = 6 * 60 * 60  # 6 hours
DISCOVERY_BUDGET_SECONDS = 40.0
# One slow store must not hold its progress chip until the whole budget runs out
PER_STORE_TIMEOUT_SECONDS = 25.0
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
FOREIGN_TLDS = {"ae", "au", "bd", "bh", "ca", "cn", "de", "es", "fr", "ie", "it", "jp", "kw", "lk", "my", "nl", "np", "nz", "om", "pk", "qa", "sa", "sg", "uk", "us", "za"}
USD_HOSTS = {"amazon.com", "ebay.com", "walmart.com", "target.com", "bestbuy.com", "aliexpress.com"}


def _is_foreign_store(host: str) -> bool:
    host = host.lower().removeprefix("www.")
    return host.rsplit(".", 1)[-1] in FOREIGN_TLDS or host in USD_HOSTS


def _is_candidate_shopping_url(url: str, current_domain: str) -> bool:
    if not url or not url.startswith(("http://", "https://")):
        return False
    domain = extract_domain(url)
    host = urlparse(url).hostname or ""
    if not domain or domain == "unknown" or "." not in host or domain == current_domain or _is_foreign_store(host):
        return False
    if is_blocked_non_retailer_domain(url) or learned_status(url) == "deny":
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
) -> tuple[int, int]:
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
    align = cand.get("_variant_align", 0)
    score += -60 if align < 0 else min(align, 3) * 15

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
    is_major_marketplace = 1 if dom in ("amazon.in", "flipkart.com") else 0
    return (-score, is_major_marketplace)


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
        f"{bundle.full_variant} buy online India",
        f"{bundle.core_model} price India",
    ]
    if bundle.identifiers:
        candidate_queries.append(f"{bundle.identifiers[0]} India")
    elif bundle.model_and_spec != bundle.full_variant:
        candidate_queries.append(f"{bundle.model_and_spec} online India")
    else:
        candidate_queries.append(f"{query} buy online India")

    queries = list(dict.fromkeys(q.strip() for q in candidate_queries if q.strip()))
    queries = queries[: max(0, settings.max_serper_credits_per_product)]
    out: list[dict[str, Any]] = []

    async def one(client: httpx.AsyncClient, q: str) -> None:
        try:
            resp = await client.post(
                "https://google.serper.dev/search",
                headers={"X-API-KEY": settings.serper_api_key, "Content-Type": "application/json"},
                json={"q": q, "gl": "in", "hl": "en", "num": 15},
            )
            if resp.status_code != 200:
                logger.warning("Serper search returned %s", resp.status_code)
                return
            found: list[dict[str, Any]] = []
            for item in resp.json().get("organic") or []:
                snippet = item.get("snippet", "") or ""
                rich_price = parse_price_decimal(item.get("price")) or parse_price_decimal(
                    (re.search(r"(?:₹|Rs\.?|INR)\s*([0-9][0-9,]{2,7})", snippet) or [None, None])[1]
                )
                found.append(
                    {
                        "url": item.get("link", ""),
                        "title": item.get("title", ""),
                        "snippet": snippet,
                        "price_hint": rich_price,
                        "source": "serper",
                    }
                )
            out.extend(found)
            if on_hits:
                on_hits(found)
        except Exception as exc:
            logger.warning("Serper search failed: %s", exc)

    async with httpx.AsyncClient(timeout=10.0) as client:
        await asyncio.gather(*(one(client, q) for q in queries))
    return list({h["url"]: h for h in out if h["url"]}.values())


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
        if source_payload is not None:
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
                hit["_variant_align"] = title_variant_alignment(source_payload, u, hit.get("title") or "")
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


STORE_LABELS = {
    "amazon.in": "Amazon India", "flipkart.com": "Flipkart", "croma.com": "Croma",
    "reliancedigital.in": "Reliance Digital", "vijaysales.com": "Vijay Sales", "tatacliq.com": "Tata CLiQ",
    "tataneu.com": "Tata Neu", "jiomart.com": "JioMart", "myntra.com": "Myntra", "indiamart.com": "IndiaMART",
    "meesho.com": "Meesho", "snapdeal.com": "Snapdeal", "ajio.com": "Ajio", "nykaa.com": "Nykaa",
    "oneplus.in": "OnePlus India", "poorvika.com": "Poorvika", "sangeetha.com": "Sangeetha Mobiles",
    "sangeethamobiles.com": "Sangeetha Mobiles", "digihaat.in": "Digihaat",
    "paiinternational.in": "Pai International", "swiftronicsinc.com": "Swiftronics",
    "bigbasket.com": "BigBasket",
}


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
    page_specs = {**extract_variant_specs_from_title(page.title), **(page.variant_specs or {})}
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
    qb = build_query_bundle(payload)
    key_src = "|".join((query.lower(), payload.retailer, payload.title.lower(), payload.pincode or ""))
    cache_key = f"discover:v20:{hashlib.sha256(key_src.encode()).hexdigest()}"
    r = redis_client or await _get_redis()
    if r is not None:
        try:
            cached_raw = await r.get(cache_key)
            if cached_raw:
                cached = DiscoverStoresResponse.model_validate_json(cached_raw)
                cached.cached = True
                stores = [{"domain": extract_root_domain(q.url), "label": store_label(q.url)} for q in cached.quotes]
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

    payload = payload.model_copy(update={"variant_specs": dict(payload.variant_specs or {})})
    own_page_task: asyncio.Task | None = None  # started only when a store states something our page left out
    await refresh_snapshot()  # learned allow/deny list, at most every few minutes
    await _emit("searching", {"message": f"Searching stores for {qb.full_variant or query}"})
    current_domain = extract_domain(payload.url)
    clean_brand = extract_clean_brand(payload.brand, payload.title, domain=payload.url)
    target_codes = extract_model_codes(payload.title)
    # The product's own name, read from the title by the model. Searches start without it.
    card_task = asyncio.create_task((await get_llm_parser()).product_card(payload.title or ""))

    def _card() -> ProductCard | None:
        done = card_task.done() and not card_task.cancelled() and not card_task.exception()
        return card_task.result() if done else None

    def _card_title() -> str:
        card = _card()
        name = (card.model_name or card.model_number or "") if card else ""
        return " ".join(dict.fromkeys(f"{clean_brand or ''} {name}".split())) if name else ""

    quotes: list[CompetitorQuote] = []
    quote_by_domain: dict[str, CompetitorQuote] = {}
    confirm_links: list[ConfirmLink] = []
    status_by_domain: dict[str, StoreCheckStatus] = {}
    rejected_count = 0
    errors: list[str] = []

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
        hit_title = cand.get("title") or ""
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

        if earlier is None:
            await _emit("store_checking", store)
        if cand.get("_payload") is not None:  # the store's own search already gave title, price and stock
            extracted, tier_info = cand["_payload"], "tier0_store_search"
        else:
            extracted, tier_info = await _extract_store_page(url, allow_tier2=idx < MAX_BROWSER_STORES, redis_client=r)

        if extracted is not None and not _plausible(extracted.listed_price, payload.listed_price, slack=2.5):
            extracted = extracted.model_copy(update={
                "listed_price": None, "mrp": None, "variant_specs": {**(extracted.variant_specs or {}), "price_unconfirmed": True}})
        unconfirmed_configurator = bool(
            extracted is not None and (extracted.variant_specs or {}).get("price_unconfirmed")
        )
        # CSR regional storefront fallback: organic lead names the exact product page, but static fetch read no price
        if (
            extracted is None
            and tier_info == "extraction_failed"
            and hit_title
            and not title_conflicts(payload, url, hit_title)
            and shares_product_words(payload, url, hit_title)
        ):
            hint_dec = cand.get("price_hint")
            hint_val = float(hint_dec) if hint_dec and float(hint_dec) > 0 else None
            if not _plausible(hint_val, payload.listed_price):
                hint_val = None
            extracted = ClientPayload(
                retailer=detect_retailer_key(url),
                url=url,
                title=strip_store_name(hit_title, url)[:300],
                brand=clean_brand,
                listed_price=hint_val,
                pincode=payload.pincode,
                in_stock=True,
                variant_specs={
                    **extract_variant_specs_from_title(f"{hit_title} {urlparse(url).path}"),
                    "extraction_tier": "tier_lead_unconfirmed",
                    "price_unconfirmed": True,
                },
                source="server",
            )
            unconfirmed_configurator = True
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
                await _done("blocked", "BLOCKED", f"Couldn't check {store['label']} ({tier_info})", retryable=True)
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
        if not decision.accepted or decision.bucket in ("rejected", "variant_mismatch"):
            # Words around the name ("... Double Shot Keycaps, 1.5m Cable") can make our title look like another
            # product. Compare again by the name alone; that shows the store but never lets it win.
            await asyncio.wait({card_task}, timeout=CARD_WAIT_SECONDS)
            if _card_title() and names_card(_card(), extracted.title):
                again = _classify(extracted.title, _card_title())
                if again.accepted and again.bucket not in ("rejected", "variant_mismatch"):
                    decision, by_name = again, True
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
        if no_price and any(b.startswith("Different model") for b in compare_normalized_listings(payload, extracted).diff_chips):
            rejected_count += 1  # another model without a price (often a news page) helps nobody
            await _done("not_same_model", "NOT_LISTED", "Different model")
            return

        # This page opened on another variant: open the shopper's own one if the page lists it
        all_sizes_read = extracted.variant_specs.get("read_from_page")
        if gate.bucket not in ("exact_match", "lesser_known_store") and not cand.get("_switched") and not all_sizes_read:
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
            page_check = _extract_store_page(url, allow_tier2=False, redis_client=r) if listed is not None else _nothing()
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
            elif names_card(card, extracted.title, urlparse(extracted.url).path, hit_title, extracted.sku) is False:
                final_bucket = "unverified"
                badges.append(f"Model name not confirmed ({card.model_name or card.model_number})")
            elif all_sizes_read and (added := added_words(extracted.title, payload.title)):
                final_bucket = "unverified"
                badges.append(f"Name adds \"{' '.join(added)}\"")
        if unconfirmed_configurator and not extracted.listed_price and "Open the store to see its price" not in badges:
            badges.append("Open the store to see its price")
        elif unconfirmed_configurator and extracted.listed_price and "Price seen in search results only" not in badges:
            badges.append("Price seen in search results only")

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
            update={"stock_confirmed": stock_confirmed, "stock_note": stock_note})
        # Appended here (not after gather) so a slow store cannot discard the finished ones
        if earlier is not None:
            if _quote_rank(quote) <= _quote_rank(earlier):
                return
            quotes.remove(earlier)
        quotes.append(quote)
        quote_by_domain[dom] = quote
        await _emit_quote(quote)
        if not extracted.in_stock:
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
    adapter_outcomes: dict[str, Any] = {}
    announced: list[dict[str, str]] = []

    def _pick(limit: int) -> list[dict[str, Any]]:
        return select_diverse_candidates(
            combined,
            current_domain,
            brand=clean_brand,
            max_stores=limit,
            model_codes=target_codes,
            source_payload=payload,
            query=payload.title,
        )

    def _start(hits: list[dict[str, Any]]) -> None:
        combined.extend(hits)
        if _card_title():
            for h in combined:
                if "_names_card" not in h:
                    h["_names_card"] = _card_title() if names_card(_card(), h.get("title"), h.get("url")) else ""
        for cand in _pick(max_stores):
            dom = extract_root_domain(cand["url"])
            if dom in started or len(started) >= max_stores:
                continue
            store = {"domain": dom, "label": store_label(cand["url"])}
            task = asyncio.create_task(_evaluate_with_timeout(len(started), cand, store))
            started[dom] = (task, cand["url"])
            tasks[task] = (cand, store)
            announced.append(store)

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
        name = card and (card.model_name or card.model_number)
        if not name or names_card(card, qb.core_model, *qb.identifiers):
            return []
        core = " ".join(dict.fromkeys(f"{clean_brand or card.brand or ''} {name}".split()))
        named = replace(qb, core_model=core, model_and_spec=core, full_variant=core, identifiers=())
        await asyncio.gather(
            _source(run_direct_store_adapters(
                payload, pincode=payload.pincode, exclude_domain=current_domain, qb=named, on_hits=arrived.put_nowait)),
            _source(_query_serper_organic(payload, core, qb=named, on_hits=arrived.put_nowait)),
        )
        return []

    searches = {
        asyncio.create_task(_source(c))
        for c in (
            _query_searxng(query, max_results=20, brand=clean_brand, model_codes=target_codes),
            _query_serper_organic(payload, query, qb=qb, on_hits=arrived.put_nowait),
            search_stores(query, payload.pincode),
            run_direct_store_adapters(
                payload, pincode=payload.pincode, exclude_domain=current_domain, on_hits=arrived.put_nowait),
            _search_by_name(),
        )
    }
    try:
        while searches or not arrived.empty():
            if arrived.empty():
                getter = asyncio.create_task(arrived.get())
                finished, _ = await asyncio.wait({getter, *searches}, return_when=asyncio.FIRST_COMPLETED)
                if getter in finished:
                    _start(getter.result())
                else:
                    getter.cancel()
                for s in finished - {getter}:
                    searches.discard(s)
                    if s.exception() is not None:
                        logger.warning("A store search failed: %s", s.exception())
            else:
                _start(arrived.get_nowait())
            await _announce()
    except BaseException:
        for t in filter(None, (*searches, *tasks, ready_task, card_task, own_page_task)):
            t.cancel()
        raise

    for i, cand in enumerate(_pick(max_stores)):
        dom = extract_root_domain(cand["url"])
        first, first_url = started.get(dom, (None, ""))
        if first is not None and cand["url"] != first_url:
            store = {"domain": dom, "label": store_label(cand["url"])}
            tasks[asyncio.create_task(_second_look(first, i, cand, store))] = (cand, store)

    # Direct adapters that finished without a page to check (e.g. BLOCKED / NOT_LISTED)
    for dom, outcome in adapter_outcomes.items():
        if not dom or dom in started:
            continue
        st = status_by_domain[dom] = outcome.to_check_status()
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
    if not started:
        await _emit("stores_found", {"stores": []})

    if tasks:
        done, pending = await asyncio.wait(tasks, timeout=DISCOVERY_BUDGET_SECONDS)
        for task in pending:
            task.cancel()
            cand_p, st_p = tasks[task]
            if st_p["domain"] in quote_by_domain:
                continue
            _record_domain_status(st_p["domain"], st_p["label"], "TIMEOUT", f"Timed out within {DISCOVERY_BUDGET_SECONDS:.0f}s budget", url=cand_p.get("url"), retryable=True)
            await _emit("store_done", {**st_p, "status": "timeout", "terminal_status": "TIMEOUT", "reason": "Timed out", "retryable": True, "price": None})
        if pending:
            errors.append(f"Some store lookups timed out within {DISCOVERY_BUDGET_SECONDS:.0f}s budget")
        for task in done:
            if task.exception() is not None:
                cand_d, st_d = tasks[task]
                logger.warning("Store lookup for %s failed: %s", st_d["domain"], task.exception())
                _record_domain_status(st_d["domain"], st_d["label"], "PARSE_ERROR", f"Lookup error on {st_d['label']}", url=cand_d.get("url"), retryable=True)
                await _emit("store_done", {**st_d, "status": "blocked", "terminal_status": "PARSE_ERROR", "reason": f"Couldn't check {st_d['label']}", "retryable": True, "price": None})

    ready_task.cancel()

    # Ensure tracked regional/category stores that had zero search/web leads also record explicit NOT_LISTED
    cur_root = extract_root_domain(payload.url)
    for reg in REGIONAL_AND_CATEGORY_STORES:
        if reg.domain == cur_root or reg.domain in status_by_domain:
            continue
        if "all" in reg.categories or qb.category in reg.categories:
            status_by_domain[reg.domain] = StoreCheckStatus(
                store_id=reg.store_id,
                store_name=reg.store_name,
                domain=reg.domain,
                status="NOT_LISTED",
                reason=f"No matching product page found on {reg.store_name}",
                retryable=False,
            )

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

    if r is not None and (quotes or confirm_links):
        try:
            await r.set(cache_key, response.model_dump_json(), ex=DISCOVERY_CACHE_TTL_SECONDS)
        except Exception:
            pass

    return response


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
