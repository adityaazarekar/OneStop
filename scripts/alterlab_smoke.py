"""One-off LIVE AlterLab smoke (spends <= per-request cap; ~$0.0002 on a static page). Records the real
response shape to a fixture so CI replays it with zero network. Usage: python scripts/alterlab_smoke.py <url>
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.config import settings  # noqa: E402
from app.fetch.alterlab import AlterLabProvider  # noqa: E402
from app.fetch.stores import InMemoryUsageStore  # noqa: E402

FIXTURE = REPO_ROOT / "backend" / "tests" / "fixtures" / "alterlab_response.json"


async def main(url: str) -> None:
    captured: dict = {}

    async def spy(request: httpx.Request) -> httpx.Response:
        async with httpx.AsyncClient(timeout=95.0) as c:
            r = await c.send(httpx.Request(request.method, request.url, headers=request.headers, content=request.content))
        captured["request_body"] = json.loads(request.content)
        captured["status_code"] = r.status_code
        captured["response"] = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"_raw": r.text[:500]}
        return httpx.Response(r.status_code, content=r.content, headers={"content-type": r.headers.get("content-type", "")})

    client = httpx.AsyncClient(transport=httpx.MockTransport(spy))
    prov = AlterLabProvider(InMemoryUsageStore(), client, enabled=True)
    res = await prov.fetch(url)
    print({k: (v if k != "html" else f"<{len(v or '')} chars>") for k, v in res.model_dump(mode="json").items()})
    print("response top-level keys:", sorted((captured.get("response") or {}).keys()))
    content = (captured.get("response") or {}).get("content")
    print("content keys:", sorted(content.keys()) if isinstance(content, dict) else type(content))
    if captured.get("status_code") == 200:
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(captured, indent=2), encoding="utf-8")
        print("fixture written:", FIXTURE)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "https://example.com"))
