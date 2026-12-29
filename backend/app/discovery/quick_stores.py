"""Myntra, read through its open listing pages per brand and kind."""
from __future__ import annotations

import json
import re
import time
from typing import Any

from app.discovery.store_adapters import AdapterOutcome, QueryBundle, StoreAdapter, _http_get, _make_hit
from app.matching.consumables import base_name, read_consumable
from app.schemas.extraction import ClientPayload
from app.services.product_matcher import extract_variant_specs_from_title

def _words(text: str) -> list[str]:
    """Words of a name, without pack sizes."""
    if read_consumable(text):
        text = base_name(text)
    text = re.sub(r"\b\d+(?:\.\d+)?\s*(?:kg|gm?s?|ml|l|ltr|litres?|pcs|gb|tb)\b", " ", text.lower())
    return re.findall(r"[a-z0-9]+", text)


def added_words(name: str, wanted: str) -> list[str]:
    """Words a plain shelf name has beyond ours. "Gold Care" is not "Gold"."""
    ours = set(_words(wanted))
    return [w for w in _words(name) if w not in ours and w not in ("pack", "of", "x") and not w.isdigit()]


def read_myntra_listing(html: str) -> list[dict[str, Any]]:
    """Products on a Myntra listing page. When it found nothing it lists something else, so those are dropped."""
    m = re.search(r"window\.__myx = (\{.*?\})</script>", html, re.S)
    try:
        results = json.loads(m.group(1))["searchData"]["results"] if m else {}
    except (ValueError, KeyError, TypeError):
        results = {}
    hits = []
    for p in results.get("products") or []:
        if not (p.get("productName") and p.get("price") and p.get("landingPageUrl")):
            continue
        name, color = " ".join(p["productName"].split()), p.get("primaryColour")
        specs = {**extract_variant_specs_from_title(name), "extraction_tier": "tier0_store_search"}
        if color:
            specs["color"] = color
        hits.append(_make_hit(ClientPayload(
            retailer="myntra", url=f"https://www.myntra.com/{p['landingPageUrl']}", title=name, brand=p.get("brand"),
            sku=str(p.get("productId") or ""), listed_price=float(p["price"]),
            mrp=float(p["mrp"]) if (p.get("mrp") or 0) > p["price"] else None,
            in_stock=any(i.get("available") for i in p.get("inventoryInfo") or []) or not p.get("inventoryInfo"),
            variant_specs=specs, source="server")))
    return [] if "No results found" in str(results.get("templateMessage") or "") else hits


class MyntraAdapter(StoreAdapter):
    store_id = "myntra"
    store_name = "Myntra"
    domain = "myntra.com"
    categories = ("fashion", "beauty")

    async def search(self, query: str | QueryBundle, pincode: str | None = None) -> AdapterOutcome:
        qb, t0 = self._coerce_bundle(query), time.perf_counter()
        words = _words(qb.core_model)
        url = f"https://www.myntra.com/{'-'.join(words[:6])}"
        code, body, err = await _http_get(url)
        hits = read_myntra_listing(body) if code == 200 and not err else []
        # The listing is loose ("nike-revolution" also shows socks): keep names that share most of our words
        hits = [h for h in hits if sum(w in _words(f"{h['_payload'].brand or ''} {h['title']}") for w in words) >= 0.75 * len(words)]
        return self._outcome_from_http(status_code=code, err=err, hits=hits[:8], search_url=url, t0=t0, is_accessory=qb.is_accessory)
