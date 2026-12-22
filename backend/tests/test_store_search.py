"""Store-search channel: Fynd catalog items (Reliance Digital, JioMart) become hits with the store's own price. No network."""
import asyncio
import json

from app.discovery import store_search as ss
from app.services.shopping_discovery import select_diverse_candidates
from app.schemas.extraction import ClientPayload

# Shape copied from a live Reliance Digital search for "Sony WH-1000XM5" (2026-12-18), trimmed to the fields we read
XM5 = {"name": "Sony WH-1000XM5 Wireless Industry Leading Active Noise Cancelling Headphones, Black",
       "url": "/product/sony-wh-1000xm5-black-m6abcd-8810001/?utm_content=x&utm_medium=search",
       "slug": "sony-wh-1000xm5-black-m6abcd-8810001", "item_code": "493179246", "sellable": True,
       "brand": {"name": "Sony"}, "attributes": {"identifier": {"ean": ["4548736132610"]}},
       "price": {"effective": {"min": 25990, "max": 25990}, "marked": {"min": 34990, "max": 34990}}}
XM6 = {**XM5, "name": "Sony WH-1000XM6 The Best Wireless Noise Canceling Headphones, Black",
       "url": "/product/sony-wh-1000xm6-black-m7-8810002/", "item_code": "494749130",
       "price": {"effective": {"min": 36990}, "marked": {"min": 39990}}}
SOURCE = ClientPayload(retailer="amazon_in", url="https://www.amazon.in/dp/B09XS7JWHH", brand="Sony", listed_price=26990,
                       title="Sony WH-1000XM5 Wireless Noise Cancelling Headphones (Black)")


def test_fynd_item_becomes_hit_with_store_price():
    hits = ss.fynd_items_to_hits([XM5, {"name": "no price"}, "junk"], "https://www.reliancedigital.in")
    assert len(hits) == 1
    h = hits[0]
    assert h["url"] == "https://www.reliancedigital.in/product/sony-wh-1000xm5-black-m6abcd-8810001/"  # tracking dropped
    p = h["_payload"]
    assert (p.retailer, p.listed_price, p.mrp, p.in_stock, p.sku) == ("reliance_digital", 25990.0, 34990.0, True, "493179246")
    assert p.variant_specs["extraction_tier"] == ss.TIER


def test_reliance_search_page_state_is_read():
    state = {"productListingPage": {"productlists": {"items": [XM5]}}}
    html = f"<html><script>window.__INITIAL_STATE__={json.dumps(state)}</script></html>"
    assert ss.reliance_items_from_html(html) == [XM5]
    assert ss.reliance_items_from_html("<html>no state</html>") == []
    assert ss.reliance_items_from_html("<script>window.__INITIAL_STATE__={broken</script>") == []


def test_jiomart_is_not_searched_without_a_typed_pincode(monkeypatch):
    calls = []

    async def fake_get(url, headers=None):
        calls.append(url)
        return json.dumps({"items": [XM5]})

    monkeypatch.setattr(ss, "_get", fake_get)
    assert asyncio.run(ss.search_jiomart("sony wh-1000xm5", None)) == []
    assert calls == []
    hits = asyncio.run(ss.search_jiomart("sony wh-1000xm5", "400001"))
    assert hits and hits[0]["url"].startswith("https://www.jiomart.com/product/")


def test_one_failing_store_does_not_stop_the_others(monkeypatch):
    async def boom(q, pin):
        raise RuntimeError("store down")

    async def ok(q, pin):
        return ss.fynd_items_to_hits([XM5], "https://www.reliancedigital.in")

    monkeypatch.setattr(ss, "SEARCHERS", (boom, ok))
    assert len(asyncio.run(ss.search_stores("sony", "bad-pin"))) == 1


def test_store_picks_its_matching_item_not_the_next_model():
    hits = ss.fynd_items_to_hits([XM6, XM5], "https://www.reliancedigital.in")
    picked = select_diverse_candidates(hits, "amazon.in", brand="Sony", source_payload=SOURCE)
    assert [h["_payload"].sku for h in picked] == ["493179246"]


def test_barcode_is_validated_and_padded():
    from app.matching.normalize import normalize_gtin

    assert normalize_gtin("4548736132610") == "04548736132610"  # real Sony XM5 EAN
    assert normalize_gtin("195949036057") == normalize_gtin("0195949036057")  # UPC-12 == same EAN-13
    assert normalize_gtin("4548736132611") is None  # bad check digit
    assert normalize_gtin("0000000000000") is None
    assert normalize_gtin("ABC123") is None and normalize_gtin(None) is None


def test_store_listing_with_another_barcode_cannot_win():
    from app.matching.live_gate import gate_live_candidate

    src = SOURCE.model_copy(update={"variant_specs": {"gtin": "4548736132610"}})
    same = ss.fynd_items_to_hits([XM5], "https://www.reliancedigital.in")[0]["_payload"]
    other = same.model_copy(update={"variant_specs": {**same.variant_specs, "gtin": "4548736132627"}})
    assert gate_live_candidate(src, same, legacy_bucket="exact_match").bucket != "rejected"
    assert gate_live_candidate(src, other, legacy_bucket="exact_match").bucket == "unverified"
