"""Background check of a shop, or of a seller on a marketplace, from public facts only.

What counts:
- ratings on independent review sites, read from Google's results. Those sites attract angry buyers, so a rating is
  compared with what large Indian stores get on the same site and never read as an absolute;
- what buyers wrote in forums and complaint sites, each with a quote that is checked against the source text;
- how long the website or company is registered (RDAP, company registers) and how much it is visited (Tranco);
- whether the shop publishes who it is: address, phone, a GST number that passes its checksum, a return policy.

- for a seller on a marketplace, first of all what the marketplace itself shows about that seller: the share of
  buyers who rated it positive in the last 12 months. It comes from thousands of real orders with this very seller.

What never counts: a shop's own testimonials, employee reviews, advertising, automatic "trust score" sites, and pages
written by a machine. With too little evidence there is no score: "little known" is an answer."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import re
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal
from urllib.parse import urljoin, urlparse

import httpx
from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from app.discovery.google import ask_google, compact
from app.fetch.guards import is_shopper_only
from app.seller.gstin import validate_gstin_offline

logger = logging.getLogger(__name__)
KEEP = timedelta(days=30)
REPORT_TTL_S = 14 * 24 * 3600

# Median rating of 11 large Indian stores on each site, measured 24 December 2026, and how far each site is believed.
# App stores ask happy customers for a rating at the right moment, so they weigh little.
# shortcut: fixed numbers; recompute from our own checks once a few hundred shops are stored.
REVIEW_SITES: dict[str, tuple[str, float, float]] = {
    "trustpilot.com": ("Trustpilot", 1.3, 1.0),
    "mouthshut.com": ("MouthShut", 1.7, 1.0),
    "pissedconsumer.com": ("PissedConsumer", 1.6, 0.5),
    "play.google.com": ("Google Play", 4.3, 0.3),
    "apps.apple.com": ("App Store", 4.3, 0.3),
}
# Places where buyers write in their own words. Review sites are not here: their ratings already count these posts.
FORUMS = {
    "reddit.com": "Reddit", "quora.com": "Quora", "consumercomplaints.in": "ConsumerComplaints", "facebook.com": "Facebook", "x.com": "X", "twitter.com": "X",
    "instagram.com": "Instagram", "linkedin.com": "LinkedIn", "team-bhp.com": "Team-BHP", "consumerforums.in": "ConsumerForums",
}
_MACHINE_WRITTEN = re.compile(r"facebook\.com/fb-answers|instagram\.com/popular", re.I)
_REGISTERED = re.compile(r"incorporated on\s+(\d{1,2}\s+\w{3,9},?\s+\d{4}|\w{3,9}\s+\d{1,2},?\s+\d{4})", re.I)
_GSTIN = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")

Verdict = Literal["strong", "fair", "mixed", "careful", "unknown"]


class Rating(BaseModel):
    site: str
    stars: float
    count: int
    typical: float      # what a large Indian store gets there
    url: str


class Feedback(BaseModel):
    """What the marketplace shows about one seller."""
    market: str
    percent: int | None = None    # buyers who rated it positive in the last 12 months
    stars: float | None = None
    count: int = 0
    since: int | None = None      # selling there since this year
    size: str = ""                # "more than seven thousand customers"
    url: str = ""


class Voice(BaseModel):
    kind: Literal["complaint", "praise"]
    topic: str = ""
    quote: str          # verbatim from the source
    site: str
    url: str
    when: str = ""


class VendorReport(BaseModel):
    name: str
    domain: str = ""
    kind: Literal["store", "seller"] = "store"
    verdict: Verdict = "unknown"
    score: int | None = None            # 0-100; None when the evidence is too thin
    headline: str = ""
    good: list[str] = Field(default_factory=list)
    bad: list[str] = Field(default_factory=list)
    ratings: list[Rating] = Field(default_factory=list)
    feedback: Feedback | None = None
    voices: list[Voice] = Field(default_factory=list)
    parts: dict[str, int] = Field(default_factory=dict)   # each part's own 0-100, so the score can be checked
    website: str = ""
    checked_at: str = ""


# ── Reading the evidence ──

def plain_name(name: str) -> str:
    """"DAWNTECH ELECTRONICS PRIVATE LIMITED" -> "DAWNTECH ELECTRONICS": how buyers write it."""
    return re.sub(r"\b(?:private|pvt|limited|ltd|llp|official store|online store)\b\.?", "", name, flags=re.I).strip(" .,-") or name


def _site(url: str, table: dict[str, Any]) -> str | None:
    host = (urlparse(url).hostname or "").lower()
    return next((s for s in table if host == s or host.endswith("." + s)), None)


def _platform(item: dict[str, Any]) -> str | None:
    """Which review site a result is from. Google sometimes hides the address behind its own redirect."""
    url = item.get("link") or ""
    if found := _site(url, REVIEW_SITES):
        return found
    if "google.com/goto" in url:
        text = f"{item.get('title')} {item.get('snippet')}"
        if re.search(r"Read Customer Service Reviews of", text, re.I):
            return "trustpilot.com"
        if re.search(r"\bon MouthShut\b", text, re.I):
            return "mouthshut.com"
    return None


def _is_about(item: dict[str, Any], name: str, domain: str, *, strict: bool) -> bool:
    """`strict`: the page itself is about this shop, not only mentions it."""
    url = item.get("link") or ""
    text = f"{item.get('title') or ''} {urlparse(url).path} {urlparse(url).hostname if 'pissedconsumer' in url else ''}"
    if not strict:
        text += f" {item.get('snippet') or ''}"
    if strict and "trustpilot" in (_platform(item) or "") and domain:  # their page address is the shop's own domain
        named = re.search(r"reviews of (?:www\.)?([a-z0-9.-]+\.[a-z]{2,})", item.get("title") or "", re.I) or re.search(r"/review/(?:www\.)?([a-z0-9.-]+)", url, re.I)
        if named:
            return compact(named.group(1)) == compact(domain) or compact(name) in compact(named.group(1).split(".")[0])
    return any(len(k) >= 4 and k in compact(text) for k in {compact(name), compact(domain.split(".")[0])})


def read_ratings(items: list[dict[str, Any]], name: str, domain: str) -> list[Rating]:
    best: dict[str, Rating] = {}
    for item in items:
        site = _platform(item)
        if not site or not _is_about(item, name, domain, strict=True):
            continue
        stars, count = item.get("rating"), item.get("ratingCount")
        text = item.get("snippet") or ""
        if not stars and (m := re.search(r"([\d,]+) reviews and an average rating of (\d(?:\.\d+)?)", text)):
            count, stars = m.group(1), m.group(2)
        if not stars and (m := re.search(r"(\d(?:\.\d+)?) out of 5 based on ([\d,]+) reviews", text)):
            stars, count = m.group(1), m.group(2)
        try:
            stars, count = float(stars or 0), int(str(count or 0).replace(",", ""))
        except ValueError:
            continue
        if not 1 <= stars <= 5 or count < 1:
            continue
        label, typical, _ = REVIEW_SITES[site]
        if site not in best or count > best[site].count:
            best[site] = Rating(site=label, stars=round(stars, 1), count=count, typical=typical, url=item.get("link") or "")
    return sorted(best.values(), key=lambda r: -r.count)


MARKETS = {"amazon_in": ("Amazon", "amazon.in"), "flipkart": ("Flipkart", "flipkart.com"), "myntra": ("Myntra", "myntra.com"), "jiomart": ("JioMart", "jiomart.com")}
_POSITIVE = re.compile(r"(\d{1,3})% positive in the last 12 months\s*\(([\d,]+) ratings?\)", re.I)
_SELLING_SINCE = re.compile(r"selling on the Amazon\.in marketplace since (\d{4})", re.I)
_TRUSTED_BY = re.compile(r"trusted by (more than [a-z -]+?) Amazon\.in customers", re.I)


def read_feedback(items: list[dict[str, Any]], name: str, market: str) -> Feedback | None:
    """A seller's own numbers, from Google's copy of its marketplace page. The page must carry the seller's exact name."""
    out = Feedback(market=MARKETS.get(market, (market.replace("_", " ").title(), ""))[0])
    for item in items:
        url, title = item.get("link") or "", item.get("title") or ""
        text = f"{title} {item.get('snippet') or ''}"
        if compact(plain_name(name)) not in compact(title):
            continue  # "a scam seller uses Clicktech's name, with only 67 ratings" is about someone else
        if _site(url, {"amazon.in": 1}) and (m := _POSITIVE.search(text)):
            count = int(m.group(2).replace(",", ""))
            if count > out.count:
                out.percent, out.count, out.url = int(m.group(1)), count, url
        if _site(url, {"sellerratings.com": 1}):
            if m := _SELLING_SINCE.search(text):
                out.since = int(m.group(1))
            if m := _TRUSTED_BY.search(text):
                out.size = f"{m.group(1)} customers"
            elif m := re.search(r"\bTop ([\d,]+) Amazon\.in seller", text, re.I):
                out.size = f"among the top {m.group(1)} sellers"
            if m := re.search(r"\b([1-5]\.\d) out of 5\b", text):
                out.stars, out.count = float(m.group(1)), out.count or -1  # -1: the number of buyers is not given
            out.url = out.url or url
    return out if out.percent is not None or out.since or out.stars or out.size else None


async def read_voices(items: list[dict[str, Any]], name: str, domain: str, *, about: str = "shop") -> list[Voice]:
    from app.services.llm_parser import get_llm_parser

    seen, posts = set(), []
    for item in items:
        url = item.get("link") or ""
        site = _site(url, FORUMS)
        title = re.sub(r"\s*(?::\s*r/\w+.*|\.\.\.)$", "", item.get("title") or "")
        text = " ".join(f"{item.get('title') or ''}. {item.get('snippet') or ''}".split())
        page = urlparse(url).path
        if site and page not in seen and not _MACHINE_WRITTEN.search(url) and (about == "product" and site in ("reddit.com", "quora.com") or about != "product" and _is_about(item, name, domain, strict=False)):
            seen.add(page)
            posts.append((site, url, text, item.get("date") or "", title))
    posts = posts[:14]
    if not posts:
        return []
    found = await (await get_llm_parser()).vendor_voices(name, [p[2] for p in posts], about=about)
    voices, told = [], []
    for i, (site, url, text, when, title) in enumerate(posts, 1):
        v = (found.root if found else {}).get(str(i))
        # A quote that is not in the source word for word is not evidence
        if v and v.k in ("C", "P") and len(v.q) >= 8 and " ".join(v.q.lower().split()) in text.lower():
            if any(fuzz.token_sort_ratio(a, b) >= 85 for a, b in ((x, y) for other in told for x, y in zip((title.lower(), v.q.lower()), other))):
                continue  # one buyer posting the same story in several groups
            told.append((title.lower(), v.q.lower()))
            voices.append(Voice(kind="complaint" if v.k == "C" else "praise", topic=v.t[:30], quote=v.q[:160], site=FORUMS[site], url=url, when=when))
    return voices


async def _json(client: httpx.AsyncClient, url: str) -> dict[str, Any]:
    try:
        r = await client.get(url)
        return r.json() if r.status_code == 200 else {}
    except Exception as exc:
        logger.debug("%s: %s", url, exc)
        return {}


_tranco_turn = asyncio.Lock()
_tranco_last = 0.0


async def website_record(domain: str) -> tuple[date | None, int | None, bool]:
    """(registered since, popularity rank, rank known). Both sources are official, free and need no key."""
    global _tranco_last
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
        async def rank() -> dict[str, Any]:
            global _tranco_last
            async with _tranco_turn:  # they allow one question a second
                await asyncio.sleep(max(0.0, 1.05 - (time.monotonic() - _tranco_last)))
                _tranco_last = time.monotonic()
                return await _json(client, f"https://tranco-list.eu/api/ranks/domain/{domain}")
        record, ranks = await asyncio.gather(_json(client, f"https://rdap.org/domain/{domain}"), rank())
    since = next((e["eventDate"][:10] for e in record.get("events") or [] if e.get("eventAction") == "registration"), None)
    listed = ranks.get("ranks")
    return (date.fromisoformat(since) if since else None), (listed[0]["rank"] if listed else None), listed is not None


async def read_own_site(domain: str) -> dict[str, Any] | None:
    """Who the shop says it is. At most two pages, through the same careful fetcher as prices; None when not readable."""
    from selectolax.lexbor import LexborHTMLParser

    from app.fetch.orchestrator import get_orchestrator

    async def page(url: str) -> str:
        try:
            return (await get_orchestrator().fetch(url, use_browser=False)).body or ""
        except Exception:  # robots.txt says no, or the shop is not reachable
            return ""

    if is_shopper_only(f"https://{domain}/"):
        return None
    home = await page(f"https://{domain}/")
    if len(home) < 2000:
        return None
    links = [(a.attributes.get("href") or "", a.text(strip=True)) for a in LexborHTMLParser(home).css("a[href]")]
    returns = any(re.search(r"return|refund|cancellation", f"{h} {t}", re.I) for h, t in links)
    contact = next((h for h, t in links if re.search(r"contact|about-?\s?us|grievance", f"{h} {t}", re.I) and not h.startswith(("mailto:", "tel:", "#"))), None)
    text = home
    if contact and (urlparse(urljoin(f"https://{domain}/", contact)).hostname or "").endswith(domain):
        text += await page(urljoin(f"https://{domain}/", contact))
    words = re.sub(r"<(script|style)\b.*?</\1>", " ", text, flags=re.S | re.I)
    plain = re.sub(r"<[^>]+>", " ", words)
    return {
        "gst": next((g for g in _GSTIN.findall(plain) if validate_gstin_offline(g)), None),
        "phone": bool(re.search(r"(?:\+91[\s-]?|\b0|\b)[6-9]\d{4}[\s-]?\d{5}\b|\b1800[\s-]?\d{3}[\s-]?\d{3,4}\b", plain)),
        "email": bool(re.search(r"[\w.+-]+@[\w-]+\.[a-z.]{2,}", words, re.I)),
        "address": bool(re.search(r"\b[1-8]\d{2}\s?\d{3}\b", plain) and re.search(r"\b(?:road|street|floor|nagar|sector|plot|building|marg|phase|estate|district)\b", plain, re.I)),
        "returns": returns,
    }


# ── Weighing it ──

def _reviews_part(ratings: list[Rating]) -> int | None:
    """50 is a normal large Indian store. Few reviews move it little."""
    total, weight = 50.0, 1.0
    sites = {label: w for label, _, w in REVIEW_SITES.values()}
    for r in ratings:
        level = 50 + (r.stars - r.typical) / (5 - r.typical) * 50 if r.stars >= r.typical else 50 * (r.stars - 1) / (r.typical - 1)
        w = sites[r.site] * math.log10(1 + r.count)
        total, weight = total + level * w, weight + w
    return round(total / weight) if ratings else None


def _record_part(since: date | None, rank: int | None, rank_known: bool, today: date) -> int | None:
    if since is None and not rank_known:
        return None
    years = (today - since).days / 365 if since else 0
    if not rank_known:
        return round(min(years, 10) * 10)
    visits = next((p for limit, p in ((10_000, 50), (100_000, 42), (500_000, 32), (1_000_000, 22), (5_000_000, 10)) if rank and rank <= limit), 0)
    return round(min(years, 10) * 5 + visits)


def _feedback_part(f: Feedback) -> int | None:
    """Good marketplace sellers keep 90% and more positive; under 80% many orders go wrong. Four of Amazon India's
    largest sellers had 54, 62, 77 and 91 on 24 December 2026."""
    if f.percent is not None and f.count >= 30:
        steps = ((50, 8), (60, 22), (70, 38), (80, 55), (90, 76), (95, 88), (100, 98))
        value = f.percent
    elif f.stars and f.count != 0:
        steps = ((2.5, 8), (3.0, 20), (3.5, 38), (4.0, 58), (4.5, 80), (5.0, 95))
        value = f.stars
    else:
        return None
    for (x0, y0), (x1, y1) in zip(steps, steps[1:]):
        if value <= x1:
            return round(y0 + (max(value, x0) - x0) / (x1 - x0) * (y1 - y0))
    return steps[-1][1]


def _buyers_part(voices: list[Voice]) -> int:
    """50 is a normal large Indian store: about one good word for every three complaints. Counts from the same day:
    Flipkart 2 to 7, Myntra 2 to 7, Reliance Digital 2 to 3, Tata CLiQ 0 to 5. People post when something went wrong."""
    share = (sum(v.kind == "praise" for v in voices) + 1) / (len(voices) + 4)
    return round(50 + (share - 0.25) / 0.75 * 50 if share >= 0.25 else share / 0.25 * 50)


def _count(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def weigh(report: VendorReport, *, since: date | None, rank: int | None, rank_known: bool, own: dict[str, Any] | None,
          brand_owned: bool = False, today: date | None = None) -> VendorReport:
    today = today or datetime.now(timezone.utc).date()
    good, bad, parts = [], [], {}
    complaints = [v for v in report.voices if v.kind == "complaint"]
    praise = [v for v in report.voices if v.kind == "praise"]
    company = report.kind == "seller"

    if (p := _reviews_part(report.ratings)) is not None:
        parts["reviews"] = p
        for r in report.ratings:
            line = f"{r.site}: {r.stars:g} of 5 from {_count(r.count, 'review')}. Large Indian stores usually get {r.typical:g} there"
            (good if r.stars >= r.typical + 0.3 else bad if r.stars <= r.typical - 0.3 else []).append(line)
    if (f := report.feedback) is not None:
        if (p := _feedback_part(f)) is not None:
            parts["orders"] = p
            line = f"{f.percent}% of {f.count:,} {f.market} buyers rated this seller positive in the last 12 months" if f.percent is not None else f"Rated {f.stars:g} of 5 by buyers on {f.market}"
            (good if p >= 60 else bad).append(line + (f", so {100 - f.percent} of every 100 did not" if f.percent is not None and f.percent < 85 else ""))
        if f.since:
            good.append(f"Selling on {f.market} since {f.since}" + (f", {f.size}" if f.size else ""))
        elif f.size:
            good.append(f"On {f.market}: {f.size}")
    if len(report.voices) >= 2:
        parts["buyers"] = _buyers_part(report.voices)
    if complaints:
        topics = list(dict.fromkeys(v.topic.lower() for v in complaints if v.topic and v.topic != "other"))[:3]
        bad.append(f"{_count(len(complaints), 'complaint')} found online" + (f", about {', '.join(topics)}" if topics else ""))
    if praise:
        good.append(f"Good words from {_count(len(praise), 'buyer')} online")
    if company:
        if since:
            parts["record"] = round(min((today - since).days / 365, 10) * 10)
            good.append(f"Registered company since {since.year}")
    elif (p := _record_part(since, rank, rank_known, today)) is not None:
        parts["record"] = p
        months = (today - since).days // 30 if since else None
        if months is not None and months < 12:
            bad.append(f"Website is only {_count(max(months, 1), 'month')} old")
        elif since:
            good.append(f"Website running since {since.year}")
        if rank and rank <= 100_000:
            good.append("Among the world's 100,000 most visited websites")
        elif rank_known and (rank is None or rank > 1_000_000):
            bad.append("Few people visit this website")
    if own is not None and any(own.values()):  # finding nothing may be our reader's fault, so it is never held against a shop
        parts["openness"] = 30 * bool(own["address"]) + 30 * bool(own["gst"]) + 20 * (own["phone"] or own["email"]) + 20 * own["returns"]
        if own["gst"]:
            good.append(f"Shows a valid GST number ({own['gst']})")
        if own["address"] and own["phone"]:
            good.append("Shows its address and phone number")
        if own["returns"]:
            good.append("Publishes a return policy")
    if brand_owned:
        good.insert(0, "Sold under the brand's own name")

    # A company's age says little about how it treats buyers, so for sellers their word counts most
    weights = {"reviews": 0.4, "record": 0.1 if company else 0.3, "buyers": (0.4 if company else 0.2) * min(1, len(report.voices) / 5), "openness": 0.15,
               "orders": 0.6}  # thousands of buyers with an order from this seller say more than a few posts
    # An app's rating is about the app: alone it says nothing about the shop
    enough = sum(r.count for r in report.ratings if r.site not in ("Google Play", "App Store")) >= 20 or "orders" in parts or len(report.voices) >= 3 or (not company and parts.get("record", 0) >= 80)
    score = round(sum(parts[k] * weights[k] for k in parts) / sum(weights[k] for k in parts)) if parts and enough else None
    young = not company and since is not None and (today - since).days < 180
    # Buyers' own words, not ours. Two separate reports are needed before they decide anything.
    cheated = sum(bool(re.search(r"\b(?:fraud|scam\w*|fake|duplicate|cheat\w*|never (?:received|delivered))\b", v.quote, re.I)) for v in complaints)
    if score is not None and score >= 70 and parts.get("reviews", 0) < 45:
        score = 69  # well known is not enough: its buyers must be at least as happy as elsewhere
    pattern = "orders" in parts or len(report.voices) >= (10 if company else 5) or sum(r.count for r in report.ratings) >= 50
    if score is not None and score < 40 and not pattern:
        score = 40  # a handful of posts cannot condemn anyone, least of all a seller with a million orders
    if young or (cheated >= 2 and pattern and len(complaints) >= 4 and not praise and (company or parts.get("record", 0) < 80)):
        score = min(score, 39) if score is not None else None
        verdict: Verdict = "careful"
    elif score is None:
        verdict = "fair" if brand_owned else "unknown"
    else:
        verdict = "strong" if score >= 70 else "fair" if score >= 55 else "mixed" if score >= 40 else "careful"
    headline = {
        "strong": "Well established", "fair": "Fine for most orders", "mixed": "Mixed record", "careful": "Be careful", "unknown": "Little known"}[verdict]
    if score is None and brand_owned and verdict == "fair":
        headline = "The brand's own name"
    return report.model_copy(update={"score": score, "verdict": verdict, "headline": headline, "good": good, "bad": bad, "parts": parts})


# ── The check ──

_running: dict[str, asyncio.Task] = {}


async def check_vendor(name: str, domain: str = "", *, kind: Literal["store", "seller"] = "store", brand: str = "",
                       market: str = "", stars: float | None = None) -> VendorReport:
    """Kept for two weeks. Several people asking at once share one check.
    `market`: the marketplace a seller sells on. `stars`: its rating as the open page shows it."""
    name, domain = " ".join(name.split())[:80], domain.lower().removeprefix("www.")
    key = "vendor:v9:" + hashlib.sha256(f"{kind}|{compact(name) if kind == 'seller' or not domain else domain}|{compact(brand) + market if kind == 'seller' else ''}".encode()).hexdigest()
    if (task := _running.get(key)) is None:
        task = _running[key] = asyncio.create_task(_check(key, name, domain, kind, brand, market, stars))
        task.add_done_callback(lambda _: _running.pop(key, None))
    return await asyncio.shield(task)


async def _redis():
    from app.services.shopping_discovery import _get_redis
    return await _get_redis()


async def _check(key: str, name: str, domain: str, kind: str, brand: str, market: str, stars: float | None) -> VendorReport:
    r = await _redis()
    try:
        if r is not None and (kept := await r.get(key)):
            return VendorReport.model_validate_json(kept)
    except Exception:
        r = None
    known_as = plain_name(name)
    # Neutral words: asking for "complaints" would find only those
    place, site = MARKETS.get(market, MARKETS["amazon_in"])
    questions = (
        f'"{name}" {site} seller "positive in the last" ratings',
        f'"{known_as}" {place.lower()} seller genuine experience reddit',
        f'"{known_as}" {place.lower()} order received product quality',
        f'"{name}" company incorporated on',
    ) if kind == "seller" else (
        f"{known_as} online shopping customer reviews trustpilot mouthshut", f'"{known_as}" online order experience genuine reddit')
    answers = await asyncio.gather(*(ask_google("search", q, ttl=KEEP) for q in questions))
    items = [i for a in answers for i in a.get("organic") or []]
    if kind == "seller" and place == "Amazon" and read_feedback(items, name, "amazon_in") is None:
        items += (await ask_google("search", f"{name} Amazon.in marketplace seller sellerratings", ttl=KEEP)).get("organic") or []
    if kind == "store":
        if not read_ratings(items, known_as, domain):  # a small shop needs its name searched exactly
            items += (await ask_google("search", f'"{known_as}" {domain} customer reviews', ttl=KEEP)).get("organic") or []
        if not domain:  # Google Shopping gives only a name; the shop's own site is usually among the results
            domain = next((h for i in items if (h := (urlparse(i.get("link") or "").hostname or "").removeprefix("www."))
                           and not _site(i["link"], {**FORUMS, **REVIEW_SITES}) and compact(known_as) in compact(h.rsplit(".", 1)[0])), "")

    async def nothing():
        return None

    voices, record = await asyncio.gather(
        read_voices(items, known_as, domain), website_record(domain) if kind == "store" and domain else nothing())
    since, rank, rank_known = record or (None, None, False)
    if kind == "seller":
        text = " ".join(i.get("snippet") or "" for i in items if _is_about(i, known_as, "", strict=True))
        since = next(filter(None, (_day(m) for m in _REGISTERED.findall(text))), None)
    # Large sites are known well enough; a small shop's own pages say who runs it
    own = await read_own_site(domain) if kind == "store" and domain and (rank is None or rank > 50_000) else None
    ours = compact(brand)
    feedback = read_feedback(items, name, market or "amazon_in") if kind == "seller" else None
    if stars and 1 <= stars <= 5 and (feedback is None or not (feedback.percent or feedback.stars)):
        feedback = (feedback or Feedback(market=place)).model_copy(update={"stars": stars, "count": -1})  # -1: the page gives no number of buyers
    report = weigh(
        VendorReport(name=name, domain=domain, kind=kind, ratings=read_ratings(items, known_as, domain) if kind == "store" else [], voices=voices, feedback=feedback,
                     website=f"https://{domain}" if domain else "", checked_at=datetime.now(timezone.utc).isoformat()),
        since=since, rank=rank, rank_known=rank_known, own=own, brand_owned=len(ours) >= 3 and (ours in compact(name) if kind == "seller" else ours in compact(domain) and bool(rank and rank <= 1_000_000)))
    try:
        if r is not None and items:  # a source that did not answer today is asked again tomorrow
            await r.set(key, report.model_dump_json(), ex=REPORT_TTL_S if rank_known or not domain else 24 * 3600)
    except Exception:
        pass
    return report


_NEXT_MODEL = re.compile(r"([a-z0-9]+)[\s-]*\b(ii|iii|iv|mark\s?\d|mk\s?\d|m\d|pro|max|ultra|plus|mini|fe|se|alt)\b")


def spoken_name(name: str) -> str:
    """The name people use in a conversation: no part number, size or "Unisex-Adult"."""
    from app.services.product_identity import extract_model_codes

    words = [w for w in re.sub(r"\([^)]*\)", " ", name).split() if not re.fullmatch(
        r"(?:unisex|adult|men'?s?|women'?s?|kids|boys|girls|unisex-adult|\d+(?:gb|tb|mm|cm|inch(?:es)?|w|g|kg|ml))", w, re.I)]
    kept = [w for w in words if not extract_model_codes(w)]
    # "BRAVIA 3" says enough without its part number; "Philips Mixer Grinder" does not
    return " ".join((kept if any(any(c.isdigit() for c in w) for w in kept) else [w.split("/")[0] for w in words])[:6])


class ProductOpinions(BaseModel):
    """What buyers say about a product, outside the shops that sell it."""
    rating: float | None = None   # Google Shopping's own average across shops
    rating_count: int = 0
    voices: list[Voice] = Field(default_factory=list)
    checked_at: str = ""


async def check_product(title: str, brand: str = "") -> ProductOpinions:
    """Forum posts about this very product. Shop reviews, adverts, videos and affiliate pages are left out."""
    from app.discovery.store_adapters import build_query_bundle
    from app.schemas.extraction import ClientPayload
    from app.services.llm_parser import get_llm_parser

    payload = ClientPayload(retailer="store", url="", title=title[:300], brand=brand or None)
    card = await (await get_llm_parser()).product_card(title[:300])
    qb = build_query_bundle(payload, card)
    name = spoken_name(min((n for n in (build_query_bundle(payload).core_model, card and card.search_name) if n), key=len))
    posts, listed = await asyncio.gather(
        ask_google("search", f'reddit "{name}" owners experience' if len(name.split()) <= 4 else f"reddit {name} owners experience", ttl=KEEP),
        ask_google("shopping", qb.identifiers[0] if qb.identifiers else qb.model_and_spec))  # the same question discovery asks, so it is free
    wanted = set(re.findall(r"[a-z0-9]+", name.lower())) - {compact(brand)}

    def names_it(text: str) -> bool:
        # "Bravia 3 II" and "X500 Pro" are other products than "Bravia 3" and "X500"
        for m in _NEXT_MODEL.finditer(text.lower()):
            if m.group(1) in wanted and not re.search(rf"\b{re.escape(m.group(2))}\b", title, re.I):
                return False
        return bool(wanted) and len(wanted & set(re.findall(r"[a-z0-9]+", text.lower()))) >= math.ceil(0.8 * len(wanted))

    items = [i for i in posts.get("organic") or [] if names_it(f"{i.get('title')} {i.get('snippet')}")]
    rated = [i for i in listed.get("shopping") or [] if i.get("rating") and names_it(str(i.get("title")))]
    top = max(rated, key=lambda i: int(i.get("ratingCount") or 0), default={})
    return ProductOpinions(rating=top.get("rating"), rating_count=int(top.get("ratingCount") or 0),
                           voices=await read_voices(items, name, "", about="product"), checked_at=datetime.now(timezone.utc).isoformat())


def _day(text: str) -> date | None:
    for form in ("%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y"):
        try:
            return datetime.strptime(" ".join(text.replace(",", " ").split()), form).date()
        except ValueError:
            continue
    return None
