"""Reviews from saved real store pages, and the signs that make a rating less believable."""
import glob
import json

import pytest

from app.schemas.extraction import ReviewPoint, ReviewPoints
from app.seller import reviews as r

SHOTS = "tests/fixtures/live_snapshots/"


def _read(pattern, url="https://www.flipkart.com/x"):
    return r.read_reviews(open(glob.glob(SHOTS + pattern + ".html")[0], encoding="utf-8", errors="ignore").read(), url)


def test_ratings_on_real_pages():
    assert (_read("flipkart/57228*").stars, _read("flipkart/57228*").count) == (4.6, 250494)
    assert (_read("reliance_digital/e5f2*").stars, _read("reliance_digital/e5f2*").count) == (4.5, 526)
    croma = _read("croma/6647*")  # malformed structured data; its review "name" is the buyer's own name
    assert (croma.stars, croma.count, croma.reviews[0].title, croma.reviews[0].text) == (3.4, 79, "", "very delay")
    amazon = _read("amazon_in/d2cf*") or _read("amazon_in/7d4f*")
    assert amazon.stars and len(amazon.reviews) >= 8 and all(x.verified is not None for x in amazon.reviews)


@pytest.fixture
def says(monkeypatch):
    def use(answers):
        class Parser:
            async def review_points(self, title, texts):
                return ReviewPoints({str(i): [ReviewPoint(m=m, t=t, q=q) for m, t, q in a] for i, a in enumerate(answers, 1)})

        async def parser():
            return Parser()
        monkeypatch.setattr("app.services.llm_parser.get_llm_parser", parser)
    return use


def _store(stars, count, texts=(), shares=None, **k):
    return r.StoreReviews(store=k.pop("store", "Amazon"), url="u", stars=stars, count=count, shares=shares,
                          reviews=[r.BuyerReview(**{"stars": 5, "text": t, "verified": True, **k}) for t in texts])


@pytest.mark.asyncio
async def test_few_perfect_ratings_are_worth_less_than_many_good_ones(says):
    says([])
    few, many = await r.study([_store(5.0, 25)], "x"), await r.study([_store(4.4, 20_000)], "x")
    assert few.score < many.score and (await r.study([_store(5.0, 3)], "x")).score is None


@pytest.mark.asyncio
async def test_every_point_carries_the_buyers_words_and_trouble_with_the_order_is_kept_apart(says):
    says([[("-", "damaged item", "defective TV with dead pixels")], [("+", "picture", "picture quality is awesome"), ("+", "sound", "words nobody wrote")]])
    out = await r.study([_store(4.4, 612, ["I received a defective TV with dead pixels", "The picture quality is awesome"])], "TV")
    assert [(p.topic, p.quote) for p in out.good] == [("picture", "picture quality is awesome")] and out.bad == []
    assert [p.topic for p in out.seller_trouble] == ["damaged item"]


@pytest.mark.asyncio
async def test_signs_of_arranged_reviews(says):
    says([])
    same = await r.study([_store(4.9, 300, ["Best product ever must buy for everyone in family"] * 6, verified=False)], "x")
    normal = await r.study([_store(4.9, 300, [
        "Battery lasts two full days with normal use", "Fits well, though the strap felt stiff in the first week",
        "Bought it for my father and he reads his news on it", "Sound gets a little thin at full volume but I am happy",
        "Delivery took four days, box was fine", "Colour is darker than in the photo, quality is good"])], "x")
    assert len(same.doubts) == 2 and normal.doubts == [] and same.score < normal.score
    split = await r.study([_store(4.2, 400, shares={"5": 75, "4": 2, "3": 2, "2": 1, "1": 20})], "x")
    assert "love it or hate it" in split.doubts[0]


@pytest.mark.asyncio
async def test_reviews_of_another_size_and_shops_that_disagree_are_said(says):
    says([])
    out = await r.study([_store(4.4, 612, [f"text number {i} about the set" for i in range(4)], variant="Style Name: BRAVIA 3, Size: 65 inches"),
                         _store(3.4, 79, store="Croma")], "TV", size="75 inch")
    assert "4 of 4 reviews we read are for another size, not 75 inch" in out.notes
    assert "Shops disagree: 4.4 on Amazon, 3.4 on Croma" in out.notes
