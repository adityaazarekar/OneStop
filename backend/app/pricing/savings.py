"""Phase 4 savings: two legs (buy a voucher, then check out) over approved offer rules only.

Plain Decimal arithmetic, no models. A rule counts only when a person approved it, it is in date,
the store and wallet match, and two rules combine only when the terms of both say so."""
from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.pricing.offers import CROSS_SELL_WORDS, q2, upto_problem

IST = timezone(timedelta(hours=5, minutes=30))
ZERO = Decimal(0)
InstrumentType = Literal["credit_card", "debit_card", "upi"]
INSTANT = ("instant_percent", "instant_flat")


class OfferRule(BaseModel):
    id: str = Field(pattern=r"^[\w.-]{1,64}$")
    leg: Literal["voucher", "checkout"]
    kind: Literal["instant_percent", "instant_flat", "cashback_percent", "cashback_flat", "points", "voucher_back_flat"]
    value: Decimal = Field(gt=0)
    points_per: Decimal = Field(default=Decimal(100), gt=0)
    point_value: Decimal | None = None
    cap: Decimal | None = Field(default=None, gt=0)
    cap_period: Literal["order", "month", "quarter"] = "order"
    min_spend: Decimal = Field(default=ZERO, ge=0)
    bank: str | None = None
    product: str | None = None
    instrument_type: InstrumentType | None = None
    stores: list[str] = Field(min_length=1)
    membership: str | None = None
    emi_only: bool = False
    fee: Decimal = Field(default=ZERO, ge=0)
    denominations: list[int] = Field(default_factory=list)
    monthly_purchase_limit: Decimal | None = None
    excluded_categories: list[str] = Field(default_factory=list)
    stacks_with: list[Literal["voucher", "card_offer"]] = Field(default_factory=list)
    status: Literal["draft", "approved", "rejected", "suspended"] = "draft"
    source_url: str = Field(min_length=1)
    clause: str = Field(min_length=1)
    valid_from: date
    valid_to: date

    @model_validator(mode="after")
    def _voucher_shape(self):
        if self.leg == "voucher" and (self.kind not in INSTANT or not self.denominations
                                      or min(self.denominations) < 100):
            raise ValueError("a voucher rule is an instant discount with denominations of 100 or more")
        return self


class Instrument(BaseModel):
    bank: str
    product: str = ""
    type: InstrumentType = "credit_card"


class Wallet(BaseModel):
    """Bank and product names only. Lives in the extension and is sent with each calculation."""
    instruments: list[Instrument] = Field(default_factory=list, max_length=30)
    memberships: list[str] = Field(default_factory=list, max_length=30)
    used: dict[str, Decimal] = Field(default_factory=dict)   # rule id -> cap already used this period
    emi: bool = False


class Saving(BaseModel):
    rule_id: str
    kind: Literal["now", "cashback", "points", "voucher"]
    amount: Decimal
    cap_period: str
    source_url: str
    clause: str
    valid_to: date


class Locked(BaseModel):
    rule_id: str
    reason: str
    clause: str
    source_url: str


class BackLater(BaseModel):
    cashback: Decimal = ZERO
    points: Decimal = ZERO
    voucher: Decimal = ZERO


class Savings(BaseModel):
    price: Decimal
    pay_now: Decimal
    back_later: BackLater
    effective: Decimal
    steps: list[str]
    savings: list[Saving] = Field(default_factory=list)
    lose_if: list[str] = Field(default_factory=list)
    locked: list[Locked] = Field(default_factory=list)
    pending: list[Locked] = Field(default_factory=list)  # drafts that apply here, not counted until approved


_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_STATED_CAP = re.compile(r"\b(?:max(?:imum)?|capped at)\b[^\d%]{0,30}\d", re.I)


def import_errors(rule: OfferRule, page_text: str) -> list[str]:
    """Why a drafted rule may not be stored. Empty list: the saved page backs every number in it."""
    errors = []
    clause = " ".join(rule.clause.split())
    if clause not in " ".join(page_text.split()):
        errors.append("the clause is not in the saved page text")
    written = {Decimal(n.replace(",", "")) for n in _NUMBER.findall(clause)}
    claimed = [("value", rule.value), ("cap", rule.cap), ("min_spend", rule.min_spend or None),
               ("point_value", rule.point_value), ("fee", rule.fee or None),
               ("monthly_purchase_limit", rule.monthly_purchase_limit),
               ("points_per", rule.points_per if rule.kind == "points" else None)]
    claimed += [("denomination", Decimal(d)) for d in rule.denominations]
    errors += [f"{name} {n} is not written in the clause" for name, n in claimed if n is not None and n not in written]
    problem = upto_problem(clause, rule.value, rule.cap)
    if problem:
        errors.append(problem)
    if rule.cap is None and _STATED_CAP.search(clause):
        errors.append("the clause states a maximum but the rule has no cap")
    words = CROSS_SELL_WORDS if rule.leg == "checkout" else CROSS_SELL_WORDS.replace("when bought with|", "")
    if re.search(rf"\b(?:{words})\b", clause, re.I):
        errors.append("cross-sell or bundle offer")
    return errors


def _rupees(x: Decimal) -> str:
    return str(int(x)) if x == int(x) else str(q2(x))


def _amount(rule: OfferRule, base: Decimal, wallet: Wallet) -> Decimal:
    """What `rule` gives on `base` rupees: rupees, or a point count for points rules."""
    if base <= 0 or base < rule.min_spend:
        return ZERO
    if rule.kind == "points":
        raw = (base // rule.points_per) * rule.value
    elif rule.kind.endswith("percent"):
        raw = base * rule.value / 100
    else:
        raw = rule.value
    if rule.cap is not None:
        left = rule.cap if rule.cap_period == "order" else rule.cap - wallet.used.get(rule.id, ZERO)
        raw = min(raw, max(left, ZERO))
    return raw if rule.kind == "points" else q2(min(raw, base))


def _fits(rule: OfferRule, card: Instrument | None) -> bool:
    if rule.bank is None and rule.product is None and rule.instrument_type is None:
        return True
    return card is not None and all(
        want is None or want.casefold() == have.casefold()
        for want, have in ((rule.bank, card.bank), (rule.product, card.product), (rule.instrument_type, card.type)))


def _card_name(rule: OfferRule) -> str:
    return " ".join(x for x in (rule.bank, rule.product, (rule.instrument_type or "").replace("_", " ")) if x)


def _reachable(denominations: list[int], limit: Decimal) -> list[int]:
    """Every voucher total up to `limit` that the denominations can make."""
    step = math.gcd(*denominations)
    ok = [True] + [False] * int(limit // step)
    for i in range(1, len(ok)):
        ok[i] = any(d <= i * step and ok[i - d // step] for d in denominations)
    return [i * step for i in range(1, len(ok)) if ok[i]]


def best_savings(price: Decimal, store: str, rules: list[OfferRule], wallet: Wallet, *,
                 category: str | None = None, today: date | None = None, now: datetime | None = None) -> Savings:
    price = q2(price)
    today = today or (now or datetime.now(timezone.utc)).astimezone(IST).date()
    cards: list[Instrument | None] = [None, *wallet.instruments]
    memberships = {m.casefold() for m in wallet.memberships}
    usable: list[OfferRule] = []
    locked: list[Locked] = []
    pending: list[Locked] = []
    for r in rules:
        if not r.valid_from <= today <= r.valid_to or store not in r.stores:
            continue
        if r.status == "draft":
            pending.append(Locked(rule_id=r.id, reason="waiting for your approval", clause=r.clause,
                                  source_url=r.source_url))
        if r.status != "approved":
            continue
        excluded = {c.casefold() for c in r.excluded_categories}
        if excluded and (category is None or category.casefold() in excluded):
            continue
        if r.emi_only and not wallet.emi:
            continue
        reason = None
        if r.membership and r.membership.casefold() not in memberships:
            reason = f"needs a membership you have not added: {r.membership}"
        elif not any(_fits(r, c) for c in cards):
            reason = f"with a card you do not have: {_card_name(r)}"
        if reason:
            locked.append(Locked(rule_id=r.id, reason=reason, clause=r.clause, source_url=r.source_url))
        else:
            usable.append(r)

    # what one checkout payment can carry: nothing, one rule, or an instant and a later rule on the same card
    checkout = [r for r in usable if r.leg == "checkout"]
    card_options: list[tuple[OfferRule, ...]] = [()]
    for card in cards:
        mine = [r for r in checkout if _fits(r, card)]
        pairs = [(a, b) for a in mine for b in mine if a.kind in INSTANT and b.kind not in INSTANT
                 and "card_offer" in a.stacks_with and "card_offer" in b.stacks_with]
        card_options += [o for o in [(r,) for r in mine] + pairs if o not in card_options]

    voucher_options: list[tuple[OfferRule | None, Decimal]] = [(None, ZERO)]
    for v in (r for r in usable if r.leg == "voucher"):
        limit = price
        if v.monthly_purchase_limit is not None:
            limit = min(limit, v.monthly_purchase_limit - wallet.used.get(v.id, ZERO))
        voucher_options += [(v, Decimal(a)) for a in _reachable(v.denominations, max(limit, ZERO))]

    best = None
    for voucher, face in voucher_options:
        bought_off = _amount(voucher, face, wallet) if voucher else ZERO
        if voucher and bought_off <= voucher.fee:
            continue
        buy = face - bought_off + voucher.fee if voucher else ZERO
        rest = price - face
        for option in card_options:
            if option and (rest == 0 or (voucher and not (
                    "card_offer" in voucher.stacks_with and all("voucher" in r.stacks_with for r in option)))):
                continue
            got = [(r, _amount(r, rest, wallet)) for r in option]
            if any(a <= (r.fee if r.kind in INSTANT else ZERO) for r, a in got):
                continue
            total = {k: sum((a for r, a in got if r.kind.startswith(k)), ZERO)
                     for k in ("instant", "cashback", "points", "voucher")}
            pay_now = q2(buy + rest - total["instant"] + sum((r.fee for r in option), ZERO))
            effective = q2(pay_now - total["cashback"])
            key = (effective, 2 if voucher else 1, pay_now, -(total["points"] + total["voucher"]))
            if best is None or key < best[0]:
                best = (key, voucher, face, bought_off, rest, got, total, pay_now, effective)

    _, voucher, face, bought_off, rest, got, total, pay_now, effective = best
    steps = []
    paid_for_vouchers = face - bought_off + voucher.fee if voucher else ZERO
    if voucher:
        with_card = f" with your {_card_name(voucher)}" if _card_name(voucher) else ""
        steps.append(f"Buy ₹{_rupees(face)} of vouchers for ₹{_rupees(paid_for_vouchers)}{with_card}.")
    if voucher and rest == 0:
        steps.append("Check out and pay with the vouchers.")
    else:
        name = _card_name(got[0][0]) if got else ""
        how = f"with your {name}" if name else "any way you like"
        first = "Use the vouchers at checkout and pay the remaining" if voucher else "Check out and pay"
        steps.append(f"{first} ₹{_rupees(pay_now - paid_for_vouchers)} {how}.")

    savings, lose_if = [], []
    for r, amount in ([(voucher, bought_off)] if voucher else []) + got:
        kind = "now" if r.kind in INSTANT else r.kind.split("_")[0]
        savings.append(Saving(rule_id=r.id, kind=kind, amount=amount, cap_period=r.cap_period,
                              source_url=r.source_url, clause=r.clause, valid_to=r.valid_to))
        lose_if.append(f"you pay after {r.valid_to.isoformat()}")
        if _card_name(r):
            lose_if.append(f"you do not pay with your {_card_name(r)}")
        if r.min_spend:
            lose_if.append(f"that payment is under ₹{_rupees(r.min_spend)}")
        if r.emi_only:
            lose_if.append("you do not choose EMI")

    return Savings(price=price, pay_now=pay_now, effective=effective, steps=steps, savings=savings,
                   back_later=BackLater(cashback=total["cashback"], points=total["points"], voucher=total["voucher"]),
                   lose_if=list(dict.fromkeys(lose_if)), locked=locked, pending=pending)
