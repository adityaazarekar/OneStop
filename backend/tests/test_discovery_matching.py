"""Regression tests: cross-store matching and candidate filtering for the HL7713 mixer case."""
from app.services.product_matcher import classify_store_candidate
from app.services.shopping_discovery import _is_candidate_shopping_url
from app.services.universal_scraper import _lenient_jsonld, _page_model_codes

SOURCE = "Philips PHILIPS HL7713 1000 W Mixer Grinder"


def _bucket(candidate: str, source: str = SOURCE) -> str:
    return classify_store_candidate(source, candidate, target_brand="Philips", candidate_price=4688.0).bucket


def test_spaced_model_code_with_jar_count_is_the_same_mixer():
    title = "Philips HL 771302 1000 watts PowerPro Motor Mixer Grinder with 3 Jar, Black"
    assert _bucket(title) in ("exact_match", "variant_mismatch")


def test_title_without_model_code_needs_page_confirmation():
    title = "PHILIPS 1000 Watt 3 Jars Mixer Grinder (QuickCool Ventilation Technology, Black)"
    assert _bucket(title) == "unverified"


def test_sibling_models_are_rejected():
    assert _bucket("Philips HL7701/00 750-watt Juicer Mixer Grinder") == "rejected"
    assert _bucket("PHILIPS HL1000/00 500 Watt 3 Jars Mixer Grinder") == "rejected"


def test_numbered_generations_still_differ():
    decision = classify_store_candidate("Apple iPhone 16 128 GB", "Apple iPhone 17 128 GB", target_brand="Apple")
    assert decision.bucket == "rejected"


def test_homepages_and_listing_pages_are_not_candidates():
    assert not _is_candidate_shopping_url("https://www.philips.co.in/", "flipkart.com")
    assert not _is_candidate_shopping_url("https://www.reliancedigital.in/collection/philips-mixers", "flipkart.com")
    assert _is_candidate_shopping_url("https://www.croma.com/philips-mixer/p/306898", "flipkart.com")


def test_malformed_jsonld_still_yields_price_and_model_code():
    html = (
        '<script type="application/ld+json">{"@type": "Product", "name": "Mixer", '
        '"description": "The PHILIPS HL7713/02 Mixer Grinder", "offers": {"price": "4199.00"}}\n}</script>'
    )
    products = _lenient_jsonld(html)
    assert products[0]["offers"]["price"] == "4199.00"
    assert "hl7713" in _page_model_codes("Mixer", products)


def test_model_number_before_comma_is_not_read_as_product_type():
    title = "Philips HL7713/01,1000W PowerPro Motor Mixer Grinder, 3 Jars, Azure Blue"
    assert _bucket(title) in ("exact_match", "variant_mismatch")


def test_redirect_junk_hosts_are_not_candidates():
    assert not _is_candidate_shopping_url("http://go/v1/AbC123", "flipkart.com")


def test_short_model_only_title_matches_listings_that_add_the_product_noun():
    source = "Milton Duo DLX 1000"
    def bucket(title):
        return classify_store_candidate(source, title, target_brand="Milton", candidate_price=960.0).bucket

    assert bucket("Milton Duo DLX 1000 Thermosteel Water Bottle") != "rejected"
    assert bucket("Milton Duo DLX 500 Thermosteel Water Bottle") == "rejected"
    assert bucket("Lid for Milton Duo DLX 1000 Water Bottle") == "rejected"


def test_foreign_storefronts_are_not_candidates():
    assert not _is_candidate_shopping_url("https://www.amazon.ae/Milton-Bottle/dp/B0DT9GJHTD", "flipkart.com")
    assert not _is_candidate_shopping_url("https://www.amazon.com/dp/B0DT9GJHTD", "flipkart.com")
    assert _is_candidate_shopping_url("https://www.amazon.in/dp/B00JDACK3S", "flipkart.com")
