# How the store comparison is benchmarked

The benchmark sends real product links to the running app, one at a time, exactly as the website does, and records
what each store returned and when. It answers two questions: how many stores did we find, and how fast.

## Run it

The stack must be running. Run these from the repository root in PowerShell.

1. Write the links in `links.txt`, one per line, as `kind|url`. `kind` is any label, such as `phone` or `random`.
2. Clear the cache. Otherwise repeated products come from the cache and look far too fast. This removes cached results only.

   ```powershell
   docker exec onestop-redis-1 redis-cli flushdb
   ```

3. Copy the script and links into the backend container, then run it.

   ```powershell
   docker cp scripts/bench_compare.py onestop-backend-1:/tmp/bench_compare.py
   docker cp links.txt onestop-backend-1:/tmp/links.txt
   docker exec onestop-backend-1 python /tmp/bench_compare.py /tmp/links.txt /tmp/new.json
   ```

4. See every store for every product, or compare two saved runs.

   ```powershell
   docker exec onestop-backend-1 python /tmp/bench_compare.py --show /tmp/new.json
   docker exec onestop-backend-1 python /tmp/bench_compare.py --diff /tmp/old.json /tmp/new.json
   ```

Results in `/tmp` are lost when the container is rebuilt. Copy them out with `docker cp` to keep them.

After a change to how product names or details are saved, remove the saved products too. An existing product keeps its
old name, so the run would test the old data.

## What the numbers mean

| Field | Meaning |
|---|---|
| `analyze` (saved in the JSON) | Seconds from sending the link to having the product page data |
| `first` | Seconds from starting the comparison to the first store result of any kind |
| `first_match` | Seconds to the first store with the exact product |
| `ready` | Seconds until the page shows results while slower stores keep loading. Normally about 8 |
| `total` | Seconds until the last store finished |
| `matched` | Stores with the exact product (`exact_match` or `lesser_known_store`), in stock or not |
| `in_stock` | Matched stores that can be bought from now |
| `priced` | Stores that returned any price, including other variants |

Times come from inside the container, so they leave out the browser drawing the page.

## Check the answers, not just the count

More matches is only better if they are right, and the script cannot tell. For every matched store, open the link and
check model, colour, size or storage, price and stock. Report a wrong match separately: it is worse than a miss.

A missing store is not always a failure. Search that store by hand first: it may not sell the product.

## Keep it fair

- Use the same links, in the same order, for both versions, and clear the cache before each run.
- Run one product at a time with heavy programs closed. Low memory slows the browser-based stores a lot.
- Include products that were not used while making the change, or the result only shows it was tuned to those.
- Expect small differences between identical runs. Stores change stock and prices, and search results vary.
- Each product uses up to 3 Serper searches, or up to 6 when it is searched again by its model name.

## Results: 2026-12-23

Nine products, one run each: before (commit `80033f8`) and after (the next commit), except the LG label fix, which came later.

| Product | Matched | Matched and in stock | Total seconds |
|---|---|---|---|
| iPhone 17 256GB White | 2 → 4 | 2 → 4 | 21.5 → 25.8 |
| Galaxy S26 256GB Black | 2 → 6 | 2 → 3 | 21.1 → 13.5 |
| Pixel 11 256GB Obsidian | 3 → 5 | 3 → 5 | 20.7 → 15.3 |
| Nothing Phone 4a 256GB Black | 2 → 4 | 2 → 4 | 18.7 → 17.7 |
| Nothing Phone 3a 128GB Black | 0 → 2 | 0 → 0 | 13.1 → 19.5 |
| Prestige PIC 16.0 | 0 → 1 | 0 → 1 | 16.0 → 17.7 |
| LG US-Q19FWZE AC | 0 → 0 | 0 → 0 | 12.9 → 32.4 |
| Zebronics Max Ninja 61 | 0 → 0 | 0 → 0 | 4.3 → 5.9 |
| Wildcraft Dark Edition 35L | 0 → 0 | 0 → 0 | 12.2 → 9.2 |
| **All nine** | **9 → 22** | **9 → 17** | median 16.0 → 17.7 |

Median time to the first store: 1.3 → 0.8 seconds. The 16 in-stock phone matches were checked against the live store
pages: price and stock agreed. These products were also used while making the change, so new products may do worse.
