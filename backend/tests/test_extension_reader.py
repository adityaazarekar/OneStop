"""The extension's page reader on saved real store pages, in a real browser with every request blocked."""
import asyncio
import glob
import json
from pathlib import Path

import pytest

from app.fetch.stores import url_hash

ROOT = Path(__file__).resolve().parents[2]
READER = (ROOT / "shared" / "dom_extractor.js").read_text(encoding="utf-8")


async def _read_all(pages: list[tuple[str, str]]) -> list[dict]:
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        try:
            browser = await p.chromium.launch(channel="chromium", headless=True)
        except Exception as exc:
            pytest.skip(f"no Chromium here: {str(exc)[:80]}")
        ctx, slots = await browser.new_context(locale="en-IN"), asyncio.Semaphore(4)

        async def read(url: str, html: str) -> dict:
            async with slots:
                page = await ctx.new_page()

                async def offline(route):
                    if route.request.is_navigation_request() and route.request.url == url:
                        await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
                    else:
                        await route.abort()

                await page.route("**/*", offline)
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
                    await page.evaluate(READER)
                    return await page.evaluate("() => window.OneStopExtractDOM()")
                finally:
                    await page.close()

        try:
            return await asyncio.gather(*(read(u, h) for u, h in pages))
        finally:
            await browser.close()


def _saved_pages() -> list[dict]:
    truth = [json.loads(line) for line in (ROOT / "data" / "live_truth.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    for t in truth:
        files = sorted(glob.glob(f"{Path(__file__).parent}/fixtures/live_snapshots/{t['store']}/{url_hash(t['url'])[:16]}__*.html"))
        t["html"] = Path(files[-1]).read_text(encoding="utf-8", errors="ignore") if files else ""
    return [t for t in truth if t["html"]]


APP = """<html><head><title>x</title></head><body><nav>Offers from ₹49 on 1 kg packs</nav><h1>{title}</h1>
<div>{under}</div><section>Similar products 500 g ₹99</section></body></html>"""


@pytest.mark.asyncio
async def test_the_reader_on_real_pages():
    truth = _saved_pages()
    assert len(truth) >= 15
    made = [
        ("https://www.zepto.com/pn/tide-power-gel/pvid/1", APP.format(title="Tide Power Gel Liquid Detergent", under="<p>1 pack (2 kg)</p><p>MRP ₹300</p><p>₹241</p>")),
        ("https://www.zepto.com/pn/phone/pvid/2", APP.format(title="Vivo V80 FE 5G 8GB 128GB", under="<p>1 unit</p><p>₹42,999</p>")),
        ("https://www.amazon.in/dp/B0HTJCHN1X", APP.format(title="vivo V80 FE 5G (Canyon Red, 8GB RAM, 128GB Storage)", under="<div>Protection plan <span class='a-price-whole'>249</span></div>").replace("<h1>", "<h1 id='productTitle'>")),
        ("https://www.flipkart.com/x/p/itm1", APP.format(title="Some Product", under="<div>₹999</div><div>Seller</div><div>SVPeripherals</div><div>4.8</div>")),
    ]
    got = await _read_all([(t["url"], t["html"]) for t in truth] + made)
    pages, (tide, phone, no_price, flipkart) = got[:len(truth)], got[len(truth):]

    wrong = [(t["url"][:60], t["truth_price"], p["listed_price"]) for t, p in zip(truth, pages) if p["listed_price"] != float(t["truth_price"])]
    assert wrong == []
    assert [t["url"] for t, p in zip(truth, pages) if (p["variant_specs"].get("pack_size") or "").endswith("G")] == []  # "5G" is no weight
    for t, p in zip(truth, pages):
        if t.get("truth_seller"):
            assert p["seller_name"] == t["truth_seller"]
        if t["store"] in ("amazon_in", "flipkart"):
            assert p["seller_name"] and p["page_reviews"]["stars"] and p["page_reviews"]["count"] > 0 and p["page_reviews"]["reviews"]
        if t["store"] == "amazon_in":
            assert 96 <= sum(p["page_reviews"]["shares"].values()) <= 104 and all(r["verified"] in (True, False) for r in p["page_reviews"]["reviews"])

    assert tide["listed_price"] == 241 and tide["variant_specs"]["pack_size"] == "2 kg"
    assert phone["listed_price"] == 42999 and not phone["variant_specs"].get("pack_size")
    assert no_price["listed_price"] is None  # better no price than the price of a protection plan
    assert (flipkart["seller_name"], flipkart["seller_rating"]) == ("SVPeripherals", 4.8)
