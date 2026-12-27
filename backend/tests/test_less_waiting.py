"""The comparison must not hang on a slow shop, a slow photo check or a model that has reached its limit."""
from __future__ import annotations

import pytest

from app.matching import photos
from app.matching.live_gate import title_variant_alignment
from app.matching.spec_builder import build_variant_spec
from app.schemas.extraction import ClientPayload, CompetitorQuote
from app.services.product_matcher import classify_store_candidate

JBL = "JBL Tune 770NC Bluetooth Headphone with Adaptive Noise Cancellation (Pure Bass Sound, Over Ear, Black)"


def judged(title, price=5499, mine=JBL):
    return classify_store_candidate(mine, title, target_brand="JBL", target_specs={"color": "Black"}, candidate_specs={},
                                    candidate_price=price, reference_median_price=5499, in_stock=True, retailer_key="flipkart")


@pytest.mark.parametrize("title", [
    "JBL Tune 770NC Bluetooth Headset ( Black )",
    "JBL Tune 770NC Active Noise Cancelling, 70Hr Playtime, Fast Pair & Multi Connect Bluetooth Gaming (Black, On the Ear)",
    "JBL Tune 770NC Wireless Over Ear ANC Headphones with Mic, Upto 70 Hrs Playtime, Speedcharge, Google Fast Pair, Dual Pairing, "
    "BT v5.3 LE Audio, Customize on JBL Headphones App, Black",
])
def test_another_word_for_the_same_model_is_accepted(title):
    assert judged(title).bucket == "exact_match"


@pytest.mark.parametrize("title, price", [
    ("JBL Live 770NC Wireless Over Ear Headphones, Black", 7999),
    ("JBL Tune 780NC Wireless Headphones, Black", 6999),
    ("JBL Tune 720BT Wireless Headphones, Black", 4499),
    ("Replacement Ear Pads for JBL Tune 770NC Headphones, Black", 499),
    ("JBL Tune 770NC Ear Cushions, Black", 599),
])
def test_other_models_and_parts_are_still_turned_away(title, price):
    assert judged(title, price).bucket not in ("exact_match", "lesser_known_store")


def test_the_same_model_in_another_colour_is_never_exact():
    from app.matching.live_gate import gate_live_candidate

    title = "JBL Tune 770NC Wireless Over Ear Headphones with Mic, Speedcharge, Blue"
    mine = ClientPayload(retailer="croma", url="https://www.croma.com/x/p/1", title=JBL, brand="JBL", listed_price=5499, variant_specs={"color": "Black"})
    theirs = ClientPayload(retailer="flipkart", url="https://www.flipkart.com/x/p/1", title=title, brand="JBL", listed_price=5499)
    d = judged(title)
    assert gate_live_candidate(mine, theirs, legacy_bucket=d.bucket, legacy_badges=d.variant_diff_badges).bucket == "variant_mismatch"


def test_a_title_naming_every_picked_detail_is_told_from_one_that_does_not():
    src = ClientPayload(retailer="croma", url="https://www.croma.com/x/p/1", title=JBL, brand="JBL", listed_price=5499,
                        variant_specs={"color": "Black", "condition": "new"})
    wanted = len([n for n in build_variant_spec(src).attrs if n != "condition"])
    url = "https://shop.example.in/p/1"
    assert title_variant_alignment(src, url, "JBL Tune 770NC Bluetooth Headset ( Black )") >= wanted
    assert title_variant_alignment(src, url, "JBL Tune 770NC Bluetooth Headset") < wanted
    assert title_variant_alignment(src, url, "JBL Tune 770NC Bluetooth Headset ( Blue )") < wanted


def test_the_quick_photo_check_is_only_for_a_doubt_about_the_name():
    q = CompetitorQuote(retailer="x", url="https://x.in/p/1", title="t", listed_price=1, in_stock=True, store_bucket="unverified",
                        variant_diff_badges=["Name differs, check it is the same"])
    assert photos.only_name_doubted(q)
    for doubts in ([], ["Colour not confirmed on this page"], ["Name differs, check it is the same", "Quantity not confirmed"]):
        assert not photos.only_name_doubted(q.model_copy(update={"variant_diff_badges": doubts}))


@pytest.mark.asyncio
async def test_a_slow_check_gives_way():
    import asyncio

    from app.services.shopping_discovery import _within

    assert await _within(0.01, asyncio.sleep(5, "late"), "kept") == "kept"
    assert await _within(1, asyncio.sleep(0, "in time"), "kept") == "in time"
