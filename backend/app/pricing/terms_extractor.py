"""Workstream 2: Full Terms Extractor, Real-DOM Store Parsers & Conflict Resolver.

Rules:
- Never stops at teaser text when full T&C slabs/clauses are available.
- Parses slab ranges ("₹1,00,000 to ₹1,49,999"), percentage + cap, EMI tenures,
  min/max purchase, usage limits, validity dates, payout timing/form, exclusions,
  and product scope deterministically.
- If a clause is only a teaser ("Get Upto Rs 15,000...") with no slab or % terms,
  sets `terms_complete=False` and `missing_terms_reason` so it surfaces in
  "Couldn't verify" rather than being counted OR silently dropped.
- Store's own T&C always beats aggregator data (`resolve_offer_conflict`).
- Optional LLM extraction fallback (`extract_terms_with_llm_fallback`) returns a
  strict schema and verifies every extracted span verbatim against `raw_text`.
  The LLM NEVER performs arithmetic.
"""
from __future__ import annotations

import hashlib
import html as htmllib
import json
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from pydantic import BaseModel, Field
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.pricing.offer_eligibility import (
    BenefitType,
    OfferGroup,
    PaymentMode,
    UniversalOffer,
    classify_eligible_instruments,
    extract_product_scope,
)


def _dec(raw: str | None) -> Decimal | None:
    if not raw:
        return None
    cleaned = re.sub(r"[^\d.]", "", raw.replace(",", ""))
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None


def make_offer_id(store: str, text: str) -> str:
    return "uo_" + hashlib.sha1(f"{store}|{text.strip().lower()}".encode("utf-8")).hexdigest()[:12]


def _collapse_dom_dupes(raw: str) -> str:
    txt = " ".join(str(raw or "").split()).strip()
    if not txt:
        return ""
    txt = re.sub(r"\s*(?:\*?T&C\s*apply|See\s+details|View\s+plans|Know\s+more)\s*$", "", txt, flags=re.I).strip()
    for split_len in range(min(len(txt) // 2, 160), 22, -1):
        prefix = txt[:split_len].strip()
        if len(prefix) >= 22 and txt.find(prefix, split_len - 2) != -1:
            txt = prefix
            break
    txt = re.sub(r"^(?:Bank\s+Offer\s+)+", "", txt, flags=re.I).strip()
    return txt


_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}


def _parse_date_token(tok: str) -> date | None:
    s = tok.strip().replace(",", "")
    m_dmy = re.match(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\s+(\d{4})", s)
    if m_dmy:
        mon = _MONTHS.get(m_dmy.group(2).lower())
        if mon:
            try:
                return date(int(m_dmy.group(3)), mon, int(m_dmy.group(1)))
            except ValueError:
                return None
    m_iso = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m_iso:
        try:
            return date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            return None
    return None


def _is_cross_sell_text(text: str) -> bool:
    low = text.lower()
    if re.search(r"\bunlock\b.*\bcoupon\b", low) and not re.search(r"\b(?:instant\s+discount|bank\s+offer|cashback)\b", low):
        return True
    if re.search(r"\b(?:air\s+fryer|mixer|grinder|combo\s+coupon|buy\s+with\s+this)\b", low):
        return True
    if re.match(r"\s*₹\s*[\d,]+\s+with\s+(?:bank|no\s+cost)", low):  # another item's price on a "similar products" row
        return True
    if re.search(r"\bgst\s+invoice\b|\bbusiness\s+purchases?\b|\bamazon\s+business\b", low):
        return True
    return False


def _extract_tenures(text: str) -> tuple[list[int], int | None]:
    low = text.lower()
    # "6, 8, 9, 10, 12, 18-, 24, 36 & 48-months tenures"
    list_m = re.search(r"(\d{1,2}(?:\s*[-–]?\s*,\s*\d{1,2}){1,}(?:\s*(?:&|and)\s*\d{1,2})?)\s*[-–]?\s*months?", low)
    if list_m:
        nums = sorted({int(n) for n in re.findall(r"\d{1,2}", list_m.group(1)) if 1 <= int(n) <= 60})
        if nums:
            return nums, nums[0]
    above_m = re.search(r"(\d{1,2})\s*months?\s*(?:(?:'s)?\s*(?:&|and)\s*above|\+|or\s+more)", low)
    if above_m:
        min_t = int(above_m.group(1))
        return [], min_t
    return [], None


def extract_universal_offer_from_clause(
    raw_text: str,
    *,
    store: str,
    source_url: str = "",
    scraped_at: datetime | None = None,
    extra_context: str = "",
    now: datetime | None = None,
) -> UniversalOffer | None:
    """Parse one offer clause (+ optional surrounding section context) into a `UniversalOffer`."""
    cleaned = _collapse_dom_dupes(raw_text)
    if len(cleaned) < 10:
        return None
    full_terms = f"{cleaned} | {extra_context.strip()}" if extra_context.strip() else cleaned
    low = cleaned.lower()
    ctx_low = full_terms.lower()
    ts = scraped_at or datetime.now(timezone.utc)
    ref_date = (now or datetime.now(timezone.utc)).date()

    is_cross_sell = _is_cross_sell_text(cleaned)

    # Strip exclusion clauses before inspecting payment mode/numbers
    no_excl = re.sub(r"\(\s*(?:excluding|except|not\s+valid\s+on)[^)]+\)", "", cleaned, flags=re.I)
    no_excl_low = no_excl.lower()

    is_non_emi = bool(re.search(r"\bnon[-\s]?emi\b", no_excl_low))
    is_both_emi_non_emi = bool(re.search(r"\bemi\s*/\s*non[-\s]?emi\b|\bemi\s*(?:&|and)\s*.*non[-\s]?emi\b", no_excl_low))
    is_emi = bool(re.search(r"\b(?:no\s+cost\s+emi|emi\b)", no_excl_low)) and (not is_non_emi or is_both_emi_non_emi)
    is_gift_card = bool(re.search(r"\b(?:gift\s+card|voucher)\b", no_excl_low))
    is_debit = bool(re.search(r"\bdebit\s+card|\bdc\s+emi\b|credit\s*/\s*debit", no_excl_low))
    is_credit = bool(
        re.search(
            r"\bcredit\s+card|\bcc\s+emi\b|credit\s*/\s*debit|amazon\s+pay\s+icici|flipkart\s+axis|one\s*card|sbi\s+card|bob\s+card|amex|american\s+express|hsbc\s+taj",
            no_excl_low,
        )
    )
    is_upi = bool(re.search(r"\b(?:upi|mobikwik|paytm|phonepe|gpay|google\s*pay)\b", no_excl_low)) and not is_credit and not is_debit
    is_coupon = bool(re.search(r"\bcoupon\b", no_excl_low))

    if is_gift_card:
        group: OfferGroup = "GIFT_CARD"
        payment_mode: PaymentMode = "gift_card"
    elif is_emi and not is_both_emi_non_emi:
        group = "EMI"
        payment_mode = "emi"
    elif is_debit and not is_credit:
        group = "BANK_DEBIT"
        payment_mode = "debit_card"
    elif is_upi:
        group = "UPI_WALLET"
        payment_mode = "upi" if "upi" in no_excl_low else "wallet"
    elif is_coupon and not is_credit:
        group = "COUPON"
        payment_mode = "any"
    else:
        group = "BANK_CREDIT"
        payment_mode = "credit_card"

    if re.search(r"\bno\s+cost\s+emi\b", no_excl_low) and not re.search(r"\b(?:instant\s+discount|cashback)\b", no_excl_low):
        benefit_type: BenefitType = "NO_COST_EMI"
    elif re.search(r"\bexchange\s+(?:bonus|offer)\b", no_excl_low):
        benefit_type = "EXCHANGE_BONUS"
    elif is_gift_card:
        benefit_type = "GIFT_CARD_DISCOUNT"
    elif re.search(r"\bpop\s*coins?\b|\bcoins?\b", no_excl_low):
        benefit_type = "COINS"
    elif re.search(r"\breward\s+points?\b|\bcred\s+points?\b|\bpoints?\b", no_excl_low):
        benefit_type = "REWARD_POINTS"
    elif re.search(r"\bcashback\b", no_excl_low) and "instant discount" not in no_excl_low:
        benefit_type = "CASHBACK"
    elif is_coupon and not is_credit:
        benefit_type = "COUPON"
    else:
        benefit_type = "INSTANT_DISCOUNT"

    allowed_tenures, min_tenure = _extract_tenures(full_terms)

    # Extract range slab: "on ₹ 1,00,000 to ₹ 1,49,999" or "2,50,000 & Above"
    min_purchase: Decimal | None = None
    max_purchase: Decimal | None = None
    range_m = re.search(
        r"(?:on|of|from)\s*(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d+)?)\s*(?:to|-|–)\s*(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d+)?)",
        no_excl,
        flags=re.I,
    )
    if range_m:
        min_purchase = _dec(range_m.group(1))
        max_purchase = _dec(range_m.group(2))
    else:
        above_m = re.search(
            r"(?:on|made\s+on|orders?\s+above|min(?:imum)?\s*(?:purchase|spend|order|txn|transaction|cart\s+value)?(?:\s+(?:value|amount|of))?)\s*(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d+)?)\s*(?:&|and|\+)?\s*(?:above)?",
            no_excl,
            flags=re.I,
        )
        # Guard against matching discount value right after "on" when "min" isn't present
        if above_m and (
            "min" in above_m.group(0).lower()
            or "above" in above_m.group(0).lower()
            or "made on" in above_m.group(0).lower()
        ):
            min_purchase = _dec(above_m.group(1))

    # Clean purchase range / min purchase text before extracting discount figures
    no_range = re.sub(
        r"(?:on|of|from|made\s+on)\s*(?:₹|rs\.?|inr)?\s*[\d,]+(?:\.\d+)?\s*(?:to|-|–)\s*(?:₹|rs\.?|inr)?\s*[\d,]+(?:\.\d+)?",
        "",
        no_excl,
        flags=re.I,
    )
    no_range = re.sub(
        r"(?:min(?:imum)?\s*(?:purchase|spend|order|txn|transaction)(?:\s+(?:value|amount|of))?|orders?\s+above)\s*(?:₹|rs\.?|inr)?\s*[\d,]+(?:\.\d+)?",
        "",
        no_range,
        flags=re.I,
    )
    no_range = re.sub(
        r"(?:made\s+on)\s*(?:₹|rs\.?|inr)?\s*[\d,]+(?:\.\d+)?\s*(?:&|and)\s*above",
        "",
        no_range,
        flags=re.I,
    )

    pct_m = re.search(r"(\d+(?:\.\d+)?)\s*%", no_range)
    # Require explicit currency token OR reject trailing '%' so "up to 18%" never parses as cap ₹18!
    cap_m = re.search(
        r"(?:up\s*to|upto|max(?:imum)?(?:\s+(?:discount|cashback))?|capped\s+at)\s*(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)(?!\s*%)",
        no_range,
        flags=re.I,
    )
    flat_m = re.search(r"(?:flat|get)\s*(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)", no_range, flags=re.I)
    lead_amt_m = re.match(r"^\s*(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)\s*(?:instant\s+discount|cashback|off)", no_range, flags=re.I)
    any_amt_m = re.search(r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)", no_range, flags=re.I)
    has_upto = bool(re.search(r"\b(?:up\s*to|upto|max)\b", no_range, flags=re.I))

    rate_pct: Decimal | None = None
    flat_amount: Decimal | None = None
    max_cap: Decimal | None = None
    terms_complete = True
    missing_reason: str | None = None

    if benefit_type == "NO_COST_EMI":
        terms_complete = True
    elif pct_m:
        rate_pct = _dec(pct_m.group(1))
        if cap_m:
            max_cap = _dec(cap_m.group(1))
        elif has_upto:
            # "Get up to 20% cashback on MobiKwik..." with no cap -> teaser, never auto-count
            terms_complete = False
            missing_reason = "Only 'up to %' teaser shown without a fixed rate or maximum rupee cap."
    elif flat_m:
        flat_amount = _dec(flat_m.group(1))
    elif lead_amt_m:
        flat_amount = _dec(lead_amt_m.group(1))
    elif any_amt_m and not has_upto:
        flat_amount = _dec(any_amt_m.group(1))
    elif has_upto and any_amt_m:
        # Teaser only — e.g. "Get Upto Rs 15,000 Instant Discount on ICICI Bank Credit Cards EMI"
        max_cap = _dec(any_amt_m.group(1))
        terms_complete = False
        missing_reason = "Only teaser max cap shown; exact slab or % terms were not on this page."
    else:
        terms_complete = False
        missing_reason = "Discount rate or flat amount missing from offer terms."

    # Validity
    valid_from: date | None = None
    valid_to: date | None = None
    val_to_m = re.search(r"(?:valid\s+(?:till|until|upto|through)|offer\s+ends?)\s*(\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]+\s+\d{4}|\d{4}-\d{2}-\d{2})", full_terms, flags=re.I)
    if val_to_m:
        valid_to = _parse_date_token(val_to_m.group(1))
    val_range_m = re.search(r"from\s*(\d{1,2}\s+[A-Za-z]+\s+\d{4})\s*to\s*(\d{1,2}\s+[A-Za-z]+\s+\d{4})", full_terms, flags=re.I)
    if val_range_m:
        valid_from = _parse_date_token(val_range_m.group(1))
        valid_to = _parse_date_token(val_range_m.group(2))
    is_expired = bool(valid_to and valid_to < ref_date)

    # Payout timing & form
    payout_timing: str | None = None
    payout_form: str | None = None
    if benefit_type == "INSTANT_DISCOUNT":
        payout_timing = "Instant at checkout"
        payout_form = "Cart deduction"
    elif "amazon pay balance" in ctx_low:
        payout_form = "Amazon Pay balance (store wallet only)"
        payout_timing = "After billing cycle / order dispatch"
    elif benefit_type == "CASHBACK":
        days_m = re.search(r"(?:within|in)\s*(\d+\s*(?:days?|working\s+days?|months?))", full_terms, flags=re.I)
        payout_timing = f"Within {days_m.group(1)}" if days_m else "After statement cycle"
        payout_form = "Card statement credit"
    elif benefit_type == "GIFT_CARD_DISCOUNT":
        payout_timing = "Upfront when buying gift card"
        payout_form = "Discounted store gift card"

    # Usage limit
    lim_m = re.search(
        r"(once\s+per\s+(?:card|user|account|customer)|max(?:imum)?\s+\d+\s+(?:txn|transaction|order)s?\s+per\s+(?:card|user|account|month))",
        full_terms,
        flags=re.I,
    )
    usage_limit = lim_m.group(1).strip() if lim_m else None

    # Membership / dual-rate Amazon Pay ICICI handling
    requires_membership: str | None = None
    fallback_rate_pct: Decimal | None = None
    if "amazon pay icici" in low and benefit_type == "CASHBACK":
        requires_membership = "Amazon Prime"
        rate_pct = Decimal("5")
        fallback_rate_pct = Decimal("3")
        flat_amount = None
        max_cap = None
        terms_complete = True
        missing_reason = None

    ei = classify_eligible_instruments(full_terms, title=cleaned)
    ps = extract_product_scope(full_terms)

    if ei.is_ambiguous_select and terms_complete and benefit_type != "NO_COST_EMI":
        terms_complete = False
        missing_reason = "Exact eligible cards/issuer not listed in terms."

    mut_excl = (
        ["BANK_CREDIT", "BANK_DEBIT", "EMI"]
        if group == "GIFT_CARD"
        else (["GIFT_CARD"] if group in ("BANK_CREDIT", "BANK_DEBIT", "EMI") else [])
    )

    return UniversalOffer(
        store=store,
        offer_id=make_offer_id(store, cleaned),
        title=cleaned[:220],
        group=group,
        benefit_type=benefit_type,
        rate_pct=rate_pct,
        flat_amount=flat_amount,
        max_cap=max_cap,
        min_purchase=min_purchase,
        max_purchase=max_purchase,
        payment_mode=payment_mode,
        emi_only=is_emi and not is_both_emi_non_emi,
        non_emi_only=is_non_emi and not is_both_emi_non_emi,
        allowed_tenures=allowed_tenures,
        min_tenure_months=min_tenure,
        eligible_instruments=ei,
        product_scope=ps,
        requires_membership=requires_membership,
        fallback_rate_pct=fallback_rate_pct,
        usage_limit=usage_limit,
        valid_from=valid_from,
        valid_to=valid_to,
        payout_timing=payout_timing,
        payout_form=payout_form,
        source_url=source_url,
        scraped_at=ts,
        raw_terms_text=full_terms[:1000],
        confidence="high" if terms_complete else "low",
        terms_complete=terms_complete,
        missing_terms_reason=missing_reason,
        mutually_exclusive_with=mut_excl,
        is_expired=is_expired,
        is_cross_sell=is_cross_sell,
    )


def parse_amazon_offers_html(
    html: str,
    *,
    source_url: str = "",
    scraped_at: datetime | None = None,
) -> tuple[list[UniversalOffer], list[dict[str, str]], str | None, str | None]:
    """Parse Amazon.in `#itembox-*` cards, side-sheet metadata tokens, seller, and delivery text."""
    tree = HTMLParser(html or "")
    ts = scraped_at or datetime.now(timezone.utc)
    offers: list[UniversalOffer] = []
    sidesheet_tokens: list[dict[str, str]] = []
    seen_ids: set[str] = set()

    for node in tree.css("[id^='itembox-']"):
        decl = node.css_first("[data-side-sheet]")
        if decl is not None:
            raw_ss = decl.attributes.get("data-side-sheet") or ""
            try:
                parsed = json.loads(htmllib.unescape(raw_ss))
                if isinstance(parsed, dict):
                    sidesheet_tokens.append({str(k): str(v) for k, v in parsed.items()})
            except (json.JSONDecodeError, TypeError):
                pass
        # Extract individual offer text blocks (avoid grabbing nested truncate duplicate twice)
        text_el = node.css_first(".offers-items-content .a-truncate-full") or node.css_first(".offers-items-content")
        raw_txt = text_el.text(deep=True, separator=" ", strip=True) if text_el else node.text(deep=True, separator=" ", strip=True)
        uo = extract_universal_offer_from_clause(raw_txt, store="amazon_in", source_url=source_url, scraped_at=ts)
        if uo and uo.offer_id not in seen_ids:
            seen_ids.add(uo.offer_id)
            offers.append(uo)

    # Seller & delivery (real DOM only; None if absent)
    seller_el = tree.css_first("#sellerProfileTriggerId, #merchantInfoFeature_feature_div a, #tabular-buybox .tabular-buybox-text[tabular-attribute-name='Sold by']")
    seller_name = " ".join(seller_el.text(deep=True, separator=" ", strip=True).split()) if seller_el else None
    deliv_el = tree.css_first("#mir-layout-DELIVERY_BLOCK-slot-PRIMARY_DELIVERY_MESSAGE_LARGE, #deliveryBlockMessage")
    delivery_txt = " ".join(deliv_el.text(deep=True, separator=" ", strip=True).split()) if deliv_el else None
    if delivery_txt:
        delivery_txt = re.split(r"\s*(?:\.\s*Details|Or\s+fastest|Order\s+within|\.\s)", delivery_txt, maxsplit=1, flags=re.I)[0].strip()
        if len(delivery_txt) > 80:
            delivery_txt = delivery_txt[:80].rstrip()

    return offers, sidesheet_tokens, seller_name, delivery_txt


def parse_vijaysales_bank_offers_html(
    html: str,
    *,
    source_url: str = "https://www.vijaysales.com/event-pages/bank-offers",
    scraped_at: datetime | None = None,
) -> list[UniversalOffer]:
    """Parse real Vijay Sales `/event-pages/bank-offers` lines and slab lists into `UniversalOffer`s."""
    tree = HTMLParser(html or "")
    for tag in tree.css("script,style,header,nav,footer"):
        tag.decompose()
    ts = scraped_at or datetime.now(timezone.utc)

    lines = [
        " ".join(el.text(deep=True, separator=" ", strip=True).split())
        for el in tree.css("h1,h2,h3,h4,p,li,td")
    ]
    offers: list[UniversalOffer] = []
    seen_ids: set[str] = set()
    active_ctx = ""

    for line in lines:
        low = line.lower()
        if len(line) < 18 or len(line) > 360:
            continue
        if any(skip in low for skip in ("stay in touch", "is there a minimum", "most offers require", "to use these offers online")):
            continue
        # Capture section context lines like "HDFC Bank Credit / Debit Card – EMI Transactions 6 Month's & Above Tenure"
        if re.search(r"tenure|emi transactions\s*$", low) and "instant discount" not in low:
            active_ctx = line
            continue
        if not any(k in low for k in ("instant discount", "cashback")):
            continue
        # Ignore summary teaser line if exact slab lines follow for HDFC
        is_slab = bool(re.search(r"to\s*₹?\s*[\d,]+|& above", low))
        ctx = active_ctx if (is_slab or "hdfc" in low) else ""
        uo = extract_universal_offer_from_clause(
            line,
            store="vijaysales",
            source_url=source_url,
            scraped_at=ts,
            extra_context=ctx,
        )
        if uo and uo.offer_id not in seen_ids:
            seen_ids.add(uo.offer_id)
            offers.append(uo)
    return offers


def parse_vijaysales_pdp_meta(html: str) -> tuple[list[str], str | None]:
    """Extract embedded `bankLogoText` bank names and `thingsToRememberText` disclaimer from a Vijay Sales PDP."""
    unescaped = htmllib.unescape(html or "")
    banks: list[str] = []
    seen: set[str] = set()
    for m in re.finditer(r'"bankLogoText"\s*:\s*"([^"]{3,80})"', unescaped):
        b = m.group(1).strip()
        if b.lower() not in seen:
            seen.add(b.lower())
            banks.append(b)
    rem_m = re.search(r'"thingsToRememberText"\s*:\s*"([^"]{10,1200})"', unescaped)
    rem_txt = None
    if rem_m:
        raw_rem = rem_m.group(1).encode("utf-8").decode("unicode_escape", errors="ignore")
        rem_txt = " ".join(HTMLParser(raw_rem).text(deep=True, separator=" ", strip=True).split())[:500]
    return banks, rem_txt


def parse_jiomart_pdp_offers_and_seller(
    html: str,
    *,
    source_url: str = "",
    scraped_at: datetime | None = None,
) -> tuple[list[UniversalOffer], str | None, str | None]:
    """Extract real JioMart seller (`Reliance Retail Ltd.`) and any embedded promotion/coupon offers."""
    raw = html or ""
    ts = scraped_at or datetime.now(timezone.utc)
    seller_name: str | None = None
    seller_type: str | None = None

    m_name = re.search(r'"seller-name"\s*:\s*"([^"]{2,120})"', raw)
    if m_name:
        seller_name = m_name.group(1).strip()
    m_type = re.search(r'"seller-type"\s*:\s*"([^"]{1,30})"', raw)
    if m_type:
        seller_type = m_type.group(1).strip()

    offers: list[UniversalOffer] = []
    seen_ids: set[str] = set()
    for key in ("promotion_offers", "coupons"):
        for m in re.finditer(rf'"{key}"\s*:\s*(\[[^\]]{{10,4000}}\]|\{{[^\}}]{{10,4000}}\}})', raw):
            blob = m.group(1)
            for desc in re.findall(r'"(?:title|description|offer_text|label)"\s*:\s*"([^"]{12,260})"', blob):
                uo = extract_universal_offer_from_clause(desc, store="jiomart", source_url=source_url, scraped_at=ts)
                if uo and uo.offer_id not in seen_ids:
                    seen_ids.add(uo.offer_id)
                    offers.append(uo)
    return offers, seller_name, seller_type


def parse_flipkart_offers_html(
    html: str,
    *,
    source_url: str = "",
    scraped_at: datetime | None = None,
) -> list[UniversalOffer]:
    """Extract offers from Flipkart PDP HTML / `__INITIAL_STATE__`, flagging cross-sell coupons."""
    raw = html or ""
    ts = scraped_at or datetime.now(timezone.utc)
    offers: list[UniversalOffer] = []
    seen_ids: set[str] = set()

    # Flipkart embeds offer texts in JSON keys like `"value":"...","title":"Bank Offer"` or `"offerText"`
    for m in re.finditer(
        r'"(?:offerText|value|formattedDiscount|description)"\s*:\s*"([^"]{14,320}(?:bank\s+offer|instant\s+discount|cashback|no\s+cost\s+emi|coupon)[^"]{0,160})"',
        raw,
        flags=re.I,
    ):
        txt = htmllib.unescape(m.group(1)).replace("\\u0026", "&").replace("\\n", " ")
        uo = extract_universal_offer_from_clause(txt, store="flipkart", source_url=source_url, scraped_at=ts)
        if uo and uo.offer_id not in seen_ids:
            seen_ids.add(uo.offer_id)
            offers.append(uo)

    # Also check visible list items on rendered/saved Flipkart HTML
    tree = HTMLParser(raw)
    for el in tree.css("li, span, div"):
        txt = " ".join(el.text(deep=False, strip=True).split())
        if 18 <= len(txt) <= 280 and any(k in txt.lower() for k in ("bank offer", "instant discount", "cashback", "no cost emi", "unlock ")):
            uo = extract_universal_offer_from_clause(txt, store="flipkart", source_url=source_url, scraped_at=ts)
            if uo and uo.offer_id not in seen_ids:
                seen_ids.add(uo.offer_id)
                offers.append(uo)
    return offers


def resolve_offer_conflict(store_offer: UniversalOffer, aggregator_offer: UniversalOffer) -> UniversalOffer:
    """Store's own T&C always wins over an aggregator view. Logs conflict; never merges numbers."""
    store_amt = store_offer.flat_amount or store_offer.max_cap or store_offer.rate_pct
    agg_amt = aggregator_offer.flat_amount or aggregator_offer.max_cap or aggregator_offer.rate_pct
    if store_amt != agg_amt or store_offer.min_purchase != aggregator_offer.min_purchase:
        note = (
            f"Store T&C ({store_amt or 'n/a'}, min {store_offer.min_purchase or 'n/a'}) "
            f"overrides aggregator ({agg_amt or 'n/a'}, min {aggregator_offer.min_purchase or 'n/a'})."
        )
        return store_offer.model_copy(update={"conflict_note": note})
    return store_offer


class _LLMSpanField(BaseModel):
    value: str | None = None
    span: str | None = None


class LLMExtractedOfferTerms(BaseModel):
    """Strict non-arithmetic extraction schema returned by optional LLM fallback."""
    rate_pct_text: _LLMSpanField = Field(default_factory=_LLMSpanField)
    flat_amount_text: _LLMSpanField = Field(default_factory=_LLMSpanField)
    max_cap_text: _LLMSpanField = Field(default_factory=_LLMSpanField)
    min_purchase_text: _LLMSpanField = Field(default_factory=_LLMSpanField)
    eligible_clause: _LLMSpanField = Field(default_factory=_LLMSpanField)
    exclusion_clause: _LLMSpanField = Field(default_factory=_LLMSpanField)
    product_scope_clause: _LLMSpanField = Field(default_factory=_LLMSpanField)


def _span_ok(field: _LLMSpanField, raw_text: str) -> str | None:
    if not field.value or not field.span:
        return None
    if field.span.strip() in raw_text:
        return field.value.strip()
    return None


def extract_terms_with_llm_fallback(
    raw_text: str,
    *,
    store: str,
    source_url: str = "",
    llm_fn: Callable[[str], dict[str, Any]] | None = None,
) -> UniversalOffer | None:
    """Extract terms via optional injected LLM callable with verbatim substring span verification.

    Zero arithmetic is ever trusted from the LLM; every field is rejected if its
    quoted `span` is not an exact substring of `raw_text`.
    """
    if not raw_text.strip() or llm_fn is None:
        return None
    payload = llm_fn(raw_text)
    parsed = LLMExtractedOfferTerms.model_validate(payload)

    verified_rate = _span_ok(parsed.rate_pct_text, raw_text)
    verified_flat = _span_ok(parsed.flat_amount_text, raw_text)
    verified_cap = _span_ok(parsed.max_cap_text, raw_text)
    verified_min = _span_ok(parsed.min_purchase_text, raw_text)
    verified_elig = _span_ok(parsed.eligible_clause, raw_text) or ""
    verified_excl = _span_ok(parsed.exclusion_clause, raw_text) or ""
    verified_prod = _span_ok(parsed.product_scope_clause, raw_text) or ""

    rate_pct = _dec(verified_rate)
    flat_amount = _dec(verified_flat)
    max_cap = _dec(verified_cap)
    min_purchase = _dec(verified_min)

    terms_complete = bool(rate_pct or flat_amount)
    combined_clause = " ".join(p for p in (verified_elig, verified_excl, verified_prod) if p) or raw_text[:220]
    return UniversalOffer(
        store=store,
        offer_id=make_offer_id(store, raw_text),
        title=raw_text.strip()[:220],
        rate_pct=rate_pct,
        flat_amount=flat_amount,
        max_cap=max_cap,
        min_purchase=min_purchase,
        eligible_instruments=classify_eligible_instruments(combined_clause),
        product_scope=extract_product_scope(verified_prod or combined_clause),
        source_url=source_url,
        raw_terms_text=raw_text[:1000],
        confidence="medium" if terms_complete else "low",
        terms_complete=terms_complete,
        missing_terms_reason=None if terms_complete else "LLM span verification rejected or could not find discount terms.",
    )
