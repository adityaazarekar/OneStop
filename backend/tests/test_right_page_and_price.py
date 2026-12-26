"""Taken from a live check of the Galaxy S26 (256 GB, Black) at each store on 2026-12-26."""
from __future__ import annotations

import json
from decimal import Decimal

import pytest

from app.discovery.store_adapters import active_direct_adapters, build_query_bundle, parse_poorvika_next_data, parse_samsung_buy_page
from app.matching.photos import PhotoMatch, with_photo
from app.schemas.extraction import ClientPayload, CompetitorQuote
from app.services.shopping_discovery import select_diverse_candidates
from app.services.universal_scraper import parse_html_to_payload, running_discount

PHONE = ClientPayload(retailer="croma", url="https://www.croma.com/x/p/321482", brand="SAMSUNG", listed_price=97999,
                      title="SAMSUNG Galaxy S26 5G (12GB RAM, 256GB, Black)",
                      variant_specs={"color": "Black", "ram_gb": 12, "storage_gb": 256})
RUNNING = [{"discountAmount": 5000, "startDate": "2020-01-01T00:00:00.000Z", "endDate": "2099-01-01T00:00:00.000Z"}]
OVER = [{"discountAmount": 5000, "startDate": "2020-01-01T00:00:00.000Z", "endDate": "2020-02-01T00:00:00.000Z"}]


def test_a_cut_short_title_does_not_hide_the_other_colour_in_the_address():
    base = "https://www.reliancedigital.in/product/samsung-galaxy-s26-5g-256-gb-12-gb-ram-with-ai-phone-"
    blue = {"url": base + "sky-blue-mobile-phone-mm3cor-9959787", "title": "Buy Samsung Galaxy S26 5G 256 GB, 12 GB RAM with AI Phone ...",
            "source": "serper", "_verdict": "same"}
    black = {"url": base + "black-mobile-phone-mm3con-9959772", "title": "Samsung Galaxy S26 5G 256 GB, 12 GB RAM with AI Phone, Black, Mobile Phone",
             "source": "store_search", "_verdict": "same"}
    for hits in ([blue, black], [black, blue]):
        got = select_diverse_candidates([dict(h) for h in hits], "croma.com", brand="Samsung", source_payload=PHONE, query=PHONE.title)
        assert [h["url"] for h in got] == [black["url"]]


def _next_data(page: dict) -> str:
    return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps({"props": {"pageProps": page}})}</script>'


def test_poorvika_price_is_the_one_shoppers_see():
    assert running_discount(RUNNING) == 5000 and running_discount(OVER) == Decimal(0) == running_discount(None) == running_discount([{}])
    doc = {"name": "Samsung Galaxy S26 5G ( Black, 12GB-256GB )", "slug": "s26", "special_price": 96799, "price": 102999, "availability": "In Stock"}
    for offers, price in ((RUNNING, 91799), (OVER, 96799), ([], 96799)):
        hits = parse_poorvika_next_data(_next_data({"data": {"results": [{"hits": [{"document": {**doc, "activation_offer": offers}}]}]}}))
        assert hits[0]["_payload"].listed_price == price
        ld = {"@context": "https://schema.org", "@type": "Product", "name": doc["name"], "offers": {
            "@type": "Offer", "price": 96799, "priceCurrency": "INR", "availability": "https://schema.org/InStock"}}
        page = f'<html><script type="application/ld+json">{json.dumps(ld)}</script>{_next_data({"pimData": {"activation_offer": offers}})}</html>'
        assert parse_html_to_payload(page, "https://www.poorvika.com/s26/p").listed_price == price


def test_samsung_page_gives_every_version_its_own_price():
    url = "https://www.samsung.com/in/smartphones/galaxy-s26/buy/?SM-S942BZKC"
    group = [{"@type": "ProductGroup", "hasVariant": [
        {"sku": "SM-S947BZKB", "name": "Galaxy S26+ 256 GB\uff5c12 GB Black"},  # not on sale: no price
        {"sku": "SM-S942BZKC", "name": "Galaxy S26 256 GB\uff5c12 GB Black", "image": "//images.samsung.com/b.jpg", "offers": {
            "url": url, "price": "97999", "priceCurrency": "INR", "availability": "https://schema.org/InStock"}}]}]
    hits = parse_samsung_buy_page(f'<script type="application/ld+json">{json.dumps(group)}</script>')
    p = hits[0]["_payload"]
    assert len(hits) == 1 and (p.title, p.listed_price, p.in_stock, p.url) == ("Samsung Galaxy S26 (12 GB RAM, 256 GB, Black)", 97999, True, url)
    assert "samsung_official" in {a.store_id for a in active_direct_adapters(build_query_bundle(PHONE))}


def test_a_banner_photo_does_not_change_the_colour_the_shop_states():
    quote = CompetitorQuote(retailer="bajaj", url="https://www.bajajfinserv.in/p/29185", listed_price=100939, store_bucket="exact_match",
                            title="Samsung Galaxy S26 5G 256 GB Storage black (12 GB RAM)", image_url="https://www.bajajfinserv.in/og_tag.png")
    match = PhotoMatch(False, "O", "blue", "black")
    assert match.verdict == "colour"
    assert with_photo(quote, match, "smartphone") == quote
    assert with_photo(quote.model_copy(update={"title": "Samsung Galaxy S26 Sky Blue"}), match, "smartphone").store_bucket == "variant_mismatch"


def test_a_long_title_with_the_model_number_is_among_the_judged():
    from app.services.shopping_discovery import _names_numbers

    model = "JBL Tune 770NC Bluetooth Headphone"
    assert _names_numbers("JBL Tune 770NC Wireless Over Ear ANC Headphones with Mic, Upto 70 Hrs Playtime", model) == 1
    assert _names_numbers("JBL Tune 770 NC", model) == 1
    assert _names_numbers("JBL Tune 720BT Bluetooth Headphone", model) == 0 == _names_numbers("Any title", "Wildcraft Backpack")


def test_a_link_that_names_our_colour_beats_a_search_link_that_does_not():
    src = ClientPayload(retailer="croma", url="https://www.croma.com/x/p/273406", title="JBL Tune 770NC Bluetooth Headphone (Black)",
                        brand="JBL", listed_price=5499, variant_specs={"color": "Black"})
    vague = {"url": "https://www.flipkart.com/jbl-tune-770nc/p/itmb90429d083410", "title": "JBL Tune 770NC Active Noise Cancelling", "source": "serper", "_verdict": "same"}
    ours = {"url": "https://www.flipkart.com/jbl-tune-770nc/p/itmdf5c83684df50", "title": "JBL Tune 770NC Active Noise Cancelling (Black)", "source": "store_search", "_verdict": "same"}
    got = select_diverse_candidates([vague, ours], "croma.com", brand="JBL", source_payload=src, query=src.title)
    assert [h["url"] for h in got] == [ours["url"]]


def test_two_ways_to_write_one_model_code_are_not_two_models():
    from app.matching.variant_comparison import compare_normalized_listings

    def item(title, code):
        return ClientPayload(retailer="x", url="https://x.in/p/1", title=title, brand="JBL", listed_price=5499,
                             variant_specs={"color": "Black", "page_model": code})

    def says_other(theirs):
        return any(c.startswith("Different model") for c in compare_normalized_listings(
            item("JBL Tune 770NC Bluetooth Headphone (Black)", "JBLT770NCBLK"), theirs).diff_chips)

    assert not says_other(item("JBL Tune 770NC, Most loved Over Ear Wireless Headphones, Black", "TUNE770NC"))
    assert says_other(item("JBL Tune 780NC Wireless Headphones, Black", "TUNE780NC"))
    assert says_other(item("JBL Live 770NC Wireless Headphones, Black", "LIVE770NC"))


def test_amazon_pharmacy_page_is_read_from_its_own_offer():
    html = """<script type="application/ld+json">{"@type": "Drug", "name": "Cetaphil Gentle Skin Cleanser 236ml", "image": ["https://m.media-amazon.com/a.jpg"],
      "brand": "Cetaphil", "offers": {"@type": "Offer", "asin": "B0HHJ48MLQ", "price": 695, "priceCurrency": "INR", "availability": "https://schema.org/InStock",
      "seller": {"name": "Pillbox Pharmacy"}, "priceSpecification": {"priceType": "https://schema.org/StrikethroughPrice", "price": 799}}}</script>"""
    p = parse_html_to_payload(html, "https://www.amazon.in/x/dp/B0HHJ48MLQ")
    assert (p.title, p.listed_price, p.in_stock) == ("Cetaphil Gentle Skin Cleanser 236ml", 695, True)
