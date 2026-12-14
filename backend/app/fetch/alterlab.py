"""AlterLab Scrape API provider (tier E). Raw/rendered HTML only; OneStop's own deterministic
extractors run on it so every value keeps provenance. Verified against https://alterlab.io/llms-full.txt
(2026-11-30): POST {base}/scrape, header X-API-Key, body {url, mode, sync, formats, include_raw_html,
max_age, advanced.proxy_country, cost_controls.max_credits/prefer_cost/fail_fast}; credits are microcents.

Never sends cookies or user identifiers; public pages only. No retry loops: one attempt per call.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from app.fetch.guards import server_fetch_refusal
from app.config import settings
from app.fetch.contracts import FetchResult
from app.fetch.stores import UsageStore

logger = logging.getLogger(__name__)

PROVIDER = "alterlab"


class AlterLabProvider:
    name = PROVIDER

    def __init__(
        self,
        usage: UsageStore,
        client: httpx.AsyncClient | None = None,
        *,
        api_key: str | None = None,
        enabled: bool | None = None,
        daily_cap: int | None = None,
        per_request_max_credits: int | None = None,
        base_url: str | None = None,
        block_detector=None,
    ) -> None:
        self._usage = usage
        self._client = client
        self._api_key = settings.alterlab_api_key if api_key is None else api_key
        self._enabled = settings.alterlab_enabled if enabled is None else enabled
        self._cap = settings.alterlab_daily_cap_credits if daily_cap is None else daily_cap
        self._per_req = settings.alterlab_per_request_max_credits if per_request_max_credits is None else per_request_max_credits
        self._base = (base_url or settings.alterlab_base_url).rstrip("/")
        self._is_block = block_detector

    def _request_body(self, url: str) -> dict[str, Any]:
        return {
            "url": url,
            "mode": "auto",
            "sync": True,
            "sync_policy": "wait_until_deadline",
            "formats": ["html"],
            "include_raw_html": True,
            "max_age": 0,
            "advanced": {"proxy_country": "IN"},
            "cost_controls": {"max_credits": self._per_req, "prefer_cost": True, "fail_fast": True},
        }

    @staticmethod
    def _extract_html(payload: dict[str, Any]) -> str | None:
        content = payload.get("content")
        if isinstance(content, dict):
            for key in ("html", "raw_html"):
                v = content.get(key)
                if isinstance(v, str) and v:
                    return v
        for key in ("raw_html", "html"):
            v = payload.get(key)
            if isinstance(v, str) and v:
                return v
        return None

    async def fetch(self, url: str) -> FetchResult:
        if not self._enabled:
            return FetchResult(url=url, provider=PROVIDER, error="disabled")
        if not self._api_key:
            return FetchResult(url=url, provider=PROVIDER, error="no_api_key")
        _, used = await self._usage.today(PROVIDER)
        if used + self._per_req > self._cap:
            return FetchResult(url=url, provider=PROVIDER, error="daily_cap_reached")
        if reason := server_fetch_refusal(url):
            return FetchResult(url=url, provider=PROVIDER, error=f"refused:{reason}")

        owns = self._client is None
        client = self._client or httpx.AsyncClient(timeout=95.0)
        try:
            resp = await client.post(
                f"{self._base}/scrape",
                json=self._request_body(url),
                headers={"X-API-Key": self._api_key, "Content-Type": "application/json"},
            )
        except httpx.HTTPError as exc:
            return FetchResult(url=url, provider=PROVIDER, error=f"network:{type(exc).__name__}")
        finally:
            if owns:
                await client.aclose()

        if resp.status_code != 200:
            # Failed requests are not billed by AlterLab; do not count credits, do not retry.
            return FetchResult(url=url, provider=PROVIDER, status_code=resp.status_code, error=f"http_{resp.status_code}")
        try:
            payload = resp.json()
        except ValueError:
            return FetchResult(url=url, provider=PROVIDER, status_code=200, error="bad_json")

        billing = payload.get("billing") or {}
        credits = int(billing.get("total_credits") or 0)
        tier = billing.get("tier_used")
        await self._usage.add(PROVIDER, credits)
        logger.info("alterlab url=%s tier=%s credits=%s", url, tier, credits)  # key never logged

        upstream_status = int(payload.get("status_code") or 200)
        html = self._extract_html(payload)
        blocked = upstream_status in (403, 429, 503) or (
            bool(html) and self._is_block is not None and bool(self._is_block(html, "", url))
        )
        return FetchResult(
            url=url, provider=PROVIDER, html=html, status_code=upstream_status,
            tier_used=str(tier) if tier is not None else None, credits_used=credits,
            blocked=blocked, error=None if html else "no_html_in_response",
        )
