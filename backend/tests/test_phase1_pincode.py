"""Phase 1: one pincode the user typed, no default anywhere (docs/PLAN_PHASE1_4.md, cases L1-L6 and A5)."""
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.models.matching import CatalogPriceObservation, CatalogProduct
from app.pricing.context import PriceContext
from app.schemas.extraction import (
    ClientPayload, CompareAllStoresRequest, CompareAllStoresResponse, DiscoverStoresRequest, QuickCommerceQuote,
)
from app.services import quick_commerce_engine as qc
from app.tasks.catalog_refresh import CatalogEntry

ROOT = Path(__file__).resolve().parents[2]
PAYLOAD = ClientPayload(retailer="blinkit", url="https://blinkit.com/prn/x/prid/1", title="Milk 1 L", listed_price=70)


@pytest.mark.parametrize("bad", [None, "", "012345", "12345", "abcdef", "abc411001", "4110011"])
def test_l4_bad_pincode_is_dropped_not_replaced(bad):
    assert qc.sanitize_pincode(bad) is None


def test_l4_typed_pincode_is_kept():
    assert qc.sanitize_pincode(" 560 001 ") == "560001"


def test_l5_nothing_is_filled_in():
    assert CompareAllStoresRequest(payload=PAYLOAD).pincode is None
    assert DiscoverStoresRequest(payload=PAYLOAD).pincode is None
    assert CompareAllStoresResponse(job_id="j").pincode is None
    assert QuickCommerceQuote(platform="blinkit", app_name="B", title="t", url="u", selling_price=1).pincode is None
    assert PriceContext().pincode is None
    assert CatalogEntry(url="u", store="s").pincode is None


@pytest.mark.asyncio
async def test_l1_no_pincode_no_quick_commerce_search(monkeypatch):
    async def _boom(*a, **k):
        raise AssertionError("searched without a pincode")
    monkeypatch.setattr(qc, "resolve_pincode_location", _boom)
    assert await qc.discover_quick_commerce_quotes(PAYLOAD, pincode=None) == []
    # the price on the open page still shows, with no address claimed
    assert qc.build_qc_quote_from_payload(PAYLOAD, pincode=None, platform_key="blinkit").pincode is None


@pytest.mark.asyncio
async def test_unknown_area_gets_no_borrowed_coordinates():
    loc = await qc.resolve_pincode_location("990001")
    assert loc["lat"] is None and loc["city"] is None


def test_l6_no_default_pincode_left():
    hits = []
    for top in ("backend/app", "extension", "shared", "frontend/src", "docker-compose.yml", ".env.example", "README.md"):
        base = ROOT / top
        for f in [base] if base.is_file() else base.rglob("*"):
            if f.suffix not in {".py", ".js", ".ts", ".tsx", ".yml", ".example", ".md", ".json", ".html"}:
                continue
            for n, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                # the one allowed use: a real map entry for Pune in the centroid table
                if "411001" in line and '"411001": (18.5204' not in line:
                    hits.append(f"{f.relative_to(ROOT)}:{n}")
    assert hits == []


def test_a5_model_columns_have_no_default():
    for model in (CatalogProduct, CatalogPriceObservation):
        col = model.__table__.c.pincode
        assert col.nullable and col.default is None and col.server_default is None


def test_a5_migration_drops_column_defaults():
    path = ROOT / "backend" / "alembic" / "versions" / "009_no_default_pincode.py"
    spec = importlib.util.spec_from_file_location("m009", path)
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        for t in ("catalog_products", "catalog_price_observations"):
            conn.exec_driver_sql(f"CREATE TABLE {t} (id INTEGER, pincode VARCHAR(16) NOT NULL DEFAULT '411001')")
            conn.exec_driver_sql(f"INSERT INTO {t} (id) VALUES (1)")
        with Operations.context(MigrationContext.configure(conn)):
            mig.upgrade()
        for t in ("catalog_products", "catalog_price_observations"):
            conn.exec_driver_sql(f"INSERT INTO {t} (id) VALUES (2)")
            rows = dict(conn.exec_driver_sql(f"SELECT id, pincode FROM {t}").fetchall())
            assert rows == {1: "411001", 2: None}


def _run_extractor(script: str):
    node = shutil.which("node")
    assert node, "node is needed to test the extension code"
    source = (ROOT / "shared" / "dom_extractor.js").read_text(encoding="utf-8")
    stub = "globalThis.window = {}; globalThis.document = {querySelector(){return null}, querySelectorAll(){return []}};\n"
    out = subprocess.run([node, "-"], input=stub + source + script, capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def test_l3_page_pincode_is_read_and_compared():
    got = _run_extractor("""
      const el = (text, value) => ({textContent: text, value: value});
      const doc = (map) => ({querySelectorAll: (s) => map[s] || []});
      const p = window.OneStopPincode;
      console.log(JSON.stringify([
        p.read(doc({'#glow-ingress-line2': [el('Deliver to Asha - Bengaluru 560 001')]})),
        p.read(doc({'input[placeholder*="incode" i]': [el('', '110001')]})),
        p.read(doc({})),
        p.read(doc({'#glow-ingress-line2': [el('Order 1234567890')]})),
        p.note('560001', '560001'), p.note('560001', '110001'), p.note('560001', null), p.note('', '110001'),
        p.valid('012345'), p.valid('12345'), p.valid('abcdef'), p.valid('560001'),
      ]));
    """)
    assert got[:4] == ["560001", "110001", None, None]
    assert got[4] == "Confirmed for your pincode"
    assert got[5] == "Page used pincode 110001"
    assert got[6] == "Pincode not shown on this page"
    assert got[7] == "Set your pincode"
    assert got[8:] == [False, False, False, True]


def test_l1_l2_clients_ask_and_pass_the_pincode_on():
    ext = (ROOT / "extension" / "content_script.js").read_text(encoding="utf-8")
    web = (ROOT / "frontend" / "src" / "app" / "product" / "[id]" / "page.tsx").read_text(encoding="utf-8")
    assert "Set your pincode" in ext and "Set your pincode" in web
    assert re.search(r"#pincode=\$\{", ext)          # in the fragment, so it is never sent to a server
    assert "onestop_pincode" in web and "window.location.hash" in web
