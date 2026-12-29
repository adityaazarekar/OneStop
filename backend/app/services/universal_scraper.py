"""
Universal product-page extraction for any store.

Fetching lives in `app.fetch.orchestrator` (store JSON endpoints, then a fast request, a pinned session,
the pooled browser, and the paid tier, each only when the one below fails). This module parses: JSON-LD,
microdata and OpenGraph via `extruct`, embedded app state (__NEXT_DATA__ and the like), per-store adapters
checked word-for-word against the page, and `price-parser` for amounts.
Mandatory Transactional Gatekeeper: Rejects any page lacking valid `price > 0` AND
real checkout signals (Add to Cart / Buy Now / Add to Bag / schema.org Offer+InStock / Shopify/Woo form).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import multiprocessing
import os
import re
from html import unescape
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from datetime import datetime, timezone
from decimal import Decimal
from functools import partial
from typing import Any
from urllib.parse import urlparse

import extruct
from bs4 import BeautifulSoup
from price_parser import Price

from app.fetch.guards import server_fetch_refusal
from app.schemas.extraction import ClientPayload, CompetitorQuote, LiveOfferRaw
from app.matching.consumables import read_consumable
from app.matching.model_codes import page_model
from app.services.product_identity import extract_model_codes
from app.services.product_matcher import (
    brand_from_own_store,
    extract_clean_brand,
    extract_variant_specs_from_title,
    is_generic_or_invalid_listing,
    sanitize_seller_name,
)
from app.services.rate_guard import extract_domain
from app.fetch.adapters import extract_tier_b_adapter
from app.fetch.orchestrator import Tier, get_orchestrator
from app.fetch.robots import RobotsDisallowedError, SitePausedError

logger = logging.getLogger(__name__)

# Strict non-retailer / aggregator / tracker / coupon / forum blocklist
BLOCKED_NON_RETAILER_DOMAINS = (
    "flipshope.com",
    "pricehistory.app",
    "pricehistoryapp.com",
    "pricehistory.in",
    "pricebefore.com",
    "buyhatke.com",
    "compare.buyhatke.com",
    "keepa.com",
    "inrdeals.com",
    "pakkaprice.com",
    "camelcamelcamel.com",
    "mysmartprice.com",
    "budgetbasket.in",
    "quickcommercedata.com",
    "google.com",
    "tradeindia.com",
    "91mobiles.com",
    "smartprix.com",
    "gadgets360.com",
    "indiamart.com",  # wholesale enquiries and classifieds: the price shown is not one you can pay
    "tradeindia.com",
    "exportersindia.com",
    "justdial.com",
    "olx.in",
    "quikr.com",
    "cashkaro.com",
    "couponzguru.com",
    "grabon.in",
    "paisawapas.com",
    "desidime.com",
    "coupondunia.in",
    "zoutons.com",
    "nearbuy.com",
    "reddit.com",
    "youtube.com",
    "youtu.be",
    "quora.com",
    "gsmarena.com",
    "versus.com",
    "wikipedia.org",
    "instagram.com",
    "facebook.com",
    "twitter.com",
    "x.com",
    "linkedin.com",
    "pinterest.com",
    "ndtv.com",
    "indiatimes.com",
    "hindustantimes.com",
    "indianexpress.com",
    "timesofindia.com",
    "moneycontrol.com",
    "livemint.com",
    "businesstoday.in",
    "forbes.com",
    "theverge.com",
    "techradar.com",
    "tomsguide.com",
    "rtings.com",
    "wirecutter.com",
    "beebom.com",
    "digit.in",
    "gizbot.com",
    "indiatoday.in",
    "news18.com",
    "financialexpress.com",
    "deccanherald.com",
    "mouthshut.com",
    "trustpilot.com",
)

BLOCKED_DOMAIN_KEYWORDS = (
    "pricehistory",
    "pakkaprice",
    "pricebefore",
    "pricetracker",
    "buyhatke",
    "keepa",
    "camelcamelcamel",
    "mysmartprice",
    "91mobiles",
    "smartprix",
    "gadgets360",
    "cashkaro",
    "couponzguru",
    "coupondunia",
    "grabon",
    "paisawapas",
    "desidime",
    "gsmarena",
    "wikipedia",
)

TRANSACTIONAL_CTA_RE = re.compile(
    r"\b(?:add\s+to\s+(?:cart|bag|basket)|buy\s+now|shop\s+now|proceed\s+to\s+(?:checkout|buy)|order\s+now|quick\s+buy)\b",
    re.I,
)


def is_blocked_non_retailer_domain(url_or_domain: str | None) -> bool:
    """Return True if URL/domain belongs to a price tracker, review portal, coupon site, or forum."""
    if not url_or_domain:
        return True
    s = str(url_or_domain).strip().lower()
    if s.startswith(("http://", "https://")):
        domain = extract_domain(s)
    else:
        domain = s.replace("www.", "").split("/")[0].split(":")[0]
    if not domain:
        return True
    if any(domain == bad or domain.endswith("." + bad) for bad in BLOCKED_NON_RETAILER_DOMAINS):
        return True
    if any(kw in domain for kw in BLOCKED_DOMAIN_KEYWORDS):
        return True
    return False


def has_transactional_checkout_signals(html: str, meta: dict[str, Any] | None = None) -> bool:
    """
    Verify that a scraped page is a genuine transactional e-commerce store page,
    NOT a review/spec/price-history/coupon article.
    Requires EITHER:
      - A schema.org/Offer with valid price > 0 AND stock/availability attribute, OR
      - Real purchase CTA markup (Add to Cart / Buy Now / Add to Bag button/input/anchor).
    """
    if meta:
        for prod in _flatten_jsonld_products(meta.get("json-ld") or []):
            offers = prod.get("offers")
            offer_list = offers if isinstance(offers, list) else ([offers] if isinstance(offers, dict) else [])
            for off in offer_list:
                if not isinstance(off, dict):
                    continue
                price = parse_price_decimal(off.get("price") or off.get("lowPrice"))
                avail = str(off.get("availability") or "").strip()
                if price and price > 0 and avail:
                    return True
        for md in (meta.get("microdata") or []):
            if not isinstance(md, dict):
                continue
            off = md.get("offers")
            if isinstance(off, dict):
                price = parse_price_decimal(off.get("price"))
                avail = str(off.get("availability") or "").strip()
                if price and price > 0 and avail:
                    return True

    if not html:
        return False
    soup = BeautifulSoup(html, "lxml")
    for el in soup.select("button, input[type='submit'], input[type='button'], a[role='button'], a[class*='buy'], a[class*='cart'], a[class*='bag'], [id*='add-to-cart'], [id*='buy-now']"):
        label = " ".join((el.get("value") or el.get("aria-label") or el.get_text(" ", strip=True) or "").split())
        if label and len(label) <= 45 and TRANSACTIONAL_CTA_RE.search(label):
            return True
    if soup.select_one("#add-to-cart-button, #buy-now-button, button[name='add'], form[action*='/cart/add']"):
        return True
    return False

DOMAIN_TO_RETAILER = {
    "amazon.in": "amazon_in",
    "amzn.in": "amazon_in",
    "amzn.to": "amazon_in",
    "flipkart.com": "flipkart",
    "fkrt.cc": "flipkart",
    "fkrt.it": "flipkart",
    "croma.com": "croma",
    "reliancedigital.in": "reliance_digital",
    "vijaysales.com": "vijaysales",
    "tatacliq.com": "tatacliq",
    "jiomart.com": "jiomart",
    "myntra.com": "myntra",
    "ajio.com": "ajio",
    "nykaa.com": "nykaa",
    "meesho.com": "meesho",
    "snapdeal.com": "snapdeal",
    "pepperfry.com": "pepperfry",
    "lenskart.com": "lenskart",
    "boat-lifestyle.com": "boat",
    "lg.com": "lg_official",
    "samsung.com": "samsung_official",
    "apple.com": "apple_official",
    "sony.co.in": "sony_official",
    "nike.com": "nike_official",
    "adidas.co.in": "adidas_official",
}


def detect_retailer_key(url: str) -> str:
    domain = extract_domain(url)
    for known, key in DOMAIN_TO_RETAILER.items():
        if domain == known or domain.endswith("." + known):
            return key
    # Clean domain slug (e.g. "shop.brand.in" -> "shop_brand_in")
    slug = re.sub(r"[^a-z0-9]+", "_", domain).strip("_")
    return (slug or "generic")[:20]


_PARSE_POOL: ProcessPoolExecutor | None = None


def start_parse_pool(workers: int = 3) -> None:
    """Parsing a store page is 0.1-0.9s of pure CPU. In one process, 20 stores queue behind each other."""
    global _PARSE_POOL
    if _PARSE_POOL is None and (os.cpu_count() or 1) > 2:
        if "forkserver" in multiprocessing.get_all_start_methods():
            # Workers fork from one process that has this module loaded, so they share its ~185MB
            context = multiprocessing.get_context("forkserver")
            context.set_forkserver_preload([__name__])
        else:
            context = multiprocessing.get_context("spawn")
        _PARSE_POOL = ProcessPoolExecutor(max_workers=min(workers, (os.cpu_count() or 2) - 1), mp_context=context)
        for _ in range(workers):
            _PARSE_POOL.submit(_warm_up)


def stop_parse_pool() -> None:
    global _PARSE_POOL
    if _PARSE_POOL is not None:
        _PARSE_POOL.shutdown(wait=False, cancel_futures=True)
        _PARSE_POOL = None


def _warm_up() -> None:
    time.sleep(0.3)  # long enough that every worker starts, instead of one taking all the warm-ups


async def _off_loop(fn, *args, **kwargs):
    """Run a pure parsing function in the pool, or right here when there is none (tests, scripts)."""
    global _PARSE_POOL
    if _PARSE_POOL is not None:
        try:
            return await asyncio.get_running_loop().run_in_executor(_PARSE_POOL, partial(fn, *args, **kwargs))
        except BrokenProcessPool:
            logger.warning("Parse pool died; parsing in-process from now on")
            _PARSE_POOL = None
    return fn(*args, **kwargs)


async def _aggregator_rejection(html: str, final_url: str) -> str | None:
    """Structural price-comparison/affiliate check for stores we do not already know.
    Returns a tier_info like "aggregator:go_to_store_buttons:4,..." when the page is not a shop."""
    from app.discovery.aggregator import detect_aggregator_page
    from app.discovery.domain_reputation import learned_status, record_aggregator_detection

    domain = extract_domain(final_url)
    if any(domain == k or domain.endswith("." + k) for k in DOMAIN_TO_RETAILER) or learned_status(final_url) == "allow":
        return None
    verdict = await _off_loop(detect_aggregator_page, html, final_url)
    if not verdict.is_aggregator:
        return None
    logger.info("Rejected aggregator page %s (score=%s, %s)", final_url, verdict.score, verdict.signals)
    asyncio.get_running_loop().create_task(record_aggregator_detection(final_url, verdict))
    return "aggregator:" + ",".join(s for s in verdict.signals if s != "first_party_cart")[:200]


def parse_price_decimal(raw: Any) -> Decimal | None:
    """Parse any price string/number into a positive Decimal via `price-parser`."""
    if raw is None:
        return None
    if isinstance(raw, Decimal):
        return raw if raw > 0 else None
    if isinstance(raw, (int, float)):
        d = Decimal(str(raw))
        return d if d > 0 else None
    text = str(raw).strip()
    if not text:
        return None
    parsed = Price.fromstring(text)
    if parsed.amount is not None and parsed.amount > 0:
        return parsed.amount
    return None


def _extract_sku_from_url(url: str) -> str:
    patterns = [
        r"/dp/([A-Z0-9]{10})",
        r"/gp/product/([A-Z0-9]{10})",
        r"[?&]pid=([A-Z0-9]+)",
        r"/p/([a-zA-Z0-9_-]{4,40})",
        r"/p-([a-zA-Z0-9_-]{4,40})",
        r"/product/([a-zA-Z0-9_-]{4,40})",
        r"/products/([a-zA-Z0-9_-]{4,40})",
        r"/(\d{5,12})/buy",
    ]
    for pat in patterns:
        m = re.search(pat, url, re.I)
        if m:
            return m.group(1)[:64]
    path = (urlparse(url).path or "").strip("/").split("/")[-1]
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", path)[:48]
    return cleaned or "SKU-WEB"


_JSONLD_BLOCK_RE = re.compile(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", re.S | re.I)


def _lenient_jsonld(html: str) -> list[dict]:
    """Decode each JSON-LD block on its own, keeping the first object even if trailing junk follows."""
    decoder = json.JSONDecoder(strict=False)
    items: list[dict] = []
    for block in _JSONLD_BLOCK_RE.findall(html or ""):
        try:
            data, _ = decoder.raw_decode(block.strip())
        except ValueError:
            continue
        items.extend(data if isinstance(data, list) else [data])
    return items


def _page_model_codes(title: str, products: list[dict]) -> list[str]:
    """Model codes the page states about its main product (title, mpn/model, start of description)."""
    texts = [title or ""]
    for prod in products[:1]:
        texts += [str(prod.get(k) or "") for k in ("name", "mpn", "model", "sku")]
        texts.append(str(prod.get("description") or "")[:600])
    text = re.sub(r"<[^>]+>|[\(\)\[\]]", " ", " ".join(texts))
    return sorted(extract_model_codes(text))


_BARCODE_RE = re.compile(
    r"""(?:\bgtin(?:8|12|13|14)?|\bean(?:[ _-]?code)?|\bupc|\bbarcode)(?:\\?["'])?\s*(?:<[^>]{0,120}>|[\s:=,\\"'\[]|value){1,14}(\d{8,14})\b""",
    re.I,
)


_OG_IMAGE_RE = re.compile(r"<meta\b(?=[^>]*[\"']og:image(?::secure_url)?[\"'])[^>]*\bcontent=[\"'](https://[^\"'\s]+)", re.I)


def page_image(html: str) -> str | None:
    """The product picture a page offers for link previews. A store's logo or placeholder is not one."""
    urls = (unescape(m) for m in _OG_IMAGE_RE.findall(html))
    return next((u for u in urls if not re.search(r"logo|placeholder|default|favicon|\.svg", u, re.I)), None)


def page_barcode(html: str) -> str | None:
    """The barcode a page states outside its JSON-LD (Croma, JioMart and Vijay Sales keep it in embedded data).

    None unless every valid barcode on the page is the same one: a second number belongs to another product."""
    from app.matching.normalize import normalize_gtin

    found = {code for raw in _BARCODE_RE.findall(html) if len(set(raw)) > 2 and (code := normalize_gtin(raw))}
    return found.pop() if len(found) == 1 else None


def running_discount(offers: Any) -> Decimal:
    """Poorvika keeps the cut it takes off for every shopper apart from the price: [{discountAmount, startDate, endDate}]."""
    now, total = datetime.now(timezone.utc), Decimal(0)
    for o in offers if isinstance(offers, list) else []:
        try:
            start, end = (datetime.fromisoformat(str(o[k]).replace("Z", "+00:00")) for k in ("startDate", "endDate"))
            if start <= now <= end:
                total += Decimal(str(o["discountAmount"]))
        except (KeyError, TypeError, ValueError, ArithmeticError):
            continue
    return total


def _poorvika_page_discount(html: str) -> Decimal:
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    try:
        page = json.loads(m.group(1))["props"]["pageProps"]["pimData"] if m else {}
        return running_discount(page.get("activation_offer"))
    except (ValueError, KeyError, TypeError, AttributeError):
        return Decimal(0)


def _flatten_jsonld_products(items: list[dict]) -> list[dict]:
    products: list[dict] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        t = item.get("@type")
        types = [t] if isinstance(t, str) else (t if isinstance(t, list) else [])
        # Also the full form "http://schema.org/Product" (MyG and others). Amazon Pharmacy types its products "Drug"
        if any(str(x).lower().rsplit("/", 1)[-1] in ("product", "drug") for x in types):
            products.append(item)
        if "@graph" in item and isinstance(item["@graph"], list):
            products.extend(_flatten_jsonld_products(item["@graph"]))
    return products


def _extract_embedded_spa_state(html: str) -> dict[str, Any]:
    """
    Pull product fields from embedded e-commerce state across universal platforms:
    - Next.js (`#__NEXT_DATA__`)
    - Shopify (`ShopifyAnalytics.meta.product`, `var meta = {"product":...}`, `application/json` product script)
    - WooCommerce (`data-product_variations` / `woocommerce-Price-amount`)
    - Myntra (`window.__myx`)
    """
    out: dict[str, Any] = {}
    soup = BeautifulSoup(html, "lxml")

    # 1. Next.js #__NEXT_DATA__
    next_el = soup.find("script", id="__NEXT_DATA__")
    if next_el and next_el.string:
        try:
            nd = json.loads(next_el.string)
            pp = nd.get("props", {}).get("pageProps", {})
            prod = pp.get("product") or pp.get("productData") or pp.get("initialData", {}).get("product") or pp.get("pdpData")
            if isinstance(prod, dict):
                out["title"] = prod.get("name") or prod.get("title")
                out["brand"] = (prod.get("brand", {}).get("name") if isinstance(prod.get("brand"), dict) else prod.get("brand"))
                out["price"] = parse_price_decimal(
                    prod.get("sellingPrice") or prod.get("offerPrice") or prod.get("discountedPrice") or prod.get("price") or prod.get("mrp")
                )
                out["mrp"] = parse_price_decimal(prod.get("mrp") or prod.get("listPrice"))
                out["seller"] = prod.get("sellerName") or prod.get("seller")
        except Exception:
            pass

    # 2. Shopify embedded product JSON (`ShopifyAnalytics.meta` / `var meta = {"product":...}`)
    if not out.get("price") and ("ShopifyAnalytics" in html or "Shopify.shop" in html or "meta.product" in html):
        m_shop = re.search(r'"product"\s*:\s*(\{"id":[\s\S]{10,4000}?\}\s*\})', html)
        if m_shop:
            try:
                sp = json.loads(m_shop.group(1))
                out["brand"] = out.get("brand") or sp.get("vendor")
                variants = sp.get("variants") or []
                if variants and isinstance(variants[0], dict):
                    v0 = variants[0]
                    out["title"] = out.get("title") or v0.get("name")
                    raw_p = v0.get("price")
                    if raw_p is not None:
                        p_num = float(raw_p)
                        # Shopify Analytics stores price in paise/cents (integer * 100)
                        if p_num > 10000 and float(p_num).is_integer() and int(p_num) % 100 == 0:
                            p_num = p_num / 100.0
                        out["price"] = parse_price_decimal(p_num)
            except Exception:
                pass

    # 3. WooCommerce `form.variations_form[data-product_variations]`
    if not out.get("price"):
        woo_form = soup.select_one("form.variations_form[data-product_variations]")
        if woo_form:
            try:
                variations = json.loads(woo_form.get("data-product_variations") or "[]")
                if isinstance(variations, list) and variations:
                    v0 = variations[0]
                    out["price"] = parse_price_decimal(v0.get("display_price"))
                    out["mrp"] = parse_price_decimal(v0.get("display_regular_price"))
            except Exception:
                pass

    # 4. Myntra window.__myx
    if not out.get("price") and "window.__myx" in html:
        m = re.search(r"window\.__myx\s*=\s*(\{.*?\})\s*</script>", html, re.S)
        if m:
            try:
                myx = json.loads(m.group(1))
                pdp = myx.get("pdpData") or {}
                if isinstance(pdp, dict):
                    out["title"] = pdp.get("name")
                    out["brand"] = (pdp.get("brand") or {}).get("name") if isinstance(pdp.get("brand"), dict) else pdp.get("brand")
                    price_obj = pdp.get("price") or {}
                    out["price"] = parse_price_decimal(price_obj.get("discounted") or price_obj.get("mrp"))
                    out["mrp"] = parse_price_decimal(price_obj.get("mrp"))
                    sellers = pdp.get("sellers") or []
                    if sellers and isinstance(sellers[0], dict):
                        out["seller"] = sellers[0].get("sellerName")
            except Exception:
                pass

    return out


def _extract_mandatory_fees_and_offers(soup: BeautifulSoup) -> tuple[float, float, list[str], list[str], list[LiveOfferRaw]]:
    """Scan page text for bank offers, coupons, and bi-directional mandatory platform/delivery fees."""
    delivery_fee = 0.0
    handling_fee = 0.0
    bank_offers: list[str] = []
    coupons: list[str] = []
    live_offers: list[LiveOfferRaw] = []
    seen: set[str] = set()
    seen_fee_labels: set[str] = set()

    text_blob = " ".join(soup.get_text(" ", strip=True).split())
    # Mandatory fees: match BOTH "+ ₹299 Protect Promise Fee" (amount-first) AND "Protect Promise Fee ₹299" (label-first)
    fee_specs = [
        ("Protect Promise Fee", "handling", r"(?:\+\s*)?(?:₹|Rs\.?|INR)\s*([\d,]+)\s*(?:for\s+)?protect\s+promise\s+fee"),
        ("Protect Promise Fee", "handling", r"protect\s+promise\s+fee[^₹\d]{0,30}(?:₹|Rs\.?|INR)\s*([\d,]+)"),
        ("Secured Packaging Fee", "handling", r"(?:\+\s*)?(?:₹|Rs\.?|INR)\s*([\d,]+)\s*(?:for\s+)?secured\s+packaging\s+fee"),
        ("Secured Packaging Fee", "handling", r"secured\s+packaging\s+fee[^₹\d]{0,30}(?:₹|Rs\.?|INR)\s*([\d,]+)"),
        ("Offer Handling Fee", "handling", r"(?:\+\s*)?(?:₹|Rs\.?|INR)\s*([\d,]+)\s*(?:for\s+)?offer\s+handling\s+fee"),
        ("Offer Handling Fee", "handling", r"offer\s+handling\s+fee[^₹\d]{0,30}(?:₹|Rs\.?|INR)\s*([\d,]+)"),
        ("Platform Fee", "handling", r"(?:\+\s*)?(?:₹|Rs\.?|INR)\s*([\d,]+)\s*(?:for\s+)?platform\s+fee"),
        ("Platform Fee", "handling", r"platform\s+fee[^₹\d]{0,30}(?:₹|Rs\.?|INR)\s*([\d,]+)"),
        ("Handling Fee", "handling", r"(?:\+\s*)?(?:₹|Rs\.?|INR)\s*([\d,]+)\s*(?:for\s+)?(?:payment\s+)?handling\s+fee"),
        ("Handling Fee", "handling", r"(?:payment\s+)?handling\s+fee[^₹\d]{0,30}(?:₹|Rs\.?|INR)\s*([\d,]+)"),
        ("Delivery Fee", "delivery", r"(?:delivery\s+(?:charge|fee)|shipping\s+(?:charge|fee))[^₹\d]{0,20}(?:₹|Rs\.?|INR)\s*([\d,]+)"),
    ]
    for label, kind, pat in fee_specs:
        if label in seen_fee_labels:
            continue
        m = re.search(pat, text_blob, re.I)
        if m:
            val = float(m.group(1).replace(",", ""))
            if 0 < val <= 2000:
                seen_fee_labels.add(label)
                snippet = m.group(0).strip()[:160]
                if kind == "handling":
                    handling_fee += val
                elif kind == "delivery" and val > delivery_fee:
                    delivery_fee = val
                if snippet not in seen:
                    seen.add(snippet)
                    live_offers.append(
                        LiveOfferRaw(
                            title=label,
                            offer_type="fee",
                            raw_text=snippet,
                            source="live_page",
                        )
                    )

    # Bank / UPI / Coupon offer lines from elements
    offer_re = re.compile(
        r"(?:hdfc|icici|sbi|axis|kotak|amex|bob|idfc|hsbc|rupay|instant\s+discount|bank\s+offer|no\s+cost\s+emi|cashback|upi|coupon)",
        re.I,
    )
    for el in soup.select("li, .offer-item, [class*='offer'], [class*='coupon'], [id*='offer']"):
        txt = " ".join(el.get_text(" ", strip=True).split())
        if 18 <= len(txt) <= 260 and offer_re.search(txt) and txt not in seen:
            seen.add(txt)
            low = txt.lower()
            if "coupon" in low or "promo code" in low:
                coupons.append(txt)
                otype = "coupon"
            elif "upi" in low or "paytm" in low or "cred" in low or "phonepe" in low:
                otype = "upi"
            elif "emi" in low:
                otype = "emi"
            elif "cashback" in low:
                otype = "cashback"
            else:
                bank_offers.append(txt)
                otype = "bank"
            live_offers.append(
                LiveOfferRaw(
                    title=txt[:75],
                    offer_type=otype,
                    raw_text=txt,
                    source="live_page",
                )
            )
            if len(live_offers) >= 12:
                break

    return delivery_fee, handling_fee, bank_offers[:8], coupons[:4], live_offers


def _selected_specs(soup: BeautifulSoup, products: list[dict]) -> dict:
    """Read labelled facts from one product, never from a list of available options."""
    if len(products) > 1:
        return {}
    fields = {
        "ram": "ram_gb", "installed ram": "ram_gb", "system memory": "ram_gb",
        "ram size": "ram_gb", "memory size (ram)": "ram_gb",
        "screen size": "screen_size_inches", "display size": "screen_size_inches",
        "screen diagonal": "screen_size_inches", "color": "color", "colour": "color",
        "internal storage": "storage_gb", "ssd capacity": "storage_gb",
        "flavour": "flavour", "flavor": "flavour", "net weight": "net_weight",
        "net quantity": "net_quantity", "pack of": "pack_qty", "number of items": "pack_qty",
    }
    values = {}

    def add(label, raw):
        key = fields.get(str(label).strip().lower().rstrip(":"))
        if not key or not isinstance(raw, str):
            return
        raw = " ".join(raw.split())
        if key in ("net_quantity", "net_weight", "pack_qty", "flavour"):
            if not raw or len(raw) > 80 or raw.lower() in ("assorted", "varies", "unknown"):
                return
            value = raw
        elif key == "color":
            if not re.fullmatch(r"[a-zA-Z -]{3,32}", raw) or raw.lower() in ("unknown", "assorted", "varies"):
                return
            value = raw.lower()
        elif key == "screen_size_inches":
            match = re.fullmatch(r'(\d+(?:\.\d+)?)\s*(mm|cm|inches|inch|in|")', raw, re.I)
            if not match:
                return
            value = round(float(match[1]) / {"mm": 25.4, "cm": 2.54}.get(match[2].lower(), 1), 2)
            if not 1 <= value <= 120:
                return
        else:
            match = re.fullmatch(r"(\d+)\s*(GB|TB)(?:\s+(?:DDR\dX?|RAM|SSD))?", raw, re.I)
            if not match or not int(match[1]):
                return
            value = int(match[1]) * (1024 if match[2].lower() == "tb" else 1)
        values.setdefault(key, set()).add(value)

    if products:
        product = products[0]
        add("color", product.get("color"))
        add("flavour", product.get("flavor") or product.get("flavour"))
        props = product.get("additionalProperty") or []
        for prop in props if isinstance(props, list) else [props]:
            if isinstance(prop, dict):
                add(prop.get("name"), prop.get("value"))
    for row in soup.select("tr"):
        cells = row.find_all(["th", "td"], recursive=False)
        if len(cells) == 2:
            add(*(cell.get_text(" ", strip=True) for cell in cells))
    return {key: next(iter(options)) for key, options in values.items() if len(options) == 1}


def parse_html_to_payload(
    html: str,
    final_url: str,
    extraction_tier: str = "tier1_http",
    require_transactional_signals: bool = False,
) -> ClientPayload | None:
    """
    Parse raw HTML via `extruct` (JSON-LD, Microdata, OpenGraph) + `price-parser`
    + embedded SPA state + semantic DOM heuristics.
    When `require_transactional_signals=True`, rejects non-transactional pages
    (price trackers, review/spec blogs, coupon sites) lacking Add-to-Cart/Buy-Now/Offer+stock.
    """
    if not html:
        return None
    if is_blocked_non_retailer_domain(final_url):
        return None

    retailer = detect_retailer_key(final_url)
    domain = extract_domain(final_url)

    title: str | None = None
    jsonld_brand: str | None = None
    listed_price: Decimal | None = None
    mrp: Decimal | None = None
    in_stock = True
    raw_seller: str | None = None
    sku: str | None = None
    rating_val: float | None = None

    # ── 1. extruct structured metadata (JSON-LD + Microdata + OpenGraph) ──
    try:
        meta = extruct.extract(
            html,
            base_url=final_url,
            syntaxes=["json-ld", "microdata", "opengraph"],
            uniform=True,
        )
    except Exception as exc:
        logger.debug("extruct parse error for %s: %s", final_url, exc)
        # One malformed JSON-LD block (stray brace on Croma) makes extruct drop everything.
        meta = {"json-ld": _lenient_jsonld(html)}

    if require_transactional_signals and not has_transactional_checkout_signals(html, meta):
        logger.info("Rejected non-transactional page (no buy CTA or Offer+stock): %s", final_url)
        return None

    # JSON-LD Product
    products = _flatten_jsonld_products(meta.get("json-ld") or [])
    if products:
        prod = products[0]
        title = prod.get("name") or title
        sku = prod.get("sku") or prod.get("mpn") or prod.get("gtin13") or sku
        b = prod.get("brand")
        if isinstance(b, dict):
            jsonld_brand = b.get("name")
        elif isinstance(b, str):
            jsonld_brand = b

        offers = prod.get("offers")
        offer_list = offers if isinstance(offers, list) else ([offers] if isinstance(offers, dict) else [])
        for off in offer_list:
            if not isinstance(off, dict):
                continue
            p = parse_price_decimal(off.get("price") or off.get("lowPrice"))
            if p and (listed_price is None or p < listed_price):
                listed_price = p
            hp = parse_price_decimal(off.get("highPrice"))
            if hp and (mrp is None or hp > mrp):
                mrp = hp
            avail = str(off.get("availability") or "").lower()
            if "outofstock" in avail or "soldout" in avail or "discontinued" in avail:
                in_stock = False
            seller_obj = off.get("seller")
            if isinstance(seller_obj, dict) and seller_obj.get("name"):
                raw_seller = str(seller_obj["name"])
            elif isinstance(seller_obj, str):
                raw_seller = seller_obj

        agg = prod.get("aggregateRating")
        if isinstance(agg, dict) and agg.get("ratingValue"):
            try:
                rating_val = float(agg["ratingValue"])
            except Exception:
                pass

    if listed_price and domain.endswith("poorvika.com") and 0 < (cut := _poorvika_page_discount(html)) < listed_price:
        listed_price -= cut

    # Microdata fallback
    for md in (meta.get("microdata") or []):
        if not isinstance(md, dict):
            continue
        if "product" in str(md.get("@type") or "").lower():
            title = title or md.get("name")
            if not listed_price and isinstance(md.get("offers"), dict):
                listed_price = parse_price_decimal(md["offers"].get("price"))

    # OpenGraph fallback
    for og in (meta.get("opengraph") or []):
        if not isinstance(og, dict):
            continue
        title = title or og.get("og:title")
        if not listed_price:
            listed_price = parse_price_decimal(
                og.get("product:price:amount") or og.get("og:price:amount")
            )
        if not jsonld_brand:
            jsonld_brand = og.get("product:brand") or og.get("og:brand")

    # ── 2. Embedded SPA state (__NEXT_DATA__, __myx) ──
    if not listed_price or not title:
        spa = _extract_embedded_spa_state(html)
        title = title or spa.get("title")
        jsonld_brand = jsonld_brand or spa.get("brand")
        listed_price = listed_price or spa.get("price")
        mrp = mrp or spa.get("mrp")
        raw_seller = raw_seller or spa.get("seller")

    # ── 3. Semantic DOM fallback via BeautifulSoup ──
    soup = BeautifulSoup(html, "lxml")
    if not title:
        # One selector at a time: a joined selector returns the first in the page, often a popup heading
        h1 = next(filter(None, map(soup.select_one, ("#productTitle", "h1.yhB1nd", "h1.pdp-title", "h1"))), None)
        if h1:
            title = " ".join(h1.get_text(" ", strip=True).split())
        elif soup.title:
            title = soup.title.get_text(strip=True)

    if not listed_price:
        price_selectors = [
            "#corePrice_feature_div .a-price .a-offscreen",
            ".priceToPay .a-offscreen",
            ".Nx9bqj",
            "._30jeq3",
            ".pdp-price strong",
            ".prod-sp",
            "[itemprop='price']",
            "[data-testid='price']",
            ".product-price",
            ".selling-price",
            ".offer-price",
        ]
        for sel in price_selectors:
            el = soup.select_one(sel)
            if el:
                cand = parse_price_decimal(el.get("content") or el.get_text(" ", strip=True))
                if cand:
                    listed_price = cand
                    break

    if not mrp:
        mrp_el = soup.select_one(".basisPrice .a-offscreen, .yRaY8j, ._3I9_wc, .pdp-mrp, del, s")
        if mrp_el:
            cand_mrp = parse_price_decimal(mrp_el.get_text(" ", strip=True))
            if cand_mrp and listed_price and cand_mrp >= listed_price:
                mrp = cand_mrp

    # Scoped buy-box seller extraction (NEVER nav links like "Become a Seller")
    if not raw_seller:
        buybox_selectors = [
            "#sellerProfileTriggerId",
            "#merchant-info a",
            "#sellerName span span",
            "#sellerName",
            ".seller-name",
            "[itemprop='seller']",
        ]
        for sel in buybox_selectors:
            el = soup.select_one(sel)
            if el:
                cand_seller = sanitize_seller_name(el.get_text(" ", strip=True), final_url, retailer)
                if cand_seller:
                    raw_seller = cand_seller
                    break

    # A store adapter's fields are checked verbatim against the page, so they beat generic guesses
    # (Amazon's structured data names a popup, "Add to your order", not the product)
    adapter = extract_tier_b_adapter(html, final_url)
    if adapter is not None:
        if adapter.title.verified:
            title = adapter.title.value
        if adapter.price.verified:
            listed_price = adapter.price.value
            if mrp is not None and mrp < listed_price:
                mrp = None
        if adapter.in_stock.verified:
            in_stock = adapter.in_stock.value == "in_stock"

    clean_brand = extract_clean_brand(None, title, jsonld_brand, domain=domain)
    if clean_brand in ("", "Unknown"):
        site_tag = soup.find("meta", attrs={"property": "og:site_name"})
        clean_brand = brand_from_own_store(domain, (site_tag.get("content") or "") if site_tag else "") or clean_brand
    clean_seller = sanitize_seller_name(raw_seller, final_url, retailer)
    delivery_fee, handling_fee, bank_offers, coupons, live_offers = _extract_mandatory_fees_and_offers(soup)

    price_float = float(listed_price) if listed_price is not None else None
    mrp_float = float(mrp) if mrp is not None else None

    if not title:
        return None

    # Some JSON-LD names stop before the selected flavour or second item.
    heading = soup.select_one("#productTitle, h1")
    if heading:
        shown = " ".join(heading.get_text(" ", strip=True).split())
        if len(shown) > len(title) and shown.casefold().startswith(title.casefold()) and read_consumable(shown):
            title = shown
    specs = {**extract_variant_specs_from_title(title), "extraction_tier": extraction_tier}
    for key, selector in (
        ("flavour", "#inline-twister-expanded-dimension-text-flavor_name, #variation_flavor_name .selection, tr.po-flavor td.a-span9"),
        ("size", "#inline-twister-expanded-dimension-text-size_name, #variation_size_name .selection"),
    ):
        node = soup.select_one(selector)
        if node and (key == "flavour" or read_consumable(title, specs)):
            value = node.get_text(" ", strip=True)
            if value and not value.lower().startswith("select"):
                specs.setdefault("selected_attrs", {})[key] = {"value": value, "source": "dom_selected"}
    model_codes = _page_model_codes(title, products)
    if stated := page_model(html):
        specs["page_model"] = stated
        model_codes = sorted({*model_codes, *extract_model_codes(re.sub(r"[()/_.]", " ", stated))})
    if model_codes:
        specs["model_codes"] = model_codes
    # The page's own barcode; the matcher validates it before use
    barcode = next((products[0].get(k) for k in ("gtin13", "gtin", "gtin12", "gtin14", "gtin8") if products and products[0].get(k)), None)
    if products and products[0].get("mpn"):
        specs["mpn"] = str(products[0]["mpn"])
    if barcode:
        specs["gtin"] = str(barcode)
    elif found := page_barcode(html):
        specs["page_barcode"] = found  # weaker evidence: may confirm a match, never counts against one
    from app.discovery.variant_switch import variant_options

    if options := variant_options(html, final_url, products):
        specs["variant_options"] = options
    else:
        for key, value in _selected_specs(soup, products).items():
            if key in ("flavour", "net_weight", "net_quantity", "pack_qty"):
                if key == "flavour" or read_consumable(title, specs):
                    specs[key] = value
            elif not specs.get(key):
                specs[key] = value

    return ClientPayload(
        retailer=retailer,
        url=final_url,
        title=title.strip() if read_consumable(title, specs) else title.strip()[:300],
        brand=clean_brand or None,
        sku=str(sku or _extract_sku_from_url(final_url))[:64],
        listed_price=price_float,
        mrp=mrp_float,
        in_stock=in_stock,
        seller_name=clean_seller,
        seller_rating=rating_val,
        raw_bank_offers=bank_offers,
        raw_coupons=coupons,
        raw_live_offers=live_offers,
        delivery_fee=delivery_fee,
        handling_fee=handling_fee,
        image_url=page_image(html),
        variant_specs=specs,
        source="server",
    )


SHOPIFY_PRODUCT_URL_RE = re.compile(r"/products/([a-zA-Z0-9._-]+?)(?:\.json)?/?$", re.I)


def is_shopify_product_url(url: str) -> bool:
    """Detect Shopify product URLs (`/products/<handle>`)."""
    if not url or not url.startswith(("http://", "https://")):
        return False
    path = (urlparse(url).path or "").rstrip("/")
    return bool(SHOPIFY_PRODUCT_URL_RE.search(path))


def build_shopify_json_url(url: str) -> str | None:
    """Convert `https://store.in/products/handle?foo=bar` -> `https://store.in/products/handle.json`."""
    if not is_shopify_product_url(url):
        return None
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    if not path.lower().endswith(".json"):
        path = f"{path}.json"
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def parse_shopify_product_json(
    data: dict[str, Any],
    original_url: str,
    preferred_variant_hint: str | None = None,
) -> ClientPayload | None:
    """
    Parse Shopify `/products/<handle>.json` payload into a verified transactional ClientPayload.
    """
    if not isinstance(data, dict):
        return None
    prod = data.get("product") if isinstance(data.get("product"), dict) else data
    if not isinstance(prod, dict):
        return None
    title = str(prod.get("title") or "").strip()
    variants = prod.get("variants") or []
    if not title or not isinstance(variants, list) or not variants:
        return None

    chosen: dict[str, Any] | None = None
    selected_source = "hydration"
    hint_low = (preferred_variant_hint or "").lower()
    in_stock_variants = [v for v in variants if isinstance(v, dict) and v.get("available", True) is not False]
    pool = in_stock_variants or [v for v in variants if isinstance(v, dict)]
    if not pool:
        return None

    # 1. Exact URL ?variant=<id> parameter match (Source.URL_PARAM) — never guess cheapest when URL specifies variant!
    m_var_id = re.search(r"[?&]variant=(\d+)", original_url or "")
    if m_var_id:
        target_vid = m_var_id.group(1)
        for v in variants:
            if isinstance(v, dict) and str(v.get("id")) == target_vid:
                chosen = v
                selected_source = "url_param"
                break

    # 2. Explicit preferred_variant_hint match
    if chosen is None and hint_low:
        for v in pool:
            vtitle = str(v.get("title") or "").lower()
            if vtitle and vtitle != "default title" and vtitle in hint_low:
                chosen = v
                selected_source = "title_parse"
                break

    # 3. Single-variant product vs multi-variant unselected product
    is_unselected_multivariant = False
    if chosen is None:
        if len(variants) > 1:
            is_unselected_multivariant = True
        priced = [(parse_price_decimal(v.get("price")), v) for v in pool]
        priced = [(p, v) for p, v in priced if p is not None and p > 0]
        if not priced:
            return None
        priced.sort(key=lambda x: x[0])
        chosen = priced[0][1]

    listed_dec = parse_price_decimal(chosen.get("price"))
    if listed_dec is None or listed_dec <= 0:
        return None
    mrp_dec = parse_price_decimal(chosen.get("compare_at_price"))
    if mrp_dec is not None and mrp_dec < listed_dec:
        mrp_dec = None

    variant_title = str(chosen.get("title") or "").strip()
    full_title = (
        f"{title} ({variant_title})"
        if (
            not is_unselected_multivariant
            and variant_title
            and variant_title.lower() != "default title"
            and variant_title.lower() not in title.lower()
        )
        else title
    )
    retailer = detect_retailer_key(original_url)
    domain = extract_domain(original_url)
    vendor = str(prod.get("vendor") or "").strip() or None
    brand = extract_clean_brand(vendor, full_title, domain=domain)
    if brand in ("", "Unknown"):
        brand = brand_from_own_store(domain) or brand
    seller = sanitize_seller_name(vendor, original_url, retailer)
    in_stock = bool(chosen.get("available", True))
    sku = str(chosen.get("sku") or chosen.get("id") or prod.get("id") or _extract_sku_from_url(original_url))[:64]

    shopify_selected_attrs: dict[str, Any] = {}
    options_meta = prod.get("options") if isinstance(prod.get("options"), list) else []
    for idx, opt_obj in enumerate(options_meta[:3], start=1):
        opt_name = str((opt_obj.get("name") if isinstance(opt_obj, dict) else opt_obj) or f"option{idx}").strip().lower()
        opt_val = chosen.get(f"option{idx}")
        if opt_name in ("color", "colour", "size", "storage", "capacity", "flavor", "flavour", "pack size"):
            canon_key = {"colour": "color", "capacity": "storage", "flavor": "flavour", "pack size": "size"}.get(opt_name, opt_name)
            if is_unselected_multivariant:
                shopify_selected_attrs[canon_key] = {"value": None, "source": "unknown", "span": None}
            elif opt_val:
                shopify_selected_attrs[canon_key] = {"value": str(opt_val), "source": selected_source, "span": str(opt_val)}

    return ClientPayload(
        retailer=retailer,
        url=original_url,
        title=full_title if read_consumable(full_title) else full_title[:300],
        brand=brand,
        sku=sku,
        listed_price=float(listed_dec),
        mrp=float(mrp_dec) if mrp_dec is not None else None,
        in_stock=in_stock,
        seller_name=seller,
        variant_specs={
            **(extract_variant_specs_from_title(full_title) if not is_unselected_multivariant else {}),
            "extraction_tier": "tier0_shopify_json",
            "shopify_variant_id": chosen.get("id"),
            "selected_attrs": shopify_selected_attrs,
            "variant_options": [
                {"url": f"{original_url.split('?')[0]}?variant={v['id']}", "label": str(v.get("title") or "")[:200]}
                for v in variants if len(variants) > 1 and isinstance(v, dict) and v.get("id") and v is not chosen
            ][:60],
        },
        source="server",
    )


WOOCOMMERCE_PRODUCT_URL_RE = re.compile(r"/product/([a-zA-Z0-9._-]+?)/?$", re.I)


def build_woocommerce_store_api_url(url: str) -> str | None:
    """
    Detect WooCommerce `/product/<slug>` URLs and construct the public WooCommerce Store API endpoint:
    `https://store.in/wp-json/wc/store/v1/products?slug=<slug>`
    """
    if not url or not url.startswith(("http://", "https://")):
        return None
    parsed = urlparse(url)
    m = WOOCOMMERCE_PRODUCT_URL_RE.search(parsed.path or "")
    if not m:
        return None
    slug = m.group(1)
    return f"{parsed.scheme}://{parsed.netloc}/wp-json/wc/store/v1/products?slug={slug}"


def parse_woocommerce_store_api_json(
    data: Any,
    original_url: str,
) -> ClientPayload | None:
    """Parse WooCommerce Store API `/wp-json/wc/store/v1/products` response into ClientPayload."""
    items = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
    if not items or not isinstance(items[0], dict):
        return None
    prod = items[0]
    title = str(prod.get("name") or "").strip()
    prices = prod.get("prices") or {}
    if not title or not isinstance(prices, dict):
        return None

    minor_unit = int(prices.get("currency_minor_unit") or 2)
    divisor = 10 ** minor_unit if minor_unit > 0 else 1
    raw_price = prices.get("price") or prices.get("sale_price")
    if raw_price is None:
        return None
    try:
        price_val = round(float(raw_price) / divisor, 2)
    except Exception:
        return None
    if price_val <= 0:
        return None

    mrp_val: float | None = None
    raw_reg = prices.get("regular_price")
    if raw_reg is not None:
        try:
            reg = round(float(raw_reg) / divisor, 2)
            if reg >= price_val:
                mrp_val = reg
        except Exception:
            pass

    retailer = detect_retailer_key(original_url)
    domain = extract_domain(original_url)
    brand = extract_clean_brand(None, title, domain=domain)
    in_stock = bool(prod.get("is_in_stock", True) and prod.get("is_purchasable", True))
    sku = str(prod.get("sku") or prod.get("id") or _extract_sku_from_url(original_url))[:64]
    images = prod.get("images") or []
    img_url = images[0].get("src") if (images and isinstance(images[0], dict)) else None

    return ClientPayload(
        retailer=retailer,
        url=original_url,
        title=title[:300],
        brand=brand or None,
        sku=sku,
        listed_price=price_val,
        mrp=mrp_val,
        image_url=img_url,
        in_stock=in_stock,
        seller_name=None,
        variant_specs={
            **extract_variant_specs_from_title(title),
            "extraction_tier": "tier0_woocommerce_json",
        },
        source="server",
    )


def build_tatacliq_api_url(url: str) -> str | None:
    """Tata CLiQ pages are an empty app shell; the page's own product endpoint carries title, price and stock."""
    m = re.search(r"/p-(mp\d{6,})", urlparse(url).path, re.I)
    if not m or not extract_domain(url).endswith("tatacliq.com"):
        return None
    return (f"https://www.tatacliq.com/marketplacewebservices/v2/mpl/products/productDetails/"
            f"{m.group(1).upper()}?isPwa=true&isMDE=true&isDynamicVar=true")


def parse_tatacliq_product_json(data: dict, original_url: str) -> ClientPayload | None:
    if not isinstance(data, dict) or data.get("status") != "SUCCESS":
        return None
    title = str(data.get("productTitle") or data.get("productName") or "").strip()
    price = parse_price_decimal((data.get("winningSellerPrice") or {}).get("value"))
    if not title or not price or price <= 0:
        return None
    mrp = parse_price_decimal((data.get("mrpPrice") or {}).get("value"))
    images = data.get("galleryImagesList") or []
    img = None
    if images and isinstance(images[0], dict):
        img = next((g.get("value") for g in images[0].get("galleryImages") or [] if isinstance(g, dict)), None)
    return ClientPayload(
        retailer=detect_retailer_key(original_url),
        url=original_url,
        title=title[:300],
        brand=str(data.get("brandName") or "").strip() or None,
        sku=str(data.get("productListingId") or "")[:64] or None,
        listed_price=float(price),
        mrp=float(mrp) if mrp and mrp >= price else None,
        image_url=("https:" + img) if isinstance(img, str) and img.startswith("//") else img,
        in_stock=not bool(data.get("allOOStock")),
        seller_name=str(data.get("winningSellerName") or "").strip() or None,
        variant_specs={**extract_variant_specs_from_title(title), "extraction_tier": "tier0_tatacliq_json"},
        source="server",
    )


async def extract_from_url(
    url: str,
    *,
    allow_tier2: bool = True,
    require_transactional: bool = True,
    redis_client=None,
) -> tuple[ClientPayload | None, str]:
    """Fetch through the orchestrator and parse. Returns (payload_or_none, tier_used_or_failure).
    `allow_tier2=False` keeps the browser out (the paid tier may still run after a block)."""
    if reason := server_fetch_refusal(url):
        return None, reason
    if is_blocked_non_retailer_domain(url):
        return None, "blocked_non_retailer"
    orch = get_orchestrator()

    # ── Tier 0: stores that publish product JSON (Shopify, WooCommerce, Tata CLiQ) ──
    for json_url, parse_json, label in (
        (build_shopify_json_url(url), parse_shopify_product_json, "tier0_shopify_json"),
        (build_woocommerce_store_api_url(url), parse_woocommerce_store_api_json, "tier0_woocommerce_json"),
        (build_tatacliq_api_url(url), parse_tatacliq_product_json, "tier0_tatacliq_json"),
    ):
        if not json_url:
            continue
        try:
            jpage = await orch.fetch(json_url, kind="json", use_browser=False)
        except SitePausedError:
            return None, "circuit_open:paused"
        except RobotsDisallowedError:
            continue
        if (jpage.error or "").startswith("circuit_open"):
            return None, jpage.error
        if not jpage.ok:
            continue
        try:
            p0 = parse_json(json.loads(jpage.body), url)
        except Exception as exc:
            logger.debug("%s skipped for %s: %s", label, url, exc)
            continue
        if p0 and p0.listed_price and p0.listed_price > 0 \
                and not is_generic_or_invalid_listing(p0.title, p0.listed_price, p0.url)[0]:
            return p0, label

    # ── Tiers 1-4: fast request, pinned session, pooled browser, paid; each only when the one below fails ──
    try:
        page = await orch.fetch(url, use_browser=allow_tier2)
    except SitePausedError:
        return None, "circuit_open:paused"
    except RobotsDisallowedError:
        return None, "robots_disallowed"
    read_any = False
    while page.ok:
        if is_blocked_non_retailer_domain(page.final_url):
            return None, "blocked_non_retailer"
        if agg := await _aggregator_rejection(page.body, page.final_url):
            return None, agg
        read_any = True
        label = ("cached_" if page.from_cache else "") + _TIER_LABELS[page.tier]
        payload = await _off_loop(parse_html_to_payload, page.body, page.final_url, extraction_tier=label,
                                  require_transactional_signals=require_transactional)
        if payload and payload.listed_price and payload.listed_price > 0 \
                and not is_generic_or_invalid_listing(payload.title, payload.listed_price, payload.url)[0]:
            await orch.confirm(page)
            if not page.from_cache:
                from app.seller.reviews import remember_page

                await remember_page(url, page.body)  # the buyers' reviews came with the price
            return payload, label
        if page.from_cache:
            return None, "extraction_failed"
        if page.tier >= Tier.BROWSER or not allow_tier2:
            await orch.note_parser_drift(page)
            return None, "extraction_failed"
        try:
            page = await orch.fetch(url, after=page.tier, use_browser=allow_tier2)
        except RobotsDisallowedError:
            return None, "robots_disallowed"
    return None, ("extraction_failed" if read_any and page.error == "no_tier_available" else page.failure)


_TIER_LABELS = {Tier.HTTP: "tier1_http", Tier.SESSION: "tier1_session", Tier.BROWSER: "tier2_stealth",
                Tier.PAID: "tier3_alterlab"}


def payload_to_competitor_quote(
    payload: ClientPayload,
    match_score: float,
    extraction_tier: str,
    source: str = "searxng",
    store_bucket: str = "exact_match",
    variant_diff_badges: list[str] | None = None,
    variant_note: str | None = None,
    *,
    price_unconfirmed: bool = False,
    seller_type: str | None = None,
    is_grey_import: bool = False,
    grey_import_reason: str | None = None,
    title_spec_conflict: bool = False,
) -> CompetitorQuote:
    unconf = price_unconfirmed or bool((payload.variant_specs or {}).get("price_unconfirmed"))
    return CompetitorQuote(
        retailer=payload.retailer,
        title=payload.title,
        listed_price=payload.listed_price,
        mrp=payload.mrp,
        currency=getattr(payload, "currency", "INR") or "INR",
        url=payload.url,
        sku=payload.sku,
        in_stock=payload.in_stock,
        is_transactional_store=getattr(payload, "is_transactional_store", True),
        seller_name=payload.seller_name,
        seller_rating=payload.seller_rating,
        delivery_fee=payload.delivery_fee,
        delivery_estimate=getattr(payload, "delivery_estimate", None),
        eta_label=getattr(payload, "delivery_estimate", None),
        pincode_confirmed=bool(getattr(payload, "delivery_estimate", None) and getattr(payload, "pincode", None)),
        bank_offer_summary=payload.raw_bank_offers[0] if payload.raw_bank_offers else None,
        raw_bank_offers=list(payload.raw_bank_offers or []),
        match_score=match_score,
        extraction_tier=extraction_tier,
        image_url=payload.image_url,
        source=source,
        store_bucket=store_bucket,  # type: ignore[arg-type]
        variant_diff_badges=variant_diff_badges or [],
        variant_note=variant_note,
        price_unconfirmed=unconf,
        seller_type=seller_type,
        is_grey_import=is_grey_import,
        grey_import_reason=grey_import_reason,
        title_spec_conflict=title_spec_conflict,
    )
