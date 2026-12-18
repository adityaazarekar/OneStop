# OneStop: design for the savings platform

Status: draft, 2026-12-14. No code is written for it. It builds on `docs/AUDIT.md` (codebase review) and `docs/PLAN.md` (fix phases 0 to 4a). Where this file and `PLAN.md` differ, this file wins.

## 1. Codebase review, short version

Full detail is in `docs/AUDIT.md`.

- The baseline run (7 products that ran, 125 candidates, 16 priced rows) confirmed **0 exact matches**. Price accuracy against live pages is not measured.
- The better engine already exists and is not wired in: `matching/comparator.py`, `pricing/consensus.py`, `pricing/offers.py`, `ranking/engine.py`, `fetch/routing.py`. The live path uses the older services.
- The UI shows some values that have no source. The extension falls back to pincode 411001.
- Vault and domain-review endpoints have no authentication, URL analysis has no SSRF protection, and services listen on all interfaces. These must be fixed before anyone else can reach the app.

So the work is mostly: fix, wire in what exists, then add the savings catalog. It is not a rewrite.

## 2. Where I disagree with the brief

| Asked | Proposed | Why |
|---|---|---|
| Call reward sources on every search | Keep a reviewed offer catalog, refreshed on a schedule; join it at search time | Offers change daily, not by the second. Faster, near zero cost, and every rule can be checked before it counts. |
| A second LLM check on claims | Code checks: each number must appear in the stored clause or page | Code does not hallucinate. LLM only drafts rules and review themes. |
| A trust score | Bands: verified, caution, rejected, not enough data, with the counts behind them | A number like 82/100 suggests precision we cannot prove. |
| Alternatives for any product | Phones first, then one category at a time | "Meets or beats key specs" needs verified spec sheets per category. |
| Integer paise (earlier spec) | Keep `Decimal` and `NUMERIC(12,2)` | Equally exact, and already used. |
| Dozens of options | Show only what is valid. Some products will have three | Padding breaks the accuracy rule. |

## 3. Reward sources

Status: **API** = approved programme or contract. **Restricted** = terms forbid automation or reuse. **Unknown** = terms not read or not readable. This is my reading, not legal advice. No source was found that plainly allows free automated collection.

| Source | Gives | Status | Evidence (2026-12-14) | Proposed use |
|---|---|---|---|---|
| Offers shown on the product page the user has open | Bank, EMI, coupon offers for that product | Depends on the store (see below) | Extension already reads the DOM | Primary source |
| Flipkart Affiliate API | Flipkart price, stock, offers feed | API | Docs are up; whether signups are open is not confirmed; no credentials in `.env` | Apply |
| Amazon Creators API | Amazon price and listing data | API | Third-party sources: needs Associates and 10 qualifying sales in 30 days | Later; not available on day one |
| Woohoo (QwikCilver) partner API | Gift card catalog | API (contract) | Partner API listed publicly | Apply |
| Hubble partner API | Gift cards, 500+ brands claimed | API (contract) | Vendor site | Apply |
| Flipkart pages | Price, offers | Restricted | Terms name "page-scrape", "robot", "spider" | **Your decision** |
| Amazon.in pages | Price, offers | Restricted (secondary sources) | Terms page returned 403 to me | **Your decision** |
| Croma, Reliance Digital, Vijay Sales, Tata CLiQ | Price, offers | Unknown | Croma terms 503; Reliance robots 403; others not read | Read terms before Phase 3 |
| SBI Card, ICICI offer pages | Bank offers | Unknown | Visible without login; detailed terms pages not read | Curate by hand |
| HDFC, SmartBuy, Axis | Bank offers, portal | Unknown | HDFC robots 403; SmartBuy unreachable; Axis terms not read | Curate by hand |
| GyFTR | Gift card rates | Restricted | A GyFTR partner terms page forbids republishing and competing use | Hand-entered rates or ask for a contract |
| Zingoy | Gift card rates | Unknown, treat as not permitted | Terms returned 403 | Hand-entered or contract |
| CashKaro | Cashback rates | Restricted | Terms forbid copying site material | Ask for affiliate or partner access |
| GrabOn | Coupons | Restricted | Terms ban robots and aggregating its coupons | Do not use |
| Save8, BuyHatke | Competitor data | Restricted or unknown | Save8 bans harmful scraping; BuyHatke robots disallows `/api/` | Do not use as a source. Hand benchmark only |
| CRED, Google Pay, PhonePe, Paytm, BHIM, MobiKwik, Amazon Pay | UPI and wallet offers | Mostly app-only | PhonePe robots disallows `/app/offers`; CRED terms page was empty | "Check in app", not counted, unless a public dated terms page exists |
| UNiDAYS and student programmes | Student discounts | Unknown | India page exists; terms not read | Curate by hand |
| LinkMyDeals, FMTC, Cuelinks | Coupon or campaign feeds | API (paid or affiliate) | India coverage not confirmed | Trial one before building any coupon scraper |
| data.gov.in pincode directory and boundaries | Location to pincode | Open licence (GODL, secondary source) | Download not tested | Use |

**Version 1 runs on:** offers on the store page, rules curated by a person from bank and programme terms pages, and gift card and cashback rates entered by a person with source link and expiry. Partner APIs replace hand entry as they are approved.

## 4. Architecture options

**A. Live fan-out.** Each search calls every store and every reward source.
Good: freshest. Bad: slow, costly, breaks often, highest terms risk, rules unreviewed.

**B. Catalog plus live listings (recommended).** Prices are fetched per search. Offers live in a reviewed database. Python joins and calculates.
Good: fast, cheap, auditable, works when a source is down. Bad: someone must approve rules; a new offer can be up to a day late.

**C. Extension only.** The user's browser fetches everything; the server only calculates.
Good: true location price and personal offers, almost no cost. Bad: sees only pages the user opens, so no real comparison.

Recommendation: **B, with the extension as the most trusted source for the open page.** No new infrastructure: FastAPI, Postgres, Redis, the existing arq worker.

```
extension / web -- {product URL, pincode, wallet ids}
        |
     API --> identity (GTIN or brand+model, then variant gates)
        |
        |--> listings: affiliate API -> local fetch -> paid fetch -> browser
        |        consensus.resolve()  (disagree -> refetch -> unverified)
        |--> offer_rules: local query (valid, approved, store accepts it)
        |
        '--> stacking engine (pure Decimal) --> SSE rows as they verify

arq schedule: re-fetch each rule's source page --> text changed or expired
              --> suspend rule --> review queue --> person approves
```

### Stacking engine

- A path is: at most one coupon, one gift card plan, one payment instrument, one cashback route.
- Two rules combine only if the terms of both allow it. Silence means no.
- Brute force all paths. The space is a few thousand at most, so no solver.
- Gift cards: try each allowed denomination mix; the remainder is paid by card or UPI, and that remainder is what a card's minimum spend applies to.
- Output per path: `pay_now`, `back_later` split by type (cashback, points, coins, voucher, never summed), `effective` (cashback only), steps, and "you lose this if" built from the rule's conditions.
- Rank by `pay_now`; a toggle ranks by `effective`. Unverified inputs never rank.

This extends `evaluate_offers_five_gates`, which today picks one instant and one post-purchase rule.

### Failure handling

| Failure | Behaviour |
|---|---|
| Store times out (8 s) or blocks | Row shows "failed"; no retry loop; circuit breaker |
| Two price readings disagree | Refetch once, then "unverified", unranked |
| Pincode not confirmed by the store | "Location not verified" |
| Rule source changed or unreachable | Rule suspended at once |
| Rule without expiry | Rejected at insert |
| Selector drift (field fill rate drops) | Adapter disabled, alert |

### Refresh and caching

| Data | Lifetime | Key includes |
|---|---|---|
| Price and stock | 10 min | URL, pincode |
| Offer rules | re-checked daily, hard expiry | rule id, version |
| Gift card and cashback rates | re-checked daily | seller, brand |
| Seller and GSTIN | 30 days | GSTIN or seller id |
| Variant identity | until corrected | GTIN or model + variant |

### Cost per search (estimate, not measured)

AlterLab list price is $0.0002 to $0.004 per request by tier. With local fetch for most stores and about three paid fetches, expect $0.001 to $0.012. Search API queries (up to three) are extra; I did not check their price. Offers add no paid calls. Measure with `provider_usage` in Phase 3.

## 5. Database

Reuse: `canonical_products`, `retailer_listings`, `price_observations`, `decision_traces`, `review_queue`, `provider_usage`, `gstin_cache`, `domain_reputation`.

**`offer_rules`** (replaces `bank_offer_rules`; gift cards and cashback are rows here, not separate tables)
`id, version, kind (coupon|card|upi|wallet|giftcard|cashback|student|store), issuer, instrument_id, store_domains[], product_scope, benefit (instant|cashback|points|coins|voucher), value, is_percent, cap, min_spend, per_user_limit, denominations[], fee, emi_terms jsonb, stacks_with[], exclusions, clause_verbatim, source_url, fetched_at, source_hash, valid_from, valid_to NOT NULL, status (draft|approved|suspended), approved_at`

**`stores`** (the registry)
`domain, name, categories[], terms_status (api|allowed|restricted|unknown), enabled, accepted_instruments jsonb, accepted_source_url, checked_at, adapter`

**`price_observations`**, added columns: `pincode, pincode_confirmed (yes|no|na), method, price_kind (selling|mrp|delivery|platform_fee)`

**`locations`**: `install_id, pincode, lat, lng, city, updated_at, version, set_from`

**No server table for the user's cards and UPI apps.** The client keeps the ids (bank and product name only) and sends them with a search. Never card numbers.

## 6. Location

1. Ask for browser location permission on a user action.
2. Server finds the pincode whose boundary contains the point (bounding box, then ray casting; no PostGIS, no third-party geocoder).
3. Show it and ask the user to confirm or change it.
4. Denied or no result: ask for a pincode. No default anywhere.

## 7. Trust and LLM rules

- Product reviews and seller reviews are separate blocks, each with counts and links.
- Signals: rating spread, volume, repeated complaints, duplicate or burst patterns, authorised-seller listing, returns, warranty, GST status. Reuse `seller/risk.py` and `seller/gstin.py`. A valid GSTIN is not shown as proof of honesty.
- Below the minimum sample: "not enough data".
- The LLM may draft an offer rule from terms text, group review complaints citing review ids, and answer same, different or unsure. It never supplies a number. A person approves every rule.

## 8. UI

One column, mobile first, using the existing components.

1. **Best deal:** pay now, get back later, numbered steps, "you lose this if".
2. **Filters:** card, UPI, gift card, cashback.
3. **Price ladder:** list price, then each saving as a step down. Tap a step for its clause and link (existing `Sheet`).
4. **All sellers:** price, delivery, checked time, and the coverage line (checked, matched, no match, failed, not permitted).
5. **Trust:** verdict with its basis.
6. **Alternatives:** separate, titled "Alternatives: not the same product", five at most.

Character comes from the ladder animation and clear type. One accent colour. No gradients, glass, sparkles or emoji. Animation respects `prefers-reduced-motion`; filters and steps work by keyboard.

## 9. Roadmap

Each phase needs its tests passing before the next starts.

| Phase | Work | Done when |
|---|---|---|
| 0 Safety and honesty | `PLAN.md` phase 0, plus auth on vault and review endpoints, SSRF block, localhost binding; golden-set script | No unsourced value shown; no unconfirmed row highlighted; security tests pass |
| 1 Location | One source of truth, pincode on every row and key | Same pincode through extension to web; no default in code |
| 2 Matching | Gates and mandatory attributes, comparator in the live path | No wrong product in the exact list on the golden set |
| 3 Sellers and prices | `stores` registry, adapters, consensus, routed fetch, coverage report | Measured price accuracy and seller count reported |
| 4 Savings engine | `offer_rules`, curation screen, stacking engine | Offer arithmetic tests 100%; every counted saving has source and expiry |
| 5 UI | Section 8 | Keyboard and mobile checks pass |
| 6 Trust | Section 7 | Every claim links to its data |
| 7 Alternatives | Phones only | Every listed spec has a maker-site source |
| 8 Acceptance | 100 products, three pincodes | Report with sample sizes and measured numbers |

The golden set starts small in Phase 0 and grows; it is run after every phase.

Subagents, project skills and the test hook from the earlier brief are created in Phase 0.

## 10. Decisions needed from you

1. Flipkart and Amazon terms restrict automated reading, and the app does it today. Keep it (user-opened page through the extension only, or also server fetches), or limit to APIs?
2. Who approves offer rules, and will you apply for the Flipkart, Woohoo and Hubble programmes?
3. Approve architecture B and Phase 0?

## Not verified

Croma, Amazon and Zingoy terms pages (refused or down). Reliance Digital, Vijay Sales, Tata CLiQ, HDFC, Axis, UNiDAYS terms (not read). Flipkart terms read only in part. Affiliate signup status and Creators API rules come from third parties. No new API was called. Pincode boundary download not tested.

## 11. Architecture v2 (2026-12-14, replaces the recommendation in section 4 where they differ)

Approved on 2026-12-14: architecture B and Phase 0. No server fetching of Amazon or Flipkart. Voucher and checkout payments modelled separately, with memberships, reward points and used caps. Offer rules are approved by the owner.

Changed on 2026-12-18 by the owner: the server now reads Amazon and Flipkart product pages like any other store (robots.txt still applies: `/dp/` and `/p/` pages are allowed, Flipkart `/search?` is not). Their terms restrict automated reading; the owner accepts that risk.

### Idea

Do not try to out-scrape anyone. Collect from sources that cannot block us, and make the user's own browser the source for stores we must not fetch.

| Layer | Source | Ranks? |
|---|---|---|
| L0 | Extension, page the user opened (Amazon, Flipkart, any store): price, stock, delivery, offers at their pincode | Yes |
| L1 | Open agent catalogs: Shopify Global Catalog (UCP) | Yes, after seller and variant gates |
| L2 | Merchant structured data on stores whose robots and terms allow it (JSON-LD, Shopify and WooCommerce feeds) | Yes |
| L3 | Affiliate and partner APIs, when approved | Yes |
| L4 | Google Shopping provider: tells us who else sells it | No. "Open to confirm" |

**Confirm loop.** An "open to confirm" row opens the store. The extension reads the page, the variant gate runs, and the row in the dashboard becomes ranked. This turns the fetch restriction into one click.

**Where the model is used.** Query rewriting, same / different / unsure, drafting offer rules from terms text, grouping review complaints. Never prices, never arithmetic, never browsing at search time. The "loop" that keeps the system accurate is the golden-set run after every change, not an autonomous agent.

### Measured: Shopify Global Catalog (one run, 2026-12-14, three queries, ships_to IN)

| Query | Result |
|---|---|
| boAt Airdopes 141 | Brand store plus at least five other Indian sellers, INR, 1.05 s |
| Mamaearth vitamin C face wash | Brand store, INR, 0.51 s; sizes differ from the query (150 ml), so the variant gate is required |
| Galaxy S26 FE 256GB | Mostly foreign stores and currencies; one INR listing from an unknown seller |

Cost: none, no key. Terms: price and availability cached at most 10 minutes, no standing product index or database without consent, no bulk harvesting, keep attribution links. So these prices are never written to `price_observations`. Production needs our own hosted agent profile; the test used Shopify's example profile. Verdict: strong for D2C, beauty, accessories; weak for flagship electronics.

### Proposed, not approved: shared observations

With opt-in, an extension observation (URL, price, pincode, time, variant; no account or history) could serve other users as "seen by a shopper N minutes ago". Rank only when two different installs agree. This is how we would cover Amazon and Flipkart without server fetching. It needs your decision on consent and on the store terms risk. Not built.

### Flipkart Affiliate

Sign-up status could not be confirmed: the home page shows only a login, the registration URL returned HTTP 400. Do not plan on it.

## 12. Code changes

### Phase 0, safety and honesty (in progress)

| # | Change | Where |
|---|---|---|
| 0.1 | Protect vault, domain review and feedback endpoints | `api/v1/routes.py` |
| 0.2 | Block private and non-http targets before any server fetch | new guard, used by URL endpoints |
| 0.3 | Bind API and service ports to 127.0.0.1 | `launch.ps1`, `docker-compose.yml` |
| 0.4 | Never treat placeholder SKUs as identity | `services/product_matcher.py` |
| 0.5 | No server fetch of Amazon or Flipkart | fetch entry points |
| 0.6 | Only gate-confirmed rows ranked or highlighted | `extension/content_script.js`, `product/[id]/page.tsx`, `services/store_ranker.py` |
| 0.7 | Remove invented values (trust, warranty, ETA, returns, `1000`, exchange quotes) | `store_ranker.py`, `page.tsx` |
| 0.8 | LLM numbers never become a price | `universal_scraper.py`, `routes.py`, `content_script.js` |

### Later phases

| Phase | Change | Where |
|---|---|---|
| 1 | One location record, pincode on rows and cache keys | `routes.py`, `worker.py`, `shopping_discovery.py`, extension |
| 2 | Comparator on the live path, gated on precision and recall | `matching/`, `shopping_discovery.py` |
| 3 | Shopify catalog source, store registry, coverage report | new `discovery/shopify_catalog.py` |
| 4 | `offer_rules`, two-leg stacking with caps and memberships | `pricing/offers.py` |

## 13. Changes after independent review (2026-12-14)

| Finding | Change |
|---|---|
| The real edge is wallet-aware stacking on the open page; it needs no crawl or cross-store match | Do phase 4 (savings) before phases 2 and 3 |
| No win metric | Add: share of 100 golden products where our effective price is correct and no higher than Save8's |
| Most Serper rows are google.com links, so Amazon and Flipkart may not appear at all | Add store-search links the user clicks |
| Confirm loop has no mechanism | Dashboard link carries a job id; the extension posts the observation back; the row updates over SSE |
| Shared observations are easy to fake and there is no install identity | Dropped from section 11 |

### Phase 0 status

Branch `claude/phase0-safety`, 2026-12-14. `pytest -q`: 278 passed. `npx tsc --noEmit`: no errors. Tests are in `test_phase0_safety.py` (S) and `test_phase0_review.py` (R). Nothing was tried in a real browser or on the real database.

| Done | Proof |
|---|---|
| Server refuses private, non-http, Amazon and Flipkart addresses (short links included) in each fetcher | R `test_every_fetcher_refuses`; it fails with the guard switched off |
| Each redirect hop is checked before it is requested | R `..._checks_each_redirect`, `test_browser_requests_are_checked`, `test_every_browser_fetch_installs_the_guard` |
| Foreign origin and foreign host refused; ports published on 127.0.0.1 | S `test_api_refuses_foreign_origin_and_host`; search of `docker-compose.yml`, `launch.ps1` |
| Placeholder SKUs are not identity; listings merge by title only on identical words and attributes | S `test_placeholder_sku_...`; R `test_different_words_never_merge` and the three after it |
| Rows that are not confirmed cannot win | S `test_quote_that_cannot_be_gated_...`; R `test_unconfirmed_current_listing_cannot_win` |
| Listed default trust, warranty, return, ETA and fee texts removed | R `test_no_default_claims_remain_in_the_source` (a banned-phrase search, not proof that no other default exists) |
| Amazon and Flipkart search hits: "open to confirm", no price, unranked | R `test_amazon_and_flipkart_hits_become_unpriced_confirm_links` |
| Models never read bank offers or card terms; earlier cached and graph rules are ignored | R `..._never_read_by_a_model`, `test_card_terms_cached_...`, `test_stored_graph_rules_...` |
| Dead extension fetchers and offscreen page removed; extension compare goes through the background worker | Search and `node --check`. No automated test |
| Migration 008 unverifies saved listings and sets aside saved bank offers | R `test_migration_...` on SQLite only. **Not run on Postgres**; it runs at the next app start |

Still open:
- Vault, domain review and feedback endpoints have no authentication (item 0.1 is only the origin and host check). Any local process can call the API; any installed extension passes unless `EXTENSION_IDS` is set.
- DNS rebinding between the address check and the connection. In the browser fetchers, redirects of page sub-resources are not re-checked.
- Models still read variant attributes, invoices, review signals and product identity.
- Delivery fee 0 still means "none seen". Card processing fee falls back to 0. The extension assumes first-party seller names on Croma and Reliance Digital, and `croma.py` on Croma. `seller/risk.py` starts from 75 when it has reviews. `seller_forensics.py` still warns that warranty claims may be rejected for unknown sellers.
- Other stores are still fetched with browser impersonation and AlterLab, before the store terms registry exists.
- The pincode 411001 default is still in the code (Phase 1).
