"""Phase 0: server fetch guard and placeholder SKUs. No network."""
import uuid
from types import SimpleNamespace

import pytest

from app.fetch import guards
from app.fetch.guards import ServerFetchRefused, check_server_fetch
from app.schemas.extraction import ClientPayload
from app.services.product_matcher import _upsert_listing


def _dns(monkeypatch, ip):
    monkeypatch.setattr(guards, "_resolve_ips", lambda host: [ip])


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.com/x", "http://127.0.0.1:8000/x", "http://[::1]/", "http://localhost/",
    "http://169.254.169.254/latest/meta-data", "http://10.0.0.5/", "not a url",
])
def test_private_and_non_http_targets_refused(monkeypatch, url):
    # Literal IPs and localhost must be refused even if DNS answered with a public address.
    _dns(monkeypatch, "93.184.216.34")
    with pytest.raises(ServerFetchRefused):
        check_server_fetch(url)


def test_public_name_resolving_to_private_ip_refused(monkeypatch):
    _dns(monkeypatch, "192.168.1.1")
    with pytest.raises(ServerFetchRefused):
        check_server_fetch("https://shop.example.com/p/1")


@pytest.mark.parametrize("url", [
    "https://www.amazon.in/dp/B0ABC", "https://amzn.in/d/abc", "https://www.flipkart.com/x/p/itm1",
    "https://dl.flipkart.com/s/x", "https://fkrt.it/abc",
])
def test_amazon_and_flipkart_never_fetched_by_server(monkeypatch, url):
    _dns(monkeypatch, "93.184.216.34")
    with pytest.raises(ServerFetchRefused):
        check_server_fetch(url)


def test_ordinary_store_allowed(monkeypatch):
    _dns(monkeypatch, "93.184.216.34")
    check_server_fetch("https://www.croma.com/p/123")
    check_server_fetch("https://notamazon.in.example.com/p/1")


class _Session:
    def __init__(self, existing):
        self.existing, self.added = existing, []

    async def execute(self, _stmt):
        return SimpleNamespace(scalar_one_or_none=lambda: self.existing)

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize("sku", ["UNKNOWN", "UNKNOWN_FSN", "UNKNOWN_CROMA", "UNKNOWN_RD", "SKU-WEB", ""])
async def test_placeholder_sku_never_overwrites_another_listing(sku):
    # With a placeholder SKU the lookup must be by URL, so the other listing is not returned.
    session = _Session(existing=None)
    payload = ClientPayload(retailer="generic", sku=sku, url="https://b.example/new", title="New item", listed_price=999)

    listing = await _upsert_listing(session, SimpleNamespace(id=uuid.uuid4()), payload, 0.9)

    assert listing.external_sku not in ("UNKNOWN", "UNKNOWN_FSN", "UNKNOWN_CROMA", "UNKNOWN_RD", "SKU-WEB", "")
    other = ClientPayload(retailer="generic", sku=sku, url="https://c.example/other", title="Other", listed_price=1)
    listing2 = await _upsert_listing(session, SimpleNamespace(id=uuid.uuid4()), other, 0.9)
    assert listing2.external_sku != listing.external_sku


@pytest.mark.parametrize("headers,status", [
    ({"origin": "https://evil.example"}, 403),
    ({"host": "evil.example"}, 400),
    ({"origin": "http://localhost:3000"}, 200),
    ({"origin": "chrome-extension://abcdef"}, 200),
    ({}, 200),
])
def test_api_refuses_foreign_origin_and_host(headers, status):
    from fastapi.testclient import TestClient

    from app.main import app

    assert TestClient(app).get("/openapi.json", headers=headers).status_code == status


def _rank(competitors, title="Acme Phone X 128GB Black"):
    from app.services.store_ranker import rank_stores_fairly

    return rank_stores_fairly(
        current_retailer="croma", current_listed_price=1000, current_checkout_cash_price=1000,
        current_best_user_card_net_price=1000, current_url="https://www.croma.com/p/1", current_seller=None,
        current_peace_of_mind=None, competitors=competitors, target_title=title,
    )


def test_quote_that_cannot_be_gated_is_never_confirmed_or_winner():
    from app.schemas.extraction import CompetitorQuote

    q = CompetitorQuote(retailer="shop", url="https://shop.example.com/p/2", title="", listed_price=500)
    row = next(r for r in _rank([q]) if r.retailer == "shop")
    assert row.store_bucket == "unverified" and not row.is_overall_winner


def test_ranker_states_nothing_it_was_not_told():
    from app.schemas.extraction import CompetitorQuote

    q = CompetitorQuote(retailer="shop", url="https://shop.example.com/p/2", title="Acme Phone X 128GB Black",
                        listed_price=900)
    for row in _rank([q]):
        assert row.peace_of_mind_score is None
        assert row.warranty_terms in ("", "Not stated")
        assert row.return_terms in ("", "Not stated")
        assert row.eta_label in ("Delivery not stated", "Out of stock")
        assert "Verified" not in (row.seller_name or "")


@pytest.mark.asyncio
async def test_llm_offer_numbers_must_appear_in_the_source_text(monkeypatch):
    from app.config import settings
    from app.services import llm_parser

    parser = llm_parser.LLMParser(redis_client=None)
    invented = llm_parser.BankOfferRule(bank_name="HDFC", discount_flat=9999, min_txn_amount=5000)
    real = llm_parser.BankOfferRule(bank_name="HDFC", discount_flat=1500, min_txn_amount=5000)

    async def fake_call(*a, **k):
        return llm_parser.BankOfferRuleList(offers=[invented, real])

    async def nothing(*a, **k):
        return None

    monkeypatch.setattr(settings, "openrouter_api_key", "test-key")
    monkeypatch.setattr(parser, "_client", object())
    monkeypatch.setattr(parser, "_call", fake_call)
    monkeypatch.setattr(parser, "_get_cached", nothing)
    monkeypatch.setattr(parser, "_set_cache", nothing)

    offers = await parser.parse_bank_offers(["HDFC Bank: flat Rs 1,500 off on orders above Rs 5,000"])

    assert [o.discount_flat for o in offers] == [1500]
