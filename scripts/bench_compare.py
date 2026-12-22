"""Time the running app on real product links and record what every store returned. See docs/BENCHMARK.md.

    python bench_compare.py links.txt out.json      run every link, one at a time
    python bench_compare.py --show out.json         list each product's stores
    python bench_compare.py --diff old.json new.json    compare two runs

`links.txt` has one `kind|url` per line. Uses only the standard library, so it runs in the backend container.
"""
import json
import statistics as st
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "http://localhost:8000/api/v1"
MATCHED = ("exact_match", "lesser_known_store")


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, method=method, data=data, headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=90)


def run_one(kind, url):
    r = {"kind": kind, "url": url, "q": [], "st": []}
    start = time.time()
    try:
        product = json.load(call("POST", "/analyze-url?url=" + urllib.parse.quote(url, safe="")))
    except urllib.error.HTTPError as e:
        return {**r, "error": f"{e.code} {e.read()[:120]!r}"}
    r["analyze"] = round(time.time() - start, 2)
    listing = product["listings"][0]
    price = listing.get("current_listed_price") or listing.get("listed_price")
    r.update(name=product["model_name"], price=price, specs=product["variant_specs"])

    # The same request the product page sends when it opens
    start = time.time()
    job = json.load(call("POST", "/compare-all-stores", {"user_card_ids": [], "payload": {
        "retailer": listing["retailer"], "url": listing.get("listing_url") or url, "title": product["model_name"],
        "brand": product["brand"], "listed_price": price, "variant_specs": product["variant_specs"],
    }}))
    event = None
    with call("GET", "/stream-compare/" + job["job_id"]) as stream:
        for raw in stream:
            line = raw.decode().strip()
            if line.startswith("event:"):
                event = line[6:].strip()
            if not line.startswith("data:"):
                continue
            try:
                data = json.loads(line[5:])
            except ValueError:
                continue
            kind_of, at = data.get("event") or event, round(time.time() - start, 2)
            if kind_of == "progress" and data.get("stage") == "store_done":
                r["st"].append((at, data["domain"], data["status"]))
            elif kind_of == "progress" and data.get("stage") == "results_ready":
                r["ready"] = at
            elif kind_of == "store_quote":
                q = data["quote"]
                r["q"].append((at, q["retailer"], q["store_bucket"], q["listed_price"], q["in_stock"], q["title"][:110],
                               q.get("listing_url") or q.get("url"), bool(q.get("variant_note")), q.get("variant_diff_badges")))
            elif kind_of == "complete":
                break
    r["total"] = round(time.time() - start, 2)
    r.setdefault("ready", r["total"])
    return r


def stores(r):
    """The last result of each store: a better page found later replaces the first."""
    return {q[1]: q for q in r.get("q", [])}.values()


def summary(r):
    rows = list(stores(r))
    matched = [q for q in rows if q[2] in MATCHED]
    return {"matched": len(matched), "in_stock": sum(1 for q in matched if q[4]), "priced": sum(1 for q in rows if q[3]),
            "first": r["q"][0][0] if r.get("q") else None, "first_match": min((q[0] for q in matched), default=None)}


def main(args):
    if args[0] == "--show":
        for r in json.load(open(args[1])):
            print(f"\n## {r.get('name', r['url'])[:70]}  Rs {r.get('price')}  {r.get('error', '')}")
            for q in sorted(stores(r), key=lambda q: q[2]):
                print("  ", q[1][:16].ljust(16), q[2][:16].ljust(16), q[3], "" if q[4] else "OUT", "|", q[5][:60], "|", (q[8] or [])[:2])
        return
    if args[0] == "--diff":
        old, new = ({r["url"]: r for r in json.load(open(p))} for p in args[1:3])
        for url in [u for u in old if u in new]:
            a, b = summary(old[url]), summary(new[url])
            print(f"{(new[url].get('name') or url)[:42]:42} " + "  ".join(f"{k} {a[k]}->{b[k]}" for k in a)
                  + f"  total {old[url].get('total')}->{new[url].get('total')}")
        for label, runs in (("old", old), ("new", new)):
            firsts = [f for r in runs.values() if (f := summary(r)["first"]) is not None]
            print(f"{label}: matched {sum(summary(r)['matched'] for r in runs.values())}, "
                  f"median first price {st.median(firsts):.1f}s, median total {st.median(r.get('total', 0) for r in runs.values()):.1f}s")
        return
    results = []
    for line in open(args[0]):
        if "|" not in line or line.startswith("#"):
            continue
        r = run_one(*line.strip().split("|", 1))
        results.append(r)
        print(r.get("name", r["url"])[:45].ljust(45), r.get("error") or {**summary(r), "ready": r["ready"], "total": r["total"]}, flush=True)
        json.dump(results, open(args[1], "w"))


if __name__ == "__main__":
    main(sys.argv[1:])
