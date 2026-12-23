"""Real store titles that name the shopper's exact variant must match, and real siblings must not."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.matching.live_gate import gate_live_candidate
from app.matching.variant_comparison import compare_normalized_listings
from app.schemas.extraction import ClientPayload
from app.services.product_identity import sibling_model_tier
from app.services.product_matcher import classify_store_candidate, extract_variant_specs_from_title

ROOT = Path(__file__).resolve().parents[2]
SRC_TITLE = (
    "Samsung Galaxy S26 Plus 5G (Black, 12GB RAM, 512GB Storage), AI Phone, Photo Assist, Creative Studio, "
    "50MP Camera, 4900mAh Battery and Super Fast Wireless Charging"
)
RELIANCE = (
    "Samsung Galaxy S26 Plus 5G {s} GB, 12 GB RAM with AI Phone, Photo Assist, Creative Studio, 4900 mAh Battery, "
    "Super Fast Wireless Charging, {c}, Mobile Phone"
)


def _page(title, retailer="reliance_digital", **specs):
    return ClientPayload(
        retailer=retailer, url=f"https://www.{retailer.replace('_', '')}.in/p/1", title=title, brand="Samsung",
        listed_price=129999, in_stock=True, variant_specs={**extract_variant_specs_from_title(title), **specs},
    )


def _source(**specs):
    # what the extension reads on Amazon: one "size" control holding both memory values
    return _page(SRC_TITLE, "amazon_in", color="Black", size="12GB + 512GB", **specs)


def _verdict(cand, src=None):
    src = src or _source()
    d = classify_store_candidate(
        src.title, cand.title, target_brand="Samsung", target_specs=src.variant_specs,
        candidate_specs=cand.variant_specs, candidate_price=cand.listed_price,
        reference_median_price=src.listed_price, in_stock=True, retailer_key=cand.retailer,
    )
    gate = gate_live_candidate(src, cand, legacy_bucket=d.bucket, legacy_badges=d.variant_diff_badges)
    return gate.bucket, [*gate.badges, *compare_normalized_listings(src, cand).diff_chips]


@pytest.mark.parametrize("title,retailer", [
    (RELIANCE.format(s=512, c="Black"), "reliance_digital"),
    ("Samsung Galaxy S26+ 5G (Black, 512 GB) (12 GB RAM)", "flipkart"),
    ("Samsung Galaxy S26 Plus 5G ( Black, 12GB-512GB )", "croma"),
])
def test_same_variant_in_a_store_s_own_words_is_exact(title, retailer):
    assert _verdict(_page(title, retailer)) == ("exact_match", [])


@pytest.mark.parametrize("title", [
    RELIANCE.format(s=256, c="Black"),
    RELIANCE.format(s=512, c="Cobalt Violet"),
    "Samsung Galaxy S26 5G (Black, 512 GB) (12 GB RAM)",
    "Samsung Galaxy S26 Ultra 5G (Black, 512 GB) (12 GB RAM)",
    "Samsung Galaxy S26+ 5G (Black, 512 GB) (16 GB RAM)",
])
def test_other_variants_never_match(title):
    bucket, reasons = _verdict(_page(title, "flipkart"))
    assert bucket not in ("exact_match", "lesser_known_store") and reasons


def test_plus_sign_is_plus_but_a_joined_spec_is_not():
    assert sibling_model_tier("Samsung Galaxy S26 Plus", "Samsung Galaxy S26+ 5G") is None
    assert sibling_model_tier("Samsung Galaxy S26+", "Samsung Galaxy S26 Plus") is None
    assert sibling_model_tier("Samsung Galaxy S26 Plus", "Samsung Galaxy S26 5G")
    assert sibling_model_tier("Samsung Galaxy S26", "Samsung Galaxy S26+ 5G") == "Plus"
    assert sibling_model_tier("Samsung Galaxy S26 5G", "Samsung Galaxy S26 + Travel Adapter") is None


def test_real_sizes_still_count():
    a = _page("Nike Revolution 7 Running Shoes Black", "amazon_in", size="UK 9")
    b = _page("Nike Revolution 7 Running Shoes Black", "myntra", size="UK 8")
    assert gate_live_candidate(a, b, legacy_bucket="exact_match").bucket == "variant_mismatch"


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
@pytest.mark.parametrize("text,want", [
    ("12GB + 512GB", {"ram_gb": 12, "storage_gb": 512}), ("8 GB RAM / 1 TB", {"ram_gb": 8, "storage_gb": 1024}),
    ("512 GB", {"storage_gb": 512}), ("UK 9", None), ("Pack of 2", None),
])
def test_extension_splits_combined_memory(text, want):
    src = (ROOT / "shared" / "dom_extractor.js").read_text(encoding="utf-8")
    fn = src[src.index("function parseMemoryText"):]
    fn = fn[: fn.index("\n  }\n") + 4]
    out = subprocess.run(["node", "-e", f"{fn};console.log(JSON.stringify(parseMemoryText({json.dumps(text)})))"],
                         capture_output=True, text=True, timeout=20)
    assert json.loads(out.stdout) == want, out.stderr
