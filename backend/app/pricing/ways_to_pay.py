"""Every valid way to pay for one item at one store, with the cheapest first.

One way = one payment method. Two offers are never added together unless a store says they combine, so nothing here
depends on a stack that fails at checkout. Reward points are shown beside a way and never lower its price: only money
(cash, or balance you can spend at that store) does."""
from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime
from decimal import ROUND_DOWN, Decimal
from math import gcd
from typing import Any, Callable, Literal, NamedTuple

from pydantic import BaseModel, Field

from app.pricing.fmt import fmt_inr
from app.pricing.offer_eligibility import (
    UniversalOffer,
    evaluate_product_scope,
    format_who_gets_it,
    is_card_eligible_for_offer,
)

ZERO = Decimal(0)
Kind = Literal["plain", "card", "upi", "wallet", "coupon", "gift_card", "net_banking"]


class GiftCardRate(BaseModel):
    """A gift card discount read from a selling site, or an approved voucher rule."""
    store: str = Field(max_length=80)
    site: str = Field(min_length=1, max_length=60)
    percent_off: Decimal = Field(gt=0, le=50)
    max_value: Decimal | None = Field(default=None, gt=0, description="most gift card value this rate can buy")
    denominations: list[int] = Field(default_factory=list, max_length=30)
    rates: dict[int, Decimal] = Field(default_factory=dict)  # card value -> its own discount, where the site gives one per value
    min_card: int | None = None       # with max_card: any amount in this range can be bought as one card
    max_card: int | None = None
    fee: Decimal = Field(default=ZERO, ge=0)
    max_cards: int | None = Field(default=None, gt=0, description="most gift cards one order accepts")
    max_purchase: int | None = None   # most cards the site sells in one go
    can_combine: bool | None = None   # several cards in one order; None when no site says
    in_store: bool = False            # the store takes it only at its counters
    pay_by: str = ""                  # the payment method this rate needs on the selling site
    checked_at: datetime | None = None
    valid_to: date | None = None
    terms: str = Field(default="", max_length=500)
    url: str = Field(default="", max_length=500, pattern=r"^(https://.*)?$")


class CardReward(NamedTuple):
    """What a card returns by itself on one payment, limits already counted."""
    money: Decimal = ZERO             # cash, or balance to spend at that store
    form: str = ""
    note: str = ""
    points: str = ""                  # "12,490 POPcoins"
    points_value: int = 0             # what they are worth in rupees; shown, never taken off the price


class WayToPay(BaseModel):
    kind: Kind
    label: str
    card_types: list[str] = Field(default_factory=list)   # credit_card, debit_card; empty when the store does not say
    usable: bool                      # the shopper can do this now: open to everyone, or a card they saved
    needs: str | None = None          # what they would need when it is not
    pay_now: int
    back_later: int = 0
    final: int
    saving: int
    fee: int = 0                      # what the store adds to every order; already in pay_now and final
    fee_label: str = ""
    back_form: str | None = None
    back_when: str | None = None
    points_note: str | None = None
    points: str = ""
    points_value: int = 0
    steps: list[str] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)
    offer_text: str = ""
    terms_url: str = ""
    card_url: str = ""                # the bank's own page for this card, with its reward terms
    checked_at: str = ""
    site: str = ""                    # where to buy the gift card
    percent_off: float | None = None
    in_store: bool = False            # works only at the counter, so never the pick for an online order


class EmiPlan(BaseModel):
    label: str
    months: int | None = None
    monthly: int | None = None
    total: int | None = None
    extra_cost: int | None = None     # total minus the price paid at once; negative means it costs less
    discount: int = 0
    conditions: list[str] = Field(default_factory=list)
    terms_url: str = ""


class NotCounted(BaseModel):
    title: str
    reason: str
    up_to: int | None = None          # the most the store says it could be, when it gives only a teaser
    if_full: int | None = None        # final cost if the store gives all of it: worth a look at checkout, never promised
    terms_url: str = ""


class WaysToPay(BaseModel):
    price: int
    best: WayToPay                    # cheapest way open to this shopper
    better_with: WayToPay | None = None   # cheaper still, with a card they have not saved
    ways: list[WayToPay] = Field(default_factory=list)
    emi: list[EmiPlan] = Field(default_factory=list)
    not_counted: list[NotCounted] = Field(default_factory=list)
    upi_note: str | None = None
    gift_card_note: str | None = None


def _int(v: Decimal) -> int:
    return int(v.quantize(Decimal(1), rounding=ROUND_DOWN))


def _amount(o: UniversalOffer, price: Decimal) -> Decimal:
    if o.flat_amount:
        return min(o.flat_amount, price)
    amount = price * (o.rate_pct or ZERO) / 100
    return min(amount, o.max_cap or amount, price).quantize(Decimal(1), rounding=ROUND_DOWN)


def _why_not(o: UniversalOffer, price: Decimal, today: date, product: dict[str, Any]) -> str | None:
    """The one reason this offer cannot be used for this item today, or None."""
    if o.conflict_note and (o.is_expired or not o.terms_complete):
        return o.conflict_note
    if o.is_expired or (o.valid_to and o.valid_to < today):
        return f"Ended on {o.valid_to:%d %b %Y}." if o.valid_to else "Ended."
    if o.valid_from and o.valid_from > today:
        return f"Starts on {o.valid_from:%d %b %Y}."
    ok, why = evaluate_product_scope(o.product_scope, **product)
    if not ok:
        return why or "Not for this item."
    if o.min_purchase and price < o.min_purchase:
        return f"Needs an order of {fmt_inr(o.min_purchase)} or more."
    if o.max_purchase and price > o.max_purchase:
        return f"Only for orders up to {fmt_inr(o.max_purchase)}."
    if not o.terms_complete:
        if o.max_cap:
            return f"The store says only \"up to {fmt_inr(o.max_cap)}\". The exact amount shows at checkout."
        return "The store does not state the amount or who qualifies."
    if not (o.flat_amount or o.rate_pct or o.emi_total):
        return "The store does not state the amount."
    return None


def _conditions(o: UniversalOffer) -> list[str]:
    ei = o.eligible_instruments
    out = [
        f"Order of {fmt_inr(o.min_purchase)} or more" if o.min_purchase else None,
        f"Not valid on {', '.join(ei.excluded_variants)}" if ei.excluded_variants else None,
        "Only selected cards qualify" if ei.is_ambiguous_select or re.search(r"\bselect(?:ed)?\b[^.]{0,40}\bcards?\b", o.raw_terms_text, re.I) else None,
        "Pay in full, not on EMI" if o.non_emi_only else None,
        o.usage_limit[:1].upper() + o.usage_limit[1:] if o.usage_limit else None,
        "Cannot be combined with another offer" if o.cannot_combine else None,
        o.scope_note,
        f"Valid till {o.valid_to:%d %b %Y}" if o.valid_to else None,
    ]
    return [c for c in out if c]


def _from_offer(o: UniversalOffer, price: Decimal, *, kind: Kind, label: str, usable: bool, needs: str | None, store: str) -> WayToPay:
    amount = _amount(o, price)
    later = amount if o.benefit_type == "CASHBACK" else ZERO
    # "₹4,000 cashback + ₹12,000 instant discount": only the first part comes later
    if parts := re.search(r"₹\s?([\d,]+) cashback \+ ₹\s?([\d,]+) instant discount", o.raw_terms_text or "", re.I):
        back, instant = (Decimal(p.replace(",", "")) for p in parts.groups())
        if back + instant == amount:
            later = back
    now = price - (amount - later)
    pay = {"upi": f"At payment, choose UPI ({label})." if label != "UPI" else "At payment, choose UPI.",
           "coupon": "Apply the coupon before you pay."}.get(kind, f"At payment, choose {label}.")
    steps = [f"Open {store} and check the item and seller.", pay,
             f"Pay {fmt_inr(now)}." if later == amount else f"Check that the total drops to {fmt_inr(now)}, then pay."]
    if later:
        steps.append(f"{fmt_inr(later)} comes back {(o.payout_timing or 'later')[:1].lower()}{(o.payout_timing or 'later')[1:]}.")
    return WayToPay(
        kind=kind, label=label, card_types=o.eligible_instruments.card_types if kind == "card" else [], usable=usable, needs=needs, pay_now=_int(now), back_later=_int(later),
        final=_int(price - amount), saving=_int(amount), back_form=o.payout_form if later else None,
        back_when=o.payout_timing if later else None, steps=steps, conditions=_conditions(o),
        offer_text=(o.raw_terms_text or o.title)[:400], terms_url=o.terms_url or o.source_url,
        checked_at=o.scraped_at.isoformat())


def _kind(o: UniversalOffer) -> Kind:
    if o.group == "COUPON":
        return "coupon"
    if o.payment_mode in ("upi", "wallet", "net_banking"):
        return o.payment_mode
    return "upi" if o.group == "UPI_WALLET" else "card"


def _gift_card_ways(rates: list[GiftCardRate], price: Decimal, store: str, today: date) -> tuple[list[WayToPay], list[NotCounted]]:
    ways, skipped = [], []
    for g in rates:
        if g.valid_to and g.valid_to < today:
            continue
        cards = _best_cards(price, g)
        value = sum(cards)
        saving = _int(sum((Decimal(c) * g.rates.get(c, g.percent_off) / 100 for c in cards), ZERO) - g.fee)
        if saving <= 0:
            skipped.append(NotCounted(title=f"{store} gift card from {g.site}", terms_url=g.url,
                                      reason="It does not save anything at this price once limits and fees are counted."))
            continue
        one = len(cards) == 1
        buy = f"a {fmt_inr(cards[0])} {store} gift card" if one else \
            " + ".join(f"{n} × {fmt_inr(c)}" for c, n in sorted(Counter(cards).items(), reverse=True)) + f" {store} gift cards"
        cost, rest = _int(Decimal(value)) - saving, _int(price - Decimal(value))
        conditions = [
            f"{store} accepts it only in its stores, not online" if g.in_store else None,
            f"{store} takes at most {g.max_cards} gift card{'s' if g.max_cards > 1 else ''} in one order" if g.max_cards
            else None if g.can_combine else "Counted as one card: we could not confirm that several work in one order",
            f"One card can hold up to {fmt_inr(g.max_card or max(g.denominations or g.rates))}" if g.max_card or g.denominations or g.rates else None,
            f"You can add up to {fmt_inr(g.max_value)} of gift cards a month" if g.max_value else None,
            f"This rate is for paying {g.site} by {g.pay_by}" if g.pay_by else None,
            "Check that the store accepts its gift card for this item before you buy it",
            "Gift cards usually cannot be refunded or returned",
            "The store's card offers usually do not apply to the part paid by gift card",
            f"Valid till {g.valid_to:%d %b %Y}" if g.valid_to else None,
        ]
        steps = [f"On {g.site}, buy {buy}. You pay {fmt_inr(cost)}.",
                 "Take it to a store, not the website." if g.in_store else f"Add {'it' if one else 'them'} to your {store} account, or enter {'it' if one else 'them'} at payment.",
                 f"Pay with {'it' if one else 'them'}, and pay the remaining {fmt_inr(rest)} any other way." if rest else f"Pay for the item with {'it' if one else 'them'}."]
        ways.append(WayToPay(kind="gift_card", label=f"{store} gift card from {g.site}", usable=not g.in_store, needs="Works in store only" if g.in_store else None, pay_now=cost + rest, final=cost + rest,
                             saving=saving, steps=steps, conditions=[c for c in conditions if c],
                             offer_text=g.terms or f"{g.percent_off.normalize():f}% off on {g.site}", terms_url=g.url,
                             checked_at=g.checked_at.isoformat() if g.checked_at else "", site=g.site, percent_off=round(float(Decimal(saving + _int(g.fee)) * 100 / value), 2), in_store=g.in_store))
    return ways, skipped


def _card_words(name: str) -> frozenset[str]:
    """"Flipkart Axis" and "Axis Flipkart credit card" are one card."""
    return frozenset(re.findall(r"[a-z0-9]+", name.lower())) - {"bank", "credit", "card", "cards"}


def _best_cards(price: Decimal, g: GiftCardRate) -> list[int]:
    """The gift cards that save the most on this price without going over it, within every limit we know.
    One card when nobody says that several work together."""
    room = int(min(price, g.max_value or price))
    limit = g.max_cards or (g.max_purchase if g.can_combine else 1)
    if g.max_card:  # any amount per card
        count = -(-room // g.max_card)
        if limit and count > limit:
            return [g.max_card] * limit
        last = room - (count - 1) * g.max_card
        if last >= (g.min_card or 1):
            return [g.max_card] * (count - 1) + [last]
        return [g.max_card] * (count - 1)
    values = sorted({v for v in g.denominations or g.rates if 0 < v <= room})
    if not values:
        return [] if g.denominations or g.rates else [room]
    while len(values) > 1 and room // gcd(*values) > 4000:  # shortcut: drops the smallest cards to stay fast, worth a few rupees at most
        values.pop(0)
    unit = gcd(*values)
    size = room // unit
    # best[t] = (saved, fewest cards, the cards) for a total of exactly t units
    best: list[tuple[Decimal, int, tuple[int, ...]] | None] = [(ZERO, 0, ())] + [None] * size
    top = best[0]
    for t in range(1, size + 1) if limit is None else ():
        found = [(b[0] + v * g.rates.get(v, g.percent_off), b[1] - 1, (*b[2], v)) for v in values if v // unit <= t and (b := best[t - v // unit])]
        best[t] = max(found, default=None)
        top = max(top, best[t] or top)
    for _ in range(limit or 0):
        nxt: list = [None] * (size + 1)
        for t, b in enumerate(best):
            for v in values if b else ():
                if (to := t + v // unit) <= size:
                    way = (b[0] + v * g.rates.get(v, g.percent_off), b[1] - 1, (*b[2], v))
                    if nxt[to] is None or way > nxt[to]:
                        nxt[to] = way
        reached = max((b for b in nxt if b), default=None)
        if reached is None:
            break
        top, best = max(top, reached), nxt
    return sorted(top[2], reverse=True)


def _emi(o: UniversalOffer, price: Decimal) -> EmiPlan:
    who = format_who_gets_it(o.eligible_instruments)
    months = min(o.allowed_tenures) if o.allowed_tenures else o.min_tenure_months
    if o.emi_total:
        return EmiPlan(label=re.sub(r" EMI, \d+ months$", "", o.title), months=months, monthly=_int(o.emi_monthly or ZERO) or None,
                       total=_int(o.emi_total), extra_cost=_int(o.emi_total) - _int(price), terms_url=o.terms_url or o.source_url)
    return EmiPlan(label=who, months=months, discount=_int(_amount(o, price)),
                   conditions=[*_conditions(o), "Bank interest is not included"], terms_url=o.terms_url or o.source_url)


def build_ways_to_pay(
    *,
    store_name: str,
    price: Decimal,
    offers: list[UniversalOffer],
    owned_cards: list[dict[str, Any]],
    other_cards: list[dict[str, Any]] | None = None,
    own_reward: Callable[[dict[str, Any], Decimal], CardReward] | None = None,
    card_pages: dict[str, str] | None = None,
    gift_cards: list[GiftCardRate] | None = None,
    product: dict[str, Any] | None = None,
    offers_read: bool = True,
    is_prime_member: bool = False,
    fee: int = 0,
    fee_label: str = "",
    today: date,
) -> WaysToPay:
    """`owned_cards`: cards the shopper saved. `other_cards`: every other card we know, shown as "with this card".
    `own_reward`: what a card returns by itself on an amount paid.
    `card_pages`: card name -> the bank's own page with its reward terms."""
    product = {"brand": None, "category": None, "sku": None, "title": None, **(product or {})}
    plain = WayToPay(kind="plain", label="Any payment method", usable=True, pay_now=_int(price), final=_int(price), saving=0,
                     steps=[f"Open {store_name} and check the item and seller.", f"Pay {fmt_inr(price)}."])
    ways: list[WayToPay] = []
    emi: list[EmiPlan] = []
    skipped: list[NotCounted] = []
    usable_offers: list[UniversalOffer] = []

    for o in offers:
        if o.is_cross_sell or o.benefit_type in ("REWARD_POINTS", "COINS", "EXCHANGE_BONUS"):
            continue  # a coupon for another purchase, or points: neither changes what this item costs
        if o.fallback_rate_pct and not is_prime_member:  # members get more; promise only what everyone gets
            o = o.model_copy(update={"rate_pct": o.fallback_rate_pct})
        why = _why_not(o, price, today, product)
        if why is None and o.group == "GIFT_CARD":
            why = "Buying a gift card is a separate purchase. Check its rate on the store before counting on it."
        if o.benefit_type == "NO_COST_EMI" and not o.emi_total:
            why = "The store does not state the monthly amount or which banks."
        if o.max_purchase and not (o.min_purchase or 0) <= price <= o.max_purchase or o.min_purchase and o.min_purchase > price * Decimal("1.5"):
            continue  # another rung of the same price ladder; this order cannot reach it
        if why:
            up_to = _int(o.max_cap) if o.max_cap and not o.terms_complete and not o.rate_pct else None
            open_question = up_to and why.startswith("The store says only") and not o.emi_only and "EMI" not in o.title
            skipped.append(NotCounted(title=o.title, reason=why, terms_url=o.terms_url or o.source_url, up_to=up_to,
                                      if_full=_int(price) - up_to if open_question and up_to < price else None))
        elif o.emi_only:
            emi.append(_emi(o, price))
        else:
            usable_offers.append(o)

    for o in usable_offers:
        kind = _kind(o)
        if kind != "card":
            label = {"upi": "UPI", "coupon": "Store coupon", "net_banking": "Net banking", "wallet": "Wallet"}[kind]
            if named := re.search(r"\b(?:Paytm|PhonePe|Google Pay|GPay|Amazon Pay|CRED|BHIM|MobiKwik|Freecharge|Navi|super\.money|Flipkart UPI)\b", o.title, re.I):
                label = f"{named.group(0)}{' UPI' if kind == 'upi' and 'upi' not in named.group(0).lower() else ''}"
            ways.append(_from_offer(o, price, kind=kind, label=label, usable=True, needs=None, store=store_name))
            continue
    covered: set[str] = set()  # offers already shown on a card of their own, or on the one card they are for
    for card, owned in [*((c, True) for c in owned_cards), *((c, False) for c in other_cards or [])]:
        name = str(card.get("card_name", ""))
        needs = None if owned else name
        mine = [o for o in usable_offers if _kind(o) == "card" and is_card_eligible_for_offer(
            o, card_name=name, bank_name=str(card.get("bank_name", "")), card_network=str(card.get("card_network", "visa")),
            card_type=card.get("card_type", "credit_card")).eligible]
        covered |= {o.offer_id for o in mine if owned or o.eligible_instruments.scope == "SPECIFIC_CARD_VARIANTS"}
        full = own_reward(card, price) if own_reward else CardReward()
        candidates: list[WayToPay] = []
        for o in mine:
            way = _from_offer(o, price, kind="card", label=name, usable=owned, needs=needs, store=store_name)
            # A store's offer for one named card is that card's own cashback at this store, so the two are not added.
            if own_reward and o.eligible_instruments.scope != "SPECIFIC_CARD_VARIANTS":
                own = own_reward(card, Decimal(way.pay_now))  # on what is really charged, so a limit counts once
                way = way.model_copy(update={"points_note": own.note or None, "points": own.points, "points_value": own.points_value})
                if (extra := _int(own.money)) > 0:
                    way = way.model_copy(update={
                        "back_later": way.back_later + extra, "final": way.final - extra, "saving": way.saving + extra,
                        "back_form": way.back_form or own.form, "steps": [*way.steps, f"{fmt_inr(extra)} comes back as {own.form}."],
                        "conditions": [*way.conditions, f"Includes {fmt_inr(extra)} the card returns on its own"]})
            candidates.append(way)
        if full.money > 0 and not any(o.eligible_instruments.scope == "SPECIFIC_CARD_VARIANTS" for o in mine):
            back = _int(full.money)
            candidates.append(plain.model_copy(update={
                "kind": "card", "label": name, "usable": owned, "needs": needs, "back_later": back, "final": plain.final - back, "saving": back,
                "back_form": full.form, "points_note": full.note or None,
                "steps": [plain.steps[0], f"Pay {fmt_inr(price)} with {name}.", f"{fmt_inr(back)} comes back as {full.form}."],
                "conditions": ["From the card's own reward rules. Money you already earned this month counts towards its limit"]}))
        if not candidates and full.points:
            candidates.append(plain.model_copy(update={
                "kind": "card", "label": name, "usable": owned, "needs": needs, "points_note": full.note, "points": full.points,
                "points_value": full.points_value, "steps": [plain.steps[0], f"Pay {fmt_inr(price)} with {name}."]}))
        if candidates:
            ways.append(min(candidates, key=lambda w: (w.final, w.pay_now)).model_copy(update={"card_types": [card.get("card_type", "credit_card")]}))

    for o in usable_offers:
        if _kind(o) == "card" and o.offer_id not in covered:
            who = format_who_gets_it(o.eligible_instruments).split(" (except")[0]
            ways.append(_from_offer(o, price, kind="card", label=who, usable=False, needs=who, store=store_name))

    gifts, gift_skipped = _gift_card_ways(gift_cards or [], price, store_name, today)
    ways += gifts
    skipped += gift_skipped

    if fee:  # last, so percentages and minimum orders above use the item price alone
        def with_fee(w: WayToPay) -> WayToPay:
            return w.model_copy(update={"pay_now": w.pay_now + fee, "final": w.final + fee, "fee": fee, "fee_label": fee_label,
                                        "steps": [*w.steps, f"{store_name} adds {fmt_inr(Decimal(fee))} ({fee_label})."]})
        ways, plain = [with_fee(w) for w in ways], with_fee(plain)
        gifts = [with_fee(g) for g in gifts]
        skipped = [n.model_copy(update={"if_full": n.if_full + fee}) if n.if_full else n for n in skipped]

    pages = {_card_words(name): url for name, url in (card_pages or {}).items()}
    ways = [w.model_copy(update={"card_url": pages.get(_card_words(w.label), "")}) if w.kind == "card" else w for w in ways]
    order = lambda w: (w.final, w.pay_now, not w.usable, -w.points_value)  # noqa: E731
    ways = sorted([*_distinct(ways), plain], key=order)
    best = min((w for w in ways if w.usable), key=lambda w: (w.final, w.pay_now, -w.points_value))
    better = next((w for w in ways if not w.usable and not w.in_store and w.final < best.final), None)
    if any(w.kind == "upi" for w in ways):
        upi_note = None
    elif not offers_read:
        upi_note = f"We could not read {store_name}'s UPI offers."
    elif any(re.search(r"\bUPI\b", n.title) for n in skipped):
        upi_note = f"{store_name} mentions a UPI offer without saying how much you get."
    else:
        upi_note = f"{store_name} shows no UPI offer for this item."
    return WaysToPay(
        price=_int(price), best=best, better_with=better, ways=ways,
        emi=sorted(emi, key=lambda e: (e.total or _int(price) - e.discount, e.months or 0)),
        not_counted=_distinct_notes(skipped, {abs(w.saving) for w in ways if w.saving}),
        upi_note=upi_note,
        gift_card_note=_gift_note(gifts, ways, best))


def _gift_note(gifts: list[WayToPay], ways: list[WayToPay], best: WayToPay) -> str | None:
    if not gifts:
        return None
    gift = min(gifts, key=lambda w: (w.in_store, w.final))
    if gift.in_store:
        return f"{gift.site} sells a gift card that works only in the store's own shops, so it cannot lower the online price."
    other = min((w for w in ways if w.usable and w.kind != "gift_card"), key=lambda w: w.final)
    if gift.final < other.final:
        return f"The gift card beats your next best way to pay by {fmt_inr(other.final - gift.final)}."
    if gift.final == other.final:
        return "The gift card costs the same as paying directly, so it is not worth the extra steps."
    return f"Skip the gift card: {other.label} works out {fmt_inr(gift.final - other.final)} cheaper."


def _distinct(ways: list[WayToPay]) -> list[WayToPay]:
    best: dict[tuple[str, str], WayToPay] = {}
    for w in ways:
        key = (w.kind, w.label.lower())
        if key not in best or w.final < best[key].final or (w.final == best[key].final and w.usable > best[key].usable):
            best[key] = w
    return list(best.values())


def _distinct_notes(notes: list[NotCounted], counted: set[int]) -> list[NotCounted]:
    """A page often prints one offer several times, in longer and shorter forms. Keep the shortest that names a card."""
    seen: dict[Any, NotCounted] = {}
    for n in sorted(notes, key=lambda n: (not re.search(r"bank|card|upi", n.title, re.I), len(n.title))):
        if n.up_to and any(abs(n.up_to - c) <= 1 for c in counted):
            continue  # the same offer is already counted from a clearer line
        seen.setdefault(n.up_to or (re.sub(r"\W+", " ", n.title.lower()).strip()[:60], n.reason), n)
    return sorted(seen.values(), key=lambda n: n.if_full or 10**9)
