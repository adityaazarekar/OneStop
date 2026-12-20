"""CLI wrapper to run the Workstream 6 offer-adapter canary on demand or nightly."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.discovery.offer_canary import run_offer_canary  # noqa: E402


async def main() -> int:
    results = await run_offer_canary()
    payload = [r.model_dump(mode="json") for r in results]
    print(json.dumps(payload, indent=2))
    alerts = [r for r in results if r.alert]
    return 1 if alerts else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
