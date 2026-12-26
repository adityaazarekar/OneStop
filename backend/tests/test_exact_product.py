"""The right product and nothing else. Titles and spec tables are copied from the stores (December 2026)."""
import pytest

from app.discovery.store_adapters import active_direct_adapters, build_query_bundle
from app.matching.live_gate import gate_live_candidate
from app.matching.model_codes import codes_from_short_form, lenses, page_model, relation, size_first_codes
from app.schemas.extraction import ClientPayload, ListingVerdicts, ProductCard
from app.services import shopping_discovery as sd
from app.services.product_matcher import classify_store_candidate, extract_variant_specs_from_title

TV = "Sony BRAVIA 3 Series 189 cm (75 inches) 4K Ultra HD AI Smart LED Google TV K-75S30B (Black)"


def _page(title, price, url="https://www.croma.com/x/p/1", **specs):
    return ClientPayload(retailer="croma", url=url, title=title, brand=specs.pop("brand", "Sony"), listed_price=price,
                         variant_specs={**extract_variant_specs_from_title(title), **specs})


def _bucket(source, cand):
    d = classify_store_candidate(source.title, cand.title, target_brand=source.brand, target_specs=source.variant_specs,
                                 candidate_specs=cand.variant_specs, candidate_price=cand.listed_price,
                                 reference_median_price=source.listed_price, retailer_key=cand.retailer)
    if not d.accepted:
        return "rejected", []
    g = gate_live_candidate(source, cand, legacy_bucket=d.bucket, legacy_badges=d.variant_diff_badges)
    return g.bucket, g.badges


@pytest.mark.parametrize("text,codes", [
    (TV, {"75s30b"}), ("LG LED TV 55NU870BPLA", {"55nu870bpla"}), ("SONY Bravia 189.3 cm (75 inch) Android TV (KD-75X80K)", {"75x80k"}),
    ("Redmi Note 15 (8GB+256GB) 5000mAh 33W", set()), ("Salt 2x500g 2in1, 12V7Ah", set()),
])
def test_television_numbers(text, codes):
    assert size_first_codes(text) == codes


def test_same_twin_and_other_numbers():
    assert relation({"75s30b"}, {"k75s30b"}) == relation({"55nu870bpla"}, {"55nu870"}) == "same"
    assert relation({"75s30b"}, {"75s30"}) == "twin"
    assert relation({"75s30b"}, {"75xr35m2"}) == relation({"75s30b"}, {"75x80k"}) == "different"
    assert relation({"75s30b"}, set()) is None
    assert codes_from_short_form({"75s30b"}, "Sony Bravia 3 Google TV, S30 ( 75 inch )", 75.0) == {"75s30"}
    assert codes_from_short_form({"75s30b"}, "Sony Bravia 3 Google TV, S30 ( 85 inch )", 85.0) == set()


@pytest.mark.parametrize("html,number", [
    ("<li><h4>Model Number</h4></li><li class='d'>K-75S30 </li>", "K-75S30"),
    ('<div class="a">Model Name</div><div style="x">55NU870BPLA</div>', "55NU870BPLA"),
    ('"featureValues":[{"value":"K-75S30"}],"name":"Model Number"', "K-75S30"),
    ("<p>Model Name</p><p>Smart TV</p>", None),
])
def test_model_number_in_the_specification_table(html, number):
    assert page_model(html) == number


def test_only_the_same_television_or_its_twin():
    source = _page(TV, 124990, url="https://www.amazon.in/dp/B0D3DVC6FF", color="Black", size="75 inches")
    twin = "Model: K-75S30 (you picked K-75S30B)"
    assert _bucket(source, _page("Sony Bravia 3 4K Ultra HD Smart LED Google TV, S30 ( 75 inch )", 151990)) == ("variant_mismatch", [twin])
    assert _bucket(source, _page("SONY BRAVIA 3 190 cm (75 inch) 2 Star LCD 4K Ultra HD Smart Android TV", 159990, page_model="K-75S30"))[1] == [twin]
    for other in ("Sony Bravia 3 II 4K Ultra HD Smart LED Google TV K-85XR35 M2 ( 85 inch )", "SONY Bravia 189.3 cm (75 inch) Android TV (KD-75X80K)"):
        assert _bucket(source, _page(other, 109990))[0] == "rejected"


def test_another_screen_size_is_another_television():
    def quote(badge):
        return sd.CompetitorQuote(retailer="vijaysales", url="https://www.vijaysales.com/p/1", title="Sony Bravia 3 II 55 inch", listed_price=86900,
                                  store_bucket="variant_mismatch", variant_diff_badges=[badge])
    assert sd._other_screen(quote("55 inch instead of 75 inch"))
    assert not sd._other_screen(quote("15.6 inch instead of 14 inch"))  # laptops come in sizes
    assert not sd._other_screen(quote("Model: K-75S30 (you picked K-75S30B)"))


def test_the_stated_number_outranks_the_words_around_it():
    source = _page("LG 139 cms (55 inches) Nano 4K Ultra HD AI Smart webOS LED TV 55NU870BPLA", 44990, brand="LG", storage_gb=8)
    found = _page("LG 139 cm (55 inch) Ultra HD (4K) LED Smart WebOS TV 2026 Edition, HDR10 Pro, Gen9, with Magic Remote", 42598,
                  brand="LG", page_model="55NU870BPLA")
    assert _bucket(source, found) == ("exact_match", [])


@pytest.mark.parametrize("title,accessory", [
    ("Apple Watch Series 11 GPS 46mm Jet Black Aluminium Case with Black Sport Band - M/L", False),
    ("OnePlus Nord Buds 2r True Wireless Earbuds with Mic, 12.4mm Drivers, 38hrs with Charging Case", False),
    ("Sony Bravia 75 inch Google TV with Magic Remote", False), ("Spigen Tough Armor Case for iPhone 16 Pro", True),
    ("Tempered Glass for Samsung Galaxy S24, Pack of 2", True), ("Silicone Strap, compatible with Apple Watch", True),
])
def test_what_is_an_accessory(title, accessory):
    assert bool(extract_variant_specs_from_title(title).get("is_accessory")) is accessory


@pytest.mark.asyncio
async def test_a_misread_price_does_not_hide_every_honest_shop(monkeypatch):
    source = ClientPayload(retailer="amazon_in", url="https://www.amazon.in/dp/B0HT", title="vivo V80 FE 5G (Canyon Red, 8GB RAM, 128GB Storage)", brand="Vivo",
                           listed_price=249, variant_specs={"color": "Canyon Red", "ram_gb": 8, "storage_gb": 128})
    leads = [{"merchant": m, "title": "vivo V80 FE 5G Canyon Red 8GB 128GB", "price": p, "url": "https://www.google.com/x", "delivery": None}
             for m, p in (("Darling Retail", 42999.0), ("Poorvika", 42999.0), ("Anmol Mobiles", 43500.0), ("Case Shop", 299.0))]
    monkeypatch.setattr(sd, "read_shopping", lambda _: leads)

    async def nothing(*_, **__):
        return []

    monkeypatch.setattr(sd, "_query_searxng", nothing)
    res = await sd.discover_stores(source)
    assert sorted(q.listed_price for q in res.quotes) == [42999.0, 42999.0, 43500.0]


def test_one_colour_in_two_spellings():
    from app.matching.variant_comparison import same_colour
    assert same_colour("Moody Gray-Slate Sky-Black-Silver", "Moody Grey")
    assert not same_colour("Moody Gray-Slate Sky-Black-Silver", "Black")
    assert same_colour("Black", "Jet Black", "Apple Watch Series 11 46mm Jet Black Aluminium Case")
    assert same_colour("Moody Gray-Slate Sky", "Grey", their_title="Puma Skyrocket Lite 2 Moody Grey Running Shoes")
    assert not same_colour("Black", "Titanium Black", "vivo X500 (Black)")
    watch = "Apple Watch Series 11 GPS 46mm Jet Black Aluminium Case Black Sport Band - M/L"
    source = _page(watch, 35000, brand="Apple", color="Black")
    assert not any("olour" in b or "instead" in b for b in _bucket(source, _page(watch, 49900, brand="Apple", color="Jet Black"))[1])


def test_a_camera_without_the_lens_is_not_the_kit():
    kit = _page("Nikon D7500 20.9MP Digital SLR Camera (Black) with AF-S DX NIKKOR 18-140mm f/3.5-5.6G ED VR Lens", 79990, brand="Nikon", color="Black")
    croma = _page("Nikon D7500 20.9MP DSLR Camera (18-140 mm Lens, 23.5 x 15.7 mm Sensor, Black)", 79990, brand="Nikon", color="Black")
    body = _page("NIKON D7500 DSLR Camera Body Only (Black)", 71950, brand="Nikon", color="Black")
    unsaid = _page("NIKON D7500 DSLR Camera (Black)", 71950, brand="Nikon", color="Black")
    assert _bucket(kit, croma) == ("exact_match", [])
    assert _bucket(kit, body) == ("variant_mismatch", ["Lens: body only (you picked 18-140 mm)"])
    assert _bucket(kit, unsaid) == ("unverified", ["Lens not confirmed (you picked 18-140 mm)"])


@pytest.mark.parametrize("title,found", [
    ("Sony ILCE-6100X |APS-C Mirrorless| with SELP1650 (Ver 2) Power Zoom Lens", "16-50 mm"),
    ("SONY Alpha 6100Y Mirrorless Camera Body With 16-50mm & 55-210mm", "16-50 + 55-210 mm"),
    ("Canon EF 50mm f/1.8 STM Lens", "50 mm"),
    ("vivo X500 5G (12GB RAM, 256GB, 50 MP Camera)", None), ("Boat Headphones 40mm drivers", None),
])
def test_lenses_in_a_title(title, found):
    assert lenses(title) == found


def test_food_has_no_colour_or_garment_size():
    source = _page("Tata Tea Gold", 433, brand="Tata Tea", volume="1000g", shelf="grocery")
    assert _bucket(source, _page("Tata Tea Gold | Rich Chai | Black Tea | 1 kg", 432, brand="Tata Tea"))[0] == "exact_match"
    assert _bucket(source, _page("Tata Tea Gold | Rich Chai | Black Tea | 250 g", 140, brand="Tata Tea"))[0] == "variant_mismatch"


def test_apertures_and_radio_bands_are_not_weights():
    assert "volume" not in extract_variant_specs_from_title("Nikkor 18-140mm f/3.5-5.6G ED VR Lens")
    assert "volume" not in extract_variant_specs_from_title("ASUS Vivobook Go 14, 8GB RAM, 512GB SSD, 14 inch, 1.38 kg")
    laptop = 'ASUS Vivobook Go 14 (2026),AMD Ryzen 3 30,8GB RAM,512GB SSD,FHD,14" (35.56 cm),Win 11,Cool Silver'
    source, heavier = _page(laptop, 42990, brand="ASUS"), _page(laptop.replace("Cool", "1.38 kg,Cool"), 47500, brand="ASUS")
    assert _bucket(source, heavier) == ("exact_match", [])
    assert extract_variant_specs_from_title("LG 7 Kg Washing Machine")["volume"] == "7000g"
    assert "volume" not in extract_variant_specs_from_title("Keyboard 2.4G + Bluetooth")


def test_search_words_name_the_product():
    chicken = ClientPayload(retailer="zepto", url="https://www.zepto.com/pn/x/pvid/1", brand="Licious", listed_price=205,
                            title="Licious Chicken (Skinless) - Curry Cut (Large)", variant_specs={"volume": "450g"})
    qb = build_query_bundle(chicken)
    assert "Curry Cut" in qb.core_model and qb.category == "grocery"
    assert not {"croma", "poorvika", "vijaysales", "reliance_digital"} & {a.store_id for a in active_direct_adapters(qb)}
    assert build_query_bundle(ClientPayload(retailer="amazon_in", url="u", title=TV, brand="Sony")).identifiers == ("Sony K-75S30B",)
    assert build_query_bundle(chicken, ProductCard(search_name="Licious Chicken Curry Cut", category="grocery")).core_model == "Licious Chicken Curry Cut"


@pytest.mark.parametrize("url,snippet,price", [
    ("https://www.zepto.com/pn/a", "Buy Licious Curry Cut by Licious at ₹205 on Zepto. MRP ₹225", 205),
    ("https://instamart.in/p/a", "(450 g) online at Rs. 215 near me", 215),
    ("https://blinkit.com/prn/a", "14 mins 10% OFF ₹402 MRP ₹450", None),  # another pack's price
    ("https://www.licious.in/a", "Serves 4 ₹229 ₹244", 229),
])
def test_price_in_a_google_result(url, snippet, price):
    found = sd.google_price(url, snippet)
    assert (found and float(found)) == price


def test_a_combo_behind_a_cut_title_is_named_in_full():
    snippet = "Order Licious Curry Cut (Large Pieces) - Skinless 450g & Licious Protein Eggs 12Pieces (1 Combo) online at Rs. 400 near me."
    assert sd.full_title("Licious Curry Cut (Large Pieces) - Skinless 450g ...", snippet) == \
        "Licious Curry Cut (Large Pieces) - Skinless 450g & Licious Protein Eggs 12Pieces (1 Combo)"
    assert sd.full_title("Tata Tea Gold 1 kg", snippet) == "Tata Tea Gold 1 kg"
    assert sd.other_pack("Chicken Curry Cut Large - Large Pack", "Licious Curry Cut (Large)") == "large pack"
    assert sd.other_pack("Curry Cut (Large) pack of 1", "Licious Curry Cut (Large)") is None
    assert sd.google_title("Good Morning Bed Bug Killer Spray - Buy at ₹162") == "Good Morning Bed Bug Killer Spray"
    own_shop = {"url": "https://www.licious.in/p/1", "title": "Chicken Curry Cut 500 g"}
    assert sd._listing_line(own_shop, "Licious") == "Licious Chicken Curry Cut 500 g"
    assert sd.full_title("Something else entirely ...", snippet) == "Something else entirely ..."


@pytest.mark.asyncio
async def test_a_wrong_product_is_never_opened_or_shown(monkeypatch):
    source = ClientPayload(retailer="amazon_in", url="https://www.amazon.in/dp/B0A", title="Tata Tea Gold 1 kg", brand="Tata Tea", listed_price=433)
    hits = [{"url": f"https://www.{d}/p/{i}", "title": t, "snippet": "", "source": "serper", "price_hint": 433} for i, (d, t) in enumerate(
        [("flipkart.com", "Tata Tea Chakra Gold 1 kg"), ("flipkart.com", "Tata Tea Gold 1 kg"), ("jiomart.com", "Maharaja Gold Tea 1 kg"),
         ("zepto.com", "Buy Tata Tea Gold 1 kg Online")])]
    opened, asked = [], []

    class Parser:
        async def product_card(self, _):
            return ProductCard(category="grocery")

        async def judge_listings(self, product, listings):
            asked.extend(listings)
            return ListingVerdicts({str(i): "X" if "Chakra" in t else "S" for i, t in enumerate(listings, 1)})

    async def parser():
        return Parser()

    async def google(*_, **__):
        return hits

    async def page(url, **_):
        opened.append(url)
        return ClientPayload(retailer="flipkart", url=url, title="Tata Tea Gold 1 kg", brand="Tata Tea", listed_price=440), "tier1_http"

    monkeypatch.setattr(sd, "get_llm_parser", parser)
    monkeypatch.setattr(sd, "_query_serper_organic", google)
    monkeypatch.setattr(sd, "_extract_store_page", page)
    res = await sd.discover_stores(source)
    assert opened == ["https://www.flipkart.com/p/1"]  # one page; delivery apps are never opened
    assert not any("Maharaja" in t for t in asked)  # another maker needs no judge
    got = {q.retailer: (q.store_bucket, q.listed_price, q.price_source) for q in res.quotes}
    assert got["flipkart"] == ("exact_match", 440, None)
    assert next(v for k, v in got.items() if "zepto" in k) == ("unverified", 433, "google")  # shown, cannot win
    assert len(got) == 2


def test_a_pack_size_beside_the_title_is_remembered():
    from app.api.v1.routes import _remember_page
    page = ClientPayload(retailer="zepto", url="https://www.zepto.com/pn/x", title="Tide Power Gel", variant_specs={"pack_size": "2 kg"})
    assert _remember_page({}, page)["volume"] == "2000g"
