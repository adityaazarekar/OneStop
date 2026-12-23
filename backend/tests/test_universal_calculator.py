"""Workstream 4: 26+ golden unit tests for `universal_calculator.py`."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from app.pricing.offer_eligibility import (
    EligibleInstruments,
    ProductScope,
    UniversalOffer,
    classify_eligible_instruments,
    extract_product_scope,
)
from app.pricing.terms_extractor import extract_universal_offer_from_clause
from app.pricing.universal_calculator import (
    evaluate_store_offers,
    rank_stores_by_effective_price,
    retailer_display_name,
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)

CATALOG = [
    {"card_name": "ICICI Amazon Pay", "bank_name": "ICICI", "card_network": "visa"},
    {"card_name": "ICICI Sapphiro", "bank_name": "ICICI", "card_network": "visa"},
    {"card_name": "HDFC Infinia", "bank_name": "HDFC", "card_network": "visa"},
    {"card_name": "HDFC Regalia Gold", "bank_name": "HDFC", "card_network": "visa"},
    {"card_name": "SBI Cashback", "bank_name": "SBI", "card_network": "visa"},
    {"card_name": "Axis Flipkart", "bank_name": "Axis", "card_network": "visa"},
    {"card_name": "Axis Atlas", "bank_name": "Axis", "card_network": "visa"},
    {"card_name": "YES POP-CLUB Credit Card", "bank_name": "YES Bank", "card_network": "rupay"},
    {"card_name": "IndusInd CRED RuPay Credit Card", "bank_name": "IndusInd", "card_network": "rupay"},
    {"card_name": "StanC Ultimate Credit Card", "bank_name": "Standard Chartered", "card_network": "visa"},
    {"card_name": "OneCard Metal", "bank_name": "OneCard", "card_network": "visa"},
    {"card_name": "AU Ixigo", "bank_name": "AU", "card_network": "rupay"},
]


def _make_offer(raw: str, store: str = "amazon_in") -> UniversalOffer:
    o = extract_universal_offer_from_clause(raw, store=store, now=NOW)
    assert o is not None
    return o


# 1. iPhone 17 Pro Amazon Pay ICICI Prime 5% = ₹6,545
def test_01_iphone17_amazon_pay_icici_prime():
    res = evaluate_store_offers(
        store="amazon_in", sticker_price=130900, catalog_cards=CATALOG,
        owned_card_names=["ICICI Amazon Pay"], is_prime_member=True, now=NOW,
    )
    assert res.best_route.wallet_cashback_inr == 6545
    assert res.best_route.wallet_merchant_lock == "amazon_in"
    assert res.best_route.effective_after_wallet_inr == 124355


# 2. iPhone 17 Pro Amazon Pay ICICI non-Prime 3% = ₹3,927
def test_02_iphone17_amazon_pay_icici_non_prime():
    res = evaluate_store_offers(
        store="amazon_in", sticker_price=130900, catalog_cards=CATALOG,
        owned_card_names=["ICICI Amazon Pay"], is_prime_member=False, now=NOW,
    )
    assert res.best_route.wallet_cashback_inr == 3927
    assert "non-" in (res.best_route.condition_assumed or "").lower()
    assert "prime" in (res.best_route.condition_assumed or "").lower()
    assert "6,545" in (res.best_route.alternate_condition or "")


# 3. HDFC Infinia 5 RP/₹150 floor math on ₹1,30,900 = 4,360 RP
def test_03_hdfc_infinia_floor_points_iphone17():
    res = evaluate_store_offers(
        store="jiomart", sticker_price=130900, catalog_cards=CATALOG,
        owned_card_names=["HDFC Infinia"], redemption_pref="typical", now=NOW,
    )
    assert res.best_route.points_earned == 4360
    assert res.best_route.estimated_rewards_inr == 2180  # ₹0.50 typical, NOT ₹1.00 best!


# 4. HDFC Infinia conservative vs travel best tier
def test_04_hdfc_infinia_conservative_and_travel():
    cons = evaluate_store_offers(
        store="jiomart", sticker_price=130900, catalog_cards=CATALOG,
        owned_card_names=["HDFC Infinia"], redemption_pref="conservative", now=NOW,
    )
    trav = evaluate_store_offers(
        store="jiomart", sticker_price=130900, catalog_cards=CATALOG,
        owned_card_names=["HDFC Infinia"], redemption_pref="travel", now=NOW,
    )
    assert cons.best_route.estimated_rewards_inr == 1308  # floor(4360 * 0.30)
    assert trav.best_route.estimated_rewards_inr == 4360  # ₹1.00/pt


# 5. YES POP-CLUB 10 coins/₹100 = 13,090 coins on ₹1,30,900
def test_05_yes_pop_coins_iphone17():
    res = evaluate_store_offers(
        store="amazon_in", sticker_price=130900, catalog_cards=CATALOG,
        owned_card_names=["YES POP-CLUB Credit Card"], now=NOW,
    )
    assert res.best_route.points_earned == 13090
    assert res.best_route.unit_name == "POPcoins"


# 6. SBI Cashback 5% capped at ₹5,000/month on ₹1,30,900
def test_06_sbi_cashback_monthly_cap():
    res = evaluate_store_offers(
        store="jiomart", sticker_price=124990, catalog_cards=CATALOG,
        owned_card_names=["SBI Cashback"], now=NOW,
    )
    assert res.best_route.guaranteed_cashback_inr == 5000
    assert res.best_route.effective_guaranteed_inr == 119990


# 7. SBI Cashback uncapped below ₹1,00,000 (OnePlus 13s ₹67,997 -> ₹3,399)
def test_07_sbi_cashback_oneplus13s():
    res = evaluate_store_offers(
        store="amazon_in", sticker_price=67997, catalog_cards=CATALOG,
        owned_card_names=["SBI Cashback"], now=NOW,
    )
    assert res.best_route.guaranteed_cashback_inr == 3399
    assert res.best_route.effective_guaranteed_inr == 64598


# 8. OnePlus 13s Amazon Pay ICICI Prime vs non-Prime
def test_08_oneplus13s_amazon_pay_icici():
    res = evaluate_store_offers(
        store="amazon_in", sticker_price=67997, catalog_cards=CATALOG,
        owned_card_names=["ICICI Amazon Pay"], is_prime_member=True, now=NOW,
    )
    assert res.best_route.wallet_cashback_inr == 3399
    assert "2,039" in (res.best_route.alternate_condition or "")


# 9. Vijay Sales HDFC slab ₹3,500 on ₹1,26,990 + Infinia Layer B on pay_now ₹1,23,490
def test_09_vijaysales_hdfc_slab_plus_infinia_layer_b():
    slab = _make_offer(
        "₹ 3,500 Instant Discount on HDFC Bank EMI Transactions Made on ₹ 1,00,000 to ₹ 1,49,999. 6 months & above tenure.",
        store="vijaysales",
    )
    res = evaluate_store_offers(
        store="vijaysales", sticker_price=126990, merchant_offers=[slab],
        offer_status="OFFERS_READ", catalog_cards=CATALOG, owned_card_names=["HDFC Infinia"], now=NOW,
    )
    assert res.best_route.instant_discount_inr == 3500
    assert res.best_route.pay_now_inr == 123490
    assert res.best_route.points_earned == int((123490 // 150) * 5)  # 4115 RP on actual charged amount!
    assert res.best_route.estimated_rewards_inr == int(Decimal(4115) * Decimal("0.50"))  # 2057


# 10. Slab rejected when price is BELOW min_purchase
def test_10_slab_min_purchase_rejects():
    slab = _make_offer(
        "₹ 3,500 Instant Discount on HDFC Bank EMI Transactions Made on ₹ 1,00,000 to ₹ 1,49,999.",
        store="vijaysales",
    )
    res = evaluate_store_offers(
        store="vijaysales", sticker_price=67997, merchant_offers=[slab],
        catalog_cards=CATALOG, owned_card_names=["HDFC Infinia"], now=NOW,
    )
    assert res.best_route.instant_discount_inr == 0


# 11. Slab rejected when price is ABOVE max_purchase
def test_11_slab_max_purchase_rejects():
    slab = _make_offer(
        "₹ 3,500 Instant Discount on HDFC Bank EMI Transactions Made on ₹ 1,00,000 to ₹ 1,49,999.",
        store="vijaysales",
    )
    res = evaluate_store_offers(
        store="vijaysales", sticker_price=160000, merchant_offers=[slab],
        catalog_cards=CATALOG, owned_card_names=["HDFC Infinia"], now=NOW,
    )
    assert res.best_route.instant_discount_inr == 0


# 12. Capped percentage offer ("10% up to ₹1,000 min ₹5,000") on ₹67,997 -> ₹1,000
def test_12_capped_percentage_offer():
    off = _make_offer("10% instant discount up to ₹1,000 on SBI Card EMI. Min purchase ₹5,000.")
    res = evaluate_store_offers(
        store="amazon_in", sticker_price=67997, merchant_offers=[off],
        catalog_cards=CATALOG, owned_card_names=["SBI Cashback"], now=NOW,
    )
    assert res.best_route.instant_discount_inr == 1000
    assert any(step.cap_applied for step in res.best_route.calculation_trace.steps)


# 13. Excluded card ("Excluding Amazon Pay ICICI") cannot receive ICICI offer
def test_13_excluded_amazon_pay_icici_from_bank_offer():
    off = _make_offer(
        "Flat ₹3,000 instant discount on ICICI Bank Credit Card EMI (Excluding Amazon Pay ICICI Bank Credit Card). Min purchase ₹59,499."
    )
    apay = evaluate_store_offers(
        store="amazon_in", sticker_price=67997, merchant_offers=[off],
        catalog_cards=CATALOG, owned_card_names=["ICICI Amazon Pay"], now=NOW,
    )
    sapp = evaluate_store_offers(
        store="amazon_in", sticker_price=67997, merchant_offers=[off],
        catalog_cards=CATALOG, owned_card_names=["ICICI Sapphiro"], now=NOW,
    )
    assert apay.best_route.instant_discount_inr == 0
    assert sapp.best_route.instant_discount_inr == 3000


# 14. Excluded product category/brand ("Not valid on Apple products")
def test_14_excluded_brand_apple():
    off = UniversalOffer(
        store="vijaysales", offer_id="no_apple", title="Flat ₹5,000 off HDFC Credit Card",
        flat_amount=Decimal("5000"),
        eligible_instruments=classify_eligible_instruments("HDFC Bank Credit Card"),
        product_scope=extract_product_scope("Not valid on Apple products."),
    )
    ip = evaluate_store_offers(
        store="vijaysales", sticker_price=126990, brand="Apple", title="iPhone 17 Pro",
        merchant_offers=[off], catalog_cards=CATALOG, owned_card_names=["HDFC Infinia"], now=NOW,
    )
    op = evaluate_store_offers(
        store="vijaysales", sticker_price=67997, brand="OnePlus", title="OnePlus 13s",
        merchant_offers=[off], catalog_cards=CATALOG, owned_card_names=["HDFC Infinia"], now=NOW,
    )
    assert ip.best_route.instant_discount_inr == 0
    assert ip.bank_credit_offers[0].headline == "Doesn't apply to Apple products"
    assert op.best_route.instant_discount_inr == 5000


# 15. Gift card offer never stacks with direct card payment/rewards
def test_15_gift_card_mutually_exclusive_with_card_route():
    gc = _make_offer("Flat ₹1,190 off on Amazon Shopping Gift Card")
    res = evaluate_store_offers(
        store="amazon_in", sticker_price=67997, merchant_offers=[gc],
        catalog_cards=CATALOG, owned_card_names=["ICICI Amazon Pay"], now=NOW,
    )
    assert res.best_route.instant_discount_inr == 0  # GC cannot combine with direct card route
    assert len(res.gift_card_offers) == 1


# 16. Two instant bank offers never stack together — picks strictly higher one
def test_16_two_instant_discounts_no_double_stack():
    o1 = _make_offer("Flat ₹2,000 instant discount on HDFC Bank Credit Card")
    o2 = _make_offer("Flat ₹3,500 instant discount on HDFC Bank Credit Card EMI")
    res = evaluate_store_offers(
        store="vijaysales", sticker_price=126990, merchant_offers=[o1, o2],
        catalog_cards=CATALOG, owned_card_names=["HDFC Infinia"], now=NOW,
    )
    assert res.best_route.instant_discount_inr == 3500


# 17. Unverified teaser goes to `couldn_t_verify`, never counted
def test_17_teaser_excluded_into_couldnt_verify():
    teaser = _make_offer("Get Upto Rs 15,000 Instant Discount on ICICI Bank Credit Cards EMI", store="vijaysales")
    res = evaluate_store_offers(
        store="vijaysales", sticker_price=126990, merchant_offers=[teaser],
        offer_status="OFFERS_PARTIAL", catalog_cards=CATALOG, owned_card_names=["ICICI Sapphiro"], now=NOW,
    )
    assert res.best_route.instant_discount_inr == 0
    assert len(res.couldn_t_verify) == 1
    assert res.couldn_t_verify[0].headline == "Terms not available"


# 18. Expired offer dropped from totals and lists
def test_18_expired_offer_excluded():
    exp = _make_offer("Flat ₹4,000 instant discount on HDFC Bank Credit Card. Valid till 1 Dec 2026.")
    res = evaluate_store_offers(
        store="amazon_in", sticker_price=130900, merchant_offers=[exp],
        catalog_cards=CATALOG, owned_card_names=["HDFC Infinia"], now=NOW,
    )
    assert res.best_route.instant_discount_inr == 0
    assert res.bank_credit_offers == []


# 19. Cross-sell coupon goes to couldn_t_verify, never counted
def test_19_cross_sell_coupon_excluded():
    cs = _make_offer("Unlock Air fryer coupon 10% off", store="flipkart")
    res = evaluate_store_offers(
        store="flipkart", sticker_price=67997, merchant_offers=[cs],
        catalog_cards=CATALOG, owned_card_names=["Axis Flipkart"], now=NOW,
    )
    assert res.best_route.instant_discount_inr == 0
    assert len(res.couldn_t_verify) == 1


# 20. Amazon Pay ICICI NOT double-counted across Layer A and Layer B
def test_20_amazon_pay_icici_not_double_counted():
    ap = _make_offer("5% cashback on Amazon Pay ICICI Bank Credit Card")
    res = evaluate_store_offers(
        store="amazon_in", sticker_price=130900, merchant_offers=[ap],
        catalog_cards=CATALOG, owned_card_names=["ICICI Amazon Pay"], is_prime_member=True, now=NOW,
    )
    assert res.best_route.wallet_cashback_inr == 6545
    assert res.best_route.guaranteed_cashback_inr == 0


# 21. No owned cards never claims user owns a card
def test_21_no_owned_cards_uses_sticker_and_hint():
    res = evaluate_store_offers(
        store="jiomart", sticker_price=124990, catalog_cards=CATALOG,
        owned_card_names=[], now=NOW,
    )
    assert res.has_owned_cards is False
    assert res.best_route.pay_now_inr == 124990
    assert res.best_route.total_benefit_vs_sticker_inr == 0
    assert res.best_unowned_route is not None


# 22. OneCard Metal real value is 0.2% base (NOT 5%)
def test_22_onecard_metal_real_return():
    res = evaluate_store_offers(
        store="jiomart", sticker_price=100000, catalog_cards=CATALOG,
        owned_card_names=["OneCard Metal"], now=NOW,
    )
    assert res.best_route.points_earned == 2000
    assert res.best_route.estimated_rewards_inr == 200  # ₹0.10/pt


# 23. Axis Atlas user-editable ₹/mile override works
def test_23_axis_atlas_mile_override():
    res = evaluate_store_offers(
        store="jiomart", sticker_price=100000, catalog_cards=CATALOG,
        owned_card_names=["Axis Atlas"], redemption_pref="miles", inr_per_mile=Decimal("2.00"), now=NOW,
    )
    assert res.best_route.points_earned == 2000
    assert res.best_route.estimated_rewards_inr == 4000


# 24. Store re-ranking flips winner when Vijay Sales HDFC slab + Infinia beats JioMart sticker!
def test_24_reranking_flips_winner_from_sticker_to_effective():
    # A full-payment offer: an EMI-only discount or points must not move a store up the list
    vs_slab = _make_offer(
        "₹ 3,500 Instant Discount on HDFC Bank Credit Card Transactions Made on ₹ 1,00,000 to ₹ 1,49,999.",
        store="vijaysales",
    )
    jm = evaluate_store_offers(
        store="jiomart", sticker_price=124990, catalog_cards=CATALOG,
        owned_card_names=["HDFC Infinia"], now=NOW,
    )
    vs = evaluate_store_offers(
        store="vijaysales", sticker_price=126990, merchant_offers=[vs_slab],
        offer_status="OFFERS_READ", catalog_cards=CATALOG, owned_card_names=["HDFC Infinia"], now=NOW,
    )
    am = evaluate_store_offers(
        store="amazon_in", sticker_price=130900, catalog_cards=CATALOG,
        owned_card_names=["HDFC Infinia"], now=NOW,
    )
    ranked = rank_stores_by_effective_price([jm, vs, am], sort_by="effective")
    assert ranked.cheapest_sticker_store == "jiomart"
    assert ranked.cheapest_effective_store == "vijaysales"
    assert "Vijay Sales works out cheapest: ₹1,23,490" in ranked.comparison_headline
    assert ranked.ranked_stores[0].store == "vijaysales"


# 25. retailer_display_name fixes raw slugs
def test_25_retailer_display_names():
    assert retailer_display_name("amazon_in") == "Amazon.in"
    assert retailer_display_name("vijaysales") == "Vijay Sales"
    assert retailer_display_name("jiomart") == "JioMart"
    assert retailer_display_name("reliance_digital") == "Reliance Digital"


# 26. CalculationTrace is populated on every best_route
def test_26_calculation_trace_present_with_formula():
    res = evaluate_store_offers(
        store="amazon_in", sticker_price=130900, catalog_cards=CATALOG,
        owned_card_names=["SBI Cashback"], now=NOW,
    )
    trace = res.best_route.calculation_trace
    assert trace.sticker_price_inr == 130900
    assert trace.effective_guaranteed_inr == 125900
    assert len(trace.steps) >= 3
    assert trace.steps[-1].kind == "total"


# 27. OFFERS_BLOCKED still computes Layer B rewards honestly
def test_27_offers_blocked_still_computes_layer_b_rewards():
    res = evaluate_store_offers(
        store="reliance_digital", sticker_price=128990, offer_status="OFFERS_BLOCKED",
        error_reason="SPA rendered", catalog_cards=CATALOG, owned_card_names=["SBI Cashback"], now=NOW,
    )
    assert res.offer_status == "OFFERS_BLOCKED"
    assert res.best_route.guaranteed_cashback_inr == 5000
    assert len(res.rewards_you_earn) >= 10
    assert "SPA rendered" in res.status_note
