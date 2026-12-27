"""The G502 case: the exact Flipkart and Croma pages were shown as doubtful, another mouse as the same one."""
from __future__ import annotations

import time

import pytest

from app import worker
from app.matching.live_gate import gate_live_candidate
from app.matching.model_codes import page_colour, page_model
from app.matching.variant_comparison import compare_normalized_listings
from app.schemas.extraction import ClientPayload
from app.services import shopping_discovery as sd
from app.services.product_identity import other_version_of_line
from app.services.product_matcher import _guess_category, classify_store_candidate, extract_clean_brand, sanitize_seller_name
from app.services.universal_scraper import parse_html_to_payload

G502 = ("Logitech G502 Lightspeed Wireless Gaming Mouse, 25K Sensor, PowerPlay Compatible, RGB, Adjustable Weights, "
        "11 Programmable Buttons, Long Battery Life, On-Board Memory, PC/Mac - Black")


@pytest.mark.parametrize("mine, theirs, other", [
    (G502, "Logitech G G502 X LightSpeed Wireless Gaming Mouse", "G502 X"),
    (G502, "Logitech G502 X Plus Wireless Gaming Mouse", "G502 X PLUS"),
    ("Logitech G502 X Lightspeed", "Logitech G502 Lightspeed", "G502"),
    ("Marshall Major IV Headphones", "Marshall Major V Headphones", "Major V"),
    ("Marshall Willen Speaker", "Marshall Willen II Speaker", "Willen II"),
    ("Canon EOS R50 Camera", "Canon EOS R50 V Camera", "R50 V"),
    ("Sony A7 III Body", "Sony A7 IV Body", "A7 IV"),
    ("ATK R1 Mouse", "ATK VXE R1 SE+ Mouse", "R1 SE"),
])
def test_a_letter_or_numeral_after_the_shared_number_is_another_model(mine, theirs, other):
    assert other_version_of_line(mine, theirs) == other


@pytest.mark.parametrize("mine, theirs", [
    (G502, "Logitech G502 Lightspeed / HERO 25K Sensor, Adj DPI 25.6K, RGB"),
    ("Marshall Major IV", "Marshall Major 4 Headphones"),
    ("Canon EOS R6 Mark II", "Canon EOS R6 II"),
    ("Logitech C920 HD Pro Webcam", "Logitech C920 Pro HD Webcam"),
    ("Samsung Galaxy S26 5G (Sky Blue)", "Samsung Galaxy S26 (Sky Blue)"),
    ("ATK R1 Mouse", "ATK VXE R1 SE+, R1, R1 Pro Mouse"),
    ("Logitech K380 Keyboard", "Logitech K380 Keyboard for PS5 Pro"),
    ("AULA F75 Keyboard", "AULA F75 x 1 Keyboard"),
])
def test_the_same_model_in_other_words_stays_the_same(mine, theirs):
    assert other_version_of_line(mine, theirs) is None


def _classify(title: str):
    return classify_store_candidate(G502, title, target_brand="Logitech G", target_specs={"color": "Black"}, candidate_specs={},
                                    candidate_price=7995, reference_median_price=7570, in_stock=True, retailer_key="croma")


def test_another_model_is_never_the_exact_one_and_word_order_is_no_difference():
    assert _classify("Logitech G502 X Lightspeed Plus Wireless RGB Gaming Mouse").bucket == "variant_mismatch"
    assert _classify("logitech G502 Lightspeed Wireless Mouse (Lightsync RGB Lighting, 910-005569, Black)").bucket == "exact_match"


def test_the_colour_a_page_states():
    row = '<li><h4>Color</h4></li>\n<li class="x">\n BLACK </li>'
    assert page_colour(row) == "BLACK"
    assert page_colour("", {"color": "Marble Gray"}) == "Marble Gray"
    assert page_colour(row + "<td>Colour</td><td>White</td>") is None  # a comparison table
    assert page_colour("", {"color": "Black, White"}) is None


def test_page_patterns_stay_fast_on_a_long_run_of_tags():
    html = ">Color" + "<i> </i>  \n  " * 20_000 + ">Model Number" + "<i> </i>  \n  " * 20_000
    start = time.perf_counter()
    assert page_colour(html) is None and page_model(html) is None
    assert time.perf_counter() - start < 2


def test_the_payload_carries_the_stated_colour():
    html = """<html><head><script type="application/ld+json">{"@type":"Product","name":"Logitech G502 Lightspeed Gaming Mouse",
    "color":"Black","brand":{"name":"Logitech"},"offers":{"@type":"Offer","price":7570,"priceCurrency":"INR",
    "availability":"https://schema.org/InStock"}}</script></head><body><button>Add to cart</button></body></html>"""
    page = parse_html_to_payload(html, "https://www.flipkart.com/x/p/itm1", extraction_tier="tier1_http")
    assert page.variant_specs["page_colour"] == "Black"


def test_shopify_placeholder_names_nobody():
    assert sanitize_seller_name("My Store") is None
    assert extract_clean_brand("My Store", "Logitech G502 Mouse") == "Logitech"


@pytest.mark.asyncio
async def test_a_long_comparison_is_not_cut_off_and_a_dead_one_says_so():
    seen = [e async for e in worker.stream_job_events("no-such-job", timeout_seconds=0.01)]
    assert seen[-1].startswith("event: expired")
    longest = sd.DISCOVERY_BUDGET_SECONDS + 60  # searching and the last photo check come on top of the stores' own budget
    assert worker.stream_job_events.__kwdefaults__["timeout_seconds"] >= longest


@pytest.mark.parametrize("title, category", [
    (G502, "electronics"), ("JBL Tune 770NC Wireless Over Ear Headphones", "audio"), ("Rode Microphone", "electronics"),
    ("Wooden Study Table", "home"), ("Nike Sweatshirt", "fashion"), ("Samsung Galaxy S26 5G", "smartphone"), ("Sony 55 inch Smart TV", "tv"),
])
def test_a_word_inside_another_does_not_name_the_shelf(title, category):
    assert _guess_category(title) == category


@pytest.mark.parametrize("theirs", [
    "Marshall Willen II Portable Bluetooth Speaker (Black & Brass Color)", "Marshall Willen II – Black & Brass",
    "Marshall Willen II Portable Bluetooth Speaker, 17+ Hours Playtime (Black/Brass)",
])
def test_an_ampersand_or_a_playtime_is_no_other_version(theirs):
    mine = "Marshall Willen II Portable Bluetooth Speaker - Black and Brass"
    found = classify_store_candidate(mine, theirs, target_brand="Marshall", target_specs={"color": "Black and Brass"}, candidate_specs={},
                                     candidate_price=8999, reference_median_price=9999, in_stock=True, retailer_key="vijaysales")
    assert (found.bucket, found.variant_diff_badges) == ("exact_match", [])
    page = ClientPayload(retailer="vijaysales", url="https://www.vijaysales.com/p/1", title=theirs, listed_price=8999)
    src = ClientPayload(retailer="amazon_in", url="https://www.amazon.in/dp/B0", title=mine, listed_price=9999, variant_specs={"color": "Black and Brass"})
    assert gate_live_candidate(src, page, legacy_bucket=found.bucket).bucket == "exact_match"
    assert compare_normalized_listings(src, page).diff_chips == []


def test_a_missing_numeral_is_a_doubt_and_another_noun_is_not():
    willen = classify_store_candidate("Marshall Willen II Portable Bluetooth Speaker", "Marshall Willen Portable Bluetooth Speaker", target_brand="Marshall",
                                      candidate_price=9799, reference_median_price=9999, in_stock=True, retailer_key="tatacliq")
    assert (willen.bucket, willen.variant_diff_badges) == ("unverified", ["Model name not confirmed (Willen II)"])
    mine = "JBL Tune 770NC Wireless Over Ear ANC Headphones (Black)"
    for title, price, bucket in [("JBL Tune 770NC Bluetooth Headset ( Black )", 6499, "exact_match"),
                                 ("JBL Tune 770NC Active Noise Cancelling, 70Hr Playtime, Fast Pair Bluetooth (Black, On the Ear)", 5499, "exact_match"),
                                 ("JBL Tune 770NC Wireless Over Ear ANC Headphones with Mic, Upto 70 Hrs Playtime, Speedcharge, Google Fast Pair, "
                                  "Dual Pairing, BT v5.3 LE Audio, Black", 5499, "exact_match"),
                                 ("JBL Tune 770NC Headphones, Speedcharge, Dual Pairing, White", 5499, "variant_mismatch"),
                                 ("Ear Pads for JBL Tune 770NC", 499, "rejected")]:
        assert classify_store_candidate(mine, title, target_brand="JBL", candidate_price=price, reference_median_price=5999, in_stock=True,
                                        retailer_key="flipkart").bucket == bucket
