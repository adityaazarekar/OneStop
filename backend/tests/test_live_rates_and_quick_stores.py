"""Gift card rates and the stores read through their public pages. Samples keep the real pages' shape, cut to size."""
import json
from decimal import Decimal

import pytest

from app.discovery import gift_cards as gc
from app.discovery import quick_stores as qs


def gyftr(rules: str, amounts: str, kind: str = "ON") -> str:
    state = {"brandInfo": {"brandDetailStore": {"important_instruction": rules, "redemption_type": kind}},
             "globalInfo": {"selectPgStore": {"pg_name": "UPI"}}}
    data = json.dumps({"props": {"pageProps": {"reduxState": state}}})
    return f'<body><div>{amounts}</div><script id="__NEXT_DATA__" type="application/json">{data}</script></body>'


def test_gyftr_rate_with_the_stores_own_limits():
    page = gyftr("<li>Maximum of 5 vouchers can be used in one transaction.</li>",
                 "<p>₹ 500 DISCOUNT ( 2 %)</p><p>₹ 1000 DISCOUNT ( 3 %)</p>")
    r = gc.read_gyftr(page, "https://www.gyftr.com/croma", "Croma")
    assert (r.percent_off, r.rates, r.max_cards, r.can_combine, r.in_store) == (Decimal(2), {500: 2, 1000: 3}, 5, True, False)
    assert gc.read_gyftr(gyftr("", "<p>Sold out</p>"), "https://www.gyftr.com/croma", "Croma") is None


def test_gyftr_store_only_and_monthly_limit():
    r = gc.read_gyftr(gyftr("You can load up to ₹50,000 in gift cards to your account per month", "₹ 100 DISCOUNT ( 1.75 %)", "OFF"),
                      "https://www.gyftr.com/x", "Amazon")
    assert r.in_store and r.max_value == 50000


def test_store_names_match_however_a_site_spells_them():
    assert gc.store_key("Amazon India") == gc.store_key("amazon-shopping-gift-card") == "amazon"
    assert gc.store_key("Tata CLiQ") == gc.store_key("tatacliq-e-gift-card")
    assert gc.store_key("Croma") != gc.store_key("Chroma Studio")


@pytest.mark.asyncio
async def test_no_rate_when_no_site_answers():
    assert await gc.live_gift_cards("Croma") == []


def test_an_extra_word_in_a_shelf_name_is_another_product():
    assert qs.added_words("Tata Tea Gold Care Tea 500 g", "Tata Tea Gold 500 g") == ["care"]
    assert qs.added_words("Tata Tea Gold - Pack of 2 2 x 500 g", "Tata Tea Gold 500 g") == []


def test_myntra_ignores_the_filler_it_shows_when_nothing_matched():
    p = {"productName": "Nike Downshifter 14 Men's Shoe", "price": 3916, "mrp": 4895, "primaryColour": "Black", "brand": "Nike",
         "productId": 1, "landingPageUrl": "sports-shoes/nike/x/1/buy", "inventoryInfo": [{"available": True}]}
    page = lambda extra: f"<script>window.__myx = {json.dumps({'searchData': {'results': {'products': [p], **extra}}})}</script>"  # noqa: E731
    got = qs.read_myntra_listing(page({}))[0]["_payload"]
    assert (got.listed_price, got.mrp, got.variant_specs["color"]) == (3916, 4895, "Black")
    assert qs.read_myntra_listing(page({"templateMessage": "No results found for nike"})) == []


def test_offers_saved_from_one_store_are_not_shown_at_another():
    from app.api.v1.routes import _remember_page
    from app.schemas.extraction import ClientPayload

    def page(retailer, offers):
        return ClientPayload(retailer=retailer, url=f"https://{retailer}.example/p", title="Phone", listed_price=100, raw_bank_offers=offers)

    saved = _remember_page({}, page("flipkart", ["4,000 off Flipkart Axis"]))
    assert _remember_page(saved, page("flipkart", []))["raw_bank_offers"] == ["4,000 off Flipkart Axis"]
    moved = _remember_page(saved, page("amazon_in", []))
    assert moved["raw_bank_offers"] == [] and moved["page_offers_store"] == "amazon_in"


def test_page_picture_skips_the_store_logo():
    from app.services.universal_scraper import page_image

    assert page_image('<meta content="https://s.in/logo.png" property="og:image"><meta property="og:image" content="https://s.in/p.jpg?a=1&amp;b=2">') == "https://s.in/p.jpg?a=1&b=2"
    assert page_image("<p>no picture</p>") is None


def meribachat(extra="", text="Multiple Cards Use multiple cards together", disabled="false"):
    data = f'{{\\"discountUPI\\":2,\\"online\\":true,\\"disabled\\":{disabled},\\"dynamicDenomination\\":true{extra}}}'
    return f"<body><p>{text}</p><script>{data}</script></body>"


def test_meribachat_needs_its_own_limits():
    url, limits = "https://meribachat.in/brand/croma", ',\\"minDenomination\\":500,\\"maxDenomination\\":20640'
    r = gc.read_meribachat(meribachat(limits), url, "Croma")
    assert (r.percent_off, r.min_card, r.max_card, r.can_combine, r.max_cards) == (2, 500, 20640, True, None)
    assert gc.read_meribachat(meribachat(limits, "Single Card One card per transaction"), url, "Croma").max_cards == 1
    assert gc.read_meribachat(meribachat(limits, disabled="true"), url, "Croma") is None
    assert gc.read_meribachat(meribachat(), url, "Croma") is None  # no limits: no promise


CROMA = {"status": "ACTIVE", "amountRestrictions": {"minAmount": 500, "maxAmount": 25000}, "isCashback": 0, "availableOnline": 1,
         "maxVouchersPerUserTransaction": 5, "termsAndConditions": ["Upto 5 virtual cards can be clubbed in a single order"],
         "denominationDisMap": {"5000": 1.96, "10000": 1.86, "25000": 1.26, "50000": 3}}


def test_buyhatke_card_and_its_limits():
    page = ('<a href="/gift-cards/croma-gift-card"><h3>Croma Gift Card</h3><p>Off</p></a><a href="/gift-cards/zepto"><h3>Zepto Gift Card</h3></a>'
            '<script>[{pos:"71",name:"Croma",isCashback:0,isActive:true},{pos:"9",name:"Zepto",isCashback:1,isActive:true}]</script>')
    assert gc.find_buyhatke(page, "Croma") == ("71", "https://buyhatke.com/gift-cards/croma-gift-card")
    assert gc.find_buyhatke(page, "Zepto") is None  # cashback later is not a cheaper card
    body = lambda **k: json.dumps({"data": {"voucherChoices": [{**CROMA, **k}]}})  # noqa: E731
    r = gc.read_buyhatke(body(), "https://buyhatke.com/x", "Croma")
    assert set(r.rates) == {5000, 10000, 25000} and (r.max_cards, r.can_combine) == (5, True)  # 50,000 is above the limit
    assert gc.read_buyhatke(body(termsAndConditions=[]), "https://buyhatke.com/x", "Croma").can_combine is None
    assert gc.read_buyhatke(body(status="INACTIVE"), "https://buyhatke.com/x", "Croma") is None


@pytest.mark.asyncio
async def test_a_site_that_refuses_once_is_left_alone(monkeypatch):
    from app.fetch.guards import server_fetch_refusal
    from app.fetch.robots import SitePausedError, ensure_allowed
    from app.services import rate_guard

    await ensure_allowed("https://shop.example.com/a")
    await rate_guard.note_refusal("https://shop.example.com/a", 403)
    with pytest.raises(SitePausedError):
        await ensure_allowed("https://shop.example.com/b")
    monkeypatch.setattr(rate_guard, "MAX_VISITS_PER_HOUR", 2)
    assert [await rate_guard.may_visit("https://busy.example.com") for _ in range(3)] == [True, True, False]
    assert all(server_fetch_refusal(f"https://{h}/x") for h in ("blinkit.com", "www.zepto.com", "www.swiggy.com", "www.bigbasket.com"))
    assert not server_fetch_refusal("https://notblinkit.com.example.org/x")
