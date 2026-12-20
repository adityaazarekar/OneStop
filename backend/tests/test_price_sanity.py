"""Tests for Workstream 5: comparability, >25% price sanity warning, long-tail grouping & clean display names."""
from __future__ import annotations

from app.matching.price_sanity import (
    apply_sanity_and_comparability,
    check_price_sanity,
    is_listing_comparable,
)
from app.pricing.recommendation import build_actionable_recommendation
from app.schemas.extraction import StoreRankingChoice


def _choice(**kwargs) -> StoreRankingChoice:
    base = dict(
        retailer="test",
        store_name="Test",
        url="https://example.com/p",
        listed_price=126990.0,
        effective_price=126990.0,
        in_stock=True,
        store_bucket="variant_mismatch",
        variant_diff_badges=[],
    )
    base.update(kwargs)
    return StoreRankingChoice(**base)


def test_iphone17_pro_screenshot_rows_sanity_and_comparability():
    rows = [
        _choice(retailer="jiomart", store_name="JioMart", listed_price=124990, effective_price=124990, store_bucket="exact_match"),
        _choice(retailer="vijaysales", store_name="Vijay Sales", listed_price=126990, effective_price=126990, store_bucket="exact_match"),
        _choice(retailer="amazon_in", store_name="Amazon India", listed_price=130900, effective_price=130900, store_bucket="exact_match"),
        # 93Mobiles ₹91,199 is 28.2% below median ₹1,26,990 and condition is unconfirmed
        _choice(retailer="93mobiles_com", store_name="93Mobiles", listed_price=91199, variant_diff_badges=["Condition not confirmed (you picked new)"]),
        # Reliance Digital Silver 256GB — genuinely comparable!
        _choice(retailer="reliance_digital", store_name="Reliance Digital", listed_price=128990, variant_diff_badges=["Silver instead of Cosmic Orange"]),
        # Aptronixindia standard iPhone 17 — different model!
        _choice(retailer="aptronixindia", store_name="Aptronixindia", listed_price=90909, variant_diff_badges=["Storage and colour not confirmed on this page", "Standard model"]),
        # Tetro 512GB Pre-loved — different storage & condition!
        _choice(retailer="tetro", store_name="Tetro", title="iPhone 17 Pro Pre-loved 512GB", listed_price=119900, variant_diff_badges=["512GB storage instead of 256GB", "Pre-loved instead of New"]),
        # Snippet-only long tail
        _choice(retailer="bigcmobiles", store_name="Bigcmobiles", listed_price=0, price_unconfirmed=True, variant_diff_badges=["Storage and colour not confirmed on this page", "Price from search snippet — verify on store"]),
    ]

    result = apply_sanity_and_comparability(rows)
    by_name = {r.store_name: r for r in result}

    assert by_name["Reliance Digital"].is_comparable is True
    assert by_name["Reliance Digital"].price_delta_vs_exact == 4000.0  # vs JioMart ₹1,24,990
    assert by_name["Reliance Digital"].unusually_low_price is False

    assert by_name["93Mobiles"].is_comparable is False
    assert by_name["93Mobiles"].price_delta_vs_exact is None
    assert by_name["93Mobiles"].unusually_low_price is True
    assert "unusually low" in (by_name["93Mobiles"].price_sanity_warning or "").lower()

    assert by_name["Aptronixindia"].is_comparable is False
    assert by_name["Aptronixindia"].price_delta_vs_exact is None
    assert by_name["Aptronixindia"].unusually_low_price is True
    assert by_name["Aptronixindia"].is_long_tail is True

    assert by_name["Tetro"].is_comparable is False
    assert by_name["Tetro"].price_delta_vs_exact is None
    # Pre-loved should NOT trigger suspiciously-low warning
    assert by_name["Tetro"].unusually_low_price is False

    assert by_name["Bigcmobiles"].is_long_tail is True

    # Reliance Digital (clean comparable) must sort before 93Mobiles (suspicious) and Bigcmobiles (long tail)
    non_exacts = [r.store_name for r in result if r.store_bucket != "exact_match"]
    assert non_exacts[0] == "Reliance Digital"


def test_recommendation_fixes_raw_amazon_in_slug():
    winner = _choice(
        retailer="amazon_in",
        store_name="amazon_in",
        listed_price=130900,
        effective_price=130900,
        store_bucket="exact_match",
        is_overall_winner=True,
    )
    rec = build_actionable_recommendation(
        product_title="Apple iPhone 17 Pro 256GB",
        brand="Apple",
        ranked_stores=[winner],
    )
    assert "amazon_in" not in rec.headline
    assert "Amazon.in" in rec.headline
    assert all("amazon_in" not in st for st in rec.steps)


def test_price_sanity_refurbished_exempt_and_threshold():
    low, warn = check_price_sanity(90000, [125000, 127000, 131000], title="iPhone 17 Pro")
    assert low is True and warn is not None
    ok, _ = check_price_sanity(100000, [125000, 127000, 131000], title="iPhone 17 Pro")
    assert ok is False
    refurb, _ = check_price_sanity(90000, [125000, 127000, 131000], title="iPhone 17 Pro Refurbished")
    assert refurb is False
    assert is_listing_comparable(["Silver instead of Cosmic Orange"]) is True
    assert is_listing_comparable(["12GB RAM instead of 16GB"]) is False
