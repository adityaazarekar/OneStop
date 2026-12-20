"""Tests for Workstream 2: full terms extraction, real-DOM store parsers, conflict resolution & LLM span guard."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from app.pricing.terms_extractor import (
    extract_terms_with_llm_fallback,
    extract_universal_offer_from_clause,
    parse_amazon_offers_html,
    parse_flipkart_offers_html,
    parse_jiomart_pdp_offers_and_seller,
    parse_vijaysales_bank_offers_html,
    parse_vijaysales_pdp_meta,
    resolve_offer_conflict,
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def test_parse_vijaysales_real_bank_offers_html():
    html = """
    <html><body><main>
      <p>Get Upto Rs 15,000 Instant Discount on ICICI Bank Credit Cards EMI</p>
      <h3>HDFC Bank Credit / Debit Card – EMI Transactions 6 Month's & Above Tenure</h3>
      <ul>
        <li>₹ 1,500 Instant Discount on HDFC Bank EMI Transactions Made on ₹ 50,000 to ₹ 79,999.</li>
        <li>₹ 3,500 Instant Discount on HDFC Bank EMI Transactions Made on ₹ 1,00,000 to ₹ 1,49,999.</li>
        <li>Get 5 % Instant Discount Upto Rs.2,500 on SBI Card EMI on 6 months & above tenure.</li>
        <li>Get 5% Instant Discount Upto Rs.10,000 on IDFC First Bank Credit Card EMI</li>
        <li>Get up to 7.5% instant discount (Max ₹20,000) on American Express Card EMI</li>
      </ul>
      <p>Stay in touch with us, get product updates, offers, discounts directly to your inbox</p>
    </main></body></html>
    """
    offers = parse_vijaysales_bank_offers_html(html, scraped_at=NOW)
    assert len(offers) == 6

    # ICICI teaser only -> terms_complete=False (goes to Couldn't verify)
    icici = next(o for o in offers if "ICICI" in o.title)
    assert icici.terms_complete is False
    assert icici.max_cap == Decimal("15000")

    # HDFC real slab for iPhone 17 Pro (₹1,26,990) -> ₹3,500 flat, min 100k, max 149,999, 6+ months
    hdfc_big = next(o for o in offers if "3,500" in o.title)
    assert hdfc_big.terms_complete is True
    assert hdfc_big.flat_amount == Decimal("3500")
    assert hdfc_big.min_purchase == Decimal("100000")
    assert hdfc_big.max_purchase == Decimal("149999")
    assert hdfc_big.min_tenure_months == 6
    assert hdfc_big.eligible_instruments.issuers == ["HDFC"]

    # SBI 5% up to ₹2,500
    sbi = next(o for o in offers if "SBI" in o.title)
    assert sbi.rate_pct == Decimal("5")
    assert sbi.max_cap == Decimal("2500")
    assert sbi.min_tenure_months == 6


def test_parse_vijaysales_pdp_meta():
    html = (
        '&#34;bankLogoText&#34;:&#34;HDFC Bank Credit Card&#34;,'
        '&#34;bankLogoText&#34;:&#34;ICICI Bank Credit Card&#34;,'
        '&#34;thingsToRememberText&#34;:&#34;\\u003cul\\u003e\\u003cli\\u003eBank processing fees apply.\\u003c/li\\u003e\\u003c/ul\\u003e&#34;'
    )
    banks, note = parse_vijaysales_pdp_meta(html)
    assert banks == ["HDFC Bank Credit Card", "ICICI Bank Credit Card"]
    assert note and "processing fees" in note


def test_parse_amazon_offers_and_sidesheet_tokens():
    html = """
    <div id="itembox-InstantBankDiscount">
      <span class="a-declarative" data-side-sheet="{&quot;contentId&quot;:&quot;InstantBankDiscount&quot;,&quot;encryptedMerchantId&quot;:&quot;AQUYM0O99MFUT&quot;}">
        <div class="offers-items-content">
          <span class="a-truncate-full">Flat INR 3000 Instant Discount on ICICI Bank Credit Card EMI Trxn (Excluding Amazon Pay ICICI Bank Credit Card). Min purchase Rs 59,499.</span>
        </div>
      </span>
    </div>
    <a id="sellerProfileTriggerId">Clicktech Retail Private Ltd</a>
    <div id="deliveryBlockMessage">FREE delivery Tuesday, 22 December</div>
    """
    offers, tokens, seller, delivery = parse_amazon_offers_html(html, source_url="https://www.amazon.in/dp/B0FQG1LPVF", scraped_at=NOW)
    assert len(offers) == 1
    assert offers[0].flat_amount == Decimal("3000")
    assert offers[0].min_purchase == Decimal("59499")
    assert "Amazon Pay ICICI" in offers[0].eligible_instruments.excluded_variants
    assert tokens[0]["contentId"] == "InstantBankDiscount"
    assert seller == "Clicktech Retail Private Ltd"
    assert "22 December" in (delivery or "")


def test_parse_jiomart_seller_and_flipkart_cross_sell():
    jm_html = '{"seller-name":"Reliance Retail Ltd.","seller-type":"1p","promotion_offers":{},"coupons":{}}'
    offers, seller, stype = parse_jiomart_pdp_offers_and_seller(jm_html, scraped_at=NOW)
    assert offers == []
    assert seller == "Reliance Retail Ltd."
    assert stype == "1p"

    fk_html = (
        '<script>window.__INITIAL_STATE__={"offers":['
        '{"offerText":"Bank Offer 5% cashback on Flipkart Axis Bank Credit Card up to ₹4,000"},'
        '{"offerText":"Unlock Air fryer coupon 10% off"}'
        ']}</script>'
    )
    fk_offers = parse_flipkart_offers_html(fk_html, scraped_at=NOW)
    axis = next(o for o in fk_offers if "Flipkart Axis" in o.title)
    assert axis.is_cross_sell is False
    assert axis.rate_pct == Decimal("5")
    assert axis.max_cap == Decimal("4000")
    airfryer = next(o for o in fk_offers if "Air fryer" in o.title)
    assert airfryer.is_cross_sell is True


def test_resolve_offer_conflict_prefers_store_tc():
    store_uo = extract_universal_offer_from_clause(
        "Flat ₹2,000 instant discount on HDFC Bank Credit Card. Min purchase ₹50,000.",
        store="amazon_in",
        now=NOW,
    )
    agg_uo = extract_universal_offer_from_clause(
        "Flat ₹3,000 instant discount on HDFC Bank Credit Card. Min purchase ₹50,000.",
        store="amazon_in",
        now=NOW,
    )
    assert store_uo and agg_uo
    resolved = resolve_offer_conflict(store_uo, agg_uo)
    assert resolved.flat_amount == Decimal("2000")
    assert resolved.conflict_note and "overrides aggregator" in resolved.conflict_note


def test_llm_fallback_rejects_hallucinated_span():
    raw = "Flat ₹1,500 instant discount on Axis Bank Credit Card EMI. Valid till 31 Dec 2026."
    hallucinated = extract_terms_with_llm_fallback(
        raw,
        store="croma",
        llm_fn=lambda _: {
            "flat_amount_text": {"value": "5000", "span": "Flat ₹5,000 instant discount"},  # NOT in raw!
            "eligible_clause": {"value": "Axis Bank", "span": "Axis Bank Credit Card EMI"},
        },
    )
    assert hallucinated is not None
    assert hallucinated.flat_amount is None
    assert hallucinated.terms_complete is False

    grounded = extract_terms_with_llm_fallback(
        raw,
        store="croma",
        llm_fn=lambda _: {
            "flat_amount_text": {"value": "1500", "span": "Flat ₹1,500 instant discount"},
            "eligible_clause": {"value": "Axis Bank Credit Card EMI", "span": "Axis Bank Credit Card EMI"},
        },
    )
    assert grounded is not None
    assert grounded.flat_amount == Decimal("1500")
    assert grounded.terms_complete is True


def test_validity_date_marks_expired_offer():
    uo = extract_universal_offer_from_clause(
        "Flat ₹1,000 instant discount on Kotak Bank Credit Card. Valid till 10 Dec 2026.",
        store="amazon_in",
        now=NOW,
    )
    assert uo is not None
    assert uo.valid_to == date(2026, 12, 10)
    assert uo.is_expired is True


def test_percent_teaser_never_parses_percentage_digits_as_rupee_cap():
    gst = extract_universal_offer_from_clause(
        "Get GST invoice and save up to 18% on business purchases. Sign up for free",
        store="amazon_in",
        now=NOW,
    )
    assert gst is not None
    assert gst.is_cross_sell is True
    assert gst.max_cap != Decimal("18")
    assert gst.terms_complete is False

    mk = extract_universal_offer_from_clause(
        "Get up to 20% cashback on MobiKwik Wallet & MobiKwik UPI Payment.",
        store="vijaysales",
        now=NOW,
    )
    assert mk is not None
    assert mk.max_cap is None
    assert mk.terms_complete is False
