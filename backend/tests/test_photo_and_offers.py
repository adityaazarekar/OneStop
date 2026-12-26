"""Photo comparison, colour words inside product names, comparison sites, and offers kept per shop."""
import io

import pytest
from PIL import Image, ImageDraw

from app.api.v1.routes import _remember_page
from app.discovery import google
from app.discovery.gift_cards import store_key
from app.matching import photos
from app.matching.live_gate import shopper_specs
from app.matching.model_codes import colour_is_only_a_name
from app.matching.photos import PhotoMatch, with_photo
from app.matching.spec_builder import build_variant_spec
from app.matching.variant_comparison import _extract_marketing_colour
from app.schemas.extraction import ClientPayload, CompetitorQuote, PhotoVerdicts


def shirt(colour: str, *, size: int = 600, margin: int = 40, print_at: int = 200) -> bytes:
    """A shirt with a print on a white page. The same drawing in another size or with other margins is the same photo."""
    img = Image.new("RGB", (600, 600), "white")
    d = ImageDraw.Draw(img)
    d.polygon([(150, 60), (450, 60), (580, 200), (500, 260), (460, 220), (460, 560), (140, 560), (140, 220), (100, 260), (20, 200)], fill=colour)
    d.rectangle([print_at, 200, print_at + 180, 280], fill="#8a5a3c")
    page = Image.new("RGB", (size, size), "white")
    page.paste(img.resize((size - 2 * margin, size - 2 * margin)), (margin, margin))
    out = io.BytesIO()
    page.save(out, "JPEG", quality=80)
    return out.getvalue()


def test_the_same_photo_is_found_in_another_size_and_never_in_another_colour():
    ours = photos._thumbnail(shirt("#101010"))
    assert photos._identical(ours, photos._thumbnail(shirt("#101010", size=300, margin=5)))
    assert not photos._identical(ours, photos._thumbnail(shirt("#c9d3e6")))


@pytest.mark.asyncio
async def test_only_photos_that_differ_are_sent_to_the_model(monkeypatch):
    shown = {"https://a/ours.jpg": "#101010", "https://a/copy.jpg": "#101010", "https://a/blue.jpg": "#c9d3e6"}
    asked = []

    async def load(url):
        return photos._thumbnail(shirt(shown[url])) if url in shown else None

    class Model:
        async def compare_photos(self, title, pictures):
            asked.append(len(pictures))
            return PhotoVerdicts.model_validate({"0": {"c": "black"}, "1": {"d": "S", "c": "light blue"}})

    async def parser():
        return Model()

    monkeypatch.setattr(photos, "load", load)
    monkeypatch.setattr("app.services.llm_parser.get_llm_parser", parser)
    got = await photos.compare("https://a/ours.jpg", ["https://a/copy.jpg", "https://a/blue.jpg", "https://a/gone.jpg"], "Nike tee")
    assert asked == [2]
    assert got["https://a/copy.jpg"].verdict == "same" and got["https://a/blue.jpg"].verdict == "colour"
    assert "https://a/gone.jpg" not in got


def quote(**kw) -> CompetitorQuote:
    return CompetitorQuote(**{"retailer": "ajio", "url": "https://www.ajio.com/p/1", "title": "Nike Tee", "listed_price": 979, "match_score": 80, "store_bucket": "unverified", **kw})


def test_a_photo_settles_name_and_colour_but_never_size_or_price():
    same = PhotoMatch(same_photo=True)
    settled = with_photo(quote(variant_diff_badges=["Name differs, check it is the same", "Colour not confirmed: white vs Cream"]), same, "fashion")
    assert settled.store_bucket == "exact_match" and settled.variant_diff_badges == [] and "photo_match" in settled.match_reasons
    assert with_photo(quote(variant_diff_badges=["Size UK 7 instead of 8 UK"], store_bucket="variant_mismatch"), same, "fashion").store_bucket == "variant_mismatch"
    assert with_photo(quote(variant_diff_badges=["Used instead of New"], store_bucket="variant_mismatch"), same, "fashion").store_bucket == "variant_mismatch"
    assert with_photo(quote(price_unconfirmed=True), same, "fashion").store_bucket == "unverified"
    white = with_photo(quote(store_bucket="exact_match"), PhotoMatch(design="S", colour="white", our_colour="black"), "fashion")
    assert white.store_bucket == "variant_mismatch" and white.variant_diff_badges == ["White, not black"]
    untouched = quote()
    assert with_photo(untouched, None, "fashion") == untouched and with_photo(untouched, PhotoMatch(), "fashion") == untouched
    assert with_photo(untouched, PhotoMatch(design="D"), "electronics") == untouched  # a phone photographed from the back


@pytest.mark.parametrize("title,colour", [
    ("Nike Ice Cream Sandwich Tee", None), ("Tetley Green Tea Lemon 100 Bags", None), ("Nivea Soft Face Cream 200 ml", None),
    ("Nike Black Cotton T-Shirt", "Black"), ("Zara Cream Knit Sweater", "Cream"), ("Nike Ice Cream Tee, White", "White"),
])
def test_a_colour_word_inside_a_name_is_no_colour(title, colour):
    assert _extract_marketing_colour(title) == colour
    found = build_variant_spec(ClientPayload(retailer="myntra", url="https://www.myntra.com/a/1/buy", title=title)).attrs.get("color")
    assert (found.raw if found else None) == colour


def test_a_colour_saved_from_a_name_is_dropped():
    assert colour_is_only_a_name("Nike Ice Cream Sandwich Tee", "Cream")
    assert not colour_is_only_a_name("Nike Ice Cream Sandwich Tee", "Black")  # stated elsewhere on the page
    assert shopper_specs({"color": "Cream"}, "Nike Ice Cream Sandwich Tee") == {}
    picked = {"color": "Cream", "selected_attrs": {"color": {"value": "Cream"}}}
    assert shopper_specs(picked, "Nike Ice Cream Sandwich Tee") == picked


def test_a_size_nobody_chose_is_no_doubt_for_clothes_but_stays_one_for_a_tv():
    empty = {"selected_attrs": {"size": {"value": None, "source": "unknown"}}}
    assert shopper_specs(empty, "Nike Ice Cream Sandwich Tee") == {"selected_attrs": {}}
    assert shopper_specs(empty, "Sony Bravia 3 4K Google TV") == empty


def test_a_page_that_opens_on_another_colour_is_a_doubt_only():
    page = quote(image_url="https://a/1.jpg", store_bucket="exact_match", title="Bacca Bucci Ironman Running Shoes")
    seen = with_photo(page, PhotoMatch(design="S", colour="blue", our_colour="white"), "fashion")
    assert seen.store_bucket == "unverified" and seen.variant_diff_badges == ["Photo shows blue"]


@pytest.mark.parametrize("url,title,tracks", [
    ("https://flipshope.com/myntra--nike-tee--7--41270778", "Nike Ice Cream Sandwich Tee", True),
    ("https://newsite.in/p/1", "Price History: Nike Tee", True),
    ("https://www.poorvika.com/amazon/echo-dot/p", "Buy Amazon Echo Dot at the Best Price", False),
    ("https://www.croma.com/croma-ac/p/1", "Croma 1.5 Ton AC - Croma", False),
])
def test_sites_that_only_compare_prices_are_no_shops(url, title, tracks):
    assert google.compares_prices(url, title) is tracks


def test_each_shop_keeps_the_offers_its_own_page_showed():
    def page(retailer, offers):
        return ClientPayload(retailer=retailer, url=f"https://{retailer}.example/p", title="Tee", listed_price=100, raw_bank_offers=offers)

    saved = _remember_page(_remember_page({}, page("myntra", ["10% off with HDFC Bank cards"])), page("ajio", ["₹100 off with ICICI"]))
    saved = _remember_page(saved, page("croma", []))
    assert {k: v["texts"] for k, v in saved["offers_by_store"].items()} == {"myntra": ["10% off with HDFC Bank cards"], "ajio": ["₹100 off with ICICI"]}


def test_gift_cards_are_found_however_google_spells_the_shop():
    assert [store_key(n) for n in ("FirstCry India", "nykaafashion_com", "Tata CLiQ", "tatacliq.com", "amazon_in")] == [
        "firstcry", "nykaafashion", "tatacliq", "tatacliq", "amazon"]


def test_one_shop_has_one_name():
    assert [google.merchant_name(n) for n in ("AJIO.com", "ajio.com", "FirstCry India", "tatacliq.com", "Nykaa Fashion", "Circle HQ")] == [
        "Ajio", "Ajio", "FirstCry", "Tata CLiQ", "Nykaa Fashion", "Circle HQ"]
