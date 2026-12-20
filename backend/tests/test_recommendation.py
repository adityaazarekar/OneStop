"""Unit tests for Task 5 actionable recommendation, 'Why not the others?',
price history context, and contextual follow-up prompts.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.pricing.recommendation import build_actionable_recommendation
from app.pricing.structured_offers import build_store_offers_bundle
from app.schemas.extraction import BuyWaitVerdictResponse, StoreCheckStatus, StoreRankingChoice


def test_recommendation_includes_steps_caveat_why_not_and_prompts():
    offers = build_store_offers_bundle(
        store="amazon_in",
        listed_price=Decimal("67997"),
        raw_offer_texts=[
            "Upto ₹2,039.00 cashback as Amazon Pay Balance when you pay with Amazon Pay ICICI Bank Credit Cards",
            "Flat ₹1,190 off on Amazon Shopping Gift Card",
        ],
        source_url="https://www.amazon.in/dp/B0HHRM5FW8",
        user_cards=["Amazon Pay ICICI Bank Credit Card"],
    )
    stores = [
        StoreRankingChoice(
            retailer="amazon_in",
            store_name="Amazon India",
            url="https://www.amazon.in/dp/B0HHRM5FW8",
            listed_price=67997.0,
            effective_price=64598.0,
            in_stock=True,
            is_overall_winner=True,
            store_bucket="exact_match",
        ),
        StoreRankingChoice(
            retailer="reliance_digital",
            store_name="Reliance Digital",
            url="https://www.reliancedigital.in/p/1",
            listed_price=54999.0,
            effective_price=54999.0,
            in_stock=True,
            store_bucket="variant_mismatch",
            variant_diff_badges=["12GB RAM instead of 16GB", "256GB storage instead of 512GB"],
        ),
        StoreRankingChoice(
            retailer="swiftronics",
            store_name="Swiftronics",
            url="https://swiftronicsinc.com/products/oneplus-13s",
            listed_price=58999.0,
            effective_price=58999.0,
            in_stock=True,
            is_grey_import=True,
            store_bucket="variant_mismatch",
        ),
        StoreRankingChoice(
            retailer="ondc_bajaj",
            store_name="Bajaj Finserv Markets",
            url="https://ondc.bajajfinservmarkets.in/p/1",
            listed_price=79975.0,
            effective_price=79975.0,
            in_stock=False,
            store_bucket="lesser_known_store",
        ),
    ]
    statuses = [
        StoreCheckStatus(
            store_id="croma",
            store_name="Croma",
            domain="croma.com",
            status="BLOCKED",
            reason="Anti-bot challenge",
            retryable=True,
        )
    ]
    rec = build_actionable_recommendation(
        product_title="OnePlus 13s 16GB+512GB Green Silk",
        brand="OnePlus",
        ranked_stores=stores,
        store_offers=offers,
        store_statuses=statuses,
        buy_wait=BuyWaitVerdictResponse(
            verdict="INSUFFICIENT_HISTORY",
            current_price=67997.0,
            p10=None,
            median_90d=None,
            all_time_low=None,
            observation_count=2,
            next_sale_name="Republic Day Sale",
            days_to_next_sale=37,
            reasoning="Tracking started",
        ),
        created_at=datetime.now(timezone.utc) - timedelta(days=3),
        next_sale_name="Republic Day Sale",
    )
    assert "Amazon India" in rec.headline
    assert rec.savings_total_inr == 3399.0
    assert rec.effective_price_inr == 64598.0
    assert len(rec.steps) == 3
    assert rec.caveat and "prime" in rec.caveat.lower()
    assert rec.mutual_exclusion_note is not None

    reasons_by_store = {w.store: w.category for w in rec.why_not_others}
    assert reasons_by_store["Reliance Digital"] == "different_variant"
    assert reasons_by_store["Swiftronics"] == "grey_import"
    assert reasons_by_store["Bajaj Finserv Markets"] == "out_of_stock"
    assert reasons_by_store["Croma"] == "blocked"

    assert "4 days" in rec.price_history_note
    labels = [p.label for p in rec.follow_up_prompts]
    assert "Check exchange offers" in labels
    assert "Is a sale coming?" in labels
    assert "Compare with OnePlus 13" in labels
