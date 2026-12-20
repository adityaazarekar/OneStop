"""Tests for Workstream 2: offer eligibility classifier, product scope, and DB card matching."""
from __future__ import annotations

from decimal import Decimal

from app.pricing.offer_eligibility import (
    UniversalOffer,
    classify_eligible_instruments,
    evaluate_product_scope,
    extract_product_scope,
    format_who_gets_it,
    is_card_eligible_for_offer,
    match_offer_to_db_cards,
)

CATALOG = [
    {"card_name": "ICICI Amazon Pay", "bank_name": "ICICI", "card_network": "visa"},
    {"card_name": "ICICI Sapphiro", "bank_name": "ICICI", "card_network": "visa"},
    {"card_name": "HDFC Infinia", "bank_name": "HDFC", "card_network": "visa"},
    {"card_name": "SBI Cashback", "bank_name": "SBI", "card_network": "visa"},
    {"card_name": "Axis Flipkart", "bank_name": "Axis", "card_network": "visa"},
    {"card_name": "AU Ixigo", "bank_name": "AU", "card_network": "rupay"},
]


def test_excluding_amazon_pay_icici_never_marks_it_included():
    text = (
        "Flat INR 3000 Instant Discount on ICICI Bank Credit Card EMI Trxn "
        "(Excluding Amazon Pay ICICI Bank Credit Card). Min purchase Rs 59,499."
    )
    ei = classify_eligible_instruments(text)
    assert ei.scope == "ISSUER_ALL_CARDS"
    assert ei.issuers == ["ICICI"]
    assert ei.card_variants == []
    assert "Amazon Pay ICICI" in ei.excluded_variants
    assert ei.card_types == ["credit_card"]
    assert "Excluding Amazon Pay ICICI" in ei.supporting_clause

    offer = UniversalOffer(
        store="amazon_in",
        offer_id="icici_emi",
        title=text,
        flat_amount=Decimal("3000"),
        eligible_instruments=ei,
    )
    matches = {m.card_name: m for m in match_offer_to_db_cards(offer, CATALOG)}
    assert matches["ICICI Amazon Pay"].eligible is False
    assert "Excluded" in matches["ICICI Amazon Pay"].reason
    assert matches["ICICI Sapphiro"].eligible is True
    assert matches["HDFC Infinia"].eligible is False
    assert "except Amazon Pay ICICI" in format_who_gets_it(ei)


def test_network_specific_rupay_and_specific_variant():
    rupay_ei = classify_eligible_instruments("Flat Rs 500 off on RuPay Credit Cards only.")
    assert rupay_ei.scope == "NETWORK_SPECIFIC"
    assert rupay_ei.networks == ["rupay"]
    rupay_offer = UniversalOffer(
        store="vijaysales", offer_id="rupay1", title="RuPay offer", eligible_instruments=rupay_ei
    )
    assert is_card_eligible_for_offer(rupay_offer, card_name="AU Ixigo", bank_name="AU", card_network="rupay").eligible is True
    assert is_card_eligible_for_offer(rupay_offer, card_name="HDFC Infinia", bank_name="HDFC", card_network="visa").eligible is False

    var_ei = classify_eligible_instruments("5% unlimited cashback on Flipkart Axis Bank Credit Card.")
    assert var_ei.scope == "SPECIFIC_CARD_VARIANTS"
    assert var_ei.card_variants == ["Flipkart Axis"]


def test_select_cards_without_issuer_is_ambiguous():
    ei = classify_eligible_instruments("Upto Rs 3,000 discount on select Credit Cards")
    assert ei.is_ambiguous_select is True
    assert "not stated" in format_who_gets_it(ei).lower()


def test_product_scope_excludes_apple_and_smartphones():
    scope = extract_product_scope(
        "Offer not valid on Apple products, gold coins, and gift cards. Corporate cards excluded."
    )
    assert "apple" in scope.excluded_brands
    assert "gold coin" in scope.excluded_categories
    assert "gift card" in scope.excluded_categories

    applies, reason = evaluate_product_scope(scope, brand="Apple", category="Smartphones", title="iPhone 17 Pro 256GB")
    assert applies is False
    assert reason == "Doesn't apply to Apple products"

    applies_op, reason_op = evaluate_product_scope(scope, brand="OnePlus", category="Smartphones", title="OnePlus 13s")
    assert applies_op is True
    assert reason_op is None


def test_product_scope_included_brand_blocks_other_brands():
    scope = extract_product_scope("Instant discount valid only on OnePlus smartphones.")
    assert "oneplus" in scope.included_brands
    applies, reason = evaluate_product_scope(scope, brand="Apple", category="Smartphones", title="iPhone 17 Pro")
    assert applies is False
    assert "Oneplus" in (reason or "")
    applies_ok, _ = evaluate_product_scope(scope, brand="OnePlus", category="Smartphones", title="OnePlus 13s")
    assert applies_ok is True


def test_diners_and_corporate_exclusions_detected():
    ei = classify_eligible_instruments(
        "10% instant discount on HDFC Bank Credit Cards. Excludes corporate/commercial and Diners Club cards."
    )
    assert "Diners Club cards" in ei.excluded_variants
    assert "Corporate/Commercial cards" in ei.excluded_variants
    offer = UniversalOffer(store="jiomart", offer_id="hdfc1", title="HDFC 10%", eligible_instruments=ei)
    assert (
        is_card_eligible_for_offer(
            offer, card_name="HDFC Diners Club Black", bank_name="HDFC", card_network="diners"
        ).eligible
        is False
    )
    assert (
        is_card_eligible_for_offer(
            offer, card_name="HDFC Infinia", bank_name="HDFC", card_network="visa"
        ).eligible
        is True
    )
