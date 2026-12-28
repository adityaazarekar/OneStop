"""What buyers of a product say on the pages of the shops that sell it.

Only pages that were opened anyway are read: the one in the shopper's browser (by the extension) and the store pages
the price check opens. Reviewer names are never kept.

A star average is easy to buy, so it is not taken at face value:
- the share of happy buyers is a lower bound (Wilson), so 5.0 from three people is worth less than 4.3 from thousands;
- the reviews themselves are read: what they praise, what they complain about, and whether text and stars agree;
- signs of arranged reviews lower a separate "believable" part: copies, bursts, unverified buyers, all-or-nothing stars.
Every point shown carries the buyer's own words, checked against the review."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator

from app.seller.risk import ReviewSample, compute_burst_ratio, compute_near_duplicate_ratio

logger = logging.getLogger(__name__)
KEEP_S = 30 * 24 * 3600
MIN_RATINGS = 20


class BuyerReview(BaseModel):
    stars: float | None = None
    title: str = ""
    text: str = ""
    date: str = ""
    verified: bool | None = None   # None: the page does not say
    variant: str = ""
    helpful: int = 0


class StoreReviews(BaseModel):
    store: str = ""
    url: str = ""
    stars: float | None = None
    count: int = 0
    shares: dict[str, int] | None = None      # "5" -> 58 (percent)
    topics: list[dict[str, Any]] = Field(default_factory=list)  # counted by the store itself: {name, count, mood}
    summary: str = ""                          # the store's own machine summary; shown as such, never scored
    reviews: list[BuyerReview] = Field(default_factory=list)

    @field_validator("count", mode="before")
    @classmethod
    def _whole(cls, v: Any) -> int:
        return int(float(v or 0))


class Point(BaseModel):
    topic: str
    count: int
    quote: str
    store: str = ""
    url: str = ""
    stars: float | None = None


class ProductStudy(BaseModel):
    score: int | None = None
    label: str = ""
    stars: float | None = None
    count: int = 0
    happy: int | None = None       # percent of buyers giving 4 or 5 stars, at least
    unhappy: int | None = None     # percent giving 1 star
    read: int = 0                  # reviews read word for word
    stores: list[StoreReviews] = Field(default_factory=list)
    good: list[Point] = Field(default_factory=list)
    excerpts: list[Point] = Field(default_factory=list)
    bad: list[Point] = Field(default_factory=list)
    seller_trouble: list[Point] = Field(default_factory=list)   # fake, used, wrong or damaged item, refunds
    doubts: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    topics: list[dict[str, Any]] = Field(default_factory=list)
    parts: dict[str, int] = Field(default_factory=dict)


# ── Reading a page ──

def _loose_json(text: str) -> Any:
    try:
        return json.JSONDecoder(strict=False).raw_decode(text.strip())[0]
    except ValueError:
        return None


def _number(v: Any) -> float | None:
    m = re.search(r"\d[\d,]*(?:\.\d+)?", str(v or ""))
    return float(m.group(0).replace(",", "")) if m else None


def _products(node: Any) -> list[dict[str, Any]]:
    if isinstance(node, list):
        return [p for n in node for p in _products(n)]
    if not isinstance(node, dict):
        return []
    here = [node] if "Product" in str(node.get("@type")) else []
    return here + _products(node.get("@graph")) + _products(node.get("mainEntity"))


def read_reviews(html: str, url: str) -> StoreReviews | None:
    """Ratings and reviews of the product a page is about, from its structured data and, on Amazon, its review list."""
    out = StoreReviews(url=url)
    for block in re.findall(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", html or "", re.S | re.I):
        for p in _products(_loose_json(block))[:1]:
            rating = p.get("aggregateRating") or {}
            if isinstance(rating, dict) and _number(rating.get("ratingValue")):
                out.stars, out.count = round(_number(rating["ratingValue"]), 1), int(_number(rating.get("ratingCount") or rating.get("reviewCount")) or 0)
            for r in p.get("review") if isinstance(p.get("review"), list) else [p.get("review")]:
                if isinstance(r, dict) and (body := " ".join(str(r.get("reviewBody") or r.get("description") or "").split())):
                    out.reviews.append(BuyerReview(
                        stars=_number((r.get("reviewRating") or {}).get("ratingValue")) if isinstance(r.get("reviewRating"), dict) else None,
                        title=str(r.get("name") or "")[:120] if r.get("author") else "",  # without an author, "name" is the person
                        text=body[:700], date=str(r.get("datePublished") or "")[:40]))
    if 'data-hook="review"' in (html or ""):
        _read_amazon(html, out)
    if out.stars is not None and not 1 <= out.stars <= 5:
        out.stars, out.count = None, 0
    return out if out.stars or out.reviews else None


def _read_amazon(html: str, out: StoreReviews) -> None:
    from selectolax.lexbor import LexborHTMLParser

    tree = LexborHTMLParser(html)

    def text(sel: str, root: Any = None) -> str:
        n = (root or tree).css_first(sel)
        return " ".join(n.text(separator=" ", strip=True).split()) if n else ""

    if m := re.search(r"([1-5](?:\.\d)?) out of 5", text("#acrPopover")):
        out.stars, out.count = float(m.group(1)), int(_number(text("#acrCustomerReviewText")) or out.count)
    seen = set()
    for el in tree.css('[data-hook="review"]'):
        if (key := el.attributes.get("id") or "") in seen:
            continue
        seen.add(key)
        stars = re.search(r"([1-5](?:\.\d)?) out of 5", text('[data-hook="review-star-rating"]', el))
        helped = text('[data-hook="helpful-vote-statement"]', el)
        body = text('[data-hook="reviewRichContentContainer"]', el) or text('[data-hook="review-body"]', el)
        if body or text('[data-hook="reviewTitle"]', el):
            out.reviews.append(BuyerReview(
                stars=float(stars.group(1)) if stars else None, title=text('[data-hook="reviewTitle"]', el)[:120], text=body[:700],
                date=re.sub(r"^Reviewed in ", "", text('[data-hook="review-date"]', el))[:60], verified=bool(text('[data-hook="avp-badge"]', el)),
                variant=text('[data-hook="format-strip"]', el)[:120], helpful=1 if helped.lower().startswith("one") else int(_number(helped) or 0)))


# ── Keeping it with the page's address ──

def _key(url: str) -> str:
    p = urlparse(url)
    return "pagerev:v1:" + hashlib.sha256(f"{(p.hostname or '').removeprefix('www.')}{p.path.rstrip('/')}".lower().encode()).hexdigest()


async def remember(url: str, found: StoreReviews | None) -> None:
    from app.services.shopping_discovery import _get_redis
    try:
        if found is not None and (r := await _get_redis()) is not None:
            old = await r.get(_key(url))
            if old and len(StoreReviews.model_validate_json(old).reviews) > len(found.reviews):
                return  # the shopper's own page showed more than the server gets
            await r.set(_key(url), found.model_copy(update={"url": url}).model_dump_json(), ex=KEEP_S)
    except Exception as exc:
        logger.debug("reviews not kept: %s", exc)


async def remember_page(url: str, html: str) -> None:
    try:
        await remember(url, read_reviews(html, url))
    except Exception as exc:  # reviews are an extra: a price must never be lost over them
        logger.debug("reviews not read on %s: %s", url, exc)


async def recall(url: str) -> StoreReviews | None:
    from app.services.shopping_discovery import _get_redis
    try:
        r = await _get_redis()
        kept = await r.get(_key(url)) if r is not None else None
        return StoreReviews.model_validate_json(kept) if kept else None
    except Exception:
        return None


# ── Weighing it ──

def happy_at_least(share: float, n: int) -> float:
    """Lower end of the 95% Wilson interval: what can safely be said about all buyers from n ratings."""
    if n <= 0:
        return 0.0
    z = 1.96
    return max(0.0, (share + z * z / (2 * n) - z * math.sqrt(share * (1 - share) / n + z * z / (4 * n * n))) / (1 + z * z / n))


def _scale(x: float, points: tuple[tuple[float, float], ...]) -> float:
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x <= x1:
            return y0 + (max(x, x0) - x0) / (x1 - x0) * (y1 - y0)
    return points[-1][1]


def _when(text: str) -> datetime | None:
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    try:
        if m:
            return datetime(int(m[1]), int(m[2]), int(m[3]), tzinfo=timezone.utc)
        m = re.search(r"(\d{1,2}) ([A-Za-z]{3,9}) (\d{4})", text)
        return datetime.strptime(f"{m[1]} {m[2][:3]} {m[3]}", "%d %b %Y").replace(tzinfo=timezone.utc) if m else None
    except ValueError:
        return None


_SELLER_TOPICS = ("fake", "used", "opened", "wrong item", "damaged", "refund", "return", "seller", "delivery", "packaging")


async def study(stores: list[StoreReviews], title: str, *, size: str = "") -> ProductStudy:
    from app.services.llm_parser import get_llm_parser

    out = ProductStudy(stores=[s.model_copy(update={"reviews": []}) for s in stores if s.stars])
    rated = [s for s in stores if s.stars and s.count]
    reviews = [(s, r) for s in stores for r in s.reviews]
    out.read = len(reviews)
    if rated:
        # One huge store should not drown the others completely, so weights grow with the root of the count
        weights = [math.sqrt(s.count) for s in rated]
        out.stars = round(sum(s.stars * w for s, w in zip(rated, weights)) / sum(weights), 1)
        out.count = sum(s.count for s in rated)
        shares = [((s.shares["5"] + s.shares["4"]) / 100 if s.shares else (s.stars - 1) / 4) for s in rated]
        share = sum(p * w for p, w in zip(shares, weights)) / sum(weights)
        # A few perfect ratings prove little: start from 30 ordinary ones (4.1 stars) and let real buyers outweigh them
        lowest = happy_at_least((share * out.count + 0.775 * 30) / (out.count + 30), out.count + 30)
        out.happy = round(lowest * 100)
        out.parts["ratings"] = round(_scale(lowest, ((0.4, 5), (0.5, 20), (0.6, 35), (0.7, 52), (0.8, 72), (0.9, 92), (1.0, 100))))
        with_shares = [s for s in rated if s.shares]
        if with_shares:
            out.unhappy = round(sum(s.shares["1"] * s.count for s in with_shares) / sum(s.count for s in with_shares))

    # Read the reviews: unhappy ones and the most helpful first
    chosen = sorted(reviews, key=lambda sr: (sr[1].stars is None, (sr[1].stars or 5) > 3, -sr[1].helpful))[:18]
    points = await (await get_llm_parser()).review_points(title, [f"{r.title}. {r.text}" for _, r in chosen]) if chosen else None
    groups: dict[tuple[str, str], list[tuple[StoreReviews, BuyerReview, str]]] = {}
    clash = happy_texts = judged = 0
    for i, (s, r) in enumerate(chosen, 1):
        moods = []
        for p in (points.root.get(str(i)) if points else None) or []:
            source = " ".join(f"{r.title}. {r.text}".lower().split())
            if p.m not in ("+", "-") or len(p.q) < 4 or " ".join(p.q.lower().split()) not in source:
                continue  # words the buyer did not write
            moods.append(p.m)
            topic = p.t.lower().strip()[:28] or "general"
            kind = "seller" if p.m == "-" and any(t in topic for t in _SELLER_TOPICS) else p.m
            groups.setdefault((kind, topic), []).append((s, r, p.q))
        if moods:
            judged += 1
            happy_texts += moods.count("+") > moods.count("-")
            clash += bool(r.stars and ((r.stars >= 4 and "+" not in moods) or (r.stars <= 2 and "-" not in moods)))

    def gather(kind: str) -> list[Point]:
        found = [Point(topic=t, count=len(v), quote=v[0][2][:160], store=v[0][0].store, url=v[0][0].url, stars=v[0][1].stars)
                 for (k, t), v in groups.items() if k == kind]
        return sorted(found, key=lambda p: -p.count)[:5]

    out.good, out.bad, out.seller_trouble = gather("+"), gather("-"), gather("seller")
    if not out.good and not out.bad:
        # Keep source text available even when the model cannot classify it.
        seen = set()
        for shop, review in sorted(reviews, key=lambda pair: -pair[1].helpful):
            excerpt = " ".join(review.text.split())
            if len(excerpt) < 20 or excerpt.casefold() in seen:
                continue
            seen.add(excerpt.casefold())
            out.excerpts.append(Point(topic="Buyer review", count=1, quote=excerpt[:240],
                                      store=shop.store, url=shop.url, stars=review.stars))
            if len(out.excerpts) == 4:
                break
    if judged >= 4:
        out.parts["texts"] = round(_scale(happy_texts / judged, ((0.2, 5), (0.5, 30), (0.7, 55), (0.85, 80), (1.0, 95))))

    believable, out.doubts = _believable(rated, [r for _, r in reviews], clash)
    if len(reviews) >= 5 or out.doubts:
        out.parts["believable"] = believable
    out.topics = max((s.topics for s in stores), key=len, default=[])
    if out.topics:
        out.notes += [f"{t['name']}: mixed opinions in {t['count']} reviews" for t in out.topics if t.get("mood") in ("mixed", "negative")][:3]
    if size:
        said = [m.group(1).strip() for _, r in reviews if (m := re.search(r"Size\s*:\s*([^,|]+)", r.variant))]
        other = [x for x in said if _plain(x) != _plain(size)]
        if len(said) >= 3 and len(other) > len(said) / 2:
            out.notes.append(f"{len(other)} of {len(said)} reviews we read are for another size, not {size}")
    apart = [s for s in rated if s.count >= 50]
    if len(apart) >= 2 and max(s.stars for s in apart) - min(s.stars for s in apart) >= 0.6:
        lo, hi = min(apart, key=lambda s: s.stars), max(apart, key=lambda s: s.stars)
        out.notes.append(f"Shops disagree: {hi.stars:g} on {hi.store}, {lo.stars:g} on {lo.store}")

    if out.count >= MIN_RATINGS:
        weight = {"ratings": 0.6, "texts": 0.2 * min(1, judged / 10), "believable": 0.2}
        out.score = round(sum(out.parts[k] * weight[k] for k in out.parts) / sum(weight[k] for k in out.parts))
        out.label = "Buyers like it" if out.score >= 75 else "Mostly liked" if out.score >= 60 else "Mixed reviews" if out.score >= 45 else "Many unhappy buyers"
    else:
        out.parts = {}
        out.label = "Too few ratings to judge" if out.count or out.read else "No reviews found"
    return out


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9.]", "", re.sub(r"\binch(?:es)?\b|\"", "in", text.lower()))


def _believable(rated: list[StoreReviews], reviews: list[BuyerReview], clash: int) -> tuple[int, list[str]]:
    """100 when nothing looks arranged. These are signs, not proof, and are worded that way."""
    left, doubts = 100, []
    samples = [ReviewSample(reviewer_id=str(i), rating=round(r.stars or 3), text=f"{r.title} {r.text}", verified_purchase=bool(r.verified), posted_at=_when(r.date))
               for i, r in enumerate(reviews) if len(f"{r.title} {r.text}".split()) >= 5]
    if len(samples) >= 5 and (copies := compute_near_duplicate_ratio(samples)) > 0.15:
        left -= 30
        doubts.append(f"{round(copies * len(samples))} of {len(samples)} reviews repeat almost the same text")
    dated = [s for s in samples if s.posted_at]
    if len(dated) >= 8 and (burst := compute_burst_ratio(dated)) >= 0.5:
        left -= 25
        doubts.append(f"{round(burst * 100)}% of the reviews were written within two days")
    known = [r for r in reviews if r.verified is not None]
    if len(known) >= 5 and (loose := sum(not r.verified for r in known)) / len(known) > 0.4:
        left -= 25
        doubts.append(f"{loose} of {len(known)} reviews are not from a verified purchase")
    best = [r for r in reviews if (r.stars or 0) >= 5]
    if len(best) >= 5 and (empty := sum(len(r.text.split()) <= 3 for r in best)) / len(best) >= 0.6:
        left -= 15
        doubts.append(f"{empty} of {len(best)} five star reviews say almost nothing")
    for s in rated:
        if s.shares and s.count >= 50 and s.shares["5"] >= 60 and s.shares["1"] >= 15 and s.shares["2"] + s.shares["3"] <= 10:
            left -= 20
            doubts.append(f"On {s.store or 'the store'} buyers either love it or hate it: {s.shares['5']}% five stars, {s.shares['1']}% one star")
            break
    if clash >= 2:
        left -= 15
        doubts.append(f"In {clash} reviews the stars do not match what the buyer wrote")
    return max(left, 0), doubts
