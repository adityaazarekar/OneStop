# OneStop accuracy plan (draft, awaiting approval)

Evidence: `docs/AUDIT.md`. One phase at a time. Each starts with failing tests and ends with a fresh-context `verifier` run. Each phase re-runs the golden set and reports counts with sample size.

Order differs from your brief in two places. A short Phase 0 comes first. Matching moves ahead of discovery, because new stores add nothing while no row can be confirmed.

## Phase 0: measure, and stop showing invented facts

- `golden-eval` skill and a script: fixed list of 100 products with URLs, three pincodes, scorecard. Starts from `docs/baseline-2026-12-14.jsonl`.
- Create the other skills, the five agents and the test hook from your brief.
- Remove unsourced delivery, warranty, return, trust and "Verified seller" text. Show "not stated".
- Extension and API stop using LLM `final_net_price`. Price comes from code only.
- LLM buy-box price is accepted only if it appears verbatim in the fetched page.
- Remove the `1000` price fallback and prefilled exchange quotes.

Accept: tests prove no row field lacks a source; no LLM field reaches a price; scorecard runs.

Added after review:

- Only gate-confirmed rows can be ranked or highlighted, quick commerce included. Today the extension highlights the cheapest `unverified` row (`content_script.js:554-607`). Remove the `exact_match` fallbacks (`content_script.js:725`, `page.tsx:277,450`, `schemas/extraction.py:139`).
- LLM bank offers, prices and unchecked attributes are kept out of ranking and matching. A text match in the page is not enough for a price: it could be the MRP or an EMI amount.
- Delete the search-snippet and search-card price paths in the extension. Take no price from a multi-offer block (`lowPrice`) unless it is tied to the selected variant.
- Estimated quick-commerce fees are labelled, or left out of ranking.

## Phase 1: one location

- Record `{pincode, lat, lng, city, updated_at, version, set_from}`, stored server-side per install ID.
- `chrome.storage.local` copy; `externally_connectable` sync limited to our origins; latest explicit change wins by server time.
- "View full analysis" and every API call use the record. No default anywhere; ask when unset.
- Pincode in every price cache key and result row.
- Each adapter returns `pincode_confirmed`. Unconfirmed rows say "location not verified".

Accept: your Phase 1 tests (2 s sync both ways, restart survival, Playwright end to end, grep clean).

- Stored listings and price observations carry pincode and checked-at. Rows from another pincode or past a freshness limit are not ranked. Old rows and caches are invalidated when matching rules change.

## Phase 2: matching that can say yes, and only when right

- The source registry moves here from Phase 3, because the condition rule depends on it.
- Category-mandatory attributes must be present on both sides. Read `itemCondition` and the page's condition text, including "used" and "pre-owned".
- Acceptance needs a minimum confirmed-row count per category and a few hundred shown rows, so 99% means something. Score the highlighted winner in both extension and web. Price checks state sample size and pincode.

- Fix composite size ("8GB RAM, 256GB" equals "8GB + 256GB") and the `5G` unit bug.
- Condition and pack rule: per your answer to question 1.
- Stop storing address and packaging text as variant attributes.
- `match-auditor` near-miss set: sibling model, storage, colour, refurbished, bundle.

Accept: at least 99% of shown rows exact on the hand-checked golden sample; zero near-miss passes; confirmed-row count reported against today's 0.

## Phase 3: find real sellers

- Source registry table with terms status. You approve restricted and unknown entries before use.
- Per-store search for the model number on registry stores, in parallel with timeouts.
- Web search and Serper Shopping as leads only. Resolve a Shopping merchant name to a registry store and search that store.
- Exclude comparison, price-history, coupon and used-goods domains. Unknown domains stay hidden until Phase 5 checks.
- Coverage report: checked, matched, no exact match, out of stock, failed, not permitted.

Accept: no excluded domain in results; real sellers per product compared with your Save8 records; p50 and p95 per store.

## Phase 4: extraction, then offers

4a. One extraction order for every adapter (extension page, API or feed, structured data, DOM, LLM last). Integer paise. Field provenance, raw capture, "checked N minutes ago", top-3 re-check, outlier quarantine, drift disable. Wire `consensus.py` and `RoutedFetchFunnel` into the live path; AlterLab with `max_tier: 4` and `max_age: 0`.

4b. Offer records from store, issuer and gift-card pages only. Deterministic payment paths on `pricing/offers.py`. No LLM in terms-to-number without a verbatim span check.

Accept: price equal to live page in at least 98% of checks within 10 minutes; offer fixtures 100%.

## Phase 5: seller and review checks

As your brief. Uses `seller/gstin.py` and `seller/risk.py`, which exist but are not wired. GSTIN calls cached; 75 free.

## Questions

1. A retail store page that says nothing about condition or pack size: may we treat it as new, single unit, unless the title or URL says otherwise (refurbished, used, open box, pack of N)? Today this blocks every row. Recommendation: yes for registry retail stores only, shown as "condition not stated".
2. Amazon Creators API and Flipkart Affiliate: are you approved for either? No Flipkart credentials are in `.env`.
3. Please hand-pick or approve the 100 golden products, and record Save8 results for them.

## Not installed or not run

- `/gsd-plan-review-convergence` needs a GSD phase setup; this draft got one Codex review pass instead.
- `ask-matt` and `improve-codebase-architecture` are installed but only you can invoke them.
- `/scrape` was not used; the baseline used the app's own pipeline.
