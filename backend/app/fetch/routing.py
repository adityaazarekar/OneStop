"""Step 5 Per-Domain Routing (`backend/app/fetch/routing.py`).

Replaces the blunt global `ALTERLAB_ENABLED` flag with a per-domain routing table generated from Step 1
live benchmark data and editable via `settings.domain_routing_overrides_json` or `data/domain_routing.json`.

- Domains where `local` achieved 100% live accuracy with low block risk (`flipkart.com`, `vijaysales.com`,
  `reliancedigital.in`) route ONLY through `["local"]` (`alterlab_enabled=False`, $0 cost).
- Domains historically prone to server-IP anti-bot challenges (`croma.com`, `myntra.com`, `amazon.in`)
  try `"local"` FIRST ($0) and escalate to `"alterlab"` ONLY if `"local"` is blocked/fails, bounded by BOTH
  a per-domain `daily_cap_microcents` AND the global `settings.alterlab_daily_cap_credits` hard cap.
- Provider interface stays completely vendor-agnostic (`providers_by_name: dict[str, FetchProvider]`).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.config import settings
from app.fetch.alterlab import AlterLabProvider
from app.fetch.contracts import FetchAttempt, FetchProvider, FunnelOutcome
from app.fetch.guards import CircuitBreaker, DomainLimiter, registrable_host
from app.fetch.stores import FetchCacheStore, UsageStore


class DomainRoutePolicy(BaseModel):
    domain: str
    providers: list[str] = Field(default_factory=lambda: ["local"])
    alterlab_enabled: bool = False
    max_cost_microcents_per_call: int = 0
    daily_cap_microcents: int = 0
    rationale: str = ""


DEFAULT_DOMAIN_ROUTING: dict[str, DomainRoutePolicy] = {
    "flipkart.com": DomainRoutePolicy(
        domain="flipkart.com",
        providers=["local"],
        alterlab_enabled=False,
        max_cost_microcents_per_call=0,
        daily_cap_microcents=0,
        rationale="Step 1 live benchmark: 100% local accuracy (3/3), 0% block rate",
    ),
    "vijaysales.com": DomainRoutePolicy(
        domain="vijaysales.com",
        providers=["local"],
        alterlab_enabled=False,
        max_cost_microcents_per_call=0,
        daily_cap_microcents=0,
        rationale="Step 1 live benchmark: 100% local accuracy (2/2), 0% block rate",
    ),
    "reliancedigital.in": DomainRoutePolicy(
        domain="reliancedigital.in",
        providers=["local"],
        alterlab_enabled=False,
        max_cost_microcents_per_call=0,
        daily_cap_microcents=0,
        rationale="Step 1 live benchmark: 100% local accuracy (2/2), 0% block rate",
    ),
    "croma.com": DomainRoutePolicy(
        domain="croma.com",
        providers=["local", "alterlab"],
        alterlab_enabled=True,
        max_cost_microcents_per_call=4000,
        daily_cap_microcents=50000,
        rationale="Local first ($0); AlterLab fallback only when Akamai blocks server IP",
    ),
    "myntra.com": DomainRoutePolicy(
        domain="myntra.com",
        providers=["local", "alterlab"],
        alterlab_enabled=True,
        max_cost_microcents_per_call=4000,
        daily_cap_microcents=50000,
        rationale="Local first ($0); AlterLab fallback only when Akamai blocks server IP",
    ),
    "amazon.in": DomainRoutePolicy(
        domain="amazon.in",
        providers=["local", "alterlab"],
        alterlab_enabled=True,
        max_cost_microcents_per_call=4000,
        daily_cap_microcents=50000,
        rationale="Local first ($0); AlterLab fallback only when CAPTCHA/503 challenges server IP",
    ),
}

DEFAULT_FALLBACK_POLICY = DomainRoutePolicy(
    domain="*",
    providers=["local"],
    alterlab_enabled=False,
    max_cost_microcents_per_call=0,
    daily_cap_microcents=0,
    rationale="Default unverified domain policy: free local tier only unless explicitly enabled",
)


def load_domain_routing_table(config_file: Path | None = None) -> dict[str, DomainRoutePolicy]:
    table = {k: v.model_copy(deep=True) for k, v in DEFAULT_DOMAIN_ROUTING.items()}
    if config_file and config_file.exists():
        raw = json.loads(config_file.read_text(encoding="utf-8"))
        for dom, spec in raw.items():
            table[dom.lower()] = DomainRoutePolicy.model_validate({"domain": dom.lower(), **spec})
    if settings.domain_routing_overrides_json.strip():
        raw_env = json.loads(settings.domain_routing_overrides_json)
        for dom, spec in raw_env.items():
            table[dom.lower()] = DomainRoutePolicy.model_validate({"domain": dom.lower(), **spec})
    return table


def resolve_domain_policy(url: str, table: dict[str, DomainRoutePolicy] | None = None) -> DomainRoutePolicy:
    host = registrable_host(url)
    tbl = table if table is not None else load_domain_routing_table()
    if host in tbl:
        return tbl[host]
    for dom, pol in tbl.items():
        if host.endswith("." + dom):
            return pol
    return tbl.get("*", DEFAULT_FALLBACK_POLICY)


class RoutedFetchFunnel:
    """Executes per-domain provider order while enforcing BOTH per-domain daily microcent caps
    and the global paid-provider daily microcent cap."""

    def __init__(
        self,
        providers_by_name: dict[str, FetchProvider],
        usage: UsageStore,
        *,
        routing_table: dict[str, DomainRoutePolicy] | None = None,
        global_daily_cap_microcents: int | None = None,
        cache: FetchCacheStore | None = None,
        limiter: DomainLimiter | None = None,
        breaker: CircuitBreaker | None = None,
        cache_ttl_s: int = 900,
    ) -> None:
        self._providers = providers_by_name
        self._usage = usage
        self._table = routing_table if routing_table is not None else load_domain_routing_table()
        self._global_cap = (
            settings.alterlab_daily_cap_credits if global_daily_cap_microcents is None else global_daily_cap_microcents
        )
        self._cache = cache
        self._limiter = limiter or DomainLimiter(max_concurrent=2, min_interval_s=0.0)
        self._breaker = breaker or CircuitBreaker()
        self._ttl = cache_ttl_s

    async def fetch(self, url: str) -> FunnelOutcome:
        attempts: list[FetchAttempt] = []
        if self._cache is not None:
            hit = await self._cache.get(url, self._ttl)
            if hit is not None:
                attempts.append(FetchAttempt(
                    provider=hit.provider, ok=True, blocked=False, error=None,
                    status_code=hit.status_code, tier_used=hit.tier_used,
                    credits_used=0, skipped_reason="cache_hit",
                ))
                return FunnelOutcome(url=url, result=hit, attempts=attempts, total_credits_used=0)

        pol = resolve_domain_policy(url, self._table)
        dom_usage_key = f"domain:{pol.domain}"
        total = 0

        for pname in pol.providers:
            prov = self._providers.get(pname)
            if prov is None:
                attempts.append(FetchAttempt(
                    provider=pname, ok=False, blocked=False, error=None,
                    status_code=0, tier_used=None, credits_used=0, skipped_reason="provider_not_registered",
                ))
                continue
            if not self._breaker.allow(pname, url):
                attempts.append(FetchAttempt(
                    provider=pname, ok=False, blocked=False, error=None,
                    status_code=0, tier_used=None, credits_used=0, skipped_reason="circuit_open",
                ))
                continue

            if pname == "alterlab":
                if not pol.alterlab_enabled:
                    attempts.append(FetchAttempt(
                        provider=pname, ok=False, blocked=False, error="domain_disabled",
                        status_code=0, tier_used=None, credits_used=0, skipped_reason="domain_disabled",
                    ))
                    continue
                _, dom_used = await self._usage.today(dom_usage_key)
                _, glob_used = await self._usage.today("alterlab")
                req_max = pol.max_cost_microcents_per_call
                if dom_used + req_max > pol.daily_cap_microcents:
                    attempts.append(FetchAttempt(
                        provider=pname, ok=False, blocked=False, error="domain_daily_cap_reached",
                        status_code=0, tier_used=None, credits_used=0, skipped_reason="domain_daily_cap_reached",
                    ))
                    continue
                if glob_used + req_max > self._global_cap:
                    attempts.append(FetchAttempt(
                        provider=pname, ok=False, blocked=False, error="global_daily_cap_reached",
                        status_code=0, tier_used=None, credits_used=0, skipped_reason="global_daily_cap_reached",
                    ))
                    continue
                if isinstance(prov, AlterLabProvider):
                    prov._enabled = True
                    prov._per_req = req_max
                    prov._cap = self._global_cap

            async with self._limiter.acquire(url):
                res = await prov.fetch(url)

            if res.credits_used > 0:
                await self._usage.add(dom_usage_key, res.credits_used)
                if not isinstance(prov, AlterLabProvider):
                    await self._usage.add(pname, res.credits_used)
            total += res.credits_used

            neutral = res.error in {"disabled", "no_api_key", "daily_cap_reached", "not_configured", "no_extension_payload"}
            if not neutral:
                self._breaker.record(pname, url, res.ok)
            attempts.append(FetchAttempt(
                provider=pname, ok=res.ok, blocked=res.blocked, error=res.error,
                status_code=res.status_code, tier_used=res.tier_used, credits_used=res.credits_used,
            ))
            if res.ok:
                if self._cache is not None:
                    await self._cache.put(res)
                return FunnelOutcome(url=url, result=res, attempts=attempts, total_credits_used=total)

        return FunnelOutcome(url=url, result=None, attempts=attempts, total_credits_used=total)


def serialize_routing_table(table: dict[str, DomainRoutePolicy] | None = None) -> list[dict[str, Any]]:
    tbl = table if table is not None else load_domain_routing_table()
    return [pol.model_dump(mode="json") for _, pol in sorted(tbl.items())]
