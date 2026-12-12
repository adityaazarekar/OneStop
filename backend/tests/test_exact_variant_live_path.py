"""Regression fixtures: a different variant must never be shown or ranked as the same product.

All offline: search, fetch and Redis are replaced with in-memory fixtures.
"""
from __future__ import annotations

import asyncio

import pytest

from app.matching.live_gate import gate_live_candidate, title_variant_alignment
from app.matching.normalize import parse_pack_and_quantity
from app.schemas.extraction import ClientPayload, CompetitorQuote
from app.services import shopping_discovery as sd
from app.services.product_matcher import _variant_specs_match
from app.services.store_ranker import rank_stores_fairly

IPHONE_1TB = "Apple iPhone 16 Pro (1 TB) - Desert Titanium"


def _p(title: str, url: str = "https://www.croma.com/p/1", price: float = 184900.0, **kw) -> ClientPayload:
    return ClientPayload(retailer=kw.pop("retailer", "croma"), url=url, title=title, listed_price=price, **kw)


SRC = _p(IPHONE_1TB, url="https://www.amazon.in/dp/B0DGHYDZR9", retailer="amazon_in", brand="Apple")


# ── Gate verdicts ──

@pytest.mark.parametrize(
    "cand_title, expected",
    [
        ("Apple iPhone 16 Pro (1TB, Desert Titanium)", "exact_match"),
        ("Apple iPhone 16 Pro 256GB Desert Titanium", "variant_mismatch"),
        ("Apple iPhone 16 Pro (512 GB) - Desert Titanium", "variant_mismatch"),
        ("Apple iPhone 16 Pro 1TB", "unverified"),  # colour not stated
        ("Apple iPhone 16 Pro", "unverified"),  # storage and colour not stated
        ("Apple iPhone 16 Pro 1TB Black Titanium", "unverified"),  # colour differs, open vocabulary
        ("Apple iPhone 16 Pro (1 TB) - Desert Titanium (Renewed)", "unverified"),  # condition
    ],
)
def test_gate_buckets_by_every_variant_attribute(cand_title, expected):
    res = gate_live_candidate(SRC, _p(cand_title), legacy_bucket="exact_match")
    assert res.bucket == expected, (cand_title, res)


def test_storage_mismatch_badge_names_both_values():
    res = gate_live_candidate(SRC, _p("Apple iPhone 16 Pro 256GB Desert Titanium"), legacy_bucket="exact_match")
    assert any("256" in b and "you picked" in b for b in res.badges), res.badges


@pytest.mark.parametrize(
    "src, cand, expected",
    [
        ("Samsung Galaxy S24 Ultra 5G (Titanium Gray, 12GB, 256GB Storage)",
         "Samsung Galaxy S24 Ultra 5G (Titanium Gray, 12GB, 512GB Storage)", "variant_mismatch"),
        ("Samsung Galaxy S24 Ultra 5G (Titanium Gray, 12GB RAM, 256GB Storage)",
         "Samsung Galaxy S24 Ultra 5G (Titanium Gray, 8GB RAM, 256GB Storage)", "variant_mismatch"),
        ("Surf Excel Easy Wash Detergent Powder 1.5 kg", "Surf Excel Easy Wash Detergent Powder 3 kg", "variant_mismatch"),
        ("Tata Salt 1 kg", "Tata Salt Iodized 1kg Pack of 2", "variant_mismatch"),
        ("Nike Pegasus 40 Running Shoes UK 9 Black", "Nike Pegasus 40 Running Shoes UK 10 Black", "variant_mismatch"),
        ("Surf Excel Easy Wash Detergent Powder 1.5 kg", "Surf Excel Easy Wash Detergent Powder 1.5 kg", "exact_match"),
    ],
)
def test_gate_across_categories(src, cand, expected):
    assert gate_live_candidate(_p(src), _p(cand), legacy_bucket="exact_match").bucket == expected


def test_gate_never_upgrades_legacy_verdict():
    same = _p(IPHONE_1TB)
    assert gate_live_candidate(SRC, same, legacy_bucket="variant_mismatch").bucket == "variant_mismatch"
    assert gate_live_candidate(SRC, same, legacy_bucket="rejected").bucket == "rejected"
    assert gate_live_candidate(SRC, same, legacy_bucket="lesser_known_store").bucket == "lesser_known_store"


def test_store_local_ids_do_not_block_a_match():
    src = _p(IPHONE_1TB, retailer="amazon_in", variant_specs={"asin": "B0DGHYDZR9"})
    assert gate_live_candidate(src, _p(IPHONE_1TB), legacy_bucket="exact_match").bucket == "exact_match"


def test_embedded_quantity_parsing_and_5g_guard():
    assert parse_pack_and_quantity("Surf Excel Easy Wash Detergent Powder 1.5 kg")["unit_size"].norm == "1500 g"
    assert parse_pack_and_quantity("Samsung Galaxy S24 5G") == {}
    assert parse_pack_and_quantity("Coke 750 ml and 2 L combo") == {}  # two amounts: ambiguous, emit none


def test_strict_canonical_grouping_refuses_one_sided_storage():
    assert _variant_specs_match({"storage_gb": 1024}, {"storage_gb": 1024}, strict=True)
    assert not _variant_specs_match({}, {"storage_gb": 1024}, strict=True)
    assert _variant_specs_match({}, {"storage_gb": 1024})  # legacy lenient mode unchanged


# ── Candidate selection prefers the URL that states our variant ──

def test_same_store_prefers_exact_variant_url():
    hits = [
        {"url": "https://www.croma.com/apple-iphone-16-pro-256gb-desert-titanium/p/300001",
         "title": "Apple iPhone 16 Pro 256GB Desert Titanium", "snippet": "₹1,19,900", "source": "searxng"},
        {"url": "https://www.croma.com/apple-iphone-16-pro-1tb-desert-titanium/p/300003",
         "title": "Apple iPhone 16 Pro 1TB Desert Titanium", "snippet": "₹1,84,900", "source": "searxng"},
    ]
    picked = sd.select_diverse_candidates(hits, "amazon.in", brand="Apple", source_payload=SRC)
    assert len(picked) == 1 and "1tb" in picked[0]["url"]
    assert title_variant_alignment(SRC, hits[0]["url"], hits[0]["title"]) == -1


# ── Ranking: an extension quote of another variant can never win ──

def test_ranker_demotes_cheaper_wrong_variant_quote():
    ranked = rank_stores_fairly(
        current_retailer="amazon_in",
        current_listed_price=184900.0,
        current_checkout_cash_price=184900.0,
        current_best_user_card_net_price=184900.0,
        current_url="https://www.amazon.in/dp/B0DGHYDZR9",
        current_seller="Appario",
        current_peace_of_mind=85,
        target_title=IPHONE_1TB,
        target_brand="Apple",
        competitors=[
            CompetitorQuote(retailer="croma", title="Apple iPhone 16 Pro 256GB Desert Titanium",
                            listed_price=119900.0, url="https://www.croma.com/p/300001"),
            CompetitorQuote(retailer="vijaysales", title="Apple iPhone 16 Pro 1TB",
                            listed_price=150000.0, url="https://www.vijaysales.com/p/1"),
            CompetitorQuote(retailer="reliance_digital", title="Apple iPhone 16 Pro (1TB, Desert Titanium)",
                            listed_price=182900.0, url="https://www.reliancedigital.in/p/1"),
        ],
    )
    by = {s.retailer: s for s in ranked}
    assert by["croma"].store_bucket == "variant_mismatch" and not by["croma"].is_overall_winner
    assert by["vijaysales"].store_bucket == "unverified" and "Lowest" not in by["vijaysales"].rank_badge
    assert "Verified Store" not in by["vijaysales"].rank_badge
    assert by["reliance_digital"].store_bucket == "exact_match"
    assert "Lowest Net Price" in by["reliance_digital"].rank_badge


# ── End-to-end discovery with fixtures ──

def test_discover_stores_never_marks_other_variant_as_match(monkeypatch):
    pages = {
        "https://www.croma.com/apple-iphone-16-pro-256gb/p/300001":
            _p("Apple iPhone 16 Pro 256GB Desert Titanium", url="https://www.croma.com/apple-iphone-16-pro-256gb/p/300001", price=119900.0),
        "https://www.reliancedigital.in/apple-iphone-16-pro-1tb/p/49000":
            _p("Apple iPhone 16 Pro (1TB, Desert Titanium)", url="https://www.reliancedigital.in/apple-iphone-16-pro-1tb/p/49000",
               price=182900.0, retailer="reliance_digital"),
        "https://www.vijaysales.com/apple-iphone-16-pro/p/1":
            _p("Apple iPhone 16 Pro", url="https://www.vijaysales.com/apple-iphone-16-pro/p/1", price=99000.0, retailer="vijaysales"),
    }
    hits = [{"url": u, "title": "", "snippet": "", "source": "searxng"} for u in pages]

    async def fake_searx(*a, **k):
        return hits

    async def fake_serper(*a, **k):
        return []

    async def fake_extract(url, *, allow_tier2, redis_client):
        return pages[url], "tier1_http"

    async def no_redis():
        return None

    monkeypatch.setattr(sd, "_query_searxng", fake_searx)
    monkeypatch.setattr(sd, "_query_serper_shopping", fake_serper)
    monkeypatch.setattr(sd, "_extract_store_page", fake_extract)
    monkeypatch.setattr(sd, "_get_redis", no_redis)
    from app.discovery import domain_reputation as rep

    rep.set_store(rep.InMemoryDomainReputationStore())

    try:
        res = asyncio.run(sd.discover_stores(SRC))
    finally:
        rep.set_store(None)
    buckets = {q.retailer: q.store_bucket for q in res.quotes}
    assert buckets.get("reliance_digital") == "exact_match"
    assert buckets.get("croma") in (None, "variant_mismatch")
    assert buckets.get("vijaysales") in (None, "unverified")
    assert all(q.store_bucket != "exact_match" or "256" not in q.title for q in res.quotes)
