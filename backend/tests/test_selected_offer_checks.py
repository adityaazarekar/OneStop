import pytest
from bs4 import BeautifulSoup

from app.services.universal_scraper import _selected_specs
from app.seller import reviews


def test_single_product_specs():
    soup = BeautifulSoup("<table><tr><th>RAM</th><td>16 GB</td></tr>"
                         "<tr><td>Display size</td><td>355.6 mm</td></tr></table>", "lxml")
    assert _selected_specs(soup, [{"color": "Gray"}]) == {
        "ram_gb": 16, "screen_size_inches": 14, "color": "gray",
    }
    assert _selected_specs(soup, [{}, {}]) == {}
    assert "ram_gb" not in _selected_specs(soup, [{"additionalProperty": {"name": "RAM", "value": "8GB"}}])


@pytest.mark.asyncio
async def test_no_model_keeps_real_excerpts(monkeypatch):
    from unittest.mock import AsyncMock
    parser = AsyncMock()
    parser.review_points.return_value = None
    monkeypatch.setattr("app.services.llm_parser.get_llm_parser", AsyncMock(return_value=parser))
    line = "The screen is easy to read in daylight."
    shop = reviews.StoreReviews(store="Example", url="https://example.com/p", stars=4, count=2,
                                reviews=[reviews.BuyerReview(text=line, stars=4)] * 2)
    result = await reviews.study([shop], "Laptop")
    assert [p.quote for p in result.excerpts] == [line]
    assert not result.good and not result.bad
