"""Task 5: Actionable Recommendation, "Why not the others?", Price History Context,
and Follow-up Prompts engine.

Replaces vague "Fair price / Price tracking just started" copy with concrete guidance:
  - Best store + best payment method (for user's wallet or best generic naming required card)
  - Pay-now vs post-purchase cashback vs effective price
  - 2-3 numbered checkout steps
  - One explicit caveat that could make this recommendation wrong
  - "Why not the others?" entry covering every checked store
  - Honest price-history context (high/low/typical, or exact days of data collected)
  - Contextual follow-up prompts (exchange, upcoming sale, compare sibling/previous model)
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

from app.pricing.fmt import fmt_inr as _fmt_inr
from app.pricing.universal_calculator import UniversalStoreOfferSummary, retailer_display_name
from app.schemas.extraction import BuyWaitVerdictResponse, StoreCheckStatus, StoreRankingChoice


class WhyNotStore(BaseModel):
    store: str
    reason: str
    category: str = "other"  # out_of_stock | different_variant | higher_price | blocked | not_listed | grey_import


class FollowUpPrompt(BaseModel):
    id: str
    label: str
    query_hint: str


class ActionableRecommendation(BaseModel):
    headline: str
    best_store: str
    best_payment_method: str | None = None
    pay_now_inr: float
    effective_price_inr: float
    savings_total_inr: float = 0.0
    arithmetic_line: str = ""
    steps: list[str] = Field(default_factory=list)
    caveat: str
    why_not_others: list[WhyNotStore] = Field(default_factory=list)
    price_history_note: str
    follow_up_prompts: list[FollowUpPrompt] = Field(default_factory=list)


def _derive_previous_model_label(title: str, brand: str | None) -> str | None:
    """Infer a sensible sibling/previous model label (e.g. 'OnePlus 13s' -> 'OnePlus 13', 'iPhone 16' -> 'iPhone 15')."""
    t = (title or "").strip()
    m_suffix = re.search(r"\b([A-Za-z]+\s+\d{1,3})([sSrR]|(?:\s+(?:Pro|Plus|Ultra|Lite|FE)))\b", t)
    if m_suffix:
        return f"{m_suffix.group(1).strip()}"
    m_num = re.search(r"\b([A-Za-z]+\s+)(\d{2})\b", t)
    if m_num:
        prev = int(m_num.group(2)) - 1
        if prev >= 10:
            return f"{m_num.group(1)}{prev}"
    if brand:
        return f"previous {brand} model"
    return None


def _build_price_history_note(
    buy_wait: BuyWaitVerdictResponse | dict[str, Any] | None,
    current_price: float,
    created_at: datetime | str | None = None,
) -> str:
    if not buy_wait:
        return "Tracking started today — 1 day of price data collected so far."
    bw = buy_wait.model_dump() if isinstance(buy_wait, BuyWaitVerdictResponse) else buy_wait if isinstance(buy_wait, dict) else vars(buy_wait)
    obs_count = int(bw.get("observation_count") or 0)
    median_90d = bw.get("median_90d")
    atl = bw.get("all_time_low")

    days_tracked = 1
    if created_at:
        try:
            dt = created_at if isinstance(created_at, datetime) else datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            days_tracked = max(1, (datetime.now(timezone.utc) - dt).days + 1)
        except Exception:
            days_tracked = 1

    if obs_count < 3 or not median_90d or median_90d <= 0:
        day_word = "day" if days_tracked == 1 else "days"
        return f"Price tracking started — {days_tracked} {day_word} of data ({obs_count or 1} check{'s' if obs_count != 1 else ''}). Not enough history yet to call it high or low."

    diff_pct = ((current_price - float(median_90d)) / float(median_90d)) * 100.0
    if atl and current_price <= float(atl) * 1.01:
        return f"Near its tracked low ({_fmt_inr(atl)}) across {days_tracked} days ({obs_count} checks) — typical is {_fmt_inr(median_90d)}."
    if diff_pct <= -5.0:
        return f"Low for this product: {abs(diff_pct):.0f}% below its typical {_fmt_inr(median_90d)} across {days_tracked} days."
    if diff_pct >= 5.0:
        return f"High right now: {diff_pct:.0f}% above its typical {_fmt_inr(median_90d)} across {days_tracked} days."
    return f"Typical price: close to the {_fmt_inr(median_90d)} median over {days_tracked} days ({obs_count} checks)."


def _why_not_others(
    ranked_stores: list[StoreRankingChoice],
    store_statuses: list[StoreCheckStatus] | None,
    winner: StoreRankingChoice | None,
    effective: float,
) -> list[WhyNotStore]:
    """Every ranked, blocked or unlisted store, with the one reason it is not the pick."""
    why_not: list[WhyNotStore] = []
    seen_names: set[str] = {winner.store_name.lower()} if winner else set()

    for s in ranked_stores:
        if winner and s.url == winner.url and s.store_name == winner.store_name:
            continue
        key = s.store_name.lower()
        if key in seen_names:
            continue
        seen_names.add(key)

        if not s.in_stock:
            why_not.append(WhyNotStore(store=s.store_name, reason=f"{s.stock_note or 'Out of stock right now'}.", category="out_of_stock"))
        elif s.is_grey_import:
            why_not.append(WhyNotStore(store=s.store_name, reason="International / grey-import unit — check India warranty & 5G bands.", category="grey_import"))
        elif s.title_spec_conflict:
            why_not.append(WhyNotStore(store=s.store_name, reason="Conflicting specs between title and store page — verify on store.", category="different_variant"))
        elif s.store_bucket in ("variant_mismatch", "unverified") or s.price_unconfirmed:
            diff_txt = ", ".join((s.variant_diff_badges or [])[:2]) or "different or unconfirmed variant"
            why_not.append(WhyNotStore(store=s.store_name, reason=f"Not the exact item: {diff_txt}.", category="different_variant"))
        elif not s.stock_confirmed:
            why_not.append(WhyNotStore(store=s.store_name, reason=f"{s.stock_note or 'Stock not confirmed'}.", category="other"))
        elif s.listed_price > effective and effective > 0:
            delta = s.listed_price - effective
            why_not.append(WhyNotStore(store=s.store_name, reason=f"Costs {_fmt_inr(delta)} more after offers ({_fmt_inr(s.listed_price)} listed).", category="higher_price"))
        else:
            why_not.append(WhyNotStore(store=s.store_name, reason="Lower confidence or higher effective cost than winner.", category="other"))

    for st in store_statuses or []:
        key = st.store_name.lower()
        if key in seen_names:
            continue
        if st.status in ("BLOCKED", "TIMEOUT", "PARSE_ERROR"):
            seen_names.add(key)
            why_not.append(WhyNotStore(store=st.store_name, reason=f"Couldn't check ({st.reason.lower()}).", category="blocked"))
        elif st.status == "NOT_DELIVERABLE_TO_PINCODE":
            seen_names.add(key)
            why_not.append(WhyNotStore(store=st.store_name, reason=st.reason, category="not_listed"))
        elif st.status == "NOT_LISTED":
            seen_names.add(key)
            why_not.append(WhyNotStore(store=st.store_name, reason="Exact product not listed on this store.", category="not_listed"))
    return why_not


def _no_confirmed_store(
    ranked_stores: list[StoreRankingChoice],
    store_statuses: list[StoreCheckStatus] | None,
    buy_wait: BuyWaitVerdictResponse | dict[str, Any] | None,
    created_at: datetime | str | None,
) -> ActionableRecommendation:
    exact = [s for s in ranked_stores if s.store_bucket in ("exact_match", "lesser_known_store")]
    maybe = next((s for s in exact if s.in_stock and s.listed_price > 0), None)
    if maybe:
        headline = f"{maybe.store_name} lists it at {_fmt_inr(maybe.listed_price)}, but we could not confirm stock."
        steps = [f"Open {maybe.store_name} and check stock for your pincode before you decide."]
    elif exact:
        headline = "Every store we matched is out of stock for this exact item."
        steps = ["Check again later, or look at the other versions below."]
    else:
        headline = "No store confirmed this exact item yet."
        steps = ["Open a store below and check the version, stock and price there."]
    return ActionableRecommendation(
        headline=headline,
        best_store="",
        pay_now_inr=0.0,
        effective_price_inr=0.0,
        arithmetic_line="",
        steps=steps,
        caveat="We only recommend a store when the exact item, its price and its stock are all confirmed.",
        why_not_others=_why_not_others(ranked_stores, store_statuses, None, 0.0),
        price_history_note=_build_price_history_note(buy_wait, 0.0, created_at=created_at),
    )


def build_actionable_recommendation(
    *,
    product_title: str,
    brand: str | None,
    ranked_stores: list[StoreRankingChoice],
    store_offers: UniversalStoreOfferSummary | None = None,
    store_statuses: list[StoreCheckStatus] | None = None,
    buy_wait: BuyWaitVerdictResponse | dict[str, Any] | None = None,
    created_at: datetime | str | None = None,
    next_sale_name: str | None = None,
) -> ActionableRecommendation:
    """Produce a grounded, transparent buying recommendation + 'Why not the others?' list."""
    # Only a store holding this exact item, in stock, can be recommended. Never fall back to another variant.
    winner = next((s for s in ranked_stores if s.is_overall_winner), None)
    if winner is None:
        return _no_confirmed_store(ranked_stores, store_statuses, buy_wait, created_at)
    if store_offers and store_offers.store_display != retailer_display_name(winner.retailer or winner.store_name):
        store_offers = None  # these offers belong to another store's price

    raw_best_store = winner.store_name if winner else "current store"
    best_store = retailer_display_name(raw_best_store) if ("_" in raw_best_store or raw_best_store == raw_best_store.lower()) else raw_best_store
    base_price = float(winner.listed_price) if (winner and winner.listed_price > 0) else 0.0

    best_method: str | None = None
    pay_now = base_price
    effective = base_price
    savings_total = 0.0
    arith = f"{_fmt_inr(base_price)}" if base_price > 0 else "Price not confirmed"
    steps: list[str] = []
    caveat = "Verify stock, seller rating, and final checkout price before paying."

    best = store_offers.ways_to_pay.best if store_offers else None
    if best and best.saving > 0 and store_offers and store_offers.sticker_price_inr == int(base_price):
        best_method = best.label
        pay_now, effective, savings_total = float(best.pay_now), float(best.final), float(best.saving)
        arith = f"{_fmt_inr(base_price)} - {_fmt_inr(best.saving)} = {_fmt_inr(best.final)}"
        steps = best.steps[:4]
        caveat = f"{'. '.join(best.conditions[:3])}." if best.conditions else "Check the total before you pay."
        headline = f"Buy from {best_store} with {best.label}: pay {_fmt_inr(best.pay_now)} now" + (
            f", get {_fmt_inr(best.back_later)} back later." if best.back_later else ".")
    else:
        if base_price > 0:
            headline = f"Buy from {best_store} at {_fmt_inr(base_price)}: the lowest confirmed price for this exact item."
            steps = [
                f"Open {best_store} and double-check the exact variant and seller name.",
                "Enter your delivery pincode to confirm the arrival date.",
                "Check your checkout page for account-specific card or coupon offers before paying.",
            ]
        else:
            headline = f"Open {best_store} to confirm the live price and exact variant before buying."
            steps = [
                f"Open {best_store} and select your exact storage/colour/size.",
                "Confirm stock and delivery date for your pincode.",
            ]
        caveat = "No verified card offer was applied — confirm any bank/EMI discount on checkout, and watch for stock changes."

    why_not = _why_not_others(ranked_stores, store_statuses, winner, effective)
    price_note = _build_price_history_note(buy_wait, base_price, created_at=created_at)

    prev_model = _derive_previous_model_label(product_title, brand)
    prompts = [
        FollowUpPrompt(id="exchange", label="Check exchange offers", query_hint=f"Exchange value for old device on {best_store}"),
        FollowUpPrompt(
            id="sale",
            label="Is a sale coming?",
            query_hint=f"Next sale: {next_sale_name}" if next_sale_name else "Check upcoming Indian festive & bank sales",
        ),
    ]
    if prev_model:
        prompts.append(
            FollowUpPrompt(
                id="compare_prev",
                label=f"Compare with {prev_model}",
                query_hint=f"Compare specs and price against {prev_model}",
            )
        )

    return ActionableRecommendation(
        headline=headline,
        best_store=best_store,
        best_payment_method=best_method,
        pay_now_inr=pay_now,
        effective_price_inr=effective,
        savings_total_inr=savings_total,
        arithmetic_line=arith,
        steps=steps,
        caveat=caveat,
        why_not_others=why_not,
        price_history_note=price_note,
        follow_up_prompts=prompts,
    )
