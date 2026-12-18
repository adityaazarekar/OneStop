"""End-to-End Verification Suite for Phases 0 through 7 (`backend/tests/test_phases_0_to_7.py`).

Zero network calls: replays recorded AlterLab (`alterlab_response.json`) and GSTIN (`gstin_sample_00AAAAA0000A1ZT.json`)
fixtures and verifies every acceptance gate with measured numbers.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

PLACEHOLDER = "not-a-real-credential"  # stand-in value for paid-client tests

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.discovery.coverage import (
    DiscoveryCandidate,
    filter_and_dedupe_candidates,
    mine_approved_review_queue_negatives,
    passes_transactional_gate,
    rewrite_discovery_queries,
)
from app.fetch.adapters import (
    ADAPTER_REGISTRY,
    extract_tier_a_structured,
    extract_tier_b_adapter,
    reconcile_two_tiers,
    validate_alterlab_extract_payload,
)
from app.fetch.alterlab import AlterLabProvider
from app.fetch.contracts import FetchResult, VerifiedField
from app.fetch.guards import CircuitBreaker, DomainLimiter, price_in_page_text
from app.fetch.routing import DomainRoutePolicy, RoutedFetchFunnel
from app.fetch.stores import InMemoryFetchCache, InMemoryGstinCache, InMemoryUsageStore
from app.matching.contracts import AttrKind, Bucket, VariantSpec
from app.ops.metrics import AdapterMetricsRegistry, run_nightly_regression_gate
from app.pricing.offers import (
    MandatoryFees,
    VersionedOfferRule,
    evaluate_offers_five_gates,
    ingest_terms_markdown_to_rule,
)
from app.pricing.truth import CartCheckSample, PricePoint, assess_cluster, evaluate_cart_agreement
from app.ranking.engine import (
    DeliveryTerms,
    RankableStoreListing,
    ReturnPolicyTerms,
    UrlPincodeRankingCache,
    sanitize_and_rank_listings,
    stream_ranked_verdicts,
)
from app.seller.gstin import SAMPLE_GSTIN, GstinService, validate_gstin_offline
from app.seller.risk import ReviewSample, SellerProfileInput, evaluate_review_and_seller_risk
from scripts.audit_leakage import build_report
from scripts.label import _mk_attr

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


# ── PHASE 0: Leakage Audit, Held-Out & Long-Tail Benchmarks ──────────────────


def test_phase0_zero_train_eval_leakage_and_held_out_long_tail_gates():
    rep = build_report()
    for split_pair, ov in rep["train_vs_eval_overlap"].items():
        for key in ("families", "gtins", "urls", "titles", "near_duplicate_titles"):
            assert ov[key] == 0, f"Leakage detected in {split_pair}.{key}: {ov}"

    ho = rep["held_out_metrics"]
    lt = rep["long_tail_metrics"]
    assert ho["exact_precision"] >= 0.99
    assert ho["exact_recall"] >= 0.85
    assert ho["exact_fp"] == 0
    assert ho["coverage_ge_3_exact_stores"] >= 0.80

    assert lt["exact_precision"] >= 0.99
    assert lt["exact_recall"] >= 0.85
    assert lt["exact_fp"] == 0
    assert lt["coverage_ge_3_exact_stores"] >= 0.80


# ── PHASE 1: FetchFunnel, Circuit Breaker, AlterLab & 10 Retailer Adapters ───


@pytest.mark.asyncio
async def test_phase1_alterlab_recorded_fixture_caps_and_no_retry_loops():
    recorded = json.loads((FIXTURES_DIR / "alterlab_response.json").read_text(encoding="utf-8"))
    call_count = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        body = json.loads(req.content)
        assert body["advanced"]["proxy_country"] == "IN"
        assert body["cost_controls"]["prefer_cost"] is True
        assert body["cost_controls"]["fail_fast"] is True
        assert "X-API-Key" in req.headers
        return httpx.Response(200, json=recorded["response"])

    usage = InMemoryUsageStore()
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    # 1. Default flag OFF -> 0 HTTP calls, 0 credits
    prov_off = AlterLabProvider(usage, client, api_key=PLACEHOLDER, enabled=False)
    res_off = await prov_off.fetch("https://example.com")
    assert res_off.error == "disabled"
    assert call_count == 0

    # 2. Flag ON -> replays recorded response, records tier_used="1" and credits_used=200 microcents
    prov_on = AlterLabProvider(usage, client, api_key=PLACEHOLDER, enabled=True, daily_cap=5000, per_request_max_credits=4000)
    res_on = await prov_on.fetch("https://example.com")
    assert res_on.ok is True
    assert res_on.tier_used == "1"
    assert res_on.credits_used == 200
    assert call_count == 1
    assert (await usage.today("alterlab")) == (1, 200)

    # 3. Daily cap reached -> refuses call before hitting network
    prov_capped = AlterLabProvider(usage, client, api_key=PLACEHOLDER, enabled=True, daily_cap=500, per_request_max_credits=400)
    res_cap = await prov_capped.fetch("https://example.com/2")
    assert res_cap.error == "daily_cap_reached"
    assert call_count == 1

    # 4. Upstream HTTP 503 failure -> single attempt (no retry loop) and 0 credits billed
    fail_calls = 0

    def fail_handler(req: httpx.Request) -> httpx.Response:
        nonlocal fail_calls
        fail_calls += 1
        return httpx.Response(503, json={"error": "upstream_blocked"})

    prov_fail = AlterLabProvider(
        InMemoryUsageStore(),
        httpx.AsyncClient(transport=httpx.MockTransport(fail_handler)),
        api_key=PLACEHOLDER,
        enabled=True,
        daily_cap=50000,
    )
    res_fail = await prov_fail.fetch("https://example.com/fail")
    assert res_fail.ok is False
    assert res_fail.error == "http_503"
    assert fail_calls == 1


@pytest.mark.asyncio
async def test_phase1_funnel_never_caches_failures_and_opens_circuit_breaker():
    cache = InMemoryFetchCache()
    breaker = CircuitBreaker(threshold=2, cooldown_s=300.0)
    limiter = DomainLimiter(max_concurrent=2, min_interval_s=0.0)

    class FailingProvider:
        name = "flaky"
        calls = 0

        async def fetch(self, url: str) -> FetchResult:
            self.calls += 1
            return FetchResult(url=url, provider=self.name, status_code=403, blocked=True, error="blocked")

    class PagedProvider:
        name = "extension"

        async def fetch(self, url: str) -> FetchResult:
            if url != "https://www.croma.com/p/1":
                return FetchResult(url=url, provider=self.name, error="no_extension_payload")
            return FetchResult(url=url, provider=self.name, status_code=200,
                               html="<html><h1>iPhone 15</h1><span id='pdp-product-price'>68599</span></html>")

    flaky = FailingProvider()
    table = {"croma.com": DomainRoutePolicy(domain="croma.com", providers=["flaky", "extension"])}
    funnel = RoutedFetchFunnel({"flaky": flaky, "extension": PagedProvider()}, InMemoryUsageStore(),
                               routing_table=table, cache=cache, limiter=limiter, breaker=breaker)

    # Call 1 & Call 2 on blocked URL without extension payload -> flaky fails twice, circuit opens, nothing cached
    out1 = await funnel.fetch("https://www.croma.com/p/blocked1")
    out2 = await funnel.fetch("https://www.croma.com/p/blocked2")
    assert out1.result is None and out2.result is None
    assert await cache.get("https://www.croma.com/p/blocked1", 900) is None
    assert flaky.calls == 2

    # Call 3 on same domain -> circuit breaker skips `flaky` (calls still 2) and falls back to `extension`!
    out3 = await funnel.fetch("https://www.croma.com/p/1")
    assert out3.result is not None and out3.result.provider == "extension"
    assert flaky.calls == 2
    assert out3.attempts[0].skipped_reason == "circuit_open"


def test_phase1_ten_retailer_adapters_tier_a_b_alterlab_extract_and_two_tier_agreement():
    expected_stores = {
        "amazon_in", "flipkart", "myntra", "croma", "reliance_digital",
        "tatacliq", "vijaysales", "nykaa", "jiomart", "meesho",
    }
    assert set(ADAPTER_REGISTRY.keys()) == expected_stores

    for key, spec in ADAPTER_REGISTRY.items():
        html = f"""
        <html>
          <head>
            <script type="application/ld+json">
              {{"@type": "Product", "name": "Apple iPhone 15 (Black, 128GB)",
                "offers": {{"price": "68599.00", "availability": "https://schema.org/InStock",
                            "seller": {{"name": "Official {key} Retail"}}}}}}
            </script>
          </head>
          <body>
            <h1>Apple iPhone 15 (Black, 128GB)</h1>
            <div data-price="68,599.00">₹68,599.00</div>
            <div data-seller="Official {key} Retail">Official {key} Retail</div>
            <button data-cart-btn="1">Add to Cart</button>
            <span>Seller GSTIN: 33AAACC1206D1ZN</span>
          </body>
        </html>
        """
        tier_a = extract_tier_a_structured(html, spec.canary_url)
        tier_b = extract_tier_b_adapter(html, spec.canary_url)
        assert tier_a is not None and tier_b is not None
        assert tier_a.price.verified is True and tier_a.price.value == Decimal("68599.00")
        assert tier_b.price.verified is True and tier_b.price.value == Decimal("68599.00")
        assert tier_b.in_stock.verified is True and tier_b.in_stock.value == "in_stock"
        assert tier_b.gstin.verified is True and tier_b.gstin.value == "33AAACC1206D1ZN"

        agreed = reconcile_two_tiers(tier_b, tier_a)
        assert agreed.needs_review is False
        assert agreed.confidence > tier_b.confidence

    # Untrusted AlterLab Extract payload with a fabricated price not in HTML -> price.verified MUST be False
    raw_html = "<html><h1>iPhone 15 Black</h1><div>Price: ₹68,599</div><button>Add to Cart</button></html>"
    bad_ext = validate_alterlab_extract_payload(
        {"title": "iPhone 15 Black", "price": "49999", "in_stock": "in_stock"},
        raw_html,
        "https://www.croma.com/p/300652",
    )
    assert bad_ext.price.verified is False
    assert bad_ext.price.value is None
    assert bad_ext.needs_review is True

    # Two-tier price disagreement marks listing needs_review=True
    good_ext = validate_alterlab_extract_payload(
        {"title": "iPhone 15 Black", "price": "68599", "in_stock": "in_stock"},
        raw_html,
        "https://www.croma.com/p/300652",
    )
    other_html = "<html><h1>iPhone 15 Black</h1><div data-price='74999'>₹74,999</div><button data-cart-btn='1'>Add to Cart</button></html>"
    tier_b_other = extract_tier_b_adapter(other_html, "https://www.croma.com/p/300652")
    assert tier_b_other is not None
    disagreed = reconcile_two_tiers(good_ext, tier_b_other)
    assert disagreed.needs_review is True
    assert any("tier_price_disagreement" in r for r in disagreed.unverified_reasons)


# ── PHASE 2: Price Truth (Cluster Median + MAD & Cart Agreement) ─────────────


def test_phase2_cluster_mad_outlier_guardrail_and_cart_agreement():
    pts = [
        PricePoint("croma", Decimal("68599")),
        PricePoint("reliance", Decimal("68999")),
        PricePoint("tatacliq", Decimal("68499")),
        PricePoint("suspicious_unconfirmed", Decimal("39999"), confirmed=False),
        PricePoint("confirmed_deal", Decimal("52999"), confirmed=True),
    ]
    verdicts = {v.key: v for v in assess_cluster(pts)}
    assert verdicts["croma"].can_win is True
    assert verdicts["suspicious_unconfirmed"].status == "needs_review"
    assert verdicts["suspicious_unconfirmed"].can_win is False
    assert verdicts["confirmed_deal"].can_win is True

    samples = [
        CartCheckSample("https://www.croma.com/p/1", Decimal("68599"), Decimal("68599")),
        CartCheckSample("https://www.flipkart.com/p/2", Decimal("66999"), Decimal("67048")),  # Rs 49 platform fee <= Rs 100
        CartCheckSample("https://www.amazon.in/dp/B01", Decimal("69999"), Decimal("69999")),
        CartCheckSample("https://www.vijaysales.com/p/4", Decimal("67500"), Decimal("67590")),
        CartCheckSample("https://www.tatacliq.com/p/5", Decimal("68499"), Decimal("68499")),
        CartCheckSample("https://www.reliancedigital.in/p/6", Decimal("68999"), Decimal("68999")),
        CartCheckSample("https://www.myntra.com/p/7", Decimal("2499"), Decimal("2529")),
        CartCheckSample("https://www.nykaa.com/p/8", Decimal("599"), Decimal("599")),
        CartCheckSample("https://www.jiomart.com/p/9", Decimal("1499"), Decimal("1549")),
        CartCheckSample("https://www.croma.com/p/10", Decimal("29990"), Decimal("30250")),  # > Rs 100 diff
    ]
    cart_rep = evaluate_cart_agreement(samples)
    assert cart_rep["agreement_rate"] == 0.90


# ── PHASE 3: Coverage, Transactional Gate, Dedupe & Review-Queue Mining ──────


def test_phase3_discovery_queries_transactional_gate_and_review_queue_mining():
    spec = VariantSpec(
        url="https://www.amazon.in/dp/B0CHX1W1XY",
        title="Apple iPhone 15 (Black, 128GB)",
        brand="Apple",
        product_type="smartphone",
        core_model="iPhone 15",
        gtin="0195949036057",
        mpn="MTP03HN/A",
        attrs={
            "color": _mk_attr("color", AttrKind.COLOR, "Black"),
            "storage": _mk_attr("storage", AttrKind.QUANTITY, "128GB"),
        },
    )
    qs = rewrite_discovery_queries(spec)
    assert len(qs) >= 3
    assert any("0195949036057" in q for q in qs)

    primary = [
        DiscoveryCandidate("https://www.mysmartprice.com/mobile/apple-iphone-15", "Aggregator", Decimal("65000"), "serper"),
        DiscoveryCandidate("https://www.croma.com/search?q=iphone+15", "Search Page", Decimal("68599"), "serper"),
        DiscoveryCandidate("https://www.croma.com/apple-iphone-15-black/p/300652", "Croma PDP 1", Decimal("68599"), "serper"),
        DiscoveryCandidate("https://www.croma.com/apple-iphone-15-black/p/300653", "Croma Duplicate Domain", Decimal("68499"), "serper"),
    ]
    fallback = [
        DiscoveryCandidate("https://www.reliancedigital.in/apple-iphone-15/p/493839", "Reliance PDP", Decimal("68999"), "searxng"),
        DiscoveryCandidate("https://www.vijaysales.com/apple-iphone-15/p/24891", "No Cart CTA", Decimal("67999"), "searxng", has_cart_button=False),
    ]
    kept = filter_and_dedupe_candidates(primary, fallback, source_url=spec.url)
    assert [c.url for c in kept] == [
        "https://www.croma.com/apple-iphone-15-black/p/300652",
        "https://www.reliancedigital.in/apple-iphone-15/p/493839",
    ]

    # Review queue mining: rejects unapproved items and items whose family overlaps eval_families
    eval_fams = {"apple|15 iphone"}
    safe_src = spec.model_copy(update={"brand": "Motorola", "core_model": "Edge 50 Fusion"}).model_dump(mode="json")
    safe_cand = spec.model_copy(update={"brand": "Motorola", "core_model": "Edge 50 Pro"}).model_dump(mode="json")
    leaked_src = spec.model_dump(mode="json")

    rq = [
        {"id": "1", "status": "pending", "source_spec_json": safe_src, "cand_spec_json": safe_cand},
        {"id": "2", "status": "approved", "source_spec_json": leaked_src, "cand_spec_json": safe_cand},
        {"id": "3", "status": "approved", "source_spec_json": safe_src, "cand_spec_json": safe_cand},
    ]
    mined_rq = mine_approved_review_queue_negatives(rq, eval_fams)
    assert len(mined_rq) == 1
    assert mined_rq[0]["pair_id"] == "rq_hardneg_3"


# ── PHASE 4: Versioned Offers & 5-Gate Deterministic Decimal Engine ──────────


def test_phase4_five_gate_offer_engine_and_tc_ingestion():
    now = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
    past = now - timedelta(days=5)
    future = now + timedelta(days=5)
    page_text = (
        "1. Get 10% instant discount capped at Rs. 3,000 on HDFC Infinia Credit Card on minimum purchase of Rs. 30,000. "
        "2. Get up to Rs. 5,000 instant discount on Axis Card. "
        "3. Get 5% cashback on SBI Cashback Card on minimum spend of Rs. 1,000. "
        "4. Flat Rs. 2,000 instant discount when bought with AppleCare+ bundle."
    )

    rules = [
        # Valid instant discount rule (10% capped at 3000) -> accepted for instant discount
        VersionedOfferRule(
            rule_id="hdfc_10pct_instant", bank="HDFC", instrument_id="hdfc_infinia",
            discount_kind="instant_percent", value=Decimal("10"), max_discount_cap=Decimal("3000"),
            min_spend=Decimal("30000"), valid_from=past, valid_to=future,
            source_url="https://www.croma.com/tc", raw_terms_span="10% instant discount capped at Rs. 3,000 on HDFC Infinia Credit Card",
            human_approved=True,
        ),
        # Gate 1 reject: "up to" ambiguous
        ingest_terms_markdown_to_rule(
            "Get up to Rs. 5,000 instant discount on Axis Card.",
            rule_id="axis_upto", bank="Axis", instrument_id="hdfc_infinia",
            source_url="https://www.croma.com/tc", valid_from=past, valid_to=future,
        ).model_copy(update={"human_approved": True}),
        # Gate 1 reject: cross-sell bundle
        ingest_terms_markdown_to_rule(
            "Flat Rs. 2,000 instant discount when bought with AppleCare+ bundle.",
            rule_id="bundle_cross", bank="HDFC", instrument_id="hdfc_infinia",
            source_url="https://www.croma.com/tc", valid_from=past, valid_to=future,
        ).model_copy(update={"human_approved": True}),
        # Gate 2 reject: unowned card
        VersionedOfferRule(
            rule_id="icici_unowned", bank="ICICI", instrument_id="icici_sapphiro",
            discount_kind="instant_flat", value=Decimal("4000"),
            valid_from=past, valid_to=future, source_url="https://www.croma.com/tc",
            raw_terms_span="10% instant discount", human_approved=True,
        ),
        # Gate 4 post-purchase cashback: 5% on 68599 = 3429.95 -> MUST NOT reduce payable_now!
        VersionedOfferRule(
            rule_id="sbi_5pct_cashback", bank="SBI", instrument_id="sbi_cashback",
            discount_kind="cashback_percent", value=Decimal("5"), max_discount_cap=Decimal("5000"),
            min_spend=Decimal("1000"), valid_from=past, valid_to=future,
            source_url="https://www.croma.com/tc", raw_terms_span="5% cashback on SBI Cashback Card",
            human_approved=True,
        ),
    ]

    bd = evaluate_offers_five_gates(
        Decimal("68599.00"),
        rules,
        owned_instruments={"hdfc_infinia", "sbi_cashback"},
        fees=MandatoryFees(shipping_fee=Decimal("0.00"), platform_convenience_fee=Decimal("49.00")),
        now=now,
        page_text=page_text,
    )
    assert bd.instant_discount == Decimal("3000.00")
    assert bd.mandatory_fees == Decimal("49.00")
    assert bd.payable_now == Decimal("65648.00")  # 68599 - 3000 + 49
    assert bd.post_purchase_value == Decimal("3429.95")  # 5% of 68599 reported strictly separately!
    assert bd.applied_instant_rule_id == "hdfc_10pct_instant"
    assert bd.applied_post_purchase_rule_id == "sbi_5pct_cashback"


# ── PHASE 5: Reviews, Seller Risk & GSTIN Verification ───────────────────────


@pytest.mark.asyncio
async def test_phase5_gstin_checksum_sandbox_fixture_cache_and_quota_stop():
    assert validate_gstin_offline("33AAACC1206D1ZN") is True
    assert validate_gstin_offline("33AAACC1206D1ZX") is False

    fixture = json.loads((FIXTURES_DIR / "gstin_sample_00AAAAA0000A1ZT.json").read_text(encoding="utf-8"))
    http_calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        assert "x-api-key" in req.headers
        return httpx.Response(200, json=fixture["response"])

    cache = InMemoryGstinCache()
    usage = InMemoryUsageStore()
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    svc = GstinService(cache, usage, client, api_key=PLACEHOLDER, enabled=True, hard_stop=2)

    # 1. Missing GSTIN -> "GSTIN not available", 0 calls
    r_none = await svc.verify(None)
    assert r_none.status == "not_available" and r_none.detail == "GSTIN not available"
    assert http_calls == 0

    # 2. Invalid checksum -> "invalid_format", 0 calls
    r_bad = await svc.verify("33AAACC1206D1ZX")
    assert r_bad.status == "invalid_format"
    assert http_calls == 0

    # 3. Sandbox GSTIN 00AAAAA0000A1ZT -> verified, spends 0 quota credits, cached 30 days
    r_sample = await svc.verify(SAMPLE_GSTIN, seller_name="GSTINAPI TEST PRIVATE LIMITED")
    assert r_sample.status == "verified"
    assert r_sample.name_match == "match"
    assert http_calls == 1
    assert await usage.total_calls("gstin") == 0

    # Repeat call hits 30-day cache (http_calls stays 1)
    r_cached = await svc.verify(SAMPLE_GSTIN, seller_name="Unrelated Shop Name")
    assert r_cached.status == "verified"
    assert r_cached.record is not None and r_cached.record.from_cache is True
    assert r_cached.name_match == "mismatch"
    assert http_calls == 1

    # 4. Real valid GSTIN increments usage counter and stops at hard_stop
    await usage.add("gstin", 1)
    await usage.add("gstin", 1)
    r_stopped = await svc.verify("33AAACC1206D1ZN")
    assert r_stopped.status == "quota_exhausted"
    assert http_calls == 1


def test_phase5_review_and_seller_risk_scoring_and_insufficient_data():
    # Insufficient sample (< 5 reviews and no seller signals) -> status="insufficient_data"
    insuff = evaluate_review_and_seller_risk(
        [ReviewSample(reviewer_id="u1", rating=5, text="Good phone", verified_purchase=True)],
        SellerProfileInput(seller_name="Unknown Seller", raw_gstin=None),
    )
    assert insuff.status == "insufficient_data"
    assert insuff.score_0_to_100 is None
    assert insuff.gstin_display == "GSTIN not available"

    # Healthy review distribution + authorized seller -> high trust score
    base_ts = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
    distinct_texts = [
        "Camera quality in low light is outstanding and night portraits look sharp",
        "Battery easily lasts a full working day with 5G and GPS navigation active",
        "Delivery by Croma was on time and the sealed box had valid Apple serial",
        "USB-C charging is super convenient compared to my older Lightning cable phone",
        "OLED screen brightness outdoors under direct afternoon sunlight is very readable",
        "Lightweight aluminum frame feels comfortable in hand during long calls",
        "Stereo speakers have clear vocals and haptics feel crisp while typing",
        "iOS animations are fluid and thermal management during gaming stays cool",
    ]
    good_reviews = [
        ReviewSample(
            reviewer_id=f"user_{i}",
            rating=5 if i % 3 != 0 else 4,
            text=distinct_texts[i],
            verified_purchase=True,
            posted_at=base_ts + timedelta(days=i * 3),
        )
        for i in range(8)
    ]
    good_score = evaluate_review_and_seller_risk(
        good_reviews,
        SellerProfileInput(seller_name="Croma Retail", marketplace_rating=4.6, seller_age_months=48, brand_authorized=True),
    )
    assert good_score.status == "scored" and good_score.score_0_to_100 is not None
    assert good_score.score_0_to_100 >= 85

    # Manipulated reviews (near-duplicates + 48h burst + counterfeit complaints) -> low trust score + flags
    bad_reviews = [
        ReviewSample(
            reviewer_id="bot_1",
            rating=1 if i < 3 else 5,
            text="Fake counterfeit refurbished product broken wrong item received" if i < 3 else "Best product ever buy now amazing deal five stars",
            verified_purchase=False,
            posted_at=base_ts + timedelta(hours=i),
        )
        for i in range(8)
    ]
    bad_score = evaluate_review_and_seller_risk(
        bad_reviews,
        SellerProfileInput(seller_name="Shady Deals", marketplace_rating=2.9, seller_age_months=1, brand_authorized=False),
    )
    assert bad_score.status == "scored" and bad_score.score_0_to_100 is not None
    assert bad_score.score_0_to_100 < 50
    assert "recent_authenticity_or_defect_complaints" in bad_score.flags
    assert "high_near_duplicate_reviews" in bad_score.flags


# ── PHASE 6 & 7: Ranking, Zero-Unverified UI Gate, SSE & Drift Alerts ────────


@pytest.mark.asyncio
async def test_phase6_and_7_zero_unverified_in_ui_winner_guardrail_sse_and_ops_gate():
    now = datetime.now(timezone.utc)
    vf = lambda val, ok=True: VerifiedField(value=val, source_url="https://store.in/p/1", fetched_at=now, method="tier_b", verified=ok)

    listings = [
        # 1. Cheaper but UNVERIFIED price (Rs 55,000 unverified) -> MUST NOT reach UI and MUST NOT win
        RankableStoreListing(
            store="unverified_shop",
            url="https://unverified.in/p/1",
            bucket=Bucket.EXACT,
            title_field=vf("Apple iPhone 15 (Black, 128GB)", True),
            price_field=vf(Decimal("55000.00"), False),
            in_stock_field=vf("in_stock", True),
            seller_field=vf("Unverified Seller", False),
            gstin_field=vf(None, False),
        ),
        # 2. Cheaper but VARIANT MISMATCH (Blue, Rs 64,000) -> disqualified
        RankableStoreListing(
            store="flipkart",
            url="https://www.flipkart.com/p/blue",
            bucket=Bucket.VARIANT,
            title_field=vf("Apple iPhone 15 (Blue, 128GB)", True),
            price_field=vf(Decimal("64000.00"), True),
            in_stock_field=vf("in_stock", True),
            seller_field=vf("SuperComNet", True),
            gstin_field=vf(None, False),
        ),
        # 3. Verified EXACT + in_stock on Croma (Rs 68,599) -> WINNER
        RankableStoreListing(
            store="croma",
            url="https://www.croma.com/p/300652",
            bucket=Bucket.EXACT,
            title_field=vf("Apple iPhone 15 (Black, 128GB)", True),
            price_field=vf(Decimal("68599.00"), True),
            in_stock_field=vf("in_stock", True),
            seller_field=vf("Infiniti Retail Ltd", True),
            gstin_field=vf("27AAACI5589H1Z0", True),
            delivery=DeliveryTerms(pincode="411001", serviceable=True, estimated_days=2),
            return_policy=ReturnPolicyTerms(kind="refund", window_days=7, verified=True),
        ),
        # 4. Experimental quick-commerce (cheaper Rs 67,999 but experimental=True) -> comes last, cannot auto-win
        RankableStoreListing(
            store="blinkit_qc",
            url="https://blinkit.com/prn/iphone-15/prid/1",
            bucket=Bucket.EXACT,
            title_field=vf("Apple iPhone 15 (Black, 128GB)", True),
            price_field=vf(Decimal("67999.00"), True),
            in_stock_field=vf("in_stock", True),
            seller_field=vf("Blinkit Darkstore", True),
            gstin_field=vf(None, False),
            experimental=True,
        ),
    ]

    res = sanitize_and_rank_listings(listings)
    assert res["abstained"] is False
    assert res["recommended_winner"]["store"] == "croma"

    # Proof: 0 unverified values reach the UI
    unv_view = next(s for s in res["ranked_stores"] if s["store"] == "unverified_shop")
    assert unv_view["displayed_price"] == "not verified"
    assert unv_view["seller_name"] == "not verified"
    assert unv_view["payable_now_inr"] is None
    assert "55000" not in json.dumps(unv_view)

    # Experimental quick-commerce is ordered last
    assert res["ranked_stores"][-1]["store"] == "blinkit_qc"
    assert res["ranked_stores"][-1]["experimental"] is True

    # SSE event order check
    events = [chunk async for chunk in stream_ranked_verdicts(listings)]
    assert events[0].startswith("event: fast_verdict")
    assert any(e.startswith("event: store_verified") for e in events)
    assert events[-2].startswith("event: quick_commerce_experimental")
    assert events[-1].startswith("event: final_ranking")

    # Cache check
    rc = UrlPincodeRankingCache(ttl_s=60.0)
    rc.put("https://www.amazon.in/dp/B0CHX1W1XY", "411001", res)
    assert rc.get("https://www.amazon.in/dp/B0CHX1W1XY", "411001") is not None
    assert rc.get("https://www.amazon.in/dp/B0CHX1W1XY", "400001") is None

    # Phase 7: Adapter metrics & drift alerts + nightly regression gate
    reg = AdapterMetricsRegistry()
    for _ in range(6):
        reg.record("croma@2.2.0", success=True, unverified=False, blocked=False, latency_ms=42.0)
        reg.record("broken_adapter@1.0.0", success=False, unverified=True, blocked=True, latency_ms=950.0)
    alerts = reg.check_drift_alerts(min_calls=5)
    assert any(a.adapter == "broken_adapter@1.0.0" and a.kind == "low_success_rate" for a in alerts)

    gate_report = run_nightly_regression_gate()
    assert gate_report["status"] == "passed_synthetic_only"  # synthetic consistency only, never an accuracy claim
    assert gate_report["held_out_precision"] >= 0.99
    assert gate_report["held_out_recall"] >= 0.85
