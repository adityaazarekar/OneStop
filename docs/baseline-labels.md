# Baseline candidates, labelled (2026-12-14)

Source: `docs/baseline-2026-12-14.jsonl`. Labels are from the stored titles, not from opening the pages.

## Rows with a title (16)

| # | Product | Store | Price | Label | Why not confirmed |
|---|---|---|---|---|---|
| 0 | Apple Apple iPhone 17 Pro 512 GB: 15.9 | croma | 149990 | real match | condition and pack not stated |
| 0 | Apple Apple iPhone 17 Pro 512 GB: 15.9 | flipkart | 150900 | different colour | correctly rejected |
| 0 | Apple Apple iPhone 17 Pro 512 GB: 15.9 | reliance_digital | 154900 | real match | condition and pack not stated |
| 0 | Apple Apple iPhone 17 Pro 512 GB: 15.9 | vijaysales | 148690 | different colour | should be rejected, not "unconfirmed" |
| 1 | Samsung Samsung Galaxy S24 5G AI Smart | croma | 70999 | real match | "8GB + 256GB" size not parsed; condition not stated |
| 1 | Samsung Samsung Galaxy S24 5G AI Smart | flipshope_com | 49499 | aggregator | must be excluded |
| 1 | Samsung Samsung Galaxy S24 5G AI Smart | cashify_in | 32499 | used goods | must be excluded |
| 1 | Samsung Samsung Galaxy S24 5G AI Smart | 93mobiles_com | 39999 | aggregator | must be excluded |
| 2 | Apple Apple iPhone 15 (Black, 128 GB) | amazon_in | 73990 | different storage | correctly rejected |
| 2 | Apple Apple iPhone 15 (Black, 128 GB) | reliance_digital | 74900 | real match | condition not stated |
| 4 | Apple Apple MacBook Air (13.6 inch, M2 | amazon_in | 134910 | different model (M4, not M2) | correctly rejected |
| 5 | Puma Puma Skyrocket Lite 2 Running Sho | flipkart | 2999 | undetermined | gender and size not stated on the input page |
| 5 | Puma Puma Skyrocket Lite 2 Running Sho | 7compare_7by_in | 1704 | aggregator | must be excluded |
| 6 | Apple Apple iPhone 15 (Black, 128 GB) | amazon_in | 73990 | different storage | correctly rejected |
| 6 | Apple Apple iPhone 15 (Black, 128 GB) | cashify_in | 45299 | used goods | must be excluded |
| 6 | Apple Apple iPhone 15 (Black, 128 GB) | flipkart | 59900 | real match | condition not stated |

Real matches: 5 of 16. Confirmed by the app: 0. Recall on priced rows: 0/5.

Every real match failed on "condition not stated". That single rule blocks all of them.

## Rows without a title (109 of 125)

The baseline script did not store URL or title for these, so whether any was a real match cannot be determined. All outcomes by status:

| Status | Count |
|---|---|
| not_same_model | 91 |
| no_price | 12 |
| unconfirmed | 10 |
| different_variant | 6 |
| blocked | 3 |
| not_a_store | 2 |
| timeout | 1 |

Many "not the same model" rows are search noise (typing tests, sudoku, government and adult sites), so the search step is failing before matching starts.
