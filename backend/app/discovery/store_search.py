"""Search a store's own catalog. A store's search returns its exact product names, prices, stock and IDs,
which Google results often miss. Only requests the store's robots.txt allows are sent, one per store.

Reliance Digital and JioMart run on Fynd: the item fields below (name, url, price.effective, sellable,
attributes.identifier.ean) are the platform's own. JioMart prices depend on the delivery pincode, so it is
searched only when the shopper typed one; the server never picks an address."""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from urllib.parse import quote, urljoin

from app.fetch.guards import server_fetch_refusal
from app.fetch.robots import RobotsDisallowedError, ensure_allowed
from app.services.rate_guard import note_refusal
from app.schemas.extraction import ClientPayload
from app.services.product_matcher import extract_variant_specs_from_title
from app.services.quick_commerce_engine import sanitize_pincode
from app.services.universal_scraper import detect_retailer_key

logger = logging.getLogger(__name__)

TIMEOUT_S = 12.0
TIER = "tier0_store_search"


async def _get(url: str, headers: dict[str, str] | None = None) -> str | None:
    # shortcut: one request per store per discovery (results are cached 6h); add DomainLimiter if this runs in bulk
    if server_fetch_refusal(url):
        return None
    try:
        await ensure_allowed(url)
    except RobotsDisallowedError:
        return None
    try:
        from curl_cffi.requests import AsyncSession

        async with AsyncSession(impersonate="chrome") as s:
            r = await s.get(url, timeout=TIMEOUT_S, headers=headers or {}, allow_redirects=False)
    except Exception as exc:  # network: this store adds nothing this time
        logger.debug("store search %s failed: %s", url, exc)
        return None
    if r.status_code in (403, 429, 503):
        await note_refusal(url, r.status_code, r.headers.get("retry-after"))
    return r.text if r.status_code == 200 else None


def fynd_items_to_hits(items: list[Any], base_url: str) -> list[dict[str, Any]]:
    """Fynd catalog items -> search hits that carry the store's own price, so no page fetch is needed."""
    hits = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        name = " ".join(str(item.get("name") or "").split())
        price_info = item.get("price") or {}
        price = (price_info.get("effective") or {}).get("min")
        mrp = (price_info.get("marked") or {}).get("min")
        path = item.get("url") or (f"/product/{item['slug']}/" if item.get("slug") else "")
        if not name or not isinstance(price, (int, float)) or price <= 0 or not path:
            continue
        url = urljoin(base_url, str(path).split("?")[0])
        specs = {**extract_variant_specs_from_title(name), "extraction_tier": TIER}
        eans = ((item.get("attributes") or {}).get("identifier") or {}).get("ean") or []
        if isinstance(eans, list) and eans:
            specs["gtin"] = str(eans[0])  # the matcher validates it
        payload = ClientPayload(
            retailer=detect_retailer_key(url),
            url=url,
            title=name[:300],
            brand=(item.get("brand") or {}).get("name") if isinstance(item.get("brand"), dict) else None,
            sku=str(item.get("item_code") or item.get("uid") or "")[:64],
            listed_price=float(price),
            mrp=float(mrp) if isinstance(mrp, (int, float)) and mrp >= price else None,
            in_stock=bool(item.get("sellable")),
            variant_specs=specs,
            source="server",
        )
        hits.append({"url": url, "title": name, "snippet": "", "source": "store_search", "_payload": payload})
    return hits


def reliance_items_from_html(html: str) -> list[Any]:
    """Reliance Digital renders search results into `window.__INITIAL_STATE__` on the server."""
    marker = "window.__INITIAL_STATE__="
    start = (html or "").find(marker)
    if start < 0:
        return []
    try:
        state, _ = json.JSONDecoder(strict=False).raw_decode(html[start + len(marker):])
    except ValueError:
        return []
    lists = ((state.get("productListingPage") or {}).get("productlists") or {}) if isinstance(state, dict) else {}
    return lists.get("items") or []


async def search_reliance_digital(query: str, pincode: str | None) -> list[dict[str, Any]]:
    base = "https://www.reliancedigital.in"
    html = await _get(f"{base}/products?q={quote(query)}")
    return fynd_items_to_hits(reliance_items_from_html(html or ""), base)


async def search_jiomart(query: str, pincode: str | None) -> list[dict[str, Any]]:
    if not pincode:
        return []
    base = "https://www.jiomart.com"
    body = await _get(f"{base}/ext/vertex/application/api/v1.0/products?q={quote(query)}&page_size=12",
                      headers={"Referer": f"{base}/", "x-location-detail": json.dumps({"pincode": pincode})})
    try:
        items = json.loads(body or "{}").get("items") or []
    except ValueError:
        return []
    return fynd_items_to_hits(items, base)


SEARCHERS = (search_reliance_digital, search_jiomart)


async def search_stores(query: str, pincode: str | None) -> list[dict[str, Any]]:
    """Every store search at once; a failing store returns nothing and never stops the others."""
    pin = sanitize_pincode(pincode)
    results = await asyncio.gather(*(s(query, pin) for s in SEARCHERS), return_exceptions=True)
    return [hit for r in results if isinstance(r, list) for hit in r]
