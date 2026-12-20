"""Per-store audit for one product (read-only; changes no app code, writes only docs/audit output).

  python scripts/store_audit.py [--out docs/STORE_AUDIT_ONEPLUS13S.md]

Part A  Lead funnel: SearXNG, Serper organic and the store-search adapters, each hit run through the same
        filters discover_stores uses, with the reason it was kept or dropped.
Part B  Direct store probe: one search page per target store through the app's own FetchOrchestrator
        (robots.txt, private-network guard and circuit breaker apply). Reports HTTP/tier/outcome and whether
        the page names the model.
Part C  The real discover_stores run, capturing every progress event the UI would show.

Credits: Serper organic <= 3 queries. No paid fetch tier is enabled by this script.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path
from urllib.parse import quote_plus, urlparse

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "backend"))

from app.config import settings  # noqa: E402
from app.discovery.store_search import search_stores  # noqa: E402
from app.fetch.orchestrator import Tier, get_orchestrator  # noqa: E402
from app.fetch.robots import RobotsDisallowedError  # noqa: E402
from app.schemas.extraction import ClientPayload  # noqa: E402
from app.services import shopping_discovery as sd  # noqa: E402
from app.services.product_matcher import extract_variant_specs_from_title  # noqa: E402

TITLE = ("OnePlus 13s | Snapdragon\u00ae 8 Elite | Smarter with OnePlus AI | Lifetime Display Warranty "
         "| 16GB+512GB | Green Silk")
AMAZON_URL = "https://www.amazon.in/dp/B0HHRM5FW8"
PINCODE = "411027"

# One search URL per target store. {q} is the URL-quoted query. Unknown patterns are best guesses: a 404 here
# means "pattern wrong or not listed", which the report says plainly.
STORES: list[tuple[str, str]] = [
    ("Amazon.in", "https://www.amazon.in/s?k={q}"),
    ("Flipkart", "https://www.flipkart.com/search?q={q}"),
    ("Croma", "https://www.croma.com/searchB?q={q}%3Arelevance&text={q}"),
    ("Reliance Digital", "https://www.reliancedigital.in/products?q={q}"),
    ("Vijay Sales", "https://www.vijaysales.com/search/{q}"),
    ("JioMart", "https://www.jiomart.com/search/{q}"),
    ("Tata CLiQ", "https://www.tatacliq.com/search/?searchCategory=all&text={q}"),
    ("Tata Neu", "https://www.tataneu.com/search?q={q}"),
    ("OnePlus India", "https://www.oneplus.in/search?q={q}"),
    ("Poorvika", "https://www.poorvika.com/search?q={q}"),
    ("Sangeetha", "https://www.sangeethamobiles.com/search?q={q}"),
    ("Digihaat", "https://digihaat.com/search?q={q}"),
    ("Pai International", "https://www.paiinternational.in/search?q={q}"),
    ("Swiftronics", "https://swiftronicsinc.com/search?q={q}"),
    ("Snapdeal", "https://www.snapdeal.com/search?keyword={q}"),
]
MODEL = re.compile(r"13\s?s\b", re.I)


async def part_a(payload: ClientPayload) -> dict:
    sd_redis_off = None  # no cache, so every lead source really runs
    query = sd.build_normalized_query(payload)
    codes = sd.extract_model_codes(payload.title)
    brand = sd.extract_clean_brand(payload.brand, payload.title, domain=payload.url)
    t = time.perf_counter()
    searx, serper, store = await asyncio.gather(
        sd._query_searxng(query, max_results=20, brand=brand, model_codes=codes),
        sd._query_serper_organic(payload, query),
        search_stores(query, payload.pincode),
    )
    secs = round(time.perf_counter() - t, 1)
    cur = sd.extract_domain(payload.url)
    rows = []
    for source, hits in (("searxng", searx), ("serper", serper), ("store_search", store)):
        for h in hits:
            u, title = h.get("url", ""), h.get("title") or ""
            reasons = []
            if not sd._is_candidate_shopping_url(u, cur):
                reasons.append("url_filter(non-store/listing/search/blocked)")
            else:
                if sd.title_conflicts(payload, u, title):
                    reasons.append("title_conflict(model/gen/tier/brand)")
                if not sd.names_target_model(payload, u, title):
                    reasons.append("does_not_name_model_code")
                if not sd.shares_product_words(payload, u, title):
                    reasons.append("shares_too_few_words")
            rows.append({"source": source, "tag": h.get("source"), "host": urlparse(u).hostname or "", "url": u,
                         "title": title[:90], "kept": not reasons, "reasons": reasons})
    return {"query": query, "model_codes": sorted(codes), "brand": brand, "seconds": secs,
            "counts": {"searxng": len(searx), "serper": len(serper), "store_search": len(store)}, "rows": rows}


async def probe(name: str, tpl: str, q: str) -> dict:
    url = tpl.format(q=quote_plus(q))
    out = {"store": name, "url": url}
    t = time.perf_counter()
    try:
        page = await asyncio.wait_for(get_orchestrator().fetch(url, use_browser=True), timeout=45)
    except RobotsDisallowedError:
        return {**out, "result": "NOT_PERMITTED", "detail": "robots.txt disallows this path", "ms": 0}
    except asyncio.TimeoutError:
        return {**out, "result": "TIMEOUT", "detail": ">45s", "ms": 45000}
    except Exception as exc:  # report, never hide
        return {**out, "result": "ERROR", "detail": f"{type(exc).__name__}: {exc}"[:120],
                "ms": round((time.perf_counter() - t) * 1000)}
    body = page.body or ""
    mentions = len(MODEL.findall(body))
    links = re.findall(r'href="([^"]*13s[^"]*)"', body, flags=re.I)
    info = {
        **out, "http": page.status, "tier": page.tier.name if page.tier else None, "outcome": page.outcome.value,
        "bytes": len(body), "mentions_13s": mentions, "links_with_13s": len(set(links)),
        "has_next_data": "__NEXT_DATA__" in body, "has_jsonld": "ld+json" in body,
        "has_initial_state": "__INITIAL_STATE__" in body, "ms": round(page.ms), "detail": page.failure if not page.ok else "",
    }
    if not page.ok:
        info["result"] = "BLOCKED" if (page.outcome.value in ("challenge_required", "soft_ban", "rate_limited")) else (
            "PARSE_ERROR" if page.outcome.value == "parse_empty" else "ERROR")
    else:
        info["result"] = "PAGE_OK_MODEL_SEEN" if (mentions or links) else "PAGE_OK_NO_MODEL"
    return info


async def part_b(q: str) -> list[dict]:
    sem = asyncio.Semaphore(4)

    async def run(n, t):
        async with sem:
            return await probe(n, t, q)

    return await asyncio.gather(*(run(n, t) for n, t in STORES))


async def part_c(payload: ClientPayload) -> dict:
    events: list[dict] = []

    async def cb(event: str, data: dict) -> None:
        events.append({"event": event, **data})

    async def no_redis():
        return None

    sd._get_redis = no_redis  # type: ignore[assignment]  # bypass the 6h cache for this run only
    t = time.perf_counter()
    res = await sd.discover_stores(payload, progress_callback=cb)
    return {"seconds": round(time.perf_counter() - t, 1), "events": events,
            "quotes": [{"host": urlparse(q.url).hostname, "price": q.listed_price, "bucket": q.store_bucket,
                        "in_stock": q.in_stock, "notes": q.variant_diff_badges, "title": q.title[:80]} for q in res.quotes],
            "errors": res.errors}


def md(a, b, c) -> str:
    L = ["# Store audit: OnePlus 13s 16GB+512GB Green Silk (Amazon.in, Rs 67,997, pincode 411027)", "",
         f"Run: {time.strftime('%Y-%m-%d %H:%M')} local. Script: `scripts/store_audit.py`. No app code was changed.", "",
         "## Part A. Lead funnel (what the current pipeline asks, and what it keeps)", "",
         f"- Normalised query used: `{a['query']}`; model codes read: `{a['model_codes']}`; brand: `{a['brand']}`",
         f"- Raw leads: SearXNG **{a['counts']['searxng']}**, Serper organic **{a['counts']['serper']}**, "
         f"store search adapters **{a['counts']['store_search']}** ({a['seconds']}s)", ""]
    kept = [r for r in a["rows"] if r["kept"]]
    L += [f"- Leads passing the candidate filters: **{len(kept)} of {len(a['rows'])}**", "",
          "| Source | Host | Kept | Reason(s) | Title |", "|---|---|---|---|---|"]
    for r in sorted(a["rows"], key=lambda r: (not r["kept"], r["host"])):
        L.append(f"| {r['source']} | {r['host']} | {'yes' if r['kept'] else 'no'} | {', '.join(r['reasons']) or 'ok'} | {r['title'].replace('|', '/')} |")
    rc = Counter(x for r in a["rows"] for x in r["reasons"])
    L += ["", "Reject reasons: " + (", ".join(f"{k} x{v}" for k, v in rc.most_common()) or "none"), "",
          "## Part B. Direct probe of each store's own search page", "",
          "| Store | Result | HTTP | Tier | Bytes | '13s' mentions | 13s links | Data hooks | ms | Detail |", "|---|---|---|---|---|---|---|---|---|---|"]
    for p in b:
        hooks = ",".join(k for k, f in (("next_data", p.get("has_next_data")), ("jsonld", p.get("has_jsonld")),
                                         ("initial_state", p.get("has_initial_state"))) if f) or "-"
        L.append(f"| {p['store']} | **{p['result']}** | {p.get('http','-')} | {p.get('tier','-')} | {p.get('bytes','-')} | "
                 f"{p.get('mentions_13s','-')} | {p.get('links_with_13s','-')} | {hooks} | {p.get('ms','-')} | {p.get('detail','')} |")
    L += ["", "## Part C. Real `discover_stores` run (what the UI is told)", "", f"Took {c['seconds']}s. Errors: {c['errors'] or 'none'}", "",
          "| Event | Store | Status | Price |", "|---|---|---|---|"]
    for e in c["events"]:
        if e["event"] in ("store_done",):
            L.append(f"| {e['event']} | {e.get('label')} ({e.get('domain')}) | {e.get('status')} | {e.get('price')} |")
    L += ["", "Quotes returned:", "", "| Host | Price | Bucket | In stock | Notes |", "|---|---|---|---|---|"]
    for q in c["quotes"]:
        L.append(f"| {q['host']} | {q['price']} | {q['bucket']} | {q['in_stock']} | {'; '.join(q['notes'] or [])} |")
    return "\n".join(L) + "\n"


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(REPO / "docs" / "STORE_AUDIT_ONEPLUS13S.md"))
    args = ap.parse_args()
    payload = ClientPayload(retailer="amazon_in", url=AMAZON_URL, title=TITLE, brand="OnePlus", sku="B0HHRM5FW8",
                            listed_price=67997.0, mrp=None, pincode=PINCODE, in_stock=True,
                            variant_specs=extract_variant_specs_from_title(TITLE))
    a = await part_a(payload)
    b = await part_b("oneplus 13s")
    c = await part_c(payload)
    Path(args.out).write_text(md(a, b, c), encoding="utf-8")
    Path(args.out).with_suffix(".json").write_text(json.dumps({"a": a, "b": b, "c": c}, indent=1, default=str), encoding="utf-8")
    print("wrote", args.out)
    await get_orchestrator().close()


if __name__ == "__main__":
    asyncio.run(main())
