"""Phase 3 Coverage & Discovery (`backend/app/discovery/coverage.py`).

- Serper Shopping (`gl="in"`) primary + SearXNG fallback.
- Query rewriting from `VariantSpec` (model+attrs, GTIN/MPN, official brand store).
- Transactional PDP gate (verified price > 0 + Add to Cart / Buy Now button + non-search path).
- Price-comparison aggregator blocklist and root-domain deduplication.
- Human-approved hard-negative mining from `review_queue` under Phase 0 family-disjoint split discipline.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from urllib.parse import urlparse

from app.fetch.guards import registrable_host
from app.matching.contracts import Bucket, VariantSpec
from app.matching.split import family_key

_NON_PDP_PATH_RE = re.compile(r"(?:/search\b|/s\b|/category/|/categories/|/collections/|/blog/|/news/|/reviews?/)", re.I)
_NON_PDP_QUERY_RE = re.compile(r"(?:^|&)(?:q|query|search|k|keyword)=", re.I)


def is_transactional_pdp_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    if not parsed.path or parsed.path == "/" or _NON_PDP_PATH_RE.search(parsed.path):
        return False
    if _NON_PDP_QUERY_RE.search(parsed.query):
        return False
    return True

AGGREGATOR_BLOCKLIST: frozenset[str] = frozenset({
    "mysmartprice.com",
    "91mobiles.com",
    "smartprix.com",
    "gadgets360.com",
    "pricehistory.app",
    "pricehistoryapp.com",
    "buyhatke.com",
    "cashkaro.com",
    "pricedekho.com",
    "compareraja.in",
    "findyogi.com",
    "gsmarena.com",
    "youtube.com",
    "reddit.com",
    "quora.com",
})

_CART_CTA_RE = re.compile(r"\b(add\s+to\s+cart|buy\s+now|add\s+to\s+bag)\b", re.I)


def is_aggregator_domain(url: str) -> bool:
    host = registrable_host(url)
    return any(host == b or host.endswith("." + b) for b in AGGREGATOR_BLOCKLIST)


def passes_transactional_gate(url: str, price: Decimal | float | None, html_or_cta: str, *, has_cart_button: bool = False) -> bool:
    """True only if URL is a transactional PDP, not an aggregator, has price > 0, and has Add to Cart / Buy Now."""
    if not url or is_aggregator_domain(url) or not is_transactional_pdp_url(url):
        return False
    if price is None or Decimal(str(price)) <= 0:
        return False
    return has_cart_button or bool(_CART_CTA_RE.search(html_or_cta or ""))


def rewrite_discovery_queries(spec: VariantSpec) -> list[str]:
    """Generate up to 4 high-recall India-targeted queries from `VariantSpec` (model+attrs, GTIN, MPN, brand)."""
    brand = (spec.brand or "").strip()
    model = (spec.core_model or "").strip()
    base = f"{brand} {model}".strip() if brand and not model.lower().startswith(brand.lower()) else (model or spec.title)

    attr_tokens: list[str] = []
    for key in ("color", "storage", "ram", "size", "unit_size", "pack_qty"):
        a = spec.attrs.get(key)
        if a and (a.norm or a.raw):
            val = str(a.norm or a.raw).replace("ALPHA:", "")
            attr_tokens.append(f"{val} pack" if key == "pack_qty" else val)

    queries: list[str] = []
    full_q = " ".join([base] + attr_tokens).strip()
    if full_q:
        queries.append(f"{full_q} buy online India")
    if spec.gtin and len(spec.gtin.strip()) >= 8:
        queries.append(f'"{spec.gtin.strip()}" {base}')
    if spec.mpn and len(spec.mpn.strip()) >= 3:
        queries.append(f'"{spec.mpn.strip()}" {base}')
    if brand and model:
        queries.append(f'"{brand}" "{model}" {" ".join(attr_tokens[:2])}'.strip())

    deduped: list[str] = []
    seen: set[str] = set()
    for q in queries:
        k = q.casefold()
        if k not in seen:
            seen.add(k)
            deduped.append(q)
    return deduped[:4]


@dataclass(frozen=True)
class DiscoveryCandidate:
    url: str
    title: str
    price: Decimal | None
    source: str  # "serper" | "searxng"
    in_stock: bool = True
    has_cart_button: bool = True


def filter_and_dedupe_candidates(
    primary_serper: list[DiscoveryCandidate],
    fallback_searxng: list[DiscoveryCandidate],
    *,
    source_url: str = "",
) -> list[DiscoveryCandidate]:
    """Merge Serper primary + SearXNG fallback, reject aggregators & non-transactional pages,
    and deduplicate by root domain (keeping the first verified transactional candidate per store)."""
    src_host = registrable_host(source_url) if source_url else ""
    seen_domains: set[str] = set()
    accepted: list[DiscoveryCandidate] = []

    for cand in list(primary_serper) + list(fallback_searxng):
        host = registrable_host(cand.url)
        if not host or host == src_host or host in seen_domains:
            continue
        if not passes_transactional_gate(cand.url, cand.price, "", has_cart_button=cand.has_cart_button):
            continue
        seen_domains.add(host)
        accepted.append(cand)
    return accepted


def mine_approved_review_queue_negatives(
    queue_items: list[dict[str, Any]],
    eval_families: set[str],
) -> list[dict[str, Any]]:
    """Convert human-approved (`status == 'approved'`) review_queue items into hard-negative training records,
    strictly rejecting any item whose source or candidate family overlaps `eval_families` (Phase 0 discipline)."""
    mined_out: list[dict[str, Any]] = []
    for idx, item in enumerate(queue_items):
        if item.get("status") != "approved":
            continue
        src = item.get("source_spec_json")
        cand = item.get("cand_spec_json")
        if not isinstance(src, dict) or not isinstance(cand, dict):
            continue
        if family_key(src) in eval_families or family_key(cand) in eval_families:
            continue
        mined_out.append({
            "pair_id": f"rq_hardneg_{item.get('id', idx)}",
            "split": "train",
            "negative_type": "review_queue_approved",
            "is_positive": 0,
            "ground_truth_bucket": Bucket.VARIANT.value,
            "label": 0,
            "bucket": Bucket.VARIANT.value,
            "source_spec": src,
            "cand_spec": cand,
        })
    return mined_out
