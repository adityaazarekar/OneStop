"""Unit tests for Task 3 product matching, pipe-bleed fix, crisp difference chips,
title-vs-spec conflict detection, grey-import risk flagging, and exact->close->OOS sorting.
"""
from __future__ import annotations

from app.matching.variant_comparison import (
    compare_normalized_listings,
    detect_grey_import,
    detect_title_spec_conflict,
    normalize_listing,
)
from app.schemas.extraction import ClientPayload, CompetitorQuote
from app.services.product_matcher import classify_store_candidate, extract_variant_specs_from_title
from app.services.shopping_discovery import names_target_model, title_conflicts
from app.services.store_ranker import rank_stores_fairly

AMAZON_13S = ClientPayload(
    retailer="amazon_in",
    url="https://www.amazon.in/dp/B0HHRM5FW8",
    title="OnePlus 13s | Snapdragon® 8 Elite | Smarter with OnePlus AI | Lifetime Display Warranty | 16GB+512GB | Green Silk",
    brand="OnePlus",
    sku="B0HHRM5FW8",
    listed_price=67997.0,
    pincode="411027",
    delivery_estimate="In 2 days, 22 Dec",
    seller_name="Darshita Etel",
    in_stock=True,
    variant_specs=extract_variant_specs_from_title(
        "OnePlus 13s | Snapdragon® 8 Elite | Smarter with OnePlus AI | Lifetime Display Warranty | 16GB+512GB | Green Silk"
    ),
)


def test_compound_ram_storage_extracted_from_plus_slash_and_hyphen():
    assert extract_variant_specs_from_title("OnePlus 13s | 16GB+512GB | Green Silk")["ram_gb"] == 16
    assert extract_variant_specs_from_title("OnePlus 13s | 16GB+512GB | Green Silk")["storage_gb"] == 512
    assert extract_variant_specs_from_title("OnePlus 13s (16GB/512GB, Green Silk)")["ram_gb"] == 16
    assert extract_variant_specs_from_title("OnePlus 13s 5G ( Black Velvet, 12GB-512GB )")["ram_gb"] == 12


def test_pipe_marketing_tail_no_longer_rejects_reliance_or_flipkart():
    fk_url = "https://www.flipkart.com/oneplus-13s-5g-green-silk-256-gb/p/itmb6d10cf953b5d"
    fk_title = "OnePlus 13s 5G (256 GB Storage, 12 GB RAM) Online at Best Price On Flipkart"
    assert not title_conflicts(AMAZON_13S, fk_url, fk_title)
    assert names_target_model(AMAZON_13S, fk_url, fk_title)

    rel_title = "OnePlus 13s 5G 256 GB, 12 GB RAM, Black Velvet, Mobile Phone"
    d = classify_store_candidate(
        AMAZON_13S.title,
        rel_title,
        target_brand="OnePlus",
        target_specs=AMAZON_13S.variant_specs,
        candidate_price=54999.0,
        reference_median_price=67997.0,
        retailer_key="reliance_digital",
    )
    assert d.accepted and d.bucket == "variant_mismatch"


def test_exact_match_and_crisp_human_difference_chips():
    # 1. Exact match on Flipkart
    fk_exact = ClientPayload(
        retailer="flipkart",
        url="https://www.flipkart.com/oneplus-13s-5g-green-silk-512-gb/p/itm1",
        title="OnePlus 13s 5G (Green Silk, 512 GB) (16 GB RAM)",
        brand="OnePlus",
        listed_price=67999.0,
    )
    res_exact = compare_normalized_listings(AMAZON_13S, fk_exact)
    assert res_exact.verdict == "EXACT" and res_exact.diff_chips == []

    # 2. Reliance Digital 12GB / 256GB / Black Velvet -> 3 specific inline chips
    rel_close = ClientPayload(
        retailer="reliance_digital",
        url="https://www.reliancedigital.in/product/oneplus-13s-256-gb-12-gb-ram-black-velvet",
        title="OnePlus 13s 5G 256 GB, 12 GB RAM, Black Velvet, Mobile Phone",
        brand="OnePlus",
        listed_price=54999.0,
    )
    res_rel = compare_normalized_listings(AMAZON_13S, rel_close)
    assert res_rel.verdict == "CLOSE"
    assert "12GB RAM instead of 16GB" in res_rel.diff_chips
    assert "256GB storage instead of 512GB" in res_rel.diff_chips
    assert "Black Velvet instead of Green Silk" in res_rel.diff_chips

    # 3. Sibling model OnePlus 13
    fk_13 = ClientPayload(
        retailer="flipkart",
        url="https://www.flipkart.com/oneplus-13-black-eclipse-512-gb/p/itm2",
        title="OnePlus 13 (Black Eclipse, 512 GB) (16 GB RAM)",
        brand="OnePlus",
        listed_price=68788.0,
    )
    res_13 = compare_normalized_listings(AMAZON_13S, fk_13)
    assert res_13.verdict == "CLOSE"
    assert any("Different model: OnePlus 13" in c for c in res_13.diff_chips)

    # 4. Official OnePlus configurator landing without RAM/storage/colour confirmed
    op_landing = ClientPayload(
        retailer="oneplus_in",
        url="https://www.oneplus.in/oneplus-13s",
        title="Buy OnePlus 13s Online",
        brand="OnePlus",
        listed_price=None,
        variant_specs={"price_unconfirmed": True},
    )
    res_op = compare_normalized_listings(AMAZON_13S, op_landing)
    assert res_op.verdict == "CLOSE"
    assert any("not confirmed on this page" in c for c in res_op.diff_chips)
    assert res_op.normalized.seller_type == "official"


def test_digihaat_title_vs_url_spec_conflict_detected():
    digihaat_url = (
        "https://digihaat.in/en/p/mobile-phone/oneplus/"
        "oneplus-13s-snapdragon-8-elite-12gb-256gb-green-silk?item_id=43167430"
    )
    digihaat_title = "OnePlus 13s Snapdragon 8 Elite Smartphone (16GB/512GB, Green Silk)"
    conflict, detail = detect_title_spec_conflict(digihaat_title, digihaat_url)
    assert conflict is True
    assert "Conflicting details, check on the store" in (detail or "")
    assert "512GB" in (detail or "") and "256GB" in (detail or "")


def test_swiftronics_international_grey_import_flagged_and_never_wins():
    sw_title = "OnePlus 13s (CPH2723) Dual SIM International Model Factory Unlocked - 5G (16GB+512GB, Green Silk)"
    sw_url = "https://swiftronicsinc.com/products/oneplus-13s-cph2723-international-model"
    is_grey, reason = detect_grey_import(sw_title, sw_url)
    assert is_grey is True and "warranty" in (reason or "").lower()

    norm = normalize_listing(ClientPayload(retailer="swiftronics", url=sw_url, title=sw_title, listed_price=58999.0))
    assert norm.seller_type == "grey_import"

    # Even though ₹58,999 < ₹67,997 and 16GB/512GB/Green Silk match, grey import must NOT win over Amazon India
    ranked = rank_stores_fairly(
        current_retailer="amazon_in",
        current_listed_price=67997.0,
        current_checkout_cash_price=67997.0,
        current_best_user_card_net_price=67997.0,
        current_url=AMAZON_13S.url,
        current_seller="Darshita Etel",
        current_peace_of_mind=88,
        competitors=[
            CompetitorQuote(
                retailer="swiftronics",
                title=sw_title,
                listed_price=58999.0,
                url=sw_url,
                in_stock=True,
                store_bucket="exact_match",
            ),
            CompetitorQuote(
                retailer="ondc_bajaj",
                title=AMAZON_13S.title,
                listed_price=79975.0,
                url="https://ondc.bajajfinservmarkets.in/p/1",
                in_stock=False,
                store_bucket="lesser_known_store",
            ),
        ],
        target_title=AMAZON_13S.title,
        target_brand="OnePlus",
        target_specs=AMAZON_13S.variant_specs,
    )
    assert ranked[0].retailer == "amazon_in" and ranked[0].is_overall_winner is True
    sw_row = next(r for r in ranked if r.retailer == "swiftronics")
    assert sw_row.is_grey_import is True and sw_row.store_bucket == "variant_mismatch"
    assert sw_row.is_comparable is False and sw_row.price_delta_vs_exact is None
    # Out-of-stock item stays visible at the bottom, de-prioritized
    assert ranked[-1].retailer == "ondc_bajaj" and ranked[-1].in_stock is False
