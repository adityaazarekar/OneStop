"""Task 4: Deterministic Per-Store Structured Offer Engine.

All math uses Python `Decimal` with `ROUND_DOWN` (never rounds up an offer or invents missing terms).
Groups every store's offers into:
  - Gift Card Offers (`GIFT_CARD`)
  - Bank/Card Offers — Credit & Debit separately (`BANK_CREDIT`, `BANK_DEBIT`)
  - EMI Offers (`EMI`)
  - UPI / Wallet / Coupon Offers (`UPI_WALLET`, `COUPON`)

Enforces:
  - Minimum purchase checks
  - Percentage caps ("10% up to ₹1,000, min ₹5,000" on ₹67,997 -> ₹1,000)
  - Card exclusions ("Excluding Amazon Pay ICICI Bank Credit Card")
  - Condition-dependent dual rates ("₹3,399 with Prime, ₹2,039 without")
  - Instant discount vs cashback vs reward points/coins vs gift card separation
  - Mutual-exclusion & best-stack arithmetic ("₹67,997 - ₹3,399 cashback = ₹64,598 effective")
  - Freshness labels ("checked 5 min ago") and expired offer filtering
"""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_DOWN, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field

OfferGroup = Literal["GIFT_CARD", "BANK_CREDIT", "BANK_DEBIT", "EMI", "UPI_WALLET", "COUPON"]
BenefitType = Literal["INSTANT_DISCOUNT", "CASHBACK", "REWARD_POINTS", "COINS", "GIFT_CARD_DISCOUNT"]

ZERO = Decimal("0")
CENT = Decimal("0.01")
RUPEE = Decimal("1")


def _d(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        cleaned = re.sub(r"[^\d.]", "", str(val).replace(",", ""))
        if not cleaned:
            return None
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None


def _floor_inr(val: Decimal) -> Decimal:
    return max(ZERO, val.quantize(RUPEE, rounding=ROUND_DOWN))


def _floor_2dp(val: Decimal) -> Decimal:
    return max(ZERO, val.quantize(CENT, rounding=ROUND_DOWN))


def _fmt_inr(val: Decimal | float | int | None) -> str:
    if val is None:
        return "₹0"
    dec = val if isinstance(val, Decimal) else Decimal(str(val))
    whole = int(dec.quantize(RUPEE, rounding=ROUND_DOWN))
    # Indian digit grouping
    s = str(abs(whole))
    if len(s) > 3:
        last3 = s[-3:]
        rest = s[:-3]
        groups = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        s = ",".join(reversed(groups)) + "," + last3
    return f"-₹{s}" if whole < 0 else f"₹{s}"


class ConditionalOfferVariant(BaseModel):
    label: str
    condition: str
    rate_pct: Decimal | None = None
    amount_inr: Decimal
    requires_membership: str | None = None


class StoreOffer(BaseModel):
    id: str
    store: str
    group: OfferGroup
    offer_type: str
    instrument: str
    card_network: str | None = None
    benefit_type: BenefitType
    rate_pct: Decimal | None = None
    flat_amount: Decimal | None = None
    cap: Decimal | None = None
    min_purchase: Decimal | None = None
    emi_only: bool = False
    non_emi_only: bool = False
    tenure: str | None = None
    min_tenure_months: int | None = None
    payment_mode: str = ""
    requires_membership: str | None = None
    validity: str | None = None
    valid_until: date | None = None
    is_expired: bool = False
    exclusions: list[str] = Field(default_factory=list)
    mutually_exclusive_with: list[str] = Field(default_factory=list)
    source_url: str = ""
    raw_terms_text: str = ""
    scraped_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    confidence: Literal["high", "medium", "low"] = "high"
    # Computed fields (deterministic Decimal)
    terms_available: bool = True
    eligible: bool = True
    ineligible_reason: str | None = None
    computed_amount_inr: Decimal | None = None
    points_count: int | None = None
    point_value_assumption: str | None = None
    estimated_value_inr: Decimal | None = None
    conditional_variants: list[ConditionalOfferVariant] = Field(default_factory=list)
    matches_user_card: bool = False
    conflict_note: str | None = None
    display_headline: str = ""
    display_subtitle: str = ""
    arithmetic_line: str = ""


class OfferStackSelection(BaseModel):
    store: str
    listed_price_inr: Decimal
    max_justified_saving_inr: Decimal = ZERO
    winning_offer_ids: list[str] = Field(default_factory=list)
    winning_instrument: str | None = None
    winning_benefit_type: BenefitType | None = None
    requires_user_card: bool = False
    required_card_name: str | None = None
    pay_now_inr: Decimal
    instant_discount_inr: Decimal = ZERO
    cashback_later_inr: Decimal = ZERO
    gift_card_discount_inr: Decimal = ZERO
    effective_price_inr: Decimal
    arithmetic_explanation: str
    steps: list[str] = Field(default_factory=list)
    caveat: str | None = None
    mutual_exclusion_note: str | None = None
    freshness_label: str = "checked just now"


class StoreOffersBundle(BaseModel):
    store: str
    listed_price_inr: Decimal
    freshness_label: str = "checked just now"
    scraped_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    offers_for_my_cards: list[StoreOffer] = Field(default_factory=list)
    gift_card_offers: list[StoreOffer] = Field(default_factory=list)
    bank_credit_offers: list[StoreOffer] = Field(default_factory=list)
    bank_debit_offers: list[StoreOffer] = Field(default_factory=list)
    emi_offers: list[StoreOffer] = Field(default_factory=list)
    upi_wallet_offers: list[StoreOffer] = Field(default_factory=list)
    coupon_offers: list[StoreOffer] = Field(default_factory=list)
    expired_offers: list[StoreOffer] = Field(default_factory=list)
    unparsed_offers: list[StoreOffer] = Field(default_factory=list)
    best_stack: OfferStackSelection


def format_freshness_label(scraped_at: datetime | None, now: datetime | None = None) -> str:
    if scraped_at is None:
        return "freshness unknown"
    ref = now or datetime.now(timezone.utc)
    ts = scraped_at if scraped_at.tzinfo else scraped_at.replace(tzinfo=timezone.utc)
    diff_s = max(0, int((ref - ts).total_seconds()))
    if diff_s < 60:
        return "checked just now"
    mins = diff_s // 60
    if mins < 60:
        return f"checked {mins} min ago"
    hrs = mins // 60
    if hrs < 24:
        return f"checked {hrs} hr ago"
    return f"checked {hrs // 24}d ago"


def _offer_id(store: str, instrument: str, raw: str) -> str:
    digest = hashlib.sha1(f"{store}|{instrument}|{raw}".encode("utf-8")).hexdigest()[:12]
    return f"off_{digest}"


def _clean_dup_dom_text(raw: str) -> str:
    """Collapse repeated Amazon/Flipkart DOM concatenations (e.g. 'Upto ₹3,000... Upto ₹3,000...')."""
    txt = " ".join(str(raw or "").split()).strip()
    if not txt:
        return ""
    # Strip trailing UI links
    txt = re.sub(r"\s*(?:see\s+details|view\s+plans|t&c|terms\s+&\s+conditions|apply)\s*$", "", txt, flags=re.I).strip()
    # If the first half (>= 22 chars) repeats immediately inside the string, trim to the first occurrence
    for split_len in range(min(len(txt) // 2, 160), 20, -1):
        prefix = txt[:split_len].strip()
        if len(prefix) >= 22 and txt.find(prefix, split_len - 2) != -1:
            txt = prefix
            break
    # Strip leading "Bank Offer " label noise if duplicated after cleanup
    txt = re.sub(r"^(?:Bank\s+Offer\s+)+", "", txt, flags=re.I).strip()
    return txt


def _extract_bank_or_instrument(text: str) -> tuple[str, str | None]:
    low = text.lower()
    patterns: list[tuple[str, str, str | None]] = [
        (r"amazon\s+pay\s+icici(?:\s+bank)?(?:\s+credit\s+card)?", "Amazon Pay ICICI Bank Credit Card", "visa"),
        (r"flipkart\s+axis(?:\s+bank)?(?:\s+credit\s+card)?", "Flipkart Axis Bank Credit Card", "visa"),
        (r"flipkart\s+sbi(?:\s+credit\s+card)?", "Flipkart SBI Credit Card", "visa"),
        (r"hdfc\s+infinia(?:\s*/\s*infinia\s+metal)?", "HDFC Infinia / Infinia Metal Credit Card", "visa"),
        (r"hdfc\s+diners\s+club\s+black", "HDFC Diners Club Black Credit Card", "diners"),
        (r"yes\s+pop[- ]club", "YES POP-CLUB Credit Card", "rupay"),
        (r"indusind\s+cred\s+rupay", "IndusInd CRED RuPay Credit Card", "rupay"),
        (r"stanc\s+ultimate|standard\s+chartered\s+ultimate", "StanC Ultimate Credit Card", "visa"),
        (r"idfc\s+first(?:\s+bank)?", "IDFC First Bank", None),
        (r"kotak(?:\s+mahindra)?(?:\s+bank)?", "Kotak Mahindra Bank", None),
        (r"hdfc(?:\s+bank)?", "HDFC Bank", None),
        (r"icici(?:\s+bank)?", "ICICI Bank", None),
        (r"sbi(?:\s+bank|\s+card)?", "State Bank of India", None),
        (r"axis(?:\s+bank)?", "Axis Bank", None),
        (r"hsbc", "HSBC", None),
        (r"onecard|one\s+card", "OneCard", None),
        (r"amex|american\s+express", "American Express", "amex"),
        (r"indusind(?:\s+bank)?", "IndusInd Bank", None),
        (r"yes\s+bank", "YES Bank", None),
        (r"rbl(?:\s+bank)?", "RBL Bank", None),
        (r"bank\s+of\s+baroda|\bbob\b", "Bank of Baroda", None),
        (r"federal(?:\s+bank)?", "Federal Bank", None),
        (r"amazon\s+(?:shopping|fresh|pay)\s+gift\s+card", "Amazon Gift Card", None),
        (r"flipkart\s+gift\s+card", "Flipkart Gift Card", None),
        (r"google\s*pay|gpay", "Google Pay UPI", None),
        (r"phonepe", "PhonePe UPI", None),
        (r"paytm", "Paytm UPI", None),
        (r"cred\s+upi", "CRED UPI", None),
        (r"rupay", "RuPay", "rupay"),
    ]
    for pat, label, net in patterns:
        if re.search(rf"\b(?:{pat})\b", low):
            if label == "Amazon Gift Card":
                if "fresh" in low:
                    label = "Amazon Fresh Gift Card"
                elif "shopping" in low:
                    label = "Amazon Shopping Voucher"
                elif "pay" in low:
                    label = "Amazon Pay Gift Card"
            return label, net
    return "Select Cards", None


def _extract_exclusions(text: str) -> list[str]:
    excl: list[str] = []
    for m in re.finditer(r"\(\s*(?:excluding|except|not\s+valid\s+on)\s+([^)]+)\)", text, re.I):
        item = " ".join(m.group(1).split()).strip()
        if item and item not in excl:
            excl.append(item)
    if not excl:
        m2 = re.search(r"\b(?:excluding|not\s+applicable\s+on)\s+([^.,;]+)", text, re.I)
        if m2:
            excl.append(" ".join(m2.group(1).split()).strip())
    return excl


def _norm_card_tokens(name: str) -> set[str]:
    stop = {"bank", "card", "credit", "debit", "txn", "transaction", "edition", "metal", "of"}
    return {t for t in re.findall(r"[a-z0-9]+", (name or "").lower()) if t and t not in stop}


def card_matches_instrument(
    user_card: str,
    instrument: str,
    exclusions: list[str],
    card_type: str | None = None,
    payment_mode: str = "",
) -> bool:
    """Strict card matcher that always honors explicit exclusions first."""
    uc_low = (user_card or "").strip().lower()
    if not uc_low:
        return False
    uc_toks = _norm_card_tokens(uc_low)
    if not uc_toks:
        return False

    # 1. Exclusions ALWAYS win ("Excluding Amazon Pay ICICI Bank Credit Card")
    for ex in exclusions:
        ex_toks = _norm_card_tokens(ex)
        if ex_toks and (ex_toks.issubset(uc_toks) or (len(ex_toks & uc_toks) >= 2 and ("amazon" in ex_toks) == ("amazon" in uc_toks))):
            return False

    # 2. Credit vs Debit guard
    pm_low = (payment_mode or "").lower()
    if card_type == "debit" and "credit" in pm_low and "debit" not in pm_low:
        return False
    if card_type == "credit" and "debit" in pm_low and "credit" not in pm_low:
        return False

    # 3. Co-branded specificity ("Amazon Pay ICICI" != plain "ICICI")
    ins_toks = _norm_card_tokens(instrument)
    if not ins_toks or ins_toks == {"select", "cards"}:
        return False
    if "amazon" in ins_toks and "amazon" not in uc_toks:
        return False
    if "flipkart" in ins_toks and "flipkart" not in uc_toks:
        return False
    if "infinia" in ins_toks and "infinia" not in uc_toks:
        return False
    if "pop" in ins_toks and "pop" not in uc_toks:
        return False
    if "cred" in ins_toks and "cred" not in uc_toks:
        return False
    return ins_toks.issubset(uc_toks) or uc_toks.issubset(ins_toks)


def _compute_benefit(
    *,
    price: Decimal,
    rate_pct: Decimal | None,
    flat_amount: Decimal | None,
    cap: Decimal | None,
    min_purchase: Decimal | None,
) -> tuple[bool, str | None, Decimal | None]:
    if min_purchase is not None and min_purchase > ZERO and price < min_purchase:
        return False, f"Needs minimum purchase of {_fmt_inr(min_purchase)} (current {_fmt_inr(price)})", ZERO
    raw: Decimal | None = None
    if flat_amount is not None and flat_amount > ZERO:
        raw = flat_amount
    elif rate_pct is not None and rate_pct > ZERO:
        raw = price * rate_pct / Decimal("100")
    if raw is None:
        return False, "terms not available", None
    if cap is not None and cap > ZERO:
        raw = min(raw, cap)
    raw = min(raw, price)
    return True, None, _floor_inr(raw)


def parse_offer_text_to_record(
    raw_text: str,
    *,
    store: str,
    listed_price: Decimal | float | int,
    source_url: str = "",
    scraped_at: datetime | None = None,
    valid_until: date | None = None,
    now: datetime | None = None,
    is_prime_member: bool | None = None,
) -> StoreOffer | None:
    """Deterministically parse a single raw Indian store offer clause into a validated `StoreOffer`."""
    cleaned = _clean_dup_dom_text(raw_text)
    if not cleaned or len(cleaned) < 8:
        return None
    price = Decimal(str(listed_price))
    ts = scraped_at or datetime.now(timezone.utc)
    ref_date = (now or datetime.now(timezone.utc)).date()
    expired = bool(valid_until is not None and valid_until < ref_date)

    exclusions = _extract_exclusions(cleaned)
    # Remove parenthetical exclusion clause before extracting the primary instrument name
    text_no_excl = re.sub(r"\(\s*(?:excluding|except|not\s+valid\s+on)[^)]+\)", "", cleaned, flags=re.I)
    low = text_no_excl.lower()
    instrument, network = _extract_bank_or_instrument(text_no_excl)

    # Determine group & payment mode
    is_non_emi = bool(re.search(r"\bnon[-\s]?emi\b", low))
    is_emi = bool(re.search(r"\b(?:no\s+cost\s+emi|emi\s+(?:txn|trxn|transaction)|credit\s+card\s+emi|debit\s+card\s+emi|\bemi\b)\b", low)) and not is_non_emi
    is_gift_card = bool(re.search(r"\b(?:gift\s+card|voucher)\b", low))
    is_debit = "debit card" in low
    is_credit = "credit card" in low or "amazon pay icici" in low or "infinia" in low or "diners" in low or "rupay" in low
    is_upi = bool(re.search(r"\b(?:upi|google\s*pay|gpay|phonepe|paytm|bhim)\b", low)) and not is_credit and not is_debit
    is_coupon = bool(re.search(r"\bcoupon\b", low)) and instrument == "Select Cards"

    if is_gift_card:
        group: OfferGroup = "GIFT_CARD"
        payment_mode = "Gift card"
    elif is_emi:
        group = "EMI"
        payment_mode = "Debit card EMI" if (is_debit and not is_credit) else "Credit card EMI"
    elif is_debit and not is_credit:
        group = "BANK_DEBIT"
        payment_mode = "Debit card"
    elif is_upi:
        group = "UPI_WALLET"
        payment_mode = "UPI"
    elif is_coupon:
        group = "COUPON"
        payment_mode = "Coupon"
    else:
        group = "BANK_CREDIT"
        payment_mode = "Credit card"

    # Tenure extraction ("6 months and above")
    tenure_m = re.search(r"(\d+)\s*months?\s*(?:and\s+above|\+|or\s+more)?", low)
    tenure = tenure_m.group(0).strip() if (is_emi and tenure_m) else None
    min_tenure = int(tenure_m.group(1)) if (is_emi and tenure_m) else None

    # Benefit type
    if is_gift_card:
        benefit_type: BenefitType = "GIFT_CARD_DISCOUNT"
    elif re.search(r"\bpop\s*coins?\b|\bcoins?\b", low):
        benefit_type = "COINS"
    elif re.search(r"\breward\s+points?\b|\bcred\s+points?\b|\bpoints?\b", low):
        benefit_type = "REWARD_POINTS"
    elif re.search(r"\bcashback\b", low) and "instant discount" not in low:
        benefit_type = "CASHBACK"
    else:
        benefit_type = "INSTANT_DISCOUNT"

    # Minimum purchase extraction
    min_m = re.search(
        r"(?:min(?:imum)?\s*(?:purchase|spend|order|txn|transaction)(?:\s+(?:value|amount|of))?|orders?\s+above)\s*(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d+)?)",
        text_no_excl,
        re.I,
    )
    min_purchase = _d(min_m.group(1)) if min_m else None

    # Strip min purchase clause before pulling discount numbers
    no_min = re.sub(
        r"(?:min(?:imum)?\s*(?:purchase|spend|order|txn|transaction)(?:\s+(?:value|amount|of))?|orders?\s+above)\s*(?:₹|rs\.?|inr)?\s*[\d,]+(?:\.\d+)?",
        "",
        text_no_excl,
        flags=re.I,
    )

    # Reject ambiguous teaser strings ("Upto ₹3,000.00 discount on select Credit Cards") from counting in savings
    has_flat = bool(re.search(r"\bflat\b", no_min, re.I))
    has_pct = bool(re.search(r"(\d+(?:\.\d+)?)\s*%", no_min))
    has_upto = bool(re.search(r"\b(?:up\s*to|upto)\b", no_min, re.I))
    is_teaser = has_upto and not has_pct and not has_flat and instrument == "Select Cards"

    rate_pct: Decimal | None = None
    flat_amount: Decimal | None = None
    cap: Decimal | None = None
    points_count: int | None = None
    point_assumption: str | None = None
    estimated_val: Decimal | None = None
    conditional: list[ConditionalOfferVariant] = []

    if is_teaser:
        terms_available = False
        eligible = False
        ineligible_reason = "terms not available"
        computed_amt: Decimal | None = None
        headline = "Terms vary by card"
    else:
        pct_m = re.search(r"(\d+(?:\.\d+)?)\s*%", no_min)
        cap_m = re.search(r"(?:up\s*to|upto|max(?:imum)?(?:\s+discount)?|capped\s+at)\s*(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d+)?)", no_min, re.I)
        flat_m = re.search(r"(?:flat|get)\s*(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)", no_min, re.I)
        amt_m = re.search(r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)", no_min, re.I)
        pts_m = re.search(r"([\d,]+)\s*(?:reward\s+points?|pop\s*coins?|cred\s+points?|points?|coins?)", no_min, re.I)

        if pct_m:
            rate_pct = _d(pct_m.group(1))
            if cap_m:
                cap = _d(cap_m.group(1))
        elif flat_m:
            flat_amount = _d(flat_m.group(1))
        elif amt_m and not has_upto:
            flat_amount = _d(amt_m.group(1))
        elif pts_m:
            points_count = int(pts_m.group(1).replace(",", ""))

        # Handle condition-dependent Amazon Pay ICICI cashback (5% Prime vs 3% non-Prime)
        if "amazon pay icici" in low and benefit_type == "CASHBACK" and (rate_pct in (Decimal("5"), Decimal("3")) or (amt_m and has_upto)):
            prime_amt = _floor_inr(price * Decimal("5") / Decimal("100"))
            non_prime_amt = _floor_inr(price * Decimal("3") / Decimal("100"))
            conditional = [
                ConditionalOfferVariant(
                    label="With Amazon Prime (5%)",
                    condition="Prime membership active",
                    rate_pct=Decimal("5"),
                    amount_inr=prime_amt,
                    requires_membership="Amazon Prime",
                ),
                ConditionalOfferVariant(
                    label="Without Prime (3%)",
                    condition="Non-Prime account",
                    rate_pct=Decimal("3"),
                    amount_inr=non_prime_amt,
                ),
            ]
            rate_pct = Decimal("5") if is_prime_member is True else (Decimal("3") if is_prime_member is False else Decimal("5"))
            flat_amount = None
            cap = None

        if benefit_type in ("REWARD_POINTS", "COINS"):
            terms_available = bool(points_count or rate_pct)
            eligible = terms_available and (min_purchase is None or price >= min_purchase)
            ineligible_reason = None if eligible else (f"Needs min {_fmt_inr(min_purchase)}" if min_purchase else "terms not available")
            computed_amt = None  # Points/coins are NEVER subtracted from checkout cash
            if points_count is not None:
                headline = f"{points_count:,} {'pop coins' if benefit_type == 'COINS' else 'reward points'}"
            elif rate_pct is not None:
                headline = f"{rate_pct:g}% back in {'coins' if benefit_type == 'COINS' else 'points'}"
            else:
                headline = "terms not available"
        else:
            eligible, ineligible_reason, computed_amt = _compute_benefit(
                price=price,
                rate_pct=rate_pct,
                flat_amount=flat_amount,
                cap=cap,
                min_purchase=min_purchase,
            )
            terms_available = computed_amt is not None
            if expired:
                eligible = False
                ineligible_reason = f"Expired {valid_until.isoformat()}"
            if conditional:
                prime_v = conditional[0]
                non_prime_v = conditional[1]
                active_amt = non_prime_v.amount_inr if is_prime_member is False else prime_v.amount_inr
                computed_amt = active_amt
                eligible = not expired
                terms_available = True
                headline = f"{_fmt_inr(prime_v.amount_inr)} with Prime, {_fmt_inr(non_prime_v.amount_inr)} without"
            elif computed_amt is not None and computed_amt > ZERO:
                suffix = "cashback" if benefit_type == "CASHBACK" else "off"
                headline = f"{_fmt_inr(computed_amt)} {suffix}"
            else:
                headline = "terms not available" if not terms_available else ineligible_reason or "Not eligible"

    # Mutual exclusions
    mut_excl = ["BANK_CREDIT", "BANK_DEBIT", "EMI"] if group == "GIFT_CARD" else (["GIFT_CARD"] if group in ("BANK_CREDIT", "BANK_DEBIT", "EMI") else [])

    # Subtitle (conditions)
    sub_parts: list[str] = []
    if rate_pct is not None and not conditional:
        sub_parts.append(f"{rate_pct:g}%{' up to ' + _fmt_inr(cap) if cap else ''}")
    if min_purchase is not None and min_purchase > ZERO:
        sub_parts.append(f"min {_fmt_inr(min_purchase)}")
    if tenure:
        sub_parts.append(tenure)
    if is_non_emi:
        sub_parts.append("Non-EMI")
    if exclusions:
        sub_parts.append(f"excl. {', '.join(exclusions)}")
    if not sub_parts and payment_mode:
        sub_parts.append(payment_mode)
    subtitle = " · ".join(sub_parts)

    arith = ""
    if computed_amt is not None and computed_amt > ZERO and eligible:
        eff = _floor_inr(price - computed_amt)
        tag = "cashback" if benefit_type == "CASHBACK" else ("gift card discount" if benefit_type == "GIFT_CARD_DISCOUNT" else "instant discount")
        arith = f"{_fmt_inr(price)} - {_fmt_inr(computed_amt)} {tag} = {_fmt_inr(eff)} effective"

    return StoreOffer(
        id=_offer_id(store, instrument, cleaned),
        store=store,
        group=group,
        offer_type=benefit_type.lower(),
        instrument=instrument,
        card_network=network,
        benefit_type=benefit_type,
        rate_pct=rate_pct,
        flat_amount=flat_amount,
        cap=cap,
        min_purchase=min_purchase,
        emi_only=is_emi,
        non_emi_only=is_non_emi,
        tenure=tenure,
        min_tenure_months=min_tenure,
        payment_mode=payment_mode,
        requires_membership="Amazon Prime" if conditional else None,
        validity=f"Valid until {valid_until.isoformat()}" if valid_until else None,
        valid_until=valid_until,
        is_expired=expired,
        exclusions=exclusions,
        mutually_exclusive_with=mut_excl,
        source_url=source_url,
        raw_terms_text=cleaned,
        scraped_at=ts,
        confidence="high" if terms_available else "low",
        terms_available=terms_available,
        eligible=eligible,
        ineligible_reason=ineligible_reason,
        computed_amount_inr=computed_amt,
        points_count=points_count,
        point_value_assumption=point_assumption,
        estimated_value_inr=estimated_val,
        conditional_variants=conditional,
        display_headline=headline,
        display_subtitle=subtitle,
        arithmetic_line=arith,
    )


def _baseline_card_offers_for_store(
    store: str,
    price: Decimal,
    now: datetime,
    is_prime_member: bool | None = None,
) -> list[StoreOffer]:
    """Verified issuer baseline reward rates (always paired with official T&C URL & explicit valuation assumption)."""
    s_low = (store or "").lower()
    out: list[StoreOffer] = []

    if s_low in ("amazon_in", "amazon"):
        prime_amt = _floor_inr(price * Decimal("5") / Decimal("100"))
        non_prime_amt = _floor_inr(price * Decimal("3") / Decimal("100"))
        active_amt = non_prime_amt if is_prime_member is False else prime_amt
        active_rate = Decimal("3") if is_prime_member is False else Decimal("5")
        out.append(
            StoreOffer(
                id=_offer_id(store, "Amazon Pay ICICI Bank Credit Card", "issuer_baseline_5_3"),
                store=store,
                group="BANK_CREDIT",
                offer_type="cashback",
                instrument="Amazon Pay ICICI Bank Credit Card",
                card_network="visa",
                benefit_type="CASHBACK",
                rate_pct=active_rate,
                requires_membership="Amazon Prime (for 5%; 3% without Prime)",
                payment_mode="Credit card",
                mutually_exclusive_with=["GIFT_CARD"],
                source_url="https://www.amazon.in/cbcc/marketpage",
                raw_terms_text="5% back on Amazon.in for Prime members, 3% back for non-Prime members as Amazon Pay balance.",
                scraped_at=now,
                confidence="high",
                terms_available=True,
                eligible=True,
                computed_amount_inr=active_amt,
                conditional_variants=[
                    ConditionalOfferVariant(label="With Prime (5%)", condition="Amazon Prime member", rate_pct=Decimal("5"), amount_inr=prime_amt, requires_membership="Amazon Prime"),
                    ConditionalOfferVariant(label="Without Prime (3%)", condition="Non-Prime member", rate_pct=Decimal("3"), amount_inr=non_prime_amt),
                ],
                display_headline=f"{_fmt_inr(prime_amt)} with Prime, {_fmt_inr(non_prime_amt)} without",
                display_subtitle="Cashback as Amazon Pay balance · direct card payment only",
                arithmetic_line=f"{_fmt_inr(price)} - {_fmt_inr(active_amt)} cashback = {_fmt_inr(_floor_inr(price - active_amt))} effective",
            )
        )

    # HDFC Infinia / Diners Black: 5 Reward Points per ₹150 spend (3.33%)
    infinia_pts = int((price // Decimal("150")) * Decimal("5"))
    if infinia_pts > 0:
        out.append(
            StoreOffer(
                id=_offer_id(store, "HDFC Infinia / Diners Club Black", "issuer_rp_5_150"),
                store=store,
                group="BANK_CREDIT",
                offer_type="reward_points",
                instrument="HDFC Infinia / Diners Club Black Credit Card",
                card_network="visa",
                benefit_type="REWARD_POINTS",
                rate_pct=Decimal("3.33"),
                payment_mode="Credit card",
                mutually_exclusive_with=["GIFT_CARD"],
                source_url="https://www.hdfcbank.com/personal/pay/cards/credit-cards/infinia-credit-card",
                raw_terms_text="5 Reward Points per ₹150 spent (3.3% value on SmartBuy travel/vouchers; ₹0.50/pt statement cash).",
                scraped_at=now,
                confidence="medium",
                terms_available=True,
                eligible=True,
                computed_amount_inr=None,
                points_count=infinia_pts,
                point_value_assumption="1 RP = ₹1.00 travel / ₹0.50 cash (SmartBuy)",
                estimated_value_inr=_floor_inr(Decimal(infinia_pts) * Decimal("0.50")),
                display_headline=f"{infinia_pts:,} reward points",
                display_subtitle=f"est. {_fmt_inr(Decimal(infinia_pts) * Decimal('0.50'))} cash · {_fmt_inr(infinia_pts)} travel (5 RP/₹150)",
            )
        )

    # Standard Chartered Ultimate: 5 Reward Points per ₹150 spend (3.33%)
    sc_pts = int((price // Decimal("150")) * Decimal("5"))
    if sc_pts > 0:
        out.append(
            StoreOffer(
                id=_offer_id(store, "StanC Ultimate Credit Card", "issuer_rp_5_150"),
                store=store,
                group="BANK_CREDIT",
                offer_type="reward_points",
                instrument="StanC Ultimate Credit Card",
                card_network="visa",
                benefit_type="REWARD_POINTS",
                rate_pct=Decimal("3.33"),
                payment_mode="Credit card",
                mutually_exclusive_with=["GIFT_CARD"],
                source_url="https://www.sc.com/in/credit-cards/ultimate-card/",
                raw_terms_text="5 reward points on every ₹150 spent (1 RP = ₹1 catalogue value).",
                scraped_at=now,
                confidence="medium",
                terms_available=True,
                eligible=True,
                computed_amount_inr=None,
                points_count=sc_pts,
                point_value_assumption="1 RP = ₹1.00 catalogue voucher value",
                estimated_value_inr=Decimal(sc_pts),
                display_headline=f"{sc_pts:,} reward points",
                display_subtitle=f"5 RP/₹150 · est. {_fmt_inr(sc_pts)} catalogue value",
            )
        )

    # YES Bank POP-CLUB: 10 POPcoins per ₹100 online spend (rounded down per ₹100 block)
    pop_coins = int((price // Decimal("100")) * Decimal("10"))
    if pop_coins > 0:
        out.append(
            StoreOffer(
                id=_offer_id(store, "YES POP-CLUB Credit Card", "issuer_pop_10_100"),
                store=store,
                group="BANK_CREDIT",
                offer_type="coins",
                instrument="YES POP-CLUB Credit Card",
                card_network="rupay",
                benefit_type="COINS",
                rate_pct=Decimal("10"),
                payment_mode="Credit card",
                mutually_exclusive_with=["GIFT_CARD"],
                source_url="https://www.yesbank.in/personal-banking/yes-individual/cards/credit-cards/pop-club-credit-card",
                raw_terms_text="10 POPcoins per ₹100 online spend (redemption value depends on POPstore brand; capped per month).",
                scraped_at=now,
                confidence="medium",
                terms_available=True,
                eligible=True,
                computed_amount_inr=None,
                points_count=pop_coins,
                point_value_assumption="Redemption varies on POPstore (not counted as cash)",
                estimated_value_inr=None,
                display_headline=f"{pop_coins:,} pop coins",
                display_subtitle="10 coins/₹100 online · value depends on redemption",
            )
        )

    # IndusInd CRED RuPay: 5 CRED points per ₹100 (shown as points count; not counted as cash)
    cred_pts = int((price // Decimal("100")) * Decimal("5"))
    if cred_pts > 0:
        out.append(
            StoreOffer(
                id=_offer_id(store, "IndusInd CRED RuPay Credit Card", "issuer_cred_5_100"),
                store=store,
                group="BANK_CREDIT",
                offer_type="reward_points",
                instrument="IndusInd CRED RuPay Credit Card",
                card_network="rupay",
                benefit_type="REWARD_POINTS",
                rate_pct=Decimal("5"),
                payment_mode="Credit card",
                mutually_exclusive_with=["GIFT_CARD"],
                source_url="https://www.indusind.com/in/en/personal/cards/credit-card.html",
                raw_terms_text="5% in CRED points on eligible online spends (varies by merchant MCC; check card T&C).",
                scraped_at=now,
                confidence="low",
                terms_available=True,
                eligible=True,
                computed_amount_inr=None,
                points_count=cred_pts,
                point_value_assumption="CRED points value depends on redemption (not counted as cash)",
                estimated_value_inr=None,
                display_headline=f"{cred_pts:,} cred points",
                display_subtitle="5% in CRED points · verify merchant MCC",
            )
        )

    return out


def compute_best_offer_stack(
    *,
    store: str,
    listed_price: Decimal,
    all_offers: list[StoreOffer],
    user_cards: list[str] | None = None,
    freshness_label: str = "checked just now",
) -> OfferStackSelection:
    """Evaluate valid non-conflicting combinations and compute exact arithmetic."""
    eligible_cash_offers = [
        o for o in all_offers if o.eligible and not o.is_expired and o.terms_available and o.computed_amount_inr and o.computed_amount_inr > ZERO
    ]
    user_card_list = [c.strip() for c in (user_cards or []) if c.strip()]

    # Pool preference: user's owned cards first; else best generic offer (explicitly naming required card)
    owned_cash = [o for o in eligible_cash_offers if o.matches_user_card or o.group in ("COUPON", "GIFT_CARD", "UPI_WALLET")]
    pool = owned_cash if (user_card_list and any(o.matches_user_card for o in owned_cash)) else eligible_cash_offers

    coupons = [o for o in pool if o.group == "COUPON"]
    best_coupon = max(coupons, key=lambda o: o.computed_amount_inr or ZERO, default=None)
    coupon_amt = best_coupon.computed_amount_inr if (best_coupon and best_coupon.computed_amount_inr) else ZERO

    direct_or_emi = [o for o in pool if o.group in ("BANK_CREDIT", "BANK_DEBIT", "EMI", "UPI_WALLET")]
    gift_cards = [o for o in pool if o.group == "GIFT_CARD"]

    best_main: StoreOffer | None = None
    best_val = ZERO
    for cand in direct_or_emi + gift_cards:
        val = cand.computed_amount_inr or ZERO
        if val > best_val:
            best_val = val
            best_main = cand

    chosen_ids: list[str] = []
    if best_coupon and best_coupon.id:
        chosen_ids.append(best_coupon.id)
    if best_main and best_main.id:
        chosen_ids.append(best_main.id)

    instant_disc = coupon_amt
    cashback_later = ZERO
    gc_disc = ZERO
    if best_main and best_main.computed_amount_inr:
        if best_main.benefit_type == "INSTANT_DISCOUNT":
            instant_disc += best_main.computed_amount_inr
        elif best_main.benefit_type == "GIFT_CARD_DISCOUNT":
            gc_disc += best_main.computed_amount_inr
        elif best_main.benefit_type == "CASHBACK":
            cashback_later += best_main.computed_amount_inr

    total_saving = _floor_inr(instant_disc + gc_disc + cashback_later)
    pay_now = _floor_inr(listed_price - instant_disc - gc_disc)
    effective = _floor_inr(pay_now - cashback_later)

    if total_saving > ZERO and best_main is not None:
        parts = [f"{_fmt_inr(listed_price)}"]
        if coupon_amt > ZERO:
            parts.append(f"- {_fmt_inr(coupon_amt)} coupon")
        if best_main.benefit_type == "INSTANT_DISCOUNT":
            parts.append(f"- {_fmt_inr(best_main.computed_amount_inr)} instant discount")
        elif best_main.benefit_type == "GIFT_CARD_DISCOUNT":
            parts.append(f"- {_fmt_inr(best_main.computed_amount_inr)} gift card discount")
        elif best_main.benefit_type == "CASHBACK":
            parts.append(f"- {_fmt_inr(best_main.computed_amount_inr)} cashback")
        arith = " ".join(parts) + f" = {_fmt_inr(effective)} effective"
    else:
        arith = f"{_fmt_inr(listed_price)} (no verified cash discount applies yet)"

    steps: list[str] = []
    if best_main is not None:
        if best_main.group == "GIFT_CARD":
            steps.append(f"Buy the {best_main.instrument} for {_fmt_inr(pay_now)} (saves {_fmt_inr(gc_disc)}).")
            steps.append(f"Apply the gift card at {store} checkout.")
        else:
            steps.append(f"Keep your {best_main.instrument} ready.")
            steps.append(f"Open {store} and add this exact variant to cart.")
            if best_main.emi_only:
                steps.append(f"Select {best_main.tenure or 'eligible EMI'} at checkout for {_fmt_inr(best_main.computed_amount_inr)} instant discount.")
            elif best_main.benefit_type == "CASHBACK":
                steps.append(f"Pay {_fmt_inr(pay_now)} directly with the card; receive {_fmt_inr(cashback_later)} back later.")
            else:
                steps.append(f"Pay with the card at checkout to pay {_fmt_inr(pay_now)}.")
    else:
        steps.append(f"Open {store} and confirm the exact variant and delivery pincode.")
        steps.append("Check checkout for any account-specific bank offers before paying.")

    mut_note: str | None = None
    if gift_cards and direct_or_emi:
        top_gc = max(gift_cards, key=lambda o: o.computed_amount_inr or ZERO)
        mut_note = (
            f"Gift card ({top_gc.instrument}, {_fmt_inr(top_gc.computed_amount_inr)} off) cannot be combined "
            "with direct-card cashback/instant discount because the card reward requires direct payment."
        )

    caveat: str | None = None
    if best_main:
        if best_main.requires_membership:
            caveat = f"Requires {best_main.requires_membership} for the headline rate."
        elif best_main.emi_only:
            caveat = f"EMI-only offer ({best_main.tenure or 'check tenure interest/processing fee'})."
        elif not best_main.matches_user_card and user_card_list:
            caveat = f"Requires {best_main.instrument} (not currently in your wallet)."

    return OfferStackSelection(
        store=store,
        listed_price_inr=listed_price,
        max_justified_saving_inr=total_saving,
        winning_offer_ids=chosen_ids,
        winning_instrument=best_main.instrument if best_main else None,
        winning_benefit_type=best_main.benefit_type if best_main else None,
        requires_user_card=bool(best_main and best_main.group in ("BANK_CREDIT", "BANK_DEBIT", "EMI") and not best_main.matches_user_card),
        required_card_name=(best_main.instrument if (best_main and not best_main.matches_user_card and best_main.group in ("BANK_CREDIT", "BANK_DEBIT", "EMI")) else None),
        pay_now_inr=pay_now,
        instant_discount_inr=instant_disc,
        cashback_later_inr=cashback_later,
        gift_card_discount_inr=gc_disc,
        effective_price_inr=effective,
        arithmetic_explanation=arith,
        steps=steps,
        caveat=caveat,
        mutual_exclusion_note=mut_note,
        freshness_label=freshness_label,
    )


def build_store_offers_bundle(
    *,
    store: str,
    listed_price: float | Decimal,
    raw_offer_texts: list[str] | None = None,
    raw_coupons: list[str] | None = None,
    source_url: str = "",
    scraped_at: datetime | None = None,
    user_cards: list[str] | None = None,
    include_issuer_baselines: bool = True,
    is_prime_member: bool | None = None,
    now: datetime | None = None,
) -> StoreOffersBundle:
    """Parse, deduplicate, enrich, filter for user's cards, and compute the best valid offer stack for one store."""
    price = Decimal(str(listed_price))
    ts = scraped_at or datetime.now(timezone.utc)
    ref_now = now or datetime.now(timezone.utc)
    freshness = format_freshness_label(ts, ref_now)

    parsed: list[StoreOffer] = []
    seen_keys: set[str] = set()

    def _add(offer: StoreOffer | None) -> None:
        if offer is None:
            return
        dedup_key = f"{offer.group}|{offer.instrument.lower()}|{offer.benefit_type}|{offer.computed_amount_inr}|{offer.points_count}|{offer.emi_only}|{offer.min_purchase}"
        if dedup_key in seen_keys:
            return
        seen_keys.add(dedup_key)
        parsed.append(offer)

    for raw in raw_offer_texts or []:
        _add(
            parse_offer_text_to_record(
                raw,
                store=store,
                listed_price=price,
                source_url=source_url,
                scraped_at=ts,
                now=ref_now,
                is_prime_member=is_prime_member,
            )
        )

    for raw_c in raw_coupons or []:
        _add(
            parse_offer_text_to_record(
                f"Coupon {raw_c}" if "coupon" not in raw_c.lower() else raw_c,
                store=store,
                listed_price=price,
                source_url=source_url,
                scraped_at=ts,
                now=ref_now,
                is_prime_member=is_prime_member,
            )
        )

    if include_issuer_baselines and price > ZERO:
        for base in _baseline_card_offers_for_store(store, price, ts, is_prime_member=is_prime_member):
            _add(base)

    # Mark matches against user's saved wallet cards (strictly enforcing exclusions)
    owned = [c.strip() for c in (user_cards or []) if c.strip()]
    for offer in parsed:
        if offer.group in ("BANK_CREDIT", "BANK_DEBIT", "EMI") and owned:
            offer.matches_user_card = any(
                card_matches_instrument(uc, offer.instrument, offer.exclusions, payment_mode=offer.payment_mode)
                for uc in owned
            )

    active = [o for o in parsed if not o.is_expired and o.terms_available]
    expired = [o for o in parsed if o.is_expired]
    unparsed = [o for o in parsed if not o.is_expired and not o.terms_available]

    # Sort each group by highest usable rupee savings then points count
    def _sort_key(o: StoreOffer) -> tuple[int, Decimal, int]:
        return (0 if o.eligible else 1, -(o.computed_amount_inr or ZERO), -(o.points_count or 0))

    my_cards = sorted([o for o in active if o.matches_user_card], key=_sort_key)
    gc_list = sorted([o for o in active if o.group == "GIFT_CARD"], key=_sort_key)
    bc_list = sorted([o for o in active if o.group == "BANK_CREDIT"], key=_sort_key)
    bd_list = sorted([o for o in active if o.group == "BANK_DEBIT"], key=_sort_key)
    emi_list = sorted([o for o in active if o.group == "EMI"], key=_sort_key)
    upi_list = sorted([o for o in active if o.group == "UPI_WALLET"], key=_sort_key)
    coupon_list = sorted([o for o in active if o.group == "COUPON"], key=_sort_key)

    best_stack = compute_best_offer_stack(
        store=store,
        listed_price=price,
        all_offers=active,
        user_cards=owned,
        freshness_label=freshness,
    )

    return StoreOffersBundle(
        store=store,
        listed_price_inr=price,
        freshness_label=freshness,
        scraped_at=ts,
        offers_for_my_cards=my_cards,
        gift_card_offers=gc_list,
        bank_credit_offers=bc_list,
        bank_debit_offers=bd_list,
        emi_offers=emi_list,
        upi_wallet_offers=upi_list,
        coupon_offers=coupon_list,
        expired_offers=expired,
        unparsed_offers=unparsed,
        best_stack=best_stack,
    )
