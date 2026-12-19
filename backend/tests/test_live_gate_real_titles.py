"""Titles taken from real store results: same phone, other finishes, other models, used units."""
from __future__ import annotations

import pytest

from app.matching.live_gate import gate_live_candidate
from app.schemas.extraction import ClientPayload
from app.scrapers.flipkart import FlipkartScraper
from app.services.product_matcher import classify_store_candidate
from app.services.shopping_discovery import strip_store_name

CROMA = "https://www.croma.com/p/1"
REDMI = {"color": "Black", "condition": "new", "storage_gb": 256, "ram_gb": 8}
PIXEL = {"color": "Frost", "condition": "new", "storage_gb": 256}


def _gate(src_title: str, specs: dict, title: str, url: str = CROMA):
    src = ClientPayload(retailer="flipkart", url="https://www.flipkart.com/p/1", title=src_title,
                        listed_price=30000.0, variant_specs=specs)
    cand = ClientPayload(retailer="croma", url=url, title=title, listed_price=29000.0)
    title = strip_store_name(title, url)
    legacy = classify_store_candidate(src_title, title, target_specs=specs, candidate_price=29000.0,
                                      reference_median_price=30000.0, retailer_key="croma")
    return gate_live_candidate(src, cand, legacy_bucket=legacy.bucket, legacy_badges=legacy.variant_diff_badges)


def _redmi(title: str, url: str = CROMA, **overrides):
    specs = {k: v for k, v in {**REDMI, **overrides}.items() if v is not None}
    return _gate("REDMI Note 15 5G (Black, 256 GB)", specs, title, url)


def _pixel(title: str):
    return _gate("Google Pixel 11 (Frost, 256 GB)", PIXEL, title)


@pytest.mark.parametrize("title", [
    "Redmi Note 15 5G (8GB RAM, 256GB, Black)",
    "Redmi Note 15 5G 256 GB, 8 GB RAM, Black, Mobile Phone",
])
def test_same_phone_at_established_retailer_is_exact(title):
    res = _redmi(title)
    assert res.bucket == "exact_match" and res.variant_note is None, res


@pytest.mark.parametrize("title, url", [
    ("Redmi Note 15 5G (8GB RAM, 256GB, Black)", "https://www.smallshop.in/p/1"),
    ("Redmi Note 15 5G (8GB RAM, 256GB, Black)", "https://www.croma.com.smallshop.in/p/1"),
    ("Redmi Note 15 5G (8GB RAM, 256GB, Black) (Refurbished)", CROMA),
    ("Redmi Note 15 5G (8GB RAM, 256GB, Black)", "https://www.flipkart.com/refurbished-redmi-note-15/p/1"),
])
def test_new_is_only_assumed_for_established_retailers_without_a_used_label(title, url):
    res = _redmi(title, url)
    assert res.bucket not in ("exact_match", "lesser_known_store") and res.variant_note is None, res


def test_ram_missing_on_source_page_is_labelled_not_exact():
    res = _redmi("Redmi Note 15 5G (8GB RAM, 256GB, Black)", ram_gb=None)
    assert res.bucket == "unverified" and "RAM: 8 GB" in res.variant_note


def test_same_marketing_colour_is_confirmed():
    src = "Google Pixel 11 (Frost, 256 GB)"
    title = "Google Pixel 11 256 GB, 12 GB RAM, Frost, Mobile Phone"
    assert _gate(src, {**PIXEL, "ram_gb": 12}, title).bucket == "exact_match"
    other = _gate(src, {**PIXEL, "ram_gb": 12}, title.replace("Frost", "Frost Blue"))
    assert other.bucket not in ("exact_match", "lesser_known_store"), other


@pytest.mark.parametrize("title, name", [
    ("Google Pixel 11 5G (12GB RAM, 256GB, Obsidian)", "Obsidian"),
    ("Google Pixel 11 256 GB, 12 GB RAM, Pistachio, Mobile Phone", "Pistachio"),
    ("Google Pixel 11 5G (Hibiscus) | 12GB RAM, 256GB Storage", "Hibiscus"),
])
def test_other_colour_is_labelled_and_never_exact(title, name):
    res = _pixel(title)
    assert res.bucket in ("variant_mismatch", "unverified")
    assert res.variant_note and name in res.variant_note and "Frost" in res.variant_note, res


@pytest.mark.parametrize("title", [
    "Redmi Note 15 5G (8GB RAM, 128GB, Black)",
    "REDMI Note 15 5G 8GB RAM 128GB ROM GLACIER BLUE",
    "Redmi Note 15 5G (6GB RAM, 256GB, Black)",
    "Redmi Note 15 5G",
    "Redmi Note 15 Pro 5G (8GB RAM, 256GB, Black)",
])
def test_other_storage_ram_tier_or_unstated_variant_gets_no_label(title):
    res = _redmi(title)
    assert res.bucket not in ("exact_match", "lesser_known_store") and res.variant_note is None, res


def test_se_is_another_model():
    title = "Redmi Note 15 SE 5G Smartphone, Crimson Reserve, 6GB RAM, 128GB"
    assert _redmi(title).bucket == "rejected"
    assert classify_store_candidate("Redmi Note 15 SE 5G (Black)", "Redmi Note 15 SE 5G (Black)").accepted


def test_shop_name_is_not_a_variant():
    title, url = "Buy Redmi Note 15 5G at Best Price Online | DARASMOBILES", "https://darasmobiles.in/p/1"
    assert strip_store_name(title, url) == "Buy Redmi Note 15 5G at Best Price Online"
    assert strip_store_name("Pixel 11 | Obsidian", url) == "Pixel 11 | Obsidian"
    res = _redmi(title, url)
    assert res.bucket == "unverified" and not any("Daras" in b for b in res.badges), res


def test_flipkart_ram_comes_from_its_own_heading_only():
    html = """<html><head><script type="application/ld+json">{"@type":"Product","name":"REDMI Note 15 5G (Black, 256 GB)",
    "offers":{"price":32299}}</script></head><body>%s<div>vivo T4 Pro 5G (Blaze Gold, 256 GB) (12 GB RAM)</div></body></html>"""
    url = "https://www.flipkart.com/x/p/itm1"
    parse = FlipkartScraper()._parse_product_page
    assert parse(html % "<h1>REDMI Note 15 5G (Black, 256 GB) (8 GB RAM)</h1>", url).variant_specs["ram_gb"] == 8
    assert "ram_gb" not in parse(html % "<h1>REDMI Note 15 5G (Black, 256 GB)</h1>", url).variant_specs
