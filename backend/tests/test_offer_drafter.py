"""The model drafts offer rules from a terms page. Every draft is checked against the page and stored as a draft.

The bank, rates and dates are made-up fixtures, not a real offer."""
import json

import pytest

from app.config import settings
from app.fetch.stores import InMemoryUsageStore
from app.pricing import offer_drafter as od
from app.pricing.savings import Instrument, OfferRule, Wallet, best_savings

PAGE = """Bank A Credit Card Offer on Shop.
Get 10% instant discount up to Rs 1,500 on a minimum transaction of Rs 20,000 with Bank A Credit Cards.
Offer valid from 1 January 2026 to 31 December 2026.
Not valid on EMI transactions."""

GOOD = {
    "leg": "checkout", "kind": "instant_percent", "value": "10", "cap": "1500", "min_spend": "20000",
    "bank": "Bank A", "instrument_type": "credit_card", "stores": ["shop"],
    "clause": "Get 10% instant discount up to Rs 1,500 on a minimum transaction of Rs 20,000 with Bank A Credit Cards.",
    "valid_from": "2026-01-01", "valid_to": "2026-12-31",
    "expiry_quote": "Offer valid from 1 January 2026 to 31 December 2026.",
}


def model_says(*offers, usage=1234):
    calls = []

    async def call(prompt: str):
        calls.append(prompt)
        return json.dumps({"offers": list(offers)}), usage
    return call, calls


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(settings, "offer_drafting_enabled", True)
    od._CACHE.clear()


@pytest.mark.asyncio
async def test_good_offer_becomes_a_draft_that_counts_nothing():
    call, _ = model_says(GOOD)
    usage = InMemoryUsageStore()
    drafts, refused = await od.draft_rules(PAGE, "https://bank.example/t", call=call, usage=usage)
    assert refused == [] and len(drafts) == 1
    r = drafts[0]
    assert r.status == "draft" and r.source_url == "https://bank.example/t" and r.cap == 1500
    assert await usage.today(od.PROVIDER) == (1, 1234)
    # a draft never changes the price
    wallet = Wallet(instruments=[Instrument(bank="Bank A", type="credit_card")])
    res = best_savings(50000, "shop", drafts, wallet, today=r.valid_from)
    assert res.pay_now == 50000 and [p.rule_id for p in res.pending] == [r.id]


@pytest.mark.parametrize("change,why", [
    ({"clause": "Get 15% instant discount on everything."}, "not in the saved page"),
    ({"value": "12"}, "not written in the clause"),
    ({"cap": None}, "must be the cap"),  # leaving the cap out would overstate
    ({"expiry_quote": "Valid till 31 March 2027."}, "expiry"),
    ({"valid_to": "2027-03-31"}, "expiry"),
    ({"valid_to": None}, "valid_to"),
])
@pytest.mark.asyncio
async def test_unbacked_drafts_are_refused_with_a_reason(change, why):
    call, _ = model_says({**GOOD, **change})
    drafts, refused = await od.draft_rules(PAGE, "https://bank.example/t", call=call, usage=InMemoryUsageStore())
    assert drafts == [] and why in refused[0]["reason"]


@pytest.mark.asyncio
async def test_same_page_is_not_sent_twice():
    call, calls = model_says(GOOD)
    usage = InMemoryUsageStore()
    a = await od.draft_rules(PAGE, "https://bank.example/t", call=call, usage=usage)
    b = await od.draft_rules(PAGE, "https://bank.example/t", call=call, usage=usage)
    assert len(calls) == 1 and a == b


@pytest.mark.asyncio
async def test_off_by_default_and_capped(monkeypatch):
    call, calls = model_says(GOOD)
    monkeypatch.setattr(settings, "offer_drafting_enabled", False)
    with pytest.raises(od.DraftingUnavailable):
        await od.draft_rules(PAGE, "u", call=call, usage=InMemoryUsageStore())
    monkeypatch.setattr(settings, "offer_drafting_enabled", True)
    monkeypatch.setattr(settings, "offer_drafts_daily_cap", 1)
    usage = InMemoryUsageStore()
    await usage.add(od.PROVIDER, 10)
    with pytest.raises(od.DraftingUnavailable):
        await od.draft_rules(PAGE, "u", call=call, usage=usage)
    assert calls == []


@pytest.mark.asyncio
async def test_page_text_is_in_the_prompt_and_model_output_garbage_is_refused():
    calls_bad = []

    async def bad(prompt):
        calls_bad.append(prompt)
        return "not json", 5
    drafts, refused = await od.draft_rules(PAGE, "u", call=bad, usage=InMemoryUsageStore())
    assert drafts == [] and "could not be read" in refused[0]["reason"]
    assert "minimum transaction of Rs 20,000" in calls_bad[0]


def test_ids_are_stable_and_safe():
    a = od.rule_id("https://bank.example/t", "Bank A", GOOD["clause"])
    assert a == od.rule_id("https://bank.example/t", "Bank A", GOOD["clause"])
    OfferRule(**{**GOOD, "id": a, "source_url": "u"})


@pytest.mark.asyncio
async def test_failed_model_call_is_reported_not_retried():
    calls = []

    async def boom(prompt):
        calls.append(1)
        raise TimeoutError("slow")
    with pytest.raises(od.DraftingUnavailable, match="TimeoutError"):
        await od.draft_rules(PAGE, "u", call=boom, usage=InMemoryUsageStore())
    assert calls == [1]


@pytest.mark.asyncio
async def test_single_value_for_a_list_field_is_accepted():
    call, _ = model_says({**GOOD, "stores": "shop", "excluded_categories": "Gold"})
    drafts, refused = await od.draft_rules(PAGE, "https://bank.example/t", call=call, usage=InMemoryUsageStore())
    assert refused == [] and drafts[0].stores == ["shop"] and drafts[0].excluded_categories == ["Gold"]
