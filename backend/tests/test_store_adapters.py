"""Offline fixture tests for Task 2 multi-query store adapters & explicit terminal statuses."""
from __future__ import annotations

import asyncio
import json

import pytest

from app.discovery import store_adapters as sa
from app.schemas.extraction import ClientPayload

ONEPLUS_13S = ClientPayload(
    retailer="amazon_in",
    url="https://www.amazon.in/dp/B0HHRM5FW8",
    title="OnePlus 13s | Snapdragon® 8 Elite | Smarter with OnePlus AI | Lifetime Display Warranty | 16GB+512GB | Green Silk",
    brand="OnePlus",
    sku="B0HHRM5FW8",
    listed_price=67997.0,
    pincode="411027",
    in_stock=True,
    variant_specs={"ram_gb": 16, "storage_gb": 512},
)

FLIPKART_INITIAL_STATE_FIXTURE = (
    "<html><head></head><body><script>window.__INITIAL_STATE__ = "
    + json.dumps(
        {
            "pageDataV4": {
                "page": {
                    "data": {
                        "10003": [
                            {
                                "widget": {
                                    "data": {
                                        "products": [
                                            {
                                                "productInfo": {
                                                    "value": {
                                                        "id": "ITM1",
                                                        "titles": {
                                                            "title": "OnePlus 13s 5G (Green Silk, 512 GB)",
                                                            "newSubtitle": "16 GB RAM",
                                                            "superTitle": "OnePlus",
                                                        },
                                                        "pricing": {
                                                            "finalPrice": {"value": 67999},
                                                            "mrp": {"value": 72999},
                                                        },
                                                        "availability": {"displayState": "IN_STOCK"},
                                                        "keySpecs": ["16 GB RAM | 512 GB ROM"],
                                                        "smartUrl": "http://dl.flipkart.com/dl/oneplus-13s-5g-green-silk-512-gb/p/itmb6d10cf953b5d?pid=MOBHCTQTES4SHKGW&otracker=search",
                                                    }
                                                }
                                            },
                                            {
                                                "productInfo": {
                                                    "value": {
                                                        "id": "ITM2",
                                                        "titles": {
                                                            "title": "OnePlus 13s 5G (Black Velvet, 256 GB)",
                                                            "newSubtitle": "12 GB RAM",
                                                        },
                                                        "pricing": {
                                                            "finalPrice": {"value": 54999},
                                                            "mrp": {"value": 57999},
                                                        },
                                                        "availability": {"displayState": "OUT_OF_STOCK"},
                                                        "baseUrl": "/oneplus-13s-5g-black-velvet-256-gb/p/itmb6d10cf953b5d?pid=MOBHCTQTGUGEJHMG",
                                                    }
                                                }
                                            },
                                        ]
                                    }
                                }
                            }
                        ]
                    }
                }
            }
        }
    )
    + ";</script></body></html>"
)

AMAZON_SEARCH_HTML_FIXTURE = """
<html><body>
  <div data-component-type="s-search-result" data-asin="B0HHRM5FW8">
    <h2><span>OnePlus 13s | 16GB+512GB | Green Silk</span></h2>
    <span class="a-price"><span class="a-offscreen">₹67,997</span></span>
    <span class="a-price a-text-price"><span class="a-offscreen">₹72,999</span></span>
    <span aria-label="FREE delivery Mon, 22 Dec">FREE delivery Mon, 22 Dec</span>
  </div>
</body></html>
"""

POORVIKA_NEXT_DATA_FIXTURE = (
    '<html><body><script id="__NEXT_DATA__" type="application/json">'
    + json.dumps(
        {
            "props": {
                "pageProps": {
                    "data": {
                        "results": [
                            {
                                "hits": [
                                    {
                                        "document": {
                                            "name": "OnePlus 13s 5G ( Black Velvet, 12GB-512GB )",
                                            "brand_name": "OnePlus",
                                            "special_price": 59999,
                                            "price": 62999,
                                            "slug": "oneplus-13s-5g-black-velvet-512gb-12gb-ram",
                                            "availability": "In Stock",
                                            "sellable": 1,
                                            "item_code": "49838",
                                            "color": "Black Velvet",
                                        }
                                    }
                                ]
                            }
                        ]
                    }
                }
            }
        }
    )
    + "</script></body></html>"
)

VIJAYSALES_UNBXD_FIXTURE = {
    "response": {
        "products": [
            {
                "title": "OnePlus 13s 5G (12GB RAM, 256GB Storage) Green Silk",
                "offerPrice": 54999,
                "mrp": 57999,
                "productUrl": "/p/P259000/259001/oneplus-13s-5g-green-silk",
                "sku": "259001",
                "brand": ["OnePlus"],
                "colorExact": "Green Silk",
                "warrantyTitle": "1 Year Manufacturer Warranty",
                "availability": "true",
            }
        ]
    }
}

SHOPIFY_SUGGEST_FIXTURE = {
    "resources": {
        "results": {
            "products": [
                {
                    "id": 99112233,
                    "title": "OnePlus 13s (CPH2723) Dual SIM International Model Factory Unlocked - 5G",
                    "url": "/products/oneplus-13s-cph2723-dual-sim-international-model-factory-unlocked-5g?_pos=1",
                    "price": "58999.00",
                    "available": True,
                    "vendor": "OnePlus",
                }
            ]
        }
    }
}

TATACLIQ_SERP_FIXTURE = {
    "searchresult": [
        {
            "productId": "MP000000025001",
            "productname": "OnePlus 13s 5G (16 GB RAM, 512 GB, Green Silk)",
            "brandname": "OnePlus",
            "webURL": "/oneplus-13s-5g-green-silk/p-mp000000025001",
            "inStockFlag": True,
            "price": {
                "sellingPrice": {"doubleValue": 67997.0},
                "mrpPrice": {"doubleValue": 72999.0},
            },
        }
    ]
}

SNAPDEAL_HTML_FIXTURE = """
<html><body>
  <div class="product-tuple-listing">
    <a class="dp-widget-link" href="https://www.snapdeal.com/product/oneplus-13s/654321">
      <p class="product-title">OnePlus 13s 5G (12GB, 256GB) Green Silk</p>
      <span class="product-price" data-price="54990">Rs. 54,990</span>
    </a>
  </div>
</body></html>
"""


def test_build_query_bundle_generates_concise_multi_queries():
    qb = sa.build_query_bundle(ONEPLUS_13S)
    queries = qb.ordered_queries()
    assert qb.brand == "OnePlus"
    assert qb.core_model == "OnePlus 13s"
    assert "16GB" in qb.full_variant and "512GB" in qb.full_variant and "Green Silk" in qb.full_variant
    assert all("Lifetime Display Warranty" not in q for q in queries)
    assert all("Smarter with OnePlus AI" not in q for q in queries)
    # Amazon-local ASIN B0HHRM5FW8 must not pollute cross-store identifier queries
    assert all("B0HHRM5FW8" not in q for q in queries)
    assert len(queries) >= 2


def test_parse_flipkart_initial_state_extracts_in_stock_and_oos_variants():
    hits = sa.parse_flipkart_search_html(FLIPKART_INITIAL_STATE_FIXTURE, "411027")
    assert len(hits) == 2
    p0, p1 = hits[0]["_payload"], hits[1]["_payload"]
    assert p0.retailer == "flipkart"
    assert p0.listed_price == 67999.0 and p0.mrp == 72999.0 and p0.in_stock is True
    assert p0.sku == "MOBHCTQTES4SHKGW"
    assert p0.url.startswith("https://www.flipkart.com/oneplus-13s-5g-green-silk-512-gb/p/")
    assert p1.listed_price == 54999.0 and p1.in_stock is False


def test_parse_amazon_search_html_extracts_price_mrp_and_delivery():
    hits = sa.parse_amazon_search_html(AMAZON_SEARCH_HTML_FIXTURE, "411027")
    assert len(hits) == 1
    p = hits[0]["_payload"]
    assert (p.sku, p.listed_price, p.mrp) == ("B0HHRM5FW8", 67997.0, 72999.0)
    assert p.delivery_estimate == "FREE delivery Mon, 22 Dec"


def test_parse_poorvika_vijaysales_shopify_tatacliq_snapdeal():
    pv = sa.parse_poorvika_next_data(POORVIKA_NEXT_DATA_FIXTURE, "411027")
    assert len(pv) == 1 and pv[0]["_payload"].listed_price == 59999.0
    assert pv[0]["_payload"].url == "https://www.poorvika.com/oneplus-13s-5g-black-velvet-512gb-12gb-ram/p"

    vs = sa.parse_vijaysales_unbxd_json(VIJAYSALES_UNBXD_FIXTURE, "411027")
    assert len(vs) == 1 and vs[0]["_payload"].listed_price == 54999.0
    assert vs[0]["_payload"].variant_specs.get("warranty") == "1 Year Manufacturer Warranty"

    sh = sa.parse_shopify_suggest_json(SHOPIFY_SUGGEST_FIXTURE, "https://swiftronicsinc.com", "411027")
    assert len(sh) == 1 and sh[0]["_payload"].listed_price == 58999.0

    # Non-INR Shopify storefront (e.g. CAD from swiftronicsinc.com) must NEVER display raw foreign number as ₹
    sh_fx = sa.parse_shopify_suggest_json(SHOPIFY_SUGGEST_FIXTURE, "https://swiftronicsinc.com", "411027", is_inr_confirmed=False)
    assert len(sh_fx) == 1 and sh_fx[0]["_payload"].listed_price is None
    assert sh_fx[0]["_payload"].variant_specs["price_unconfirmed"] is True

    tc = sa.parse_tatacliq_serp_json(TATACLIQ_SERP_FIXTURE, "411027")
    assert len(tc) == 1 and tc[0]["_payload"].listed_price == 67997.0

    sd = sa.parse_snapdeal_search_html(SNAPDEAL_HTML_FIXTURE, "411027")
    assert len(sd) == 1 and sd[0]["_payload"].listed_price == 54990.0


@pytest.mark.parametrize(
    "status_code, err, expected_status, expected_retry",
    [
        (403, "http_403", "BLOCKED", True),
        (200, "challenge_detected", "BLOCKED", True),
        (-1, "robots_disallowed", "BLOCKED", False),
        (0, "timeout", "TIMEOUT", True),
        (502, "network:ConnectError", "PARSE_ERROR", True),
        (200, "", "NOT_LISTED", False),
    ],
)
def test_adapter_explicit_terminal_statuses_never_silent_empty(
    monkeypatch, status_code, err, expected_status, expected_retry
):
    async def fake_http_get(url, **kw):
        return status_code, "<html></html>", err

    monkeypatch.setattr(sa, "_http_get", fake_http_get)
    outcome = asyncio.run(sa.PoorvikaAdapter().search("OnePlus 13s", "411027"))
    assert outcome.status == expected_status
    assert outcome.retryable is expected_retry
    assert outcome.reason


def test_jiomart_without_pincode_returns_not_deliverable_to_pincode():
    outcome = asyncio.run(sa.JioMartAdapter().search("OnePlus 13s", None))
    assert outcome.status == "NOT_DELIVERABLE_TO_PINCODE"


def test_official_brand_store_configurator_emits_unconfirmed_listing(monkeypatch):
    async def fake_http_get(url, **kw):
        return 200, "<html><head><title>Buy OnePlus 13s Online - OnePlus (India)</title></head><body></body></html>", ""

    async def fake_extract(url, **kw):
        return None, "extraction_failed"

    monkeypatch.setattr(sa, "_http_get", fake_http_get)
    monkeypatch.setattr(sa, "extract_from_url", fake_extract)
    outcome = asyncio.run(sa.OfficialBrandStoreAdapter("OnePlus").search(sa.build_query_bundle(ONEPLUS_13S), "411027"))
    assert outcome.status == "FOUND_CLOSE"
    assert len(outcome.hits) == 1
    p = outcome.hits[0]["_payload"]
    assert p.url == "https://www.oneplus.in/oneplus-13s"
    assert p.variant_specs["price_unconfirmed"] is True
