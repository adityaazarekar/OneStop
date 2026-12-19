"""Wrong results seen in a live run over 32 products, pinned so they stay fixed."""
from __future__ import annotations

import pytest

from app.matching.live_gate import gate_live_candidate
from app.schemas.extraction import ClientPayload
from app.services.product_identity import different_product_line, names_a_model
from app.services.product_matcher import brand_from_own_store, classify_store_candidate, extract_clean_brand
from app.services.shopping_discovery import build_store_lookup_queries, shares_product_words


@pytest.mark.parametrize("target, cand, brand", [
    ("Redmi Note 15 5G 128 GB, 8 GB RAM, Black, Mobile Phone",
     "REDMI 15 5G, 8GB Ram, 128GB Storage, Midnight Black, Smartphone", "Redmi"),
    ("REDMI 15 5G (Black, 128 GB)", "Redmi Note 15 5G (8GB RAM, 128GB, Black)", "Redmi"),
    ("Apple MacBook Air M4 - (16 GB/256 GB SSD/macOS Sequoia) MW0Y3HN/A",
     "Apple iPad Air M4 27.59 cm (11 inch) Wi-Fi Tablet, 256 GB, Space Grey (2026), MH354HN/A", "Apple"),
    ("Apple MacBook Air (13.6 inch, M4, 16GB, 256GB, macOS, Silver)",
     "Apple MacBook AIR M2 - (16 GB/256 GB SSD/Mac OS Monterey) MLXX3HN/A", "Apple"),
])
def test_another_line_or_chip_is_another_product(target, cand, brand):
    assert different_product_line(target, cand, brand)
    assert not classify_store_candidate(target, cand, target_brand=brand, candidate_price=100.0,
                                        reference_median_price=100.0).accepted


@pytest.mark.parametrize("target, cand, brand", [
    ("REDMI Note 15 5G (Black, 256 GB)", "Redmi Note 15 5G (8GB RAM, 256GB, Black)", "Redmi"),
    ("Google Pixel 11 (Frost, 256 GB)", "Google Pixel 11 256 GB, 12 GB RAM, Frost, Mobile Phone", "Google"),
    ("Apple iPhone 15 (Black, 128 GB)", "iPhone 15 128GB Black", "Apple"),
    ("Nothing Phone 4a (8GB 128GB White)", "Nothing Phone (4a), 8GB Ram, 128GB Storage, White, Smartphone", "Nothing"),
    ("PHILIPS HL7713 1000 W Mixer Grinder",
     "Philips HL 771302 1000 watts PowerPro Motor Mixer Grinder with 3 Jar, Black", "Philips"),
    ("Prestige 1600 W Induction Cooktop Push Button", "Prestige PIC 20.0 1600 Watts Induction Cooktop", "Prestige"),
    ("Samsung Crystal 4K 108 cm (43 inch) Ultra HD (4K) LED Smart Tizen TV",
     "Samsung 108 cm (43 inch) Crystal 4K Ultra HD Smart TV", "Samsung"),
    ("Men's 511 Blue Slim Fit Mid Rise Jeans", "Levi's 511 Slim Fit Jeans Blue", "Levi"),
    ("MILTON Duo DLX 1000 Thermosteel Water Bottle, 1000 ml", "Milton Duo DLX 1000 Thermosteel Flask", "Milton"),
    ("LG 1.5 Ton 5 Star Split AC", "LG 5 Star 1.5 Ton Split Dual Inverter AC", "LG"),
])
def test_the_same_line_is_kept(target, cand, brand):
    assert different_product_line(target, cand, brand) is None


def test_page_without_a_model_never_confirms_a_listing_that_has_one():
    target = "PHILIPS 1000 Watt 3 Jars Mixer Grinder (QuickCool Ventilation Technology, Black)"
    assert not names_a_model(target)
    d = classify_store_candidate(target, "Philips HL 771302 1000 watts PowerPro Motor Mixer Grinder with 3 Jar, Black",
                                 target_brand="Philips", candidate_price=4688.0, reference_median_price=4199.0)
    assert d.bucket == "variant_mismatch" and any("HL771302" in b for b in d.variant_diff_badges), d
    for named in ("Google Pixel 11 (Frost, 256 GB)", "Apple MacBook Air (13.6 inch, M4)", "Nothing Phone 4a", "Sony WH-1000XM5"):
        assert names_a_model(named), named


def test_colour_only_the_store_states_is_labelled_not_hidden():
    src = ClientPayload(retailer="flipkart", url="https://www.flipkart.com/p/1", title="PHILIPS HL7713 1000 W Mixer Grinder",
                        listed_price=4990.0, variant_specs={"condition": "new"})
    cand = ClientPayload(retailer="reliance_digital", url="https://www.reliancedigital.in/p/1", listed_price=4688.0,
                         title="Philips HL 771302 1000 watts PowerPro Motor Mixer Grinder with 3 Jar, Black")
    res = gate_live_candidate(src, cand, legacy_bucket="exact_match")
    assert res.bucket == "unverified" and "black" in res.variant_note.lower()


@pytest.mark.parametrize("title, brand, url, hit", [
    ("boAt Airdopes 141 Gen 2", "boAt", "https://satta-king-fast.com/chart.php", "Satta King 141 Fast Result"),
    ("Men Light Grey Classic Fit Solid Full Sleeves Formal Shirt", "Louis Philippe", "https://wikidiff.com/grey/gray", "Grey vs Gray"),
    ("Prestige Svachh Flip-on 5 L Pressure Cooker", "Prestige", "https://www.merriam-webster.com/dictionary/prestige", "PRESTIGE Definition"),
])
def test_unrelated_search_results_are_not_visited(title, brand, url, hit):
    assert not shares_product_words(ClientPayload(retailer="x", url="https://x.in", title=title, brand=brand), url, hit)


def test_real_store_results_are_kept():
    p = ClientPayload(retailer="flipkart", url="https://x.in", title="Apple iPhone 15 (Black, 128 GB)", brand="Apple")
    assert shares_product_words(p, "https://shop.in/p/9", "iPhone 15 128 GB price")
    b = ClientPayload(retailer="flipkart", url="https://x.in", title="Atomic Habits", brand="Atomic")
    assert shares_product_words(b, "https://shop.in/p/9", "Atomic Habits by James Clear")


def test_brand_from_a_brands_own_shop():
    assert extract_clean_brand(None, "Men's Slim Fit Jeans") in ("", "Unknown")
    assert brand_from_own_store("louisphilippe.abfrl.in", "Louis Philippe") == "Louis Philippe"
    assert brand_from_own_store("levi.in", "Levis India Store") == "Levis"
    assert brand_from_own_store("www.vijaysales.com", "Vijay Sales") is None
    assert brand_from_own_store("shop.example.in", "Some Other Name") is None


def test_queries_cover_clothes_stores_and_stay_few():
    q = build_store_lookup_queries("Louis Philippe Formal Shirt", "Louis Philippe", set())
    assert len(q) == 4 and "myntra.com" in q[3][1]
    assert "flipkart.com" in build_store_lookup_queries("Google Pixel 11", "Google", set())[2][1]


def test_tv_with_the_size_first_is_listed_but_not_confirmed():
    target = "Samsung Crystal 4K 108 cm (43 inch) Ultra HD (4K) LED Smart Tizen TV"

    def check(title, price=30000.0):
        return classify_store_candidate(target, title, target_brand="Samsung", candidate_price=price,
                                        reference_median_price=31769.0)

    d = check("Samsung 108 cm (43 inches), Crystal 4K Ultra HD Smart LED TV, Black, UA43UE81AFULXL")
    assert d.bucket == "variant_mismatch" and any("UA43UE81AFULXL" in b for b in d.variant_diff_badges), d
    assert not check("Samsung TV Wall Mount for 43 inch, WMN4277", 900.0).accepted


@pytest.mark.parametrize("url", ["https://www.amazon.in/google-pixel-11/s?k=google+pixel+11", "https://www.flipkart.com/q/apple-macbook-air"])
def test_store_search_pages_are_not_visited(url):
    from app.services.shopping_discovery import _is_candidate_shopping_url
    assert not _is_candidate_shopping_url(url, "x.in")
