"""Regressions from a live discovery run on 6 products (2026-12-18): each case lost or downgraded a real store."""
import pytest

from app.matching.live_gate import gate_live_candidate
from app.schemas.extraction import ClientPayload
from app.services.product_matcher import classify_store_candidate, extract_variant_specs_from_title
from app.services.shopping_discovery import select_diverse_candidates, title_conflicts

S24 = ClientPayload(retailer="amazon_in", url="https://www.amazon.in/dp/B0", brand="Samsung", listed_price=74999,
                    title="Samsung Galaxy S24 5G (Onyx Black, 8GB RAM, 256GB Storage)")
IPHONE = ClientPayload(retailer="amazon_in", url="https://www.amazon.in/dp/B1", brand="Apple", listed_price=69900,
                       title="Apple iPhone 16 (Black, 128 GB)")
BOAT = ClientPayload(retailer="amazon_in", url="https://www.amazon.in/dp/B2", brand="boAt", listed_price=1199,
                     title="boAt Airdopes 141 TWS Earbuds (Bold Black)")


def test_5g_is_a_network_not_grams():
    assert "volume" not in extract_variant_specs_from_title("SAMSUNG Galaxy S24 5G (8GB RAM, 256GB, Onyx Black)")
    assert extract_variant_specs_from_title("Saffron 5 g")["volume"] == "5g"


def test_exact_croma_page_is_not_downgraded_by_5g():
    page = ClientPayload(retailer="croma", url="https://www.croma.com/x/p/303849", listed_price=70999,
                         title="SAMSUNG Galaxy S24 5G (8GB RAM, 256GB, Onyx Black)",
                         variant_specs=extract_variant_specs_from_title("SAMSUNG Galaxy S24 5G (8GB RAM, 256GB, Onyx Black)"))
    assert gate_live_candidate(S24, page, legacy_bucket="exact_match").bucket == "exact_match"


@pytest.mark.parametrize("title,source,brand,price", [
    ("iPhone 16 128 GB - Black Online Price in India", "Apple iPhone 16 (Black, 128 GB)", "Apple", 69900),
    ("Beardtrimmer series 3000 Beard trimmer BT3221/15", "Philips BT3221/15 Beard Trimmer", "Philips", 1499),
])
def test_title_without_brand_word_is_not_a_brand_mismatch(title, source, brand, price):
    d = classify_store_candidate(source, title, target_brand=brand, candidate_price=price, reference_median_price=price)
    assert "Brand mismatch" not in (d.reject_reason or "")


def test_other_brand_still_rejected():
    d = classify_store_candidate("Apple iPhone 16 (Black, 128 GB)", "Samsung Galaxy S24 (Black, 128 GB)",
                                 target_brand="Apple", candidate_price=60000, reference_median_price=69900)
    assert not d.accepted


def test_store_title_with_extra_noun_is_same_phone_at_similar_price():
    d = classify_store_candidate(S24.title, "Samsung Galaxy S24 5G AI Smartphone (Onyx Black, 8GB RAM, 256GB Storage)",
                                 target_brand="Samsung", candidate_price=72000, reference_median_price=74999)
    assert d.accepted


def test_cheap_part_naming_the_phone_is_not_the_phone():
    d = classify_store_candidate(S24.title, "Samsung Galaxy S24 5G Battery Replacement Kit",
                                 target_brand="Samsung", candidate_price=1500, reference_median_price=74999)
    assert not d.accepted or d.bucket != "exact_match"


@pytest.mark.parametrize("cand", ["boAt Airdopes 141 Gen 2 TWS Earbuds - Active Black",
                                  "boAt Airdopes 141 2nd Gen TWS Earbuds (Bold Black)"])
def test_another_generation_is_another_model(cand):
    d = classify_store_candidate(BOAT.title, cand, target_brand="boAt", candidate_price=1199, reference_median_price=1199)
    assert not d.accepted


def test_search_title_rejects_only_on_real_conflicts():
    assert not title_conflicts(IPHONE, "https://x.in/p/1", "iPhone 16 128 GB - Black Online Price in India")
    assert not title_conflicts(S24, "https://x.in/p/2", "Samsung Galaxy S24 5G AI Smartphone (Onyx Black, 8GB ...")
    assert title_conflicts(S24, "https://x.in/p/3", "Flipkart SmartBuy SAMSUNG Galaxy S24 Ultra (5G) with Camera ...")
    assert title_conflicts(BOAT, "https://x.in/p/4", "boAt Airdopes 141 Gen 2 | Wireless Earbuds with 48 Hours ...")


def test_wrong_hit_does_not_take_a_stores_only_slot():
    hits = [
        {"url": "https://www.shopx.in/galaxy-s24-ultra/p/1", "title": "Samsung Galaxy S24 Ultra 5G (Titanium Black, 256GB)"},
        {"url": "https://www.shopx.in/galaxy-s24/p/2", "title": "Samsung Galaxy S24 5G (Onyx Black, 8GB RAM, 256GB Storage)"},
    ]
    picked = select_diverse_candidates(hits, "amazon.in", brand="Samsung", source_payload=S24)
    assert [h["url"] for h in picked] == ["https://www.shopx.in/galaxy-s24/p/2"]


def test_hit_that_names_no_model_number_is_dropped():
    from app.services.shopping_discovery import names_target_model
    assert not names_target_model(S24, "https://gst.karnataka.gov.in/Gst_overview.aspx", "GST overview")
    assert names_target_model(S24, "https://shop.in/samsung-galaxy-s24-5g/p/1", "Samsung Galaxy 5G phone")
    assert names_target_model(BOAT, "https://shop.in/p/1", "boAt Airdopes 141 TWS Earbuds")


def test_jsonld_full_schema_url_type_is_a_product():
    from app.services.universal_scraper import _flatten_jsonld_products
    item = {"@type": "http://schema.org/Product", "name": "Apple iPhone 16 | 128 GB | Black"}
    assert _flatten_jsonld_products([item]) == [item]


def test_tatacliq_page_reads_from_its_product_endpoint():
    from app.services.universal_scraper import build_tatacliq_api_url, parse_tatacliq_product_json
    url = "https://www.tatacliq.com/philips-bt3221-15-beard-trimmer/p-mp000000003192646"
    assert build_tatacliq_api_url(url).endswith("/productDetails/MP000000003192646?isPwa=true&isMDE=true&isDynamicVar=true")
    assert build_tatacliq_api_url("https://www.croma.com/x/p-mp000000003192646") is None
    data = {"status": "SUCCESS", "productTitle": "Philips Series 3000 BT3221/15 Beard Trimmer (Grey/Black)",
            "brandName": "Philips", "winningSellerPrice": {"value": 2277}, "mrpPrice": {"value": 2395},
            "productListingId": "MP000000003192646", "allOOStock": True, "winningSellerName": "TATA CLiQ"}
    p = parse_tatacliq_product_json(data, url)
    assert (p.listed_price, p.mrp, p.in_stock, p.sku, p.seller_name) == (2277.0, 2395.0, False, "MP000000003192646", "TATA CLiQ")
    assert parse_tatacliq_product_json({**data, "status": "FAILURE"}, url) is None


def test_json_fast_path_reads_raw_body(monkeypatch):
    from scrapling import fetchers
    from app.services import universal_scraper as us

    class Resp:
        status, text, html_content, headers = 200, "", "<html><body>wrapped</body></html>", {}
        body = b'{"product": {"title": "x"}}'
    monkeypatch.setattr(fetchers.Fetcher, "get", staticmethod(lambda *a, **k: Resp()))
    monkeypatch.setattr(us, "follow_checked", lambda fn, u: (fn(u), u))
    assert us._tier0_json_sync("https://shop.example.in/products/x.json") == (200, {"product": {"title": "x"}})
