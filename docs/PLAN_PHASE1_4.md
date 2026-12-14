# Plan: Phase 1 location fix, then Phase 4 savings

Status: approved. Order-of-work steps 1 to 4 are built and tested on made-up fixtures (`tests/test_phase1_pincode.py`, `tests/test_phase4_savings.py`). Step 5 waits for your terms pages and wallet, so no real offer rule exists yet. Nothing has been checked against a real store page or checkout. It builds on `DESIGN.md` sections 5, 6, 12 and 13.

## Part A. One confirmed pincode, no default (Phase 1)

| Step | Change |
|---|---|
| A1 | Remove every `411001` default: config, schemas, models, quick commerce, catalog refresh, affiliate client, extension, web. Pincode becomes optional everywhere. |
| A2 | The pincode lives in the client: extension storage, and browser storage on the web. The user types it and saves it. The "View full analysis" link passes it to the web page. No server location table (there is no install identity). |
| A3 | No saved pincode: the drawer and web page ask for one. Pincode-dependent values (delivery, stock at the address, quick commerce) show "set your pincode". Price and savings still show. |
| A4 | The extension reads the pincode the store page itself shows. A row is "confirmed for your pincode" only when both match. Otherwise it says which pincode the page used. |
| A5 | Migration drops the column defaults. Old rows keep their value but count as not confirmed. |

Left out for now: browser geolocation and the pincode boundary file (`DESIGN.md` section 6, steps 1 and 2).

## Part B. Savings engine (Phase 4)

### Scope proposal (please confirm)

- **Stores (5):** Amazon.in, Flipkart, Croma, Reliance Digital, Vijay Sales. The extension reads all five from your open page.
- **Banks (6):** HDFC, SBI Card, ICICI, Axis, Kotak, and one you name.

### Pieces

| Piece | Design |
|---|---|
| `offer_rules` table | Fields from `DESIGN.md` section 5, plus `leg` (voucher purchase or checkout), `membership`, `cap_period` (per order, month, quarter), `point_value` (only if the terms state it). `valid_to` is required. Replaces `bank_offer_rules`. |
| Drafting | You give official terms pages. I save the page text and write draft rules from it, with the exact clause, link and expiry. Import refuses a clause that is not in the saved text, or a number that is not in the clause. No model runs inside the app for this. |
| Approval screen | A local web page: clause beside the fields, source link, expiry; approve, reject or edit. An edit goes back to draft. Approve and edit need an admin token from `.env`, because the API has no login. |
| Wallet | Kept in the extension only: card and UPI ids (bank and product name), memberships, amount of each cap already used this month. Sent with each calculation. Never card numbers. |
| Stacking | Two legs: buy a voucher (with a card, discount and fee), then check out (voucher plus one instrument for the rest). Two rules combine only when the terms of both allow it. Silence means no. Every valid path is tried. |
| Result | `pay_now`; `back_later` split into cashback, points and voucher, never added together; `effective` = `pay_now` minus cashback; numbered steps; "you lose this if". |
| Open product page | The extension sends the page price, store, product and wallet to one new endpoint. The drawer shows the best path, each saving with its clause and link. |

The engine extends `pricing/offers.py`. Two things there must change:

1. It rejects any clause containing "up to". Most real bank offers read "10% off up to ₹1,500", so almost all would be refused. New rule: refuse only when the **rate** is "up to"; an "up to" amount after a fixed rate is the cap.
2. It picks one instant and one later rule. It cannot do two legs or used caps.

### Proposed behaviour change (please confirm)

Offer text read from the store page is shown as "not counted" until it matches an approved rule. Today the fixed-rule reader can still deduct it.

### Order of work

1. Part A, tests first.
2. Table, import checks, approval screen.
3. Engine, tests first.
4. Wallet and drawer.
5. Draft rules from your pages; you approve them; run it on your open page and compare with the real checkout.

## Test cases

All banks, rates and amounts below are **made-up test fixtures**, not real offers.

Fixtures: **R1** Bank A credit, 10% instant at checkout, cap 1,500, minimum 20,000. **R2** Bank B, 5% cashback, cap 1,000 a month. **V1** store voucher, 3% off when bought with Bank A, denominations 1,000 / 5,000 / 10,000. Price is 50,000 unless stated. Amounts in rupees.

### Location

| # | Case | Expected |
|---|---|---|
| L1 | No saved pincode | Drawer asks; no delivery claim; price and savings still shown |
| L2 | Saved pincode, open the web page from the drawer | Same pincode on the web page and in its requests |
| L3 | Page shows another pincode | Row says the page used that one; not marked confirmed |
| L4 | `012345`, `12345`, letters | Refused; nothing saved |
| L5 | Request without a pincode | Accepted; server fills in nothing |
| L6 | Search the source for `411001` | No default left (test data excepted) |

### Arithmetic

| # | Case | Expected |
|---|---|---|
| S1 | No approved rule | `pay_now` 50,000; no saving shown |
| S2 | R1 | 48,500 |
| S3 | R1, price 19,999 / 20,000 | 19,999 / 18,500 |
| S4 | R1 with no minimum, price 12,000 | 10,800 |
| S5 | R1, card not in wallet | 50,000; listed apart as "with a card you do not have" |
| S6 | R1 with a monthly cap, 1,000 used / 1,500 used | 49,500 / 50,000 |
| S7 | R2 | `pay_now` 50,000; cashback 1,000; `effective` 49,000 |
| S8 | Points rule, 4 per 100, no stated point value | 2,000 points listed; `effective` unchanged |
| S9 | V1 | Buy 50,000 of vouchers for 48,500; `pay_now` 48,500 |
| S10 | V1, price 52,499 | 52,000 vouchers for 50,440, plus 499 = 50,939 |
| S11 | S10 with R1, terms silent on combining | Never combined; best single path 50,939 (R1 alone is 50,999) |
| S12 | S10 with R1, both terms allow it | 32,000 vouchers for 31,040, rest 20,499 pays 18,999; total 50,039 |
| S13 | R1 and V1 tie at price 50,000 | The path with fewer steps wins |
| S14 | R1 and V1, price 30,000, no combining | R1 wins: 28,500 against 29,100 |
| S15 | V1 monthly purchase limit 10,000, price 50,000 | 10,000 vouchers for 9,700, plus 40,000 = 49,700 |
| S16 | V1 with a 100 fee, price 10,000 | 9,800 |
| S17 | Remainder of 499 against R1's minimum | No card discount on the remainder |
| S18 | Rule needs membership M, not held / held | Not applied and shown as locked / applied |
| S19 | EMI-only rule, EMI off / fee larger than discount | Not applied / not applied |

### Rules that must not count

| # | Case | Expected |
|---|---|---|
| G1 | Draft, rejected or suspended rule | Ignored |
| G2 | Expired yesterday / expires today (India time) | Ignored / applied |
| G3 | Insert without `valid_to` | Refused |
| G4 | Clause not in the saved page text | Import refused |
| G5 | A rate, cap or minimum not written in the clause | Import refused |
| G6 | "up to 10% off" / "10% off up to 1,500" | Refused / accepted with cap 1,500 |
| G7 | Cross-sell or bundle clause | Refused |
| G8 | Approved rule edited | Draft again; not counted until approved |
| G9 | Store does not accept the voucher or instrument | Not used |
| G10 | Product category excluded, or category unknown when the rule has exclusions | Not applied |

### Safety

| # | Case | Expected |
|---|---|---|
| P1 | Approve or edit without the admin token | 401 |
| P2 | A wallet entry holding a card-like number | Refused; not stored or logged |
| P3 | Every counted saving in a result | Has source link, clause and expiry |

## Needed from you

1. Official terms pages (links, or saved page text) for the offers you want, starting with the product you have open.
2. The sixth bank, and any change to the five stores.
3. Your wallet: which cards, UPI apps and memberships. Bank and product names only.
4. Yes or no on the behaviour change above.
