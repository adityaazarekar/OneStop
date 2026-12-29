"""Common StoreAdapter interface, multi-query generator, and direct Indian store adapters.

Each adapter exposes:
  - `search(query, pincode) -> AdapterOutcome`
  - `fetch_product(url, pincode) -> ClientPayload | None`

Extraction order: structured JSON / hydration (`__INITIAL_STATE__`, `__NEXT_DATA__`, Fynd, Unbxd,
Typesense, Shopify `.json`, Tata CLiQ API) -> SSR DOM (`selectolax`) -> pooled stealth browser
(`FetchOrchestrator`). Every outbound request passes `server_fetch_refusal` and `ensure_allowed`
(`robots.txt`). Never returns a silent empty: every run records an explicit `StoreTerminalStatus`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import quote, quote_plus, urljoin, urlparse

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.fetch.guards import server_fetch_refusal
from app.matching.consumables import read_consumable
from app.fetch.robots import RobotsDisallowedError, SitePausedError, ensure_allowed
from app.services.rate_guard import note_refusal
from app.schemas.extraction import ClientPayload, ProductCard, StoreCheckStatus, StoreTerminalStatus
from app.services.product_identity import extract_model_codes, induce_product_identity_sync
from app.services.product_matcher import (
    _guess_category,
    extract_clean_brand,
    extract_variant_specs_from_title,
)
from app.services.quick_commerce_engine import sanitize_pincode
from app.services.universal_scraper import detect_retailer_key, extract_from_url, parse_price_decimal, running_discount

logger = logging.getLogger(__name__)

ADAPTER_TIMEOUT_S = 12.0
TIER_DIRECT = "tier0_store_search"

_MARKETING_TAIL_NOISE_RE = re.compile(
    r"\b(?:smarter\s+with\s+[^|,\-]+|lifetime\s+display\s+warranty|snapdragon[^|,\-]*|"
    r"mediatek[^|,\-]*|dimensity[^|,\-]*|bionic[^|,\-]*|amoled[^|,\-]*|battery[^|,\-]*|"
    r"fast\s+charging[^|,\-]*|ai\s+camera[^|,\-]*|no\s+cost\s+emi[^|,\-]*)\b",
    re.I,
)
_COLOR_WORDS_RE = re.compile(
    r"\b((?:black|white|green|blue|pink|red|silver|gold|grey|gray|purple|violet|titanium|"
    r"midnight|starlight|yellow|orange|brown|beige|cream|mint|coral|teal|cyan|navy|graphite|"
    r"obsidian|hazel|porcelain|peony|ultramarine|desert|natural|arctic|nebula|emerald|velvet|"
    r"silk|satin|eclipse|dawn|ocean|mist|frost|shadow|bronze|copper)(?:\s+[a-z]{3,12})?)\b",
    re.I,
)
_ACCESSORY_TITLE_RE = re.compile(
    r"\b(?:back\s+cover|back\s+case|flip\s+cover|flip\s+case|tempered\s+glass|screen\s+guard|"
    r"screen\s+protector|camera\s+lens\s+protector|pouch|holster|skin\s+wrap|bumper\s+case|"
    r"defender\s+case|silicone\s+case|shockproof\s+case)\b",
    re.I,
)
_STORE_LOCAL_SKU_RE = re.compile(r"^(?:B0[A-Z0-9]{8}|MOB[A-Z0-9]{10,}|ITM[A-Z0-9]{10,})$", re.I)

BRAND_OFFICIAL_STORES: dict[str, tuple[str, str, str | None]] = {
    # brand_lower -> (store_id, display_name, product_url_template_or_domain)
    "oneplus": ("oneplus_in", "OnePlus India", "https://www.oneplus.in/{slug}"),
    "samsung": ("samsung_official", "Samsung India", "https://www.samsung.com/in/"),
    "apple": ("apple_official", "Apple India", "https://www.apple.com/in/"),
    "lg": ("lg_official", "LG India", "https://www.lg.com/in/"),
    "sony": ("sony_official", "Sony India", "https://shopatsc.com"),
    "boat": ("boat", "boAt Official", "https://www.boat-lifestyle.com"),
    "dyson": ("dyson_in", "Dyson India", "https://www.dyson.in"),
    "nike": ("nike_official", "Nike India", "https://www.nike.com/in/"),
    "adidas": ("adidas_official", "Adidas India", "https://www.adidas.co.in/"),
    "lenovo": ("lenovo_in", "Lenovo India", "https://www.lenovo.com/in/en/"),
    "hp": ("hp_in", "HP India", "https://www.hp.com/in-en/"),
    "dell": ("dell_in", "Dell India", "https://www.dell.com/en-in"),
}


@dataclass(frozen=True)
class QueryBundle:
    """Multiple clean search queries generated per product (never a 20-word marketing title)."""

    brand: str
    core_model: str
    full_variant: str
    model_and_spec: str
    identifiers: tuple[str, ...] = ()
    is_accessory: bool = False
    category: str = "general"

    def ordered_queries(self) -> list[str]:
        seen: list[str] = []
        for q in (self.full_variant, self.model_and_spec, self.core_model, *self.identifiers):
            clean = " ".join((q or "").split()).strip()
            if len(clean) >= 3 and clean.lower() not in {s.lower() for s in seen}:
                seen.append(clean)
        return seen


@dataclass
class AdapterOutcome:
    store_id: str
    store_name: str
    domain: str
    status: StoreTerminalStatus
    reason: str
    hits: list[dict[str, Any]] = field(default_factory=list)
    search_url: str | None = None
    retryable: bool = False
    ms: int = 0

    def to_check_status(self) -> StoreCheckStatus:
        best_price: float | None = None
        best_url: str | None = None
        for h in self.hits:
            p = h.get("_payload")
            if isinstance(p, ClientPayload):
                best_url = best_url or p.url
                if p.listed_price and p.listed_price > 0:
                    best_price = p.listed_price
                    best_url = p.url
                    break
            elif h.get("url"):
                best_url = best_url or h["url"]
        return StoreCheckStatus(
            store_id=self.store_id,
            store_name=self.store_name,
            domain=self.domain,
            status=self.status,
            reason=self.reason,
            retryable=self.retryable,
            search_url=self.search_url,
            best_url=best_url,
            listed_price=best_price,
            ms=self.ms,
        )


def _extract_color_hint(title: str, specs: dict[str, Any]) -> str:
    sel = (specs or {}).get("selected_attrs") or {}
    if isinstance(sel.get("color"), dict) and sel["color"].get("value"):
        return str(sel["color"]["value"]).strip()
    if (specs or {}).get("color"):
        return str(specs["color"]).strip()
    # Check pipe/comma segments from right to left for clean color names (e.g. "| Green Silk")
    parts = [p.strip() for p in re.split(r"[|,()]", title or "") if p.strip()]
    for seg in reversed(parts):
        if len(seg.split()) <= 3 and not re.search(r"\d", seg):
            if _COLOR_WORDS_RE.search(seg):
                return seg
    return ""


def _code_as_written(code: str, title: str) -> str:
    """The title's own spelling of a normalised model code: "q19fwze" -> "US-Q19FWZE"."""
    m = re.search(r"(?:\b[A-Za-z]{1,4}-)?\b" + r"[\s./_-]?".join(map(re.escape, code)) + r"\b", title, re.I)
    return m.group(0) if m else code.upper()


_QUANTITY_RE = re.compile(r"\b(?![345]G\b)\d+(?:\.\d+)?\s*(?:kg|g|gm|gms|ml|l|ltr|litres?)\b", re.I)
_DELIVERY_APPS = ("zepto", "blinkit", "instamart", "bigbasket")
_ELECTRONICS = ("smartphone", "laptop", "audio", "tv", "tablet", "wearable", "appliances", "electronics")


def query_variants(qb: QueryBundle) -> list[QueryBundle]:
    """The searches worth sending to a store: the model number when there is one, the model, and the exact variant
    (a store with twenty versions of a phone may not list ours on the first page)."""
    texts = [*qb.identifiers[:1], qb.core_model] if qb.identifiers else [qb.core_model, qb.full_variant]
    unique = {t.lower(): t for t in reversed(texts) if t}
    return [replace(qb, core_model=t, model_and_spec=t if t != qb.core_model else qb.model_and_spec) for t in reversed(list(unique.values()))]


def build_query_bundle(payload: ClientPayload, card: ProductCard | None = None) -> QueryBundle:
    """Build 3-4 concise, high-recall queries from product identity + variant specs + SKU/GTIN."""
    title = (payload.title or "").strip()
    specs = dict(payload.variant_specs or {})
    title_specs = extract_variant_specs_from_title(title)
    for k, v in title_specs.items():
        specs.setdefault(k, v)

    brand = extract_clean_brand(payload.brand, title, domain=payload.url)
    identity = induce_product_identity_sync(
        title=title,
        brand=brand,
        specs=specs,
        url=payload.url,
        listed_price=payload.listed_price,
    )
    core = (card.search_name if card and card.search_name else identity.core_model_query or "").strip()
    if card and card.model_name and not card.search_name and card.model_name.lower() not in core.lower():
        core = card.model_name  # the brand is put in front below
    if not core or len(core) < 3:
        head = re.split(r"\s*[|(\[]\s*", title)[0].strip()
        core = _MARKETING_TAIL_NOISE_RE.sub("", head).strip()[:70]
    if brand and not core.lower().startswith(brand.lower()):
        core = f"{brand} {core}".strip()
    # "Phone 3a 5G" finds nothing on Flipkart, "Phone 3a" does; the matcher still checks connectivity
    core = " ".join(re.sub(r"\b[45]G\b", " ", core, flags=re.I).split()) or core
    core = re.sub(r"(?<=[A-Za-z0-9])\+(?=\s|$)", " Plus", core)  # store searches drop the "+" and answer with the plain S26

    ram = specs.get("ram_gb")
    storage = specs.get("storage_gb")
    size = specs.get("size")
    tonnage = specs.get("tonnage")
    screen = specs.get("screen_size_inches")
    color = _extract_color_hint(title, specs)

    spec_tokens: list[str] = []
    food = read_consumable(title, specs)
    if food:
        if food.contents:
            core = title
        spec_tokens.extend(v for v in (food.flavour, food.pack) if v and not food.contents)
        color = None
    elif ram:
        spec_tokens.append(f"{ram}GB")
    if storage and not food:
        spec_tokens.append(f"{storage // 1024}TB" if int(storage) >= 1024 and int(storage) % 1024 == 0 else f"{storage}GB")
    elif tonnage:
        spec_tokens.append(f"{tonnage:g} Ton")
    elif screen:
        spec_tokens.append(f"{screen:g} inch")
    elif size and not food:
        spec_tokens.append(str(size))
    elif not food and (quantity := _QUANTITY_RE.search(title)):
        spec_tokens.append(quantity.group(0))
    spec_tokens = [t for t in spec_tokens if t.lower() not in core.lower()]

    model_and_spec = " ".join([core, *spec_tokens]).strip()
    full_variant = " ".join([model_and_spec, color]).strip() if color else model_and_spec

    ids: list[str] = []
    for key in ("gtin", "ean", "mpn", "model_number"):
        val = str(specs.get(key) or "").strip()
        if len(val) >= 5 and val not in ids:
            ids.append(val)
    codes = extract_model_codes(title) | {str(c) for c in specs.get("model_codes") or []}
    for mc in sorted(codes, key=lambda c: (-len(c), c)):
        if len(mc) >= 5 and not _STORE_LOCAL_SKU_RE.match(mc):
            q_mc = f"{brand} {_code_as_written(mc, title)}".strip()
            if q_mc not in ids:
                ids.append(q_mc)
    # A store's own item number ("314520") finds nothing anywhere else
    if payload.sku and len(payload.sku) >= 5 and payload.sku.lower() in title.lower() and not _STORE_LOCAL_SKU_RE.match(payload.sku):
        q_sku = f"{brand} {payload.sku}".strip()
        if q_sku not in ids:
            ids.append(q_sku)

    is_acc = identity.product_type.startswith("accessory_or_part:") or bool(_ACCESSORY_TITLE_RE.search(title))
    guess = _guess_category(f"{core} {title}")
    if food:
        cat = "grocery"
    elif card and card.category:
        # The card knows the kind of store; the title words may know the shelf
        cat = guess if card.category == "electronics" else card.category
    elif payload.retailer in _DELIVERY_APPS and guess == "electronics":  # "electronics" is the guess when no word helps
        cat = "grocery"
    else:
        cat = guess
    return QueryBundle(
        brand=brand,
        core_model=core,
        full_variant=full_variant,
        model_and_spec=model_and_spec,
        identifiers=tuple(ids[:2]),
        is_accessory=is_acc,
        category=cat,
    )


async def _http_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout_s: float = ADAPTER_TIMEOUT_S,
    check_robots: bool = True,
) -> tuple[int, str, str]:
    """Perform a single robots.txt-checked HTTP GET via curl_cffi. Returns (status_code, body, error_tag)."""
    if refusal := server_fetch_refusal(url):
        return 0, "", f"refused:{refusal}"
    if check_robots:
        try:
            await ensure_allowed(url)
        except SitePausedError:
            return -1, "", "paused"
        except RobotsDisallowedError:
            return -1, "", "robots_disallowed"
    try:
        from curl_cffi.requests import AsyncSession

        req_headers = {
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-IN,en;q=0.9",
            **(headers or {}),
        }
        async with AsyncSession(impersonate="chrome") as s:
            r = await asyncio.wait_for(
                s.get(url, timeout=timeout_s, headers=req_headers, allow_redirects=True),
                timeout=timeout_s + 1.5,
            )
            body = r.text or ""
            if r.status_code in (403, 429, 503):
                await note_refusal(url, r.status_code, r.headers.get("retry-after"))
                return r.status_code, body, f"http_{r.status_code}"
            if r.status_code == 200 and len(body) < 18000 and re.search(
                r"access denied|verify you are human|cf-challenge|captcha|akamai", body, re.I
            ):
                await note_refusal(url, 403)
                return r.status_code, body, "challenge_detected"
            return r.status_code, body, ""
    except asyncio.TimeoutError:
        return 0, "", "timeout"
    except Exception as exc:
        logger.debug("Adapter GET %s failed: %s", url, exc)
        return 0, "", f"network:{type(exc).__name__}"


def _make_hit(payload: ClientPayload, *, source: str = "store_search") -> dict[str, Any]:
    return {
        "url": payload.url,
        "title": payload.title,
        "snippet": f"₹{payload.listed_price:,.0f}" if payload.listed_price else "",
        "source": source,
        "_payload": payload,
    }


def _filter_accessory_hits(hits: list[dict[str, Any]], is_accessory_query: bool) -> list[dict[str, Any]]:
    if is_accessory_query:
        return hits
    return [h for h in hits if not _ACCESSORY_TITLE_RE.search(h.get("title") or "")]


# ── Pure Deterministic Parsers (100% offline unit-testable) ─────────────────


def parse_flipkart_search_html(html: str, pincode: str | None = None) -> list[dict[str, Any]]:
    """Parse Flipkart `/search?q=` `window.__INITIAL_STATE__` JSON (with SSR DOM card fallback)."""
    hits: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    marker = "window.__INITIAL_STATE__ = "
    idx = (html or "").find(marker)
    if idx >= 0:
        try:
            state, _ = json.JSONDecoder(strict=False).raw_decode(html[idx + len(marker) :])
            page_data = (((state.get("pageDataV4") or {}).get("page") or {}).get("data") or {})
            for slot_list in page_data.values():
                if not isinstance(slot_list, list):
                    continue
                for slot in slot_list:
                    products = (((slot or {}).get("widget") or {}).get("data") or {}).get("products") or []
                    for prod in products:
                        val = ((prod or {}).get("productInfo") or {}).get("value") or {}
                        if not isinstance(val, dict):
                            continue
                        titles = val.get("titles") or {}
                        main_t = str(titles.get("title") or "").strip()
                        sub_t = str(titles.get("newSubtitle") or titles.get("subtitle") or "").strip()
                        full_t = f"{main_t} ({sub_t})" if (sub_t and sub_t.lower() not in main_t.lower()) else main_t
                        pricing = val.get("pricing") or {}
                        final_p = parse_price_decimal((pricing.get("finalPrice") or {}).get("value"))
                        mrp_p = parse_price_decimal((pricing.get("mrp") or {}).get("value"))
                        for row in pricing.get("prices") or []:  # Flipkart serves either layout
                            if not isinstance(row, dict):
                                continue
                            if row.get("strikeOff"):
                                mrp_p = mrp_p or parse_price_decimal(row.get("value"))
                            else:
                                final_p = final_p or parse_price_decimal(row.get("value"))
                        raw_url = str(val.get("baseUrl") or val.get("smartUrl") or "").strip()
                        if not full_t or not final_p or final_p <= 0 or not raw_url:
                            continue
                        if raw_url.startswith("http://dl.flipkart.com/dl/"):
                            raw_url = "https://www.flipkart.com/" + raw_url.removeprefix("http://dl.flipkart.com/dl/")
                        elif raw_url.startswith("/"):
                            raw_url = f"https://www.flipkart.com{raw_url}"
                        clean_url = raw_url.split("&otracker=")[0].split("&iid=")[0]
                        if clean_url in seen_urls:
                            continue
                        seen_urls.add(clean_url)
                        avail = str((val.get("availability") or {}).get("displayState") or "").upper()
                        in_stock = avail not in ("OUT_OF_STOCK", "COMING_SOON", "TEMPORARILY_UNAVAILABLE")
                        key_specs = " ".join(str(x) for x in (val.get("keySpecs") or []) if x)
                        specs = {**extract_variant_specs_from_title(f"{full_t} {key_specs}"), "extraction_tier": TIER_DIRECT}
                        pid_m = re.search(r"pid=([A-Z0-9]+)", raw_url)
                        sku = pid_m.group(1) if pid_m else str(val.get("id") or "")[:64]
                        payload = ClientPayload(
                            retailer="flipkart",
                            url=clean_url,
                            title=full_t[:300],
                            brand=extract_clean_brand(titles.get("superTitle"), full_t),
                            sku=sku,
                            listed_price=float(final_p),
                            mrp=float(mrp_p) if mrp_p and mrp_p >= final_p else None,
                            pincode=pincode,
                            in_stock=in_stock,
                            variant_specs=specs,
                            source="server",
                        )
                        hits.append(_make_hit(payload))
        except Exception as exc:
            logger.debug("Flipkart __INITIAL_STATE__ parse fallback to DOM: %s", exc)

    if hits:
        return hits

    tree = HTMLParser(html or "")
    for a in tree.css("a[href*='/p/itm']"):
        href = a.attributes.get("href") or ""
        url = urljoin("https://www.flipkart.com", href.split("&otracker=")[0])
        if url in seen_urls:
            continue
        title_el = a.css_first("div.KzDlHZ, div._4rR01T, a.wjcEIp")
        title = (title_el.text(strip=True) if title_el else (a.attributes.get("title") or a.text(strip=True)))[:260]
        price_el = a.css_first("div.Nx9bqj, div._30jeq3")
        price_dec = parse_price_decimal(price_el.text(strip=True) if price_el else None)
        if not title or len(title) < 6 or not price_dec or price_dec <= 0:
            continue
        seen_urls.add(url)
        in_stock = "unavailable" not in a.text(strip=True).lower() and "out of stock" not in a.text(strip=True).lower()
        payload = ClientPayload(
            retailer="flipkart",
            url=url,
            title=title,
            brand=extract_clean_brand(None, title),
            listed_price=float(price_dec),
            pincode=pincode,
            in_stock=in_stock,
            variant_specs={**extract_variant_specs_from_title(title), "extraction_tier": TIER_DIRECT},
            source="server",
        )
        hits.append(_make_hit(payload))
    return hits


def parse_amazon_search_html(html: str, pincode: str | None = None) -> list[dict[str, Any]]:
    """Parse Amazon.in `/s?k=` SSR search result cards."""
    tree = HTMLParser(html or "")
    hits: list[dict[str, Any]] = []
    for card in tree.css('[data-component-type="s-search-result"]'):
        asin = (card.attributes.get("data-asin") or "").strip()
        if not asin:
            continue
        if card.css_first(".puis-sponsored-label-text"):
            continue
        # Phones and fashion put the brand in a heading of its own: "Apple" + "iPhone 17 256 GB: ..."
        headings = list(dict.fromkeys(h.text(strip=True) for h in card.css("h2") if h.text(strip=True)))
        title = " ".join(headings)
        p_el = card.css_first(".a-price:not(.a-text-price) .a-offscreen")
        price_dec = parse_price_decimal(p_el.text(strip=True) if p_el else None)
        mrp_el = card.css_first(".a-price.a-text-price .a-offscreen")
        mrp_dec = parse_price_decimal(mrp_el.text(strip=True) if mrp_el else None)
        if not title or not price_dec or price_dec <= 0:
            continue
        deliv = None
        for d_el in card.css("[aria-label*='delivery'], [aria-label*='Get it']"):
            lbl = (d_el.attributes.get("aria-label") or "").strip()
            if lbl:
                deliv = lbl[:70]
                break
        url = f"https://www.amazon.in/dp/{asin}"
        payload = ClientPayload(
            retailer="amazon_in",
            url=url,
            title=title[:300],
            brand=extract_clean_brand(None, title),
            sku=asin,
            listed_price=float(price_dec),
            mrp=float(mrp_dec) if mrp_dec and mrp_dec >= price_dec else None,
            pincode=pincode,
            delivery_estimate=deliv,
            in_stock=True,
            variant_specs={**extract_variant_specs_from_title(title), "extraction_tier": TIER_DIRECT},
            source="server",
        )
        hits.append(_make_hit(payload))
    return hits


def parse_poorvika_next_data(html: str, pincode: str | None = None) -> list[dict[str, Any]]:
    """Parse Poorvika `/s?q=` `#__NEXT_DATA__` Typesense product documents."""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html or "", re.S)
    if not m:
        return []
    try:
        nd = json.loads(m.group(1))
    except ValueError:
        return []
    results = ((((nd.get("props") or {}).get("pageProps") or {}).get("data") or {}).get("results") or [])
    hits: list[dict[str, Any]] = []
    for block in results:
        for row in (block.get("hits") or []) if isinstance(block, dict) else []:
            doc = (row or {}).get("document") or {}
            if not isinstance(doc, dict):
                continue
            name = " ".join(str(doc.get("name") or "").split())
            slug = str(doc.get("slug") or "").strip().strip("/")
            price_dec = parse_price_decimal(doc.get("special_price") or doc.get("price"))
            if price_dec and 0 < (cut := running_discount(doc.get("activation_offer"))) < price_dec:
                price_dec -= cut  # the shop shows the price after this cut
            mrp_raw = doc.get("price")
            mrp_dec = parse_price_decimal(mrp_raw) if isinstance(mrp_raw, (int, float, str)) else None
            if not name or not slug or not price_dec or price_dec <= 0:
                continue
            avail = str(doc.get("availability") or "").lower()
            in_stock = "out of stock" not in avail and "sold out" not in avail and bool(doc.get("sellable", 1))
            specs = {**extract_variant_specs_from_title(name), "extraction_tier": TIER_DIRECT}
            if doc.get("color"):
                col_raw = doc["color"]
                col_str = str(col_raw[0] if isinstance(col_raw, list) and col_raw else col_raw).strip()
                # The filter colour is only a family ("Black"); the name states the real one ("( Obsidian, 12GB-256GB )")
                named = re.search(r"\(\s*([A-Za-z][A-Za-z ]{2,30}?)\s*,", name)
                if named:
                    specs["color"] = named.group(1)
                elif col_str:
                    specs.setdefault("color", col_str)
            if doc.get("ean"):
                eans = doc["ean"] if isinstance(doc["ean"], list) else [doc["ean"]]
                if eans and str(eans[0]).strip():
                    specs["gtin"] = str(eans[0]).strip()
            url = f"https://www.poorvika.com/{slug}/p"
            payload = ClientPayload(
                retailer="poorvika",
                url=url,
                title=name[:300],
                brand=extract_clean_brand(doc.get("brand_name"), name),
                sku=str(doc.get("item_code") or doc.get("code") or "")[:64],
                listed_price=float(price_dec),
                mrp=float(mrp_dec) if mrp_dec and mrp_dec >= price_dec else None,
                pincode=pincode,
                in_stock=in_stock,
                seller_name="Poorvika Mobiles",
                variant_specs=specs,
                source="server",
            )
            hits.append(_make_hit(payload))
    return hits


_SAMSUNG_NAME_RE = re.compile(r"^(Galaxy .+?)\s+(\d+\s?[GT]B)\s*[|\uff5c]\s*(\d+\s?GB)\s+(.+)$")


def parse_samsung_buy_page(html: str, pincode: str | None = None) -> list[dict[str, Any]]:
    """Samsung's phone page lists every memory and colour, each with its own price and stock."""
    hits: list[dict[str, Any]] = []
    for raw in re.findall(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", html or "", re.S):
        if '"hasVariant"' not in raw:
            continue
        try:
            groups = json.loads(raw)
        except ValueError:
            continue
        for v in (v for g in (groups if isinstance(groups, list) else [groups]) for v in g.get("hasVariant") or []):
            offer, name = v.get("offers") or {}, _SAMSUNG_NAME_RE.match(str(v.get("name") or ""))
            price = parse_price_decimal(offer.get("price")) if isinstance(offer, dict) else None
            if not name or not price or price <= 0 or offer.get("priceCurrency") != "INR":
                continue
            model, storage, ram, colour = name.groups()
            title = f"Samsung {model} ({ram} RAM, {storage}, {colour})"
            image = str(v.get("image") or "")
            hits.append(_make_hit(ClientPayload(
                retailer="samsung_official", url=offer.get("url") or v.get("@id"), title=title, brand="Samsung",
                sku=str(v.get("sku") or "")[:64], listed_price=float(price), pincode=pincode,
                in_stock=str(offer.get("availability") or "").endswith("InStock"), seller_name="Samsung India",
                image_url=f"https:{image}" if image.startswith("//") else image or None,
                variant_specs={**extract_variant_specs_from_title(title), "color": colour,
                               "extraction_tier": TIER_DIRECT, "read_from_page": True},
                source="server")))
    return hits


def parse_vijaysales_unbxd_json(data: dict[str, Any], pincode: str | None = None) -> list[dict[str, Any]]:
    """Parse Vijay Sales Unbxd V2 search JSON (`response.products`)."""
    products = ((data or {}).get("response") or {}).get("products") or []
    hits: list[dict[str, Any]] = []
    for p in products:
        if not isinstance(p, dict):
            continue
        title = " ".join(str(p.get("title") or p.get("title1") or "").split())
        price_dec = parse_price_decimal(p.get("offerPrice") or p.get("price"))
        mrp_dec = parse_price_decimal(p.get("mrp"))
        url = str(p.get("productUrl") or "").strip()
        if not title or not price_dec or price_dec <= 0 or not url:
            continue
        if url.startswith("/"):
            url = f"https://www.vijaysales.com{url}"
        specs = {**extract_variant_specs_from_title(title), "extraction_tier": TIER_DIRECT}
        if p.get("colorExact") or p.get("color"):
            cval = p.get("colorExact") or p.get("color")
            specs.setdefault("color", str(cval[0] if isinstance(cval, list) and cval else cval))
        if p.get("ean"):
            eans = p["ean"] if isinstance(p["ean"], list) else [p["ean"]]
            if eans and str(eans[0]).strip():
                specs["gtin"] = str(eans[0]).strip()
        if p.get("warrantyTitle"):
            specs["warranty"] = str(p["warrantyTitle"])
        brand_raw = p.get("brand")
        brand_str = brand_raw[0] if isinstance(brand_raw, list) and brand_raw else (str(brand_raw) if brand_raw else None)
        avail = str(p.get("availability") or p.get("inStock") or "true").lower()
        in_stock = avail not in ("false", "0", "out of stock", "out_of_stock")
        payload = ClientPayload(
            retailer="vijaysales",
            url=url,
            title=title[:300],
            brand=extract_clean_brand(brand_str, title),
            sku=str(p.get("sku") or "")[:64],
            listed_price=float(price_dec),
            mrp=float(mrp_dec) if mrp_dec and mrp_dec >= price_dec else None,
            pincode=pincode,
            in_stock=in_stock,
            seller_name="Vijay Sales",
            variant_specs=specs,
            source="server",
        )
        hits.append(_make_hit(payload))
    return hits


def parse_shopify_suggest_json(
    data: dict[str, Any],
    base_url: str,
    pincode: str | None = None,
    *,
    is_inr_confirmed: bool = True,
) -> list[dict[str, Any]]:
    """Parse Shopify `/search/suggest.json?resources[type]=product` response.

    Never labels a foreign-currency Shopify price (e.g. CAD from swiftronicsinc.com) as INR.
    """
    products = (((data or {}).get("resources") or {}).get("results") or {}).get("products") or []
    hits: list[dict[str, Any]] = []
    for p in products:
        if not isinstance(p, dict):
            continue
        title = " ".join(str(p.get("title") or "").split())
        raw_url = str(p.get("url") or "").split("?")[0]
        price_dec = parse_price_decimal(p.get("price"))
        mrp_dec = parse_price_decimal(p.get("compare_at_price_max") or p.get("compare_at_price_min"))
        if not title or not raw_url:
            continue
        url = urljoin(base_url, raw_url)
        price_val = float(price_dec) if (is_inr_confirmed and price_dec and price_dec > 0) else None
        specs = {**extract_variant_specs_from_title(title), "extraction_tier": TIER_DIRECT}
        if not is_inr_confirmed:
            specs["price_unconfirmed"] = True
        payload = ClientPayload(
            retailer=detect_retailer_key(url),
            url=url,
            title=title[:300],
            brand=extract_clean_brand(p.get("vendor"), title, domain=url),
            sku=str(p.get("id") or "")[:64],
            listed_price=price_val,
            mrp=float(mrp_dec) if (is_inr_confirmed and mrp_dec and price_val and mrp_dec >= Decimal_or_float(price_val)) else None,
            pincode=pincode,
            in_stock=bool(p.get("available", True)),
            seller_name=str(p.get("vendor") or "").strip() or None,
            variant_specs=specs,
            source="server",
        )
        hits.append({"url": url, "title": title, "snippet": "", "source": "store_search", "_payload": payload})
    return hits


def Decimal_or_float(v: float):
    from decimal import Decimal
    return Decimal(str(v))


def parse_tatacliq_serp_json(data: dict[str, Any], pincode: str | None = None) -> list[dict[str, Any]]:
    """Parse Tata CLiQ `serpsearch` response (`searchresult`)."""
    items = (data or {}).get("searchresult") or []
    hits: list[dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        title = " ".join(str(it.get("productname") or it.get("title") or "").split())
        price_dec = parse_price_decimal(((it.get("price") or {}).get("sellingPrice") or {}).get("doubleValue") or (it.get("price") or {}).get("value"))
        mrp_dec = parse_price_decimal(((it.get("price") or {}).get("mrpPrice") or {}).get("doubleValue"))
        web_url = str(it.get("webURL") or it.get("url") or "").strip()
        if not title or not price_dec or price_dec <= 0 or not web_url:
            continue
        url = urljoin("https://www.tatacliq.com", web_url)
        in_stock = not bool(it.get("inStockFlag") is False or it.get("isOutOfStock"))
        payload = ClientPayload(
            retailer="tatacliq",
            url=url,
            title=title[:300],
            brand=extract_clean_brand(it.get("brandname"), title),
            sku=str(it.get("productId") or "")[:64],
            listed_price=float(price_dec),
            mrp=float(mrp_dec) if mrp_dec and mrp_dec >= price_dec else None,
            pincode=pincode,
            in_stock=in_stock,
            variant_specs={**extract_variant_specs_from_title(title), "extraction_tier": TIER_DIRECT},
            source="server",
        )
        hits.append(_make_hit(payload))
    return hits


def parse_croma_search_json(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse Croma's own search response. It states no stock, so hits carry no payload and the page is checked."""
    hits: list[dict[str, Any]] = []
    for p in (data or {}).get("products") or []:
        if not isinstance(p, dict):
            continue
        name = " ".join(str(p.get("name") or "").split())
        price = parse_price_decimal((p.get("price") or {}).get("value"))
        path = str(p.get("url") or "")
        if not name or "/p/" not in path or not price or price <= 1:  # delisted items are priced 0.01
            continue
        hits.append({
            "url": urljoin("https://www.croma.com", path), "title": name[:240],
            "snippet": f"₹{price:,.0f}", "price_hint": price, "source": "store_search",
        })
    return hits


def parse_snapdeal_search_html(html: str, pincode: str | None = None) -> list[dict[str, Any]]:
    """Parse Snapdeal `/search?keyword=` SSR product cards."""
    tree = HTMLParser(html or "")
    hits: list[dict[str, Any]] = []
    for card in tree.css(".product-tuple-listing"):
        t_el = card.css_first("p.product-title")
        a_el = card.css_first("a.dp-widget-link")
        p_el = card.css_first("span.product-price")
        if not t_el or not a_el or not p_el:
            continue
        title = t_el.text(strip=True)
        href = (a_el.attributes.get("href") or "").split("#")[0]
        raw_p = p_el.attributes.get("data-price") or p_el.text(strip=True)
        price_dec = parse_price_decimal(raw_p)
        if not title or not href or not price_dec or price_dec <= 0:
            continue
        payload = ClientPayload(
            retailer="snapdeal",
            url=urljoin("https://www.snapdeal.com", href),
            title=title[:300],
            brand=extract_clean_brand(None, title),
            listed_price=float(price_dec),
            pincode=pincode,
            in_stock=True,
            variant_specs={**extract_variant_specs_from_title(title), "extraction_tier": TIER_DIRECT},
            source="server",
        )
        hits.append(_make_hit(payload))
    return hits


# ── Common StoreAdapter Base & Concrete Implementations ─────────────────────


class StoreAdapter:
    """Common interface for every store in OneStop: `search(query, pincode)` + `fetch_product(url, pincode)`."""

    store_id: str = "generic"
    store_name: str = "Store"
    domain: str = ""
    categories: tuple[str, ...] = ("all",)
    several_queries: bool = False  # send every query of `query_variants`, not just the model name

    @staticmethod
    def _coerce_bundle(query: str | QueryBundle) -> QueryBundle:
        if isinstance(query, QueryBundle):
            return query
        q = " ".join(str(query or "").split())
        brand = extract_clean_brand(None, q)
        return QueryBundle(brand=brand, core_model=q, full_variant=q, model_and_spec=q)

    async def search(self, query: str | QueryBundle, pincode: str | None = None) -> AdapterOutcome:
        raise NotImplementedError

    async def fetch_product(self, url: str, pincode: str | None = None) -> ClientPayload | None:
        payload, _ = await extract_from_url(url, allow_tier2=True)
        if payload and pincode and not payload.pincode:
            payload.pincode = sanitize_pincode(pincode)
        return payload

    def _outcome_from_http(
        self,
        *,
        status_code: int,
        err: str,
        hits: list[dict[str, Any]],
        search_url: str,
        t0: float,
        is_accessory: bool = False,
    ) -> AdapterOutcome:
        ms = round((time.perf_counter() - t0) * 1000)
        filtered = _filter_accessory_hits(hits, is_accessory)
        if err == "timeout":
            return AdapterOutcome(self.store_id, self.store_name, self.domain, "TIMEOUT", "Timed out waiting for store response", search_url=search_url, retryable=True, ms=ms)
        if err in ("robots_disallowed", "paused", "challenge_detected") or status_code in (403, 429, 503):
            reason = "Disallowed by store robots.txt" if err == "robots_disallowed" else "Left alone for now" if err == "paused" else f"Blocked by anti-bot challenge ({err or status_code})"
            return AdapterOutcome(self.store_id, self.store_name, self.domain, "BLOCKED", reason, search_url=search_url, retryable=(err != "robots_disallowed"), ms=ms)
        if err.startswith("network:") or status_code >= 500 or status_code == 0:
            return AdapterOutcome(self.store_id, self.store_name, self.domain, "PARSE_ERROR", f"Store unreachable ({err or status_code})", search_url=search_url, retryable=True, ms=ms)
        if not filtered:
            return AdapterOutcome(self.store_id, self.store_name, self.domain, "NOT_LISTED", f"No matching product listed on {self.store_name}", search_url=search_url, ms=ms)
        any_in_stock = any(
            (h.get("_payload").in_stock if isinstance(h.get("_payload"), ClientPayload) else True)
            for h in filtered
        )
        st: StoreTerminalStatus = "FOUND_CLOSE" if any_in_stock else "OUT_OF_STOCK"
        reason = f"Found {len(filtered)} candidate(s) on {self.store_name}" if any_in_stock else f"Listed on {self.store_name}, currently out of stock"
        return AdapterOutcome(self.store_id, self.store_name, self.domain, st, reason, hits=filtered, search_url=search_url, ms=ms)


class AmazonStoreAdapter(StoreAdapter):
    store_id = "amazon_in"
    store_name = "Amazon India"
    domain = "amazon.in"
    several_queries = True

    async def search(self, query: str | QueryBundle, pincode: str | None = None) -> AdapterOutcome:
        qb = self._coerce_bundle(query)
        pin = sanitize_pincode(pincode)
        t0 = time.perf_counter()
        url = f"https://www.amazon.in/s?k={quote_plus(qb.model_and_spec or qb.core_model)}"
        code, body, err = await _http_get(url)
        hits = parse_amazon_search_html(body, pin) if code == 200 and not err else []
        return self._outcome_from_http(status_code=code, err=err, hits=hits, search_url=url, t0=t0, is_accessory=qb.is_accessory)

    async def fetch_product(self, url: str, pincode: str | None = None) -> ClientPayload | None:
        from app.scrapers.amazon_in import AmazonInScraper

        res = await AmazonInScraper().extract_product(url)
        if res.success and res.payload:
            if pincode and not res.payload.pincode:
                res.payload.pincode = sanitize_pincode(pincode)
            return res.payload
        return await super().fetch_product(url, pincode)


class FlipkartStoreAdapter(StoreAdapter):
    store_id = "flipkart"
    store_name = "Flipkart"
    domain = "flipkart.com"
    several_queries = True

    async def search(self, query: str | QueryBundle, pincode: str | None = None) -> AdapterOutcome:
        qb = self._coerce_bundle(query)
        pin = sanitize_pincode(pincode)
        t0 = time.perf_counter()
        # Query core_model first so Flipkart returns every storage/color variant in window.__INITIAL_STATE__
        url = f"https://www.flipkart.com/search?q={quote_plus(qb.core_model)}"
        code, body, err = await _http_get(url)
        hits = parse_flipkart_search_html(body, pin) if code == 200 and not err else []
        return self._outcome_from_http(status_code=code, err=err, hits=hits, search_url=url, t0=t0, is_accessory=qb.is_accessory)

    async def fetch_product(self, url: str, pincode: str | None = None) -> ClientPayload | None:
        from app.scrapers.flipkart import FlipkartScraper

        res = await FlipkartScraper().extract_product(url)
        if res.success and res.payload:
            if pincode and not res.payload.pincode:
                res.payload.pincode = sanitize_pincode(pincode)
            return res.payload
        return await super().fetch_product(url, pincode)


class RelianceDigitalAdapter(StoreAdapter):
    store_id = "reliance_digital"
    store_name = "Reliance Digital"
    domain = "reliancedigital.in"
    categories = _ELECTRONICS
    several_queries = True

    async def search(self, query: str | QueryBundle, pincode: str | None = None) -> AdapterOutcome:
        from app.discovery.store_search import fynd_items_to_hits, reliance_items_from_html

        qb = self._coerce_bundle(query)
        t0 = time.perf_counter()
        url = f"https://www.reliancedigital.in/products?q={quote(qb.core_model)}"
        code, body, err = await _http_get(url)
        hits = fynd_items_to_hits(reliance_items_from_html(body), "https://www.reliancedigital.in") if code == 200 and not err else []
        return self._outcome_from_http(status_code=code, err=err, hits=hits, search_url=url, t0=t0, is_accessory=qb.is_accessory)


class JioMartAdapter(StoreAdapter):
    store_id = "jiomart"
    store_name = "JioMart"
    domain = "jiomart.com"

    async def search(self, query: str | QueryBundle, pincode: str | None = None) -> AdapterOutcome:
        from app.discovery.store_search import fynd_items_to_hits

        qb = self._coerce_bundle(query)
        pin = sanitize_pincode(pincode)
        t0 = time.perf_counter()
        base = "https://www.jiomart.com"
        if not pin:
            return AdapterOutcome(
                self.store_id,
                self.store_name,
                self.domain,
                "NOT_DELIVERABLE_TO_PINCODE",
                "Enter a 6-digit pincode to check JioMart availability and price",
                search_url=f"{base}/search/{quote(qb.core_model)}",
            )
        headers: dict[str, str] = {"Referer": f"{base}/", "x-location-detail": json.dumps({"pincode": pin})}
        hits: list[dict[str, Any]] = []
        last_code, last_err, last_url = 200, "", f"{base}/search/{quote(qb.core_model)}"
        for q_str in dict.fromkeys((qb.full_variant, qb.core_model)):
            api_url = f"{base}/ext/vertex/application/api/v1.0/products?q={quote(q_str)}&page_size=24"
            last_url = api_url
            code, body, err = await _http_get(api_url, headers=headers)
            last_code, last_err = code, err
            if code == 200 and not err:
                try:
                    items = json.loads(body or "{}").get("items") or []
                except ValueError:
                    items = []
                batch = _filter_accessory_hits(fynd_items_to_hits(items, base), qb.is_accessory)
                hits.extend(batch)
                if hits:
                    break
        return self._outcome_from_http(status_code=last_code, err=last_err, hits=hits, search_url=last_url, t0=t0, is_accessory=qb.is_accessory)


class VijaySalesAdapter(StoreAdapter):
    store_id = "vijaysales"
    store_name = "Vijay Sales"
    domain = "vijaysales.com"
    categories = _ELECTRONICS
    several_queries = True
    _api_key: str = "bb8ef7667d38c04e8a81c80f4a43a998"
    _site_key: str = "ss-unbxd-aapac-prod-vijaysales-magento33881704883825"

    async def _refresh_unbxd_keys(self) -> None:
        code, html, _ = await _http_get("https://www.vijaysales.com/search-listing?q=phone")
        if code == 200 and html:
            mk = re.search(r'value="([a-f0-9]{24,40})"\s+id="unbxd-apiKey"', html)
            ms = re.search(r'value="(ss-unbxd-[^"]+)"\s+id="unbxd-siteKey"', html)
            if mk:
                VijaySalesAdapter._api_key = mk.group(1)
            if ms:
                VijaySalesAdapter._site_key = ms.group(1)

    async def search(self, query: str | QueryBundle, pincode: str | None = None) -> AdapterOutcome:
        qb = self._coerce_bundle(query)
        pin = sanitize_pincode(pincode)
        t0 = time.perf_counter()
        api_url = (
            f"https://search.unbxd.io/{self._api_key}/{self._site_key}/search"
            f"?q={quote_plus(qb.core_model)}&rows=12&version=V2"
        )
        code, body, err = await _http_get(api_url, check_robots=False)
        if code == 401:
            await self._refresh_unbxd_keys()
            api_url = (
                f"https://search.unbxd.io/{self._api_key}/{self._site_key}/search"
                f"?q={quote_plus(qb.core_model)}&rows=12&version=V2"
            )
            code, body, err = await _http_get(api_url, check_robots=False)
        hits: list[dict[str, Any]] = []
        if code == 200 and not err:
            try:
                hits = parse_vijaysales_unbxd_json(json.loads(body), pin)
            except ValueError:
                err = "json_decode_error"
        return self._outcome_from_http(
            status_code=code,
            err=err,
            hits=hits,
            search_url=f"https://www.vijaysales.com/search-listing?q={quote_plus(qb.core_model)}",
            t0=t0,
            is_accessory=qb.is_accessory,
        )


class PoorvikaAdapter(StoreAdapter):
    store_id = "poorvika"
    store_name = "Poorvika"
    domain = "poorvika.com"
    categories = _ELECTRONICS
    several_queries = True

    async def search(self, query: str | QueryBundle, pincode: str | None = None) -> AdapterOutcome:
        qb = self._coerce_bundle(query)
        pin = sanitize_pincode(pincode)
        t0 = time.perf_counter()
        url = f"https://www.poorvika.com/s?q={quote_plus(qb.core_model)}"
        code, body, err = await _http_get(url)
        hits = parse_poorvika_next_data(body, pin) if code == 200 and not err else []
        return self._outcome_from_http(status_code=code, err=err, hits=hits, search_url=url, t0=t0, is_accessory=qb.is_accessory)


class SamsungAdapter(StoreAdapter):
    store_id, store_name, domain = "samsung_official", "Samsung India", "samsung.com"
    categories = ("smartphone",)

    async def search(self, query: str | QueryBundle, pincode: str | None = None) -> AdapterOutcome:
        qb = self._coerce_bundle(query)
        t0 = time.perf_counter()
        # The S26, S26+ and S26 FE share one page
        name = re.sub(r"^samsung\s+|\s*\+|\b(?:plus|fe|5g|4g)\b", " ", qb.core_model.lower())
        slug = "-".join(re.findall(r"[a-z0-9]+", name))
        url = f"https://www.samsung.com/in/smartphones/{slug}/buy/"
        code, body, err = await _http_get(url)
        if code == 404:
            return AdapterOutcome(self.store_id, self.store_name, self.domain, "NOT_LISTED", f"No page for {qb.core_model}", search_url=url)
        hits = parse_samsung_buy_page(body, sanitize_pincode(pincode)) if code == 200 and not err else []
        return self._outcome_from_http(status_code=code, err=err, hits=hits, search_url=url, t0=t0, is_accessory=qb.is_accessory)


class TataCliqAdapter(StoreAdapter):
    store_id = "tatacliq"
    store_name = "Tata CLiQ"
    domain = "tatacliq.com"
    categories = (*_ELECTRONICS, "fashion", "beauty", "home", "other")

    async def search(self, query: str | QueryBundle, pincode: str | None = None) -> AdapterOutcome:
        qb = self._coerce_bundle(query)
        pin = sanitize_pincode(pincode)
        t0 = time.perf_counter()
        api_url = (
            "https://searchbff.tatacliq.com/products/mpl/search"
            f"?searchText={quote(qb.core_model)}%3Arelevance&isKeywordRedirect=false&isKeywordRedirectEnabled=true"
            "&channel=WEB&isTextSearch=true&isFilter=false&page=0&isPwa=true&pageSize=20&typeID=all"
        )
        code, body, err = await _http_get(api_url, headers={"Referer": "https://www.tatacliq.com/"})
        hits: list[dict[str, Any]] = []
        if code == 200 and not err:
            try:
                hits = parse_tatacliq_serp_json(json.loads(body), pin)
            except ValueError:
                err = "json_decode_error"
        return self._outcome_from_http(
            status_code=code,
            err=err,
            hits=hits,
            search_url=f"https://www.tatacliq.com/search/?searchCategory=all&text={quote_plus(qb.core_model)}",
            t0=t0,
            is_accessory=qb.is_accessory,
        )


class ShopifyStoreAdapter(StoreAdapter):
    """Generic Shopify `/search/suggest.json` + `/products/<handle>.json` adapter."""

    def __init__(
        self,
        store_id: str,
        store_name: str,
        domain: str,
        categories: tuple[str, ...] = ("all", "electronics"),
        *,
        is_inr_confirmed: bool = True,
    ) -> None:
        self.store_id = store_id
        self.store_name = store_name
        self.domain = domain
        self.categories = categories
        self.is_inr_confirmed = is_inr_confirmed

    async def search(self, query: str | QueryBundle, pincode: str | None = None) -> AdapterOutcome:
        qb = self._coerce_bundle(query)
        pin = sanitize_pincode(pincode)
        t0 = time.perf_counter()
        base = f"https://{self.domain}"
        url = f"{base}/search/suggest.json?q={quote_plus(qb.core_model)}&resources[type]=product"
        code, body, err = await _http_get(url)
        hits: list[dict[str, Any]] = []
        if code == 200 and not err:
            try:
                hits = parse_shopify_suggest_json(json.loads(body), base, pin, is_inr_confirmed=self.is_inr_confirmed)
            except ValueError:
                err = "json_decode_error"
        return self._outcome_from_http(status_code=code, err=err, hits=hits, search_url=url, t0=t0, is_accessory=qb.is_accessory)


class SnapdealAdapter(StoreAdapter):
    store_id = "snapdeal"
    store_name = "Snapdeal"
    domain = "snapdeal.com"
    categories = (*_ELECTRONICS, "fashion", "beauty", "home", "other")

    async def search(self, query: str | QueryBundle, pincode: str | None = None) -> AdapterOutcome:
        qb = self._coerce_bundle(query)
        pin = sanitize_pincode(pincode)
        t0 = time.perf_counter()
        url = f"https://www.snapdeal.com/search?keyword={quote_plus(qb.core_model)}"
        code, body, err = await _http_get(url)
        hits = parse_snapdeal_search_html(body, pin) if code == 200 and not err else []
        return self._outcome_from_http(status_code=code, err=err, hits=hits, search_url=url, t0=t0, is_accessory=qb.is_accessory)


class CromaAdapter(StoreAdapter):
    store_id = "croma"
    store_name = "Croma"
    domain = "croma.com"
    categories = _ELECTRONICS
    several_queries = True

    async def search(self, query: str | QueryBundle, pincode: str | None = None) -> AdapterOutcome:
        qb = self._coerce_bundle(query)
        t0 = time.perf_counter()
        shown = f"https://www.croma.com/searchB?q={quote_plus(qb.core_model)}%3Arelevance&text={quote_plus(qb.core_model)}"
        api_url = (
            f"https://api.croma.com/searchservices/v1/search?currentPage=0&query={quote(qb.core_model)}%3Arelevance"
            "&fields=FULL&channel=WEB&channelCode=400049&spellOpt=DEFAULT"
        )
        code, body, err = await _http_get(api_url, headers={"Referer": "https://www.croma.com/", "Accept": "application/json"})
        hits: list[dict[str, Any]] = []
        if code == 200 and not err:
            try:
                hits = parse_croma_search_json(json.loads(body))
            except ValueError:
                err = "json_decode_error"
        return self._outcome_from_http(status_code=code, err=err, hits=hits, search_url=shown, t0=t0, is_accessory=qb.is_accessory)


class OfficialBrandStoreAdapter(StoreAdapter):
    """Official D2C brand storefront adapter (e.g. oneplus.in, samsung.com/in, apple.com/in)."""

    def __init__(self, brand: str) -> None:
        b_low = (brand or "").strip().lower()
        info = BRAND_OFFICIAL_STORES.get(b_low)
        if info:
            self.store_id, self.store_name, self._tpl = info
            self.domain = urlparse(self._tpl or "").hostname or f"{b_low}.in"
            self.domain = self.domain.removeprefix("www.")
        else:
            slug = re.sub(r"[^a-z0-9]", "", b_low)
            self.store_id = f"{slug}_official" if slug else "brand_official"
            self.store_name = f"{brand.strip()} Official Store" if brand else "Brand Official Store"
            self.domain = f"{slug}.in" if slug else ""
            self._tpl = None
        self.brand = brand

    async def search(self, query: str | QueryBundle, pincode: str | None = None) -> AdapterOutcome:
        qb = self._coerce_bundle(query)
        pin = sanitize_pincode(pincode)
        t0 = time.perf_counter()
        if not self.domain:
            return AdapterOutcome(self.store_id, self.store_name, "", "NOT_LISTED", "No official brand store configured")

        # For OnePlus India (`oneplus.in`), `/search` is disallowed by robots.txt, while `/<model-slug>` is public.
        if self._tpl and "{slug}" in self._tpl:
            slug = re.sub(r"[^a-z0-9]+", "-", qb.core_model.lower()).strip("-")
            url = self._tpl.format(slug=slug)
            code, body, err = await _http_get(url)
            ms = round((time.perf_counter() - t0) * 1000)
            if code == 200 and not err and body:
                # Try full structured extraction first; if variant configurator hides static price, emit honest unconfirmed listing
                extracted, _ = await extract_from_url(url, allow_tier2=False)
                if extracted and extracted.listed_price and extracted.listed_price > 0:
                    return AdapterOutcome(self.store_id, self.store_name, self.domain, "FOUND_CLOSE", f"Found official product page on {self.store_name}", hits=[_make_hit(extracted)], search_url=url, ms=ms)
                tree = HTMLParser(body)
                t_el = tree.css_first("title")
                page_title = (t_el.text(strip=True) if t_el else f"Buy {qb.core_model} Online").split(" - ")[0].strip()
                payload = ClientPayload(
                    retailer=self.store_id,
                    url=url,
                    title=page_title or f"Buy {qb.core_model} Online",
                    brand=qb.brand or self.brand,
                    listed_price=None,
                    pincode=pin,
                    in_stock=True,
                    seller_name=self.store_name,
                    variant_specs={"extraction_tier": "tier1_official_brand_configurator", "price_unconfirmed": True},
                    source="server",
                )
                return AdapterOutcome(
                    self.store_id,
                    self.store_name,
                    self.domain,
                    "FOUND_CLOSE",
                    f"Official configurator page on {self.store_name} (select storage/colour on store for exact price)",
                    hits=[{"url": url, "title": payload.title, "snippet": "Official brand store", "source": "store_search", "_payload": payload}],
                    search_url=url,
                    ms=ms,
                )
            if code == 404:
                return AdapterOutcome(self.store_id, self.store_name, self.domain, "NOT_LISTED", f"{qb.core_model} not found at {url}", search_url=url, ms=ms)
            return self._outcome_from_http(status_code=code, err=err, hits=[], search_url=url, t0=t0)

        return AdapterOutcome(
            self.store_id,
            self.store_name,
            self.domain,
            "NOT_LISTED",
            f"Checked web leads for {self.store_name}",
            search_url=self._tpl,
            ms=round((time.perf_counter() - t0) * 1000),
        )


def active_direct_adapters(qb: QueryBundle, exclude_domain: str = "") -> list[StoreAdapter]:
    """Build the active store adapter roster for this product category (excluding the current tab's domain)."""
    from app.discovery.quick_stores import MyntraAdapter  # it builds on this module

    cat = qb.category or "general"
    roster: list[StoreAdapter] = [
        AmazonStoreAdapter(),
        FlipkartStoreAdapter(),
        RelianceDigitalAdapter(),
        JioMartAdapter(),
        VijaySalesAdapter(),
        PoorvikaAdapter(),
        TataCliqAdapter(),
        CromaAdapter(),
        ShopifyStoreAdapter("swiftronics", "Swiftronics", "swiftronicsinc.com", _ELECTRONICS, is_inr_confirmed=False),
        SnapdealAdapter(),
        MyntraAdapter(),
    ]
    if qb.brand:
        samsung_phone = qb.brand.lower() == "samsung" and cat == "smartphone"
        brand_adapter = SamsungAdapter() if samsung_phone else OfficialBrandStoreAdapter(qb.brand)
        if brand_adapter.domain and all(a.domain != brand_adapter.domain for a in roster):
            roster.insert(4, brand_adapter)

    filtered: list[StoreAdapter] = []
    ex = (exclude_domain or "").lower().removeprefix("www.")
    for adapter in roster:
        if ex and (adapter.domain == ex or ex.endswith("." + adapter.domain)):
            continue
        if "all" in adapter.categories or cat in adapter.categories:
            filtered.append(adapter)
    return filtered


async def run_direct_store_adapters(
    payload: ClientPayload,
    *,
    pincode: str | None = None,
    exclude_domain: str = "",
    qb: QueryBundle | None = None,
    on_hits=None,
) -> tuple[QueryBundle, list[dict[str, Any]], dict[str, AdapterOutcome]]:
    """Run all active direct store adapters concurrently with bounded per-store timeouts.
    `on_hits(hits)` receives each store's results as they arrive."""
    qb = qb or build_query_bundle(payload)
    pin = sanitize_pincode(pincode or payload.pincode)
    adapters = active_direct_adapters(qb, exclude_domain=exclude_domain)

    async def _run_one(adapter: StoreAdapter, bundle: QueryBundle) -> AdapterOutcome:
        t0 = time.perf_counter()
        try:
            out = await asyncio.wait_for(adapter.search(bundle, pin), timeout=ADAPTER_TIMEOUT_S + 2.0)
            if on_hits and out.hits:
                on_hits(out.hits)
            return out
        except asyncio.TimeoutError:
            status, reason = "TIMEOUT", f"Timed out checking {adapter.store_name}"
        except Exception as exc:
            logger.debug("Adapter %s error: %s", adapter.store_id, exc)
            status, reason = "PARSE_ERROR", f"Couldn't parse {adapter.store_name} ({type(exc).__name__})"
        return AdapterOutcome(
            adapter.store_id, adapter.store_name, adapter.domain, status, reason,
            retryable=True, ms=round((time.perf_counter() - t0) * 1000),
        )

    outcomes = await asyncio.gather(
        *(_run_one(a, b) for a in adapters for b in (query_variants(qb) if a.several_queries else [qb]))
    )
    all_hits: list[dict[str, Any]] = []
    by_domain: dict[str, AdapterOutcome] = {}
    for out in outcomes:
        if out.domain and (out.domain not in by_domain or (out.hits and not by_domain[out.domain].hits)):
            by_domain[out.domain] = out
        all_hits.extend(out.hits)
    return qb, all_hits, by_domain
