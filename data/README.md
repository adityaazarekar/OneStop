# data/

`live_truth.jsonl` (NOT in the repo; you create it) is the read-only, user-verified ground truth for
`scripts/live_benchmark.py`. It is never used for training or tuning. One JSON object per line:

```json
{"url": "<real PDP url>", "truth_price": "<exact INR price you saw, e.g. 68599.00>", "truth_in_stock": true,
 "truth_seller": "<seller as shown, optional>", "truth_variant": {"color": "<as shown>", "storage": "<as shown>"},
 "store": "<optional override, else derived from domain>", "pincode": "<optional>",
 "verified_at": "<ISO-8601 time you checked>", "verified_by": "<you>"}
```

Rules: prices are exact `Decimal` strings as displayed to a buyer at `pincode`; lines starting with `#` are comments;
any line containing the literal placeholder token is rejected so unfilled templates can never produce numbers.
Aim for >= 20 URLs per store you want supported (Amazon.in, Flipkart, Croma, Reliance Digital, Myntra, ...).
