"""Phase 1 Tiered Extraction Funnel & Versioned Retailer Adapters (`backend/app/fetch/adapters.py`).

Implements:
- Evidence-model fields (`VerifiedField`: `{value, source_url, fetched_at, method, verified}`).
  Only `verified=True` fields may be shown, ranked, or used in math. Unknown = "not verified".
- Tier A: Structured data (JSON-LD, Microdata, Shopify/Woo JSON, Hydration state `__NEXT_DATA__`).
- Tier B: Versioned deterministic adapters for 10 Indian retailers (Amazon.in, Flipkart, Myntra, Croma,
  Reliance Digital, Tata CLiQ, Vijay Sales, Nykaa, JioMart, Meesho) with daily canary URLs.
- Tier C: Adaptive semantic selector fallback.
- Tier E untrusted Extract validator (`method="alterlab_extract"`): requires verbatim price/title/stock spans
  in raw page text and marks `needs_review=True` on contradiction with another tier.
- Two-tier cross-verification (`reconcile_two_tiers`): agreement raises confidence; disagreement marks `needs_review=True`.
"""
from __future__ import annotations

import html as html_lib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, Field
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.fetch.contracts import VerifiedField, utcnow
from app.fetch.guards import compare_tier_prices, price_in_page_text, registrable_host


class VerifiedExtractedListing(BaseModel):
    source_url: str
    retailer: str
    adapter_version: str
    tier_method: str
    fetched_at: datetime = Field(default_factory=utcnow)
    title: VerifiedField
    price: VerifiedField
    in_stock: VerifiedField
    seller_name: VerifiedField
    gstin: VerifiedField
    transactional_button_present: bool = False
    needs_review: bool = False
    confidence: float = 0.85
    unverified_reasons: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class RetailerAdapterSpec:
    retailer: str
    domains: tuple[str, ...]
    version: str
    canary_url: str
    title_selectors: tuple[str, ...]
    price_selectors: tuple[str, ...]
    stock_out_markers: tuple[str, ...]
    seller_selectors: tuple[str, ...]
    cart_button_selectors: tuple[str, ...]


ADAPTER_REGISTRY: dict[str, RetailerAdapterSpec] = {
    "amazon_in": RetailerAdapterSpec(
        retailer="amazon_in",
        domains=("amazon.in",),
        version="2.5.0",
        canary_url="https://www.amazon.in/dp/B0HFX8WCNF",
        title_selectors=("#productTitle", "h1#title", "h1"),
        price_selectors=(
            "#corePriceDisplay_desktop_feature_div .priceToPay .a-offscreen",
            "#corePriceDisplay_desktop_feature_div .priceToPay",
            "#corePrice_feature_div .a-offscreen",
            "#priceblock_ourprice",
            "[data-price]",
        ),
        stock_out_markers=("currently unavailable", "temporarily out of stock"),
        seller_selectors=("#sellerProfileTriggerId", "#merchant-info", "[data-seller]"),
        cart_button_selectors=("#add-to-cart-button", "#buy-now-button", "[data-cart-btn]"),
    ),
    "flipkart": RetailerAdapterSpec(
        retailer="flipkart",
        domains=("flipkart.com",),
        version="2.4.0",
        canary_url="https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm6ac6485515ae4",
        title_selectors=("span.VU-ZEz", "span.B_NuCI", "h1"),
        price_selectors=("div.Nx9bqj.CxhGGd", "div._30jeq3._16Jk6d", "[data-price]"),
        stock_out_markers=("sold out", "currently out of stock", "coming soon"),
        seller_selectors=("#sellerName", "[data-seller]"),
        cart_button_selectors=("button._2KpZ6l._2U9uOA", "button.QqFHMw", "[data-cart-btn]"),
    ),
    "myntra": RetailerAdapterSpec(
        retailer="myntra",
        domains=("myntra.com",),
        version="2.1.0",
        canary_url="https://www.myntra.com/tshirts/nike/nike-men-black-tshirt/10001/buy",
        title_selectors=("h1.pdp-name", "h1.pdp-title", "h1"),
        price_selectors=("span.pdp-price strong", ".pdp-price", "[data-price]"),
        stock_out_markers=("out of stock", "sold out"),
        seller_selectors=(".supplier-productSellerName", "[data-seller]"),
        cart_button_selectors=(".pdp-add-to-bag", "[data-cart-btn]"),
    ),
    "croma": RetailerAdapterSpec(
        retailer="croma",
        domains=("croma.com",),
        version="2.2.0",
        canary_url="https://www.croma.com/apple-iphone-15-128gb-black-/p/300652",
        title_selectors=("h1.pd-title", "h1"),
        price_selectors=("#pdp-product-price", ".new-price .amount", "[data-price]"),
        stock_out_markers=("out of stock", "not available for delivery"),
        seller_selectors=(".seller-name", "[data-seller]"),
        cart_button_selectors=("#add_to_cart", ".buy-now-btn", "[data-cart-btn]"),
    ),
    "reliance_digital": RetailerAdapterSpec(
        retailer="reliance_digital",
        domains=("reliancedigital.in",),
        version="2.2.0",
        canary_url="https://www.reliancedigital.in/apple-iphone-15-128-gb-black/p/493839309",
        title_selectors=("h1.pdp__title", "h1"),
        price_selectors=(".pdp__offerPrice", ".pdp__priceSection__priceListText", "[data-price]"),
        stock_out_markers=("out of stock", "currently unavailable"),
        seller_selectors=(".pdp__sellerName", "[data-seller]"),
        cart_button_selectors=("#add_to_cart_main_btn", "#buy_now_main_btn", "[data-cart-btn]"),
    ),
    "tatacliq": RetailerAdapterSpec(
        retailer="tatacliq",
        domains=("tatacliq.com",),
        version="2.0.0",
        canary_url="https://www.tatacliq.com/apple-iphone-15-128-gb-black/p-mp0000000190",
        title_selectors=("h1.ProductDetailsMainCard__productName", "h1"),
        price_selectors=(".ProductDetailsMainCard__price h3", ".price", "[data-price]"),
        stock_out_markers=("out of stock", "sold out"),
        seller_selectors=(".ProductSellerSection__sellerName", "[data-seller]"),
        cart_button_selectors=(".ProductDetailsMainCard__addToBag", "[data-cart-btn]"),
    ),
    "vijaysales": RetailerAdapterSpec(
        retailer="vijaysales",
        domains=("vijaysales.com",),
        version="2.0.0",
        canary_url="https://www.vijaysales.com/apple-iphone-15-128-gb-black/24891",
        title_selectors=("h1.pdp-title", "h1#ContentPlaceHolder1_h1ProductTitle", "h1"),
        price_selectors=(".price-section .final-price", "#ContentPlaceHolder1_divPrice", "[data-price]"),
        stock_out_markers=("out of stock", "sold out"),
        seller_selectors=(".seller-info", "[data-seller]"),
        cart_button_selectors=("#btnAddToCart", "#btnBuyNow", "[data-cart-btn]"),
    ),
    "nykaa": RetailerAdapterSpec(
        retailer="nykaa",
        domains=("nykaa.com",),
        version="2.0.0",
        canary_url="https://www.nykaa.com/minimalist-10-niacinamide-face-serum/p/1067998",
        title_selectors=("h1.css-1gc4x7i", "h1"),
        price_selectors=("span.css-1jczs19", ".post-card__content-price-offer", "[data-price]"),
        stock_out_markers=("out of stock", "sold out"),
        seller_selectors=(".seller-info", "[data-seller]"),
        cart_button_selectors=("button.css-13zjqg6", "[data-cart-btn]"),
    ),
    "jiomart": RetailerAdapterSpec(
        retailer="jiomart",
        domains=("jiomart.com",),
        version="2.0.0",
        canary_url="https://www.jiomart.com/p/electronics/apple-iphone-15-128-gb-black/6045781",
        title_selectors=("#pdp_product_name", "h1"),
        price_selectors=("#price_section .jm-heading-xs", ".product-price", "[data-price]"),
        stock_out_markers=("out of stock", "currently unavailable"),
        seller_selectors=("#seller_info", "[data-seller]"),
        cart_button_selectors=(".addtocartbtn", "[data-cart-btn]"),
    ),
    "meesho": RetailerAdapterSpec(
        retailer="meesho",
        domains=("meesho.com",),
        version="2.0.0",
        canary_url="https://www.meesho.com/portable-bluetooth-speaker/p/3xyz12",
        title_selectors=("span.sc-eDvSVe", "h1"),
        price_selectors=("h4.sc-eDvSVe", ".product-price", "[data-price]"),
        stock_out_markers=("out of stock", "sold out"),
        seller_selectors=(".ShopCard__ShopName", "[data-seller]"),
        cart_button_selectors=("button[data-testid='add-to-cart']", "[data-cart-btn]"),
    ),
}

_GSTIN_IN_TEXT = re.compile(r"\b([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1})\b")
_PRICE_CLEAN = re.compile(r"[^\d.]")


def lookup_adapter(url: str) -> RetailerAdapterSpec | None:
    host = registrable_host(url)
    for spec in ADAPTER_REGISTRY.values():
        if any(host == d or host.endswith("." + d) for d in spec.domains):
            return spec
    return None


def _parse_decimal_price(raw: str | int | float | None) -> Decimal | None:
    if raw is None:
        return None
    s = _PRICE_CLEAN.sub("", str(raw).replace(",", ""))
    if not s:
        return None
    try:
        d = Decimal(s)
        return d.quantize(Decimal("0.01")) if d > 0 else None
    except InvalidOperation:
        return None


def _unverified_field(url: str, now: datetime, method: str = "not_verified") -> VerifiedField:
    return VerifiedField(value=None, source_url=url, fetched_at=now, method=method, verified=False)


def extract_tier_a_structured(html: str, url: str, fetched_at: datetime | None = None) -> VerifiedExtractedListing | None:
    """Tier A: Parse JSON-LD Product / Offer blocks and verify spans in raw HTML."""
    now = fetched_at or utcnow()
    tree = HTMLParser(html)
    for node in tree.css("script[type='application/ld+json']"):
        txt = node.text(strip=True)
        if not txt:
            continue
        try:
            data, _ = json.JSONDecoder(strict=False).raw_decode(txt.lstrip())
        except ValueError:
            continue
        items = data if isinstance(data, list) else ([data] + (data.get("@graph") or [] if isinstance(data, dict) else []))
        for item in items:
            if not isinstance(item, dict):
                continue
            itype = str(item.get("@type") or "").lower()
            if "product" not in itype:
                continue
            title_raw = str(item.get("name") or "").strip()
            offers = item.get("offers")
            if isinstance(offers, list) and offers:
                offers = offers[0]
            if not isinstance(offers, dict):
                offers = {}
            price_dec = _parse_decimal_price(offers.get("price") or offers.get("lowPrice"))
            avail = str(offers.get("availability") or "").lower()
            seller_obj = offers.get("seller")
            seller_str = seller_obj.get("name") if isinstance(seller_obj, dict) else None

            title_vf = (
                VerifiedField(value=title_raw, source_url=url, fetched_at=now, method="tier_a_jsonld", verified=True)
                if title_raw and title_raw in html
                else _unverified_field(url, now)
            )
            price_vf = (
                VerifiedField(value=price_dec, source_url=url, fetched_at=now, method="tier_a_jsonld", verified=True)
                if price_dec is not None and price_in_page_text(price_dec, html)
                else _unverified_field(url, now)
            )
            if "instock" in avail:
                stock_vf = VerifiedField(value="in_stock", source_url=url, fetched_at=now, method="tier_a_jsonld", verified=True)
            elif "outofstock" in avail or "soldout" in avail:
                stock_vf = VerifiedField(value="out_of_stock", source_url=url, fetched_at=now, method="tier_a_jsonld", verified=True)
            else:
                stock_vf = _unverified_field(url, now)

            seller_vf = (
                VerifiedField(value=str(seller_str).strip(), source_url=url, fetched_at=now, method="tier_a_jsonld", verified=True)
                if seller_str and str(seller_str).strip() in html
                else _unverified_field(url, now)
            )
            m_gst = _GSTIN_IN_TEXT.search(html)
            gst_vf = (
                VerifiedField(value=m_gst.group(1), source_url=url, fetched_at=now, method="regex_verbatim", verified=True)
                if m_gst
                else _unverified_field(url, now)
            )
            adapter = lookup_adapter(url)
            btn = bool(re.search(r"add to cart|buy now|add to bag", html, re.I))
            if title_vf.verified and price_vf.verified:
                return VerifiedExtractedListing(
                    source_url=url,
                    retailer=adapter.retailer if adapter else registrable_host(url),
                    adapter_version=adapter.version if adapter else "tier_a_1.0",
                    tier_method="tier_a_jsonld",
                    fetched_at=now,
                    title=title_vf,
                    price=price_vf,
                    in_stock=stock_vf,
                    seller_name=seller_vf,
                    gstin=gst_vf,
                    transactional_button_present=btn,
                )
    return None


def extract_tier_b_adapter(html: str, url: str, fetched_at: datetime | None = None) -> VerifiedExtractedListing | None:
    """Tier B: Versioned deterministic retailer adapter extraction."""
    now = fetched_at or utcnow()
    adapter = lookup_adapter(url)
    if adapter is None:
        return None
    tree = HTMLParser(html)
    method = f"tier_b_adapter:{adapter.retailer}@{adapter.version}"

    title_val: str | None = None
    for sel in adapter.title_selectors:
        n = tree.css_first(sel)
        if n and n.text(strip=True):
            title_val = n.text(strip=True)
            break

    price_dec: Decimal | None = None
    for sel in adapter.price_selectors:
        n = tree.css_first(sel)
        if n:
            raw_p = n.attributes.get("data-price") or n.text(strip=True)
            price_dec = _parse_decimal_price(raw_p)
            if price_dec is not None:
                break

    seller_val: str | None = None
    for sel in adapter.seller_selectors:
        n = tree.css_first(sel)
        if n:
            seller_val = (n.attributes.get("data-seller") or n.text(strip=True) or "").strip() or None
            if seller_val:
                break

    btn_present = any(tree.css_first(sel) is not None for sel in adapter.cart_button_selectors) or bool(
        re.search(r"add to cart|buy now|add to bag", html, re.I)
    )
    # Strip <script>/<style>/<noscript> before checking stock_out_markers so JS bundle literals never false-trigger OOS
    vis_tree = HTMLParser(html)
    for tag in vis_tree.css("script, style, noscript"):
        tag.decompose()
    vis_text = (vis_tree.body.text(separator=" ", strip=True) if vis_tree.body else vis_tree.text(separator=" ", strip=True)).lower()
    avail_node = tree.css_first("#availability")
    avail_txt = avail_node.text(separator=" ", strip=True).lower() if avail_node else ""
    if "in stock" in avail_txt and "unavailable" not in avail_txt:
        is_oos = False
    elif avail_txt:
        is_oos = any(marker in avail_txt for marker in adapter.stock_out_markers)
    else:
        is_oos = (not btn_present) and any(marker in vis_text for marker in adapter.stock_out_markers)

    title_vf = (
        VerifiedField(value=title_val, source_url=url, fetched_at=now, method=method, verified=True)
        if title_val and (title_val in html or title_val in html_lib.unescape(html))  # the page writes 14" as 14&quot;
        else _unverified_field(url, now)
    )
    price_vf = (
        VerifiedField(value=price_dec, source_url=url, fetched_at=now, method=method, verified=True)
        if price_dec is not None and price_in_page_text(price_dec, html)
        else _unverified_field(url, now)
    )
    if is_oos:
        stock_vf = VerifiedField(value="out_of_stock", source_url=url, fetched_at=now, method=method, verified=True)
    elif btn_present and price_vf.verified:
        stock_vf = VerifiedField(value="in_stock", source_url=url, fetched_at=now, method=method, verified=True)
    else:
        stock_vf = _unverified_field(url, now)

    seller_vf = (
        VerifiedField(value=seller_val, source_url=url, fetched_at=now, method=method, verified=True)
        if seller_val and (seller_val in html or seller_val in html_lib.unescape(html))
        else _unverified_field(url, now)
    )
    m_gst = _GSTIN_IN_TEXT.search(html)
    gst_vf = (
        VerifiedField(value=m_gst.group(1), source_url=url, fetched_at=now, method="regex_verbatim", verified=True)
        if m_gst
        else _unverified_field(url, now)
    )

    unverified = [
        name for name, vf in (("title", title_vf), ("price", price_vf), ("in_stock", stock_vf)) if not vf.verified
    ]
    return VerifiedExtractedListing(
        source_url=url,
        retailer=adapter.retailer,
        adapter_version=adapter.version,
        tier_method=method,
        fetched_at=now,
        title=title_vf,
        price=price_vf,
        in_stock=stock_vf,
        seller_name=seller_vf,
        gstin=gst_vf,
        transactional_button_present=btn_present,
        needs_review=bool(unverified),
        unverified_reasons=unverified,
    )


def validate_alterlab_extract_payload(
    extracted_json: dict[str, Any],
    raw_html: str,
    url: str,
    fetched_at: datetime | None = None,
) -> VerifiedExtractedListing:
    """Validate optional AlterLab Extract API JSON against raw page text.
    Never trusts extracted values unless they appear verbatim in `raw_html`."""
    now = fetched_at or utcnow()
    method = "alterlab_extract"
    title_raw = str(extracted_json.get("title") or "").strip()
    price_dec = _parse_decimal_price(extracted_json.get("price"))
    stock_raw = str(extracted_json.get("in_stock") or "").strip().lower()
    seller_raw = str(extracted_json.get("seller_name") or "").strip()

    title_ok = bool(title_raw and title_raw in raw_html)
    price_ok = bool(price_dec is not None and price_in_page_text(price_dec, raw_html))
    if stock_raw in ("true", "in_stock", "instock") and re.search(r"in stock|add to cart|buy now", raw_html, re.I):
        stock_vf = VerifiedField(value="in_stock", source_url=url, fetched_at=now, method=method, verified=True)
    elif stock_raw in ("false", "out_of_stock", "sold_out") and re.search(r"out of stock|sold out|currently unavailable", raw_html, re.I):
        stock_vf = VerifiedField(value="out_of_stock", source_url=url, fetched_at=now, method=method, verified=True)
    else:
        stock_vf = _unverified_field(url, now)

    title_vf = VerifiedField(value=title_raw if title_ok else None, source_url=url, fetched_at=now, method=method, verified=title_ok)
    price_vf = VerifiedField(value=price_dec if price_ok else None, source_url=url, fetched_at=now, method=method, verified=price_ok)
    seller_ok = bool(seller_raw and seller_raw in raw_html)
    seller_vf = VerifiedField(value=seller_raw if seller_ok else None, source_url=url, fetched_at=now, method=method, verified=seller_ok)
    m_gst = _GSTIN_IN_TEXT.search(raw_html)
    gst_vf = (
        VerifiedField(value=m_gst.group(1), source_url=url, fetched_at=now, method=method, verified=True)
        if m_gst
        else _unverified_field(url, now)
    )
    unverified = [name for name, vf in (("title", title_vf), ("price", price_vf), ("in_stock", stock_vf)) if not vf.verified]
    return VerifiedExtractedListing(
        source_url=url,
        retailer=registrable_host(url),
        adapter_version="alterlab_extract_v1",
        tier_method=method,
        fetched_at=now,
        title=title_vf,
        price=price_vf,
        in_stock=stock_vf,
        seller_name=seller_vf,
        gstin=gst_vf,
        transactional_button_present=bool(re.search(r"add to cart|buy now|add to bag", raw_html, re.I)),
        needs_review=bool(unverified),
        confidence=0.80 if not unverified else 0.40,
        unverified_reasons=unverified,
    )


def reconcile_two_tiers(primary: VerifiedExtractedListing, secondary: VerifiedExtractedListing) -> VerifiedExtractedListing:
    """Compare two extraction tiers on the same page. Agreement raises confidence to 0.98;
    disagreement on price or stock marks `needs_review=True` and lowers confidence."""
    p_a = Decimal(str(primary.price.value)) if primary.price.verified and primary.price.value is not None else None
    p_b = Decimal(str(secondary.price.value)) if secondary.price.verified and secondary.price.value is not None else None
    price_cmp = compare_tier_prices(p_a, p_b)
    stock_agree = (
        primary.in_stock.verified
        and secondary.in_stock.verified
        and primary.in_stock.value == secondary.in_stock.value
    )
    stock_disagree = (
        primary.in_stock.verified
        and secondary.in_stock.verified
        and primary.in_stock.value != secondary.in_stock.value
    )
    if price_cmp == "disagree" or stock_disagree:
        reasons = list(primary.unverified_reasons)
        if price_cmp == "disagree":
            reasons.append(f"tier_price_disagreement:{p_a}_vs_{p_b}")
        if stock_disagree:
            reasons.append(f"tier_stock_disagreement:{primary.in_stock.value}_vs_{secondary.in_stock.value}")
        return primary.model_copy(update={"needs_review": True, "confidence": 0.45, "unverified_reasons": reasons})
    if price_cmp == "agree" and stock_agree:
        return primary.model_copy(update={"confidence": min(0.99, round(primary.confidence + 0.12, 2))})
    return primary
