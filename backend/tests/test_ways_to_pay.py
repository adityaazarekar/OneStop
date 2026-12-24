"""One engine decides every way to pay. Texts are ones stores really show."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal

from app.discovery.offer_readers import check_against_terms, read_added_fee, read_date, read_flipkart_offers, read_reliance_offers
from app.pricing.rewards_registry import REWARD_PROGRAMS, calculate_intrinsic_reward, find_program_for_card
from app.pricing.terms_extractor import extract_universal_offer_from_clause
from app.pricing.universal_calculator import evaluate_store_offers, rank_stores_by_effective_price
from app.pricing.ways_to_pay import GiftCardRate

NOW = datetime(2026, 12, 23, 9, tzinfo=timezone.utc)
PRICE = Decimal(67997)


def offers(*texts, store="amazon_in"):
    return [extract_universal_offer_from_clause(t, store=store, source_url="https://www.amazon.in/dp/X", scraped_at=NOW) for t in texts]


def pay(*texts, price=PRICE, store="amazon_in", cards=(), read=None, every_card=False, **kw):
    """Only the saved cards, so a test sees the store's offers alone. `every_card` adds all the cards we know."""
    if not every_card:
        known = [p for p in map(find_program_for_card, cards) if p]
        kw["catalog_cards"] = [{"card_name": p.card_name, "bank_name": p.bank_name, "card_network": p.card_network} for p in known] or [{"card_name": "Unknown", "bank_name": ""}]
    return evaluate_store_offers(store=store, sticker_price=price, merchant_offers=read if read is not None else offers(*texts, store=store),
                                 owned_card_names=list(cards), now=NOW, **kw).ways_to_pay


def test_percentage_stops_at_its_cap_and_an_unsaved_card_is_only_a_hint():
    w = pay("10% Instant Discount up to INR 1000 on SBI Credit Card. Minimum purchase ₹5,000")
    assert w.best.kind == "plain" and w.best.final == 67997
    assert (w.better_with.final, w.better_with.usable) == (66997, False)
    assert "SBI Bank credit cards" in w.better_with.needs


def test_an_excluded_card_never_gets_the_offer():
    text = "Flat INR 3000 Instant Discount on ICICI Bank (Excluding Amazon Pay ICICI Bank Credit Card) Credit Card Txn. Minimum purchase ₹59,499"
    w = pay(text, cards=["ICICI Amazon Pay"])
    assert w.best.pay_now == 67997
    assert pay(text, cards=["ICICI Sapphiro"]).best.pay_now == 64997


def test_emi_only_offers_are_shown_apart_and_never_win():
    w = pay("Flat INR 3000 Instant Discount on HDFC Bank Credit Card 6 months and above EMI Txn. Minimum purchase ₹59,499", cards=["HDFC Infinia"])
    assert w.best.final == 67997
    assert w.emi[0].discount == 3000 and "Bank interest is not included" in w.emi[0].conditions


def test_an_up_to_teaser_is_named_but_never_counted():
    w = pay("Upto ₹6,500.00 discount on HDFC Bank Credit Cards", price=99999, cards=["HDFC Infinia"])
    assert w.best.final == 99999
    assert w.not_counted[0].up_to == 6500 and "exact amount shows at checkout" in w.not_counted[0].reason


def test_points_never_lower_the_price_or_pick_the_store():
    w = pay(cards=["HDFC Infinia"])
    assert w.best.final == 67997 and "Not counted" in w.best.points_note
    points = evaluate_store_offers(store="croma", sticker_price=68100, owned_card_names=["HDFC Infinia"], now=NOW)
    cash = evaluate_store_offers(store="vijaysales", sticker_price=68000, owned_card_names=["HDFC Infinia"], now=NOW)
    assert rank_stores_by_effective_price([points, cash]).cheapest_effective_store == "vijaysales"


def test_amazon_pay_card_is_shown_once_at_the_rate_everyone_gets():
    w = pay("Upto ₹2,039.00 cashback as Amazon Pay Balance when you pay with Amazon Pay ICICI Bank Credit Cards", cards=["ICICI Amazon Pay"])
    mine = [x for x in w.ways if "Amazon Pay" in x.label and x.usable]
    assert len(mine) == 1 and mine[0].back_later == 2039 and mine[0].pay_now == 67997


def test_upi_offer_is_a_way_to_pay_and_its_absence_is_stated():
    w = pay("Flat ₹500 cashback on Paytm UPI transactions. Minimum purchase ₹10,000", store="croma")
    way = next(x for x in w.ways if x.kind == "upi")
    assert (way.pay_now, way.back_later, way.final, way.usable) == (67997, 500, 67497, True)
    assert w.upi_note is None
    assert "no UPI offer" in pay(store="croma").upi_note
    assert "could not read" in pay(store="croma", offer_status="OFFERS_BLOCKED").upi_note


def test_gift_card_counts_limits_and_is_compared_with_the_next_best_way():
    rate = GiftCardRate(store="croma", site="Example", percent_off=Decimal(4), max_value=Decimal(10000))
    w = pay(store="croma", gift_cards=[rate])
    assert w.best.kind == "gift_card" and w.best.saving == 400 and "beats" in w.gift_card_note
    assert "remaining ₹57,997" in w.best.steps[-1]
    card = pay("Flat ₹1,000 Instant Discount on HDFC Bank Credit Card", store="croma", cards=["HDFC Infinia"], gift_cards=[rate])
    assert card.best.kind == "card" and "₹600 cheaper" in card.gift_card_note
    other = pay(store="flipkart", gift_cards=[rate])
    assert all(x.kind != "gift_card" for x in other.ways)


def test_gift_card_denominations_limit_what_can_be_bought():
    rate = GiftCardRate(store="croma", site="Example", percent_off=Decimal(10), denominations=[500, 2000], can_combine=True)
    assert pay(store="croma", price=2700, gift_cards=[rate]).best.saving == 250
    assert pay(store="croma", price=2700, gift_cards=[rate.model_copy(update={"can_combine": None})]).best.saving == 200  # nobody says cards add up


def test_the_cards_that_save_the_most_within_every_limit():
    from app.pricing.ways_to_pay import _best_cards

    def cards(price, **k):
        return _best_cards(Decimal(price), GiftCardRate(store="croma", site="X", **{"percent_off": Decimal(2), **k}))

    rates = {5000: Decimal("1.96"), 10000: Decimal("1.86"), 25000: Decimal("1.26")}
    assert cards(139990, rates=rates, max_cards=5) == [25000] * 5          # 315 a card beats 186 when cards are few
    assert cards(25000, rates=rates, max_cards=5) == [5000] * 5            # 490 beats one card's 315
    assert cards(139990, min_card=500, max_card=20640, max_cards=5) == [20640] * 5
    assert cards(20700, min_card=500, max_card=20640, can_combine=True) == [20640]  # the last 60 is below the smallest card
    assert cards(139990, min_card=500, max_card=20640) == [20640]
    assert cards(300, denominations=[500]) == []


def test_an_offer_that_is_part_instant_part_later():
    from app.pricing.ways_to_pay import _from_offer
    from tests.test_universal_calculator import _make_offer

    text = "Flat ₹16,000 cashback on Flipkart Axis Bank Credit Card. ₹4,000 cashback + ₹12,000 instant discount"
    o = _make_offer(text).model_copy(update={"benefit_type": "CASHBACK", "flat_amount": Decimal(16000), "raw_terms_text": text})
    w = _from_offer(o, Decimal(119999), kind="card", label="Flipkart Axis", usable=True, needs=None, store="Flipkart")
    assert (w.pay_now, w.back_later, w.final) == (107999, 4000, 103999)


def test_bank_page_link_is_found_whichever_way_the_card_is_named():
    w = pay("Flat ₹1,000 Instant Discount on Flipkart Axis Bank Credit Card", store="flipkart", cards=["Axis Ace"])
    links = {x.label: x.card_url for x in w.ways if x.kind == "card"}
    assert "axis-bank-ace" in links["Axis Ace"]
    assert any("flipkart-axisbank" in u for u in links.values())


FLIPKART = {"value": {"bankCardType": "BANK_OFFER_PILL", "offerTitle": "Flipkart Axis", "discountedPriceText": "₹4,000 off",
    "offerSubTitleRC": {"value": {"contentList": [{"contentValue": "Credit Card • Cashback"}]}, "staticData": [
        {"contentValue": "Cashback offer"}, {"contentValue": "Valid till Feb 15, 2027, 11:59 PM and until stock lasts."}]},
    "actionCta": {"params": {"userSelectionContext": json.dumps({"offerContext": {"offerIds": ["a1"], "bankProviders": ["FLIPKARTAXISBANK"],
        "instruments": ["CREDIT_CARD"], "transactionType": "FULL_SWIPE"}})}}}}
FLIPKART_EMI = {"value": {"offerTitle": "HDFC Bank", "tenure": "(3 months)", "discountedPriceText": "₹48,073/m",
    "offerSubTitleRC": {"value": {"contentList": [{"contentValue": "Credit Card"}]}},
    "actionCta": {"params": {"userSelectionContext": json.dumps({"offerContext": {"instruments": ["EMI"], "tenure": 3, "transactionType": "EMI"}})}}}}


def test_flipkart_offer_box_is_read_as_published():
    state = {"w": {"nepTitle": "Apply offers", "offers": [{"value": {"bankOfferGrid": [FLIPKART, FLIPKART_EMI]}}]},
             "similar": {"text": "₹83,999 with Bank offer"}}
    read = read_flipkart_offers(f"<script>window.__INITIAL_STATE__ = {json.dumps(state)};</script>", source_url="https://www.flipkart.com/p", scraped_at=NOW)
    assert len(read) == 2
    w = pay(store="flipkart", price=139999, read=read)
    assert w.best.final == 139999
    assert (w.better_with.pay_now, w.better_with.back_later, w.better_with.final) == (139999, 4000, 135999)
    assert "Valid till 15 Feb 2027" in w.better_with.conditions
    assert (w.emi[0].months, w.emi[0].total, w.emi[0].extra_cost) == (3, 144219, 4220)
    owned = pay(store="flipkart", price=139999, read=read, cards=["Flipkart Axis"])
    assert owned.best.back_later == 4000  # the card's own 5% is this same cashback, not a second one


PNB = {"data": {"bank_offers": [{"offer_code": "DCPNB2", "offer_desc": "10% Instant Discount with Punjab National Bank Credit Card",
    "tnc_url": "https://www.reliancedigital.in/page/pnb", "offer_percentage": 10, "offer_capping": 7500, "min_car_amount": 100000,
    "payment_method": "CC", "tenure": [], "fixed_offer_amount": None, "discount_type": "Instant Discount"}],
    "emi_data": {"HDFC BANK": [{"tenure": 3, "emi_amount": 44074, "total_amount": 132222}]}}}
PNB_TERMS = ("Punjab National Bank: Up to 10% Instant Discount. The Offer will be made available from 22 October 2026 (00:00:01) to "
             "31 October 2026 (23:59:59). Offer valid only once per card per month. Offer cannot be clubbed with any other discount.")


def test_a_store_offer_past_its_own_terms_is_not_counted():
    read = read_reliance_offers(PNB, source_url="https://www.reliancedigital.in/product/x", scraped_at=NOW)
    live = pay(store="reliance_digital", price=129999, read=read)
    assert live.better_with.saving == 7500 and "Punjab National Bank credit cards" in live.better_with.label
    checked = [check_against_terms(o, PNB_TERMS if o.terms_url else "", NOW.date()) for o in read]
    w = pay(store="reliance_digital", price=129999, read=checked)
    assert w.better_with is None
    assert "ended on 31 Oct 2026" in w.not_counted[0].reason and w.not_counted[0].terms_url.endswith("/pnb")
    assert w.emi[0].extra_cost == 2223


def test_terms_dates():
    assert read_date("22nd October 2026") == date(2026, 10, 22)
    assert read_date("Feb 15, 2027") == date(2027, 2, 15)
    assert read_date("31-10-2026") == date(2026, 10, 31)
    assert read_date("soon") is None


def test_an_order_below_the_minimum_says_so():
    w = pay("10% Instant Discount up to INR 1000 on SBI Credit Card. Minimum purchase ₹5,000", price=4000)
    assert w.better_with is None and "₹5,000 or more" in w.not_counted[0].reason


def test_same_offer_worded_twice_appears_once():
    t = "Flat ₹2,000 Instant Discount on Flipkart Axis Bank Credit Card. Minimum purchase ₹30,000"
    assert sum(x.kind == "card" for x in pay(t, f"Bank Offer {t}", store="flipkart").ways) == 1


def test_only_the_rung_of_a_price_ladder_that_fits_is_shown():
    w = pay("₹ 500 Instant Discount on HDFC Bank EMI Transactions Made on ₹ 15,000 to ₹ 30,000.",
            "₹ 3,500 Instant Discount on HDFC Bank Credit / Debit Card EMI Transactions Made on ₹ 1,00,000 to ₹ 1,49,999.",
            "₹ 7,500 Instant Discount on HDFC Bank EMI Transactions Made on ₹ 1,50,000 to ₹ 2,49,999.", store="vijaysales", price=120000)
    assert [e.discount for e in w.emi] == [3500] and w.not_counted == []
    assert "credit & debit cards" in w.emi[0].label


def test_an_offer_a_saved_card_gets_is_not_repeated_as_a_card_to_get():
    w = pay("Flat ₹1,000 Instant Discount on HDFC Bank Credit Card", cards=["HDFC Infinia"], store="croma")
    assert [x.label for x in w.ways if x.kind == "card"] == ["HDFC Infinia"]


def test_every_card_is_shown_even_when_none_is_saved():
    w = pay(store="flipkart", price=124990, every_card=True)
    assert w.best.final == 124990 and w.best.kind == "plain"  # nothing is promised without the card
    shown = {x.label: x for x in w.ways if x.kind == "card"}
    assert set(shown) == {p.card_name for p in REWARD_PROGRAMS} and not any(x.usable for x in shown.values())
    assert shown["Axis Flipkart"].back_later == shown["Flipkart SBI"].back_later == 4000  # 5% is 6,249; the quarter allows 4,000
    assert shown["Kotak 811 #DreamDifferent"].back_later == 100                             # most for one payment
    pop = shown["YES POP-CLUB Credit Card"]
    assert (pop.points, pop.final, pop.saving) == ("12,490 POPcoins", 124990, 0) and pop.points_value > 0
    assert (w.better_with.final, w.better_with.usable) == (min(x.final for x in shown.values()), False)


def test_a_limit_counts_once_when_a_store_offer_comes_first():
    text = "Flat ₹3,000 Instant Discount on SBI Credit Card. Minimum purchase ₹30,000"
    w = pay(text, price=124990, cards=["SBI Cashback"], store="croma")
    assert (w.best.pay_now, w.best.back_later, w.best.final) == (121990, 2000, 119990)
    small = pay(text, price=33000, cards=["SBI Cashback"], store="croma")
    assert (small.best.pay_now, small.best.back_later) == (30000, 1500)  # 5% of what is charged, not of the price


def test_a_store_offer_for_a_bank_reaches_that_banks_cards_and_no_others():
    w = pay("Flat ₹1,500 Instant Discount on HSBC Credit Card. Minimum purchase ₹5,000", price=20000, store="croma", every_card=True)
    off = {x.label for x in w.ways if x.kind == "card" and x.pay_now == 18500}
    assert off == {"HSBC Live+", "HSBC Taj", "HSBC credit cards"}


def test_bonus_points_stop_at_the_monthly_limit():
    def units(card, store):
        return calculate_intrinsic_reward(find_program_for_card(card), Decimal(124990), store).units_earned
    assert units("Amex SmartEarn", "amazon_in") == 2499 + 250
    assert units("HDFC MoneyBack+", "flipkart") == 1248 + 2500
    assert units("HDFC MoneyBack+", "croma") == 1248


def test_a_upi_teaser_is_mentioned_not_denied():
    w = pay("Get up to 20% cashback on MobiKwik Wallet & MobiKwik UPI Payment.", store="vijaysales")
    assert "without saying how much" in w.upi_note


def test_a_teaser_printed_twice_is_listed_once_with_its_best_case():
    texts = ["Upto ₹6,500.00 discount on HDFC Bank Credit Cards",
             "Upto ₹6,500.00 discount on HDFC Bank Credit Cards Upto ₹6,500.00 discount on HDFC Bank Credit Cards"]
    notes = pay(*texts, price=99999).not_counted
    assert [(n.up_to, n.if_full) for n in notes] == [(6500, 93499)]


def test_a_fee_on_every_order_is_part_of_what_you_pay():
    page = "<div>₹69,999</div><div>+₹299 Protect Promise Fee</div><p>+₹49 Offer Handling Fee</p><script>+₹999 Platform Fee</script>"
    assert read_added_fee(page) == (299, "Protect Promise Fee")
    assert read_added_fee("<p>₹69,999. Delivery fee ₹40 on orders under ₹500</p>") == (0, "")
    w = pay("Flat INR 3000 Instant Discount on ICICI Bank Credit Card. Minimum purchase ₹5,000", cards=["ICICI Sapphiro"], fee=299, fee_label="Protect Promise Fee")
    assert (w.best.pay_now, w.best.saving, w.best.fee) == (67997 - 3000 + 299, 3000, 299)
    assert max(x.final for x in w.ways) == 67997 + 299
