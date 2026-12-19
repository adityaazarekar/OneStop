"""Structural detection of price-comparison / aggregator / affiliate pages.

The static blocklists (`universal_scraper.BLOCKED_NON_RETAILER_DOMAINS`, `coverage.AGGREGATOR_BLOCKLIST`)
only know sites someone already listed. This reads the page itself and scores how it sells:

  + offers that belong to other sellers or other sites (multi-seller AggregateOffer, Offer.url off-site)
  + many links to product pages on other stores
  + "Go to store" / "View deal" / "Buy on <store>" buttons
  + redirect or affiliate links (/go/, /out/, tag=, affid=, link shorteners)
  - a first-party cart (Add to Cart / Buy Now button or cart form that stays on the site)
  - a single Offer sold on this site

Pure and offline: html in, verdict out. The caller decides what to do with the verdict.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

from selectolax.lexbor import LexborHTMLParser

from app.fetch.guards import registrable_host

AGGREGATOR_SCORE_THRESHOLD = 4

_JSONLD_RE = re.compile(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", re.I | re.S)
_GO_TO_STORE_RE = re.compile(
    r"^(?:go\s+to\s+(?:store|site|shop|deal)|visit\s+(?:store|site|shop)|view\s+(?:deal|offer|store)s?"
    r"|check\s+(?:price|offer)s?(?:\s+(?:on|at)\b.*)?|buy\s+(?:it\s+)?(?:on|at|from)\s+\S+.*"
    r"|shop\s+(?:on|at)\s+\S+.*|get\s+(?:this\s+)?deal|see\s+(?:price|offer)s?\s+at\b.*|compare\s+prices?)$",
    re.I,
)
_FIRST_PARTY_CART_RE = re.compile(r"^(?:add\s+to\s+(?:cart|bag|basket)|buy\s+now|order\s+now|proceed\s+to\s+checkout)$", re.I)
_REDIRECT_PATH_RE = re.compile(r"/(?:redirect|redir|go|out|outbound|visit|click|track|r|goto|deal)(?:/|\?|$)", re.I)
_AFFILIATE_PARAMS = frozenset({"tag", "affid", "affiliate", "aff_id", "affiliate_id", "subid", "sub_id", "clickid", "click_id", "affExtParam1"})
# Link shorteners / affiliate redirectors seen in Indian deal content
_REDIRECTOR_HOSTS = frozenset({"ekaro.in", "linksredirect.com", "clnk.in", "fkrt.it", "fkrt.cc", "amzn.to", "bitli.in", "bit.ly", "earnkaro.com", "inrdeals.com"})
_PDP_PATH_RE = re.compile(r"(?:/dp/|/gp/product/|/p/|/product[s]?/|/itm|/buy\b|-p-\d|/\d{5,})", re.I)


@dataclass
class AggregatorVerdict:
    is_aggregator: bool
    score: int
    signals: list[str] = field(default_factory=list)


def _walk_offers(node, out: list[dict]) -> None:
    if isinstance(node, list):
        for x in node:
            _walk_offers(x, out)
    elif isinstance(node, dict):
        t = node.get("@type")
        types = {str(x).lower() for x in (t if isinstance(t, list) else [t])}
        if types & {"offer", "aggregateoffer"}:
            out.append(node)
        for k, v in node.items():
            if k != "@context" and isinstance(v, (dict, list)):
                _walk_offers(v, out)


def _jsonld_offers(html: str) -> list[dict]:
    decoder = json.JSONDecoder(strict=False)
    offers: list[dict] = []
    for block in _JSONLD_RE.findall(html or ""):
        try:
            data, _ = decoder.raw_decode(block.strip())
        except ValueError:
            continue
        _walk_offers(data, offers)
    return offers


def _seller_name(offer: dict) -> str:
    s = offer.get("seller")
    if isinstance(s, dict):
        s = s.get("name")
    return str(s or "").strip().casefold()


def detect_aggregator_page(html: str, page_url: str) -> AggregatorVerdict:
    """Score a fetched page; `is_aggregator` when the score reaches AGGREGATOR_SCORE_THRESHOLD."""
    if not html:
        return AggregatorVerdict(False, 0, ["empty"])
    own = registrable_host(page_url)
    score = 0
    signals: list[str] = []

    # 1. Structured offers
    offers = _jsonld_offers(html)
    single = [o for o in offers if "aggregateoffer" not in str(o.get("@type")).lower()]
    aggregates = [o for o in offers if "aggregateoffer" in str(o.get("@type")).lower()]
    offsite_offer_hosts = {
        registrable_host(str(o.get("url"))) for o in offers
        if str(o.get("url") or "").startswith("http") and registrable_host(str(o.get("url"))) not in ("", own)
    }
    for agg in aggregates:
        nested: list[dict] = []
        _walk_offers(agg.get("offers"), nested)
        sellers = {_seller_name(o) for o in nested if _seller_name(o)}
        try:
            count = int(str(agg.get("offerCount") or 0))
        except ValueError:
            count = 0
        if len(sellers) >= 2 or (count >= 2 and offsite_offer_hosts):
            score += 3
            signals.append(f"multi_seller_aggregate_offer:{max(count, len(sellers))}")
            break
    if offsite_offer_hosts:
        score += 2
        signals.append(f"offer_urls_offsite:{len(offsite_offer_hosts)}")
    if len(single) == 1 and not offsite_offer_hosts and not aggregates:
        score -= 2
        signals.append("single_onsite_offer")

    # 2. Links and buttons
    tree = LexborHTMLParser(html)
    total_links = 0
    offsite_pdp_hosts: set[str] = set()
    offsite_pdp_links = 0
    go_to_store = 0
    redirect_links = 0
    for a in tree.css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        total_links += 1
        text = " ".join((a.text(strip=True) or a.attributes.get("aria-label") or "").split())
        if text and len(text) <= 40 and _GO_TO_STORE_RE.match(text):
            go_to_store += 1
        parsed = urlparse(href)
        host = registrable_host(href) if parsed.scheme in ("http", "https") else ""
        offsite = bool(host) and host != own
        params = set(parse_qs(parsed.query).keys())
        if (
            host in _REDIRECTOR_HOSTS
            or (offsite and params & _AFFILIATE_PARAMS)
            or (_REDIRECT_PATH_RE.search(parsed.path) and (offsite or "url=" in parsed.query or "u=" in parsed.query))
        ):
            redirect_links += 1
        if offsite and _PDP_PATH_RE.search(parsed.path or ""):
            offsite_pdp_links += 1
            offsite_pdp_hosts.add(host)

    if len(offsite_pdp_hosts) >= 3:
        score += 2
        signals.append(f"links_to_other_stores:{len(offsite_pdp_hosts)}")
        if total_links and offsite_pdp_links / total_links >= 0.25:
            score += 1
            signals.append(f"outbound_pdp_ratio:{offsite_pdp_links}/{total_links}")
    if go_to_store >= 2:
        score += 2
        signals.append(f"go_to_store_buttons:{go_to_store}")
    if redirect_links >= 2:
        score += 2
        signals.append(f"redirect_or_affiliate_links:{redirect_links}")

    # 3. First-party cart: a buy control that stays on this site
    first_party_cart = bool(tree.css_first("form[action*='/cart'], #add-to-cart-button, #buy-now-button, button[name='add']"))
    if not first_party_cart:
        for el in tree.css("button, input[type='submit'], a[role='button'], a[href]"):
            label = " ".join((el.attributes.get("value") or el.attributes.get("aria-label") or el.text(strip=True) or "").split())
            if not label or len(label) > 30 or not _FIRST_PARTY_CART_RE.match(label):
                continue
            href = el.attributes.get("href") or ""
            if el.tag != "a" or not href.startswith("http") or registrable_host(href) == own:
                first_party_cart = True
                break
    if first_party_cart:
        score -= 3
        signals.append("first_party_cart")

    return AggregatorVerdict(score >= AGGREGATOR_SCORE_THRESHOLD, score, signals)
