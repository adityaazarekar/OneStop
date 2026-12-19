# OneStop accuracy audit, 2026-12-14

Branch `claude/project-thread-289091` at `f8608b5`. No source file was changed.

Coverage limit: the live path was read in part, file by file. Large files (`dom_extractor.js`, `offer_stack_engine.py`, `live_terms_engine.py`, `product_identity.py`, `product_matcher.py`, `flipkart.py`, `quick_commerce_engine.py`) were searched, not read line by line.

## 1. Data flow, extension click to rendered result

1. `extension/content_script.js` detects a product page and runs `window.OneStopExtractDOM()`.
2. `background.js` posts `{payload, user_card_ids}` to `POST /api/v1/analyze-client-payload`. No pincode is sent.
3. `routes.py` parses variant and bank offers (LLM), saves product, listing and price observation, ranks with `services/store_ranker.py`, then asks the LLM for a summary.
4. The same request starts a background oracle check (`fetch/oracle.py`), which may call AlterLab.
5. The drawer renders. "View full analysis" links to `http://localhost:3000/product/{id}` (`content_script.js:629-639`).
6. `frontend/src/app/product/[id]/page.tsx` loads the product and auto-starts `POST /api/v1/compare-all-stores`.
7. `worker.py` runs `shopping_discovery.discover_stores` and `quick_commerce_engine.discover_quick_commerce_quotes` as in-process tasks, streamed over `GET /api/v1/stream-compare/{job_id}`.

### Built but not wired into what the user sees

| Module | Used by |
|---|---|
| `pricing/consensus.py`, `pricing/truth.py`, `pricing/offers.py` | tests only (by import search) |
| `ranking/engine.py` | tests only |
| `fetch/routing.py` funnel and `fetch/alterlab.py` | `fetch/oracle.py`, `tasks/catalog_refresh.py` |
| `fetch/adapters.py` (10 store adapters) | benchmark and funnel, not discovery |
| `seller/gstin.py`, `seller/risk.py` | tests only |

So the "Hard Invariants" in `CLAUDE.md` about consensus and winner guardrails are not enforced on `/compare-all-stores` or `/product/[id]`. AlterLab is not used to fetch any comparison price.

## 2. Pincode

Reproduced on 2026-12-14 in the built-in browser:

- Open `/product/3a0e5fdd-0440-4436-a203-e0a1d253d9ad`, which is what "View full analysis" does.
- Pincode field value: `411001`. `localStorage` keys: none.
- `POST /api/v1/compare-all-stores` returned `{"job_id":"f333a65f…","pincode":"411001",…}`.

Cause chain:

1. The link carries no pincode (`content_script.js:629-631`).
2. The web page starts with `useState("411001")` (`page.tsx:74`) and compares immediately (`page.tsx:302-311`).
3. The extension stores `onestop_pincode` in `chrome.storage.local`. Nothing sends it to the web app, and the web app does not save its own.

Wider problem:

- `run_universal_store_discovery` accepts `location` and never reads it (`worker.py:165-198`).
- The discovery cache key has no pincode (`shopping_discovery.py:447`).
- Amazon's session is always set to `DEFAULT_PINCODE` (`scrapers/amazon_in.py:32`), and the response is not checked.
- Only quick commerce receives the pincode. No adapter reports whether a page confirmed it.

So changing the pincode does not change any non-quick-commerce price.

## 3. Store adapters on the live path

| Store | Fetcher |
|---|---|
| Amazon.in | `scrapers/amazon_in.py`, then `universal_scraper` |
| Flipkart | `scrapers/flipkart.py`, then `universal_scraper` |
| Croma, Reliance Digital | own scraper on URL paste; `universal_scraper` in discovery |
| Everything else | `universal_scraper`: Shopify/Woo JSON, structured data, stealth browser, LLM rescue |
| Quick commerce | `services/quick_commerce_engine.py` |

Store selection is web search plus hard-coded domain lists. There is no registry table and no search on the stores' own sites (only `site:` queries through SearXNG for six stores). Candidates come from SearXNG and Serper Shopping. Serper links that point at `google.com` are dropped by the blocked-domain filter (from code; count not measured).

On 2026-12-14 SearXNG reported `brave` and `google cse` as "too many requests" and `qwant` as "access denied".

## 4. Cache keys

| Key | TTL | Pincode in key |
|---|---|---|
| `discover:v6:{query,retailer,title}` | 6 h | no |
| `parsed_payload:{url}` | 30 min | no |
| `page:{url}` | `CACHE_TTL_SECONDS` | no |
| `serp_cache:{query}` | 6 h | no |
| `llm_buybox:{url,day}` | 24 h | no |
| `llm_span_spec:{input}` | 7 d | not needed |
| `prod_identity:v2:{input}` | 7 d | not needed |
| `tc_cache:{…}` | 7 d | not needed |
| LLM parser keys (offers, variant, reviews, invoice, summary) | parser default | not needed |
| `qc_discover:{query,pin}` | 15 min | yes |
| `qc_pin:{pin}` | 30 d | yes |
| `sse:history:{job}` | 10 min | not applicable |
| `rate_limit:{domain}`, `cb:{domain}` | short | not applicable |
| `UrlPincodeRankingCache` | short | yes (unwired) |
| Extension `searchCache[query]` | 6 h | no |

Cached rows are shown with no age.

## 5. Hard-coded defaults and invented facts

### Pincode `411001`

`config.py:29`, `.env.example:11`, `docker-compose.yml:59`, `alembic/006:38,50`, `models/matching.py:155,171`, `pricing/context.py:26`, `schemas/extraction.py:153,572`, `routes.py:666`, `feeds/flipkart_affiliate.py:111,127`, `tasks/catalog_refresh.py`, `quick_commerce_engine.py:132`, `amazon_in.py:32`, `content_script.js:161`, `frontend/src/lib/api.ts:15`, `page.tsx:74,171`.
`sanitize_pincode` turns any invalid input into the default.

### Values shown to users that no source states

| Value | Where |
|---|---|
| Delivery "1-2 days" / "2-5 days" / "10-15 mins" by store name | `store_ranker.py:78-88` |
| "2–4 days" | `content_script.js`, `page.tsx:279` |
| "1 Year Brand Warranty", "7-10 Days Replacement" | `store_ranker.py:152-153,254-255,300-301` |
| Trust 75 to 85 by store name | `store_ranker.py:226-232` |
| `peace_of_mind_score: 78`, `overall_score: 80` | `page.tsx:271-274`, `content_script.js` |
| "Verified seller" when none is known | `store_ranker.py:252,298`, `page.tsx` |
| Fallback trust 70 | `routes.py:437` |
| Listed price `1000` when missing | `page.tsx:214` |
| Exchange quotes 10000 / 11500 | `page.tsx:92-93` |

The user's screenshot shows the effect: OneStop says Amazon delivers in "1-2 days"; Save8 shows 7 days for the same listing and pincode.

## 6. Numbers produced by an LLM

| Place | Number | Checked against source? | Reaches the user |
|---|---|---|---|
| `universal_scraper._tier3_llm_buybox_rescue` (1022-1123) | **listed price**, stock | **No** | yes, as a store quote |
| `llm_parser.generate_executive_summary` (580-671) | **`final_net_price`** | **No** | yes: extension "Best price" reads it first (`content_script.js:518-521`) |
| `llm_parser.parse_bank_offers` (434-476) | discount, percent, cap, minimum | **No** | yes, feeds offer maths |
| `llm_parser.parse_variant_attributes` (480-508) | RAM, storage, screen size | **No** | yes, stored variant |
| `llm_parser.parse_invoice` (550-576) | price paid, warranty months | **No** | vault |
| `llm_parser.analyze_reviews` (512-546) | counts, percent, trust impact | **No** | trust score |
| `live_terms_engine` (~337-360) | cap, fee percent | not checked in this audit | offer maths |
| `matching/llm_extractor.py` | attributes | yes, verbatim span | matching |

The first two rows break the rule "an LLM never writes a price".

## 7. Other findings

- Money is `float` throughout the live path, not integer paise.
- `/health` reports `"llm":"degraded"`.
- Tests: 200 passed, 1 failed (`test_step3_hypothesis_invariants_permutation_and_winner_safety`, Hypothesis `too_slow` health check).
- Terms status of sources is recorded nowhere. `robots.py` checks robots.txt only.
- A live "found" row can still carry trust, warranty and delivery text that was never read from that store.

## 8. External API facts checked

AlterLab (`alterlab.io/docs/api/rest`, `/docs/reference/pricing`):

- `location` takes country and city. Pincode and lat/lng are not documented.
- `cost_controls.max_tier` accepts `1, 2, 3, 3.5, 4`. Tier 5 is the CAPTCHA tier.
- `wait_for` takes a CSS selector. `cache` defaults to false, but the docs mention a repeat-request cache, so freshness needs `max_age: 0`.
- Cookies can be set. Browser actions (`advanced.actions`) appear only in `llms-full.txt`.
- Prices per request: $0.0002 (tier 1), $0.0003 (2), $0.002 (3), $0.004 (4), with 1.5x stated for POST. The docs contradict themselves on cache billing.

Not checked yet: Serper, Amazon Creators API, Flipkart Affiliate, gstinapi.

## 9. Baseline, 2026-12-14

Live local stack, pincode 411027 sent in each request. Raw data: `docs/baseline-2026-12-14.jsonl`.

10 products attempted. 7 ran. Appliance, beauty and grocery did not: local search returned no Amazon product URL for them.

| # | Product | Candidates | Rows with a price | Confirmed rows | Compare time |
|---|---|---|---|---|---|
| 1 | iPhone 17 Pro 512 GB Deep Blue | 22 | 4 | **0** | 28.3 s |
| 2 | Galaxy S24 8/256 Onyx Black | 25 | 4 | **0** | 32.2 s |
| 3 | iPhone 15 128 GB Black (Flipkart) | 16 | 2 | **0** | 13.3 s |
| 4 | Sony WH-1000XM5 | 11 | 0 | **0** | 7.5 s |
| 5 | MacBook Air M2 16/256 | 15 | 1 | **0** | 12.4 s |
| 6 | Puma Skyrocket Lite 2 | 19 | 2 | **0** | 5.5 s |
| 7 | iPhone 15 128 GB Black (Reliance) | 17 | 3 | **0** | 12.7 s |
| Total | n = 7 | 125 | 16 | **0** | median 12.7 s |

"Confirmed" means `store_bucket = exact_match`. None of the 16 priced rows reached it. 11 were `unverified`, 5 `variant_mismatch`.

Not measured: price equality with the live page, coverage against Save8 (one product only, from your screenshot), p95.

### Why zero rows are confirmed

- `Condition not confirmed (you picked new)` appears on every one of the 16 rows. Store pages rarely state "new".
- `Pack not confirmed (you picked 1)` appears on all product 1 rows.
- `Size not confirmed (you picked 8GB + 256GB)` appears where the store title says "8GB RAM, 256GB".

### Why candidates are junk

- Search returned sites such as `zhihu.com`, `sudoku.com`, `typing.com`, `github.com` and one adult site. The server attempted those pages or rejected them on title.
- One Google Shopping query returned 30 results. 26 linked to `www.google.com`, 4 had no link, **0 had a merchant URL**. All collapse into one `google.com` candidate and are rejected. Merchants lost in that query included Amazon.in, Samsung.com, Flipkart and Shopsy.

### Wrong rows that were shown

- `cashify.in` (used and refurbished goods) priced for products 2 and 7.
- `93mobiles.com`, `flipshope.com`, `7by.in` (comparison or price-history sites) priced as stores.
- Product 2's stored variant has `volume: "5g"`: "5G" read as grams.
- Product 1's variant stores manufacturer and importer address text as attributes.
