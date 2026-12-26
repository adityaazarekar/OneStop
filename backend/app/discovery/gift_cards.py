"""Today's discount on a store's own gift card, read from sites that sell them.

Only sites whose robots.txt allows their public card pages and whose terms do not forbid automated reading are here.
Woohoo, Hubble, Maximize, Zingoy, CashKaro, GoPaisa and Unyfy forbid it (checked 2026-12-23), so they are left out.
A store's own rules (in store only, cards per bill, monthly limit) apply to its card wherever it was bought."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone
from decimal import Decimal

from selectolax.lexbor import LexborHTMLParser

from app.fetch.robots import ensure_allowed
from app.pricing.ways_to_pay import GiftCardRate
from app.services.rate_guard import note_refusal

logger = logging.getLogger(__name__)

RATE_TTL_S = 30 * 60
SITEMAP_TTL_S = 24 * 60 * 60
RETRY_S = 5 * 60
GYFTR = "https://www.gyftr.com"
MERIBACHAT = "https://meribachat.in"
BUYHATKE = "https://buyhatke.com/gift-cards"
BUYHATKE_CARD = "https://ext1.buyhatke.com/giftVoucher/vouchers/voucherChoices?siteId={}&voucherType=0&platform=3"  # what its card page loads

# One name per store, however the store or the card site spells it
_ALIASES = {"amazonin": "amazon", "amazonindia": "amazon", "reliancejiomart": "jiomart", "swiggyinstamart": "instamart",
            "bigbasketnow": "bigbasket", "zeptonow": "zepto", "tatacliqcom": "tatacliq"}
_CARD_WORDS = r"(?:instant|shopping|money|e?gift(?:card|voucher)?s?|e?vouchers?|cards?|gv)+$"

_cache: dict[str, tuple[float, str]] = {}
_locks: dict[str, asyncio.Lock] = {}


def store_key(name: str) -> str:
    name = re.sub(r"(?:[._](?:com|co[._]in|in|net|store|shop)|\s+india)$", "", name.strip().lower())  # "FirstCry India", "nykaafashion_com"
    key = re.sub(r"[^a-z0-9]", "", name)
    key = re.sub(_CARD_WORDS, "", key) or key
    return _ALIASES.get(key, key)


async def _download(url: str) -> str:
    from curl_cffi.requests import AsyncSession

    await ensure_allowed(url)
    async with AsyncSession() as s:
        r = await s.get(url, timeout=8, headers={"User-Agent": "OneStopPriceBot/1.0"})
    if r.status_code in (403, 429, 503):
        await note_refusal(url, r.status_code, r.headers.get("retry-after"))
    return r.text if r.status_code == 200 else ""


async def _page(url: str, ttl: int = RATE_TTL_S) -> str:
    async with _locks.setdefault(url, asyncio.Lock()):
        hit = _cache.get(url)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        try:
            body = await _download(url)
        except Exception as exc:
            logger.info("gift card page %s not read: %s", url, exc)
            body = ""
        _cache[url] = (time.monotonic() + (ttl if body else RETRY_S), body)
        return body


async def _slugs(site: str, prefix: str, key: str) -> list[str]:
    body = await _page(f"{site}/sitemap.xml", SITEMAP_TTL_S)
    found = re.findall(rf"<loc>\s*{re.escape(site + prefix)}/([\w-]+)\s*</loc>", body)
    return [s for s in dict.fromkeys(found) if store_key(s) == key][:3]


def _text(html: str) -> str:
    tree = LexborHTMLParser(html)
    return " ".join(tree.body.text(separator=" ", strip=True).split()) if tree.body else ""


def read_gyftr(html: str, url: str, store: str) -> GiftCardRate | None:
    data = LexborHTMLParser(html).css_first("#__NEXT_DATA__")
    if data is None:
        return None
    state = json.loads(data.text())["props"]["pageProps"]["reduxState"]
    card, pay = state["brandInfo"]["brandDetailStore"], state["globalInfo"]["selectPgStore"]
    # The amounts on sale, each printed with its own discount: a rate with nothing to buy is not an offer
    on_sale = re.findall(r"₹ ?(\d+) DISCOUNT \( ?([\d.]+) ?%", _text(re.sub(r"<script.*?</script>", "", html, flags=re.S)))
    rates = {int(v): Decimal(r) for v, r in on_sale if Decimal(r) > 0}
    rate = min(rates.values(), default=Decimal(0))
    if rate <= 0 or rate > 50:
        return None
    rules = _text(f"<body>{card.get('important_instruction') or ''}</body>")
    count = re.search(r"max(?:imum)?(?: of)? (\d+) (?:e-)?(?:gift )?(?:vouchers?|cards?|gv\S*) can be used in one", rules, re.I)
    only_one = re.search(r"multiple vouchers cannot be used in one|only 1 gift card per order", rules, re.I)
    monthly = re.search(r"load up to (?:₹|rs\.?)? ?([\d,]+) in gift cards[^.]*per month", rules, re.I)
    return GiftCardRate(
        store=store, site="GyFTR", percent_off=rate, denominations=list(rates), rates=rates,
        max_cards=int(count.group(1)) if count else 1 if only_one else None,
        # A monthly loading limit means the cards go into a balance, so they add up there
        can_combine=True if count or monthly or re.search(r"multiple (?:e-)?gift (?:vouchers?|cards?) can be used in one", rules, re.I) else None,
        max_value=Decimal(monthly.group(1).replace(",", "")) if monthly else None,
        in_store=card.get("redemption_type") == "OFF", pay_by=str(pay.get("pg_name") or ""), terms=rules[:500], url=url)


def read_meribachat(html: str, url: str, store: str) -> GiftCardRate | None:
    raw = html.replace('\\"', '"')

    def field(name: str) -> str:
        m = re.search(rf'"{name}":([^,}}]+)', raw)
        return m.group(1) if m else ""

    try:
        rate = Decimal(field("discountUPI"))
    except ArithmeticError:
        return None
    if not 0 < rate <= 50 or field("disabled") != "false":
        return None
    low, high = field("minDenomination"), field("maxDenomination")
    if not (low.isdigit() and high.isdigit() and 0 < int(low) <= int(high)):
        return None  # without its limits we would promise an amount nobody can buy
    text = _text(re.sub(r"<script.*?</script>", "", html, flags=re.S))
    fixed = [] if field("dynamicDenomination") == "true" else [
        int(v.replace(",", "")) for v in re.findall(r"₹([\d,]+)", (re.search(r"Select denomination(.*?)Quantity", text) or [""])[0])]
    if not fixed and field("dynamicDenomination") != "true":
        return None
    single = "One card per transaction" in text
    return GiftCardRate(store=store, site="MeriBachat", percent_off=rate, in_store=field("online") == "false", pay_by="UPI", url=url,
                        denominations=[v for v in fixed if int(low) <= v <= int(high)],
                        min_card=None if fixed else int(low), max_card=None if fixed else int(high),
                        max_cards=1 if single else None, can_combine=True if "Use multiple cards together" in text else None)


def find_buyhatke(html: str, store: str) -> tuple[str, str] | None:
    """(BuyHatke's number for the store's card, its page). Cards that pay cashback later are left out."""
    key = store_key(store)
    links = {" ".join(a.text(separator=" ", strip=True).split()): a.attributes["href"] for a in LexborHTMLParser(html).css('a[href^="/gift-cards/"]')}
    for number, name, rest in re.findall(r'\{pos:"(-?\d+)",name:"([^"]+)",([^{}]*)\}', html):
        if store_key(name.replace("(In Store)", "")) != key or "isActive:true" not in rest or "isCashback:0" not in rest:
            continue
        href = next((h for text, h in links.items() if text.startswith(f"{name} Gift Card")), None)
        if href:
            return number, f"https://buyhatke.com{href}"
    return None


def read_buyhatke(body: str, url: str, store: str) -> GiftCardRate | None:
    """The card's own limits, and the discount for each value: the bigger card often saves less."""
    card = next((c for c in json.loads(body)["data"]["voucherChoices"] if c.get("status") == "ACTIVE" and not c.get("isCashback")), None)
    if card is None:
        return None
    limits = card["amountRestrictions"]
    rates = {int(v): Decimal(str(r)) for v, r in (card.get("denominationDisMap") or {}).items()
             if 0 < float(r) <= 50 and int(limits["minAmount"]) <= int(v) <= int(limits["maxAmount"])}  # some cards send numbers as text
    if not rates:
        return None
    terms = " ".join(card.get("termsAndConditions") or [])
    several = re.search(r"up ?to (\d+) [^.]{0,30}cards? can be clubbed", terms, re.I)
    counts = [int(n) for n in (card.get("maxVouchersPerUserTransaction"), several and several.group(1)) if n]
    return GiftCardRate(store=store, site="BuyHatke", percent_off=min(rates.values()), rates=rates, denominations=list(rates),
                        max_cards=min(counts) if several else None, max_purchase=min(counts, default=None),
                        can_combine=True if several else None, in_store=not card.get("availableOnline"), terms=terms[:500], url=url)


async def _site_rates(site: str, prefix: str, reader, store: str) -> list[GiftCardRate]:
    urls = [f"{site}{prefix}/{s}" for s in await _slugs(site, prefix, store_key(store))]
    out = []
    for url, html in zip(urls, await asyncio.gather(*(_page(u) for u in urls))):
        try:
            if html and (rate := reader(html, url, store)):
                out.append(rate)
        except (KeyError, TypeError, ValueError) as exc:  # the site changed its page: no rate beats a wrong one
            logger.warning("gift card page %s has a new layout: %r", url, exc)
    return sorted(out, key=lambda r: -r.percent_off)[:1]


async def live_gift_cards(store: str) -> list[GiftCardRate]:
    """One rate per site for this store's gift card. Empty when no site sells it or none could be read."""
    async def buyhatke() -> list[GiftCardRate]:
        found = find_buyhatke(await _page(BUYHATKE), store)
        if not found:
            return []
        body = await _page(BUYHATKE_CARD.format(found[0]))
        try:
            rate = read_buyhatke(body, found[1], store) if body else None
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning("BuyHatke card data has a new layout: %r", exc)
            rate = None
        return [rate] if rate else []  # without its limits it would be a guess

    try:
        found = await asyncio.wait_for(asyncio.gather(
            _site_rates(GYFTR, "", read_gyftr, store), _site_rates(MERIBACHAT, "/brand", read_meribachat, store), buyhatke(),
        ), timeout=9)
    except Exception as exc:
        logger.info("gift card rates for %s not read: %s", store, exc)
        return []
    rates = [r for site in found for r in site]
    rules = next((r for r in rates if r.site == "GyFTR"), None)  # the only site that prints the store's rules
    if rules:
        rates = [r.model_copy(update={"in_store": r.in_store or rules.in_store, "max_cards": r.max_cards or rules.max_cards, "max_value": rules.max_value,
                                      "can_combine": r.can_combine or rules.can_combine, "terms": r.terms or rules.terms}) for r in rates]
    now = datetime.now(timezone.utc)
    return [r.model_copy(update={"checked_at": now}) for r in rates]
