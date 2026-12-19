# OneStop — Complete Engineering Context & Architecture Handover

**Repository:** `https://github.com/adityaazarekar/OneStop`  
**Active Branch / HEAD:** `claude/v6-runtime-fixes` @ `72a3763` (built on `v6` `9419bd6` → `v5` `8366d67` → `v4` `907f25b`)  
**Workspace Root (Windows 11):** `d:\Projects\Projects\OneStop`

---

## 1. Vision, Mission & Product Promise

**Vision:** India-first shopping decision engine and price intelligence platform across all Indian e-commerce stores (Amazon.in, Flipkart, Croma, Reliance Digital, Vijay Sales, Tata CLiQ, Myntra, Nykaa, JioMart, Meesho, D2C Shopify/WooCommerce stores).

**Product Promise:** Given any product URL in India (via Chrome MV3 extension on a live PDP or direct URL paste on the Next.js dashboard), return the **verified best place to buy the exact variant**:
1. Live prices from every store listing that exact variant.
2. Verified bank/card/UPI offers and deterministic checkout payment math (`payable_now` strictly separated from post-purchase cashback/points).
3. Seller & review trust signals (where sufficient real data exists).
4. Ranked recommendation with a visible cost breakdown — **when unsure, abstain and explain. Never guess.**

---

## 2. Hard Invariants (NEVER Violate)

1. **Exact-Variant Precision Over Recall (P0 Rule):** A listing may be labeled `exact_match` ONLY if core model, color, size, storage/RAM, pack quantity, and condition are verified identical. A cheaper wrong variant winning `lowest_verified_price` is a P0 bug.
2. **Asymmetric Trust:** Deterministic Python code always overrides ML/LLMs. An LLM verdict can NEVER overturn a deterministic `MISMATCH`, and can promote `UNKNOWN → MATCH` only with verbatim quoted substrings verified present in both inputs.
3. **Zero Fake / Mock Data & Zero Unverified Values in UI:** Every extracted field carries `{value, source_url, fetched_at, method, verified}`. Unverified or stale fields render as `"not verified"` / `"Needs review"` and are excluded from math and winner selection.
4. **Winner Guardrail:** ONLY listings that are `EXACT` + `in_stock` + `Verified` (multi-source consensus `>= 2` distinct `SourceFamily` values with 0 conflicts) + passing cluster MAD price truth + `supported` store tier (`>= 95%` live accuracy; `< 85%` = `limited_support`) + non-experimental may win `lowest_verified_price`. **Zero `SINGLE_SOURCE` or `CONFLICT` prices may ever win.**
5. **No Hardcoded Category/Keyword/Retailer Dictionaries for Matching:** Attribute *types* come from the closed `AttrKind` schema; attribute *values* are open-vocabulary. Equivalences (e.g., `"Midnight" = "black"`) live only in the human-reviewed `attribute_aliases` DB table.
6. **Byte-Identical DOM Extractor:** `shared/dom_extractor.js` and `extension/dom_extractor.js` MUST stay byte-identical (verified via `fc.exe /b shared\dom_extractor.js extension\dom_extractor.js`).
7. **Secrets & Paid API Hygiene:**
   - Keys strictly in `.env` (gitignored via `*.env`); placeholders in `.env.example`. Never log, print, or commit keys.
   - Production calls paid APIs directly via `httpx` — **never depends on MCP servers at runtime**.
   - Every paid integration has: feature flag (default `false`), per-domain + global daily cap, per-URL/per-ID cache, cost logging (`provider_usage` + `decision_traces.cost_json`), and **no retry loops** on failures.
8. **Honest Reporting:** Never report accuracy measured on synthetic datasets as live accuracy. Always separate *measured live*, *tested on fixtures*, and *still unverified*.
9. **No Network in Unit Tests:** CI/pytest replays saved fixtures (`SERP_MODE=replay`, recorded AlterLab/GSTIN/HTML snapshots).

---

## 3. Tech Stack & Runtime Environment

| Layer | Technology / Exact Versions |
|---|---|
| **Backend API** | Python 3.11 (`backend/.venv/Scripts/python.exe`), FastAPI `>=0.115,<1`, Uvicorn, Pydantic v2, `pydantic-settings` |
| **Database & Migrations** | PostgreSQL 16 + TimescaleDB (`timescale/timescaledb:latest-pg16`), SQLAlchemy `2.0` async (`asyncpg`), Alembic (`001`–`006`) |
| **Cache & Async Queue** | Redis 7 Alpine (`redis:7-alpine`), `redis.asyncio`, `arq>=0.26` + in-process SSE event bus fallback |
| **Scraping & Parsing** | `curl-cffi` (Chrome TLS impersonation), `scrapling[fetchers]`, `crawl4ai`, `playwright` + `patchright` Chromium (in Docker), `selectolax` (`LexborHTMLParser`), `beautifulsoup4`, `extruct`, `trafilatura`, `price-parser`, `pdfplumber` |
| **Matching & Math** | `pint>=0.24` (physical units), `webcolors>=24.8` (CIELAB ΔE), `rapidfuzz>=3.9`, `numpy`, `imagehash`, Python `Decimal` |
| **LLM & Search** | OpenRouter (`openai` SDK + `instructor`, default model `google/gemini-3.5-flash-lite`), local SearXNG (`:8080`), Serper Shopping/Search API, AlterLab Scrape API, GSTIN API (`gstinapi.in`), Flipkart Affiliate v1.0 client |
| **Frontend Dashboard** | Next.js `15.0.3` (App Router), React `18.3.1`, TypeScript `5.6.3`, TailwindCSS `3.4.15`, Recharts `2.13.3`, `lucide-react` |
| **Browser Extension** | Chrome Manifest V3 (`extension/`: `manifest.json`, `background.js`, `content_script.js`, `dom_extractor.js`, `offscreen.html/js`, `popup.html/js`) |
| **Testing** | `pytest`, `pytest-asyncio`, `pytest-cov`, `hypothesis` (property-based generative testing) |

### Local Ports & Critical Windows Setup
- **PostgreSQL (TimescaleDB):** Host port **`5433`** → container `5432` (mapped to `5433` to avoid colliding with local Windows Postgres). Connection: `postgresql+asyncpg://onestop:onestop_dev@localhost:5433/onestop`
- **Redis:** `localhost:6379`
- **SearXNG:** `http://localhost:8080` (engines enabled in `searxng/settings.yml`: `google`, `bing`, `duckduckgo`, `brave`, `startpage`, `mojeek`, `qwant`)
- **FastAPI Backend:** `http://localhost:8000` (Swagger: `/docs`, Health: `/health`, Live Oracle/Routing Metrics: `/health/metrics`)
- **Next.js Dashboard:** `http://localhost:3000` (Oracle & Routing UI: `/oracle`, Vault: `/vault`, Product page: `/product/[id]`)
- **Toolchain Isolation (`scripts/dev-env.ps1`):** Always dot-source `. .\scripts\dev-env.ps1` before running Python/pip/pytest. Redirects `PIP_CACHE_DIR`, `TEMP`, `PLAYWRIGHT_BROWSERS_PATH`, `HF_HOME`, `CRAWL4_AI_BASE_DIRECTORY`, `XDG_CACHE_HOME`, and `TLDEXTRACT_CACHE` into `.toolchain/` inside the project folder (never fills `C:\`).
- **One-Click Launcher:** `.\launch.ps1` / `launch.bat` (stops via `.\launch.ps1 -Stop`).

---

## 4. Complete Codebase & Architecture Map

### A. Exact-Variant Matching Engine (`backend/app/matching/`)
- `contracts.py` — Pydantic v2 contracts: `Verdict`, `Source` (precedence `DOM_SELECTED > URL_PARAM > JSONLD > HYDRATION > TITLE_PARSE > LLM_SPAN`), `AttrKind` (`QUANTITY`, `COUNT`, `COLOR`, `SIZE`, `IDENT`, `ENUM`, `SET`), `Evidence`, `Attr`, `VariantSpec`, `AttrDiff`, `Bucket` (`EXACT`, `UNVERIFIED`, `VARIANT`, `REJECTED`), `MatchDecision`, `verify_llm_span`.
- `normalize.py` — Pure `pint` conversions (storage dual-base `1TB == 1000GB == 1024GB`, composite `8GB+256GB`), pack parsing (`2 x 500 ml` vs `1 L` → pack config differs, unit price computed), `webcolors` + CIELAB ΔE `< 5` + DB aliases, size systems (`UK`/`US`/`EU`/`ALPHA`), condition normalization.
- `comparator.py` — Pure 0-I/O `decide(src, cand) -> MatchDecision` (<0.06ms p95). Enforces GTIN collision guardrail (`gtin_collision_suspect` / `gtin_attr_conflict` → `UNVERIFIED`, never `EXACT`).
- `spec_builder.py` — Builds `VariantSpec` from DOM/scraper payloads; emits explicit `UNKNOWN` when multi-variant color/size is unselected (never defaults to parent). Protects `4G`/`5G` from being parsed as grams.
- `llm_extractor.py` — Span-grounded PDP extraction; drops any attribute whose span is not a verbatim substring of raw page text (`0.0%` hallucinated span rate).
- `retrieval.py` — 3-channel hybrid retrieval (exact GTIN/MPN + BM25/`pg_trgm` + dense text) fused via RRF (`k=60`).
- `router.py` — Isotonic PAVA calibrator + Three-Band Router (`HIGH` auto-accept, `LOW` auto-reject, `MEDIUM` escalate) + `StageCEscalationAgent` (4-round search cap, dual verbatim quote checks).
- `distill.py` — CPU cross-encoder `DistilledPairMatcher` with barcode dropout (`p=0.3`), GTIN-name collision guardrail, and `leakfree_evaluation()`.
- `split.py` — Family-disjoint dataset splitting (`brand|sorted_core_model_tokens`) and overlap/near-duplicate audit (`scripts/audit_leakage.py`).
- `shadow.py` — Phase 0c shadow logger (`SHADOW_MODE=false` default): logs exact-variant comparator verdicts alongside legacy `classify_store_candidate` in `decision_traces(mode="shadow")` without altering live output.

### B. Ingestion, Fetch Funnel, Adapters & Live Oracle (`backend/app/fetch/`)
- `contracts.py` — `VerifiedField`, `FetchResult`, `FetchProvider` protocol, `FetchAttempt`, `FunnelOutcome`.
- `guards.py` — `DomainLimiter` (per-domain concurrency & min interval), `CircuitBreaker` (per `(provider, domain)`), Indian/Western `price_in_page_text` verbatim span check, `compare_tier_prices`.
- `stores.py` — `InMemory*` & `Db*` (`FetchCache`, `UsageStore`, `GstinCache`). Failures and block pages are NEVER cached.
- `providers.py` — `LocalProvider` (`curl_cffi` Chrome impersonation + proxy support), `ExtensionPayloadProvider` (user IP DOM HTML), `StubProvider` (vendor-agnostic slot for Zyte/etc.), `FetchFunnel`.
- `alterlab.py` — Tier E `AlterLabProvider`: `POST https://api.alterlab.io/api/v1/scrape`, `X-API-Key`, `sync=true`, `sync_policy="wait_until_deadline"`, `formats=["html"]`, `include_raw_html=true`, `advanced.proxy_country="IN"`, `cost_controls={max_credits, prefer_cost: true, fail_fast: true}`. Credits in microcents (`1,000,000 = $1.00`). Public pages only, no cookies/PII, single attempt.
- `routing.py` — Step 5 Per-Domain Routing (`DomainRoutePolicy`, `RoutedFetchFunnel`), replacing global `ALTERLAB_ENABLED`:
  - `flipkart.com`, `vijaysales.com`, `reliancedigital.in` → `["local"]` only (`alterlab_enabled=False`, `$0`).
  - `croma.com`, `myntra.com`, `amazon.in` → `["local", "alterlab"]` fallback only when `local` blocks, bounded by per-domain `50,000 µ¢` and global `200,000 µ¢` daily caps. Overridable via `DOMAIN_ROUTING_OVERRIDES_JSON`.
- `adapters.py` — Tier A JSON-LD (`json.JSONDecoder(strict=False).raw_decode` + verbatim span checks), Tier B versioned adapters with daily canary URLs for **10 Indian stores** (`amazon_in`, `flipkart`, `myntra`, `croma`, `reliance_digital`, `tatacliq`, `vijaysales`, `nykaa`, `jiomart`, `meesho`), untrusted `validate_alterlab_extract_payload`, and `reconcile_two_tiers` (agreement raises confidence; disagreement marks `needs_review=True`).
- `benchmark.py` + `scripts/live_benchmark.py` — Step 1 Live Ground-Truth Benchmark (`--mode replay|live`), per-store/per-tier exact `Decimal` price/stock/seller/variant accuracy, abstain/block rate, latency, microcent cost, dated raw HTML snapshot storage (`backend/tests/fixtures/live_snapshots/`), and `meets_support_gate` (`>=95%` `supported`, `<85%` `limited_support`).
- `oracle.py` — Step 4 Extension Live Oracle: triggered in background on `POST /api/v1/analyze-client-payload`, runs server funnel on the same public URL, compares within `max(Rs 10, 0.5%)`, writes to `oracle_checks`, auto-saves disagreement HTML to `data/oracle_disagreements/<store>/` (gitignored), exposes per-store agreement & 200-check gate on `GET /health/metrics`.

### C. Pricing, Consensus, Offers & Ranking (`backend/app/pricing/`, `backend/app/ranking/`)
- `pricing/context.py` — Step 2 `SourceFamily` (`page_dom`, `structured_data`, `serp`, `official_feed`, `extension_oracle`), `PriceContext` (`pincode`, `seller`, `condition`, `selected_variant`, `currency`), `PriceObservation`, `is_fresh`, `same_context`, `format_as_of`.
- `pricing/consensus.py` — Step 3 pure `Decimal` `resolve(obs)` clustering within `max(Rs 10, 0.5%)` → `VERIFIED` (`>=2` distinct families, 0 conflicts, `can_win=True`), `SINGLE_SOURCE` (`Unconfirmed`, `can_win=False`), `CONFLICT` (`Needs review`, both values exposed, `can_win=False`), `NO_FRESH_DATA`.
- `pricing/truth.py` — Phase 2 cluster median + MAD (`1.4826` robust scale) outlier detection (`assess_cluster`) + `evaluate_cart_agreement` (within `Rs 100`).
- `pricing/offers.py` — Phase 4 versioned bank/card/UPI rules + `ingest_terms_markdown_to_rule` + 5-gate deterministic `Decimal` payment engine (Gate 1 approval/dates/span/reject `"upto"` & cross-sell; Gate 2 owned instrument; Gate 3 min spend; Gate 4 cap & EMI fees; Gate 5 mandatory fees → `payable_now` separate from `post_purchase_value`).
- `ranking/engine.py` — Phase 6 & Step 9 `sanitize_and_rank_listings`: enforces 0 unverified values in UI, Step 3 consensus, Step 1 `limited_support` exclusion, composite INR ranking cost (`payable_now + risk + delivery + return_policy`), `(url, pincode)` short-TTL cache, and SSE verdict stream.

### D. Discovery, Official Feeds, Seller Risk, Workers & Ops
- `discovery/serper_client.py` — Serper Shopping client (`SERP_MODE=live|replay`), max 3 queries/product derived from `VariantSpec`, lead gating.
- `discovery/coverage.py` — Query rewriting, transactional PDP gate (price + Add to Cart/Buy Now CTA), aggregator blocklist (`mysmartprice`, `91mobiles`, `smartprix`, `cashkaro`, etc.), root-domain dedupe, human-approved `review_queue` negative mining under Phase 0 family-disjoint discipline.
- `discovery/serp_source.py` — Step 6 parses Serper Shopping into `SourceFamily.SERP` observations, mapping merchant `source` names even when `link` is `google.com/search?ibp=oshop...`, rejecting refurbished/foreign cards and non-exact variants.
- `feeds/flipkart_affiliate.py` — Step 8 Flipkart Affiliate v1.0 client (`Fk-Affiliate-Id`, `Fk-Affiliate-Token`, `FLIPKART_AFFILIATE_ENABLED=false` default, daily cap `500`, per-FSN cache, emits `SourceFamily.OFFICIAL_FEED`; documents exact fields returned vs omitted).
- `seller/gstin.py` & `seller/risk.py` — Offline mod-36 GSTIN checksum + `gstinapi.in` client (30-day cache, hard stop at `70/75`, sandbox `00AAAAA0000A1ZT` verified at 0 credits) + explainable review/seller risk (MinHash near-dups, 48h bursts, rating J-curve, negative keywords, `"insufficient_data"` below 5 reviews). *(De-scoped from further expansion until Steps 1–6 gates pass.)*
- `tasks/catalog_refresh.py` — Step 7 `CatalogRefreshService` + ARQ cron job (`arq_refresh_popular_catalog`), refreshes popular products by `lookup_count DESC`, serves fresh hits with 0 network calls (`lookup_catalog_or_fetch`), computes cost/product/day.
- `worker.py` — ARQ worker + in-process SSE Pub/Sub bus (`publish_sse_event`, `stream_job_events`) for `compare-all-stores` / `stream-compare/{job_id}` (updated in `72a3763` with live `progress` events per store).
- `ops/metrics.py` — Per-adapter `AdapterMetricsRegistry`, `check_drift_alerts`, and `run_nightly_regression_gate` (enforces both synthetic consistency floors and real `live_truth.jsonl` snapshot regression).

### E. Legacy / Core Pipeline Services (`backend/app/services/`, `backend/app/scrapers/`)
- `scrapers/`: `base_scraper.py` (pooled `curl_cffi`, block-page detector, Playwright fallback), `amazon_in.py`, `flipkart.py`, `croma.py`, `reliance_digital.py`, `generic.py`.
- `services/`: `shopping_discovery.py` (updated heavily in `72a3763`: short + `site:` queries, drops homepages/listing pages/redirects/foreign storefronts, keeps finished quotes on timeout, runs shadow mode), `product_identity.py` (updated in `72a3763`: handles jar counts, spaced model codes, commas after model numbers, noun-less titles, codeless-title page confirmation), `product_matcher.py`, `universal_scraper.py` (Tier 0 Shopify/Woo JSON, Tier 1 Scrapling+extruct + malformed JSON-LD handling, Tier 2 stealth, Tier 3 LLM), `store_ranker.py`, `card_optimizer.py`, `offer_stack_engine.py`, `buy_wait_engine.py`, `exchange_arbitrage.py`, `kg_service.py`, `live_terms_engine.py`, `llm_parser.py`, `quick_commerce_engine.py`, `rate_guard.py`, `seller_forensics.py`, `vault_service.py`.

### F. Database Schema (Alembic Migrations `001`–`006`)
- `001_initial_schema.py` — `canonical_products`, `retailer_listings`, `price_observations` (Timescale hypertable), `credit_cards`, `bank_offer_rules`, `authorized_sellers`, `warranty_vault`.
- `002_temporal_knowledge_graph.py` — Temporal KG tables.
- `003_price_obs_index.py` — Price observation indexing.
- `004_matching_tables.py` — `attribute_aliases`, `serp_cache`, `decision_traces`, `review_queue`.
- `005_provider_usage_and_trace_cost.py` — `decision_traces.mode` / `cost_json`, `provider_usage`, `gstin_cache`, `fetch_cache`.
- `006_oracle_and_catalog.py` — `oracle_checks`, `catalog_products`, `catalog_price_observations`.

### G. REST Endpoints (`backend/app/api/v1/routes.py` & `main.py`)
- `GET /health` | `GET /health/metrics` (oracle agreement, live-truth support tiers, domain routing)
- `POST /api/v1/analyze-client-payload` (extension primary endpoint; fires background oracle check)
- `POST /api/v1/analyze-url` | `POST /api/v1/calculate-effective-price`
- `POST /api/v1/discover-stores` | `POST /api/v1/compare-all-stores` | `GET /api/v1/stream-compare/{job_id}` (SSE with `progress`, `store_quote`, `quick_commerce_quote`, `complete`)
- `GET /api/v1/products/recent` | `GET /api/v1/products/{canonical_id}` | `GET /api/v1/products/{canonical_id}/history`
- `GET /api/v1/cards` | `POST /api/v1/vault/upload-invoice` | `GET /api/v1/vault/items` | `POST /api/v1/compare-exchange`
- `POST /api/v1/matching/stage1` | `POST /api/v1/matching/feedback` | `GET /api/v1/matching/traces`

### H. Frontend (`frontend/src/`) & Chrome MV3 Extension (`extension/`)
- `frontend/src/app/page.tsx` — Landing & URL analyzer (updated in `72a3763`).
- `frontend/src/app/product/[id]/page.tsx` + `components/CompareProgress.tsx` — Auto-starts cross-store comparison on open with live per-store progress panel (`72a3763`).
- `frontend/src/components/HonestListingCard.tsx` — Displays `Verified` / `Unconfirmed` / `Needs review`, agreeing sources, conflicting prices, `"as of"` time, `"Limited support"` badge; never shows unconfirmed as best price.
- `frontend/src/app/oracle/page.tsx` — Live Extension Oracle agreement table, live-truth benchmark table, and per-domain routing table (reads `/health/metrics`).
- `frontend/src/app/vault/page.tsx` — Warranty Vault UI.
- `extension/` — MV3 extension (`manifest.json`, `background.js`, `content_script.js`, `dom_extractor.js` [byte-identical to `shared/dom_extractor.js`], `offscreen.html/js`, `popup.html/js`).

---

## 5. Battle-Tested Tricks, Discoveries & Methodologies Adopted

1. **Croma & Myntra Malformed JSON-LD Trick:** Real live Croma PDPs embed unescaped newlines inside `"description"` AND emit a stray trailing `}` brace (`JSONDecodeError: Extra data`) at the end of `<script type="application/ld+json">`. Using `json.JSONDecoder(strict=False).raw_decode(txt.lstrip())` + verbatim span checks took Croma from `0%` to `100%` and Myntra from `50%` to `100%` on real saved snapshots.
2. **Amazon False Out-of-Stock Trap:** Checking `"out of stock" in html.lower()` across 1.7–2.4 MB Amazon HTML false-triggers on JS bundle strings even when `#availability` says `"In stock"`. Fix: decompose `<script>, <style>, <noscript>` first and check `#availability` + `.priceToPay` directly (took Amazon stock accuracy from `33.3%` to `100%`).
3. **AlterLab `sync_policy` & Microcents Trap:** Sending `sync: true` without `"sync_policy": "wait_until_deadline"` causes early `HTTP 202` async handoffs on protected sites (Amazon), occupying `X-AlterLab-Concurrency-Limit` slots and triggering `429` on subsequent calls. Also, AlterLab `credits` are **microcents** (`1,000,000 = $1.00`; Tier 1 = `200`, Tier 2 = `300`, Browser Tier 4 = `4,000`).
4. **Serper `/shopping` 2026 Behavior:** Serper `/shopping` often returns `link: null` or `https://www.google.com/search?ibp=oshop&...` instead of direct merchant URLs, and mixes in refurbished merchants (`Cashify`, `Budli`) and foreign currency cards (`desertcart`, `ubuy`). We use `/shopping` as a `serp`-family price cross-source (normalizing merchant `source` names + filtering refurbs/FX + enforcing `decide() == EXACT`), while local SearXNG (`$0`) + organic search supply clean merchant PDP URLs.
5. **Selectolax 1.0+ Breaking Change:** `selectolax.parser.HTMLParser` (Modest backend) raises `ImportError` in Selectolax 1.0+. Always import `from selectolax.lexbor import LexborHTMLParser`.
6. **Hypothesis Scientific Notation & `5G` Unit Bug:** `Decimal.normalize()` emits `1E+3 g` for `1000 g` (breaking idempotence) — strip trailing zeros on fixed-point strings instead. Also guard `4G`/`5G` with negative lookahead `(?![45]G\b)` so `5G` isn't stripped as `5 grams`.
7. **Train/Eval Leakage Elimination:** Previously `mined_pairs.jsonl` (3,200) and `human_audit_300.jsonl` (300) were drawn from the same 64 base products as `golden.jsonl` (64 shared GTINs). Refactored into strictly family-disjoint catalogs (`TR01..TR80` train, `72` golden, `HO01..HO30` held-out, `LT01..LT25` long-tail) verified with `scripts/audit_leakage.py --strict` (0 overlap across families, GTINs, URLs, titles, and near-duplicate titles).
8. **Development-Time Tooling / Plugins Used:**
   - **GSD (Get Stuff Done):** Full brownfield planning artifacts live in `.planning/` (`PROJECT.md`, `REQUIREMENTS.md`, `ROADMAP.md`, `STATE.md`, `config.json`, `codebase/*.md`, `onboarding/SUMMARY.md`).
   - **Gravitas Discipline:** Read before edit, surgical changes, executable verification, never claim unverified metrics.
   - **MCP Servers (dev-time ONLY, never in production):** `context7` (library docs), `playwright` & `ScraplingServer` (live DOM inspection), `markitdown` (PDF T&C ingestion).

---

## 6. Measured Status vs. Still Unverified

### Measured Live (Real Network / Real Snapshots)
- **Step 1 Real-Snapshot Benchmark (`data/live_truth.jsonl`, 15 real Indian PDPs captured 2026-11-30):**
  - `amazon_in` (`3/3`), `flipkart` (`3/3`), `croma` (`3/3`), `myntra` (`2/2`), `reliance_digital` (`2/2`), `vijaysales` (`2/2`): **100.00% exact `Decimal` price accuracy, 0% block rate on `local`, 100% stock accuracy** (after Croma/Myntra/Amazon root-cause fixes).
- **Live API Latency:** Warm `POST /api/v1/matching/stage1` **p50 = 7.1ms, p95 = 22.9ms** (`< 2s` gate). Cold live PDP fetch (`n=15`): **p50 = 1,031ms, p95 = 3,196ms**.
- **Real Paid Spend:** AlterLab Tier 2 measured `300 µ¢` (`$0.0003/lookup`); GSTIN sandbox `00AAAAA0000A1ZT` verified live at `0` credits.
- **Extension Oracle Triggered Live:** Real extension usage already wrote disagreement debug snapshots under `data/oracle_disagreements/` (`blinkit.com`, `flipkart`).

### Verified Offline (Automated Tests)
- At commit `8366d67`: **`156 passed in 53.13s`** (`0 failed`, `0 skipped`, including Hypothesis property tests on `resolve()` and `normalize.py`, plus the active 15-snapshot `live_truth.jsonl` CI gate), `frontend` `npx tsc --noEmit` = `0 errors`, `dom_extractor.js` byte parity = `0 diffs`.
- Commit `72a3763` added `10` new unit tests in `backend/tests/test_discovery_matching.py` (**not yet executed locally after pulling `72a3763`** — run `pytest` first in Claude Code).

### Still Unverified / Open Acceptance Gates (Our Next Priorities)
1. **Expand `data/live_truth.jsonl` with Human-Verified Shopper Cart Data:** Current set has `15` real PDPs (`2–3/store`) verified from fetched HTML rather than `>= 20/store` verified in a logged-in consumer browser.
2. **Accumulate `>= 200` Live Extension-Oracle Checks per Supported Store:** Infrastructure (`oracle_checks`, `/health/metrics`, `/oracle`) is live, and the first 2 disagreement snapshots (`blinkit.com`, `flipkart`) are already captured in `data/oracle_disagreements/` — inspect them to diagnose live extension-vs-server drift and scale to `>= 95%` over `>= 200` checks.
3. **Manual 30-Item Real Cart Checkout Audit:** Gate requires `>= 90%` of displayed checkout prices within `Rs 100` of real checkout carts across logged-in retailer sessions.
4. **Wire New Consensus & Honest UI States Directly into Main `/product/[id]` Flow:** `pricing/consensus.py`, `ranking/engine.py`, `HonestListingCard.tsx`, `fetch/routing.py`, and `tasks/catalog_refresh.py` are implemented and unit-tested, while `shopping_discovery.py` + `product/[id]/page.tsx` still primarily run the `product_matcher.py` / `store_ranker.py` pipeline (with shadow logging). Next major engineering step is cutting the live `/compare-all-stores` + `/product/[id]` path over to `comparator.py` + `consensus.py` + `RoutedFetchFunnel` + `HonestListingCard` once shadow-mode agreement and live-truth gates confirm zero regressions.
5. **Flipkart Affiliate Credentials:** `.env` currently has no `FLIPKART_AFFILIATE_ID` / `FLIPKART_AFFILIATE_TOKEN`; once added, enable `FLIPKART_AFFILIATE_ENABLED=true` to feed `SourceFamily.OFFICIAL_FEED` into consensus.
6. **De-Scoped Until Steps 1–6 Live Gates Pass:** Do NOT extend review analysis, seller-risk scoring beyond what exists, GSTIN calls, quick-commerce, or B2B features.

---

## 7. Quick-Start Commands for Claude Code

```powershell
# 1. Always load isolated toolchain first
. .\scripts\dev-env.ps1

# 2. Start full stack (Docker TimescaleDB:5433, Redis:6379, SearXNG:8080, FastAPI:8000, Next.js:3000)
.\launch.ps1

# 3. Run database migrations
Set-Location backend; alembic upgrade head

# 4. Run full offline test suite (includes real-snapshot live_truth regression + Hypothesis + M1-M8)
pytest -q

# 5. Run live-truth benchmark (CI-safe replay vs budgeted live)
python scripts/live_benchmark.py --mode replay --providers local,alterlab
python scripts/live_benchmark.py --mode live --providers local,alterlab --budget-microcents 20000

# 6. Verify strict train/eval zero-leakage & DOM extractor byte parity
python scripts/audit_leakage.py --strict
fc.exe /b shared\dom_extractor.js extension\dom_extractor.js
```
