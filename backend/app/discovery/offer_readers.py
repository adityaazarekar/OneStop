"""Read the offers a store publishes for one product from the store's own structured data.

Text scraped off a page mixes in other products' prices. Flipkart and Reliance Digital also publish the offers of
this exact item as data, with the bank, the amount and the terms, so those are read instead."""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterator

from selectolax.lexbor import LexborHTMLParser

from app.pricing.fmt import fmt_inr
from app.pricing.offer_eligibility import UniversalOffer, classify_eligible_instruments
from app.pricing.terms_extractor import make_offer_id

_RUPEES = re.compile(r"₹\s*([\d,]+)")
_MONTHS = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
_DATE = r"(?:\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9},?\s+\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}|\d{1,2}[-/.]\d{1,2}[-/.]\d{4})"
_CLOCK = r"(?:\s*\([\d:. apmAPM]+\))?"
_PERIOD = re.compile(rf"({_DATE}){_CLOCK}\s*(?:to|till|until|and|-|–)\s*({_DATE})", re.I)
_UNTIL = re.compile(rf"(?:valid|offer|ends?|live)\s+(?:is\s+valid\s+)?(?:till|until|upto|up to|through|on)\s+({_DATE})", re.I)


def read_date(text: str) -> date | None:
    """'22 October 2026', 'Feb 15, 2027' and '31-10-2026' (day first, as Indian stores write it)."""
    if m := re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", text.strip()):
        day, month, year = (int(g) for g in m.groups())
    else:
        word, nums = re.search(r"[A-Za-z]{3,}", re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", text)), re.findall(r"\d+", text)
        month = _MONTHS.get(word.group(0)[:3].lower(), 0) if word else 0
        if len(nums) != 2:
            return None
        day, year = int(nums[0]), int(nums[1])
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _rupees(text: str | None) -> Decimal | None:
    m = _RUPEES.search(text or "")
    return Decimal(m.group(1).replace(",", "")) if m else None


def _walk(node: Any) -> Iterator[dict]:
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def _texts(node: Any) -> list[str]:
    return list(dict.fromkeys(str(d["contentValue"]).strip() for d in _walk(node) if d.get("contentValue")))


def read_flipkart_offers(html: str, *, source_url: str, scraped_at: datetime) -> list[UniversalOffer]:
    """The "Apply offers for maximum savings" box: each row is priced by Flipkart for this item."""
    m = re.search(r"window\.__INITIAL_STATE__\s*=\s*", html or "")
    if not m:
        return []
    try:
        state = json.JSONDecoder(strict=False).raw_decode(html[m.end():])[0]
    except ValueError:
        return []
    box = next((d for d in _walk(state) if "nepTitle" in d and isinstance(d.get("offers"), list)), None)
    out: list[UniversalOffer] = []
    for row in (r["value"] for d in _walk(box or {}) for r in d.get("bankOfferGrid") or [] if isinstance(r.get("value"), dict)):
        ctx = next((d["userSelectionContext"] for d in _walk(row.get("actionCta") or {}) if d.get("userSelectionContext")), "{}")
        try:
            pay = (json.loads(ctx).get("offerContext") or {})
        except ValueError:
            pay = {}
        name, notes, shown = str(row.get("offerTitle") or "").strip(), _texts(row.get("offerSubTitleRC")), str(row.get("discountedPriceText") or "")
        amount, modes = _rupees(shown), set(pay.get("instruments") or [])
        if not name or not amount:
            continue
        kind = notes[0].split("•")[0].strip() if notes else ""
        is_upi = "UPI" in modes or bool(pay.get("upiProviders")) or "upi" in f"{name} {kind}".lower()
        is_wallet = "WALLET" in modes or bool(pay.get("walletProviders"))
        title = f"{name} {kind}".strip()
        offer_id = next(iter(pay.get("offerIds") or []), "")
        common = dict(
            store="flipkart", source_url=source_url, scraped_at=scraped_at,
            eligible_instruments=classify_eligible_instruments(title, title=title),
            raw_terms_text=" · ".join([title, shown, *notes[1:]])[:1000], confidence="high",
        )
        if pay.get("transactionType") == "EMI" or "/m" in shown:
            months = pay.get("tenure") or next((int(n) for n in re.findall(r"\d+", str(row.get("tenure") or ""))), None)
            if months:
                out.append(UniversalOffer(
                    **common, offer_id=make_offer_id("flipkart", f"{title} emi {months}"), title=f"{title} EMI, {months} months",
                    group="EMI", benefit_type="NO_COST_EMI", payment_mode="emi", emi_only=True, allowed_tenures=[int(months)],
                    emi_monthly=amount, emi_total=amount * int(months)))
            continue
        later = any("cashback" in n.lower() for n in notes)
        until = next((d for n in notes for x in _UNTIL.findall(n) if (d := read_date(x))), None)
        out.append(UniversalOffer(
            **common, offer_id=make_offer_id("flipkart", offer_id or title), title=f"{shown} with {title}",
            group="UPI_WALLET" if is_upi or is_wallet else "BANK_DEBIT" if modes == {"DEBIT_CARD"} else "BANK_CREDIT",
            benefit_type="CASHBACK" if later else "INSTANT_DISCOUNT",
            payment_mode="upi" if is_upi else "wallet" if is_wallet else "debit_card" if modes == {"DEBIT_CARD"} else "credit_card",
            flat_amount=amount, non_emi_only=pay.get("transactionType") == "FULL_SWIPE", valid_to=until,
            is_expired=bool(until and until < scraped_at.date()),
            payout_timing="After the return period ends" if later else "At checkout",
            payout_form="Cashback to your card or bank account" if later else "Taken off the price"))
    return out


_WORDS = {"BANK", "CARD", "AXIS", "CITI", "LTD", "YES"}


def read_reliance_offers(data: dict, *, source_url: str, scraped_at: datetime) -> list[UniversalOffer]:
    """`promotions` data: bank offers with their terms page, and each bank's EMI plans with the full cost."""
    data = data.get("data") or {}
    out: list[UniversalOffer] = []
    for b in data.get("bank_offers") or []:
        text = " ".join(str(b.get("offer_desc") or "").split())
        rate, flat = b.get("offer_percentage"), b.get("fixed_offer_amount") or b.get("bank_offer_discount")
        if not text or not (rate or flat):
            continue
        method, months = str(b.get("payment_method") or "").upper(), [int(t) for t in b.get("tenure") or [] if str(t).isdigit()]
        emi, debit = "EMI" in method or bool(months), method.startswith("DC")
        cap, least = b.get("offer_capping"), b.get("min_car_amount")
        out.append(UniversalOffer(
            store="reliance_digital", offer_id=make_offer_id("reliance_digital", f"{b.get('offer_code')} {text}"), title=text,
            group="EMI" if emi else "UPI_WALLET" if method == "UPI" else "BANK_DEBIT" if debit else "BANK_CREDIT",
            benefit_type="CASHBACK" if "cashback" in f"{b.get('discount_type')} {text}".lower() else "INSTANT_DISCOUNT",
            rate_pct=Decimal(str(rate)) if rate else None, flat_amount=None if rate else Decimal(str(flat)),
            max_cap=Decimal(str(cap)) if cap else None, min_purchase=Decimal(str(least)) if least else None,
            payment_mode="emi" if emi else "upi" if method == "UPI" else "debit_card" if debit else "credit_card",
            emi_only=emi, non_emi_only=method in ("CC", "DC") and not months, allowed_tenures=months,
            eligible_instruments=classify_eligible_instruments(text, title=text),
            terms_url=b.get("tnc_url") or None, source_url=source_url, scraped_at=scraped_at,
            payout_timing="At checkout", payout_form="Taken off the price",
            raw_terms_text=f"{text} · {rate or fmt_inr(flat)}{'%' if rate else ''} off"
            + (f", up to {fmt_inr(cap)}" if cap else "") + (f", on {fmt_inr(least)} or more" if least else ""),
            confidence="high"))
    for bank, plans in (data.get("emi_data") or {}).items():
        plans = [p for p in plans or [] if p.get("total_amount") and p.get("tenure")]
        if not plans:
            continue
        best = min(plans, key=lambda p: (p["total_amount"], p["tenure"]))
        name = " ".join(w if len(w) <= 4 and w not in _WORDS or w == "ICICI" else w.title() for w in str(bank).split())
        out.append(UniversalOffer(
            store="reliance_digital", offer_id=make_offer_id("reliance_digital", f"{bank} emi"),
            title=f"{name} EMI, {best['tenure']} months", group="EMI", benefit_type="NO_COST_EMI", payment_mode="emi", emi_only=True,
            allowed_tenures=[int(best["tenure"])], emi_monthly=Decimal(str(best["emi_amount"])),
            emi_total=Decimal(str(best["total_amount"])), eligible_instruments=classify_eligible_instruments(name, title=name),
            source_url=source_url, scraped_at=scraped_at, confidence="high",
            raw_terms_text=f"{name}: {best['tenure']} months, {fmt_inr(best['total_amount'])} in total"))
    return out


def check_against_terms(offer: UniversalOffer, terms: str, today: date) -> UniversalOffer:
    """Hold an advertised offer to its own terms page. A page that says it is over beats the banner."""
    terms = " ".join((terms or "").split())
    if len(terms) < 80:
        return offer
    changes: dict[str, Any] = {}
    period = _PERIOD.search(terms)
    start, end = (read_date(period.group(1)), read_date(period.group(2))) if period else (None, None)
    if end is None and (until := _UNTIL.search(terms)):
        end = read_date(until.group(1))
    if end:
        changes.update(valid_from=start, valid_to=end)
        if end < today:
            changes.update(is_expired=True, conflict_note=f"The store still shows this offer, but its terms say it ended on {end:%d %b %Y}.")
        elif start and start > today:
            changes.update(is_expired=True, conflict_note=f"This offer starts on {start:%d %b %Y}.")
    if limit := re.search(r"(?:valid\s+)?(?:only\s+)?once\s+per\s+(?:card|user|customer|account)(?:\s+per\s+(?:month|quarter|day))?", terms, re.I):
        changes["usage_limit"] = limit.group(0)
    if "clubbed" in terms.lower() and re.search(r"(?:cannot|can\s*not|not)\s+be\s+clubbed", terms, re.I):
        changes["cannot_combine"] = True
    if period:
        changes["raw_terms_text"] = f"{offer.raw_terms_text} · Terms: {terms[max(0, period.start() - 60):period.end() + 40]}"[:1000]
    return offer.model_copy(update=changes)


_ADDED_FEE_RE = re.compile(r"\+\s*₹\s*([\d,]+)\s+((?:[A-Z][A-Za-z]+\s+){1,4}Fee)\b")


def read_added_fee(html: str) -> tuple[int, str]:
    """The fee printed beside the price as "+₹299 Protect Promise Fee". Fees named elsewhere on the page
    (for one offer, or for cash on delivery) depend on a choice, so they are left out."""
    tree = LexborHTMLParser(html)
    for tag in tree.css("script, style, noscript"):
        tag.decompose()
    text = " ".join((tree.body.text(separator=" ", strip=True) if tree.body else "").split())
    for amount, label in _ADDED_FEE_RE.findall(text):
        if not re.search(r"offer|delivery|cod\b", label, re.I) and 0 < (value := int(amount.replace(",", ""))) <= 2000:
            return value, label
    return 0, ""
