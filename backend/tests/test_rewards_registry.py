"""Unit tests for Workstream 3 versioned reward-program registry."""
from __future__ import annotations

from decimal import Decimal

from app.pricing.rewards_registry import (
    REWARD_PROGRAMS,
    calculate_intrinsic_reward,
    find_program_for_card,
)


def test_iphone_17_pro_floor_earn_units_and_valuations():
    price = Decimal("130900")

    # 5 RP per ₹150 on ₹1,30,900 -> floor(130900 / 150) * 5 = 872 * 5 = 4,360 RP
    infinia = find_program_for_card("HDFC Infinia")
    assert infinia is not None
    res_inf = calculate_intrinsic_reward(infinia, price, "jiomart")
    assert res_inf.units_earned == 4360
    assert res_inf.conservative_value_inr == Decimal("1308")  # 4360 * 0.30
    assert res_inf.typical_value_inr == Decimal("2180")       # 4360 * 0.50
    assert res_inf.best_case_value_inr == Decimal("4360")     # 4360 * 1.00
    assert res_inf.selected_estimated_inr == Decimal("2180")  # default typical, never best case!
    assert res_inf.guaranteed_cash_inr == Decimal("0")

    # 10 coins per ₹100 on ₹1,30,900 -> 13,090 POPcoins
    pop = find_program_for_card("YES POP-CLUB Credit Card")
    assert pop is not None
    res_pop = calculate_intrinsic_reward(pop, price, "vijaysales")
    assert res_pop.units_earned == 13090
    assert res_pop.is_estimate is True
    assert res_pop.conservative_value_inr < res_pop.typical_value_inr < res_pop.best_case_value_inr

    # SBI Cashback 5% online capped at ₹2,000 a bill since 1 April 2026
    sbi = find_program_for_card("SBI Cashback")
    assert sbi is not None
    res_sbi = calculate_intrinsic_reward(sbi, price, "jiomart")
    assert res_sbi.guaranteed_cash_inr == Decimal("2000")
    assert res_sbi.cap_applied is True
    assert res_sbi.is_guaranteed_cash is True

    # Amazon Pay ICICI: 5% Prime vs 3% non-Prime, merchant-locked to Amazon Pay balance!
    apay = find_program_for_card("ICICI Amazon Pay")
    assert apay is not None
    res_prime = calculate_intrinsic_reward(apay, price, "amazon_in", is_prime_member=True)
    assert res_prime.wallet_cashback_inr == Decimal("6545")
    assert res_prime.guaranteed_cash_inr == Decimal("0")
    assert res_prime.merchant_locked == "amazon_in"
    assert res_prime.alternate_amount_inr == Decimal("3927")

    # On JioMart, Amazon Pay ICICI only earns 1% base!
    res_jm = calculate_intrinsic_reward(apay, Decimal("124990"), "jiomart")
    assert res_jm.wallet_cashback_inr == Decimal("1249")


def test_axis_atlas_custom_mile_valuation_override():
    atlas = find_program_for_card("Axis Atlas")
    assert atlas is not None
    res = calculate_intrinsic_reward(
        atlas,
        Decimal("100000"),
        "vijaysales",
        redemption_pref="miles",
        inr_per_mile_override=Decimal("2.50"),
    )
    assert res.units_earned == 2000
    assert res.selected_estimated_inr == Decimal("5000")
    assert res.is_estimate is True


def test_onecard_metal_corrected_from_legacy_5pct_to_real_point_value():
    oc = find_program_for_card("OneCard Metal")
    assert oc is not None
    res = calculate_intrinsic_reward(oc, Decimal("10000"), "amazon_in")
    assert res.units_earned == 200
    assert res.typical_value_inr == Decimal("20")  # 0.2% base, NOT 5% cash!


def test_all_programs_have_source_and_last_verified():
    for p in REWARD_PROGRAMS:
        assert p.source_url.startswith("https://")
        assert p.last_verified is not None
        assert len(p.redemption_options) >= 1
