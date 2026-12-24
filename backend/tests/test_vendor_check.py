"""Vendor checks on what Google really returned on 24 December 2026."""
from datetime import date

import pytest

from app.discovery.google import merchant_name, read_shopping, same_shop, sells_in_india
from app.schemas.extraction import VendorVoice, VendorVoices
from app.seller import vendor as v

TODAY = date(2026, 12, 24)
POORVIKA = [
    {"link": "https://www.mouthshut.com/product-reviews/poorvika-mobiles-pvt-ltd-reviews-1", "title": "POORVIKA MOBILES PVT LTD Reviews", "rating": 2.3, "ratingCount": 779,
     "snippet": "Very bad Dissatisfaction with customer service"},
    {"link": "https://www.trustpilot.com/review/www.poorvikamobile.com", "title": "Poorvika Reviews | Read Customer Service ...", "rating": 3, "ratingCount": 14},
    {"link": "https://www.ambitionbox.com/reviews/poorvika-mobiles-reviews", "title": "Poorvika Mobiles Reviews by 500+ Employees", "rating": 4, "ratingCount": 581},
    {"link": "https://www.justdial.com/Pondicherry/Poorvika-Mobiles", "title": "7093 Reviews for Poorvika Mobiles", "rating": 4.9, "ratingCount": 7093},
    {"link": "https://loox.io/s/EkZpQIDJv9", "title": "Poorvika Reviews", "rating": 4.7, "ratingCount": 23199},
]


def test_only_independent_review_sites_count():
    got = v.read_ratings(POORVIKA, "Poorvika", "poorvika.com")
    assert [(r.site, r.stars, r.count) for r in got] == [("MouthShut", 2.3, 779), ("Trustpilot", 3.0, 14)]


def test_a_rating_of_another_company_is_not_used():
    others = [
        {"link": "https://ca.trustpilot.com/review/m.mouthshut.com", "title": "Read Customer Service Reviews of m.mouthshut.com", "rating": 2.3, "ratingCount": 26},
        {"link": "https://www.trustpilot.com/review/montarello.com?page=4", "title": "Read Customer Service Reviews of montarello.com", "rating": 1.1, "ratingCount": 231},
        {"link": "https://www.google.com/goto?url=CAE", "title": "Read Customer Service Reviews of www.shoebacca.com", "rating": 1.8, "ratingCount": 1191},
    ]
    assert v.read_ratings(others, "Betterza", "betterza.co") == v.read_ratings(others, "Bacca Bucci", "baccabucci.com") == []


def test_a_rating_written_in_the_text_is_read():
    item = {"link": "https://tata-cliq.pissedconsumer.com/review.html", "title": "696 Tata CLiQ Reviews | tatacliq.com @ PissedConsumer",
            "snippet": "Tata CLiQ has 696 reviews and an average rating of 1.7. 100% of customers"}
    assert [(r.stars, r.count) for r in v.read_ratings([item], "Tata CLiQ", "tatacliq.com")] == [(1.7, 696)]


def _voices(monkeypatch, posts, answers):
    class Parser:
        async def vendor_voices(self, name, texts, about):
            return VendorVoices({str(i): VendorVoice(k=k, t=t, q=q) for i, (k, t, q) in enumerate(answers, 1)})

    async def parser():
        return Parser()

    monkeypatch.setattr("app.services.llm_parser.get_llm_parser", parser)
    return v.read_voices([{"link": link, "title": t, "snippet": s} for link, t, s in posts], "Dawntech Electronics", "")


@pytest.mark.asyncio
async def test_a_quote_must_be_in_the_post_and_a_story_counts_once(monkeypatch):
    got = await _voices(monkeypatch, [
        ("https://www.reddit.com/r/a/comments/1/x", "Scammed by Amazon and its seller Dawntech Electronics", "I found that the TV is a Chinese replica."),
        ("https://www.reddit.com/r/b/comments/2/x", "Scammed by Amazon and its seller Dawntech Electronics : r/b", "What can I do now?"),
        ("https://www.reddit.com/r/c/comments/3/y", "Dawntech Electronics delivery", "The set arrived late."),
        ("https://www.facebook.com/fb-answers/dawntech-electronics-reviews", "Dawntech Electronics Reviews", "Buyers warn about scams."),
    ], [("C", "fake or wrong item", "the TV is a Chinese replica"), ("C", "other", "Scammed by Amazon"), ("C", "delivery", "the box was empty")])
    assert [(x.quote, x.site) for x in got] == [("the TV is a Chinese replica", "Reddit")]  # cross-post, invented quote and machine-written page dropped


def _report(kind="store", ratings=(), complaints=(), praise=0, **k):
    names = {label: typical for label, typical, _ in v.REVIEW_SITES.values()}
    voices = [v.Voice(kind="complaint", quote=q, site="Reddit", url="u") for q in complaints] + [v.Voice(kind="praise", quote="all good", site="Reddit", url="u")] * praise
    return v.weigh(v.VendorReport(name="X", kind=kind, voices=voices, ratings=[v.Rating(site=s, stars=r, count=n, typical=names[s], url="u") for s, r, n in ratings]),
                   **{"since": date(2006, 1, 1), "rank": 60_000, "rank_known": True, "own": None, "today": TODAY, **k})


def test_a_store_is_compared_with_other_indian_stores_not_with_five_stars():
    better, worse = _report(ratings=[("MouthShut", 3.0, 206268)]), _report(ratings=[("MouthShut", 1.4, 7847)])
    assert better.parts["reviews"] > 60 > 50 > worse.parts["reviews"]
    assert better.verdict == "strong" and worse.verdict == "fair"  # long known, but unhappier buyers than elsewhere


def test_little_evidence_gives_no_score():
    r = _report(since=date(2023, 6, 1), rank=3_000_000)
    assert (r.verdict, r.score) == ("unknown", None) and "Few people visit this website" in r.bad
    assert _report(since=None, rank=None, rank_known=False).verdict == "unknown"
    app_only = _report(since=date(2023, 6, 1), rank=3_000_000, ratings=[("Google Play", 4.5, 3229)])
    assert (app_only.verdict, app_only.score) == ("unknown", None)
    brand = _report("seller", since=None, rank=None, rank_known=False, brand_owned=True)
    assert (brand.verdict, brand.headline) == ("fair", "The brand's own name")


def test_a_few_posts_cannot_condemn_a_seller_but_a_pattern_does():
    fake = ["sent me a fake phone", "this is a scam", "found it is a duplicate"]
    few = _report("seller", complaints=fake, since=date(2021, 1, 1), rank=None, rank_known=False)
    many = _report("seller", complaints=[*fake, "refund never came", "arrived damaged"] * 2, since=date(2018, 12, 21), rank=None, rank_known=False)
    assert few.verdict == "mixed" and many.verdict == "careful" and many.score < 40


def test_a_new_website_is_a_warning_whatever_else():
    r = _report(since=date(2026, 10, 1), rank=900_000, ratings=[("Trustpilot", 4.9, 60)])
    assert r.verdict == "careful" and any("months old" in b for b in r.bad)


def test_what_we_could_not_find_is_not_held_against_a_shop():
    nothing = {"gst": None, "phone": False, "email": False, "address": False, "returns": False}
    assert _report(own=nothing).parts == _report(own=None).parts
    assert _report(own={**nothing, "returns": True, "phone": True}).parts["openness"] == 40


@pytest.mark.parametrize("name,spoken", [
    ("Sony BRAVIA 3 K-75S30B", "Sony BRAVIA 3"), ("Philips HL7756/01 Mixer Grinder", "Philips HL7756 Mixer Grinder"),
    ("Puma Unisex-Adult Skyrocket Lite 2 Running Shoe", "Puma Skyrocket Lite 2 Running Shoe"), ("Sony WH-1000XM5", "Sony WH-1000XM5"),
])
def test_a_product_is_searched_by_the_name_people_use(name, spoken):
    assert v.spoken_name(name) == spoken


@pytest.mark.asyncio
async def test_owner_posts_about_the_next_model_are_left_out(monkeypatch):
    asked = []

    class Parser:
        async def product_card(self, _):
            return None

        async def vendor_voices(self, name, texts, about):
            asked.extend(texts)
            return None

    async def parser():
        return Parser()

    async def google(kind, query, **_):
        post = lambda n, t: {"link": f"https://www.reddit.com/r/tv/{n}", "title": t, "snippet": ""}  # noqa: E731
        return {"organic": [post(1, "Sony Bravia 3 eye strain"), post(2, "Sony Bravia 3 II uneven brightness"), post(3, "Sony Bravia 9 is great")]} if kind == "search" else {
            "shopping": [{"title": "Sony BRAVIA 3 Google TV", "rating": 4.4, "ratingCount": 3000}, {"title": "Sony Bravia 9", "rating": 4.9, "ratingCount": 9000}]}

    monkeypatch.setattr("app.services.llm_parser.get_llm_parser", parser)
    monkeypatch.setattr(v, "ask_google", google)
    got = await v.check_product("Sony BRAVIA 3 Series 189 cm (75 inches) Google TV K-75S30B (Black)", "Sony")
    assert [t.strip(". ") for t in asked] == ["Sony Bravia 3 eye strain"] and (got.rating, got.rating_count) == (4.4, 3000)


def test_merchants_in_google_shopping():
    answer = {"shopping": [
        {"source": "StarQuik", "title": "Yippee Magic Masala Noodles", "price": "₹58.20", "delivery": "Free delivery by Mon"},
        {"source": "Milkbasket Grocery App", "title": "Sunfeast Yippee Magic Masala Noodles", "price": "₹45"},
        {"source": "Milkbasket Grocery App", "title": "Sunfeast Yippee Magic Masala Noodles", "price": "₹114"},
        {"source": "desertcart.in", "title": "Sunfeast Yippee", "price": "₹0.85"}, {"source": "Desertcart.ae", "title": "x", "price": "₹9"},
        {"source": "goldfrieza.pl", "title": "x", "price": "₹1,73,918.09"}, {"source": "Tradeindia.com", "title": "x", "price": "₹9"},
    ]}
    assert [(m["merchant"], m["price"]) for m in read_shopping(answer)] == [("Milkbasket", 45.0), ("StarQuik", 58.2)]
    assert merchant_name("Lanleima - The Electronics hub") == "Lanleima"
    assert same_shop("KPN Fresh", "kpnfresh.com") and same_shop("AJIO.com", "ajio.com") and not same_shop("Croma", "cred.club")
    assert not same_shop("Circle HQ", "hq.com") and sells_in_india("mymec.in") and not sells_in_india("desertcart.com.sa")


SELLER = "Clicktech Retail Private Ltd"
FEEDBACK = [
    {"link": "https://techenclave.com/t/new-scam-amazon-seller-using-clicktech-retails-name/270336", "title": "New Scam Amazon seller using Clicktech Retail's name",
     "snippet": "97% positive in the last 12 months (67 ratings)"},
    {"link": "https://www.amazon.in/b?ie=UTF8&node=27943762031&me=AJ6SIZC8YQDZX", "title": SELLER,
     "snippet": "Share this ... 62% positive in the last 12 months (79436 ratings) 62% positive in the last 12 months (79436 ratings) ..."},
    {"link": "https://www.amazon.in/b?me=A1WYWER0W24N8S", "title": "Cocoblu Retail", "snippet": "91% positive in the last 12 months (95320 ratings)"},
]


def test_a_sellers_own_numbers_come_from_its_own_page_only():
    f = v.read_feedback(FEEDBACK, SELLER, "amazon_in")
    assert (f.percent, f.count) == (62, 79436)
    small = [{"link": "https://www.sellerratings.com/amazon/india/gold-enterprise", "title": "Gold Enterprise on Amazon.in Marketplace",
              "snippet": "4.8 out of 5. They are a Top 1000 Amazon.in seller, ranked 948th overall."}]
    g = v.read_feedback(small, "Gold Enterprise", "amazon_in")
    assert (g.stars, g.size) == (4.8, "among the top 1000 sellers")
    assert v.read_feedback(FEEDBACK, "Unknown Traders", "amazon_in") is None


def test_thousands_of_orders_weigh_more_than_a_few_posts():
    def seller(percent, complaints, praise=0):
        r = v.VendorReport(name="S", kind="seller", feedback=v.Feedback(market="Amazon", percent=percent, count=50_000),
                           voices=[v.Voice(kind="complaint", quote="late", site="Reddit", url="u")] * complaints + [v.Voice(kind="praise", quote="good", site="Reddit", url="u")] * praise)
        return v.weigh(r, since=date(2019, 1, 1), rank=None, rank_known=False, own=None, today=TODAY)
    assert seller(54, 0).verdict == "careful" and seller(62, 3).verdict == "careful"
    assert seller(91, 7, 3).verdict in ("fair", "strong") and seller(97, 1, 1).verdict in ("fair", "strong")
    assert "so 38 of every 100 did not" in seller(62, 0).bad[0]
