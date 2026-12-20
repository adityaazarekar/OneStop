# Store audit: OnePlus 13s 16GB+512GB Green Silk (Amazon.in, Rs 67,997, pincode 411027)

Run: 2026-12-20 17:28 local. Script: `scripts/store_audit.py`. No app code was changed.

## Executive Diagnosis (Working vs Broken vs Missing)

### 1. Stores that currently work
- **Amazon.in (current tab / source PDP):** Works via extension DOM extraction (`₹67,997`), though `#mir-layout-DELIVERY_BLOCK` delivery estimate (`"In 2 days, 22 Dec"`) is not extracted and raw bank offer strings duplicate DOM nodes without structured parsing. Direct HTTP search (`https://www.amazon.in/s?k=oneplus+13s`) also succeeds (`HTTP 200`, `1,211ms`, 224 product links).
- **ONDC Bajaj Finserv Markets (`ondc.bajajfinservmarkets.in`):** Found via Serper organic (`₹79,975`, `in_stock=False`, bucketed `lesser_known_store`). Confusingly rendered in extension with price next to `"Out of stock"`.

### 2. Stores present in code/leads that are broken or silently dropped (with exact root cause)
- **Reliance Digital (`reliancedigital.in`) — BROKEN AT MATCHER:** Direct `store_search.py` (`window.__INITIAL_STATE__`) succeeded in `949ms` (`HTTP 200`) and returned real OnePlus 13s listings (`12GB/256GB Black Velvet`, `12GB/512GB Green Silk`, `12GB/512GB Black Velvet`, `12GB/256GB Pink Satin`) with live prices. **Dropped as `not_same_model`** because `product_identity.py` leaked tokens after `|` in Amazon's title (`"Snapdragon 8"` -> `"8"` in `_extract_core_alphanumeric_model_codes` and `"snapdragon"` in `different_product_line`) and induced `target.product_type="13s"` vs `candidate.product_type="mobile phone"`.
- **Flipkart (`flipkart.com`) — BROKEN AT FILTER + NO DIRECT SEARCH:** Direct HTTP probe to `https://www.flipkart.com/search?q=oneplus+13s` succeeded in `590ms` (`HTTP 200`, 39 `13s` links, `initial_state` + `jsonld`), **but Flipkart is not wired into `store_search.py`**. Both SearXNG and Serper found `flipkart.com/oneplus-13s-5g-green-silk-256-gb/p/itmb6d10cf953b5d`, and **`title_conflicts()` falsely rejected it** (`different_product_line`: `"snapdragon vs storage"`).
- **JioMart (`jiomart.com`) — BROKEN AT QUERY/RANKING:** Direct Fynd API (`store_search.py`) returned `HTTP 200`, but querying plain `"OnePlus 13s"` with `page_size=12` returned 12 `Casotec` back covers (`correctly rejected as accessories`), pushing JioMart's actual phone listing (`OnePlus 13s 5G 512 GB, 12 GB RAM, Green Silk`) past slot 12.
- **OnePlus India (`oneplus.in`) — BROKEN AT PDP EXTRACTOR + BUCKET DROP:** `/search?q=...` is disallowed by `oneplus.in/robots.txt` (`NOT_PERMITTED` — respected). SearXNG found `https://www.oneplus.in/oneplus-13s` (`"Buy OnePlus 13s Online"`), which passed lead filters, **but `extract_from_url` returned `no_price`** (variant configurator page) and `discover_stores` drops `unverified` / unpriced configurator pages instead of showing `"Storage and colour not confirmed on this page"` (`View price`).
- **Digihaat (`digihaat.in`, NOT `digihaat.com`) — BROKEN AT PDP EXTRACTOR + SPEC CONFLICT:** Serper found `https://digihaat.in/en/p/mobile-phone/oneplus/oneplus-13s-...` (title claims `16GB/512GB, Green Silk` while URL slug/item is `12gb-256gb-green-silk`), **but `extract_from_url` hit `parser_drift` (`no_price`)** because `digihaat.in` has no adapter.
- **Croma (`croma.com`) — BLOCKED + BLOG URL POLLUTION:** Serper & SearXNG both returned Croma's blog post `croma.com/unboxed/oneplus-13s-price-in-india-revealed` (`/unboxed/` is missing from `BLOCKED_URL_PATH_FRAGMENTS`), and `croma.com` tripped Akamai/browser challenge (`circuit_open:browser challenge_required` -> `BLOCKED`). Must report `BLOCKED` (`"Couldn't check"`) honestly with retry rather than silent omission.
- **Vijay Sales (`vijaysales.com`) — WRONG SEARCH URL + MATCHER DROP:** `/search/{q}` returned `404`; real search uses query parameter/Unbxd API. Lead hit in `discover_stores` was rejected as `not_same_model`.
- **Tata CLiQ (`tatacliq.com`) — SPA SHELL ON HTML SEARCH:** HTML `/search/` returned a `14.5 KB` client shell (`0` SSR hits); requires Tata CLiQ's public search JSON endpoint (`searchmp.tatacliq.com`).

### 3. Target stores missing direct adapters today
- **Brand store (`oneplus.in`)**: Needs robots-compliant product slug / sitemap / organic landing adapter (never `/search`).
- **Swiftronics (`swiftronicsinc.com`)**: `HTTP 200` in `595ms` with 38 `"13s"` mentions & 3 product links (Shopify storefront — `/search/suggest.json` & `/products/<handle>.js` available; sells `CPH2723 Dual SIM International Model Factory Unlocked`, which must be flagged as grey-import warranty/band risk).
- **Poorvika (`poorvika.com`)**: `HTTP 200` (`__NEXT_DATA__`), needsPoorvika search API/route adapter.
- **Pai International (`paiinternational.in`)**: `/search?q=` 404s, has `__NEXT_DATA__` + product API.
- **Sangeetha (`sangeethamobiles.com`)**: `/search?q=` 404s, needs right search route/API.
- **Digihaat (`digihaat.in`)**: Needs `digihaat.in` ONDC/SSR product & search adapter.
- **Tata Neu (`tataneu.com`)**: Returns anti-bot challenge (`BLOCKED`) on headless browser; must surface explicit `BLOCKED` status rather than bypassing challenge.
- **Flipkart & Amazon.in direct search**: Only PDP scrapers exist (`scrapers/amazon_in.py`, `scrapers/flipkart.py`); neither has a `search(query, pincode)` adapter in `discovery/store_search.py`.

### 4. Secondary funnel defects confirmed
1. **Marketing-title query pollution (`shopping_discovery.py:334`):** `_query_serper_organic` sends the first 14 words of Amazon's SEO title (`"OnePlus 13s Snapdragon® 8 Elite Smarter with OnePlus AI Lifetime Display Warranty 16GB+512GB Green"`), starving recall on non-Amazon stores.
2. **Silent discard of `unverified` / close candidates (`shopping_discovery.py:666`) & UI collapse (`page.tsx`):** Close variants (`12GB/256GB`, `Black Velvet`, `OnePlus 13`) and unconfirmed variant pages (`oneplus.in`) are either discarded or hidden under `"3 listings not compared"`.

---

## Part A. Lead funnel (what the current pipeline asks, and what it keeps)

- Normalised query used: `OnePlus 13s`; model codes read: `[]`; brand: `OnePlus`
- Raw leads: SearXNG **50**, Serper organic **15**, store search adapters **24** (3.4s)

- Leads passing the candidate filters: **11 of 89**

| Source | Host | Kept | Reason(s) | Title |
|---|---|---|---|---|
| serper | digihaat.in | yes | ok | OnePlus 13s Snapdragon 8 Elite Smartphone (16GB/512GB, Green Silk) |
| serper | okdream.in | yes | ok | Snapdragon® 8 Elite / Smarter with OnePlus AI / Lifetime Display Warranty / 16GB+512GB / G |
| serper | ondc.bajajfinservmarkets.in | yes | ok | Lifetime Display Warranty / 16GB+512GB / Green Silk OnePlus 13s / Snapdragon 8 Elite |
| searxng | www.croma.com | yes | ok | OnePlus 13s price in India revealed / Croma Unboxed |
| serper | www.croma.com | yes | ok | OnePlus 13s price in India revealed / Croma Unboxed |
| searxng | www.oneplus.in | yes | ok | Buy OnePlus 13s Online |
| searxng | www.oneplus.in | yes | ok | OnePlus 13s |
| searxng | www.reliancedigital.in | yes | ok | OnePlus 13s 5G 256 GB, 12 GB RAM, Black Velvet, Mobile Phone |
| store_search | www.reliancedigital.in | yes | ok | OnePlus 13s 5G 256 GB, 12 GB RAM, Black Velvet, Mobile Phone |
| store_search | www.reliancedigital.in | yes | ok | OnePlus 13s 5G 512 GB, 12 GB RAM, Black Velvet, Mobile Phone |
| store_search | www.reliancedigital.in | yes | ok | OnePlus 13s 5G 256 GB, 12 GB RAM, Pink Satin, Mobile Phone |
| searxng | account.oneplus.in | no | does_not_name_model_code, shares_too_few_words | OnePlus Account - OnePlus (India) |
| searxng | account.oneplus.in | no | does_not_name_model_code, shares_too_few_words | OnePlus Account - OnePlus (India) |
| searxng | account.oneplus.in | no | does_not_name_model_code, shares_too_few_words | OnePlus Account - OnePlus (India) |
| searxng | account.oneplus.in | no | does_not_name_model_code, shares_too_few_words | OnePlus Account - OnePlus (India) |
| serper | pricehistory.app | no | url_filter(non-store/listing/search/blocked) | OnePlus 13s / Snapdragon 8 Elite / Smarter with OnePlus AI |
| searxng | pricehistoryapp.com | no | url_filter(non-store/listing/search/blocked) | OnePlus 13s 5G (Pink Satin, 256 GB) - Price History |
| searxng | service.oneplus.com | no | does_not_name_model_code, shares_too_few_words | Support - OnePlus (India) |
| searxng | service.oneplus.com | no | does_not_name_model_code, shares_too_few_words | Service Center Inquiry - OnePlus India |
| searxng | service.oneplus.com | no | does_not_name_model_code, shares_too_few_words | Support - OnePlus (India) |
| searxng | service.oneplus.com | no | does_not_name_model_code, shares_too_few_words | Service Center Inquiry - OnePlus India |
| searxng | service.oneplus.com | no | does_not_name_model_code, shares_too_few_words | Support - OnePlus (India) |
| searxng | service.oneplus.com | no | does_not_name_model_code, shares_too_few_words | Service Center Inquiry - OnePlus India |
| searxng | service.oneplus.com | no | does_not_name_model_code, shares_too_few_words | Support - OnePlus (India) |
| searxng | service.oneplus.com | no | does_not_name_model_code, shares_too_few_words | Service Center Inquiry - OnePlus India |
| searxng | www.91mobiles.com | no | url_filter(non-store/listing/search/blocked) | OnePlus Mobile Phones Price List (Dec 2026) - 91mobiles.com |
| searxng | www.91mobiles.com | no | url_filter(non-store/listing/search/blocked) | OnePlus 13s - Full Specifications & Price in India (20th ... - 91Mobiles |
| searxng | www.91mobiles.com | no | url_filter(non-store/listing/search/blocked) | OnePlus Mobile Phones Price List (Dec 2026) - 91mobiles.com |
| searxng | www.91mobiles.com | no | url_filter(non-store/listing/search/blocked) | OnePlus Mobile Phones Price List (Dec 2026) - 91mobiles.com |
| searxng | www.91mobiles.com | no | url_filter(non-store/listing/search/blocked) | OnePlus Mobile Phones Price List (Dec 2026) - 91mobiles.com |
| serper | www.91mobiles.com | no | url_filter(non-store/listing/search/blocked) | OnePlus 13s - Full Specifications & Price in India (20th December, 2026) |
| searxng | www.amazon.in | no | url_filter(non-store/listing/search/blocked) | OnePlus 15 / 12GB+256GB / Snapdragon 8 Elite Gen 5 - Amazon |
| searxng | www.amazon.in | no | url_filter(non-store/listing/search/blocked) | Amazon.in: Oneplus |
| searxng | www.amazon.in | no | url_filter(non-store/listing/search/blocked) | OnePlus 13s / Snapdragon® 8 Elite / Lifetime Display Warranty |
| searxng | www.amazon.in | no | url_filter(non-store/listing/search/blocked) | OnePlus 15 / 12GB+256GB / Snapdragon 8 Elite Gen 5 - Amazon |
| searxng | www.amazon.in | no | url_filter(non-store/listing/search/blocked) | Amazon.in: Oneplus |
| searxng | www.amazon.in | no | url_filter(non-store/listing/search/blocked) | OnePlus 15 / 12GB+256GB / Snapdragon 8 Elite Gen 5 - Amazon |
| searxng | www.amazon.in | no | url_filter(non-store/listing/search/blocked) | Amazon.in: Oneplus |
| searxng | www.amazon.in | no | url_filter(non-store/listing/search/blocked) | OnePlus 15 / 12GB+256GB / Snapdragon 8 Elite Gen 5 - Amazon |
| searxng | www.amazon.in | no | url_filter(non-store/listing/search/blocked) | Amazon.in: Oneplus |
| serper | www.amazon.in | no | url_filter(non-store/listing/search/blocked) | OnePlus 13s / Snapdragon® 8 Elite / Smarter with OnePlus AI / Lifetime Display Warranty /  |
| serper | www.amazon.in | no | url_filter(non-store/listing/search/blocked) | Oneplus 13 Pro Price |
| serper | www.facebook.com | no | url_filter(non-store/listing/search/blocked) | Oneplus 13s price and specs in India |
| searxng | www.flipkart.com | no | does_not_name_model_code, shares_too_few_words | Oneplus Mobile Phones Online at Best Prices in India - Flipkart |
| searxng | www.flipkart.com | no | title_conflict(model/gen/tier/brand) | OnePlus 13s 5G (256 GB Storage, 12 GB RAM) Online at ... - Flipkart |
| searxng | www.flipkart.com | no | does_not_name_model_code, shares_too_few_words | Oneplus Mobile Phones Online at Best Prices in India - Flipkart |
| searxng | www.flipkart.com | no | does_not_name_model_code, shares_too_few_words | Oneplus Mobile Phones Online at Best Prices in India - Flipkart |
| searxng | www.flipkart.com | no | does_not_name_model_code, shares_too_few_words | Oneplus Mobile Phones Online at Best Prices in India - Flipkart |
| serper | www.flipkart.com | no | title_conflict(model/gen/tier/brand) | OnePlus 13s 5G (256 GB Storage, 12 GB RAM) Online at Best Price On ... |
| searxng | www.gsmarena.com | no | url_filter(non-store/listing/search/blocked) | OnePlus 13s - Full phone specifications - GSMArena.com |
| serper | www.gsmarena.com | no | url_filter(non-store/listing/search/blocked) | OnePlus 13s - Full phone specifications |
| serper | www.instagram.com | no | url_filter(non-store/listing/search/blocked) | OnePlus 13s / Snapdragon® 8 Elite / Smarter with OnePlus AI |
| store_search | www.jiomart.com | no | title_conflict(model/gen/tier/brand) | Casotec Crystal Clear Back Case for OnePlus 13s 5G / 13T 5G / Raised Bumps for Camera & Sc |
| store_search | www.jiomart.com | no | title_conflict(model/gen/tier/brand) | Casotec Flip Cover Back Case for OnePlus 13s 5G / 13T 5G / Premium Leather Finish / Inbuil |
| store_search | www.jiomart.com | no | title_conflict(model/gen/tier/brand) | Casotec Back Cover for OnePlus 13s 5G / 13T 5G / Full Camera Protection / Premium Liquid S |
| store_search | www.jiomart.com | no | title_conflict(model/gen/tier/brand) | Casotec Armor Case for OnePlus 13s 5G / 13T 5G Defender Case / Rotating Ring Holder & Kick |
| store_search | www.jiomart.com | no | title_conflict(model/gen/tier/brand) | Casotec Flip Cover Back Case for OnePlus 13s 5G / 13T 5G / Premium Leather Finish / Inbuil |
| store_search | www.jiomart.com | no | title_conflict(model/gen/tier/brand) | Casotec Shockproof Case for OnePlus 13s 5G / 13T 5G / Full Camera Protection / TPU Flexibl |
| store_search | www.jiomart.com | no | title_conflict(model/gen/tier/brand) | Casotec Armor OnePlus 13s 5G / 13T 5G Defender Case / Rotating Ring Holder & Kickstand in- |
| store_search | www.jiomart.com | no | title_conflict(model/gen/tier/brand) | Casotec Shockproof Case for OnePlus 13s 5G / 13T 5G / Full Camera Protection / TPU Flexibl |
| store_search | www.jiomart.com | no | title_conflict(model/gen/tier/brand) | Casotec Armor OnePlus 13s 5G / 13T 5G Defender Case / Rotating Ring Holder & Kickstand in- |
| store_search | www.jiomart.com | no | title_conflict(model/gen/tier/brand) | Casotec Geometric Strom Design Premium 2D Printed Metal Back Case Cover for OnePlus 13s 5G |
| store_search | www.jiomart.com | no | title_conflict(model/gen/tier/brand) | Casotec Flip Cover Back Case for OnePlus 13s 5G / 13T 5G / Premium Leather Finish / Inbuil |
| store_search | www.jiomart.com | no | title_conflict(model/gen/tier/brand) | SYOTT Premium Sleek Frosted Matte Finish Back Cover Case with MagSafe Compatibility Only f |
| searxng | www.oneplus.com | no | does_not_name_model_code, shares_too_few_words | OnePlus Official Site |
| searxng | www.oneplus.com | no | does_not_name_model_code, shares_too_few_words | OnePlus Official Site |
| searxng | www.oneplus.com | no | does_not_name_model_code, shares_too_few_words | OnePlus Official Site |
| searxng | www.oneplus.com | no | does_not_name_model_code, shares_too_few_words | OnePlus Official Site |
| searxng | www.oneplus.in | no | url_filter(non-store/listing/search/blocked) | OnePlus India: Phones, Tablets and Wearables |
| searxng | www.oneplus.in | no | does_not_name_model_code, shares_too_few_words | OnePlus Official Store - Shop for OnePlus Products Online - OnePlus |
| searxng | www.oneplus.in | no | url_filter(non-store/listing/search/blocked) | OnePlus India: Phones, Tablets and Wearables |
| searxng | www.oneplus.in | no | does_not_name_model_code, shares_too_few_words | OnePlus Official Store - Shop for OnePlus Products Online - OnePlus |
| searxng | www.oneplus.in | no | url_filter(non-store/listing/search/blocked) | OnePlus India: Phones, Tablets and Wearables |
| searxng | www.oneplus.in | no | does_not_name_model_code, shares_too_few_words | OnePlus Official Store - Shop for OnePlus Products Online - OnePlus |
| searxng | www.oneplus.in | no | url_filter(non-store/listing/search/blocked) | OnePlus India: Phones, Tablets and Wearables |
| searxng | www.oneplus.in | no | does_not_name_model_code, shares_too_few_words | OnePlus Official Store - Shop for OnePlus Products Online - OnePlus |
| serper | www.pricebefore.com | no | url_filter(non-store/listing/search/blocked) | OnePlus 13s / Snapdragon® 8 Elite / Smarter with Price History |
| serper | www.reliancedigital.in | no | url_filter(non-store/listing/search/blocked) | Oneplus 13S / Online Electronic Shopping Store in India |
| store_search | www.reliancedigital.in | no | title_conflict(model/gen/tier/brand) | OnePlus 13s 5G 512 GB, 12 GB RAM, Green Silk, Mobile Phone |
| store_search | www.reliancedigital.in | no | shares_too_few_words | OnePlus 13 5G 256 GB, 12 GB RAM, Artic Dawn, Mobile Phone |
| store_search | www.reliancedigital.in | no | shares_too_few_words | OnePlus 13 5G 512 GB, 16 GB RAM, Midnight Ocean, Mobile Phone |
| store_search | www.reliancedigital.in | no | shares_too_few_words | OnePlus 13 5G 512 GB, 16 GB RAM, Black Eclipse, Mobile Phone |
| store_search | www.reliancedigital.in | no | shares_too_few_words | OnePlus 13 5G 512 GB, 16 GB RAM, Artic Dawn, Mobile Phone |
| store_search | www.reliancedigital.in | no | title_conflict(model/gen/tier/brand) | OnePlus 13s 5G 256 GB, 12 GB RAM, Green Silk, Mobile Phone |
| store_search | www.reliancedigital.in | no | shares_too_few_words | OnePlus 13R 5G 256 GB, 12 GB RAM, Nebula Noir, Mobile Phone |
| store_search | www.reliancedigital.in | no | shares_too_few_words | OnePlus 13 5G 256 GB, 12 GB RAM, Midnight Ocean, Mobile Phone |
| store_search | www.reliancedigital.in | no | shares_too_few_words | OnePlus 13R 5G 256 GB, 12 GB RAM, Astral Trail, Mobile Phone |
| searxng | www.smartprix.com | no | url_filter(non-store/listing/search/blocked) | OnePlus 13s (16GB RAM + 512GB) - Price in India (Dec ... - Smartprix |
| serper | www.smartprix.com | no | url_filter(non-store/listing/search/blocked) | OnePlus 13s (16GB RAM + 512GB) - Price in India (Dec 2026), Specs, Reviews |

Reject reasons: url_filter(non-store/listing/search/blocked) x31, shares_too_few_words x31, does_not_name_model_code x24, title_conflict(model/gen/tier/brand) x16

## Part B. Direct probe of each store's own search page

| Store | Result | HTTP | Tier | Bytes | '13s' mentions | 13s links | Data hooks | ms | Detail |
|---|---|---|---|---|---|---|---|---|---|
| Amazon.in | **PAGE_OK_MODEL_SEEN** | 200 | HTTP | 1162292 | 361 | 224 | - | 1211 |  |
| Flipkart | **PAGE_OK_MODEL_SEEN** | 200 | HTTP | 506222 | 239 | 39 | jsonld,initial_state | 590 |  |
| Croma | **BLOCKED** | 0 | None | 0 | 0 | 0 | - | 0 | circuit_open:browser challenge_required |
| Reliance Digital | **PAGE_OK_MODEL_SEEN** | 200 | HTTP | 940646 | 273 | 10 | jsonld,initial_state | 949 |  |
| Vijay Sales | **PARSE_ERROR** | 404 | BROWSER | 506962 | 2 | 0 | jsonld | 12254 | extraction_failed |
| JioMart | **PAGE_OK_MODEL_SEEN** | 200 | HTTP | 769947 | 2 | 1 | - | 3245 |  |
| Tata CLiQ | **PAGE_OK_NO_MODEL** | 200 | HTTP | 14525 | 0 | 0 | jsonld | 124 |  |
| Tata Neu | **BLOCKED** | 200 | BROWSER | 13974 | 0 | 0 | - | 14383 | blocked:challenge |
| OnePlus India | **NOT_PERMITTED** | - | - | - | - | - | - | 0 | robots.txt disallows this path |
| Poorvika | **PAGE_OK_NO_MODEL** | 200 | HTTP | 515367 | 0 | 0 | next_data,jsonld | 1860 |  |
| Sangeetha | **PARSE_ERROR** | 404 | BROWSER | 44612 | 2 | 0 | jsonld | 12718 | extraction_failed |
| Digihaat | **PARSE_ERROR** | 404 | BROWSER | 106948 | 0 | 0 | - | 17183 | extraction_failed |
| Pai International | **PARSE_ERROR** | 404 | BROWSER | 78950 | 2 | 1 | next_data,jsonld | 10097 | extraction_failed |
| Swiftronics | **PAGE_OK_MODEL_SEEN** | 200 | HTTP | 465694 | 38 | 3 | - | 595 |  |
| Snapdeal | **PAGE_OK_MODEL_SEEN** | 200 | HTTP | 246666 | 10 | 0 | jsonld | 1014 |  |

## Part C. Real `discover_stores` run (what the UI is told)

Took 30.5s. Errors: ['croma.com: circuit_open:browser challenge_required']

| Event | Store | Status | Price |
|---|---|---|---|
| store_done | Oneplus (oneplus.in) | no_price | None |
| store_done | Reliance Digital (reliancedigital.in) | not_same_model | None |
| store_done | Croma (croma.com) | blocked | None |
| store_done | Vijay Sales (vijaysales.com) | not_same_model | None |
| store_done | Digihaat (digihaat.in) | no_price | None |
| store_done | Bajajfinservmarkets (bajajfinservmarkets.in) | out_of_stock | 79975.0 |
| store_done | Okdream (okdream.in) | timeout | None |

Quotes returned:

| Host | Price | Bucket | In stock | Notes |
|---|---|---|---|---|
| ondc.bajajfinservmarkets.in | 79975.0 | lesser_known_store | False |  |
