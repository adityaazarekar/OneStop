"""Phase 4 Versioned Offers & 5-Gate Deterministic Payment Engine (`backend/app/pricing/offers.py`).

All math uses Python `Decimal` (zero float rounding, zero LLM math).
5-Gate Engine:
  Gate 1: Validity window (`valid_from <= now <= valid_to`), `human_approved=True`, verbatim `raw_terms_span`,
          reject ambiguous "up to"/"upto" claims and cross-sell bundles; isolate cashback/points from instant discount.
  Gate 2: Owned card / payment instrument check (`instrument_id in owned_instruments`).
  Gate 3: Minimum spend threshold (`listed_price >= min_spend`).
  Gate 4: Discount cap & EMI fee/interest deduction (`min(raw_discount, max_discount_cap)`).
  Gate 5: Add mandatory fees (shipping, convenience, payment processing, EMI fees) -> `payable_now`
          reported strictly separately from `post_purchase_value` (cashback / reward points).
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from pydantic import BaseModel, Field

TWOPLACES = Decimal("0.01")
_UPTO_RE = re.compile(r"\bup\s*to\b", re.I)
CROSS_SELL_WORDS = r"when bought with|bundle with|add-on|cross[- ]sell|combo only"
_CROSS_SELL_RE = re.compile(rf"\b({CROSS_SELL_WORDS})\b", re.I)
_UPTO_AMOUNT_RE = re.compile(r"\bup\s*to\s*(?:rs\.?|inr|₹)?\s*(\d[\d,]*(?:\.\d+)?)\s*(%|percent)?", re.I)


def upto_problem(clause: str, value: Decimal, cap: Decimal | None) -> str | None:
    """"10% off up to 1,500" states a fixed rate and a cap. "Up to 10% off" states no rate at all."""
    hits = _UPTO_AMOUNT_RE.findall(clause)
    if len(hits) < len(_UPTO_RE.findall(clause)):
        return "open 'up to' claim"
    for amount, percent in hits:
        n = Decimal(amount.replace(",", ""))
        if percent or value <= 0 or n == value:
            return "the rate itself is 'up to'"
        if cap != n:
            return "the 'up to' amount must be the cap"
    return None


def q2(val: Decimal | int | str) -> Decimal:
    return Decimal(str(val)).quantize(TWOPLACES, rounding=ROUND_HALF_UP)


class VersionedOfferRule(BaseModel):
    rule_id: str
    version: int = 1
    bank: str
    instrument_id: str  # e.g. "hdfc_infinia", "icici_amazon_pay", "sbi_cashback"
    instrument_kind: Literal["credit_card", "debit_card", "upi"] = "credit_card"
    discount_kind: Literal["instant_flat", "instant_percent", "cashback_flat", "cashback_percent", "reward_points"]
    value: Decimal  # INR for flat, percentage (e.g. 10 for 10%) for percent
    max_discount_cap: Decimal | None = None
    min_spend: Decimal = Decimal("0.00")
    emi_only: bool = False
    emi_processing_fee: Decimal = Decimal("0.00")
    emi_interest_cost: Decimal = Decimal("0.00")
    is_upto_ambiguous: bool = False
    is_cross_sell_bundle: bool = False
    valid_from: datetime
    valid_to: datetime
    source_url: str
    raw_terms_span: str
    human_approved: bool = False


class MandatoryFees(BaseModel):
    shipping_fee: Decimal = Decimal("0.00")
    platform_convenience_fee: Decimal = Decimal("0.00")
    payment_gateway_fee: Decimal = Decimal("0.00")

    @property
    def total(self) -> Decimal:
        return q2(self.shipping_fee + self.platform_convenience_fee + self.payment_gateway_fee)


class GateDecisionLog(BaseModel):
    rule_id: str
    accepted_for_instant: bool
    accepted_for_post_purchase: bool
    rejected_gate: str | None = None
    reason: str
    instant_discount_inr: Decimal = Decimal("0.00")
    emi_fees_inr: Decimal = Decimal("0.00")
    post_purchase_inr: Decimal = Decimal("0.00")


class PaymentBreakdown(BaseModel):
    listed_price: Decimal
    instant_discount: Decimal
    mandatory_fees: Decimal
    emi_fees: Decimal
    payable_now: Decimal
    post_purchase_value: Decimal
    applied_instant_rule_id: str | None = None
    applied_post_purchase_rule_id: str | None = None
    gate_logs: list[GateDecisionLog] = Field(default_factory=list)


def _compute_capped_amount(price: Decimal, value: Decimal, is_percent: bool, cap: Decimal | None) -> Decimal:
    raw = (price * value / Decimal("100")) if is_percent else value
    if cap is not None and cap > 0:
        raw = min(raw, cap)
    return q2(max(Decimal("0.00"), min(price, raw)))


def evaluate_offers_five_gates(
    listed_price: Decimal,
    rules: list[VersionedOfferRule],
    *,
    owned_instruments: set[str],
    fees: MandatoryFees | None = None,
    allow_emi: bool = False,
    now: datetime | None = None,
    page_text: str | None = None,
) -> PaymentBreakdown:
    """Run all 5 deterministic gates over `rules` and compute `payable_now` and `post_purchase_value`."""
    price = q2(listed_price)
    fee_obj = fees or MandatoryFees()
    ts = now or datetime.now(timezone.utc)
    logs: list[GateDecisionLog] = []

    best_instant_net = Decimal("0.00")
    best_instant_discount = Decimal("0.00")
    best_instant_emi_fee = Decimal("0.00")
    best_instant_rule: str | None = None

    best_post_val = Decimal("0.00")
    best_post_rule: str | None = None

    for r in rules:
        # --- GATE 1: Approval, validity window, span grounding, "up to" & cross-sell rejection ---
        if not r.human_approved:
            logs.append(GateDecisionLog(rule_id=r.rule_id, accepted_for_instant=False, accepted_for_post_purchase=False,
                                        rejected_gate="gate1_unapproved", reason="human_approved is False"))
            continue
        if not (r.valid_from <= ts <= r.valid_to):
            logs.append(GateDecisionLog(rule_id=r.rule_id, accepted_for_instant=False, accepted_for_post_purchase=False,
                                        rejected_gate="gate1_expired", reason="outside valid_from..valid_to"))
            continue
        if not r.raw_terms_span.strip() or (page_text is not None and r.raw_terms_span not in page_text):
            logs.append(GateDecisionLog(rule_id=r.rule_id, accepted_for_instant=False, accepted_for_post_purchase=False,
                                        rejected_gate="gate1_span_unverified", reason="raw_terms_span not verified"))
            continue
        if r.is_upto_ambiguous or upto_problem(r.raw_terms_span, r.value, r.max_discount_cap):
            logs.append(GateDecisionLog(rule_id=r.rule_id, accepted_for_instant=False, accepted_for_post_purchase=False,
                                        rejected_gate="gate1_upto_rejected", reason="ambiguous 'up to' claim rejected"))
            continue
        if r.is_cross_sell_bundle or _CROSS_SELL_RE.search(r.raw_terms_span):
            logs.append(GateDecisionLog(rule_id=r.rule_id, accepted_for_instant=False, accepted_for_post_purchase=False,
                                        rejected_gate="gate1_cross_sell_rejected", reason="cross-sell/bundle offer rejected"))
            continue

        # --- GATE 2: Owned card / payment instrument ---
        if r.instrument_id not in owned_instruments:
            logs.append(GateDecisionLog(rule_id=r.rule_id, accepted_for_instant=False, accepted_for_post_purchase=False,
                                        rejected_gate="gate2_unowned_instrument", reason=f"{r.instrument_id} not owned"))
            continue

        # --- GATE 3: Minimum spend threshold ---
        if price < q2(r.min_spend):
            logs.append(GateDecisionLog(rule_id=r.rule_id, accepted_for_instant=False, accepted_for_post_purchase=False,
                                        rejected_gate="gate3_min_spend", reason=f"price {price} < min_spend {r.min_spend}"))
            continue

        # --- GATE 4: EMI & Cap Math (strict separation of instant vs cashback/points) ---
        if r.emi_only and not allow_emi:
            logs.append(GateDecisionLog(rule_id=r.rule_id, accepted_for_instant=False, accepted_for_post_purchase=False,
                                        rejected_gate="gate4_emi_disabled", reason="EMI-only rule and allow_emi=False"))
            continue

        emi_fee = q2(r.emi_processing_fee + r.emi_interest_cost) if r.emi_only else Decimal("0.00")

        if r.discount_kind in ("cashback_flat", "cashback_percent", "reward_points"):
            is_pct = r.discount_kind == "cashback_percent"
            post_amt = _compute_capped_amount(price, r.value, is_pct, r.max_discount_cap)
            logs.append(GateDecisionLog(
                rule_id=r.rule_id, accepted_for_instant=False, accepted_for_post_purchase=True,
                rejected_gate=None, reason="post-purchase cashback/points (excluded from payable_now)",
                post_purchase_inr=post_amt,
            ))
            if post_amt > best_post_val:
                best_post_val = post_amt
                best_post_rule = r.rule_id
            continue

        # Instant discount (flat or percent)
        is_pct = r.discount_kind == "instant_percent"
        inst_amt = _compute_capped_amount(price, r.value, is_pct, r.max_discount_cap)
        net_saving = inst_amt - emi_fee
        if net_saving <= Decimal("0.00"):
            logs.append(GateDecisionLog(rule_id=r.rule_id, accepted_for_instant=False, accepted_for_post_purchase=False,
                                        rejected_gate="gate4_emi_exceeds_discount", reason="EMI fees exceed instant discount"))
            continue

        logs.append(GateDecisionLog(
            rule_id=r.rule_id, accepted_for_instant=True, accepted_for_post_purchase=False,
            rejected_gate=None, reason="verified instant discount",
            instant_discount_inr=inst_amt, emi_fees_inr=emi_fee,
        ))
        if net_saving > best_instant_net:
            best_instant_net = net_saving
            best_instant_discount = inst_amt
            best_instant_emi_fee = emi_fee
            best_instant_rule = r.rule_id

    # --- GATE 5: Mandatory fees added to payable_now ---
    mandatory = fee_obj.total
    payable_now = q2(max(Decimal("0.00"), price - best_instant_discount) + mandatory + best_instant_emi_fee)

    return PaymentBreakdown(
        listed_price=price,
        instant_discount=best_instant_discount,
        mandatory_fees=mandatory,
        emi_fees=best_instant_emi_fee,
        payable_now=payable_now,
        post_purchase_value=best_post_val,
        applied_instant_rule_id=best_instant_rule,
        applied_post_purchase_rule_id=best_post_rule,
        gate_logs=logs,
    )


def ingest_terms_markdown_to_rule(
    markdown_text: str,
    *,
    rule_id: str,
    bank: str,
    instrument_id: str,
    source_url: str,
    valid_from: datetime,
    valid_to: datetime,
) -> VersionedOfferRule:
    """Deterministically parse bank T&C text/markdown (e.g. converted via markitdown from a bank PDF)
    into a pending (`human_approved=False`) VersionedOfferRule."""
    span = " ".join(markdown_text.strip().split())
    is_cross = bool(_CROSS_SELL_RE.search(span))
    is_cashback = bool(re.search(r"\bcashback\b", span, re.I))
    is_emi = bool(re.search(r"\bemi\s+only|on\s+emi\s+transactions\b", span, re.I))

    m_pct = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:instant\s+discount|cashback|off)", span, re.I)
    m_flat = re.search(r"(?:flat|instant\s+discount\s+of)\s*(?:rs\.?|inr|₹)\s*([\d,]+)", span, re.I)
    m_cap = re.search(r"(?:max(?:imum)?\s+discount|capped\s+at)\s*(?:of\s*)?(?:rs\.?|inr|₹)\s*([\d,]+)", span, re.I)
    m_min = re.search(r"(?:min(?:imum)?\s+(?:transaction|purchase|spend|order))\s*(?:of\s*)?(?:rs\.?|inr|₹)\s*([\d,]+)", span, re.I)

    if m_pct:
        val = q2(m_pct.group(1))
        kind: Literal["instant_flat", "instant_percent", "cashback_flat", "cashback_percent", "reward_points"] = (
            "cashback_percent" if is_cashback else "instant_percent"
        )
    elif m_flat:
        val = q2(m_flat.group(1).replace(",", ""))
        kind = "cashback_flat" if is_cashback else "instant_flat"
    else:
        val = Decimal("0.00")
        kind = "instant_flat"

    cap = q2(m_cap.group(1).replace(",", "")) if m_cap else None
    min_s = q2(m_min.group(1).replace(",", "")) if m_min else Decimal("0.00")

    return VersionedOfferRule(
        rule_id=rule_id,
        bank=bank,
        instrument_id=instrument_id,
        discount_kind=kind,
        value=val,
        max_discount_cap=cap,
        min_spend=min_s,
        emi_only=is_emi,
        is_upto_ambiguous=bool(upto_problem(span, val, cap)),
        is_cross_sell_bundle=is_cross,
        valid_from=valid_from,
        valid_to=valid_to,
        source_url=source_url,
        raw_terms_span=span,
        human_approved=False,
    )

