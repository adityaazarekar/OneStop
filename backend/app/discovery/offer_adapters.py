"""Workstream 6: Per-Store Offer Adapters, TTL Cache & Explicit Offer Status Model.

Reports offer availability separately from price:
  - `OFFERS_READ`: >=1 offer parsed with complete, verifiable terms
  - `OFFERS_PARTIAL`: some offers read, or only teaser/incomplete terms found
  - `NO_OFFERS_FOUND`: page fetched cleanly, no merchant offers published
  - `OFFERS_BLOCKED`: HTTP 403/429/captcha/timeout/SPA shell blocked automated read

Respects robots/ToS and rate limits; never caches failures or blocks.
Zero hardcoded winning amounts — every adapter emits `UniversalOffer` records and
the shared deterministic calculator (`universal_calculator.py`) handles math.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Awaitable, Callable, Protocol

from urllib.parse import urlparse

from pydantic import BaseModel, Field
from selectolax.lexbor import LexborHTMLParser

from app.discovery import availability
from app.discovery.offer_readers import check_against_terms, read_added_fee, read_flipkart_offers, read_reliance_offers
from app.fetch.guards import server_fetch_refusal
from app.fetch.orchestrator import get_orchestrator
from app.fetch.robots import ensure_allowed
from app.services.rate_guard import note_refusal
from app.pricing.offer_eligibility import OfferStatus, UniversalOffer
from app.pricing.terms_extractor import (
    extract_universal_offer_from_clause,
    parse_amazon_offers_html,
    parse_jiomart_pdp_offers_and_seller,
    parse_vijaysales_bank_offers_html,
    parse_vijaysales_pdp_meta,
)

logger = logging.getLogger(__name__)

# Callable returning (http_status, html_text) for deterministic offline testing
HtmlFetcher = Callable[[str], Awaitable[tuple[int, str]]]

_CACHE_TTL_PDP_SECONDS = 30 * 60
_CACHE_TTL_HUB_SECONDS = 6 * 60 * 60

_offer_cache: dict[tuple[str, str], tuple[float, "StoreOffersFetchResult"]] = {}
_hub_cache: dict[str, tuple[float, list[UniversalOffer]]] = {}


class StoreOffersFetchResult(BaseModel):
    store: str
    status: OfferStatus
    offers: list[UniversalOffer] = Field(default_factory=list)
    unverified_offers: list[UniversalOffer] = Field(default_factory=list)
    source_urls: list[str] = Field(default_factory=list)
    checked_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    fee: int = 0  # charged on every order, however you pay
    fee_label: str = ""
    seller_name: str | None = None
    delivery_estimate: str | None = None
    pdp_notes: list[str] = Field(default_factory=list)
    error_reason: str | None = None
    from_cache: bool = False


def clear_offer_adapter_cache() -> None:
    _offer_cache.clear()
    _hub_cache.clear()


def _is_blocked_html(status_code: int, html: str) -> tuple[bool, str | None]:
    if status_code in (403, 429, 503):
        return True, f"HTTP {status_code} from store"
    if status_code >= 400 or status_code == 0:
        return True, f"HTTP {status_code}"
    low = (html or "").lower()
    if len(low) < 400:
        return True, "Empty or truncated response"
    # Only scan anti-bot tokens on short challenge pages or <title> — real 800KB PDPs (e.g. JioMart) often include 'recaptcha' JS config!
    title_start = low.find("<title")
    title_end = low.find("</title>", title_start) if title_start != -1 else -1
    title_txt = low[title_start:title_end] if (title_start != -1 and title_end != -1) else ""
    if any(tok in title_txt for tok in ("robot check", "access denied", "attention required", "just a moment")):
        return True, "Anti-bot / captcha challenge returned"
    if len(low) < 45000 and any(tok in low for tok in ("robot check", "validatecaptcha", "attention required! | cloudflare")):
        return True, "Anti-bot / captcha challenge returned"
    return False, None


async def _default_curl_fetch(url: str, timeout: int = 12) -> tuple[int, str]:
    if server_fetch_refusal(url):
        return 0, ""
    try:
        if html := await get_orchestrator().cached_html(url):
            return 200, html  # the comparison read this page moments ago
        await ensure_allowed(url)
        from curl_cffi.requests import AsyncSession
        async with AsyncSession(impersonate="chrome") as session:
            resp = await session.get(url, timeout=timeout)
            if resp.status_code in (403, 429, 503):
                await note_refusal(url, resp.status_code, resp.headers.get("retry-after"))
            return int(resp.status_code), resp.text or ""
    except Exception as exc:
        logger.warning("offer_adapter fetch failed for %s: %s", url, exc)
        return 0, ""


def _split_verified(offers: list[UniversalOffer]) -> tuple[list[UniversalOffer], list[UniversalOffer]]:
    verified: list[UniversalOffer] = []
    unverified: list[UniversalOffer] = []
    for o in offers:
        if o.is_cross_sell:
            unverified.append(
                o.model_copy(
                    update={
                        "terms_complete": False,
                        "missing_terms_reason": o.missing_terms_reason or "Cross-sell/future-order coupon — not a discount on this item.",
                    }
                )
            )
        elif o.terms_complete:
            verified.append(o)
        else:
            unverified.append(o)
    return verified, unverified


def _derive_status(verified: list[UniversalOffer], unverified: list[UniversalOffer]) -> OfferStatus:
    if verified and unverified:
        return "OFFERS_PARTIAL"
    if verified:
        return "OFFERS_READ"
    if unverified:
        return "OFFERS_PARTIAL"
    return "NO_OFFERS_FOUND"


class StoreOfferAdapter(Protocol):
    store_key: str

    async def fetch_offers(
        self,
        url: str,
        *,
        raw_offer_texts: list[str] | None = None,
        allow_live_fetch: bool = True,
        fetcher: HtmlFetcher | None = None,
    ) -> StoreOffersFetchResult: ...


def _merge_raw_texts(
    store: str,
    url: str,
    existing: list[UniversalOffer],
    raw_offer_texts: list[str] | None,
    now: datetime,
) -> list[UniversalOffer]:
    if not raw_offer_texts:
        return existing
    merged = list(existing)
    seen = {o.offer_id for o in merged}
    for raw in raw_offer_texts:
        uo = extract_universal_offer_from_clause(raw, store=store, source_url=url, scraped_at=now)
        if uo and uo.offer_id not in seen:
            seen.add(uo.offer_id)
            merged.append(uo)
    return merged


class AmazonOfferAdapter:
    store_key = "amazon_in"

    async def fetch_offers(
        self,
        url: str,
        *,
        raw_offer_texts: list[str] | None = None,
        allow_live_fetch: bool = True,
        fetcher: HtmlFetcher | None = None,
    ) -> StoreOffersFetchResult:
        now = datetime.now(timezone.utc)
        parsed: list[UniversalOffer] = []
        seller_name: str | None = None
        delivery: str | None = None
        notes: list[str] = []
        source_urls: list[str] = [url] if url else []
        error_reason: str | None = None

        if url and (allow_live_fetch or fetcher is not None):
            fn = fetcher or _default_curl_fetch
            status_code, html = await fn(url)
            blocked, b_reason = _is_blocked_html(status_code, html)
            if blocked:
                error_reason = b_reason
            else:
                parsed, ss_tokens, seller_name, delivery = parse_amazon_offers_html(html, source_url=url, scraped_at=now)
                if ss_tokens:
                    notes.append(f"Found {len(ss_tokens)} interactive Amazon offer drawer(s); full T&C side-sheets require browser session.")

        merged = _merge_raw_texts(self.store_key, url, parsed, raw_offer_texts, now)
        if not merged and error_reason:
            return StoreOffersFetchResult(
                store=self.store_key,
                status="OFFERS_BLOCKED",
                source_urls=source_urls,
                checked_at=now,
                error_reason=error_reason,
                pdp_notes=notes,
            )
        verified, unverified = _split_verified(merged)
        return StoreOffersFetchResult(
            store=self.store_key,
            status=_derive_status(verified, unverified),
            offers=verified,
            unverified_offers=unverified,
            source_urls=source_urls,
            checked_at=now,
            seller_name=seller_name,
            delivery_estimate=delivery,
            pdp_notes=notes,
            error_reason=error_reason,
        )


class VijaySalesOfferAdapter:
    store_key = "vijaysales"
    BANK_OFFERS_URL = "https://www.vijaysales.com/event-pages/bank-offers"

    async def fetch_offers(
        self,
        url: str,
        *,
        raw_offer_texts: list[str] | None = None,
        allow_live_fetch: bool = True,
        fetcher: HtmlFetcher | None = None,
    ) -> StoreOffersFetchResult:
        now = datetime.now(timezone.utc)
        fn = fetcher or _default_curl_fetch
        source_urls: list[str] = []
        notes: list[str] = []
        hub_offers: list[UniversalOffer] = []
        error_reason: str | None = None

        # 1. Read cached Vijay Sales bank-offers hub (real structured slabs)
        cached_hub = _hub_cache.get(self.BANK_OFFERS_URL)
        if cached_hub and cached_hub[0] > time.monotonic() and fetcher is None:
            hub_offers = cached_hub[1]
            source_urls.append(self.BANK_OFFERS_URL)
        elif allow_live_fetch or fetcher is not None:
            sc_hub, html_hub = await fn(self.BANK_OFFERS_URL)
            blocked_h, b_h = _is_blocked_html(sc_hub, html_hub)
            if not blocked_h:
                hub_offers = parse_vijaysales_bank_offers_html(html_hub, source_url=self.BANK_OFFERS_URL, scraped_at=now)
                source_urls.append(self.BANK_OFFERS_URL)
                if fetcher is None and hub_offers:
                    _hub_cache[self.BANK_OFFERS_URL] = (time.monotonic() + _CACHE_TTL_HUB_SECONDS, hub_offers)
            else:
                error_reason = f"bank-offers hub: {b_h}"

        # 2. Optional PDP meta (`bankLogoText` + `thingsToRememberText`)
        if url and (allow_live_fetch or fetcher is not None):
            sc_pdp, html_pdp = await fn(url)
            blocked_p, _ = _is_blocked_html(sc_pdp, html_pdp)
            if not blocked_p:
                source_urls.append(url)
                banks, rem = parse_vijaysales_pdp_meta(html_pdp)
                if banks:
                    notes.append("PDP lists bank EMI options for: " + ", ".join(banks[:8]))
                if rem:
                    notes.append(rem[:240])

        # What the shopper's own product page says beats the store-wide list for the same bank
        on_page = _merge_raw_texts(self.store_key, url or self.BANK_OFFERS_URL, [], raw_offer_texts, now)
        page_banks = {b for o in on_page for b in o.eligible_instruments.issuers}
        merged = on_page + [
            o.model_copy(update={"scope_note": "From the store's general bank offers page. Check that it applies to this item"})
            for o in hub_offers if not page_banks & set(o.eligible_instruments.issuers)
        ]
        if not merged and error_reason:
            return StoreOffersFetchResult(
                store=self.store_key,
                status="OFFERS_BLOCKED",
                source_urls=source_urls,
                checked_at=now,
                error_reason=error_reason,
                pdp_notes=notes,
            )
        verified, unverified = _split_verified(merged)
        return StoreOffersFetchResult(
            store=self.store_key,
            status=_derive_status(verified, unverified),
            offers=verified,
            unverified_offers=unverified,
            source_urls=source_urls,
            checked_at=now,
            pdp_notes=notes,
        )


class JioMartOfferAdapter:
    store_key = "jiomart"

    async def fetch_offers(
        self,
        url: str,
        *,
        raw_offer_texts: list[str] | None = None,
        allow_live_fetch: bool = True,
        fetcher: HtmlFetcher | None = None,
    ) -> StoreOffersFetchResult:
        now = datetime.now(timezone.utc)
        parsed: list[UniversalOffer] = []
        seller_name: str | None = None
        notes: list[str] = []
        source_urls: list[str] = [url] if url else []
        error_reason: str | None = None

        if url and (allow_live_fetch or fetcher is not None):
            fn = fetcher or _default_curl_fetch
            sc, html = await fn(url)
            blocked, b_reason = _is_blocked_html(sc, html)
            if blocked:
                error_reason = b_reason
            else:
                parsed, seller_name, seller_type = parse_jiomart_pdp_offers_and_seller(html, source_url=url, scraped_at=now)
                if seller_type == "1p" and seller_name:
                    notes.append(f"First-party seller: {seller_name}")
                if not parsed:
                    notes.append("JioMart loads bank/coupon offers dynamically at checkout (validate-offer API).")

        merged = _merge_raw_texts(self.store_key, url, parsed, raw_offer_texts, now)
        if not merged and error_reason:
            return StoreOffersFetchResult(
                store=self.store_key,
                status="OFFERS_BLOCKED",
                source_urls=source_urls,
                checked_at=now,
                error_reason=error_reason,
                pdp_notes=notes,
            )
        verified, unverified = _split_verified(merged)
        return StoreOffersFetchResult(
            store=self.store_key,
            status=_derive_status(verified, unverified),
            offers=verified,
            unverified_offers=unverified,
            source_urls=source_urls,
            checked_at=now,
            seller_name=seller_name,
            pdp_notes=notes,
        )


class FlipkartOfferAdapter:
    store_key = "flipkart"

    async def fetch_offers(
        self,
        url: str,
        *,
        raw_offer_texts: list[str] | None = None,
        allow_live_fetch: bool = True,
        fetcher: HtmlFetcher | None = None,
    ) -> StoreOffersFetchResult:
        now = datetime.now(timezone.utc)
        parsed: list[UniversalOffer] = []
        source_urls: list[str] = [url] if url else []
        error_reason: str | None = None
        fee, fee_label = 0, ""

        if url and (allow_live_fetch or fetcher is not None):
            fn = fetcher or _default_curl_fetch
            sc, html = await fn(url)
            blocked, b_reason = _is_blocked_html(sc, html)
            if blocked:
                error_reason = b_reason
            else:
                # The page's own offer box covers this item. Loose text on the page prices other items too.
                parsed = read_flipkart_offers(html, source_url=url, scraped_at=now)
                fee, fee_label = read_added_fee(html)
                raw_offer_texts = None if parsed else raw_offer_texts

        merged = _merge_raw_texts(self.store_key, url, parsed, raw_offer_texts, now)
        if not merged and error_reason:
            return StoreOffersFetchResult(
                store=self.store_key,
                status="OFFERS_BLOCKED",
                source_urls=source_urls,
                checked_at=now,
                error_reason=error_reason,
            )
        verified, unverified = _split_verified(merged)
        return StoreOffersFetchResult(
            store=self.store_key,
            fee=fee,
            fee_label=fee_label,
            status=_derive_status(verified, unverified),
            offers=verified,
            unverified_offers=unverified,
            source_urls=source_urls,
            checked_at=now,
            error_reason=error_reason,
        )


class RelianceDigitalOfferAdapter:
    store_key = "reliance_digital"
    API = "https://www.reliancedigital.in/ext/raven-api/"

    async def fetch_offers(
        self,
        url: str,
        *,
        raw_offer_texts: list[str] | None = None,
        allow_live_fetch: bool = True,
        fetcher: HtmlFetcher | None = None,
    ) -> StoreOffersFetchResult:
        now = datetime.now(timezone.utc)
        slug = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1] if url else ""
        found: list[UniversalOffer] | None = None
        if slug and allow_live_fetch:
            referer = "https://www.reliancedigital.in/"
            product = await availability._request(f"{self.API}catalog/v1.0/products/{slug}", referer=referer)
            article = str((product or {}).get("item_code") or "")
            if article.isdigit():
                data = await availability._request(f"{self.API}promotions?article-id={article}&slug={slug}", referer=referer)
                if data is not None:
                    found = read_reliance_offers(data, source_url=url, scraped_at=now)
        if found:
            pages = {o.terms_url for o in found if o.terms_url}
            texts = dict(zip(pages, await asyncio.gather(*(_terms_text(p, fetcher) for p in pages))))
            found = [check_against_terms(o, texts.get(o.terms_url or "", ""), now.date()) for o in found]
        merged = _merge_raw_texts(self.store_key, url, found or [], None if found else raw_offer_texts, now)
        if found is None and not merged:
            return StoreOffersFetchResult(
                store=self.store_key, status="OFFERS_BLOCKED", source_urls=[url] if url else [], checked_at=now,
                error_reason="Reliance Digital did not return its offers for this item.",
            )
        verified, unverified = _split_verified(merged)
        return StoreOffersFetchResult(
            store=self.store_key, status=_derive_status(verified, unverified), offers=verified, unverified_offers=unverified,
            source_urls=[url] if url else [], checked_at=now,
        )


_terms_cache: dict[str, tuple[float, str]] = {}


async def _terms_text(url: str, fetcher: HtmlFetcher | None = None) -> str:
    """Readable text of a store's terms page. These pages can be 12 MB, so the text is kept for six hours."""
    kept = _terms_cache.get(url)
    if kept and kept[0] > time.monotonic():
        return kept[1]
    status, html = await (fetcher or _default_curl_fetch)(url)
    if status != 200 or not html:
        return ""
    text = await asyncio.to_thread(_visible_text, html)
    _terms_cache[url] = (time.monotonic() + _CACHE_TTL_HUB_SECONDS, text)
    return text


def _visible_text(html: str) -> str:
    tree = LexborHTMLParser(html)
    for tag in tree.css("script,style,noscript"):
        tag.decompose()
    return " ".join(tree.body.text(separator=" ").split())[:20_000] if tree.body else ""


class GenericStoreOfferAdapter:
    def __init__(self, store_key: str) -> None:
        self.store_key = store_key

    async def fetch_offers(
        self,
        url: str,
        *,
        raw_offer_texts: list[str] | None = None,
        allow_live_fetch: bool = True,
        fetcher: HtmlFetcher | None = None,
    ) -> StoreOffersFetchResult:
        now = datetime.now(timezone.utc)
        merged = _merge_raw_texts(self.store_key, url, [], raw_offer_texts, now)
        verified, unverified = _split_verified(merged)
        return StoreOffersFetchResult(
            store=self.store_key,
            status=_derive_status(verified, unverified),
            offers=verified,
            unverified_offers=unverified,
            source_urls=[url] if url else [],
            checked_at=now,
            pdp_notes=[] if merged else ["We cannot read card offers from this store yet. Check its payment page."],
        )


def _normalize_store_key(store: str) -> str:
    low = (store or "").strip().lower().replace("-", "_").replace(" ", "_")
    if "amazon" in low:
        return "amazon_in"
    if "vijaysales" in low or "vijay_sales" in low:
        return "vijaysales"
    if "jiomart" in low or "jio_mart" in low:
        return "jiomart"
    if "flipkart" in low:
        return "flipkart"
    if "reliance" in low:
        return "reliance_digital"
    return low


def get_offer_adapter(store: str) -> StoreOfferAdapter:
    key = _normalize_store_key(store)
    if key == "amazon_in":
        return AmazonOfferAdapter()
    if key == "vijaysales":
        return VijaySalesOfferAdapter()
    if key == "jiomart":
        return JioMartOfferAdapter()
    if key == "flipkart":
        return FlipkartOfferAdapter()
    if key == "reliance_digital":
        return RelianceDigitalOfferAdapter()
    return GenericStoreOfferAdapter(key)


async def fetch_offers_for_store(
    store: str,
    url: str,
    *,
    raw_offer_texts: list[str] | None = None,
    allow_live_fetch: bool = True,
    fetcher: HtmlFetcher | None = None,
    use_cache: bool = True,
) -> StoreOffersFetchResult:
    """Fetch & cache merchant offers for a single store. Never caches `OFFERS_BLOCKED`."""
    key = _normalize_store_key(store)
    cache_key = (key, url or "")
    # Bypass cache when caller supplies explicit raw offer strings or injected test fetcher
    if use_cache and not raw_offer_texts and fetcher is None:
        cached = _offer_cache.get(cache_key)
        if cached and cached[0] > time.monotonic():
            return cached[1].model_copy(update={"from_cache": True})

    adapter = get_offer_adapter(key)
    res = await adapter.fetch_offers(
        url,
        raw_offer_texts=raw_offer_texts,
        allow_live_fetch=allow_live_fetch,
        fetcher=fetcher,
    )
    if use_cache and fetcher is None and not raw_offer_texts and res.status != "OFFERS_BLOCKED":
        _offer_cache[cache_key] = (time.monotonic() + _CACHE_TTL_PDP_SECONDS, res)
    return res
