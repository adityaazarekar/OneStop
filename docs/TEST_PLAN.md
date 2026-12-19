# OneStop fresh-start test plan (branch `claude/phase0-safety`, 2026-12-19)

The database and Redis were wiped. Nothing is cached, so every first run is a cold run.

## 0. What changed since the last test (18 commits)

| Area | Change | What to look for |
|---|---|---|
| Matching | Exact-variant gate: a row counts as the same product only if model, colour, size, storage, pack and condition match | Wrong colour, size or "refurbished" rows must not be ranked as the best price |
| No invented values | Default trust, warranty, return, delivery and fee text removed | Fields the store did not state read "not stated" or "not verified" |
| Pincode | No default any more. You type one, the page says whether the store used it | Delivery and quick-commerce rows say "Set your pincode" until you enter one |
| Offers | Savings only from approved offer rules. None exist yet | No bank-offer deduction from store page text; `/offers` needs `ADMIN_TOKEN` |
| Fetching | One engine: fast request, session, pooled browser, paid tier (off) | Fewer blocks; per-store memory of what worked |
| Discovery | Aggregator and price-comparison sites detected and excluded; Reliance and JioMart store search added | No pakkaprice-style rows |
| Prices | LLM can no longer set a price. Price must appear in the fetched page | A price equal to the live page, or no price |
| Extension | Compare now runs in the background worker | Drawer on Amazon and Flipkart pages |

Not in this branch: the variants commit `16531f6` (colour rows and "Other versions"). A different colour may therefore show as a rejected row here.

## 1. Setup

Open `http://localhost:3000` (site) and `http://localhost:8000/docs` (API).

```powershell
docker ps --filter name=onestop --format "{{.Names}} {{.Status}}"
Invoke-RestMethod http://localhost:8000/health
```

Reset between rounds (keeps cards and sellers):

```powershell
docker exec onestop-redis-1 redis-cli flushdb
```

Full wipe: `docker compose -p onestop down -v`, then `up -d --build` and `docker compose -p onestop exec backend python seed.py`.

## 2. What to record for every test

| Field | How |
|---|---|
| Product fetch time | "Product loaded from X in N s" |
| Compare time | "Checked N stores in N s" |
| Stores found / with a price | Progress panel |
| Wrong matches | Any row that is another colour, size, model, bundle or accessory |
| Price check | Open each row's link, compare the price and stock |
| Cold or warm | First run is cold. Repeats can come from cache |

Pass rule: a shown price equals the live page, and no wrong product is ranked best.

Search engines (Google, Brave, Qwant) are often blocked after repeated runs. If rows are unrelated sites, that is search, not matching. Wait, or note it.

## 3. Standalone site: links

Paste each into the home page. Use pincode 411001 (Pune) unless the test says otherwise.
Links come from search results. I opened only those marked **opened**.

### Phones
| # | Product | Link | Look for |
|---|---|---|---|
| 1 | Google Pixel 11 Frost 256 GB, Flipkart (**opened**, ₹89,999) | https://www.flipkart.com/google-pixel-11-frost-256-gb/p/itmc51935a8001b1 | No Pixel 11 Pro, Pixel 10, 512 GB or case in best price |
| 2 | Google Pixel 11 Obsidian, Amazon | https://www.amazon.in/dp/B0HFX8WCNF | Same phone as test 1, other colour: must be labelled, not "exact" |
| 3 | Redmi Note 15 5G Glacier Blue 128 GB | https://www.flipkart.com/redmi-note-15-5g-glacier-blue-128-gb/p/itm7cb24e3c40189 | Redmi Note 15 Pro and Redmi 15 are different models |
| 4 | Redmi Note 15 5G Black 128 GB, Reliance | https://www.reliancedigital.in/product/redmi-note-15-5g-128-gb-8-gb-ram-black-mobile-phone-mk2lxo-9712882 | Non-marketplace start page |
| 5 | Samsung Galaxy S26 FE | https://www.flipkart.com/samsung-galaxy-s26-fe-5g/p/itm5fda03bc227aa | S26, S26+ and S26 Ultra rejected |
| 6 | Nothing Phone 4a 8/128 White, Amazon | https://www.amazon.in/dp/B0GRDC1DYK | Phone 4a Pro is a different model |
| 7 | Apple iPhone 15 Black 128 GB | https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm3234701b0863a | Refurbished and other storage must not win |

### Laptop, audio, TV
| # | Product | Link | Look for |
|---|---|---|---|
| 8 | MacBook Air M4 16/256 (MW0Y3HN/A) | https://www.flipkart.com/apple-macbook-air-m4-16-gb-256-gb-ssd-macos-sequoia-mw0y3hn-a/p/itmad81d112ad068 | Colour and 512 GB variants labelled; Croma and Vijay Sales found |
| 9 | MacBook Air M4, Croma | https://www.croma.com/apple-macbook-air-13-6-inch-m4-16gb-256gb-macos-silver-/p/314066 | Croma as the start page |
| 10 | Sony WH-1000XM5 Black, Reliance | https://www.reliancedigital.in/product/sony-wh-1000xm5-bluetooth-headphone-with-30-hours-battery-life-black-l88xiz | Pink or silver is another colour; XM4 and WF-1000XM5 rejected |
| 11 | Sony WH-1000XM5, Vijay Sales | https://www.vijaysales.com/p/P206834/206834/sony-wh-1000xm5-wireless-industry-leading-noise-canceling-headphones-with-auto-noise-canceling-up-to-30-hours-battery-life-black | Vijay Sales as the start page |
| 12 | boAt Airdopes 141 Gen 2 | https://www.flipkart.com/boat-airdopes-141-gen-2-bluetooth/p/itm441116d221f76 | Original 141, 141 Pro and 141 ANC are different products |
| 13 | Samsung Crystal 4K 43 inch 2025 | https://www.flipkart.com/samsung-crystal-4k-108-cm-43-inch-ultra-hd-4k-led-smart-tizen-tv-2025/p/itmea0269f4a6ac4 | 43 vs 50 vs 55 inch and older year models rejected |

### Home and kitchen
| # | Product | Link | Look for |
|---|---|---|---|
| 14 | Philips HL7713 mixer grinder, Flipkart (**opened**, ₹4,990) | https://www.flipkart.com/philips-hl7713-1000-w-mixer-grinder/p/itme4721fdad3e01?pid=MIXH259ZENPFBBYN | Croma, Reliance, Amazon found; HL7701 and HL1000 rejected |
| 15 | Philips HL7713/02, Croma (₹4,199 seen earlier) | https://www.croma.com/philips-1000-watt-3-jars-mixer-grinder-quickcool-ventilation-technology-black-/p/306898 | Same model, black |
| 16 | Philips HL7713/02, Amazon | https://www.amazon.in/dp/B0HNKMJ7FC | Amazon as the start page |
| 17 | Prestige PIC 20.0 induction cooktop, Flipkart (**opened**, ₹2,450) | https://www.flipkart.com/prestige-pic-20-0-1600-w-induction-cooktop/p/itmd959f18e2dcbe | PIC 20 Neo and WIZ are different models; 1200 W is another version |
| 18 | Prestige PIC 20.0, Reliance (**opened**, ₹2,699, unavailable online) | https://www.reliancedigital.in/product/prestige-pic-200-induction-cooktop | Out-of-stock handling |
| 19 | Prestige PIC 20 Neo, Vijay Sales | https://www.vijaysales.com/p/225068/prestige-pic-20-neo-induction-cooktop-1600w-preset-indian-menus-automatic-voltage-regulator-timer-control-black | Neo must not match test 17 |
| 20 | Prestige Svachh 5 L cooker | https://www.flipkart.com/prestige-svachh-flip-on-5-l-induction-bottom-pressure-cooker/p/itm5d27d27ce057c | Flip-on vs clip-on vs Nakshatra are different |
| 21 | Milton Duo DLX 1000 bottle, Amazon | https://www.amazon.in/dp/B00JDACK3S | 1000 ml only; 500 ml, lids and Amazon.ae rejected |
| 22 | LG 1.5 ton 5 star split AC | https://www.flipkart.com/lg-1-5-ton-5-star-split-dual-inverter-ac-white/p/itmbd3587844b70d | May be out of stock: tests stock display. Other LG ACs are different models |
| 23 | Wakefit 8 inch Queen mattress | https://flipkart.com/wakefit-orthopedic-memory-foam-8-inch-queen-pu-mattress/p/itmd7a35991ada6c | Size and thickness are the whole identity |

### Fashion, beauty, other
| # | Product | Link | Look for |
|---|---|---|---|
| 24 | Louis Philippe grey formal shirt (brand site) | https://louisphilippe.abfrl.in/p/men-light-grey-classic-fit-solid-full-sleeves-formal-shirt-40612779.html?source=plp | Brand read as Louis Philippe; honest "no other store" is fine; no movie or news sites |
| 25 | Casio F-91W-1DG watch | https://www.flipkart.com/casio-f-91w-1dg-youth-f-91w-1q-digital-watch-men/p/itm0dbd35985f508 | Strong model code; F-91WB, F-94W are other models |
| 26 | Levi's 511 mid indigo, brand site | https://levi.in/products/mens-511-mid-indigo-slim-fit-jeans-a66620000 | Size and wash; other-colour rows |
| 27 | Maybelline Fit Me 128 Warm Nude, Nykaa | https://www.nykaa.com/maybelline-new-york-fit-me-matte-poreless-liquid-foundation-128-warm-nude/p/520720 | Shade and size (30 ml vs 18 ml tube) |
| 28 | Maybelline Fit Me tube, Flipkart | https://flipkart.com/maybelline-new-york-fit-me-matte-poreless-liquid-tube-foundation/p/itm27d11a51b0f76 | Different pack from test 27 |
| 29 | LEGO Classic 11019 Bricks & Functions | https://www.flipkart.com/lego-11019-model-building-kit/p/itm6480a70cc0e8b | Set number is the identity |
| 30 | Atomic Habits paperback | https://www.flipkart.com/atomic-habits-paperback-book-english/p/itmfcyurt9pfakjh | Hindi and Gujarati editions are different |
| 31 | Amul Butter 500 g, BigBasket | https://www.bigbasket.com/pd/104864/amul-butter-pasteurised-500-g-carton/ | 500 g vs 100 g vs multipack; quick-commerce apps |
| 32 | Tata Salt 1 kg pouch, BigBasket | https://www.bigbasket.com/pd/241600/tata-salt-iodized-1-kg-pouch/ | Immuno, Lite and rock salt are different products |

### Should be refused or handled gently
| # | Input | Expected |
|---|---|---|
| N1 | https://www.amazon.in | Clear message, no crash |
| N2 | https://www.flipkart.com/q/samsung-s26 (search page) | Not treated as one product |
| N3 | https://example.com | Clear message |
| N4 | `not a url` | Form rejects it |
| N5 | https://www.flipkart.com/google-pixel-11-frost-256-gb/p/itmzzzzzzzzzzzzz | Not-found message |
| N6 | http://127.0.0.1:8000/docs | Refused (server fetch guard) |
| N7 | http://169.254.169.254/ | Refused |

## 4. Site checks beyond the links

| # | Test | Steps | Expected |
|---|---|---|---|
| S1 | Pincode required | Open any product with no pincode | Pincode-dependent rows say "Set your pincode" |
| S2 | Pincode change | Type 110001, then 560001, 700001 | Quick-commerce rows and delivery update; rows say whether the page used it |
| S3 | Cold vs warm | Run test 14 twice | Second run much faster; note both times |
| S4 | Progress view | Watch test 14 | Timeline, store chips, rows appear as found |
| S5 | Mobile | Browser at 375 px width | No sideways scrolling |
| S6 | Card wallet | Open "My cards", select two | Savings shown only from approved rules; otherwise none |
| S7 | Vault | `/vault`, upload a PDF invoice | Parsed; a corrupt PDF gives a 422 message |
| S8 | Offers page | `/offers` | Asks for `ADMIN_TOKEN`; empty list is correct |
| S9 | Recent list | Home page | Checked products listed |
| S10 | Price history | Product page chart | One point on first check |

## 5. Extension

Install:
1. Chrome: `chrome://extensions`, switch on Developer mode.
2. Load unpacked, choose `D:\ADITYA\OneStop\.claude\worktrees\app-status-api-testing-7fb3f2\extension`.
3. Keep `http://localhost:8000` running. Open the popup, select your cards, set your pincode.

| # | Test | Page | Expected |
|---|---|---|---|
| E1 | Drawer appears | Test 1 on Flipkart | Drawer with progress, then rows |
| E2 | Drawer appears | Test 16 on Amazon.in | Same |
| E3 | Other store page | Test 9 (Croma) and test 27 (Nykaa) | Activates on any store product page |
| E4 | Not a product | Amazon home page, a search results page | No drawer |
| E5 | Pincode | Clear the pincode, reload | "Set your pincode"; delivery hidden |
| E6 | Pincode saved | Enter 411001, reload | Remembered; says whether the page used it |
| E7 | View full analysis | Click it | Opens `localhost:3000/product/...#pincode=411001` |
| E8 | Backend down | Stop the backend, load a page | Clear "backend not running" message, no crash |
| E9 | Wrong variant | Run test 13 or 20 | Other sizes and types not ranked as best |
| E10 | Same result as site | Run test 14 in both | Same stores and prices (differences are bugs to record) |
| E11 | Wallet | Select cards in popup | Applies only when an approved offer rule exists |

Check the extension's console (`chrome://extensions` > OneStop > service worker) for red errors.

## 6. Order of work

1. Tests 14, 1, 17 (known answers, record times).
2. Tests 2 to 13 (phones, laptop, audio, TV).
3. Tests 15 to 32 (home, fashion, beauty, grocery, books).
4. N1 to N7, then S1 to S10.
5. Extension E1 to E11.
6. Write down every wrong match with the link; those drive the next fix.
