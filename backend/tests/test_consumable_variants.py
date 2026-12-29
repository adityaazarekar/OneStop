"""Offline fixtures for the same decision path used by store searches."""
import pytest

from app.discovery.store_adapters import build_query_bundle
from app.matching.consumables import read_consumable
from app.matching.live_gate import gate_live_candidate, shopper_specs, title_variant_alignment
from app.matching.variant_comparison import compare_normalized_listings
from app.schemas.extraction import ClientPayload
from app.services.product_matcher import classify_store_candidate, extract_variant_specs_from_title
from app.services.quick_commerce_engine import build_qc_quote_from_payload
from app.services.shopping_discovery import _unit_price, names_target_model, shares_product_words
from app.services.universal_scraper import parse_html_to_payload


def page(title, **specs):
    return ClientPayload(
        url="https://www.flipkart.com/product/p/1", retailer="flipkart", title=title, listed_price=200,
        variant_specs={**extract_variant_specs_from_title(title), "shelf": "grocery", **specs},
    )


def compare(source, other):
    decision = classify_store_candidate(
        source.title, other.title, target_specs=source.variant_specs,
        candidate_specs=other.variant_specs, candidate_price=200,
    )
    return gate_live_candidate(source, other, legacy_bucket=decision.bucket, legacy_badges=decision.variant_diff_badges)


@pytest.mark.parametrize("label", [
    "2x100g", "2 × 100 grams", "100g x 2", "100g + 100g", "100 g (Combo Pack of 2)",
    "200g (2 x 100g)", "100 gm each, Pack of 2", "100 g twin pack",
])
def test_toothpaste_pack_equivalents(label):
    name = "Colgate Strong Teeth Toothpaste "
    source, other = page(name + "100 g (Pack of 2)"), page(name + label)
    assert compare(source, other).bucket == "exact_match"
    assert _unit_price(other, "grocery") == "₹100 per 100 g"
    quote = build_qc_quote_from_payload(other, pincode="411001")
    assert quote.pack_size == "2 × 100 g"
    assert quote.unit_price_label == "₹100/100g"


@pytest.mark.parametrize("label", ["100 g", "200 g", "100g pack of 1", "2 x 200 g", "100 g + toothbrush"])
def test_single_tube_and_different_contents_never_win(label):
    name = "Colgate Strong Teeth Toothpaste "
    result = compare(page(name + "2 x 100 g"), page(name + label))
    assert result.bucket in ("variant_mismatch", "unverified", "rejected")


@pytest.mark.parametrize("label", ["1 kg", "1 kilogram", "1000 grams", "1000g", "1kg Pack of 1"])
def test_food_weight_is_not_protein_per_serving(label):
    source = page("Acme Whey Protein 24g Protein per serving | Double Rich Chocolate | 1 kg")
    assert source.variant_specs["volume"] == "1000g"
    assert compare(source, page("Acme Whey Protein Double Rich Chocolate " + label)).bucket == "exact_match"
    query = build_query_bundle(source).model_and_spec.lower()
    assert "double rich chocolate" in query and "1000 g" in query and "24g" not in query


@pytest.mark.parametrize("label", ["Chocolate", "Vanilla", "French Vanilla", "Unflavored", "Vanilla Ice Cream"])
def test_distinguish_complete_flavour_names(label):
    target = page("MuscleBlaze Biozyme Performance French Vanilla Creme Whey Protein Powder, 1 kg")
    result = compare(target, page(f"MuscleBlaze Biozyme Performance {label} Whey Protein Powder, 1 kg"))
    assert result.bucket == "variant_mismatch"
    assert any("Flavour:" in badge for badge in result.badges)


def test_missing_details_are_not_confirmed_even_for_a_shared_barcode():
    a = page("Acme Whey Protein Chocolate 2 x 500g", gtin="4006381333931")
    b = page("Acme Whey Protein", gtin="4006381333931")
    result = compare(a, b)
    assert result.bucket == "unverified"
    assert any("Flavour not confirmed" in badge for badge in result.badges)
    assert any("Pack not confirmed" in badge for badge in result.badges)
    assert compare(a, page("Acme Whey Protein Chocolate 1kg")).bucket == "variant_mismatch"
    assert title_variant_alignment(a, b.url, "Acme Whey Protein Vanilla 2 x 500g") == -1


def test_both_combo_components_must_match():
    source = page("Acme Whey Protein Chocolate 500g + Vanilla 1 kg")
    for label in ("Chocolate 500g + Mango 1kg", "Chocolate 1kg + Vanilla 500g", "Chocolate 500g"):
        assert compare(source, page("Acme Whey Protein " + label)).bucket != "exact_match"
    assert compare(source, source).bucket == "exact_match"
    assert _unit_price(source, "grocery") is None


def test_selected_page_fields_and_ambiguous_options():
    title = "Acme Whey Protein Powder"
    specs = {"selected_attrs": {"flavor": {"value": "Alphonso Delight"}, "size": {"value": "500 g (Pack of 2)"}}}
    food = shopper_specs(specs, title)["consumable"]
    assert food["flavour"] == "alphonso delight" and food["pack"] == "2 × 500 g"
    assert not food["unresolved"]
    other = page(title, **specs)
    assert compare(other, page(title + " 2x500g", flavour="Alphonso Delight")).bucket == "exact_match"
    assert compare(other, page(title + " 2x500g", flavour="Banana")).bucket != "exact_match"
    assert read_consumable(title + " Chocolate 500g", {"flavour": "Vanilla"}).unresolved == ("flavour",)
    assert "pack_qty" in read_consumable(title + " Chocolate Combo 500g").unresolved
    assert "unit_size" in read_consumable(title + " Chocolate 500g / 1kg").unresolved


def test_product_heading_can_complete_a_short_jsonld_name():
    html = """<script type="application/ld+json">{"@context":"https://schema.org","@type":"Product",
      "name":"Acme Whey Protein","offers":{"@type":"Offer","price":"999","priceCurrency":"INR"}}</script>
      <h1>Acme Whey Protein | Chocolate</h1>
      <table><tr><th>Net Quantity</th><td>500 g</td></tr><tr><th>Pack of</th><td>2</td></tr></table>"""
    product = parse_html_to_payload(html, "https://acme.in/products/acme-whey-123")
    assert product.title.endswith("Chocolate")
    food = read_consumable(product.title, product.variant_specs)
    assert (food.flavour, food.pack) == ("chocolate", "2 × 500 g")


def test_tech_and_footwear_are_not_consumables():
    assert read_consumable("iPhone 17 5G 256GB Cosmic Orange") is None
    assert read_consumable("Brown Chocolate Running Shoes Pack of 2") is None


def test_search_and_final_ranking_do_not_treat_multipliers_as_model_numbers():
    source = page("Colgate Toothpaste 2x100g")
    other = page("Colgate Toothpaste 100 g Pack of 2")
    assert names_target_model(source, other.url, other.title)
    assert shares_product_words(source, other.url, other.title)
    assert not any("Different model" in chip for chip in compare_normalized_listings(source, other).diff_chips)


def test_late_flavour_and_weight_qualifiers():
    title = "Acme Whey Protein Powder | " + "24g protein per serving | " * 12
    a = page(title + "Chocolate Avalanche | 1,000 grams")
    b = page(title + "Chocolate | 1 kg")
    assert a.variant_specs["volume"] == "1000g"
    assert a.variant_specs["flavour"] == "chocolate avalanche"
    assert compare(a, b).bucket != "exact_match"


def test_combo_missing_amount_and_separate_item():
    assert "pack_qty" in read_consumable("Colgate Total Advanced Health Toothpaste Combo").unresolved
    assert compare(page("Colgate Total Toothpaste with Toothbrush 100g"),
                   page("Colgate Total Toothpaste 100g")).bucket != "exact_match"
    combo = read_consumable("Acme Whey Chocolate + Vanilla 500 g each")
    assert combo.count == 2 and combo.total == 1000 and combo.flavour == "chocolate + vanilla"


def test_conflicting_packs_and_an_unselected_flavour_stay_uncertain():
    target = page("Acme Whey Protein Powder, Vanilla, 500 g (Pack of 2)")
    for fields in ({"selected_attrs": {"flavour": {"value": None}}},
                   {"pack_of": "3"}, {"net_weight": "750 g"}):
        assert compare(target, page(target.title, **fields)).bucket != "exact_match"


@pytest.mark.parametrize("specs", [
    {"pack_size": "100g + 100g"},
    {"selected_attrs": {"size": {"value": "100 g + 100 g"}}},
    {"net_quantity": "100 gm + 100 gm"},
])
def test_sum_in_pack_field_without_weight_in_title(specs):
    source = page("Colgate Strong Teeth Toothpaste", **specs)
    assert shopper_specs(source.variant_specs, source.title)["consumable"]["pack"] == "2 × 100 g"
    assert compare(source, page(source.title + " 2 × 100 g")).bucket == "exact_match"
    assert compare(source, page(source.title + " 100 g")).bucket != "exact_match"
    assert _unit_price(source, "grocery") == "₹100 per 100 g"


def test_flavour_before_product_name_does_not_include_brand():
    assert read_consumable("Acme Rich Chocolate Whey Protein 1 kg").flavour == "rich chocolate"


def test_mixed_pack_selected_in_size_control():
    title = "Acme Whey Protein Powder"
    source = page(title, size="Chocolate 500g + Vanilla 1kg")
    food = read_consumable(source.title, source.variant_specs)
    assert food.count == 2 and food.flavour == "chocolate + vanilla"
    assert food.contents == "chocolate 500 g + vanilla 1000 g"
    assert compare(source, page(title, size="Chocolate 1kg + Vanilla 500g")).bucket != "exact_match"
    assert "pack_qty" in read_consumable(title, {"size": "Chocolate Combo 500 g"}).unresolved


def test_each_confirms_separate_flavours_but_ambiguous_blend_is_unverified():
    title = "Acme Whey Protein Chocolate and Vanilla 500g"
    pair = read_consumable(title + " each")
    assert pair.count == 2 and pair.total == 1000
    assert read_consumable(title).count is None
    assert compare(page(title), page(title + " each")).bucket != "exact_match"


def test_toothbrush_is_part_of_the_combo_but_never_a_second_tube():
    title = "Colgate Total Advanced Health Anti-Germ Toothpaste with Toothbrush"
    details = shopper_specs({}, title)["consumable"]
    assert details["contents"] == "toothpaste + toothbrush"
    assert details["count"] is None and set(details["unresolved"]) == {"unit_size", "pack_qty"}
    assert compare(page(title), page(title)).bucket == "unverified"


@pytest.mark.parametrize("name", ["Kitchen Cleaner", "Acme Dish Soap", "Acme Lemon Juice"])
def test_pack_only_in_selected_store_option(name):
    pair = page(name, pack_size="2 × 500 ml")
    single = page(name, pack_size="1 L")
    assert compare(pair, single).bucket != "exact_match"
    assert compare(single, pair).bucket != "exact_match"
    assert read_consumable(name, {"pack_size": "2 × 500 ml"}).count == 2


def test_missing_pack_cannot_join_two_store_ids_by_title():
    from app.services.product_matcher import _same_identity
    title = "Coca-Cola Diet Coke Soft Drink"
    assert not _same_identity(title, {}, title, {})
    six = {"pack_size": "6 x 200 ml"}
    assert not _same_identity(title, six, title, {"pack_size": "330 ml"})
    assert _same_identity(title, six, title, six)


@pytest.mark.parametrize("grams, kg", [
    ("1", "0.001"), ("10", "0.01"), ("500", "0.5"), ("1000", "1"),
    ("1500", "1.5"), ("2000", "2"), ("100,000", "100"), ("1,00,000", "100"),
])
def test_metric_weights_on_official_chocolate_jar(grams, kg):
    source = page("SuperYou Pro Fermented Yeast Protein (Chocolate)", pack_size=f"{kg} kg")
    other = page(f"Chocolate Fermented Yeast Protein - {grams} grams Jar")
    other.url = "https://superyou.in/products/chocolate-protein-powder"
    assert compare(source, other).bucket in ("exact_match", "lesser_known_store")


def test_selected_blinkit_diet_coke_pack():
    name = "Coca-Cola Diet Coke Soft Drink"
    target = page(name, pack_size="6 x 200 ml")
    assert compare(target, page(name + " 6 × 200 ml")).bucket == "exact_match"
    for pack in ("200 ml", "1.2 L", "2 x 200 ml", ""):
        assert compare(target, page(name, pack_size=pack)).bucket != "exact_match"


def test_official_recipe_and_manufacturer_evidence():
    source = page("SuperYou Pro Fermented Yeast Protein (Cold Coffee)", pack_size="1 kg")
    other = page("Cold Coffee Fermented Yeast Protein - 1Kg Jar")
    source.brand = other.brand = "SuperYou"
    assert compare(source, other).bucket == "unverified"
    other.url = "https://superyou.in/products/coffee-protein-powder"
    assert compare(source, other).bucket in ("lesser_known_store", "exact_match")
    other.url = "https://example.org/product"
    source.variant_specs["gtin"] = other.variant_specs["gtin"] = "4006381333931"
    assert compare(source, other).bucket == "exact_match"
    other.title = other.title.replace("1Kg", "500g")
    assert compare(source, other).bucket != "exact_match"
    source.variant_specs = {"pack_size": "1 kg", "mpn": "SY-12345"}
    other.title = other.title.replace("500g", "1Kg")
    other.variant_specs = {"mpn": "SY12345"}
    assert compare(source, other).bucket == "exact_match"
    other.variant_specs["mpn"] = "SY12346"
    assert compare(source, other).bucket != "exact_match"
