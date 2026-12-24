"""Workstream 2: Explicit Offer Eligibility, Product-Scope Classifier & Universal Schema.

Maps every offer's raw terms clause to:
- `EligibleInstruments`: exact scope (`ALL_BANK_CARDS`, `ISSUER_ALL_CARDS`,
  `SPECIFIC_CARD_VARIANTS`, `NETWORK_SPECIFIC`), issuers, card variants, networks,
  card types, and excluded variants — with the verbatim supporting clause.
- `ProductScope`: included/excluded brands, categories, and SKUs (e.g.
  "not valid on Apple products", "smartphones excluded", "gold coins").
- `UniversalOffer`: unified offer record shared across all store adapters and
  evaluated deterministically by `universal_calculator.py`.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

OfferStatus = Literal["OFFERS_READ", "OFFERS_PARTIAL", "NO_OFFERS_FOUND", "OFFERS_BLOCKED"]
OfferGroup = Literal["GIFT_CARD", "BANK_CREDIT", "BANK_DEBIT", "EMI", "UPI_WALLET", "COUPON"]
BenefitType = Literal[
    "INSTANT_DISCOUNT",
    "CASHBACK",
    "REWARD_POINTS",
    "COINS",
    "GIFT_CARD_DISCOUNT",
    "NO_COST_EMI",
    "EXCHANGE_BONUS",
    "COUPON",
]
InstrumentScope = Literal[
    "ALL_BANK_CARDS",
    "ISSUER_ALL_CARDS",
    "SPECIFIC_CARD_VARIANTS",
    "NETWORK_SPECIFIC",
]
PaymentMode = Literal[
    "credit_card",
    "debit_card",
    "upi",
    "net_banking",
    "wallet",
    "emi",
    "gift_card",
    "any",
]


class EligibleInstruments(BaseModel):
    scope: InstrumentScope = "ALL_BANK_CARDS"
    issuers: list[str] = Field(default_factory=list)
    card_variants: list[str] = Field(default_factory=list)
    networks: list[str] = Field(default_factory=list)
    card_types: list[Literal["credit_card", "debit_card"]] = Field(default_factory=list)
    excluded_variants: list[str] = Field(default_factory=list)
    supporting_clause: str = ""
    is_ambiguous_select: bool = False


class ProductScope(BaseModel):
    included_brands: list[str] = Field(default_factory=list)
    excluded_brands: list[str] = Field(default_factory=list)
    included_categories: list[str] = Field(default_factory=list)
    excluded_categories: list[str] = Field(default_factory=list)
    excluded_skus: list[str] = Field(default_factory=list)
    supporting_clause: str = ""


class CardEligibilityMatch(BaseModel):
    card_name: str
    bank_name: str
    card_network: str
    eligible: bool
    reason: str
    supporting_clause: str = ""


class UniversalOffer(BaseModel):
    store: str
    offer_id: str
    title: str
    group: OfferGroup = "BANK_CREDIT"
    benefit_type: BenefitType = "INSTANT_DISCOUNT"
    rate_pct: Decimal | None = None
    flat_amount: Decimal | None = None
    max_cap: Decimal | None = None
    min_purchase: Decimal | None = None
    max_purchase: Decimal | None = None
    payment_mode: PaymentMode = "credit_card"
    emi_only: bool = False
    non_emi_only: bool = False
    allowed_tenures: list[int] = Field(default_factory=list)
    min_tenure_months: int | None = None
    eligible_instruments: EligibleInstruments = Field(default_factory=EligibleInstruments)
    product_scope: ProductScope = Field(default_factory=ProductScope)
    requires_membership: str | None = None
    fallback_rate_pct: Decimal | None = None
    usage_limit: str | None = None
    valid_from: date | None = None
    valid_to: date | None = None
    payout_timing: str | None = None
    payout_form: str | None = None
    terms_url: str | None = None
    emi_monthly: Decimal | None = None
    emi_total: Decimal | None = None
    cannot_combine: bool = False
    scope_note: str | None = None
    source_url: str = ""
    scraped_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    raw_terms_text: str = ""
    confidence: Literal["high", "medium", "low"] = "medium"
    terms_complete: bool = True
    missing_terms_reason: str | None = None
    conflict_note: str | None = None
    mutually_exclusive_with: list[str] = Field(default_factory=list)
    is_expired: bool = False
    is_cross_sell: bool = False


_ISSUER_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\bhdfc(?:\s+bank)?\b", "HDFC"),
    (r"\bicici(?:\s+bank)?\b", "ICICI"),
    (r"\bsbi(?:\s+bank|\s+card)?\b|\bstate\s+bank\s+of\s+india\b", "SBI"),
    (r"\baxis(?:\s+bank)?\b", "Axis"),
    (r"\bkotak(?:\s+mahindra)?(?:\s+bank)?\b", "Kotak"),
    (r"\bidfc\s+first(?:\s+bank)?\b|\bidfc\b", "IDFC"),
    (r"\bamex\b|\bamerican\s+express\b", "Amex"),
    (r"\byes\s+bank\b|\byes\s+pop\b", "YES Bank"),
    (r"\bindusind(?:\s+bank)?\b", "IndusInd"),
    (r"\bau\s+(?:small\s+finance\s+)?bank\b|\bau\s+ixigo\b", "AU"),
    (r"\bstandard\s+chartered\b|\bstanc\b", "Standard Chartered"),
    (r"\bhsbc\b", "HSBC"),
    (r"\brbl(?:\s+bank)?\b", "RBL"),
    (r"\bbank\s+of\s+baroda\b|\bbob(?:\s+card)?\b", "BOB"),
    (r"\bfederal(?:\s+bank)?\b", "Federal"),
    (r"\bonecard\b|\bone\s+card\b", "OneCard"),
    (r"\bpnb\b|\bpunjab\s+national(?:\s+bank)?\b", "Punjab National"),
    (r"\bdbs(?:\s+bank)?\b", "DBS"),
    (r"\bcanara(?:\s+bank)?\b", "Canara"),
    (r"\bunion\s+bank\b", "Union"),
    (r"\bbank\s+of\s+india\b(?<!state bank of india)", "Bank of India"),
    (r"\bidbi(?:\s+bank)?\b", "IDBI"),
    (r"\bcitibank\b|\bciti\s+bank\b", "Citi"),
    (r"\bbandhan(?:\s+bank)?\b", "Bandhan"),
)

ISSUERS: tuple[str, ...] = tuple(dict.fromkeys(name for _, name in _ISSUER_PATTERNS))

_VARIANT_PATTERNS: tuple[tuple[str, str, str], ...] = (
    (r"amazon\s+pay\s+icici(?:\s+bank)?(?:\s+credit\s+card)?", "Amazon Pay ICICI", "ICICI"),
    (r"flipkart\s+axis(?:\s+bank)?(?:\s+credit\s+card)?", "Flipkart Axis", "Axis"),
    (r"flipkart\s+sbi(?:\s+credit\s+card)?", "Flipkart SBI", "SBI"),
    (r"sbi\s+cashback|cashback\s+sbi\s+card", "SBI Cashback", "SBI"),
    (r"hdfc\s+infinia(?:\s+metal)?", "HDFC Infinia", "HDFC"),
    (r"hdfc\s+diners\s+club\s+black", "HDFC Diners Club Black", "HDFC"),
    (r"hdfc\s+regalia\s+gold", "HDFC Regalia Gold", "HDFC"),
    (r"hdfc\s+millennia", "HDFC Millennia", "HDFC"),
    (r"icici\s+sapphiro", "ICICI Sapphiro", "ICICI"),
    (r"axis\s+atlas", "Axis Atlas", "Axis"),
    (r"axis\s+ace", "Axis Ace", "Axis"),
    (r"amex\s+mrcc|membership\s+rewards\s+credit\s+card", "Amex MRCC", "Amex"),
    (r"amex\s+smartearn", "Amex SmartEarn", "Amex"),
    (r"idfc\s+first\s+classic", "IDFC FIRST Classic", "IDFC"),
    (r"kotak\s+811", "Kotak 811", "Kotak"),
    (r"yes\s+pop[- ]club", "YES POP-CLUB", "YES Bank"),
    (r"indusind\s+cred\s+rupay", "IndusInd CRED RuPay", "IndusInd"),
    (r"stanc\s+ultimate|standard\s+chartered\s+ultimate", "StanC Ultimate", "Standard Chartered"),
    (r"au\s+ixigo", "AU Ixigo", "AU"),
    (r"onecard\s+metal|one\s*card", "OneCard Metal", "OneCard"),
)

_NETWORK_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\brupay\b", "rupay"),
    (r"\bvisa\b", "visa"),
    (r"\bmastercard\b|\bmaster\s+card\b", "mastercard"),
    (r"\bamex\b|\bamerican\s+express\b", "amex"),
    (r"\bdiners(?:\s+club)?\b", "diners"),
)

_EXCLUSION_CLAUSE_RE = re.compile(
    r"(?:excluding|excludes?|except|not\s+(?:applicable|valid|eligible)\s+(?:on|for))\s+([^.;\n()]+)",
    flags=re.I,
)

_KNOWN_EXCLUSION_VARIANTS: tuple[tuple[str, str], ...] = (
    (r"amazon\s+pay\s+icici(?:\s+bank)?(?:\s+credit\s+card)?", "Amazon Pay ICICI"),
    (r"flipkart\s+axis(?:\s+bank)?(?:\s+credit\s+card)?", "Flipkart Axis"),
    (r"sbi\s+cashback|cashback\s+sbi", "SBI Cashback"),
    (r"corporate|commercial", "Corporate/Commercial cards"),
    (r"business\s+credit\s+cards?", "Business cards"),
    (r"diners(?:\s+club)?", "Diners Club cards"),
    (r"paytm\s+hdfc", "Paytm HDFC"),
    (r"co-?brand(?:ed)?", "Co-branded cards"),
    (r"prepaid|virtual\s+cards?", "Prepaid/Virtual cards"),
    (r"add-?on\s+cards?", "Add-on cards"),
)

_KNOWN_BRANDS: tuple[str, ...] = (
    "apple", "iphone", "ipad", "macbook", "airpods", "oneplus", "samsung", "xiaomi",
    "redmi", "realme", "vivo", "oppo", "google", "pixel", "motorola", "nothing",
    "sony", "lg", "dell", "hp", "lenovo", "asus", "acer", "levi", "nike", "adidas",
)

_BRAND_CANON = {
    "iphone": "apple",
    "ipad": "apple",
    "macbook": "apple",
    "airpods": "apple",
    "redmi": "xiaomi",
    "pixel": "google",
    "levi": "levis",
}

_KNOWN_CATEGORIES: tuple[str, ...] = (
    "gold coins",
    "gold coin",
    "gift cards",
    "gift card",
    "jewellery",
    "jewelry",
    "smartphones",
    "smartphone",
    "mobiles",
    "mobile phones",
    "laptops",
    "laptop",
    "appliances",
    "groceries",
    "grocery",
    "fashion",
    "accessories",
    "tablets",
    "watches",
    "software",
    "subscriptions",
    "digital products",
    "infant nutrition",
)


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for x in items:
        key = x.strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(x.strip())
    return out


def _normalize_brand(b: str | None) -> str:
    low = (b or "").strip().lower().replace("'", "").replace("’", "")
    return _BRAND_CANON.get(low, low)


def _split_sentences_around_match(text: str, start: int, end: int) -> str:
    left = max(0, max(text.rfind(".", 0, start), text.rfind(";", 0, start), text.rfind("\n", 0, start)) + 1)
    candidates = [text.find(sep, end) for sep in (".", ";", "\n") if text.find(sep, end) != -1]
    right = min(candidates) if candidates else len(text)
    return " ".join(text[left:right].split()).strip()


def classify_eligible_instruments(raw_terms_text: str, *, title: str = "") -> EligibleInstruments:
    """Classify exact eligible card variants, issuers, networks, and exclusions with supporting clause."""
    combined = " ".join(part for part in (title, raw_terms_text) if part).strip()
    if not combined:
        return EligibleInstruments(
            scope="ALL_BANK_CARDS",
            supporting_clause="",
            is_ambiguous_select=True,
        )

    excluded_variants: list[str] = []
    excl_spans: list[tuple[int, int]] = []
    clause_parts: list[str] = []

    for m in _EXCLUSION_CLAUSE_RE.finditer(combined):
        excl_body = m.group(1)
        matched_any = False
        for pat, label in _KNOWN_EXCLUSION_VARIANTS:
            if re.search(pat, excl_body, flags=re.I):
                excluded_variants.append(label)
                matched_any = True
        if matched_any:
            excl_spans.append((m.start(), m.end()))
            clause_parts.append(" ".join(m.group(0).split()))

    # Strip exclusion clauses before identifying INCLUDED variants / issuers / networks
    chars = list(combined)
    for s, e in excl_spans:
        for i in range(s, e):
            chars[i] = " "
    incl_text = "".join(chars)
    # Also strip parenthetical "(excluding ...)" remnants
    incl_text = re.sub(r"\(\s*\)", " ", incl_text)

    # Also detect inline exclusion like "Amazon Pay ICICI excluded"
    for m in re.finditer(r"([A-Za-z0-9 &/-]{4,40})\s+(?:is|are)?\s*(?:excluded|not\s+eligible|not\s+applicable)", combined, flags=re.I):
        chunk = m.group(1)
        for pat, label in _KNOWN_EXCLUSION_VARIANTS:
            if re.search(pat, chunk, flags=re.I):
                excluded_variants.append(label)
                clause_parts.append(" ".join(m.group(0).split()))

    excluded_variants = _dedupe(excluded_variants)

    card_variants: list[str] = []
    variant_issuers: list[str] = []
    for pat, label, issuer in _VARIANT_PATTERNS:
        if re.search(pat, incl_text, flags=re.I):
            card_variants.append(label)
            variant_issuers.append(issuer)
    card_variants = _dedupe(card_variants)

    issuers: list[str] = list(variant_issuers)
    for pat, label in _ISSUER_PATTERNS:
        if re.search(pat, incl_text, flags=re.I):
            issuers.append(label)
    issuers = _dedupe(issuers)

    # Detect explicit network-only language (avoid treating "Visa" inside generic boilerplate as network-only)
    networks: list[str] = []
    for pat, net in _NETWORK_PATTERNS:
        if re.search(pat, incl_text, flags=re.I):
            # Only treat "amex" as network when it's explicitly listed with networks or issuer
            networks.append(net)
    networks = _dedupe(networks)
    explicit_network_only = bool(
        re.search(r"\b(?:rupay|visa|mastercard|diners(?:\s+club)?)\s+(?:credit|debit|cards?|only|transactions?)\b", incl_text, flags=re.I)
        or re.search(r"\bonly\s+(?:on\s+)?(?:rupay|visa|mastercard|diners(?:\s+club)?)\b", incl_text, flags=re.I)
    )

    card_types: list[Literal["credit_card", "debit_card"]] = []
    both = re.search(r"\bcredit\s*(?:/|&|,|and|or)\s*debit\b|\bdebit\s*(?:/|&|,|and|or)\s*credit\b", incl_text, flags=re.I)
    if both or re.search(r"\bcredit\s+card|\bcc\s+emi|\bcards?\s+emi\b", incl_text, flags=re.I):
        card_types.append("credit_card")
    if both or re.search(r"\bdebit\s+card|\bdc\s+emi\b", incl_text, flags=re.I):
        card_types.append("debit_card")

    is_ambiguous_select = False
    if card_variants:
        scope: InstrumentScope = "SPECIFIC_CARD_VARIANTS"
    elif explicit_network_only and networks and not issuers:
        scope = "NETWORK_SPECIFIC"
    elif issuers:
        scope = "ISSUER_ALL_CARDS"
    elif re.search(r"\ball\s+(?:bank|credit|debit)\s+cards?\b|\bany\s+(?:bank|credit|debit)\s+card\b", incl_text, flags=re.I):
        scope = "ALL_BANK_CARDS"
    elif re.search(r"\bselect(?:ed)?\s+(?:bank\s+)?(?:credit|debit)?\s*cards?\b", incl_text, flags=re.I):
        scope = "ALL_BANK_CARDS"
        is_ambiguous_select = True
    else:
        scope = "ALL_BANK_CARDS"
        if re.search(r"\bbank\s+offer|\binstant\s+discount\b", incl_text, flags=re.I) and not re.search(r"\bupi\b|\bwallet\b|\bnet\s*banking\b", incl_text, flags=re.I):
            is_ambiguous_select = True

    # Build concise supporting clause from title/raw terms
    primary_clause = " ".join((title or raw_terms_text).split())[:220]
    if raw_terms_text and len(raw_terms_text) <= 260:
        primary_clause = " ".join(raw_terms_text.split())
    elif raw_terms_text:
        hit = re.search(r"(?:valid|applicable|offer|discount|cashback)[^.;\n]{0,180}", raw_terms_text, flags=re.I)
        if hit:
            primary_clause = " ".join(hit.group(0).split())[:220]
    if clause_parts:
        extra = "; ".join(_dedupe(clause_parts))
        if extra.lower() not in primary_clause.lower():
            primary_clause = f"{primary_clause} ({extra})"[:280]

    return EligibleInstruments(
        scope=scope,
        issuers=issuers,
        card_variants=card_variants,
        networks=networks if (explicit_network_only or scope == "NETWORK_SPECIFIC") else [],
        card_types=card_types,
        excluded_variants=excluded_variants,
        supporting_clause=primary_clause,
        is_ambiguous_select=is_ambiguous_select,
    )


_PRODUCT_EXCL_RE = re.compile(
    r"(?:not\s+(?:valid|applicable|eligible)\s+(?:on|for)|excludes?|excluding|except\s+(?:on|for)?)\s+([^.;\n]+)",
    flags=re.I,
)
_PRODUCT_INCL_RE = re.compile(
    r"(?:valid\s+only\s+(?:on|for)|applicable\s+only\s+(?:on|for)|only\s+for\s+purchases?\s+of)\s+([^.;\n]+)",
    flags=re.I,
)


def extract_product_scope(raw_terms_text: str) -> ProductScope:
    """Extract included/excluded brands, categories, and SKUs from full offer T&C text."""
    text = raw_terms_text or ""
    if not text.strip():
        return ProductScope()

    excluded_brands: list[str] = []
    excluded_categories: list[str] = []
    included_brands: list[str] = []
    included_categories: list[str] = []
    clauses: list[str] = []

    for m in _PRODUCT_EXCL_RE.finditer(text):
        body = m.group(1)
        body_low = body.lower()
        found = False
        for b in _KNOWN_BRANDS:
            if re.search(rf"\b{re.escape(b)}s?\b", body_low):
                excluded_brands.append(_normalize_brand(b))
                found = True
        for cat in _KNOWN_CATEGORIES:
            if re.search(rf"\b{re.escape(cat)}\b", body_low):
                excluded_categories.append(cat.rstrip("s") if cat.endswith("s") and cat not in ("accessories",) else cat)
                found = True
        if found:
            clauses.append(_split_sentences_around_match(text, m.start(), m.end())[:200])

    # Also detect "<brand/category> (products) excluded"
    for m in re.finditer(r"\b([A-Za-z0-9 &/-]{3,40})\s+(?:are\s+)?(?:excluded|not\s+eligible)\b", text, flags=re.I):
        chunk_low = m.group(1).lower()
        found = False
        for b in _KNOWN_BRANDS:
            if re.search(rf"\b{re.escape(b)}s?\b", chunk_low):
                excluded_brands.append(_normalize_brand(b))
                found = True
        for cat in _KNOWN_CATEGORIES:
            if re.search(rf"\b{re.escape(cat)}\b", chunk_low):
                excluded_categories.append(cat.rstrip("s") if cat.endswith("s") and cat not in ("accessories",) else cat)
                found = True
        if found:
            clauses.append(" ".join(m.group(0).split())[:160])

    for m in _PRODUCT_INCL_RE.finditer(text):
        body_low = m.group(1).lower()
        found = False
        for b in _KNOWN_BRANDS:
            if re.search(rf"\b{re.escape(b)}s?\b", body_low):
                included_brands.append(_normalize_brand(b))
                found = True
        for cat in _KNOWN_CATEGORIES:
            if re.search(rf"\b{re.escape(cat)}\b", body_low):
                included_categories.append(cat.rstrip("s") if cat.endswith("s") and cat not in ("accessories",) else cat)
                found = True
        if found:
            clauses.append(_split_sentences_around_match(text, m.start(), m.end())[:200])

    return ProductScope(
        included_brands=_dedupe(included_brands),
        excluded_brands=_dedupe(excluded_brands),
        included_categories=_dedupe(included_categories),
        excluded_categories=_dedupe(excluded_categories),
        supporting_clause=" | ".join(_dedupe(clauses))[:260],
    )


def evaluate_product_scope(
    scope: ProductScope,
    *,
    brand: str | None = None,
    category: str | None = None,
    sku: str | None = None,
    title: str | None = None,
) -> tuple[bool, str | None]:
    """Check whether an offer applies to the product being compared."""
    norm_brand = _normalize_brand(brand)
    cat_low = (category or "").strip().lower()
    title_low = (title or "").strip().lower()
    sku_low = (sku or "").strip().lower()

    if sku_low and any(sku_low == ex.lower() for ex in scope.excluded_skus):
        return False, f"Doesn't apply to SKU {sku}"

    for ex_b in scope.excluded_brands:
        canon_ex = _normalize_brand(ex_b)
        if norm_brand and norm_brand == canon_ex:
            return False, f"Doesn't apply to {canon_ex.title()} products"
        if not norm_brand and title_low and re.search(rf"\b{re.escape(canon_ex)}\b", title_low):
            return False, f"Doesn't apply to {canon_ex.title()} products"
        if canon_ex == "apple" and title_low and re.search(r"\b(?:iphone|ipad|macbook|airpods)\b", title_low):
            return False, "Doesn't apply to Apple products"

    for ex_c in scope.excluded_categories:
        ex_low = ex_c.lower()
        if (cat_low and ex_low in cat_low) or (
            ex_low in ("smartphone", "mobile phone", "mobile")
            and title_low
            and re.search(r"\b(?:iphone|oneplus|galaxy|pixel|smartphone|5g)\b", title_low)
        ):
            return False, f"Doesn't apply to {ex_c} category"

    if scope.included_brands:
        matched_brand = False
        for inc_b in scope.included_brands:
            canon_inc = _normalize_brand(inc_b)
            if (norm_brand and norm_brand == canon_inc) or (title_low and re.search(rf"\b{re.escape(canon_inc)}\b", title_low)):
                matched_brand = True
                break
        if not matched_brand:
            listed = ", ".join(b.title() for b in scope.included_brands)
            return False, f"Only valid on {listed} products"

    if scope.included_categories and cat_low:
        if not any(inc.lower() in cat_low for inc in scope.included_categories):
            listed = ", ".join(scope.included_categories)
            return False, f"Only valid on {listed}"

    return True, None


def _norm_card_token(name: str, bank: str = "") -> str:
    return " ".join(f"{bank} {name}".lower().replace("-", " ").split())


def is_card_eligible_for_offer(
    offer: UniversalOffer,
    *,
    card_name: str,
    bank_name: str,
    card_network: str = "visa",
    card_type: Literal["credit_card", "debit_card"] = "credit_card",
) -> CardEligibilityMatch:
    """Determine whether one specific DB card matches `offer.eligible_instruments`."""
    ei = offer.eligible_instruments
    full_low = _norm_card_token(card_name, bank_name)
    net_low = (card_network or "").strip().lower()
    bank_low = (bank_name or "").strip().lower()

    # 1. Explicit variant exclusions always win!
    for excl in ei.excluded_variants:
        el = excl.lower().replace("-", " ")
        if el == "amazon pay icici" and "amazon pay" in full_low and "icici" in full_low:
            return CardEligibilityMatch(
                card_name=card_name, bank_name=bank_name, card_network=card_network,
                eligible=False,
                reason="Excluded: Amazon Pay ICICI Bank Credit Card",
                supporting_clause=ei.supporting_clause,
            )
        if el == "flipkart axis" and "flipkart" in full_low and "axis" in full_low:
            return CardEligibilityMatch(
                card_name=card_name, bank_name=bank_name, card_network=card_network,
                eligible=False,
                reason="Excluded: Flipkart Axis Bank Credit Card",
                supporting_clause=ei.supporting_clause,
            )
        if el == "sbi cashback" and "sbi" in full_low and "cashback" in full_low:
            return CardEligibilityMatch(
                card_name=card_name, bank_name=bank_name, card_network=card_network,
                eligible=False,
                reason="Excluded: SBI Cashback card",
                supporting_clause=ei.supporting_clause,
            )
        if "diners" in el and (net_low == "diners" or "diners" in full_low):
            return CardEligibilityMatch(
                card_name=card_name, bank_name=bank_name, card_network=card_network,
                eligible=False,
                reason="Excluded: Diners Club cards",
                supporting_clause=ei.supporting_clause,
            )
        if ("corporate" in el or "commercial" in el) and ("corporate" in full_low or "commercial" in full_low):
            return CardEligibilityMatch(
                card_name=card_name, bank_name=bank_name, card_network=card_network,
                eligible=False,
                reason="Excluded: corporate/commercial cards",
                supporting_clause=ei.supporting_clause,
            )

    # 2. Card type (credit vs debit)
    if ei.card_types and card_type not in ei.card_types:
        allowed = " or ".join(ct.replace("_", " ") for ct in ei.card_types)
        return CardEligibilityMatch(
            card_name=card_name, bank_name=bank_name, card_network=card_network,
            eligible=False,
            reason=f"Requires {allowed}",
            supporting_clause=ei.supporting_clause,
        )

    # 3. Scope check
    if ei.scope == "SPECIFIC_CARD_VARIANTS":
        for var in ei.card_variants:
            tokens = [t for t in var.lower().replace("-", " ").split() if t not in ("bank", "credit", "card")]
            if all(tok in full_low for tok in tokens):
                return CardEligibilityMatch(
                    card_name=card_name, bank_name=bank_name, card_network=card_network,
                    eligible=True,
                    reason=f"Matches {var}",
                    supporting_clause=ei.supporting_clause,
                )
        return CardEligibilityMatch(
            card_name=card_name, bank_name=bank_name, card_network=card_network,
            eligible=False,
            reason=f"Only for {', '.join(ei.card_variants)}",
            supporting_clause=ei.supporting_clause,
        )

    if ei.scope == "NETWORK_SPECIFIC":
        if net_low and net_low in [n.lower() for n in ei.networks]:
            return CardEligibilityMatch(
                card_name=card_name, bank_name=bank_name, card_network=card_network,
                eligible=True,
                reason=f"Matches {net_low.upper()} network",
                supporting_clause=ei.supporting_clause,
            )
        return CardEligibilityMatch(
            card_name=card_name, bank_name=bank_name, card_network=card_network,
            eligible=False,
            reason=f"Only for {', '.join(n.upper() for n in ei.networks)} cards",
            supporting_clause=ei.supporting_clause,
        )

    if ei.scope == "ISSUER_ALL_CARDS":
        issuer_hit = False
        for iss in ei.issuers:
            il = iss.lower()
            if il in bank_low or il in full_low:
                issuer_hit = True
                break
        if issuer_hit:
            return CardEligibilityMatch(
                card_name=card_name, bank_name=bank_name, card_network=card_network,
                eligible=True,
                reason=f"All {', '.join(ei.issuers)} cards eligible (unless excluded)",
                supporting_clause=ei.supporting_clause,
            )
        return CardEligibilityMatch(
            card_name=card_name, bank_name=bank_name, card_network=card_network,
            eligible=False,
            reason=f"Only for {', '.join(ei.issuers)} cards",
            supporting_clause=ei.supporting_clause,
        )

    if ei.is_ambiguous_select:
        return CardEligibilityMatch(
            card_name=card_name, bank_name=bank_name, card_network=card_network,
            eligible=False,
            reason="Issuer/card variants not specified in terms",
            supporting_clause=ei.supporting_clause,
        )

    return CardEligibilityMatch(
        card_name=card_name, bank_name=bank_name, card_network=card_network,
        eligible=True,
        reason="Eligible on any bank card (unless excluded)",
        supporting_clause=ei.supporting_clause,
    )


def match_offer_to_db_cards(
    offer: UniversalOffer,
    catalog_cards: list[dict[str, Any]],
) -> list[CardEligibilityMatch]:
    """Map a `UniversalOffer` against every real card dict (`card_name`, `bank_name`, `card_network`)."""
    out: list[CardEligibilityMatch] = []
    for c in catalog_cards:
        out.append(
            is_card_eligible_for_offer(
                offer,
                card_name=str(c.get("card_name", "")),
                bank_name=str(c.get("bank_name", "")),
                card_network=str(c.get("card_network", "visa")),
                card_type=c.get("card_type", "credit_card"),
            )
        )
    return out


_NOT_BANKS = ("Amex", "OneCard", "Bank of India", "HSBC", "Standard Chartered")


def format_who_gets_it(ei: EligibleInstruments) -> str:
    """Plain-English summary for offer detail rows ('All ICICI credit cards except Amazon Pay ICICI')."""
    if ei.is_ambiguous_select:
        return "Select cards (exact list not stated in terms)"
    ctype = ""
    if ei.card_types == ["credit_card"]:
        ctype = "credit cards"
    elif ei.card_types == ["debit_card"]:
        ctype = "debit cards"
    elif ei.card_types:
        ctype = "credit & debit cards"
    else:
        ctype = "cards"

    if ei.scope == "SPECIFIC_CARD_VARIANTS" and ei.card_variants:
        base = ", ".join(ei.card_variants)
    elif ei.scope == "NETWORK_SPECIFIC" and ei.networks:
        base = f"{', '.join(n.upper() for n in ei.networks)} {ctype} only"
    elif ei.scope == "ISSUER_ALL_CARDS" and ei.issuers:
        base = f"{', '.join(i if i in _NOT_BANKS or i.endswith('Bank') else f'{i} Bank' for i in ei.issuers)} {ctype}"
    else:
        base = f"All bank {ctype}"

    if ei.excluded_variants:
        base += f" (except {', '.join(ei.excluded_variants)})"
    return base
