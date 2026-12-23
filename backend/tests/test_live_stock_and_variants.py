"""Stock comes from the product page and the store's own pincode check; the search index alone proves nothing.
Response shapes were saved from Reliance Digital, Vijay Sales and Amazon on 2026-12-23."""
import asyncio
import html
import json

import pytest

from app.discovery.availability import Availability, read_reliance, read_vijaysales
from app.discovery.variant_switch import pick_variant, variant_options
from app.fetch.adapters import extract_tier_b_adapter
from app.matching.live_gate import gate_live_candidate
from app.matching.normalize import parse_ram_and_storage
from app.matching.spec_builder import build_variant_spec
from app.schemas.extraction import ClientPayload
from app.discovery.store_adapters import build_query_bundle
from app.services import shopping_discovery as sd
from app.services.product_matcher import classify_store_candidate, extract_variant_specs_from_title
from app.services.universal_scraper import is_blocked_non_retailer_domain


def _reliance(kind, store=True):
    return {"data": {"articles": [{"article_id": "494743138", "available_at_rrl_store": store, "error": {"type": kind},
                                   "promise": {"formatted": {"max": "25 Dec, Friday"}}}]}}


def test_reliance_pincode_answer():
    yes = read_reliance(_reliance(None), "494743138", "411027")
    assert yes == Availability(True, "In stock for 411027", "By 25 Dec, Friday")
    no = read_reliance(_reliance("OutOfStockError"), "494743138", "411027")
    assert not no.buyable and "411027" in no.note and "nearby stores" in no.note


@pytest.mark.parametrize("data", [None, {}, {"data": None}, {"data": {"articles": []}}, _reliance("SomethingNew")])
def test_an_unknown_answer_is_not_a_guess(data):
    assert read_reliance(data, "494743138", "411027") is None
    assert read_vijaysales(data, "252437", "411027") is None


def test_vijaysales_pincode_answer():
    def say(**k):
        return read_vijaysales({"data": {"252437": k}}, "252437", "411027")

    assert say(isServiceable=True).buyable
    assert say(isServiceable=False, storePickupList=[]).note == "Not available for 411027"
    assert say(isServiceable=False, storePickupList=["x"]).note.startswith("Store pickup only")


def _p(title="Samsung Galaxy S26 Plus 5G (Black, 12GB RAM, 512GB Storage)", url="https://www.vijaysales.com/p/P1/2/x", **k):
    return ClientPayload(**{"retailer": "vijaysales", "url": url, "title": title, "brand": "Samsung", "listed_price": 139999,
                            "variant_specs": extract_variant_specs_from_title(title), **k})


def test_page_and_pincode_overrule_the_search_index():
    listed = _p(in_stock=True)
    got, sure, _ = sd._with_live_stock(listed, _p(in_stock=False, listed_price=137999), None, from_search=True)
    assert (got.in_stock, got.listed_price, sure) == (False, 137999, True)
    got, sure, note = sd._with_live_stock(listed, _p(), Availability(False, "Not available for 411027"), from_search=True)
    assert (got.in_stock, sure, note) == (False, True, "Not available for 411027")
    got, _, _ = sd._with_live_stock(listed, _p(in_stock=False), Availability(True, "In stock"), from_search=True)
    assert got.in_stock is False  # they disagree: never claim it can be bought
    got, sure, note = sd._with_live_stock(listed, None, None, from_search=True)
    assert got.in_stock and not sure and "not confirmed" in note


AMAZON = '<script>{"dimensionValuesDisplayData" : %s}</script>' % json.dumps({
    "B0GL867NV5": ["Cobalt Violet", "12GB + 512GB"], "B0GL8J486T": ["Black", "12GB + 512GB"], "B0GL000256": ["Black", "12GB + 256GB"]})
VIJAY = '<div data-variants="%s"></div>' % html.escape(json.dumps([
    {"sku": s, "name": f"Samsung Galaxy S26 Plus 5G (12GB RAM, {g}GB Storage) Exynos 2600 | {c}"}
    for s, g, c in (("252435", 256, "Black"), ("252436", 256, "Cobalt Violet"), ("252437", 512, "Black"))]))
BRAND = '<div class="product-swatches"><a href="/p/shoe?color=red" title="Red"></a><a href="/p/shoe?color=black" title="Black"></a></div>'


def test_opens_the_shoppers_variant_not_the_one_shown():
    want = _p()
    az = variant_options(AMAZON, "https://www.amazon.in/dp/B0GL000256")
    assert pick_variant(want, "https://www.amazon.in/dp/B0GL000256", "Galaxy S26 Plus (Black, 12GB RAM, 256GB Storage)", az) \
        == "https://www.amazon.in/dp/B0GL8J486T"
    here = "https://www.vijaysales.com/p/P252437/252435/samsung"
    vs = variant_options(VIJAY, here)
    assert pick_variant(want, here, "Samsung Galaxy S26 Plus 5G (12GB RAM, 256GB Storage) | Black", vs) \
        == "https://www.vijaysales.com/p/P252437/252437/samsung-galaxy-s26-plus-5g-12gb-ram-512gb-storage-exynos-2600-black"
    shoe = _p("Nike Revolution 7 (Black)", "https://www.nike.in/p/x", brand="Nike", variant_specs={"color": "Black"})
    links = variant_options(BRAND, "https://www.shop.in/p/shoe?color=red")
    assert [o["label"] for o in links] == ["Black"]
    assert pick_variant(shoe, "https://www.shop.in/p/shoe?color=red", "Nike Revolution 7 (Red)", links).endswith("color=black")


def test_no_matching_option_means_no_switch():
    vs = variant_options(VIJAY, "https://www.vijaysales.com/p/P252437/252437/x")
    green = _p("Samsung Galaxy S26 Plus 5G (Green, 12GB RAM, 1TB Storage)")
    assert pick_variant(green, "https://www.vijaysales.com/p/P252437/252437/x", "Samsung Galaxy S26 Plus", vs) is None
    assert variant_options('<a class="swatch" href="https://evil.example/p/1" title="Black"></a>', "https://www.shop.in/p/1") == []


def test_discovery_switches_variant_and_reports_pincode_stock(monkeypatch):
    import asyncio

    src = _p(url="https://www.amazon.in/dp/B0GL8J486T", retailer="amazon_in", listed_price=99999, pincode="411027")
    wrong, right = "https://www.vijaysales.com/p/P252437/252435/a", None
    opts = variant_options(VIJAY, wrong)
    right = next(o["url"] for o in opts if "/252437/" in o["url"])
    t = "Samsung Galaxy S26 Plus 5G (12GB RAM, {}GB Storage) | Black"
    first = _p(t.format(256), wrong, listed_price=119999)
    first.variant_specs["variant_options"] = opts
    pages = {wrong: first, right: _p(t.format(512), right)}
    seen = []

    async def extract(url, **_):
        seen.append(url)
        return pages[url], "tier1_http"

    async def hits(*_, **__):
        return [{"url": wrong, "title": t.format(256), "snippet": "", "source": "searxng"}]

    async def none(*_, **__):
        return []

    async def no_redis():
        return None

    async def stock(url, sku, pincode):
        return Availability(False, f"Not available for {pincode}") if url == right else None

    monkeypatch.setattr(sd, "_query_searxng", hits)
    monkeypatch.setattr(sd, "_query_serper_organic", none)
    monkeypatch.setattr(sd, "_extract_store_page", extract)
    monkeypatch.setattr(sd, "_get_redis", no_redis)
    monkeypatch.setattr(sd, "check_availability", stock)
    res = asyncio.run(sd.discover_stores(src))
    q = next(q for q in res.quotes if q.retailer == "vijaysales")
    assert seen == [wrong, right]
    assert (q.url, q.listed_price, q.in_stock, q.stock_note) == (right, 139999, False, "Not available for 411027")
    assert q.variant_diff_badges == [] and q.store_bucket in ("exact_match", "lesser_known_store")


def test_flipkart_links_name_the_other_variants():
    page = """<a href="/samsung-galaxy-s26-5g-iwit-black-512-gb/p/itm9?pid=AAA&lid=1"></a>
    <a href="/samsung-galaxy-s26-5g-black-256-gb/p/itm8?pid=BBB">256 GB Out of stock</a>
    <a href="/samsung-galaxy-a57-black-256-gb/p/itm7?pid=CCC">similar</a>"""
    found = variant_options(page, "https://www.flipkart.com/samsung-galaxy-s26-5g-black-256-gb/p/itm8?pid=BBB")
    assert [o["label"] for o in found] == ["samsung galaxy s26 5g iwit black 512 gb"]


def test_a_price_in_another_currency_is_not_a_price():
    from app.services.shopping_discovery import _plausible

    assert not _plausible(869.99, 99999, slack=2.5)
    assert _plausible(139999, 99999) and _plausible(None, 99999) and _plausible(60000, 99999)


def test_gaps_are_filled_from_the_opened_page_but_never_overwritten(monkeypatch):
    shown = _p("Samsung Galaxy S26+ 5G (Black, 512 GB) (12 GB RAM)", variant_specs={"ram_gb": 12, "storage_gb": 512})

    async def extract(url, **_):
        return shown, "tier1_http"

    monkeypatch.setattr(sd, "_extract_store_page", extract)
    mine = _p("Samsung Galaxy S26+ 5G (Black, 512 GB)", variant_specs={"storage_gb": 512, "color": "Black"})
    asyncio.run(sd._fill_missing_specs(mine, None))
    assert mine.variant_specs["ram_gb"] == 12
    other = _p("Samsung Galaxy S26+ 5G (Black, 256 GB)", variant_specs={"storage_gb": 256})
    asyncio.run(sd._fill_missing_specs(other, None))
    assert "ram_gb" not in other.variant_specs  # the server saw another version


def test_plus_sign_is_spelled_out_for_store_searches():
    assert build_query_bundle(_p("Samsung Galaxy S26+ 5G (Black, 512 GB)")).core_model.endswith("S26 Plus")


@pytest.mark.parametrize("title,price,ok", [
    ("Apple 2022 MacBook Air Laptop with M2 chip: 34.46 cm (13.6-inch), 16GB RAM, 256GB SSD Storage; Midnight", 89990, True),
    ("Apple MacBook Air M2 Chip (16GB RAM, 256GB SSD, 13.6 Inch, Midnight)", 85900, True),
    ("Apple MacBook Pro M2 13 inch 16GB 256GB", 99900, False),
    ("Apple Mac mini M2 (16GB, 256GB)", 59900, False),
    ("Apple MacBook Air 13.6 inch Laptop Battery", 6500, False),
])
def test_an_extra_noun_does_not_make_it_another_product(title, price, ok):
    mine = "Apple MacBook Air (13.6 inch, M2, 16GB, 256GB, macOS Sequoia, Midnight)"
    assert classify_store_candidate(mine, title, candidate_price=price, reference_median_price=85900).accepted is ok


def test_a_pre_owned_unit_never_passes_as_new():
    mine = _p("Apple iPhone 15 128GB Black", brand="Apple")
    for title in ("iPhone 15 - 128GB - Black - Pre-owned", "Apple iPhone 15 (Used) 128GB Black"):
        got = gate_live_candidate(mine, _p(title, "https://maplestore.in/products/x", brand="Apple"), legacy_bucket="exact_match")
        assert (got.bucket, got.badges) == ("unverified", ["Pre-owned, not new"])


def test_a_used_goods_seller_is_labelled_even_when_its_title_is_not():
    mine = _p("Apple iPhone 15 128GB Black", brand="Apple")
    got = gate_live_candidate(mine, _p(mine.title, "https://www.cashify.in/buy-refurbished", brand="Apple"), legacy_bucket="exact_match")
    assert (got.bucket, got.badges) == ("unverified", ["Pre-owned, not new"])


def test_a_display_unit_is_not_new():
    spec = build_variant_spec(_p("Store Display Unit - Asus Vivobook Go 14 Laptop (8GB RAM/512GB SSD)", brand="Asus"))
    assert spec.attrs["condition"].norm == "open_box"


def test_a_model_number_is_not_memory():
    assert "ram" not in parse_ram_and_storage("Apple iPhone 15 | 128GB | Black")
    assert parse_ram_and_storage("Redmi Note 14 8/256GB")["ram"].norm == "8 GB"


def test_title_with_an_inch_mark_beats_the_popup_heading():
    page = """<h1>Add to your order</h1><span id="productTitle">ASUS Vivobook Go 14, 14&quot; FHD &amp; Backlit</span>"""
    got = extract_tier_b_adapter(page, "https://www.amazon.in/dp/B0H5C8LRZQ")
    assert got.title.value == 'ASUS Vivobook Go 14, 14" FHD & Backlit'


def test_wholesale_directories_are_not_stores():
    assert is_blocked_non_retailer_domain("https://www.indiamart.com/proddetail/x-1.html")
