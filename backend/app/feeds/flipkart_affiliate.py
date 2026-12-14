"""Step 8 Official Feed: Flipkart Affiliate API v1.0 Client (`backend/app/feeds/flipkart_affiliate.py`).

Endpoint: `GET https://affiliate-api.flipkart.net/affiliate/1.0/product.json?id={fsn}`
Headers: `Fk-Affiliate-Id`, `Fk-Affiliate-Token` (read strictly from `.env`, never logged).

Fields ACTUALLY returned by Flipkart Affiliate API v1.0 `productBaseInfoV1` (mapped):
  - `productId` (FSN)
  - `title`
  - `productBrand`
  - `flipkartSpecialPrice.{amount, currency}` / `flipkartSellingPrice.{amount, currency}`
  - `maximumRetailPrice.{amount, currency}`
  - `inStock` (boolean)
  - `productUrl`
  - `attributes.{color, size, storage}`
  - `offers` (list of raw promotional headline strings — NOT structured bank T&C rules)

Fields NOT returned by Flipkart Affiliate API v1.0 (NEVER assumed or fabricated):
  - Seller GSTIN (`None`)
  - Pincode-specific delivery days (`None`)
  - Review rating distribution / verified-purchase ratio (`None`)

Feature-flagged (`FLIPKART_AFFILIATE_ENABLED=false` default), daily-capped, per-FSN cached, zero retry loops.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from pydantic import BaseModel, Field

from app.config import settings
from app.fetch.stores import UsageStore
from app.pricing.context import PriceContext, PriceObservation, SourceFamily

PROVIDER = "flipkart_affiliate"
BASE_URL = "https://affiliate-api.flipkart.net/affiliate/1.0/product.json"
_FSN_RE = re.compile(r"\b([A-Z0-9]{16})\b")


def extract_flipkart_fsn(url_or_fsn: str) -> str | None:
    s = (url_or_fsn or "").strip()
    if _FSN_RE.fullmatch(s):
        return s
    parsed = urlparse(s)
    qs = parse_qs(parsed.query)
    pid = (qs.get("pid") or [None])[0]
    if pid and _FSN_RE.fullmatch(pid.strip()):
        return pid.strip()
    m = _FSN_RE.search(s)
    return m.group(1) if m else None


class FlipkartFeedProduct(BaseModel):
    fsn: str
    title: str
    brand: str | None
    price: Decimal
    mrp: Decimal | None
    currency: str
    in_stock: bool
    product_url: str
    attributes: dict[str, str] = Field(default_factory=dict)
    promo_headlines: list[str] = Field(default_factory=list)
    captured_at: datetime
    from_cache: bool = False


class FlipkartFeedResponse(BaseModel):
    status: str  # "ok" | "disabled" | "missing_credentials" | "daily_cap_reached" | "invalid_fsn" | "error"
    product: FlipkartFeedProduct | None = None
    observation: PriceObservation | None = None
    detail: str | None = None


class FlipkartAffiliateClient:
    def __init__(
        self,
        usage: UsageStore,
        client: httpx.AsyncClient | None = None,
        *,
        affiliate_id: str | None = None,
        affiliate_token: str | None = None,
        enabled: bool | None = None,
        daily_cap: int | None = None,
        cache_ttl_s: int = 1800,
    ) -> None:
        self._usage = usage
        self._client = client
        self._id = settings.flipkart_affiliate_id if affiliate_id is None else affiliate_id
        self._token = settings.flipkart_affiliate_token if affiliate_token is None else affiliate_token
        self._enabled = settings.flipkart_affiliate_enabled if enabled is None else enabled
        self._cap = settings.flipkart_affiliate_daily_cap if daily_cap is None else daily_cap
        self._ttl = timedelta(seconds=cache_ttl_s)
        self._cache: dict[str, FlipkartFeedProduct] = {}

    @staticmethod
    def _parse_money(block: Any) -> tuple[Decimal | None, str]:
        if not isinstance(block, dict) or block.get("amount") is None:
            return None, "INR"
        try:
            d = Decimal(str(block["amount"])).quantize(Decimal("0.01"))
            return (d if d > 0 else None), str(block.get("currency") or "INR")
        except (InvalidOperation, ValueError):
            return None, "INR"

    @staticmethod
    def _to_observation(prod: FlipkartFeedProduct, pincode: str | None = None) -> PriceObservation:
        return PriceObservation(
            value=prod.price,
            source_url=prod.product_url,
            captured_at=prod.captured_at,
            family=SourceFamily.OFFICIAL_FEED,
            method="flipkart_affiliate_v1",
            context=PriceContext(
                pincode=pincode,
                condition="new",
                selected_variant=dict(prod.attributes),
                currency=prod.currency,
            ),
            verified=True,
        )

    async def fetch_product(self, url_or_fsn: str, *, pincode: str | None = None) -> FlipkartFeedResponse:
        if not self._enabled:
            return FlipkartFeedResponse(status="disabled", detail="FLIPKART_AFFILIATE_ENABLED=false")
        if not self._id or not self._token:
            return FlipkartFeedResponse(status="missing_credentials", detail="Fk-Affiliate-Id/Token not set in .env")

        fsn = extract_flipkart_fsn(url_or_fsn)
        if not fsn:
            return FlipkartFeedResponse(status="invalid_fsn", detail="could not extract 16-char Flipkart FSN")

        now = datetime.now(timezone.utc)
        hit = self._cache.get(fsn)
        if hit is not None and now - hit.captured_at <= self._ttl:
            cached_prod = hit.model_copy(update={"from_cache": True})
            return FlipkartFeedResponse(
                status="ok",
                product=cached_prod,
                observation=self._to_observation(cached_prod, pincode=pincode),
            )

        calls_today, _ = await self._usage.today(PROVIDER)
        if calls_today >= self._cap:
            return FlipkartFeedResponse(status="daily_cap_reached", detail=f"cap={self._cap}")

        owns = self._client is None
        client = self._client or httpx.AsyncClient(timeout=15.0)
        try:
            resp = await client.get(
                BASE_URL,
                params={"id": fsn},
                headers={"Fk-Affiliate-Id": self._id, "Fk-Affiliate-Token": self._token, "Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            return FlipkartFeedResponse(status="error", detail=f"network:{type(exc).__name__}")
        finally:
            if owns:
                await client.aclose()

        if resp.status_code != 200:
            return FlipkartFeedResponse(status="error", detail=f"http_{resp.status_code}")
        try:
            payload = resp.json()
        except ValueError:
            return FlipkartFeedResponse(status="error", detail="bad_json")

        base = payload.get("productBaseInfoV1")
        if not isinstance(base, dict):
            return FlipkartFeedResponse(status="error", detail="missing_productBaseInfoV1")

        price, currency = self._parse_money(base.get("flipkartSpecialPrice"))
        if price is None:
            price, currency = self._parse_money(base.get("flipkartSellingPrice"))
        if price is None:
            return FlipkartFeedResponse(status="error", detail="no_valid_price_in_feed")
        mrp, _ = self._parse_money(base.get("maximumRetailPrice"))

        raw_attrs = base.get("attributes") if isinstance(base.get("attributes"), dict) else {}
        clean_attrs = {
            k: str(v).strip()
            for k, v in raw_attrs.items()
            if k in ("color", "size", "storage", "displaySize") and v is not None and str(v).strip()
        }
        raw_offers = payload.get("offers") if isinstance(payload.get("offers"), list) else (
            base.get("offers") if isinstance(base.get("offers"), list) else []
        )

        await self._usage.add(PROVIDER, 0)
        prod = FlipkartFeedProduct(
            fsn=str(base.get("productId") or fsn),
            title=str(base.get("title") or "").strip(),
            brand=str(base.get("productBrand") or "").strip() or None,
            price=price,
            mrp=mrp,
            currency=currency,
            in_stock=bool(base.get("inStock", False)),
            product_url=str(base.get("productUrl") or f"https://www.flipkart.com/p/itm?pid={fsn}"),
            attributes=clean_attrs,
            promo_headlines=[str(x) for x in raw_offers if x],
            captured_at=now,
        )
        self._cache[fsn] = prod
        return FlipkartFeedResponse(
            status="ok",
            product=prod,
            observation=self._to_observation(prod, pincode=pincode),
        )
