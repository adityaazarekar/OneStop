"""Verification Suite for Steps 2 through 9 (`backend/tests/test_steps_2_to_9.py`).

Includes:
- Step 2: PriceContext & max-age freshness filtering (`is_fresh`, `same_context`, `format_as_of`).
- Step 3: Consensus Resolver (`resolve`) unit tests + Hypothesis property-based generative tests
  proving 0 `SINGLE_SOURCE` or `CONFLICT` winners across arbitrary Decimal price & source-family combinations.
- Step 4: Extension Live Oracle (`evaluate_oracle_outcome`, disagreement HTML snapshot saving, `summarize_oracle_checks`, `/health/metrics`).
- Step 5: Per-Domain Routing (`RoutedFetchFunnel`, free-only domains vs fallback domains, per-domain & global caps).
- Step 6: Serper Shopping `serp`-family cross-source observations (`extract_serp_observations`, exact-variant filter, refurb rejection).
- Step 7: Catalog-First Popular-Product Refresh (`refresh_popular_catalog`, `lookup_catalog_or_fetch`, refresh cost math).
- Step 8: Flipkart Affiliate v1.0 Official Feed (`FlipkartAffiliateClient`, feature flag, daily cap, cache, no assumed fields).
- Step 9: Honest UI States (`Verified` / `Unconfirmed` / `Needs review`, `limited_support` exclusion, 0 `SINGLE_SOURCE` or `CONFLICT` winners).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from hypothesis import given, settings as hyp_settings, strategies as st

from app.discovery.serp_source import extract_serp_observations
from app.feeds.flipkart_affiliate import FlipkartAffiliateClient, extract_flipkart_fsn
from app.fetch.alterlab import AlterLabProvider
from app.fetch.contracts import FetchResult, FunnelOutcome, VerifiedField
from app.fetch.oracle import evaluate_oracle_outcome, summarize_oracle_checks
from app.fetch.routing import DomainRoutePolicy, RoutedFetchFunnel
from app.fetch.stores import InMemoryFetchCache, InMemoryUsageStore
from app.main import app
from app.matching.contracts import AttrKind, Bucket, VariantSpec
from app.pricing.consensus import ResolutionStatus, resolve, within_tolerance
from app.pricing.context import PriceContext, PriceObservation, SourceFamily, format_as_of, is_fresh, same_context
from app.ranking.engine import RankableStoreListing, sanitize_and_rank_listings
from app.tasks.catalog_refresh import InMemoryCatalogStore, lookup_catalog_or_fetch, refresh_popular_catalog
from scripts.label import _mk_attr

NOW = datetime(2026, 11, 30, 16, 30, tzinfo=timezone.utc)


def _obs(price: str | Decimal, fam: SourceFamily, *, mins_ago: int = 2, pincode: str = "411001",
         condition: str = "new", variant: dict[str, str] | None = None) -> PriceObservation:
    return PriceObservation(
        value=Decimal(str(price)),
        source_url="https://www.croma.com/p/300652",
        captured_at=NOW - timedelta(minutes=mins_ago),
        family=fam,
        method=f"test_{fam.value}",
        context=PriceContext(pincode=pincode, condition=condition, selected_variant=variant or {}),
        verified=True,
    )


# ── STEP 2: Price Context & Freshness ────────────────────────────────────────


def test_step2_price_context_matching_and_freshness_gate():
    target = PriceContext(pincode="411001", condition="new", selected_variant={"color": "Black", "storage": "128GB"})
    fresh_ok = _obs("59900.00", SourceFamily.STRUCTURED_DATA, mins_ago=10, variant={"color": "black"})
    stale_obs = _obs("58000.00", SourceFamily.SERP, mins_ago=120)
    wrong_pin = _obs("57000.00", SourceFamily.PAGE_DOM, pincode="560001")
    wrong_cond = _obs("42000.00", SourceFamily.SERP, condition="renewed")
    wrong_var = _obs("69900.00", SourceFamily.PAGE_DOM, variant={"color": "Blue"})

    assert is_fresh(fresh_ok, now=NOW, max_age_seconds=3600) is True
    assert is_fresh(stale_obs, now=NOW, max_age_seconds=3600) is False
    assert same_context(fresh_ok, target) is True
    assert same_context(wrong_pin, target) is False
    assert same_context(wrong_cond, target) is False
    assert same_context(wrong_var, target) is False
    assert "10m ago" in format_as_of(fresh_ok.captured_at, now=NOW)


# ── STEP 3: Consensus Resolver + Hypothesis Property-Based Tests ─────────────


def test_step3_consensus_verified_single_source_and_conflict():
    ctx = PriceContext(pincode="411001", condition="new")

    # 1. Two distinct families within max(Rs 10, 0.5%) -> VERIFIED, can_win=True
    r_ver = resolve(
        [_obs("59900.00", SourceFamily.STRUCTURED_DATA), _obs("59999.00", SourceFamily.SERP)],  # Rs 99 <= 0.5% (Rs 299.99)
        target_context=ctx,
        now=NOW,
    )
    assert r_ver.status == ResolutionStatus.VERIFIED
    assert r_ver.can_win is True
    assert r_ver.ui_badge == "Verified"
    assert set(r_ver.agreeing_families) == {SourceFamily.STRUCTURED_DATA, SourceFamily.SERP}

    # 2. Multiple observations from ONE family only -> SINGLE_SOURCE, can_win=False
    r_single = resolve(
        [_obs("59900.00", SourceFamily.PAGE_DOM), _obs("59900.00", SourceFamily.PAGE_DOM, mins_ago=5)],
        target_context=ctx,
        now=NOW,
    )
    assert r_single.status == ResolutionStatus.SINGLE_SOURCE
    assert r_single.value == Decimal("59900.00")
    assert r_single.can_win is False
    assert r_single.ui_badge == "Unconfirmed"

    # 3. Families disagree beyond tolerance -> CONFLICT, value=None, can_win=False, both values exposed
    r_conf = resolve(
        [_obs("59900.00", SourceFamily.PAGE_DOM), _obs("64999.00", SourceFamily.SERP)],
        target_context=ctx,
        now=NOW,
    )
    assert r_conf.status == ResolutionStatus.CONFLICT
    assert r_conf.value is None
    assert r_conf.can_win is False
    assert r_conf.ui_badge == "Needs review"
    assert r_conf.conflicting_values == [Decimal("59900.00"), Decimal("64999.00")]


_DEC_PRICE = st.decimals(min_value=Decimal("50.00"), max_value=Decimal("250000.00"), places=2, allow_nan=False, allow_infinity=False)
_FAMILY = st.sampled_from(list(SourceFamily))


@hyp_settings(max_examples=80)
@given(st.lists(st.tuples(_DEC_PRICE, _FAMILY), min_size=1, max_size=8))
def test_step3_hypothesis_invariants_permutation_and_winner_safety(pairs):
    obs_list = [_obs(p, fam) for p, fam in pairs]
    r_fwd = resolve(obs_list, now=NOW)
    r_rev = resolve(list(reversed(obs_list)), now=NOW)

    # Property 1: Order / permutation invariance
    assert r_fwd.status == r_rev.status
    assert r_fwd.value == r_rev.value
    assert r_fwd.can_win == r_rev.can_win
    assert r_fwd.agreeing_families == r_rev.agreeing_families

    # Property 2: 0 SINGLE_SOURCE or CONFLICT resolutions ever get can_win=True
    if r_fwd.status != ResolutionStatus.VERIFIED:
        assert r_fwd.can_win is False

    # Property 3: If all observations come from <= 1 distinct SourceFamily, status can NEVER be VERIFIED
    if len({fam for _, fam in pairs}) < 2:
        assert r_fwd.status != ResolutionStatus.VERIFIED
        assert r_fwd.can_win is False


@hyp_settings(max_examples=50)
@given(_DEC_PRICE)
def test_step3_hypothesis_two_agreeing_families_always_verified(base_price):
    delta = min(Decimal("9.50"), (base_price * Decimal("0.004")).quantize(Decimal("0.01")))
    o1 = _obs(base_price, SourceFamily.PAGE_DOM)
    o2 = _obs(base_price + delta, SourceFamily.EXTENSION_ORACLE)
    assert within_tolerance(o1.value, o2.value)
    res = resolve([o1, o2], now=NOW)
    assert res.status == ResolutionStatus.VERIFIED
    assert res.can_win is True


# ── STEP 4: Extension Live Oracle & /health/metrics ──────────────────────────


@pytest.mark.asyncio
async def test_step4_extension_oracle_disagreement_saves_snapshot_and_metrics_endpoint(tmp_path):
    html_server = "<html><h1 class='pd-title'>Apple iPhone 15</h1><div data-price='64999'>₹64,999</div><button data-cart-btn=1>Add to Cart</button></html>"
    f_out = FunnelOutcome(
        url="https://www.croma.com/apple-iphone-15-black/p/300652",
        result=FetchResult(url="https://www.croma.com/apple-iphone-15-black/p/300652", provider="local", html=html_server, status_code=200),
        attempts=[],
        total_credits_used=0,
    )

    # Disagreement (59900 vs 64999) -> agree=False AND saves HTML snapshot for debugging
    dis = evaluate_oracle_outcome(
        "https://www.croma.com/apple-iphone-15-black/p/300652",
        Decimal("59900.00"),
        f_out,
        disagreement_dir=tmp_path,
        now=NOW,
    )
    assert dis.agree is False
    assert dis.server_price == Decimal("64999.00")
    assert dis.snapshot_path is not None and "croma" in dis.snapshot_path

    # Agreement (64995 vs 64999 within Rs 10) -> agree=True, no disagreement snapshot written
    agr = evaluate_oracle_outcome(
        "https://www.croma.com/apple-iphone-15-black/p/300652",
        Decimal("64995.00"),
        f_out,
        disagreement_dir=tmp_path / "clean",
        now=NOW,
    )
    assert agr.agree is True
    assert agr.snapshot_path is None

    # Gate check: <200 checks is honestly marked 'insufficient_samples', >=200 at >=95% is 'passed'
    s_small = summarize_oracle_checks([{"store": "flipkart", "agree": True}] * 50)
    assert s_small[0]["gate_status"] == "insufficient_samples"
    s_full = summarize_oracle_checks([{"store": "flipkart", "agree": True}] * 195 + [{"store": "flipkart", "agree": False}] * 5)
    assert s_full[0]["agreement_rate"] == 0.975 and s_full[0]["gate_status"] == "passed"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        r = await client.get("/health/metrics")
        assert r.status_code == 200
        body = r.json()
        assert "oracle_per_store" in body
        assert "live_truth_benchmark" in body
        assert len(body["domain_routing"]) >= 6


# ── STEP 5: Per-Domain Routing & Caps ────────────────────────────────────────


@pytest.mark.asyncio
async def test_step5_per_domain_routing_free_domains_never_call_alterlab_and_caps_hold():
    class BlockedLocal:
        name = "local"

        async def fetch(self, url: str) -> FetchResult:
            return FetchResult(url=url, provider="local", status_code=403, blocked=True, error="blocked")

    alter_calls = 0

    def alter_handler(req: httpx.Request) -> httpx.Response:
        nonlocal alter_calls
        alter_calls += 1
        return httpx.Response(200, json={
            "status_code": 200,
            "content": {"html": "<html><h1>Product</h1><div data-price='59900'>₹59,900</div></html>"},
            "billing": {"total_credits": 300, "tier_used": "2"},
        })

    usage = InMemoryUsageStore()
    alter = AlterLabProvider(
        usage,
        httpx.AsyncClient(transport=httpx.MockTransport(alter_handler)),
        api_key="test_key",
        enabled=False,
    )
    table = {
        "flipkart.com": DomainRoutePolicy(domain="flipkart.com", providers=["local"], alterlab_enabled=False),
        "croma.com": DomainRoutePolicy(
            domain="croma.com", providers=["local", "alterlab"], alterlab_enabled=True,
            max_cost_microcents_per_call=1000, daily_cap_microcents=1200,
        ),
    }
    funnel = RoutedFetchFunnel({"local": BlockedLocal(), "alterlab": alter}, usage, routing_table=table, global_daily_cap_microcents=5000)

    # 1. Flipkart has alterlab_enabled=False -> even when local blocks, 0 AlterLab calls made!
    fk_out = await funnel.fetch("https://www.flipkart.com/p/itm1")
    assert fk_out.result is None and alter_calls == 0

    # 2. Croma has alterlab_enabled=True -> local blocks, escalates to AlterLab (300 microcents)
    cr_out1 = await funnel.fetch("https://www.croma.com/p/1")
    assert cr_out1.result is not None and cr_out1.result.provider == "alterlab"
    assert cr_out1.total_credits_used == 300 and alter_calls == 1

    # 3. Per-domain daily cap (300 used + 1000 max_cost > 1200 cap) -> refuses 2nd uncached Croma call!
    cr_out2 = await funnel.fetch("https://www.croma.com/p/2")
    assert cr_out2.result is None
    assert cr_out2.attempts[-1].skipped_reason == "domain_daily_cap_reached"
    assert alter_calls == 1


# ── STEP 6: Serper Shopping as Cross-Source ──────────────────────────────────


def test_step6_serper_shopping_cross_source_exact_filter_and_refurb_rejection():
    target = VariantSpec(
        url="https://www.amazon.in/dp/B0CHX1W1XY",
        title="Apple iPhone 15 (Black, 128GB)",
        brand="Apple",
        product_type="smartphone",
        core_model="iPhone 15",
        attrs={
            "color": _mk_attr("color", AttrKind.COLOR, "Black"),
            "storage": _mk_attr("storage", AttrKind.QUANTITY, "128GB"),
        },
    )
    serp_items = [
        # Exact match on Croma (even when Serper Shopping sets link=google.com/search?ibp=oshop...)
        {"title": "Apple iPhone 15 (Black, 128GB)", "source": "Croma", "price": "₹59,900", "link": "https://www.google.com/search?ibp=oshop&q=iphone+15"},
        # Wrong color (Blue) -> MUST be excluded from consensus
        {"title": "Apple iPhone 15 (Blue, 128GB)", "source": "Croma", "price": "₹54,900", "link": None},
        # Refurbished merchant (Cashify) -> MUST be excluded for new condition
        {"title": "Apple iPhone 15 (Black, 128GB)", "source": "Cashify", "price": "₹42,999", "link": None},
        # Foreign currency ($799) -> MUST be excluded
        {"title": "Apple iPhone 15 (Black, 128GB)", "source": "Ubuy", "price": "$799.00", "link": None},
    ]
    by_store = extract_serp_observations(serp_items, target, captured_at=NOW)
    assert list(by_store.keys()) == ["croma"]
    assert len(by_store["croma"]) == 1
    assert by_store["croma"][0].value == Decimal("59900.00")
    assert by_store["croma"][0].family == SourceFamily.SERP


# ── STEP 7: Catalog-First Refresh & Cost Reporting ───────────────────────────


@pytest.mark.asyncio
async def test_step7_catalog_first_refresh_priority_and_cache_hit():
    html = """
    <html>
      <head><script type="application/ld+json">{"@type":"Product","name":"Apple iPhone 15","offers":{"price":"59900","availability":"InStock"}}</script></head>
      <body><h1 class="pd-title">Apple iPhone 15</h1><div data-price="59900">₹59,900</div><button id="add_to_cart">Add to Cart</button></body>
    </html>
    """
    fetch_calls = 0

    class FakeFunnel:
        async def fetch(self, url: str) -> FunnelOutcome:
            nonlocal fetch_calls
            fetch_calls += 1
            return FunnelOutcome(
                url=url,
                result=FetchResult(url=url, provider="local", html=html, status_code=200, credits_used=0),
                attempts=[],
                total_credits_used=0,
            )

    cat = InMemoryCatalogStore()
    u_hot = "https://www.croma.com/apple-iphone-15-black/p/300652"
    u_cold = "https://www.croma.com/samsung-galaxy-s24/p/303849"
    for _ in range(5):
        await cat.record_lookup(u_hot)
    await cat.record_lookup(u_cold)

    # Refresh top-1 prioritizes `u_hot` (lookup_count=5 > 1)
    rep = await refresh_popular_catalog(cat, FakeFunnel(), batch_limit=1, now=NOW)
    assert rep["refreshed"] == 1
    assert rep["cost_microcents_per_product_refresh"] == 0.0
    assert fetch_calls == 1

    # Subsequent lookup on `u_hot` hits fresh catalog (0 new network fetches!) and yields BOTH structured_data & page_dom!
    obs, mode, spent = await lookup_catalog_or_fetch(u_hot, cat, FakeFunnel(), now=NOW + timedelta(minutes=5))
    assert mode == "catalog_hit" and spent == 0 and fetch_calls == 1
    assert {o.family for o in obs} == {SourceFamily.STRUCTURED_DATA, SourceFamily.PAGE_DOM}
    assert resolve(obs, now=NOW + timedelta(minutes=5)).status == ResolutionStatus.VERIFIED


# ── STEP 8: Flipkart Affiliate v1.0 Official Feed ────────────────────────────


@pytest.mark.asyncio
async def test_step8_flipkart_affiliate_feed_headers_cap_cache_and_consensus():
    url = "https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm3234701b0863a?pid=MOBHQV9YR4CBTD9D"
    assert extract_flipkart_fsn(url) == "MOBHQV9YR4CBTD9D"

    calls = 0

    def fk_handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert req.headers["Fk-Affiliate-Id"] == "aff_demo"
        assert req.headers["Fk-Affiliate-Token"] == "tok_demo"
        return httpx.Response(200, json={
            "productBaseInfoV1": {
                "productId": "MOBHQV9YR4CBTD9D",
                "title": "Apple iPhone 15 (Black, 128 GB)",
                "productBrand": "Apple",
                "flipkartSpecialPrice": {"amount": 69999.0, "currency": "INR"},
                "maximumRetailPrice": {"amount": 74900.0, "currency": "INR"},
                "inStock": True,
                "productUrl": url,
                "attributes": {"color": "Black", "storage": "128 GB", "size": ""},
                "offers": ["10% off on HDFC Bank Credit Card Transactions"],
            }
        })

    usage = InMemoryUsageStore()
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(fk_handler))

    # Flag off -> disabled, 0 calls
    off_client = FlipkartAffiliateClient(usage, http_client, affiliate_id="aff_demo", affiliate_token="tok_demo", enabled=False)
    assert (await off_client.fetch_product(url)).status == "disabled" and calls == 0

    # Flag on -> parses official_feed observation, caches repeat call, enforces daily cap on distinct FSN
    on_client = FlipkartAffiliateClient(usage, http_client, affiliate_id="aff_demo", affiliate_token="tok_demo", enabled=True, daily_cap=1)
    r1 = await on_client.fetch_product(url)
    assert r1.status == "ok" and r1.observation is not None
    assert r1.observation.family == SourceFamily.OFFICIAL_FEED
    assert r1.observation.value == Decimal("69999.00")
    assert calls == 1

    r2 = await on_client.fetch_product(url)
    assert r2.product is not None and r2.product.from_cache is True and calls == 1

    r_capped = await on_client.fetch_product("https://www.flipkart.com/p/itm?pid=MOBHDVFKAWDVHJTU")
    assert r_capped.status == "daily_cap_reached" and calls == 1


# ── STEP 9: Honest UI States & Zero Single-Source / Conflict / Limited Winners ─


def test_step9_honest_ui_states_never_let_single_source_conflict_or_limited_support_win():
    vf = lambda val, ok=True: VerifiedField(value=val, source_url="https://store.in/p/1", fetched_at=NOW, method="tier_b", verified=ok)

    listings = [
        # 1. Cheapest Rs 54,000, but SINGLE_SOURCE -> "Unconfirmed", MUST NOT WIN
        RankableStoreListing(
            store="single_src_store",
            url="https://single.in/p/1",
            bucket=Bucket.EXACT,
            title_field=vf("Apple iPhone 15 (Black, 128GB)"),
            price_field=vf(Decimal("54000.00")),
            in_stock_field=vf("in_stock"),
            seller_field=vf("Seller A"),
            gstin_field=vf(None, False),
            consensus_observations=[_obs("54000.00", SourceFamily.PAGE_DOM)],
            now=NOW,
        ),
        # 2. Cheaper Rs 56,000 vs Rs 61,000 CONFLICT -> "Needs review", MUST NOT WIN
        RankableStoreListing(
            store="conflict_store",
            url="https://conflict.in/p/1",
            bucket=Bucket.EXACT,
            title_field=vf("Apple iPhone 15 (Black, 128GB)"),
            price_field=vf(Decimal("56000.00")),
            in_stock_field=vf("in_stock"),
            seller_field=vf("Seller B"),
            gstin_field=vf(None, False),
            consensus_observations=[_obs("56000.00", SourceFamily.PAGE_DOM), _obs("61000.00", SourceFamily.SERP)],
            now=NOW,
        ),
        # 3. Cheaper Rs 58,000 with 2-source consensus, BUT store is `limited_support` (<85% live accuracy) -> MUST NOT WIN
        RankableStoreListing(
            store="unreliable_store",
            url="https://limited.in/p/1",
            bucket=Bucket.EXACT,
            title_field=vf("Apple iPhone 15 (Black, 128GB)"),
            price_field=vf(Decimal("58000.00")),
            in_stock_field=vf("in_stock"),
            seller_field=vf("Seller C"),
            gstin_field=vf(None, False),
            consensus_observations=[_obs("58000.00", SourceFamily.PAGE_DOM), _obs("58000.00", SourceFamily.SERP)],
            store_support_status="limited_support",
            now=NOW,
        ),
        # 4. Rs 59,900 on Croma with 2 distinct agreeing families (`structured_data` + `serp`) & `supported` -> WINNER!
        RankableStoreListing(
            store="croma",
            url="https://www.croma.com/apple-iphone-15-128gb-black-/p/300652",
            bucket=Bucket.EXACT,
            title_field=vf("Apple iPhone 15 (128GB, Black)"),
            price_field=vf(Decimal("59900.00")),
            in_stock_field=vf("in_stock"),
            seller_field=vf("Infiniti Retail"),
            gstin_field=vf(None, False),
            consensus_observations=[_obs("59900.00", SourceFamily.STRUCTURED_DATA), _obs("59900.00", SourceFamily.SERP)],
            store_support_status="supported",
            now=NOW,
        ),
    ]

    out = sanitize_and_rank_listings(listings)
    assert out["abstained"] is False
    assert out["recommended_winner"]["store"] == "croma"
    assert out["recommended_winner"]["verification_state"] == "Verified"
    assert out["recommended_winner"]["agreeing_sources"] == ["serp", "structured_data"]
    assert "as of 2026-11-30" in out["recommended_winner"]["as_of_display"]

    by_store = {s["store"]: s for s in out["ranked_stores"]}
    assert by_store["single_src_store"]["verification_state"] == "Unconfirmed"
    assert by_store["single_src_store"]["eligible_to_win"] is False
    assert by_store["conflict_store"]["verification_state"] == "Needs review"
    assert by_store["conflict_store"]["conflicting_values"] == ["56000.00", "61000.00"]
    assert by_store["conflict_store"]["eligible_to_win"] is False
    assert by_store["unreliable_store"]["store_support_status"] == "limited_support"
    assert by_store["unreliable_store"]["eligible_to_win"] is False
