"""Google's results through the Serper API: the one place that spends its credits.

Every answer is kept in `serp_cache`, so the same question is never paid for twice while it is fresh, and a daily
cap stops a runaway loop. Failures are not retried. No store is contacted here."""
from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote_plus, urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import settings
from app.services.universal_scraper import parse_price_decimal

logger = logging.getLogger(__name__)
PROVIDER = "serper"


async def _read(key: str) -> dict[str, Any] | None:
    from app.db.session import async_session_factory
    from app.models.matching import SerpCache

    async with async_session_factory() as s:
        row = (await s.execute(select(SerpCache).where(SerpCache.query_hash == key))).scalar_one_or_none()
        return row.response_json if row and row.expires_at > datetime.now(timezone.utc) else None


async def _write(key: str, query: str, answer: dict[str, Any], credits: int, ttl: timedelta) -> None:
    from app.db.session import async_session_factory
    from app.fetch.stores import DbUsageStore
    from app.models.matching import SerpCache

    now = datetime.now(timezone.utc)
    values = {"response_json": answer, "credits_used": credits, "created_at": now, "expires_at": now + ttl}
    async with async_session_factory() as s:
        await s.execute(pg_insert(SerpCache).values(query_hash=key, query_text=query[:500], **values)
                        .on_conflict_do_update(index_elements=["query_hash"], set_=values))
        await DbUsageStore(s).add(PROVIDER, credits)  # commits


async def _over_cap() -> bool:
    from app.db.session import async_session_factory
    from app.fetch.stores import DbUsageStore

    async with async_session_factory() as s:
        return (await DbUsageStore(s).today(PROVIDER))[1] >= settings.serper_daily_cap


async def ask_google(kind: str, query: str, *, ttl: timedelta = timedelta(hours=6), num: int = 10) -> dict[str, Any]:
    """`kind`: "search" (1 credit), "shopping" (2 credits) or "images" (1 credit, 2 for more than 10). {} when Google cannot be asked."""
    if not settings.serper_api_key or not query.strip():
        return {}
    key = hashlib.sha256(f"{kind}|{num}|{' '.join(query.lower().split())}".encode()).hexdigest()
    try:
        if (kept := await _read(key)) is not None:
            return kept
        if await _over_cap():
            logger.warning("Serper daily cap of %s credits reached", settings.serper_daily_cap)
            return {}
    except Exception as exc:  # the database is only the cache here
        logger.warning("Serper cache unavailable: %s", exc)
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(f"https://google.serper.dev/{kind}", json={"q": query, "gl": "in", "hl": "en", "num": num},
                                     headers={"X-API-KEY": settings.serper_api_key, "Content-Type": "application/json"})
        if resp.status_code != 200:
            logger.warning("Serper %s returned %s: %s", kind, resp.status_code, resp.text[:200])
            return {}
        answer = resp.json()
    except Exception as exc:
        logger.warning("Serper %s failed: %s", kind, exc)
        return {}
    try:
        await _write(key, f"{kind}: {query}", answer, int(answer.get("credits") or 1), ttl)
    except Exception as exc:
        logger.warning("Serper answer not kept: %s", exc)
    return answer


async def page_photos(query: str) -> list[dict[str, str]]:
    """The photo Google Images holds of each shop page, also of shops whose pages our reader stays out of."""
    return [{"url": x["link"], "title": x.get("title") or "", "image": x["thumbnailUrl"]}
            for x in (await ask_google("images", query, num=40)).get("images") or [] if x.get("link") and x.get("thumbnailUrl")]


# ── Merchants in Google Shopping ──

# Sell from abroad at import prices, or list other shops' deals
_NOT_SHOPS = re.compile(r"desertcart|ubuy|desidime|tradeindia|indiamart|aajjo|exportersindia|buyhatke|smartprix|pricehistory|flipshope|pricebefore|gadgets\s?now", re.I)
_SITE_NAME = re.compile(r"\.([a-z]{2,})$", re.I)


# Sites that track or compare other shops' prices say so in their titles, or name the other shop in the address (/myntra--nike-tee)
_KEEPS_HISTORY = re.compile(r"price (?:history|tracker|tracking|drop alert|graph)|first tracked", re.I)
_COMPARES = re.compile(r"price comparison|compare prices?|(?:lowest|best) price (?:ever|across|from \d+ (?:stores|shops))", re.I)
_OTHER_SHOP_IN_PATH = re.compile(r"/(?:amazon|flipkart|myntra|ajio|nykaa|croma|meesho|jiomart|tatacliq|snapdeal)--", re.I)


def compares_prices(url: str, title: str, snippet: str = "") -> bool:
    """A comparison or price-history site, not a shop."""
    return bool(_KEEPS_HISTORY.search(f"{title} {snippet[:160]}") or _COMPARES.search(title) or _OTHER_SHOP_IN_PATH.search(urlparse(url).path))


def compact(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


STORE_LABELS = {
    "amazon.in": "Amazon India", "flipkart.com": "Flipkart", "croma.com": "Croma",
    "reliancedigital.in": "Reliance Digital", "vijaysales.com": "Vijay Sales", "tatacliq.com": "Tata CLiQ",
    "tataneu.com": "Tata Neu", "jiomart.com": "JioMart", "myntra.com": "Myntra", "indiamart.com": "IndiaMART",
    "meesho.com": "Meesho", "snapdeal.com": "Snapdeal", "ajio.com": "Ajio", "nykaa.com": "Nykaa", "nykaafashion.com": "Nykaa Fashion",
    "oneplus.in": "OnePlus India", "poorvika.com": "Poorvika", "sangeetha.com": "Sangeetha Mobiles",
    "sangeethamobiles.com": "Sangeetha Mobiles", "digihaat.in": "Digihaat",
    "paiinternational.in": "Pai International", "swiftronicsinc.com": "Swiftronics",
    "bigbasket.com": "BigBasket", "firstcry.com": "FirstCry",
}


def merchant_name(source: str) -> str:
    """"Milkbasket Grocery App" -> "Milkbasket"; "Lanleima - The Electronics hub" -> "Lanleima"."""
    name = re.split(r"\s+[-|–]\s+|,", " ".join(source.split()))[0]
    name = re.sub(r"\s+(?:grocery|electronics?|online)?\s*(?:app|store app)$|\s+grocery$", "", name, flags=re.I).strip() or source
    # One shop, one name, or its background check gives two scores: "AJIO.com" and "ajio.com" are Ajio
    return next((label for site, label in STORE_LABELS.items() if name.lower() in (site, f"{label} India".lower(), label.lower())), name)


def sells_in_india(source: str) -> bool:
    ending = _SITE_NAME.search(source.strip())
    return not _NOT_SHOPS.search(source) and (ending is None or ending.group(1).lower() in ("in", "com", "co", "store", "shop", "app", "online"))


def same_shop(name: str, other: str) -> bool:
    """A merchant's name and a domain or another spelling: "KPN Fresh" is kpnfresh.com, "AJIO.com" is ajio.com."""
    def core(t: str) -> str:
        host = (urlparse(t).hostname or t) if "://" in t else t
        return compact(re.sub(r"^www\.|\.(?:com|in|co\.in|net|org|store|shop|online|app)$", "", host.strip().lower()))
    a, b = core(name), core(other)
    return bool(a) and bool(b) and (a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a))))


def read_shopping(answer: dict[str, Any]) -> list[dict[str, Any]]:
    """One line per merchant and title, cheapest first. Google gives its own panel as the link, never the shop's page."""
    best: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in answer.get("shopping") or []:
        source, title, price = str(item.get("source") or ""), str(item.get("title") or ""), parse_price_decimal(item.get("price"))
        if not source or not title or not price or not sells_in_india(source):
            continue
        name = merchant_name(source)
        link = item.get("link") or f"https://www.google.com/search?udm=28&gl=in&q={quote_plus(f'{title} {name}')}"
        lead = {"merchant": name, "title": title, "price": float(price), "url": link, "delivery": item.get("delivery"),
                "image": item.get("imageUrl"), "rating": item.get("rating"), "rating_count": item.get("ratingCount")}
        key = (compact(name), compact(title), lead["image"] or "")  # one shop often lists every colour under one title
        if key not in best or lead["price"] < best[key]["price"]:
            best[key] = lead
    return sorted(best.values(), key=lambda x: x["price"])
