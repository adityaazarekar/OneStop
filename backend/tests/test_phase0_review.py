"""Fixes for the Phase 0 review findings. No network, no database."""
import uuid
from types import SimpleNamespace

import pytest

from app.schemas.extraction import ClientPayload, ListingSnapshot
from app.services.product_matcher import extract_variant_specs_from_title, match_or_create
from app.services.store_ranker import rank_stores_fairly


# ── Finding 1: title merge and listings saved before the change ──


class _Catalog:
    """Fake session holding one saved product (and optionally one saved listing)."""

    def __init__(self, title, specs, listing=None):
        self.product = SimpleNamespace(id=uuid.uuid4(), brand="Apple", model_name=title, category="phone",
                                       variant_specs=specs, mpn_or_ean=None)
        self.listing = listing

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        if "similarity(" in sql:
            row = {"id": self.product.id, "brand": "Apple", "model_name": self.product.model_name,
                   "mpn_or_ean": None, "variant_specs": self.product.variant_specs, "category": "phone", "sim": 0.9}
            return SimpleNamespace(mappings=lambda: [row])
        found = self.listing if "FROM retailer_listings" in sql else (
            self.product if "FROM canonical_products" in sql else None)
        return SimpleNamespace(scalar_one=lambda: found, scalar_one_or_none=lambda: found)

    def add(self, obj):
        pass

    async def flush(self):
        pass


async def _merges(saved_title, saved_specs, new_title, new_specs):
    # Saved rows hold what the matcher itself read from their title, plus the page's specs.
    session = _Catalog(saved_title, {**extract_variant_specs_from_title(saved_title), **saved_specs})
    payload = ClientPayload(retailer="croma", url="https://www.croma.com/p/1", title=new_title, listed_price=1000,
                            variant_specs=new_specs)
    product, _, _ = await match_or_create(session, payload, None)
    return product.id == session.product.id


BASE = {"storage_gb": 256, "color": "Silver"}


@pytest.mark.asyncio
@pytest.mark.parametrize("saved,new", [
    ("Apple iPhone 17 Pro 256GB Silver", "Apple iPhone 17 Pro Max 256GB Silver"),
    ("Apple iPhone 17 Pro Max 256GB Silver", "Apple iPhone 17 Pro 256GB Silver"),
    ("Samsung Galaxy S24 256GB Silver", "Samsung Galaxy S24+ 256GB Silver"),
    ("Apple iPhone 17 256GB Silver", "Apple iPhone 17 256GB Silver Case"),
    ("Samsung Galaxy S24 256GB Silver", "Samsung Galaxy S24 FE 256GB Silver"),
    ("Sony WH-1000XM4 Headphones", "Sony WH-1000XM5 Headphones"),
])
async def test_different_words_never_merge(saved, new):
    assert not await _merges(saved, dict(BASE), new, dict(BASE))


@pytest.mark.asyncio
@pytest.mark.parametrize("key,a,b", [
    ("storage_gb", 256, 512), ("ram_gb", 8, 12), ("size", "UK 8", "UK 9"), ("color", "Silver", "Blue"),
    ("pack_quantity", 1, 2), ("storage_gb", 256, None), ("ram_gb", None, 8), ("size", "UK 8", None),
    ("color", None, "Blue"), ("pack_quantity", None, 2),
])
async def test_conflicting_or_one_sided_attribute_never_merges(key, a, b):
    title = "Acme Runner Edition"
    saved = {key: a} if a is not None else {}
    new = {key: b} if b is not None else {}
    assert not await _merges(title, saved, title, new)


@pytest.mark.asyncio
async def test_same_words_and_attributes_merge_across_spacing_and_case():
    assert await _merges("Apple iPhone 17 Pro (256 GB, Silver)", dict(BASE),
                         "apple iphone 17 pro 256GB silver", dict(BASE))


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_title,expected", [
    ("Apple iPhone 17 Pro 256GB Silver", 1.0),
    ("Apple iPhone 17 Pro Max 256GB Silver", 0.0),
])
async def test_reopening_a_saved_sku_only_reconfirms_a_matching_product(saved_title, expected):
    listing = SimpleNamespace(canonical_product_id=None, match_confidence=0.0, listing_url="", current_listed_price=1,
                              current_mrp=None, in_stock=True, seller_name=None, seller_rating=None,
                              last_checked_at=None)
    session = _Catalog(saved_title, dict(BASE), listing)
    listing.canonical_product_id = session.product.id
    payload = ClientPayload(retailer="croma", sku="SKU123", url="https://www.croma.com/p/1", listed_price=1000,
                            title="Apple iPhone 17 Pro 256GB Silver", variant_specs=dict(BASE))
    _, _, confidence = await match_or_create(session, payload, None)
    assert confidence == expected


def test_unconfirmed_current_listing_cannot_win():
    snap = ListingSnapshot(retailer="croma", listing_url="https://www.croma.com/p/1", listed_price=1000,
                           match_confidence=0.99)
    rows = rank_stores_fairly(
        current_retailer="croma", current_listed_price=1000, current_checkout_cash_price=1000,
        current_best_user_card_net_price=1000, current_url="https://www.croma.com/p/1", current_seller=None,
        current_peace_of_mind=None, competitors=[], existing_listings=[snap], current_confirmed=False,
    )
    assert rows[0].store_bucket == "unverified"
    assert not any(r.is_overall_winner for r in rows)


def test_migration_unverifies_saved_listings_and_can_be_undone(monkeypatch):
    import importlib.util
    import sqlite3
    from pathlib import Path

    path = Path(__file__).parents[1] / "alembic" / "versions" / "008_unverify_legacy_listings.py"
    spec = importlib.util.spec_from_file_location("m008", path)
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE retailer_listings (id INTEGER, match_confidence FLOAT)")
    db.executemany("INSERT INTO retailer_listings VALUES (?, ?)", [(1, 1.0), (2, 0.7), (3, None)])
    monkeypatch.setattr(mig.op, "add_column", lambda t, c: db.execute(f"ALTER TABLE {t} ADD COLUMN {c.name} FLOAT"))
    monkeypatch.setattr(mig.op, "drop_column", lambda t, c: db.execute(f"ALTER TABLE {t} DROP COLUMN {c}"))
    monkeypatch.setattr(mig.op, "execute", db.execute)

    def read():
        return [r[0] for r in db.execute("SELECT match_confidence FROM retailer_listings ORDER BY id")]

    mig.upgrade()
    assert read() == [0.0, 0.0, 0.0]
    mig.downgrade()
    assert read() == [1.0, 0.7, None]
