# OneStop v8 test list

Branch `v8` (created from `v7` at `4293c05`). Links were run through the v8 server on 2026-12-22, so "last seen" is what the app returned that day, not proof of the store's real price. Prices and stock move. The database starts empty, so every first run is a cold run.

## Before you start

1. Open `http://localhost:3000`.
2. Leave **My cards** empty for sections A, B and E. Section C tells you when to add cards.
3. For each test, note: pass or fail, the price OneStop shows, the price on the store's own page, and a screenshot if they differ.

**A test fails if** a different colour, size, storage or model is marked "Best verified", a price differs from the store page, or an offer is subtracted that you do not qualify for.

## A. Product sold almost everywhere

| # | Product | Last seen | Check |
|---|---|---|---|
| A1 | [iPhone 15, Black, 128 GB (Flipkart)](https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm3234701b0863a) | 4 exact stores: Flipkart ₹69,999, Vijay Sales ₹71,190, Croma ₹72,990, Reliance ₹74,900 | Amazon's 256 GB and the blue and yellow phones must be under "Closest alternatives" |
| A2 | [Samsung S26 FE, Pistachio, 256 GB (Flipkart)](https://www.flipkart.com/samsung-galaxy-s26-fe-5g/p/itm5fda03bc227aa) | JioMart and Reliance exact at ₹79,999; Croma, Vijay Sales and Amazon in other colours | Known issue 1: open the JioMart and Reliance links and see if they are really Pistachio |
| A3 | [Nothing Phone 4a, White, 8/128 GB (Amazon)](https://www.amazon.in/dp/B0GRDC1DYK) | Reliance and Croma ₹44,999; Vijay Sales only in black | The black one must not be ranked as the same product |
| A4 | [Philips HL7713 mixer (Flipkart)](https://www.flipkart.com/philips-hl7713-1000-w-mixer-grinder/p/itme4721fdad3e01?pid=MIXH259ZENPFBBYN) | Listed at many stores, mostly "needs check" because Flipkart states no colour | Many stores appear, and HL7701 or HL1000 never does |
| A5 | [Bosch 7 kg washer WGA12208IN (Reliance)](https://www.reliancedigital.in/product/bosch-7-kg-fully-automatic-top-loading-washing-machine-wga12208in-black-grey-m6rfe6-8867154) | JioMart ₹37,990 exact, Reliance ₹37,990, Croma ₹34,590 labelled | JioMart is an exact match. Croma is cheaper but says "Black", not "Black Grey", so it is only labelled. Is it the same machine? |
| A6 | [Sony WH-1000XM5, Black (Vijay Sales)](https://www.vijaysales.com/p/P206834/206834/sony-wh-1000xm5-wireless-industry-leading-noise-canceling-headphones-with-auto-noise-canceling-up-to-30-hours-battery-life-black) | Tata CLiQ ₹23,599, Reliance ₹25,990 | WF-1000XM5 earbuds must not be treated as the same product |

## B. Product with one store, or nearly one

Good result: your store's price, plus an honest message that no other exact match was found. Bad result: a lookalike presented as the same product.

| # | Product | Last seen |
|---|---|---|
| B1 | [Faber Lux car display rack, Black (JioMart)](https://www.jiomart.com/product/faber-lux-10-slot-car-display-rack-black-small-hot-wheels-car-compatible-msqjxm-141413034/) | Only JioMart ₹379. Snapdeal has the grey one, which must stay a variant |
| B2 | [Louis Philippe formal shirt (brand site)](https://louisphilippe.abfrl.in/p/men-light-grey-classic-fit-solid-full-sleeves-formal-shirt-40612779.html?source=plp) | Only the brand site, ₹4,894. Known issue 5 |
| B3 | [Levi's 511 jeans (brand site)](https://levi.in/products/mens-511-mid-indigo-slim-fit-jeans-a66620000) | ₹1,719. JioMart has a similar pair, "needs check". Known issue 5 |
| B4 | [Casio F-91W watch (Flipkart)](https://www.flipkart.com/casio-f-91w-1dg-youth-f-91w-1q-digital-watch-men/p/itm0dbd35985f508) | No exact match elsewhere, and Flipkart showed it out of stock. An out-of-stock item must not be called "Buy" |

## C. Do offers show up?

Open **View offers & rewards** under each store row.

| # | Do this | Expect |
|---|---|---|
| C1 | A1 with no cards | "Pay ₹69,999 — add your cards", and nothing subtracted |
| C2 | Add **SBI Cashback**, reload A1 | About ₹3,499 cashback (5% of ₹69,999), shown separately from "Pay now" |
| C3 | Swap it for **Axis Flipkart**, reload A1 | Cashback counts at Flipkart. Compare it with the card's real terms |
| C4 | Swap it for **HDFC Millennia**, reload A1 | Cashback stops at the ₹1,000 cap |
| C5 | Click **See the maths** | The lines add up to the total shown |
| C6 | Switch **Sticker** and **After cards** | The order changes only when a card changes the cost |
| C7 | Remove all cards | Savings disappear from the total |

### What each store's offers returned in 25 links

| Store | Result | Test on |
|---|---|---|
| Amazon | Partly read (Amazon Pay ICICI cashback) | A3 |
| Vijay Sales | Partly read, the most offers (15 EMI offers) | A6 |
| Flipkart | Partly read, mostly "Couldn't verify" | A1 |
| Croma, JioMart, Tata CLiQ | "No store offers". Open the store page: if you see bank offers there, that is a fail | A1, A5, A6 |
| Reliance Digital | "Offers blocked", every time | A5 |

## D. Types of offer

| # | Type | Seen? | Where to test |
|---|---|---|---|
| D1 | Credit card, instant discount or cashback | Yes, Amazon only | A3 |
| D2 | EMI discount | Yes | A6. Must say "EMI only" and must not reduce the full-payment price |
| D3 | No-cost EMI | Yes | A1. Must not be subtracted |
| D4 | Card rewards (cashback, points, miles) | Yes, on every store | A1. Points must say "Estimated" |
| D5 | Store wallet balance | Yes | A3 with the ICICI Amazon Pay card. Must not count as instant money off |
| D6 | "Couldn't verify" (teasers such as "Upto ₹10,000") | Yes | A6. Must be left out of totals |
| D7 | Debit card | **Not seen** | Look on A1, A3 and A6. If the store page has one, note it |
| D8 | UPI or wallet | **Not seen** | Same |
| D9 | Coupon | Only an unrelated one (known issue 3) | Any Amazon page with a "coupon" tick box |
| D10 | Gift card | **Not seen** | Same as D7 |
| D11 | Exchange | Not tested | "Check exchange offers" on A1 |

## E. Awkward cases

| # | Try | Expect |
|---|---|---|
| E1 | [Retired Vijay Sales cooktop](https://www.vijaysales.com/p/225068/prestige-pic-20-neo-induction-cooktop-1600w-preset-indian-menus-automatic-voltage-regulator-timer-control-black) | Clear "No product with a price found" message |
| E2 | [BigBasket salt](https://www.bigbasket.com/pd/241600/tata-salt-iodized-1-kg-pouch/) | "Blocked, use the extension" message |
| E3 | `https://www.flipkart.com` and `hello` | Refused politely, no crash |
| E4 | [Atomic Habits (Flipkart)](https://www.flipkart.com/atomic-habits-paperback-book-english/p/itmfcyurt9pfakjh) | ₹266. Summaries or other editions must not win |
| E5 | [Maybelline foundation (Nykaa)](https://www.nykaa.com/maybelline-new-york-fit-me-matte-poreless-foundation/p/31074?redirectpath=slug) | Other shades must not count as the same |
| E6 | [Rock salt 1 kg (JioMart)](https://www.jiomart.com/product/tata-salt-himalayan-rock-salt-jar-1-kg-mvur6t-170261232/) | Other pack sizes and very low prices must not win |
| E7 | [Samsung 43-inch TV (Flipkart)](https://www.flipkart.com/samsung-crystal-4k-108-cm-43-inch-ultra-hd-4k-led-smart-tizen-tv-2025/p/itmea0269f4a6ac4) | Flipkart names no model, so others stay "close variant" |
| E8 | A1 with pincode `400001`, then `781001` | Delivery text changes or says not confirmed. It must not invent a date |
| E9 | Open A1 a second time | Faster than the first run, same prices |
| E10 | Phone-width window, light and dark theme | Nothing cut off or overlapping |

## F. Extension

The extension has **not** been run in a real Chrome by Claude. Only its script syntax was checked.

**Install:** open `chrome://extensions`, turn on **Developer mode**, click **Load unpacked**, and pick:

`D:\ADITYA\OneStop\.claude\worktrees\app-status-api-testing-7fb3f2\extension`

If an older OneStop is listed, remove it first. Keep Docker running.

| # | Case | Do this | Expect |
|---|---|---|---|
| F1 | Loads | Open the popup | "Select your cards" lists 15 cards |
| F2 | Sold everywhere | Open A1 on Flipkart, press compare | Right name, colour, storage and price. Same exact stores as the site |
| F3 | Sold everywhere, Amazon | Open A3 | Price matches the page, not a crossed-out one |
| F4 | One store | Open B1 on JioMart | JioMart price and no false match |
| F5 | Site is blocked, extension should work | Open the E2 BigBasket link | Product and price are read. This is the most important extension test |
| F6 | Offers | A3 on Amazon, A6 on Vijay Sales, A1 on Flipkart | "Offers & Savings" shows groups. Compare each with the page |
| F7 | Reliance offers | Open A5 | See whether offers appear here, since the site cannot read them |
| F8 | Offer types | On F6 pages, open the bank offer list on the store page first | Note credit, debit, EMI, UPI, coupon and gift card: on page, and in OneStop |
| F9 | Cards | Add SBI Cashback in the popup, reload A1 | A card saving appears. Remove it and the saving goes |
| F10 | Change variant | On A1 pick another colour or storage on Flipkart | Panel updates to the new choice and price |
| F11 | Not a product | Open google.com, a store homepage, and a search page | Panel stays away |
| F12 | Server off | Run `docker stop onestop-backend-1`, reload A1, then `docker start onestop-backend-1` | "Couldn't check this product", no endless spinner |
| F13 | Handover | Click **View full analysis** | The site opens on the same product |

## Known issues, already found

AI reading (Gemini) is on since 2026-12-23. Tick these if you see them; no need to investigate.

1. **Unconfirmed colour marked exact.** On A2, JioMart and Reliance are "exact" while also saying "Colour not confirmed". They could win with the wrong colour.
2. **Amazon cashback above its own limit.** The offer says "Upto ₹1,109" but OneStop calculates ₹1,849 (A3).
3. **Offers for other products.** Flipkart shows "Unlock Air fryer coupon" on phones, and "₹85,100 with Bank offer" on a ₹69,999 phone. They are not counted in totals.
4. **EMI offers show "No minimum".** Vijay Sales shows ₹6,000 off a ₹22,990 item. Check the store's terms for a minimum spend.
5. **Levi's shows the brand as "Levi Strauss (India)"** (B3). "Unknown" is fixed.
