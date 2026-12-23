"""Can this exact item be delivered to the shopper's pincode? Asks the check the store's own product page runs.

A store's search index often says "available" for an item its page cannot sell, so search results alone never
prove stock. No answer (blocked, changed, unknown store) is None, never a guess."""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from app.fetch.guards import server_fetch_refusal
from app.fetch.robots import RobotsDisallowedError, ensure_allowed
from app.services.rate_guard import note_refusal
from app.services.quick_commerce_engine import sanitize_pincode

logger = logging.getLogger(__name__)

TIMEOUT_S = 8.0


@dataclass(frozen=True)
class Availability:
    buyable: bool
    note: str
    delivery: str | None = None


async def _request(url: str, *, referer: str, body: dict | None = None) -> dict[str, Any] | None:
    if server_fetch_refusal(url):
        return None
    try:
        await ensure_allowed(url)
        from curl_cffi.requests import AsyncSession

        async with AsyncSession(impersonate="chrome") as s:
            kw: dict[str, Any] = {"timeout": TIMEOUT_S, "headers": {"Referer": referer, "Origin": referer.rstrip("/")}}
            r = await (s.post(url, json=body, **kw) if body is not None else s.get(url, **kw))
        if r.status_code in (403, 429, 503):
            await note_refusal(url, r.status_code, r.headers.get("retry-after"))
        data = json.loads(r.text) if r.status_code == 200 else None
    except RobotsDisallowedError:
        return None
    except Exception as exc:  # network or format: the caller treats it as "not confirmed"
        logger.info("availability check %s failed: %s", urlparse(url).netloc, type(exc).__name__)
        return None
    return data if isinstance(data, dict) else None


def read_reliance(data: dict[str, Any] | None, article: str, pincode: str) -> Availability | None:
    d = (data or {}).get("data") or {}
    item = next((a for a in d.get("articles") or [] if str(a.get("article_id")) == article), None)
    if item is None or "error" not in item:
        return None
    kind = (item["error"] or {}).get("type")
    if kind is None:
        by = ((item.get("promise") or {}).get("formatted") or {}).get("max")
        return Availability(True, f"In stock for {pincode}", f"By {by}" if by else None)
    if kind != "OutOfStockError":
        return None
    where = " Some nearby stores may have it." if item.get("available_at_rrl_store") else ""
    return Availability(False, f"Not available online for {pincode}.{where}")


def read_vijaysales(data: dict[str, Any] | None, sku: str, pincode: str) -> Availability | None:
    item = ((data or {}).get("data") or {}).get(sku)
    if not isinstance(item, dict) or not isinstance(item.get("isServiceable"), bool):
        return None
    if item["isServiceable"]:
        promise = item.get("bikerDeliveryPromise")
        return Availability(True, f"In stock for {pincode}", promise if isinstance(promise, str) else None)
    if item.get("storePickupList"):
        return Availability(False, f"Store pickup only near {pincode}")
    return Availability(False, f"Not available for {pincode}")


async def check_availability(url: str, sku: str, pincode: str | None) -> Availability | None:
    """The store's own answer for one item and pincode, or None when it has no check we may use."""
    pin = sanitize_pincode(pincode)
    host = (urlparse(url).hostname or "").removeprefix("www.")
    if not pin:
        return None
    if host == "reliancedigital.in":
        base = "https://www.reliancedigital.in/"
        if not re.fullmatch(r"\d{9}", sku or ""):  # a page lists its own id; stock is kept by article number
            slug = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
            product = await _request(f"{base}ext/raven-api/catalog/v1.0/products/{slug}", referer=base)
            sku = str((product or {}).get("item_code") or "")
            if not sku.isdigit():
                return None
        body = {"articles": [{"article_id": sku, "custom_json": {}, "quantity": 1}], "phone_number": "0",
                "pincode": pin, "request_page": "pdp"}
        return read_reliance(await _request(f"{base}ext/raven-api/inventory/multi/articles-v2", referer=base, body=body),
                             sku, pin)
    if host == "vijaysales.com" and (m := re.search(r"/p/(?:P\d+/)?(\d+)/", url)):
        api = f"https://oms.vijaysales.systems/v1/servicability?pincode={pin}&vanNo={m.group(1)}&storeList=true"
        return read_vijaysales(await _request(api, referer="https://www.vijaysales.com/"), m.group(1), pin)
    return None
