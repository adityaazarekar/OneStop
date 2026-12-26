"""Every version a page sells is read, and the shopper's own is judged. Modelled on five real shops of one mouse:
R1 S, R1 SE+, R1 Nearlink, R1 and R1 Pro, each in black and white."""
import html
import json

import pytest

from app.api.v1.routes import _name_in_address
from app.discovery.variant_switch import pick_variant
from app.discovery.versions import apply, choose, other_version, same_series, versions_from, versions_in
from app.matching import photos
from app.matching.variant_comparison import compare_normalized_listings
from app.schemas.extraction import ClientPayload, CompetitorQuote
from app.services.shopping_discovery import line_of_maker
from app.services.universal_scraper import parse_shopify_product_json, parse_woocommerce_store_api_json

URL = "https://shop.in/products/r1-series"
PRICES = {"R1 S": 1945, "R1 SE+": 2745, "R1": 3195, "R1 Pro": 4395}


def shopify(paise: bool = True) -> dict:
    rows = [{"id": 100 + i, "title": f"{m} / {c}", "option1": m, "option2": c, "price": p * 100 if paise else f"{p}.00", "compare_at_price": None,
             "available": (m, c) != ("R1 Pro", "Black"), "featured_image": {"src": f"//cdn/R1_{c}.webp"}}
            for i, (m, c, p) in enumerate((m, c, p) for m, p in PRICES.items() for c in ("White", "Black"))]
    return {"title": "ATK VXE R1 Series Wireless Gaming Mouse", "handle": "r1-series", "vendor": "ATK", "variants": rows, "images": ["//cdn/R1_White.webp"],
            "options": [{"name": "Series", "values": list(PRICES)}, {"name": "Color", "values": ["White", "Black"]}]}


def shopper(title: str, **specs) -> ClientPayload:
    return ClientPayload(retailer="amazon_in", url="https://www.amazon.in/dp/B0FN7JQKFR", title=title, brand="ATK", listed_price=4399, variant_specs=specs)


@pytest.mark.parametrize("title,specs,version,price,stock", [
    ("ATK R1", {"color": "Black"}, "R1 / Black", 3195, True),
    ("ATK VXE Dragonfly R1SE+ Mouse White", {}, "R1 SE+ / White", 2745, True),
    ("ATK R1 Pro Wireless", {"color": "Black"}, "R1 Pro / Black", 4395, False),
])
def test_the_shoppers_version_is_judged_not_the_cheapest(title, specs, version, price, stock):
    page = parse_shopify_product_json(shopify(), URL)
    assert page.listed_price == 1945  # what the page opens on
    mine = apply(page, choose(shopper(title, **specs), page.variant_specs["versions"]["list"]))
    assert (mine.listed_price, mine.in_stock, mine.title) == (price, stock, f"ATK VXE R1 Series Wireless Gaming Mouse ({version})")
    assert "variant=" in mine.url and mine.image_url == f"https://cdn/R1_{version.split(' / ')[1]}.webp"


def test_what_is_not_sold_or_not_settled_is_said_and_never_guessed():
    sold = parse_shopify_product_json(shopify(), URL).variant_specs["versions"]["list"]
    assert choose(shopper("ATK R1", color="Red"), sold).missing == ["Red"]
    assert choose(shopper("ATK R1 Pro Max", color="Black"), sold).version is None
    assert choose(shopper("ATK Gaming Mouse", color="Black"), sold).open == ["Series"]
    slugs = versions_from({"variations": [{"variation_id": i, "display_price": p, "is_in_stock": True, "attributes": {"attribute_pa_model": m}}
                                          for i, (m, p) in enumerate({"r1": 3199, "r1se": 2399, "r1-pro": 4350}.items())]}, URL, 2399)
    assert choose(shopper("ATK R1 SE+"), slugs).open == ["model"]  # "r1se" may be it; the R1 is not
    assert choose(shopper("ATK R1"), slugs).version["url"].endswith("?attribute_pa_model=r1")


def test_versions_are_found_however_a_page_carries_them():
    woo = [{"variation_id": 7 + i, "display_price": p, "is_in_stock": s, "attributes": {"attribute_pa_mouse-model": m, "attribute_pa_mouse-colour": c}}
           for i, (m, c, p, s) in enumerate([("r1-s", "r1-black", 1799, True), ("r1", "r1-black", 3199, True), ("r1", "r1-white", 3199, False)])]
    page = f'<form data-product_variations="{html.escape(json.dumps(woo))}"></form>'
    mine = choose(shopper("ATK R1", color="Black"), versions_in(page, "https://shop.in/shop/r1/", 1799))
    assert mine.version["price"] == 3199 and list(mine.settled.values()) == ["R1", "Black"]
    # Loaded by the page itself; no option names, only "R1 / Black"
    loaded = {"productVariants": [{"id": str(i), "title": t, "price": {"amount": p}, "product": {"title": "VXE R1"}} for i, (t, p) in enumerate({"R1 S / Black": 1849.99, "R1 / Black": 3199.99}.items())]}
    page = f'<script type="application/json">{json.dumps(loaded)}</script>'
    assert choose(shopper("ATK R1", color="Black"), versions_in(page, "https://shop.in/x", 1849.99)).version["price"] == 3199.99
    # Other products on the page are not versions of this one
    others = {"variants": [{"id": 1, "title": "Mouse A / Red", "price": 10}, {"id": 2, "title": "Mouse B / Red", "price": 20}]}
    assert versions_in(f'<script type="application/json">{json.dumps(others)}</script>', "https://shop.in/x", 1849.99) == []


def test_a_woocommerce_answer_with_only_the_lowest_price_is_not_used():
    assert parse_woocommerce_store_api_json([{"name": "R1", "prices": {"price": "179900"}, "variations": [{"id": 1}]}], URL) is None


def test_named_options_pick_the_page_to_open():
    options = [{"url": f"https://www.amazon.in/dp/{n}", "label": m, "options": {"style_name": m}} for n, m in (("A", "R1 SE+"), ("B", "R1 Pro"), ("C", "R1"))]
    assert pick_variant(shopper("ATK R1 Wireless Mouse"), "https://www.amazon.in/dp/X", "ATK R1 S", options).endswith("/C")


def test_a_photo_does_not_settle_which_model_a_gadget_is():
    doubt = CompetitorQuote(retailer="flipkart", url="https://www.flipkart.com/p/itm1", title="VXE R1 Nearlink", listed_price=2998, match_score=80,
                            store_bucket="unverified", variant_diff_badges=["Name differs, check it is the same"])
    same = photos.PhotoMatch(same_photo=True)
    assert photos.with_photo(doubt, same, "electronics").store_bucket == "unverified"
    assert photos.with_photo(doubt.model_copy(update={"match_reasons": ["picked_version"]}), same, "electronics").store_bucket == "exact_match"
    white = doubt.model_copy(update={"variant_diff_badges": ["White instead of Black"], "store_bucket": "variant_mismatch"})
    assert photos.with_photo(white, same, "fashion").store_bucket == "variant_mismatch"


def test_a_makers_own_line_is_known_from_other_shops():
    hits = [{"url": f"https://{d}/p", "title": "ATK VXE R1 Series"} for d in ("a.in", "b.in")]
    assert line_of_maker("VXE Dragonfly R1", "ATK", hits)
    assert not line_of_maker("VXE Dragonfly R1", "ATK", hits[:1]) and not line_of_maker("Logitech G304", "ATK", hits)


def test_a_short_saved_name_is_completed_from_the_shops_address():
    class Row:
        brand, model_name, retailer, listing_url = "ATK", "R1", "amazon_in", "https://www.amazon.in/ATK-Dragonfly-R1-Wireless-Gaming/dp/B0FN7JQKFR/"
    assert _name_in_address(Row, [Row]) == {"page_title": "ATK Dragonfly R1 Wireless Gaming", "page_title_store": "amazon_in"}


def test_one_shops_list_explains_another_shops_title():
    full, short = ["R1 S", "R1 SE+", "R1 Nearlink", "R1", "R1 Pro"], ["R1 S", "R1 SE+", "R1", "R1 Pro"]
    assert other_version("ATK Dragonfly R1 Wireless", "VXE R1 Nearlink Ambidextrous Mouse", [short, full]) == "R1 Nearlink"
    assert other_version("ATK VXE R1 Nearlink Mouse", "ATK VXE R1 Series (R1 / Black)", [short, full]) == "R1"
    assert other_version("ATK Dragonfly R1 Wireless", "ATK VXE R1 Series (R1 / Black)", [short, full]) == ""
    pages = [("ATK VXE Dragonfly R1 Series Mouse", [full]), ("ATK VXE R1 Series", [short])]
    assert same_series("ATK VXE R1 Series", [short], "ATK Dragonfly R1", pages)
    assert not same_series("ATK VXE R1 Series", [["R1", "R2"]], "ATK Dragonfly R1", pages)
    assert not same_series("ATK VXE R1 Series", [short], "ATK Dragonfly R1", pages[1:])


def test_one_size_has_many_spellings_and_a_single_colour_still_counts():
    def shoe(title, **specs):
        return ClientPayload(retailer="shop_in", url="https://shop.in/p/1", title=title, brand="Bacca Bucci", variant_specs=specs)

    mine = shoe("Bacca Bucci Ironman Running Shoes", size="10 UK", color="White")
    assert not [c for c in compare_normalized_listings(mine, shoe("Bacca Bucci Ironman Running Shoes", size="UK-10", color="White")).diff_chips if "Size" in c]
    assert "Size UK-9 instead of 10 UK" in compare_normalized_listings(mine, shoe("Bacca Bucci Ironman Running Shoes", size="UK-9", color="White")).diff_chips
    sold = [{"options": {"Color": "BLUE", "Size": s}, "price": 2199, "in_stock": True, "url": "https://shop.in/p/1"} for s in ("UK-09", "UK-10")]
    assert choose(mine, sold).missing == ["White"]
    blue = choose(shoe("Bacca Bucci Ironman Running Shoes", size="10 UK", color="Blue"), sold)
    assert blue.version["options"]["Size"] == "UK-10" and not blue.missing
