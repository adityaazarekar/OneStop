"""The page never waits for a model or for the slowest search, and a store's better page still wins."""
import asyncio
import time

import pytest

from app.schemas.extraction import ClientPayload, VariantAttributes
from app.services import llm_parser
from app.services import shopping_discovery as sd
from app.services.universal_scraper import page_barcode

SRC = ClientPayload(retailer="flipkart", url="https://www.flipkart.com/p/itm1", title="Apple iPhone 16 Pro (1TB, Desert Titanium)",
                    brand="Apple", listed_price=184900.0,
                    variant_specs={"storage_gb": 1024, "color": "Desert Titanium", "condition": "new"})
WRONG = "https://www.croma.com/apple-iphone-16-pro/p/300001"
RIGHT = "https://www.croma.com/apple-iphone-16-pro-1tb-desert-titanium/p/300002"


def _page(url: str, title: str) -> ClientPayload:
    return ClientPayload(retailer="croma", url=url, title=title, brand="Apple", listed_price=182900.0, in_stock=True,
                         variant_specs={"condition": "new"})


def _hit(url: str, title: str = "") -> dict:
    return {"url": url, "title": title, "snippet": "", "source": "searxng"}


@pytest.fixture
def discover(monkeypatch):
    from app.discovery import domain_reputation as rep

    async def no_redis():
        return None

    rep.set_store(rep.InMemoryDomainReputationStore())
    asyncio.run(llm_parser.get_llm_parser())  # loaded once at start-up in the real app, so not part of what is timed
    sd.extract_root_domain("https://example.com")
    monkeypatch.setattr(sd, "_get_redis", no_redis)

    def run(fast_hits, slow_hits, pages, slow_by=0.3, page_delay=0.0):
        events: list[tuple[float, str, dict]] = []
        t0 = time.perf_counter()

        async def fast(payload, *, on_hits=None, **k):  # a store's own search
            on_hits(fast_hits)
            return None, [], {}

        async def nothing(*a, **k):
            return []

        async def slow(*a, **k):
            await asyncio.sleep(slow_by)
            return slow_hits

        async def extract(url, *, allow_tier2, redis_client):
            await asyncio.sleep(page_delay)
            return pages[url], "tier1_http"

        async def progress(event, data):
            events.append((time.perf_counter() - t0, event, data))

        monkeypatch.setattr(sd, "run_direct_store_adapters", fast)
        monkeypatch.setattr(sd, "_query_searxng", nothing)
        monkeypatch.setattr(sd, "_query_serper_organic", slow)
        monkeypatch.setattr(sd, "_extract_store_page", extract)
        return asyncio.run(sd.discover_stores(SRC, progress_callback=progress)), events

    yield run
    rep.set_store(None)


def test_store_is_checked_before_the_slow_search_returns(discover):
    res, events = discover([_hit(RIGHT, "Apple iPhone 16 Pro (1TB, Desert Titanium)")], [],
                           {RIGHT: _page(RIGHT, "Apple iPhone 16 Pro 1TB Desert Titanium")}, slow_by=0.5)
    done_at = next(t for t, e, d in events if e == "store_done" and d["domain"] == "croma.com")
    assert done_at < 0.45
    assert [q.store_bucket for q in res.quotes] == ["exact_match"]


def test_live_storage_beats_the_search_card(discover):
    hit = _hit(RIGHT, SRC.title)
    hit["_payload"] = _page(RIGHT, SRC.title)
    result, _ = discover([hit], [], {RIGHT: _page(RIGHT, "Apple iPhone 16 Pro 256GB Desert Titanium")})
    assert result.quotes
    assert result.quotes[0].store_bucket == "variant_mismatch"
    assert "256GB" in result.quotes[0].title


def test_search_colour_does_not_confirm_missing_page_colour(discover):
    result, _ = discover([_hit(WRONG, SRC.title)], [], {WRONG: _page(WRONG, "Apple iPhone 16 Pro 1TB")})
    assert result.quotes
    assert result.quotes[0].store_bucket == "unverified"


def test_strong_model_name_starts_before_search_finishes(discover):
    _, events = discover([_hit(WRONG, "Apple iPhone 16 Pro")], [],
                         {WRONG: _page(RIGHT, SRC.title)}, slow_by=0.5)
    assert any(t < 0.45 and e == "store_checking" for t, e, _ in events)


def test_better_page_from_a_later_search_replaces_the_first(discover):
    pages = {WRONG: _page(WRONG, "Apple iPhone 16 Pro 256GB Desert Titanium"), RIGHT: _page(RIGHT, "Apple iPhone 16 Pro 1TB Desert Titanium")}
    res, _ = discover([_hit(WRONG)], [_hit(RIGHT, "Apple iPhone 16 Pro 1TB Desert Titanium")], pages)
    assert [(q.url, q.store_bucket) for q in res.quotes] == [(RIGHT, "exact_match")]


def test_results_are_ready_before_a_slow_store_finishes(discover, monkeypatch):
    slow_url = "https://www.vijaysales.com/apple-iphone-16-pro-1tb/p/1"
    monkeypatch.setattr(sd, "RESULTS_READY_SECONDS", 0.1)

    pages = {RIGHT: _page(RIGHT, "Apple iPhone 16 Pro 1TB Desert Titanium"),
             slow_url: _page(slow_url, "Apple iPhone 16 Pro 1TB Desert Titanium").model_copy(update={"retailer": "vijaysales"})}
    name = "Apple iPhone 16 Pro (1TB, Desert Titanium)"
    res, events = discover([_hit(RIGHT, name)], [_hit(slow_url, name)], pages, slow_by=0.9)
    ready = next(t for t, e, _ in events if e == "results_ready")
    late = next(t for t, e, d in events if e == "store_done" and d["domain"] == "vijaysales.com")
    assert ready < late
    assert {q.retailer for q in res.quotes} == {"croma", "vijaysales"}  # the late store is still included


@pytest.mark.asyncio
async def test_analysis_does_not_wait_for_the_model(monkeypatch):
    parser = llm_parser.LLMParser(redis_client=None)
    asked = asyncio.Event()

    async def slow_model(*a, **k):
        asked.set()
        await asyncio.sleep(5)
        return VariantAttributes(model_family="x", model_name="x")

    monkeypatch.setattr(parser, "_client", object())
    monkeypatch.setattr(parser, "_call", slow_model)
    monkeypatch.setattr(llm_parser.settings, "openrouter_api_key", "test-key")
    t0 = time.perf_counter()
    result = await parser.variant_attributes_now("Apple iPhone 15 (Black, 128 GB)")
    assert time.perf_counter() - t0 < 0.5
    assert result.color == "Black"
    await asyncio.wait_for(asked.wait(), 1)  # the model still reads it, for next time
    for task in list(llm_parser._BACKGROUND_TASKS):
        task.cancel()


@pytest.mark.parametrize("html,expected", [
    ('<script>{"ean":"8806097857662","sku":"1"}</script>', "08806097857662"),
    ("<li>EAN Code</li><li>4548736132627</li>", "04548736132627"),
    ("<td>EAN</td>: 4548736132627", "04548736132627"),
    ('{\\"barcode\\":\\"195949822018\\"}', "00195949822018"),
    ('{"ean":"8806097857662"}{"ean":"4548736132627"}', None),  # a related product is on the page too
    ('{"ean":"8806097857663"}', None),  # wrong check digit
    ('{"ocean":"8806097857662"}', None),
])
def test_page_barcode(html, expected):
    assert page_barcode(html) == expected


# ── What a barcode may and may not decide ──

EAN, OTHER = "8806097857662", "8806097857419"
SRC_SPECS = {"storage_gb": 256, "color": "Black", "condition": "new"}


def _gate(cand_title, src_ids, cand_ids, legacy="exact_match", cand_specs=None):
    from app.matching.live_gate import gate_live_candidate

    src = ClientPayload(retailer="croma", url="https://www.croma.com/x/p/1", title="Samsung Galaxy S26 5G (256GB, Black)",
                        variant_specs={**SRC_SPECS, **src_ids})
    cand = ClientPayload(retailer="poorvika", url="https://www.somephoneshop.in/x/p", title=cand_title,
                         variant_specs={"condition": "new", **(cand_specs or {}), **cand_ids})
    return gate_live_candidate(src, cand, legacy_bucket=legacy)


@pytest.mark.parametrize("src_ids,cand_ids", [
    ({"gtin": EAN}, {"gtin": EAN}), ({"page_barcode": EAN}, {"gtin": EAN}), ({"page_barcode": EAN}, {"page_barcode": EAN}),
])
def test_same_barcode_confirms_a_colour_the_store_leaves_out(src_ids, cand_ids):
    title = "Samsung Galaxy S26 5G 256GB"
    assert _gate(title, {}, {}).bucket == "unverified"
    assert _gate(title, src_ids, cand_ids).bucket == "exact_match"


def test_same_barcode_never_overrides_a_stated_difference():
    ids = {"gtin": EAN}
    assert _gate("Samsung Galaxy S26 5G (256GB, White)", ids, ids).bucket != "exact_match"
    assert _gate("Samsung Galaxy S26 5G (512GB, Black)", ids, ids).bucket != "exact_match"
    assert _gate("Samsung Galaxy S26 5G (256GB, Black)", ids, ids, legacy="variant_mismatch").bucket == "variant_mismatch"
    assert _gate("Samsung Galaxy S26 5G (256GB, Black)", ids, ids, cand_specs={"condition": "refurbished"}).bucket != "exact_match"


def test_same_barcode_does_not_confirm_the_condition():
    assert _gate("Samsung Galaxy S26 5G (256GB, Black)", {"gtin": EAN}, {"gtin": EAN}, cand_specs={"condition": None}).bucket == "unverified"


def test_different_barcode_blocks_a_win_only_when_both_are_structured():
    title = "Samsung Galaxy S26 5G (256GB, Black)"
    assert _gate(title, {"gtin": EAN}, {"gtin": OTHER}).bucket == "unverified"
    assert _gate(title, {"page_barcode": EAN}, {"gtin": OTHER}).bucket == "exact_match"


def test_a_barcode_is_not_compared_as_a_product_detail():
    from app.services.product_matcher import classify_store_candidate

    title = "Samsung Galaxy S26 5G (256GB, Black)"
    d = classify_store_candidate(title, title, target_brand="Samsung", target_specs={"page_barcode": EAN, "gtin": EAN},
                                 candidate_specs={"page_barcode": OTHER, "gtin": OTHER}, candidate_price=97999.0, retailer_key="croma")
    assert (d.bucket, d.variant_diff_badges) == ("exact_match", [])


def test_a_page_that_is_out_of_stock_never_wins():
    from app.services.store_ranker import rank_stores_fairly

    ranked = rank_stores_fairly("flipkart", 100.0, 100.0, 100.0, "https://www.flipkart.com/p/itm1", None, None, [], current_in_stock=False)
    assert not any(s.is_overall_winner for s in ranked)
