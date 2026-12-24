"""Workstream 1 & 4: Universal Deterministic Offer + Reward Calculator.

Evaluates BOTH layers for EVERY verified exact store row:
  - Layer A: Merchant offers returned by `offer_adapters.py` (instant discounts,
    bank/debit/EMI offers, cashback, gift cards, coupons)
  - Layer B: Card-intrinsic rewards from `rewards_registry.py` (apply at every
    store, floored to earn unit, 3-tier redemption valuations)

Strict deterministic step pipeline (zero LLM math):
  1. Eligibility check (card variant / issuer / network / credit-vs-debit / exclusions)
  2. Product scope check (excluded brands/categories/SKUs, included brands)
  3. Min / max purchase check (incl. range slabs like ₹1,00,000–₹1,49,999)
  4. Rate / flat / cap calculation (Decimal ROUND_DOWN, never rounds up)
  5. Payment mode (EMI vs non-EMI, tenure note)
  6. Stacking & mutual exclusion (one instant discount per tx; gift cards exclusive
     with direct card offers/rewards; no double-counting Amazon Pay ICICI 5%/3%)
  7. Floor-to-earn-unit & rupee rounding + full `CalculationTrace`
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.pricing.offer_eligibility import (
    CardEligibilityMatch,
    OfferStatus,
    UniversalOffer,
    evaluate_product_scope,
    format_who_gets_it,
    is_card_eligible_for_offer,
    match_offer_to_db_cards,
)
from app.pricing.rewards_registry import (
    REWARD_PROGRAMS,
    RedemptionPreference,
    RewardEarnResult,
    calculate_intrinsic_reward,
    find_program_for_card,
)
from app.pricing.fmt import fmt_inr as _fmt_inr, format_freshness_label
from app.pricing.ways_to_pay import CardReward, GiftCardRate, WaysToPay, build_ways_to_pay

ZERO = Decimal("0")
IST = timezone(timedelta(hours=5, minutes=30))
RUPEE = Decimal("1")

RETAILER_DISPLAY_NAMES: dict[str, str] = {
    "amazon_in": "Amazon.in",
    "amazon": "Amazon.in",
    "flipkart": "Flipkart",
    "jiomart": "JioMart",
    "vijaysales": "Vijay Sales",
    "vijay_sales": "Vijay Sales",
    "croma": "Croma",
    "reliance_digital": "Reliance Digital",
    "reliancedigital": "Reliance Digital",
    "tatacliq": "Tata CLiQ",
    "tata_cliq": "Tata CLiQ",
    "myntra": "Myntra",
    "ajio": "AJIO",
    "nykaa": "Nykaa",
    "meesho": "Meesho",
    "oneplus": "OnePlus Store",
    "oneplus_in": "OnePlus Store",
    "poorvika": "Poorvika",
    "sangeetha": "Sangeetha Mobiles",
    "digihaat": "DigiHaat",
    "swiftronics": "Swiftronics",
    "swiftronicsinc_com": "Swiftronics",
    "93mobiles_com": "93Mobiles",
    "paiinternational": "Pai International",
    "bigcmobiles": "BigC Mobiles",
    "indiaistore": "India iStore",
    "aptronixindia": "Aptronix",
    "redingtononline": "Redington Online",
}


def retailer_display_name(slug: str | None) -> str:
    if not slug:
        return "Store"
    low = slug.strip().lower().replace("-", "_")
    if low in RETAILER_DISPLAY_NAMES:
        return RETAILER_DISPLAY_NAMES[low]
    for key, label in RETAILER_DISPLAY_NAMES.items():
        if key in low:
            return label
    cleaned = slug.replace("_com", "").replace("_in", "").replace("_", " ").strip()
    return " ".join(part.capitalize() for part in cleaned.split()) or slug


def _floor_inr(val: Decimal) -> Decimal:
    return max(ZERO, val.quantize(RUPEE, rounding=ROUND_DOWN))


class CalculationStep(BaseModel):
    label: str
    formula: str
    amount_inr: int
    cap_applied: bool = False
    kind: Literal["sticker", "instant", "guaranteed_cashback", "wallet_cashback", "estimated_reward", "total"]
    source_url: str = ""
    checked_at: str = ""


class CalculationTrace(BaseModel):
    store: str
    store_display: str
    card_name: str
    sticker_price_inr: int
    pay_now_inr: int
    effective_guaranteed_inr: int
    effective_after_wallet_inr: int
    effective_estimated_inr: int
    redemption_preference: str
    assumption_note: str = ""
    steps: list[CalculationStep] = Field(default_factory=list)


class EvaluatedOfferItem(BaseModel):
    offer_id: str
    store: str
    title: str
    group: str
    benefit_type: str
    headline: str
    who_gets_it: str
    how_much: str
    minimum_text: str
    payment_mode_label: str
    what_you_receive: str
    valid_till: str | None = None
    limits: str | None = None
    source_url: str = ""
    checked_at: str
    freshness_label: str
    supporting_clause: str = ""
    conflict_note: str | None = None
    is_guaranteed: bool = False
    is_estimated: bool = False
    merchant_locked: str | None = None
    liquidity_note: str | None = None
    eligible_for_product: bool = True
    product_ineligible_reason: str | None = None
    eligible_for_price: bool = True
    price_ineligible_reason: str | None = None
    computed_amount_inr: int | None = None
    cap_applied: bool = False
    terms_complete: bool = True
    missing_terms_reason: str | None = None
    matches_user_card: bool = False
    matching_user_cards: list[str] = Field(default_factory=list)
    db_card_matches: list[CardEligibilityMatch] = Field(default_factory=list)
    condition_assumed: str | None = None
    alternate_condition: str | None = None
    is_expired: bool = False
    # Layer B reward fields (populated for REWARD_POINTS / COINS / intrinsic rows)
    layer: Literal["merchant_offer", "card_reward"] = "merchant_offer"
    units_earned: int = 0
    unit_name: str = ""
    redemption_breakdown: list[dict] = Field(default_factory=list)
    conservative_inr: int | None = None
    typical_inr: int | None = None
    best_case_inr: int | None = None
    best_use_reason: str = ""
    devaluation_note: str | None = None
    last_verified: str | None = None


class CardPaymentRoute(BaseModel):
    card_name: str
    bank_name: str
    card_network: str
    is_owned: bool
    pay_now_inr: int
    instant_discount_inr: int = 0
    guaranteed_cashback_inr: int = 0
    wallet_cashback_inr: int = 0
    wallet_merchant_lock: str | None = None
    estimated_rewards_inr: int = 0
    effective_guaranteed_inr: int
    effective_after_wallet_inr: int
    effective_estimated_inr: int
    total_benefit_vs_sticker_inr: int
    points_earned: int = 0
    unit_name: str = ""
    applied_merchant_offer_id: str | None = None
    applied_merchant_offer_title: str | None = None
    applied_payment_mode: str = "Full payment"
    condition_assumed: str | None = None
    alternate_condition: str | None = None
    redemption_breakdown: list[dict] = Field(default_factory=list)
    best_use_reason: str = ""
    arithmetic_line: str
    summary_line: str
    calculation_trace: CalculationTrace


class UniversalStoreOfferSummary(BaseModel):
    store: str
    store_display: str
    url: str = ""
    offer_status: OfferStatus
    status_note: str = ""
    checked_at: str
    freshness_label: str
    seller_name: str | None = None
    delivery_estimate: str | None = None
    pdp_notes: list[str] = Field(default_factory=list)
    sticker_price_inr: int
    ways_to_pay: WaysToPay
    has_owned_cards: bool = False
    best_route: CardPaymentRoute
    best_unowned_route: CardPaymentRoute | None = None
    all_card_routes: list[CardPaymentRoute] = Field(default_factory=list)
    # Grouped offers (same contract on every store row!)
    offers_for_my_cards: list[EvaluatedOfferItem] = Field(default_factory=list)
    gift_card_offers: list[EvaluatedOfferItem] = Field(default_factory=list)
    bank_credit_offers: list[EvaluatedOfferItem] = Field(default_factory=list)
    bank_debit_offers: list[EvaluatedOfferItem] = Field(default_factory=list)
    emi_offers: list[EvaluatedOfferItem] = Field(default_factory=list)
    wallet_upi_coupons: list[EvaluatedOfferItem] = Field(default_factory=list)
    rewards_you_earn: list[EvaluatedOfferItem] = Field(default_factory=list)
    couldn_t_verify: list[EvaluatedOfferItem] = Field(default_factory=list)


class StoreRankingResult(BaseModel):
    cheapest_sticker_store: str | None = None
    cheapest_sticker_display: str | None = None
    cheapest_sticker_price_inr: int | None = None
    cheapest_effective_store: str | None = None
    cheapest_effective_display: str | None = None
    cheapest_effective_price_inr: int | None = None
    comparison_headline: str = ""
    ranked_stores: list[UniversalStoreOfferSummary] = Field(default_factory=list)


def _payment_mode_label(offer: UniversalOffer) -> str:
    if offer.emi_only:
        if offer.min_tenure_months:
            return f"EMI only ({offer.min_tenure_months}+ months)"
        if offer.allowed_tenures:
            return f"EMI only ({'/'.join(str(t) for t in offer.allowed_tenures)}m)"
        return "EMI only"
    if offer.non_emi_only:
        return "Full payment (non-EMI)"
    mapping = {
        "credit_card": "Credit card (full payment)",
        "debit_card": "Debit card (full payment)",
        "upi": "UPI",
        "net_banking": "Net banking",
        "wallet": "Wallet",
        "emi": "EMI",
        "gift_card": "Gift card",
        "any": "Any eligible mode",
    }
    return mapping.get(offer.payment_mode, "Card payment")


def _compute_offer_amount(offer: UniversalOffer, price: Decimal) -> tuple[bool, str | None, Decimal | None, bool, str]:
    """Deterministic step 3 & 4: min/max purchase check, rate/flat, cap, ROUND_DOWN."""
    if not offer.terms_complete:
        return False, offer.missing_terms_reason or "Terms not available", None, False, "Terms not available"
    if offer.is_expired:
        dt = offer.valid_to.isoformat() if offer.valid_to else "past date"
        return False, f"Expired on {dt}", ZERO, False, f"Expired on {dt}"
    if offer.benefit_type in ("NO_COST_EMI", "EXCHANGE_BONUS"):
        return True, None, ZERO, False, "Interest/exchange benefit (not subtracted from item price)"
    if offer.min_purchase is not None and price < offer.min_purchase:
        return False, f"Minimum purchase {_fmt_inr(offer.min_purchase)} (this item is {_fmt_inr(price)})", ZERO, False, ""
    if offer.max_purchase is not None and price > offer.max_purchase:
        return False, f"Applies only up to {_fmt_inr(offer.max_purchase)} (this item is {_fmt_inr(price)})", ZERO, False, ""

    cap_applied = False
    if offer.flat_amount is not None and offer.flat_amount > ZERO:
        amt = min(offer.flat_amount, price)
        how = f"Flat {_fmt_inr(offer.flat_amount)}"
        return True, None, _floor_inr(amt), False, how
    if offer.rate_pct is not None and offer.rate_pct > ZERO:
        raw = price * offer.rate_pct / Decimal("100")
        how = f"{offer.rate_pct:g}%"
        if offer.max_cap is not None and offer.max_cap > ZERO:
            how += f" up to {_fmt_inr(offer.max_cap)}"
            if raw > offer.max_cap:
                raw = offer.max_cap
                cap_applied = True
        amt = _floor_inr(min(raw, price))
        return True, None, amt, cap_applied, how
    return False, "Discount rate or flat amount missing from terms", None, False, "Terms not available"


def _evaluate_merchant_offer(
    offer: UniversalOffer,
    *,
    price: Decimal,
    brand: str | None,
    category: str | None,
    sku: str | None,
    title: str | None,
    catalog_cards: list[dict[str, Any]],
    owned_card_names_low: set[str],
    is_prime_member: bool | None,
    now: datetime,
) -> EvaluatedOfferItem:
    checked_iso = offer.scraped_at.isoformat()
    freshness = format_freshness_label(offer.scraped_at, now=now)

    # Step 2: product scope
    prod_ok, prod_reason = evaluate_product_scope(
        offer.product_scope, brand=brand, category=category, sku=sku, title=title
    )
    # Step 3 & 4: price slab + cap
    price_ok, price_reason, amt_dec, cap_applied, how_much = _compute_offer_amount(offer, price)

    # Special dual-rate condition (Amazon Pay ICICI 5% Prime / 3% non-Prime)
    cond_assumed: str | None = None
    alt_cond: str | None = None
    merchant_locked: str | None = None
    liquidity_note: str | None = None
    if offer.requires_membership == "Amazon Prime" and offer.fallback_rate_pct is not None and offer.rate_pct is not None:
        prime_amt = _floor_inr(price * offer.rate_pct / Decimal("100"))
        non_prime_amt = _floor_inr(price * offer.fallback_rate_pct / Decimal("100"))
        if is_prime_member is False:
            amt_dec = non_prime_amt
            cond_assumed = f"Assumed non-Prime ({offer.fallback_rate_pct:g}%)"
            alt_cond = f"{_fmt_inr(prime_amt)} with Prime ({offer.rate_pct:g}%)"
        else:
            amt_dec = prime_amt
            cond_assumed = f"Assumed Prime active ({offer.rate_pct:g}%)"
            alt_cond = f"{_fmt_inr(non_prime_amt)} without Prime ({offer.fallback_rate_pct:g}%)"
        headline = f"{_fmt_inr(prime_amt)} with Prime · {_fmt_inr(non_prime_amt)} without"
        merchant_locked = "amazon_in"
        liquidity_note = "Spendable only on Amazon.in / Amazon Pay merchants."
    elif not offer.terms_complete or offer.is_cross_sell:
        headline = "Terms not available" if not offer.is_cross_sell else "Cross-sell coupon (excluded)"
    elif not prod_ok:
        headline = prod_reason or "Doesn't apply to this item"
    elif offer.is_expired:
        headline = "Expired"
    elif not price_ok:
        headline = price_reason or "Not eligible at this price"
    elif offer.benefit_type == "NO_COST_EMI":
        headline = "No-cost EMI option"
    elif amt_dec is not None and amt_dec > ZERO:
        suffix = "cashback" if offer.benefit_type == "CASHBACK" else "off"
        headline = f"{_fmt_inr(amt_dec)} {suffix}"
    else:
        headline = offer.title

    if not prod_ok:
        is_guaranteed = False
        is_estimated = False
    elif offer.benefit_type == "INSTANT_DISCOUNT" and offer.terms_complete and price_ok:
        is_guaranteed = True
        is_estimated = False
    elif offer.benefit_type == "CASHBACK" and not merchant_locked and offer.terms_complete and price_ok:
        is_guaranteed = True
        is_estimated = False
    else:
        is_guaranteed = False
        is_estimated = bool(offer.benefit_type in ("REWARD_POINTS", "COINS"))

    db_matches = match_offer_to_db_cards(offer, catalog_cards)
    matching_owned = [
        m.card_name
        for m in db_matches
        if m.eligible and m.card_name.strip().lower() in owned_card_names_low
    ]

    min_txt = "No minimum"
    if offer.min_purchase and offer.max_purchase:
        min_txt = f"{_fmt_inr(offer.min_purchase)} – {_fmt_inr(offer.max_purchase)}"
    elif offer.min_purchase:
        min_txt = f"{_fmt_inr(offer.min_purchase)}"
    elif offer.max_purchase:
        min_txt = f"Up to {_fmt_inr(offer.max_purchase)}"

    receive_txt = offer.payout_form or (
        "Instant deduction at checkout" if offer.benefit_type == "INSTANT_DISCOUNT" else offer.benefit_type.replace("_", " ").title()
    )
    if offer.payout_timing and offer.payout_timing.lower() not in receive_txt.lower():
        receive_txt = f"{receive_txt} · {offer.payout_timing}"

    return EvaluatedOfferItem(
        offer_id=offer.offer_id,
        store=offer.store,
        title=offer.title,
        group=offer.group,
        benefit_type=offer.benefit_type,
        headline=headline,
        who_gets_it=format_who_gets_it(offer.eligible_instruments),
        how_much=how_much if how_much else (offer.missing_terms_reason or "Terms not available"),
        minimum_text=min_txt,
        payment_mode_label=_payment_mode_label(offer),
        what_you_receive=receive_txt,
        valid_till=offer.valid_to.isoformat() if offer.valid_to else None,
        limits=offer.usage_limit,
        source_url=offer.source_url,
        checked_at=checked_iso,
        freshness_label=freshness,
        supporting_clause=offer.eligible_instruments.supporting_clause or offer.product_scope.supporting_clause,
        conflict_note=offer.conflict_note,
        is_guaranteed=is_guaranteed,
        is_estimated=is_estimated,
        merchant_locked=merchant_locked,
        liquidity_note=liquidity_note,
        eligible_for_product=prod_ok,
        product_ineligible_reason=prod_reason,
        eligible_for_price=price_ok,
        price_ineligible_reason=price_reason,
        computed_amount_inr=int(amt_dec) if (amt_dec is not None and prod_ok and price_ok and offer.terms_complete and not offer.is_expired and not offer.is_cross_sell) else None,
        cap_applied=cap_applied,
        terms_complete=offer.terms_complete and not offer.is_cross_sell,
        missing_terms_reason=offer.missing_terms_reason,
        matches_user_card=bool(matching_owned),
        matching_user_cards=matching_owned,
        db_card_matches=db_matches,
        condition_assumed=cond_assumed,
        alternate_condition=alt_cond,
        is_expired=offer.is_expired,
        layer="merchant_offer",
    )


def _reward_to_offer_item(
    res: RewardEarnResult,
    *,
    store: str,
    is_owned: bool,
    now: datetime,
) -> EvaluatedOfferItem:
    checked_iso = now.isoformat()
    if res.guaranteed_cash_inr > ZERO:
        headline = f"{_fmt_inr(res.guaranteed_cash_inr)} cashback"
        receive_txt = "Statement credit (guaranteed cash)"
        comp_amt = int(res.guaranteed_cash_inr)
    elif res.wallet_cashback_inr > ZERO:
        if res.alternate_amount_inr is not None and res.alternate_condition_label:
            if res.condition_assumed and "non-" in res.condition_assumed.lower():
                headline = f"{_fmt_inr(res.alternate_amount_inr)} with Prime · {_fmt_inr(res.wallet_cashback_inr)} without"
            else:
                headline = f"{_fmt_inr(res.wallet_cashback_inr)} with Prime · {_fmt_inr(res.alternate_amount_inr)} without"
        else:
            headline = f"{_fmt_inr(res.wallet_cashback_inr)} wallet balance"
        receive_txt = f"{res.unit_name} (merchant-locked)"
        comp_amt = int(res.wallet_cashback_inr)
    else:
        headline = f"{res.units_earned:,} {res.unit_name} (≈ {_fmt_inr(res.selected_estimated_inr)})"
        receive_txt = f"{res.selected_preference.title()} estimate: ≈ {_fmt_inr(res.selected_estimated_inr)}"
        comp_amt = int(res.selected_estimated_inr)

    alt_cond = None
    if res.alternate_condition_label and res.alternate_amount_inr is not None:
        alt_cond = f"{res.alternate_condition_label}: {_fmt_inr(res.alternate_amount_inr)}"

    return EvaluatedOfferItem(
        offer_id=f"rew_{store}_{res.program_id}",
        store=store,
        title=f"{res.card_name} rewards",
        group="REWARDS",
        benefit_type="CASHBACK" if res.is_guaranteed_cash else ("COINS" if "coin" in res.unit_name.lower() else "REWARD_POINTS"),
        headline=headline,
        who_gets_it=res.card_name,
        how_much=res.formula,
        minimum_text="No minimum",
        payment_mode_label="Full payment (direct card spend)",
        what_you_receive=receive_txt,
        limits=res.cap_note,
        source_url=res.source_url,
        checked_at=checked_iso,
        freshness_label=f"Program verified {res.last_verified}",
        supporting_clause=res.best_use_reason,
        is_guaranteed=res.is_guaranteed_cash,
        is_estimated=(not res.is_guaranteed_cash and not res.merchant_locked),
        merchant_locked=res.merchant_locked,
        liquidity_note=res.liquidity_note,
        computed_amount_inr=comp_amt,
        cap_applied=res.cap_applied,
        terms_complete=True,
        matches_user_card=is_owned,
        matching_user_cards=[res.card_name] if is_owned else [],
        condition_assumed=res.condition_assumed,
        alternate_condition=alt_cond,
        layer="card_reward",
        units_earned=res.units_earned,
        unit_name=res.unit_name,
        redemption_breakdown=res.redemption_breakdown,
        conservative_inr=int(res.conservative_value_inr),
        typical_inr=int(res.typical_value_inr),
        best_case_inr=int(res.best_case_value_inr),
        best_use_reason=res.best_use_reason,
        devaluation_note=res.devaluation_note,
        last_verified=res.last_verified,
    )


def _compute_card_route(
    *,
    store: str,
    store_display: str,
    sticker_price: Decimal,
    card: dict[str, Any],
    is_owned: bool,
    merchant_offers: list[UniversalOffer],
    brand: str | None,
    category: str | None,
    sku: str | None,
    title: str | None,
    redemption_pref: RedemptionPreference,
    inr_per_mile: Decimal | None,
    is_prime_member: bool | None,
    now: datetime,
) -> CardPaymentRoute:
    """Compute the single best valid payment route for `(store, card)` with zero double-counting."""
    card_name = str(card.get("card_name", ""))
    bank_name = str(card.get("bank_name", ""))
    card_network = str(card.get("card_network", "visa"))
    card_type = card.get("card_type", "credit_card")

    best_instant: tuple[Decimal, UniversalOffer | None, bool] = (ZERO, None, False)
    best_merchant_cb: tuple[Decimal, UniversalOffer | None, bool] = (ZERO, None, False)

    for o in merchant_offers:
        if not o.terms_complete or o.is_expired or o.is_cross_sell:
            continue
        if o.group in ("GIFT_CARD", "UPI_WALLET", "COUPON"):
            # Gift cards, UPI/wallets (e.g. MobiKwik), and coupons are mutually exclusive with direct credit/debit card routes
            continue
        elig = is_card_eligible_for_offer(
            o, card_name=card_name, bank_name=bank_name, card_network=card_network, card_type=card_type
        )
        if not elig.eligible:
            continue
        prod_ok, _ = evaluate_product_scope(o.product_scope, brand=brand, category=category, sku=sku, title=title)
        if not prod_ok:
            continue
        price_ok, _, amt_dec, cap_ap, _ = _compute_offer_amount(o, sticker_price)
        if not price_ok or amt_dec is None or amt_dec <= ZERO:
            continue
        if o.benefit_type == "INSTANT_DISCOUNT":
            if amt_dec > best_instant[0]:
                best_instant = (amt_dec, o, cap_ap)
        elif o.benefit_type == "CASHBACK":
            # Avoid double-counting Amazon Pay ICICI cashback if handled by Layer B rewards registry
            if o.requires_membership == "Amazon Prime" and "amazon pay" in card_name.lower():
                continue
            if amt_dec > best_merchant_cb[0]:
                best_merchant_cb = (amt_dec, o, cap_ap)

    instant_amt, instant_offer, instant_cap = best_instant
    pay_now = _floor_inr(max(ZERO, sticker_price - instant_amt))

    # Layer B intrinsic card reward computed on `pay_now` (the actual amount charged to the card!)
    program = find_program_for_card(card_name, bank_name)
    reward_res: RewardEarnResult | None = None
    if program is not None:
        reward_res = calculate_intrinsic_reward(
            program,
            pay_now,
            store,
            redemption_pref=redemption_pref,
            is_prime_member=is_prime_member,
            inr_per_mile_override=inr_per_mile,
        )

    guaranteed_cb = best_merchant_cb[0]
    wallet_cb = ZERO
    wallet_lock: str | None = None
    est_rewards = ZERO
    units_earned = 0
    unit_name = ""
    cond_assumed: str | None = None
    alt_cond: str | None = None
    red_breakdown: list[dict] = []
    best_use_reason = ""

    steps: list[CalculationStep] = [
        CalculationStep(
            label="Sticker price",
            formula=f"Listed price on {store_display}",
            amount_inr=int(_floor_inr(sticker_price)),
            kind="sticker",
            checked_at=now.isoformat(),
        )
    ]

    if instant_offer and instant_amt > ZERO:
        steps.append(
            CalculationStep(
                label=instant_offer.title[:80],
                formula=(
                    f"Flat {_fmt_inr(instant_offer.flat_amount)}"
                    if instant_offer.flat_amount
                    else f"{instant_offer.rate_pct:g}% of {_fmt_inr(sticker_price)}"
                    + (f" capped at {_fmt_inr(instant_offer.max_cap)}" if instant_cap and instant_offer.max_cap else "")
                ),
                amount_inr=-int(instant_amt),
                cap_applied=instant_cap,
                kind="instant",
                source_url=instant_offer.source_url,
                checked_at=instant_offer.scraped_at.isoformat(),
            )
        )

    if best_merchant_cb[1] and best_merchant_cb[0] > ZERO:
        mcb = best_merchant_cb[1]
        steps.append(
            CalculationStep(
                label=mcb.title[:80],
                formula=f"Merchant cashback ({mcb.payout_timing or 'statement credit'})",
                amount_inr=-int(best_merchant_cb[0]),
                cap_applied=best_merchant_cb[2],
                kind="guaranteed_cashback",
                source_url=mcb.source_url,
                checked_at=mcb.scraped_at.isoformat(),
            )
        )

    if reward_res is not None:
        units_earned = reward_res.units_earned
        unit_name = reward_res.unit_name
        cond_assumed = reward_res.condition_assumed
        if reward_res.alternate_condition_label and reward_res.alternate_amount_inr is not None:
            alt_cond = f"{reward_res.alternate_condition_label}: {_fmt_inr(reward_res.alternate_amount_inr)}"
        red_breakdown = reward_res.redemption_breakdown
        best_use_reason = reward_res.best_use_reason
        if reward_res.guaranteed_cash_inr > ZERO:
            guaranteed_cb += reward_res.guaranteed_cash_inr
            steps.append(
                CalculationStep(
                    label=f"{reward_res.card_name} cashback",
                    formula=reward_res.formula,
                    amount_inr=-int(reward_res.guaranteed_cash_inr),
                    cap_applied=reward_res.cap_applied,
                    kind="guaranteed_cashback",
                    source_url=reward_res.source_url,
                    checked_at=reward_res.last_verified,
                )
            )
        if reward_res.wallet_cashback_inr > ZERO:
            wallet_cb += reward_res.wallet_cashback_inr
            wallet_lock = reward_res.merchant_locked
            steps.append(
                CalculationStep(
                    label=f"{reward_res.card_name} ({reward_res.unit_name})",
                    formula=reward_res.formula + " — spendable only on Amazon.in",
                    amount_inr=-int(reward_res.wallet_cashback_inr),
                    cap_applied=reward_res.cap_applied,
                    kind="wallet_cashback",
                    source_url=reward_res.source_url,
                    checked_at=reward_res.last_verified,
                )
            )
        if reward_res.selected_estimated_inr > ZERO:
            est_rewards += reward_res.selected_estimated_inr
            steps.append(
                CalculationStep(
                    label=f"{reward_res.card_name} ({reward_res.selected_preference})",
                    formula=f"{reward_res.formula} ≈ {_fmt_inr(reward_res.selected_estimated_inr)} ({reward_res.selected_preference})",
                    amount_inr=-int(reward_res.selected_estimated_inr),
                    cap_applied=reward_res.cap_applied,
                    kind="estimated_reward",
                    source_url=reward_res.source_url,
                    checked_at=reward_res.last_verified,
                )
            )

    eff_guaranteed = _floor_inr(max(ZERO, pay_now - guaranteed_cb))
    eff_after_wallet = _floor_inr(max(ZERO, eff_guaranteed - wallet_cb))
    eff_estimated = _floor_inr(max(ZERO, eff_after_wallet - est_rewards))
    total_benefit = _floor_inr(max(ZERO, sticker_price - eff_estimated))

    steps.append(
        CalculationStep(
            label="Estimated effective price",
            formula=(
                f"{_fmt_inr(sticker_price)}"
                + (f" - {_fmt_inr(instant_amt)} instant" if instant_amt > ZERO else "")
                + (f" - {_fmt_inr(guaranteed_cb)} cashback" if guaranteed_cb > ZERO else "")
                + (f" - {_fmt_inr(wallet_cb)} store wallet" if wallet_cb > ZERO else "")
                + (f" - ≈{_fmt_inr(est_rewards)} rewards" if est_rewards > ZERO else "")
                + f" = {_fmt_inr(eff_estimated)}"
            ),
            amount_inr=int(eff_estimated),
            kind="total",
            checked_at=now.isoformat(),
        )
    )

    parts = [f"Pay now {_fmt_inr(pay_now)}"]
    if instant_amt > ZERO:
        parts.append(f"instant {_fmt_inr(instant_amt)}")
    if guaranteed_cb > ZERO:
        parts.append(f"cashback {_fmt_inr(guaranteed_cb)}")
    if wallet_cb > ZERO:
        parts.append(f"wallet {_fmt_inr(wallet_cb)} (Amazon only)")
    if est_rewards > ZERO:
        parts.append(f"{units_earned:,} {unit_name} ≈ {_fmt_inr(est_rewards)} ({redemption_pref})")

    trace = CalculationTrace(
        store=store,
        store_display=store_display,
        card_name=card_name,
        sticker_price_inr=int(_floor_inr(sticker_price)),
        pay_now_inr=int(pay_now),
        effective_guaranteed_inr=int(eff_guaranteed),
        effective_after_wallet_inr=int(eff_after_wallet),
        effective_estimated_inr=int(eff_estimated),
        redemption_preference=redemption_pref,
        assumption_note=cond_assumed or (
            f"Rewards valued at '{redemption_pref}' redemption tier (not best case)." if est_rewards > ZERO else ""
        ),
        steps=steps,
    )

    return CardPaymentRoute(
        card_name=card_name,
        bank_name=bank_name,
        card_network=card_network,
        is_owned=is_owned,
        pay_now_inr=int(pay_now),
        instant_discount_inr=int(instant_amt),
        guaranteed_cashback_inr=int(guaranteed_cb),
        wallet_cashback_inr=int(wallet_cb),
        wallet_merchant_lock=wallet_lock,
        estimated_rewards_inr=int(est_rewards),
        effective_guaranteed_inr=int(eff_guaranteed),
        effective_after_wallet_inr=int(eff_after_wallet),
        effective_estimated_inr=int(eff_estimated),
        total_benefit_vs_sticker_inr=int(total_benefit),
        points_earned=units_earned,
        unit_name=unit_name,
        applied_merchant_offer_id=instant_offer.offer_id if instant_offer else None,
        applied_merchant_offer_title=instant_offer.title if instant_offer else None,
        applied_payment_mode=_payment_mode_label(instant_offer) if instant_offer else "Full payment",
        condition_assumed=cond_assumed,
        alternate_condition=alt_cond,
        redemption_breakdown=red_breakdown,
        best_use_reason=best_use_reason,
        arithmetic_line=steps[-1].formula,
        summary_line=" · ".join(parts),
        calculation_trace=trace,
    )


def _own_reward(
    card: dict[str, Any], price: Decimal, store: str, pref: RedemptionPreference, is_prime_member: bool | None, inr_per_mile: Decimal | None,
) -> CardReward:
    """What a card returns by itself. Points stay a note."""
    program = find_program_for_card(str(card.get("card_name", "")), str(card.get("bank_name", "")))
    if program is None:
        return CardReward()
    # Unknown Prime status gets the lower rate: a promise the shopper may not qualify for is worse than a modest one.
    r = calculate_intrinsic_reward(program, price, store, redemption_pref=pref, is_prime_member=bool(is_prime_member), inr_per_mile_override=inr_per_mile)
    money = r.guaranteed_cash_inr + r.wallet_cashback_inr
    if money > ZERO:
        notes = [f"{_fmt_inr(r.alternate_amount_inr)} with Prime" if r.alternate_amount_inr and not is_prime_member else "", r.cap_note or ""]
        return CardReward(money, r.unit_name if r.wallet_cashback_inr else "cashback on the card bill", ". ".join(n for n in notes if n))
    if r.units_earned:
        points, worth = f"{r.units_earned:,} {r.unit_name}", int(r.selected_estimated_inr)
        return CardReward(note=f"Earns {points}, worth about {_fmt_inr(r.selected_estimated_inr)}. Not counted in the price.", points=points, points_value=worth)
    return CardReward()


def _default_catalog_cards() -> list[dict[str, Any]]:
    return [
        {
            "card_name": p.card_name,
            "bank_name": p.bank_name,
            "card_network": p.card_network,
            "card_type": p.card_type,
        }
        for p in REWARD_PROGRAMS
    ]


def evaluate_store_offers(
    *,
    store: str,
    url: str = "",
    sticker_price: Decimal | float | int,
    merchant_offers: list[UniversalOffer] | None = None,
    unverified_offers: list[UniversalOffer] | None = None,
    offer_status: OfferStatus = "NO_OFFERS_FOUND",
    checked_at: datetime | None = None,
    seller_name: str | None = None,
    delivery_estimate: str | None = None,
    pdp_notes: list[str] | None = None,
    error_reason: str | None = None,
    brand: str | None = None,
    category: str | None = None,
    sku: str | None = None,
    title: str | None = None,
    catalog_cards: list[dict[str, Any]] | None = None,
    owned_card_names: list[str] | None = None,
    redemption_pref: RedemptionPreference = "typical",
    inr_per_mile: Decimal | float | None = None,
    is_prime_member: bool | None = None,
    gift_cards: list[GiftCardRate] | None = None,
    fee: int = 0,
    fee_label: str = "",
    now: datetime | None = None,
) -> UniversalStoreOfferSummary:
    """Compute full Layer A + Layer B offers, card routes, and grouped tiles for ONE store."""
    ref_now = now or datetime.now(timezone.utc)
    checked_ts = checked_at or ref_now
    price_dec = _floor_inr(Decimal(str(sticker_price)))
    display = retailer_display_name(store)
    mile_dec = Decimal(str(inr_per_mile)) if inr_per_mile is not None else None

    cards = catalog_cards if catalog_cards else _default_catalog_cards()
    owned_low = {n.strip().lower() for n in (owned_card_names or []) if n and n.strip()}
    # Match owned names leniently via reward program canonical name
    canonical_owned: set[str] = set(owned_low)
    for n in list(owned_low):
        prog = find_program_for_card(n)
        if prog:
            canonical_owned.add(prog.card_name.strip().lower())

    m_offers = list(merchant_offers or [])
    u_offers = list(unverified_offers or [])

    # 1. Evaluate all Layer A merchant offers
    eval_verified: list[EvaluatedOfferItem] = []
    couldn_t_verify: list[EvaluatedOfferItem] = []
    for o in m_offers:
        ev = _evaluate_merchant_offer(
            o,
            price=price_dec,
            brand=brand,
            category=category,
            sku=sku,
            title=title,
            catalog_cards=cards,
            owned_card_names_low=canonical_owned,
            is_prime_member=is_prime_member,
            now=ref_now,
        )
        if not ev.terms_complete:
            couldn_t_verify.append(ev)
        elif not ev.is_expired:
            eval_verified.append(ev)

    for uo in u_offers:
        ev_u = _evaluate_merchant_offer(
            uo,
            price=price_dec,
            brand=brand,
            category=category,
            sku=sku,
            title=title,
            catalog_cards=cards,
            owned_card_names_low=canonical_owned,
            is_prime_member=is_prime_member,
            now=ref_now,
        )
        couldn_t_verify.append(ev_u)

    # 2. Evaluate Layer B intrinsic rewards across every card in registry/catalog
    rewards_items: list[EvaluatedOfferItem] = []
    seen_progs: set[str] = set()
    for c in cards:
        prog = find_program_for_card(str(c.get("card_name", "")), str(c.get("bank_name", "")))
        if prog is None or prog.program_id in seen_progs:
            continue
        seen_progs.add(prog.program_id)
        is_owned = prog.card_name.strip().lower() in canonical_owned or str(c.get("card_name", "")).strip().lower() in canonical_owned
        rr = calculate_intrinsic_reward(
            prog,
            price_dec,
            store,
            redemption_pref=redemption_pref,
            is_prime_member=is_prime_member,
            inr_per_mile_override=mile_dec,
        )
        rewards_items.append(_reward_to_offer_item(rr, store=store, is_owned=is_owned, now=checked_ts))
    # Sort rewards: owned cards first, then guaranteed cash, then highest typical value
    rewards_items.sort(key=lambda x: (not x.matches_user_card, not x.is_guaranteed, -(x.computed_amount_inr or 0)))

    # 3. Group into identical buckets across every store row
    gift_card_rows = [x for x in eval_verified if x.group == "GIFT_CARD"]
    bank_credit = [x for x in eval_verified if x.group == "BANK_CREDIT"]
    bank_debit = [x for x in eval_verified if x.group == "BANK_DEBIT"]
    emi = [x for x in eval_verified if x.group == "EMI"]
    wallet_upi = [x for x in eval_verified if x.group in ("UPI_WALLET", "COUPON")]

    for grp in (gift_card_rows, bank_credit, bank_debit, emi, wallet_upi):
        grp.sort(key=lambda x: (not x.eligible_for_product, not x.matches_user_card, not x.eligible_for_price, -(x.computed_amount_inr or 0)))

    offers_for_my_cards = [
        x for x in (eval_verified + rewards_items)
        if x.matches_user_card and x.eligible_for_product and x.eligible_for_price
    ]
    offers_for_my_cards.sort(key=lambda x: (not x.is_guaranteed, -(x.computed_amount_inr or 0)))

    # 4. Compute payment routes for every card (for ranking + "Show all cards" switch)
    all_routes: list[CardPaymentRoute] = []
    seen_card_keys: set[str] = set()
    for c in cards:
        cn = str(c.get("card_name", "")).strip()
        if not cn or cn.lower() in seen_card_keys:
            continue
        seen_card_keys.add(cn.lower())
        is_owned = cn.lower() in canonical_owned
        all_routes.append(
            _compute_card_route(
                store=store,
                store_display=display,
                sticker_price=price_dec,
                card=c,
                is_owned=is_owned,
                merchant_offers=m_offers,
                brand=brand,
                category=category,
                sku=sku,
                title=title,
                redemption_pref=redemption_pref,
                inr_per_mile=mile_dec,
                is_prime_member=is_prime_member,
                now=checked_ts,
            )
        )
    all_routes.sort(key=lambda r: (r.effective_estimated_inr, r.effective_guaranteed_inr, r.pay_now_inr))

    owned_routes = [r for r in all_routes if r.is_owned]
    if owned_routes:
        best_route = owned_routes[0]
        best_unowned = next((r for r in all_routes if not r.is_owned and r.effective_estimated_inr < best_route.effective_estimated_inr), None)
    else:
        # No owned cards saved: never pretend user owns a card — show plain sticker route as best_route + best unowned hint
        plain_trace = CalculationTrace(
            store=store,
            store_display=display,
            card_name="No card selected",
            sticker_price_inr=int(price_dec),
            pay_now_inr=int(price_dec),
            effective_guaranteed_inr=int(price_dec),
            effective_after_wallet_inr=int(price_dec),
            effective_estimated_inr=int(price_dec),
            redemption_preference=redemption_pref,
            assumption_note="Add cards to My cards to calculate exact savings.",
            steps=[
                CalculationStep(
                    label="Sticker price",
                    formula=f"Listed price on {display}",
                    amount_inr=int(price_dec),
                    kind="sticker",
                    checked_at=checked_ts.isoformat(),
                )
            ],
        )
        best_route = CardPaymentRoute(
            card_name="No card selected",
            bank_name="",
            card_network="",
            is_owned=False,
            pay_now_inr=int(price_dec),
            effective_guaranteed_inr=int(price_dec),
            effective_after_wallet_inr=int(price_dec),
            effective_estimated_inr=int(price_dec),
            total_benefit_vs_sticker_inr=0,
            arithmetic_line=f"Sticker price {_fmt_inr(price_dec)} (add cards to see discounts & rewards)",
            summary_line=f"Pay {_fmt_inr(price_dec)} — add your cards to see exact savings",
            calculation_trace=plain_trace,
        )
        best_unowned = all_routes[0] if all_routes else None

    freshness = format_freshness_label(checked_ts, now=ref_now)
    if offer_status == "OFFERS_BLOCKED":
        status_note = error_reason or f"Couldn't read merchant offers from {display}; showing card rewards only."
    elif offer_status == "NO_OFFERS_FOUND":
        status_note = f"No offers found on this page, {freshness}. Showing card rewards."
    elif offer_status == "OFFERS_PARTIAL":
        status_note = f"Some offer terms were missing (shown in Couldn't verify), {freshness}."
    else:
        status_note = f"{len(eval_verified)} merchant offers read, {freshness}."

    owned_cards = [c for c in cards if str(c.get("card_name", "")).strip().lower() in canonical_owned]
    ways = build_ways_to_pay(
        store_name=display,
        price=price_dec,
        offers=[*m_offers, *u_offers],
        owned_cards=owned_cards,
        other_cards=[c for c in cards if c not in owned_cards and find_program_for_card(str(c.get("card_name", "")), str(c.get("bank_name", "")))],
        own_reward=lambda card, amount: _own_reward(card, amount, store, redemption_pref, is_prime_member, mile_dec),
        card_pages={p.card_name: p.source_url for p in REWARD_PROGRAMS},
        gift_cards=[g for g in gift_cards or [] if retailer_display_name(g.store) == display],
        is_prime_member=bool(is_prime_member),
        product={"brand": brand, "category": category, "sku": sku, "title": title},
        offers_read=offer_status != "OFFERS_BLOCKED",
        fee=fee,
        fee_label=fee_label,
        today=ref_now.astimezone(IST).date(),
    )

    return UniversalStoreOfferSummary(
        ways_to_pay=ways,
        store=store,
        store_display=display,
        url=url,
        offer_status=offer_status,
        status_note=status_note,
        checked_at=checked_ts.isoformat(),
        freshness_label=freshness,
        seller_name=seller_name,
        delivery_estimate=delivery_estimate,
        pdp_notes=list(pdp_notes or []),
        sticker_price_inr=int(price_dec),
        has_owned_cards=bool(owned_routes),
        best_route=best_route,
        best_unowned_route=best_unowned,
        all_card_routes=all_routes,
        offers_for_my_cards=offers_for_my_cards,
        gift_card_offers=gift_card_rows,
        bank_credit_offers=bank_credit,
        bank_debit_offers=bank_debit,
        emi_offers=emi,
        wallet_upi_coupons=wallet_upi,
        rewards_you_earn=rewards_items,
        couldn_t_verify=couldn_t_verify,
    )


def rank_stores_by_effective_price(
    summaries: list[UniversalStoreOfferSummary],
    *,
    sort_by: Literal["effective", "sticker"] = "effective",
) -> StoreRankingResult:
    """Order stores by what the shopper's best way to pay really costs. Points never decide it."""
    if not summaries:
        return StoreRankingResult()

    by_sticker = sorted(summaries, key=lambda s: s.sticker_price_inr)
    by_effective = sorted(summaries, key=lambda s: (s.ways_to_pay.best.final, s.ways_to_pay.best.pay_now))
    cheapest_s, cheapest_e = by_sticker[0], by_effective[0]
    best = cheapest_e.ways_to_pay.best
    if best.saving:
        headline = f"{cheapest_e.store_display} works out cheapest: {_fmt_inr(best.final)} with {best.label}."
    else:
        headline = f"{cheapest_s.store_display} has the lowest price: {_fmt_inr(cheapest_s.sticker_price_inr)}."
    return StoreRankingResult(
        cheapest_sticker_store=cheapest_s.store,
        cheapest_sticker_display=cheapest_s.store_display,
        cheapest_sticker_price_inr=cheapest_s.sticker_price_inr,
        cheapest_effective_store=cheapest_e.store,
        cheapest_effective_display=cheapest_e.store_display,
        cheapest_effective_price_inr=best.final,
        comparison_headline=headline,
        ranked_stores=by_sticker if sort_by == "sticker" else by_effective,
    )
