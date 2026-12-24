"""Finding a product at other stores: reading each store's own search, and searching by the product's real name."""
import asyncio
import json

import pytest

from app.discovery import store_adapters as sa
from app.matching.live_gate import gate_live_candidate
from app.schemas.extraction import ClientPayload, ProductCard
from app.services import shopping_discovery as sd
from app.services.llm_parser import LLMParser


def _payload(title, **kw):
    return ClientPayload(**{"retailer": "croma", "url": "https://www.croma.com/x/p/1", "title": title, "listed_price": 1000.0, **kw})


def test_flipkart_prices_list_layout():
    value = {
        "titles": {"title": "Apple iPhone 17 (White, 256 GB)", "superTitle": "Apple"},
        "pricing": {"prices": [{"strikeOff": True, "value": 99900}, {"strikeOff": False, "value": 89100}]},
        "baseUrl": "/apple-iphone-17-white-256-gb/p/itm1?pid=MOB1", "availability": {"displayState": "IN_STOCK"},
    }
    state = {"pageDataV4": {"page": {"data": {"1": [{"widget": {"data": {"products": [{"productInfo": {"value": value}}]}}}]}}}}
    hits = sa.parse_flipkart_search_html("<script>window.__INITIAL_STATE__ = " + json.dumps(state) + ";</script>")
    assert [(h["_payload"].listed_price, h["_payload"].mrp) for h in hits] == [(89100.0, 99900.0)]


def test_amazon_brand_in_its_own_heading():
    html = (
        '<div data-component-type="s-search-result" data-asin="B0X"><h2><span>Apple</span></h2>'
        '<h2><span>iPhone 17 256 GB: White</span></h2>'
        '<span class="a-price"><span class="a-offscreen">₹89,900</span></span></div>'
    )
    assert sa.parse_amazon_search_html(html)[0]["title"] == "Apple iPhone 17 256 GB: White"


def test_croma_search_skips_delisted_and_leaves_stock_to_the_page():
    hits = sa.parse_croma_search_json({"products": [
        {"name": "Apple iPhone 17 (256GB, White)", "price": {"value": 94990.0}, "url": "/apple-iphone-17/p/324533"},
        {"name": "Old AC", "price": {"value": 0.01}, "url": "/old-ac/p/246777"},
    ]})
    assert [h["url"] for h in hits] == ["https://www.croma.com/apple-iphone-17/p/324533"]
    assert "_payload" not in hits[0]


def test_queries_drop_network_and_use_the_model_number():
    phone = sa.build_query_bundle(_payload("Nothing Phone 3a 5G (8GB RAM, 128GB, Black)", brand="Nothing", sku="314520"))
    assert phone.core_model == "Nothing Phone 3a" and phone.identifiers == ()
    assert [q.core_model for q in sa.query_variants(phone)] == ["Nothing Phone 3a", "Nothing Phone 3a 8GB 128GB Black"]
    ac = sa.build_query_bundle(_payload(
        "LG 1.5 Ton 5 Star Dual Inverter Split AC with 6 Step Fan Speed (2025 Model, Copper Condensor, US-Q19FWZE.ANLG)",
        brand="LG", variant_specs={"model_codes": ["q19fwze"]},
    ))
    assert sa.query_variants(ac)[0].core_model == "LG US-Q19FWZE"


@pytest.mark.parametrize("name,text,expected", [
    ("Max Ninja 61", "ZEBRONICS MAX NINJA 61 Mechanical Keyboard", True),
    ("Max Ninja 61", "Zebronics Mechanical Keyboard, 61 Keys", False),
    ("WH-1000XM5", "Sony WH1000XM5 headphones", True),
    ("Galaxy S26 Ultra", "Samsung Galaxy S26 5G", False),
    (None, "anything", None),
])
def test_names_card(name, text, expected):
    assert sd.names_card(ProductCard(model_name=name), text) is expected


@pytest.mark.asyncio
async def test_card_keeps_only_words_from_the_title_and_is_asked_once(monkeypatch):
    parser = LLMParser.__new__(LLMParser)
    parser._redis, parser._client = None, object()
    calls = []

    async def reply(prompt, schema, **_):
        calls.append(prompt)
        await asyncio.sleep(0)
        return ProductCard(brand="Zebronics", model_name="Max Ninja 61", model_number="ZEB-9000")

    monkeypatch.setattr(parser, "_call", reply)
    title = "Zebronics Mechanical Keyboard, 61 Keys (Max Ninja 61, Black)"
    a, b = await asyncio.gather(parser.product_card(title), parser.product_card(title))
    assert len(calls) == 1 and a == b
    assert (a.model_name, a.model_number) == ("Max Ninja 61", None)


@pytest.mark.asyncio
async def test_searches_again_by_name_and_shows_it_without_winning(monkeypatch):
    title = "Zebronics Mechanical Keyboard, Silent Red Switches (Max Ninja 61, Black)"
    src = _payload(title, retailer="amazon_in", url="https://www.amazon.in/dp/B0A", brand="Zebronics", variant_specs={"color": "Black", "condition": "new"})
    asked = []

    class Parser:
        async def product_card(self, _):
            return ProductCard(brand="Zebronics", model_name="Max Ninja 61")

        async def judge_listings(self, *_):
            return None

    async def parser():
        return Parser()

    async def adapters(payload, *, qb=None, on_hits=None, **_):
        asked.append(qb.core_model if qb else "")
        if qb:
            for dom, t in (("flipkart.com", "Zebronics Max Ninja 61 Mechanical Keyboard (Black)"),
                           ("croma.com", "Zebronics Mechanical Keyboard Silent Red Switches (Black)")):
                on_hits([sa._make_hit(_payload(t, retailer=dom.split(".")[0], url=f"https://www.{dom}/z/p/itm1", brand="Zebronics", variant_specs={"color": "Black"}))])
        return sa.build_query_bundle(payload), [], {}

    async def none(*_, **__):
        return []

    monkeypatch.setattr(sd, "get_llm_parser", parser)
    monkeypatch.setattr(sd, "run_direct_store_adapters", adapters)
    monkeypatch.setattr(sd, "_query_searxng", none)
    monkeypatch.setattr(sd, "_query_serper_organic", none)
    res = await sd.discover_stores(src, redis_client=None)
    assert "Zebronics Max Ninja 61" in asked
    got = {q.retailer: q.store_bucket for q in res.quotes}
    assert got.get("flipkart") == "unverified"  # found and shown, never the winner
    assert got.get("croma") != "exact_match"


@pytest.mark.parametrize("url,bucket", [
    ("https://www.poorvika.com/apple-iphone-17-white/p", "exact_match"),
    ("https://www.poorvika.com/refurbished-apple-iphone-17-white/p", "unverified"),
    ("https://www.somephoneshop.in/apple-iphone-17-white", "unverified"),
])
def test_condition_is_assumed_new_only_at_established_stores(url, bucket):
    specs = {"storage_gb": 256, "color": "White"}
    src = _payload("Apple iPhone 17 (256GB, White)", brand="Apple", variant_specs={**specs, "condition": "new"})
    cand = _payload("Apple iPhone 17 ( White, 256GB )", url=url, brand="Apple", variant_specs=specs)
    assert gate_live_candidate(src, cand, legacy_bucket="exact_match").bucket == bucket


@pytest.mark.parametrize("other,same", [
    ("Nothing Phone (3a Lite) (Black, 128 GB) (8 GB RAM)", False),
    ("Nothing Phone (3a) Lite 5G ( Black, 8GB-128GB )", False),
    ("Nothing Phone (3a) (Black, 128 GB) (8 GB RAM)", True),
])
def test_a_sibling_named_after_a_lettered_number_is_another_phone(other, same):
    from app.services.product_matcher import classify_store_candidate

    specs = {"ram_gb": 8, "storage_gb": 128, "color": "Black"}
    d = classify_store_candidate("Nothing Phone 3a 5G (8GB RAM, 128GB, Black)", other, target_brand="Nothing",
                                 target_specs=specs, candidate_specs=specs, candidate_price=24999.0, retailer_key="amazon_in")
    assert (d.bucket == "exact_match") is same


@pytest.mark.parametrize("title,different", [
    ("LG US-Q19FWZE 1.5 Ton 5 Star AI+ Convertible 6-in-1 Dual Inverter Split AC", False),
    ("LG US-Q19HNZE 1.5 Ton 5 Star AI+ Convertible 6-in-1 Dual Inverter Split AC", True),
])
def test_the_same_factory_code_is_not_a_different_model(title, different):
    from app.matching.variant_comparison import compare_normalized_listings

    src = _payload("LG 1.5 Ton 5 Star Dual Inverter Split AC with 6 Step Fan Speed (2025 Model, US-Q19FWZE.ANLG)", brand="LG")
    chips = compare_normalized_listings(src, _payload(title, brand="LG")).diff_chips
    assert any(c.startswith("Different model") for c in chips) is different
