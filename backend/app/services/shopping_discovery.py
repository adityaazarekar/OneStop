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
from typing import Any
from urllib.parse import urlparse

import httpx
import redis.asyncio as aioredis

from app.config import settings
from app.discovery.domain_reputation import learned_status, refresh_snapshot
from app.discovery.store_search import search_stores
from app.matching.live_gate import gate_live_candidate, title_variant_alignment
from app.matching.shadow import log_shadow_decision
from app.schemas.extraction import ClientPayload, CompetitorQuote, ConfirmLink, DiscoverStoresResponse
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

    # A sibling model (Pro, Neo...) is only worth a slot when the store offers nothing closer
    if query and sibling_model_tier(query, cand.get("title", "")):
        score -= 30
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


async def _query_serper_organic(payload: ClientPayload, query: str) -> list[dict[str, Any]]:
    """Google organic results via Serper: these link straight to store product pages.

    Serper /shopping links to google.com and SearXNG's engines get suspended, so neither finds stores.
    One query keeps the page title (with its variant), the other the core model. Capped per product."""
    if not settings.serper_api_key:
        return []
    title = re.sub(r"[()|,]", " ", payload.title or "")
    queries = list(dict.fromkeys(q for q in (" ".join(title.split()[:14]), f"{query} price") if q.strip()))
    queries = queries[: max(0, settings.max_serper_credits_per_product)]
    out: list[dict[str, Any]] = []

    async def one(client: httpx.AsyncClient, q: str) -> None:
        try:
            resp = await client.post(
                "https://google.serper.dev/search",
                headers={"X-API-KEY": settings.serper_api_key, "Content-Type": "application/json"},
                json={"q": q, "gl": "in", "hl": "en"},  # no retry: a failed query just finds fewer stores
            )
            if resp.status_code != 200:
                logger.warning("Serper search returned %s", resp.status_code)
                return
            for item in resp.json().get("organic") or []:
                out.append({"url": item.get("link", ""), "title": item.get("title", ""),
                            "snippet": item.get("snippet", ""), "source": "serper"})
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
    text = squash(f"{title} {urlparse(url).path}")
    return not codes or any(squash(c) in text for c in codes)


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
        if source_payload is not None and (
            title_conflicts(source_payload, u, hit.get("title") or "")
            or not names_target_model(source_payload, u, hit.get("title") or "")
            or not shares_product_words(source_payload, u, hit.get("title") or "")
        ):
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
    "amazon.in": "Amazon", "flipkart.com": "Flipkart", "croma.com": "Croma",
    "reliancedigital.in": "Reliance Digital", "vijaysales.com": "Vijay Sales", "tatacliq.com": "Tata CLiQ",
    "jiomart.com": "JioMart", "myntra.com": "Myntra", "indiamart.com": "IndiaMART", "meesho.com": "Meesho",
    "snapdeal.com": "Snapdeal", "ajio.com": "Ajio", "nykaa.com": "Nykaa",
}


def store_label(url: str) -> str:
    """Human-readable store name for progress messages."""
    root = extract_root_domain(url)
    return STORE_LABELS.get(root) or root.split(".")[0].replace("-", " ").title()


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


async def _extract_store_page(url: str, *, allow_tier2: bool, redis_client) -> tuple[ClientPayload | None, str]:
    return await extract_from_url(url, allow_tier2=allow_tier2, require_transactional=True, redis_client=redis_client)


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
    key_src = "|".join((query.lower(), payload.retailer, payload.title.lower(), payload.pincode or ""))
    cache_key = f"discover:v10:{hashlib.sha256(key_src.encode()).hexdigest()}"
    r = redis_client or await _get_redis()
    if r is not None:
        try:
            cached_raw = await r.get(cache_key)
            if cached_raw:
                cached = DiscoverStoresResponse.model_validate_json(cached_raw)
                cached.cached = True
                stores = [{"domain": extract_root_domain(q.url), "label": store_label(q.url)} for q in cached.quotes]
                await _emit("stores_found", {"stores": stores, "cached": True})
                for q, s in zip(cached.quotes, stores):
                    await _emit_quote(q)
                    await _emit("store_done", {**s, "status": "found", "price": q.listed_price})
                for link in cached.confirm_links:
                    await _emit("confirm_link", link.model_dump())
                return cached
        except Exception:
            pass

    await refresh_snapshot()  # learned allow/deny list, at most every few minutes
    await _emit("searching", {"message": f"Searching the web for {query}"})
    current_domain = extract_domain(payload.url)
    clean_brand = extract_clean_brand(payload.brand, payload.title, domain=payload.url)
    target_codes = extract_model_codes(payload.title)
    searx_hits, serper_hits, store_hits = await asyncio.gather(
        _query_searxng(query, max_results=20, brand=clean_brand, model_codes=target_codes),
        _query_serper_organic(payload, query),
        search_stores(query, payload.pincode),
    )

    combined = store_hits + serper_hits + searx_hits
    ranked_candidates = select_diverse_candidates(
        combined,
        current_domain,
        brand=clean_brand,
        max_stores=max_stores,
        model_codes=target_codes,
        source_payload=payload,
        query=payload.title,
    )

    quotes: list[CompetitorQuote] = []
    confirm_links: list[ConfirmLink] = []
    rejected_count = 0
    errors: list[str] = []
    stores = [
        {"domain": extract_root_domain(c["url"]), "label": store_label(c["url"])} for c in ranked_candidates
    ]
    await _emit("stores_found", {"stores": stores})

    async def _evaluate_candidate(idx: int, cand: dict[str, Any], store: dict[str, str]) -> None:
        nonlocal rejected_count
        url = cand["url"]
        hit_title = cand.get("title") or ""
        url_codes = _codes_in(urlparse(url).path, hit_title)

        async def _done(status: str, price: float | None = None) -> None:
            await _emit("store_done", {**store, "status": status, "price": price})

        await _emit("store_checking", store)
        if cand.get("_payload") is not None:  # the store's own search already gave title, price and stock
            extracted, tier_info = cand["_payload"], "tier0_store_search"
        else:
            extracted, tier_info = await _extract_store_page(url, allow_tier2=idx < 6, redis_client=r)

        if not (
            extracted
            and ((extracted.listed_price and extracted.listed_price > 0) or not extracted.in_stock)
        ):
            rejected_count += 1
            if tier_info.startswith("aggregator:"):
                await _done("not_a_store")
            elif tier_info.startswith(("circuit_open:", "blocked:")):
                errors.append(f"{extract_domain(url)}: {tier_info}")
                await _done("blocked")
            else:
                await _done("no_price")
            return

        def _classify(title: str):
            title = strip_store_name(title, url)
            return classify_store_candidate(
                payload.title,
                title,
                target_brand=payload.brand,
                target_specs=payload.variant_specs,
                candidate_specs=extracted.variant_specs,
                candidate_price=extracted.listed_price,
                reference_median_price=payload.listed_price,
                in_stock=extracted.in_stock,
                retailer_key=extracted.retailer,
            )

        decision = _classify(extracted.title)
        if decision.bucket == "unverified":
            # Title has no model code (e.g. Croma): accept only if the page itself names our model
            page_codes = set(extracted.variant_specs.get("model_codes") or [])
            page_codes |= _codes_in(urlparse(extracted.url).path, extracted.title, extracted.sku) | url_codes
            if model_codes_match(target_codes, page_codes):
                decision = _classify(f"{max(target_codes, key=len).upper()} {extracted.title}")
        asyncio.create_task(log_shadow_decision(
            payload, extracted,
            legacy_bucket=decision.bucket, legacy_accepted=decision.accepted, tier_info=tier_info,
        ))
        if not decision.accepted or decision.bucket in ("rejected", "unverified"):
            rejected_count += 1
            await _done("not_same_model")
            return

        # Exact-variant gate: every variant attribute must be confirmed identical to be a match
        gate = gate_live_candidate(
            payload, extracted, legacy_bucket=decision.bucket, legacy_badges=decision.variant_diff_badges
        )
        if gate.bucket == "rejected":
            rejected_count += 1
            await _done("not_same_model")
            return

        quote = payload_to_competitor_quote(
            extracted,
            match_score=decision.match_score,
            extraction_tier=tier_info,
            source=cand.get("source", "searxng"),
            store_bucket=gate.bucket,
            variant_diff_badges=gate.badges,
            variant_note=gate.variant_note,
        )
        # Appended here (not after gather) so a slow store cannot discard the finished ones
        quotes.append(quote)
        await _emit_quote(quote)
        if quote.store_bucket == "variant_mismatch":
            await _done("different_variant", quote.listed_price)
        elif quote.store_bucket == "unverified":
            await _done("unconfirmed", quote.listed_price)
        else:
            await _done("found" if extracted.in_stock else "out_of_stock", quote.listed_price)

    async def _evaluate_with_timeout(idx: int, cand: dict[str, Any], store: dict[str, str]) -> None:
        try:
            await asyncio.wait_for(_evaluate_candidate(idx, cand, store), timeout=PER_STORE_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            await _emit("store_done", {**store, "status": "timeout", "price": None})

    tasks = {
        asyncio.create_task(_evaluate_with_timeout(i, c, s)): s
        for i, (c, s) in enumerate(zip(ranked_candidates, stores))
    }
    if tasks:
        done, pending = await asyncio.wait(tasks, timeout=DISCOVERY_BUDGET_SECONDS)
        for task in pending:
            task.cancel()
            await _emit("store_done", {**tasks[task], "status": "timeout", "price": None})
        if pending:
            errors.append(f"Some store lookups timed out within {DISCOVERY_BUDGET_SECONDS:.0f}s budget")
        for task in done:
            if task.exception() is not None:
                logger.warning("Store lookup for %s failed: %s", tasks[task]["domain"], task.exception())
                await _emit("store_done", {**tasks[task], "status": "blocked", "price": None})

    response = DiscoverStoresResponse(
        query=query,
        quotes=quotes,
        confirm_links=confirm_links,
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
