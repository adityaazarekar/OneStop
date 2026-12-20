"""Unit tests for Task 4 structured offer engine using real screenshot offer texts
(Amazon, Flipkart, HDFC, ICICI, SBI, Kotak, IDFC First, YES POP-CLUB, IndusInd CRED RuPay, StanC, Gift Cards).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from app.pricing.structured_offers import (
    build_store_offers_bundle,
    card_matches_instrument,
    format_freshness_label,
    parse_offer_text_to_record,
)

PRICE = Decimal("67997")
SRC = "https://www.amazon.in/dp/B0HHRM5FW8"


def test_sbi_percent_cap_and_min_purchase():
    txt = "10% Instant Discount up to INR 1000 on SBI Credit Card EMI Trxn. Minimum purchase ₹5,000"
    off = parse_offer_text_to_record(txt, store="amazon_in", listed_price=PRICE, source_url=SRC)
    assert off is not None
    assert off.group == "EMI"
    assert off.benefit_type == "INSTANT_DISCOUNT"
    # 10% of 67,997 is 6,799.70 -> MUST cap at ₹1,000
    assert off.computed_amount_inr == Decimal("1000")
    assert off.cap == Decimal("1000")
    assert off.min_purchase == Decimal("5000")
    assert off.eligible is True

    # Below minimum purchase -> ineligible
    below = parse_offer_text_to_record(txt, store="amazon_in", listed_price=Decimal("4000"), source_url=SRC)
    assert below is not None and below.eligible is False and below.computed_amount_inr == Decimal("0")


def test_icici_exclusion_blocks_amazon_pay_icici():
    txt = "Flat INR 3000 Instant Discount on ICICI Bank (Excluding Amazon Pay ICICI Bank Credit Card) Credit Card EMI Txn. Minimum purchase ₹59,499"
    off = parse_offer_text_to_record(txt, store="amazon_in", listed_price=PRICE, source_url=SRC)
    assert off is not None
    assert off.group == "EMI"
    assert off.computed_amount_inr == Decimal("3000")
    assert any("Amazon Pay ICICI" in e for e in off.exclusions)
    assert card_matches_instrument("Amazon Pay ICICI Bank Credit Card", off.instrument, off.exclusions, payment_mode=off.payment_mode) is False
    assert card_matches_instrument("ICICI Coral Credit Card", off.instrument, off.exclusions, payment_mode=off.payment_mode) is True


def test_hdfc_kotak_idfc_and_sbi_debit_offers():
    samples = [
        ("Flat INR 3000 Instant Discount on HDFC Bank Credit Card 6 months and above EMI Txn. Minimum purchase ₹59,499", "EMI", Decimal("3000"), 6),
        ("Flat INR 3000 Instant Discount on Kotak Bank Credit Card 6 months and above EMI Txn. Minimum purchase ₹59,499", "EMI", Decimal("3000"), 6),
        ("Flat INR 3000 Instant Discount on IDFC First Bank Credit Card EMI Txn. Minimum purchase ₹59,499", "EMI", Decimal("3000"), None),
        ("Flat INR 2500 Instant Discount on SBI Bank Debit Card Non EMI Txn. Minimum purchase ₹59,499", "BANK_DEBIT", Decimal("2500"), None),
    ]
    for raw, exp_group, exp_amt, exp_tenure in samples:
        off = parse_offer_text_to_record(raw, store="amazon_in", listed_price=PRICE, source_url=SRC)
        assert off is not None, raw
        assert off.group == exp_group, raw
        assert off.computed_amount_inr == exp_amt, raw
        assert off.min_purchase == Decimal("59499"), raw
        assert off.min_tenure_months == exp_tenure, raw
        if exp_group == "BANK_DEBIT":
            assert off.non_emi_only is True


def test_amazon_pay_icici_dual_rate_prime_vs_non_prime():
    raw = "Upto ₹2,039.00 cashback as Amazon Pay Balance when you pay with Amazon Pay ICICI Bank Credit Cards"
    off = parse_offer_text_to_record(raw, store="amazon_in", listed_price=PRICE, source_url=SRC)
    assert off is not None
    assert off.benefit_type == "CASHBACK"
    assert len(off.conditional_variants) == 2
    assert off.conditional_variants[0].amount_inr == Decimal("3399")  # floor(67997 * 0.05) = 3399.85 -> 3399
    assert off.conditional_variants[1].amount_inr == Decimal("2039")  # floor(67997 * 0.03) = 2039.91 -> 2039
    assert "with Prime" in off.display_headline and "without" in off.display_headline

    non_prime = parse_offer_text_to_record(raw, store="amazon_in", listed_price=PRICE, source_url=SRC, is_prime_member=False)
    assert non_prime is not None and non_prime.computed_amount_inr == Decimal("2039")


def test_reward_points_and_coins_never_counted_as_checkout_cash():
    bundle = build_store_offers_bundle(
        store="amazon_in",
        listed_price=PRICE,
        raw_offer_texts=[
            "Earn 2265 reward points on HDFC Infinia / Infinia Metal Credit Card",
            "Earn 2265 reward points on StanC Ultimate Credit Card",
            "Earn 6790 pop coins on YES POP-CLUB Credit Card",
            "Earn 3395 cred points on IndusInd CRED RuPay Credit Card",
        ],
        source_url=SRC,
        include_issuer_baselines=False,
    )
    assert len(bundle.bank_credit_offers) == 4
    assert all(o.computed_amount_inr is None for o in bundle.bank_credit_offers)
    assert bundle.best_stack.max_justified_saving_inr == Decimal("0")


def test_gift_card_offers_and_mutual_exclusion_with_card_cashback():
    raw_offers = [
        "Flat ₹1,190 off on Amazon Shopping Gift Card",
        "Flat ₹1,360 off on Amazon Fresh Gift Card",
        "Flat ₹850 off on Amazon Pay Gift Card",
        "Flat INR 3000 Instant Discount on HDFC Bank Credit Card 6 months and above EMI Txn. Minimum purchase ₹59,499",
        "Upto ₹2,039.00 cashback as Amazon Pay Balance when you pay with Amazon Pay ICICI Bank Credit Cards",
    ]
    bundle = build_store_offers_bundle(
        store="amazon_in",
        listed_price=PRICE,
        raw_offer_texts=raw_offers,
        source_url=SRC,
        user_cards=["Amazon Pay ICICI Bank Credit Card"],
        include_issuer_baselines=True,
    )
    assert len(bundle.gift_card_offers) == 3
    assert [o.computed_amount_inr for o in bundle.gift_card_offers] == [Decimal("1360"), Decimal("1190"), Decimal("850")]
    assert any(o.matches_user_card and "Amazon Pay ICICI" in o.instrument for o in bundle.offers_for_my_cards)
    # Must NOT double-count gift card ₹1,360 + card cashback ₹3,399 together!
    assert bundle.best_stack.max_justified_saving_inr == Decimal("3399")
    assert bundle.best_stack.effective_price_inr == PRICE - Decimal("3399")
    assert "cannot be combined" in (bundle.best_stack.mutual_exclusion_note or "").lower()
    assert "₹67,997 - ₹3,399 cashback = ₹64,598 effective" == bundle.best_stack.arithmetic_explanation


def test_duplicate_amazon_dom_text_deduped_and_teaser_excluded():
    dups = [
        "Upto ₹3,000.00 discount on select Credit Cards, SBI Debit Cards",
        "Upto ₹3,000.00 discount on select Credit Cards, SBI Debit Cards Upto ₹3,000.00 discount on select Credit Cards, SBI Debit Cards",
        "Bank Offer Upto ₹3,000.00 discount on select Credit Cards, SBI Debit Cards",
    ]
    bundle = build_store_offers_bundle(
        store="amazon_in",
        listed_price=PRICE,
        raw_offer_texts=dups,
        source_url=SRC,
        include_issuer_baselines=False,
    )
    assert bundle.best_stack.max_justified_saving_inr == Decimal("0")
    assert len(bundle.unparsed_offers) == 1
    assert "terms not available" in (bundle.unparsed_offers[0].ineligible_reason or "").lower()


def test_flipkart_bank_offer_and_expired_filter_and_freshness():
    fk = parse_offer_text_to_record(
        "Flat ₹2,000 Instant Discount on Flipkart Axis Bank Credit Card. Minimum purchase ₹30,000",
        store="flipkart",
        listed_price=PRICE,
        source_url="https://www.flipkart.com/p/1",
    )
    assert fk is not None and fk.computed_amount_inr == Decimal("2000") and fk.eligible is True

    expired = parse_offer_text_to_record(
        "Flat ₹4,000 Instant Discount on HDFC Bank Credit Card",
        store="amazon_in",
        listed_price=PRICE,
        valid_until=date.today() - timedelta(days=2),
    )
    assert expired is not None and expired.is_expired is True and expired.eligible is False

    now = datetime.now(timezone.utc)
    assert format_freshness_label(now - timedelta(minutes=5), now) == "checked 5 min ago"
