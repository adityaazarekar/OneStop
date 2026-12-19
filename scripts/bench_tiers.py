"""Fetch one URL through every free tier of the fetch engine and print what each tier got.

Usage (after `. .\\scripts\\dev-env.ps1`):
    backend\\.venv\\Scripts\\python.exe scripts\\bench_tiers.py https://www.croma.com/... [--tiers http,session,browser]

The paid tier is left out unless named with --tiers paid (it needs ALTERLAB_ENABLED=true and costs money).
robots.txt and the private-network guard still apply."""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.fetch.domain_memory import DomainMemory  # noqa: E402
from app.fetch.orchestrator import FetchOrchestrator, Tier  # noqa: E402
from app.fetch.robots import ensure_allowed  # noqa: E402
from app.services.rate_guard import extract_domain  # noqa: E402
from app.services.universal_scraper import parse_html_to_payload  # noqa: E402


async def main(url: str, tiers: list[Tier]) -> None:
    await ensure_allowed(url)
    engine = FetchOrchestrator(memory=DomainMemory(None, mean_gap_s=0), cache_ttl_s=0)
    domain = extract_domain(url)
    print(f"{'tier':8} {'status':>6} {'outcome':20} {'ms':>7} {'bytes':>9}  price / title")
    try:
        for tier in tiers:
            page = await engine._attempt(tier, url, domain, None, "html")
            parsed = parse_html_to_payload(page.body, page.final_url) if page.ok else None
            found = f"{parsed.listed_price} / {parsed.title[:50]}" if parsed else (page.error or "-")
            print(f"{tier.name.lower():8} {page.status:>6} {page.outcome.value:20} {page.ms:>7.0f} {len(page.body):>9}  {found}")
    finally:
        await engine.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url")
    ap.add_argument("--tiers", default="http,session,browser")
    args = ap.parse_args()
    asyncio.run(main(args.url, [Tier[t.strip().upper()] for t in args.tiers.split(",")]))
