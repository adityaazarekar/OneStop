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


def test_two_word_colour_in_the_title_is_read_whole():
    src = "Bosch 7 kg Fully Automatic Front Loading Washing Machine, WGA12208IN, Black Grey"
    specs = {"color": "Black Grey", "condition": "new"}
    assert _gate(src, specs, src).bucket == "exact_match"
    assert _gate(src, specs, "Bosch 7 kg Fully Automatic Front Loading Washing Machine, WGA12208IN, Black").bucket != "exact_match"
    assert _gate(src, specs, "Bosch 7 kg Fully Automatic Front Loading Washing Machine, WGA12208IN, White").bucket != "exact_match"


# ── Real titles from the 15-product timing run, 23 Dec 2026 ──

def _live(src_title, cand_title, src_specs=None, prices=(100, 100)):
    src = ClientPayload(retailer="croma", url="https://www.croma.com/x/p/1", title=src_title, listed_price=prices[0],
                        variant_specs={"condition": "new", **(src_specs or {})})
    cand = ClientPayload(retailer="amazon_in", url="https://www.amazon.in/dp/B0X", title=cand_title, listed_price=prices[1])
    return gate_live_candidate(src, cand, legacy_bucket="exact_match").bucket


def test_two_word_colour_inside_a_segment_and_lowercase_5g():
    specs = {"storage_gb": 256, "ram_gb": 12, "color": "Astral Trail"}
    title = "OnePlus 13R | Smarter with OnePlus AI (12GB RAM, 256GB Storage {})"
    assert _live("OnePlus 13R 5g (Astral Trail, 256 GB)", title.format("Astral Trail"), specs) == "exact_match"
    assert _live("OnePlus 13R 5g (Astral Trail, 256 GB)", title.format("Nebula Noir"), specs) != "exact_match"


def test_another_generation_at_another_price_is_not_exact():
    specs, mine = {"storage_gb": 128, "color": "Blue"}, "Apple iPad Air Wi-Fi (11 Inch, 128GB, Blue)"
    theirs = "Apple iPad Air M4 2026 11-inch | Wi-Fi | 128GB (MH314HN/A, Blue)"
    assert _live(mine, theirs, specs, (57990, 83790)) == "unverified"
    assert _live(mine, theirs, specs, (81990, 83790)) == "exact_match"  # same price: the year alone is no doubt


def test_memory_cards_of_different_speed_are_different_products():
    mine = "SanDisk Ultra 128GB microSDXC UHS-I, 140MB/s R, Memory Card"
    assert _live(mine, "SanDisk Ultra 128 GB microSDXC 100 MB/s Class 10 UHS-I Memory Card") == "variant_mismatch"
    assert _live(mine, "SanDisk Ultra 128GB microSDXC UHS-I, 140MB/s R, Memory Card, 10 Y Warranty") == "exact_match"


def test_colour_the_model_used_to_supply_is_read_from_the_title():
    from app.services.llm_parser import _deterministic_variant

    title = "logitech MX Master 3S Wireless Mouse with Thumb Wheel (8000 DPI Adjustable, Multi Device Connectivity, Graphite)"
    assert _deterministic_variant(title).color == "Graphite"
