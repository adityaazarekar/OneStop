"""A model's reading of a listing may fill a gap. It may never rename the product or overrule the page."""

import pytest

from app.config import settings
from app.schemas.extraction import ClientPayload, VariantAttributes
from app.services import llm_parser, product_matcher


class _Result:
    def scalar_one_or_none(self):
        return None

    def scalars(self):
        return self

    def __iter__(self):
        return iter(())

    def mappings(self):
        return self

    def all(self):
        return []


class _Session:
    async def execute(self, *a, **k):
        return _Result()

    def add(self, *_):
        pass

    async def flush(self):
        pass


async def _save(monkeypatch, variant, **payload):
    async def listing(*a, **k):
        return None

    monkeypatch.setattr(product_matcher, "_upsert_listing", listing)
    p = ClientPayload(retailer="flipkart", url="https://www.flipkart.com/x/p/itm1", listed_price=999, **payload)
    product, _, _ = await product_matcher.match_or_create(_Session(), p, VariantAttributes(model_family="x", **variant))
    return product


@pytest.mark.asyncio
async def test_model_cannot_rename_or_overrule_the_page(monkeypatch):
    product = await _save(
        monkeypatch, {"brand": "Xiaomi", "model_name": "Phone", "color": "Black", "storage_gb": 256, "condition": "new"},
        title="REDMI Note 15 5G (Glacier Blue, 128 GB)", brand="Redmi",
        variant_specs={"color": "Glacier Blue", "storage_gb": 128, "condition": "refurbished"})
    assert product.brand == "Redmi"
    assert product.model_name == "REDMI Note 15 5G (Glacier Blue, 128 GB)"
    assert product.variant_specs["color"] == "Glacier Blue"
    assert product.variant_specs["storage_gb"] == 128
    assert product.variant_specs["condition"] == "refurbished"


@pytest.mark.asyncio
async def test_model_value_the_listing_never_states_is_dropped(monkeypatch):
    product = await _save(monkeypatch, {"brand": "Acme", "model_name": "x", "ram_gb": 12, "color": "Crimson"},
                          title="Acme Tab Crimson 128 GB", brand=None, variant_specs={})
    assert product.brand == "Acme"
    assert "ram_gb" not in product.variant_specs
    assert product.variant_specs["color"].lower() == "crimson"


def test_gemini_models_go_straight_to_google(monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "g")
    monkeypatch.setattr(settings, "openrouter_api_key", "o")
    monkeypatch.setattr(settings, "openrouter_model", "gemini-3.1-flash-lite")
    assert llm_parser._llm_endpoint() == ("https://generativelanguage.googleapis.com/v1beta/openai/", "g")
    monkeypatch.setattr(settings, "openrouter_model", "google/gemini-3.5-flash-lite")
    assert llm_parser._llm_endpoint()[1] == "o"


@pytest.mark.asyncio
async def test_colour_the_rules_read_beats_the_model(monkeypatch):
    parser = llm_parser.LLMParser(redis_client=None)

    async def call(*a, **k):
        return VariantAttributes(brand="Bosch", model_family="", model_name="WGA12208IN", color="Silver")

    monkeypatch.setattr(settings, "openrouter_api_key", "test-key")
    monkeypatch.setattr(parser, "_client", object())
    monkeypatch.setattr(parser, "_call", call)
    result = await parser.parse_variant_attributes("Bosch 7 kg Washing Machine, WGA12208IN, Black Grey")
    assert result.color == "Black Grey"
