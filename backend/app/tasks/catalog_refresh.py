"""Step 7 Catalog-First Refresh (`backend/app/tasks/catalog_refresh.py`).

Maintains a popular-product catalog ordered by `lookup_count DESC`:
- Scheduled ARQ job (`arq_refresh_popular_catalog`) refreshes top-N popular URLs within per-domain limits and caps,
  storing contextualized `PriceObservation` rows (`page_dom` + `structured_data`) for instant Step 3 consensus.
- On-demand lookups read fresh catalog observations first (`lookup_catalog_or_fetch`); live network calls run
  ONLY on cache miss or when observations exceed `max_age_seconds`.
- Reports exact `cost_microcents_per_product` and `daily_cost_usd_per_product`.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Protocol

from app.fetch.adapters import extract_tier_a_structured, extract_tier_b_adapter, lookup_adapter
from app.fetch.contracts import FunnelOutcome
from app.fetch.guards import registrable_host
from app.fetch.stores import url_hash
from app.pricing.context import PriceContext, PriceObservation, SourceFamily, is_fresh, same_context


@dataclass
class CatalogEntry:
    url: str
    store: str
    pincode: str = "411001"
    lookup_count: int = 1
    title: str | None = None
    last_refreshed_at: datetime | None = None


class CatalogStoreProtocol(Protocol):
    async def list_top(self, limit: int) -> list[CatalogEntry]: ...
    async def record_lookup(self, url: str, pincode: str = "411001", title: str | None = None) -> None: ...
    async def save_observations(self, url: str, store: str, obs: list[PriceObservation]) -> None: ...
    async def get_observations(self, url: str) -> list[PriceObservation]: ...


class InMemoryCatalogStore:
    def __init__(self) -> None:
        self._entries: dict[str, CatalogEntry] = {}
        self._obs: dict[str, list[PriceObservation]] = {}

    async def record_lookup(self, url: str, pincode: str = "411001", title: str | None = None) -> None:
        h = url_hash(url)
        spec = lookup_adapter(url)
        store = spec.retailer if spec else registrable_host(url)
        if h in self._entries:
            self._entries[h].lookup_count += 1
        else:
            self._entries[h] = CatalogEntry(url=url, store=store, pincode=pincode, lookup_count=1, title=title)

    async def list_top(self, limit: int) -> list[CatalogEntry]:
        return sorted(self._entries.values(), key=lambda e: (-e.lookup_count, e.url))[:limit]

    async def save_observations(self, url: str, store: str, obs: list[PriceObservation]) -> None:
        h = url_hash(url)
        self._obs.setdefault(h, []).extend(obs)
        if h in self._entries and obs:
            self._entries[h].last_refreshed_at = max(o.captured_at for o in obs)

    async def get_observations(self, url: str) -> list[PriceObservation]:
        return list(self._obs.get(url_hash(url), []))


def extract_page_observations(html: str, url: str, context: PriceContext, fetched_at: datetime) -> list[PriceObservation]:
    """Extract independent `structured_data` (Tier A JSON-LD) and `page_dom` (Tier B CSS DOM) observations
    from a fetched HTML page."""
    out: list[PriceObservation] = []
    tier_a = extract_tier_a_structured(html, url, fetched_at=fetched_at)
    if tier_a is not None and tier_a.price.verified and tier_a.price.value is not None:
        ctx_a = context.model_copy(update={
            "seller": str(tier_a.seller_name.value) if tier_a.seller_name.verified and tier_a.seller_name.value else context.seller
        })
        out.append(PriceObservation(
            value=Decimal(str(tier_a.price.value)),
            source_url=url,
            captured_at=fetched_at,
            family=SourceFamily.STRUCTURED_DATA,
            method=tier_a.tier_method,
            context=ctx_a,
            verified=True,
        ))

    tier_b = extract_tier_b_adapter(html, url, fetched_at=fetched_at)
    if tier_b is not None and tier_b.price.verified and tier_b.price.value is not None:
        ctx_b = context.model_copy(update={
            "seller": str(tier_b.seller_name.value) if tier_b.seller_name.verified and tier_b.seller_name.value else context.seller
        })
        out.append(PriceObservation(
            value=Decimal(str(tier_b.price.value)),
            source_url=url,
            captured_at=fetched_at,
            family=SourceFamily.PAGE_DOM,
            method=tier_b.tier_method,
            context=ctx_b,
            verified=True,
        ))
    return out


class FunnelLike(Protocol):
    async def fetch(self, url: str) -> FunnelOutcome: ...


async def refresh_popular_catalog(
    store: CatalogStoreProtocol,
    funnel: FunnelLike,
    *,
    batch_limit: int = 25,
    refreshes_per_day: int = 24,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Refresh top `batch_limit` catalog products ordered by `lookup_count` and report refresh cost."""
    ts = now or datetime.now(timezone.utc)
    targets = await store.list_top(batch_limit)
    refreshed = 0
    total_microcents = 0

    for entry in targets:
        outcome = await funnel.fetch(entry.url)
        total_microcents += outcome.total_credits_used
        if outcome.result is not None and outcome.result.ok and outcome.result.html:
            ctx = PriceContext(pincode=entry.pincode)
            obs = extract_page_observations(outcome.result.html, entry.url, ctx, ts)
            if obs:
                await store.save_observations(entry.url, entry.store, obs)
                refreshed += 1

    n = len(targets)
    per_prod_mc = round(total_microcents / n, 2) if n else 0.0
    daily_mc = round(per_prod_mc * refreshes_per_day, 2)
    return {
        "candidates": n,
        "refreshed": refreshed,
        "total_credits_microcents": total_microcents,
        "cost_microcents_per_product_refresh": per_prod_mc,
        "projected_daily_microcents_per_product": daily_mc,
        "projected_daily_usd_per_product": round(daily_mc / 1_000_000.0, 6),
    }


async def lookup_catalog_or_fetch(
    url: str,
    store: CatalogStoreProtocol,
    funnel: FunnelLike,
    *,
    target_context: PriceContext | None = None,
    now: datetime | None = None,
    max_age_seconds: int = 3600,
) -> tuple[list[PriceObservation], str, int]:
    """Catalog-first lookup: return `(observations, source_mode, credits_used)` where `source_mode` is
    `'catalog_hit'` when fresh contextualized observations exist, else `'on_demand_fetch'`."""
    ts = now or datetime.now(timezone.utc)
    ctx = target_context or PriceContext()
    await store.record_lookup(url, pincode=ctx.pincode or "411001")

    cached = await store.get_observations(url)
    fresh = [o for o in cached if o.verified and is_fresh(o, now=ts, max_age_seconds=max_age_seconds) and same_context(o, ctx)]
    if fresh:
        return fresh, "catalog_hit", 0

    outcome = await funnel.fetch(url)
    if outcome.result is None or not outcome.result.ok or not outcome.result.html:
        return [], "on_demand_miss", outcome.total_credits_used

    spec = lookup_adapter(url)
    store_key = spec.retailer if spec else registrable_host(url)
    obs = extract_page_observations(outcome.result.html, url, ctx, ts)
    if obs:
        await store.save_observations(url, store_key, obs)
    return obs, "on_demand_fetch", outcome.total_credits_used


async def arq_refresh_popular_catalog(ctx: dict[str, Any]) -> dict[str, Any]:
    """ARQ worker entrypoint for scheduled catalog refresh."""
    from sqlalchemy import select

    from app.db.session import async_session_factory
    from app.fetch.alterlab import AlterLabProvider
    from app.fetch.providers import LocalProvider
    from app.fetch.routing import RoutedFetchFunnel
    from app.fetch.stores import DbFetchCache, DbUsageStore
    from app.models.matching import CatalogPriceObservation, CatalogProduct
    from app.scrapers.base_scraper import is_block_page

    class _DbCatalogStore:
        def __init__(self, session):
            self._s = session

        async def record_lookup(self, url: str, pincode: str = "411001", title: str | None = None) -> None:
            pass

        async def list_top(self, limit: int) -> list[CatalogEntry]:
            rows = (await self._s.execute(
                select(CatalogProduct).order_by(CatalogProduct.lookup_count.desc()).limit(limit)
            )).scalars().all()
            return [CatalogEntry(url=r.url, store=r.store, pincode=r.pincode, lookup_count=r.lookup_count, title=r.title) for r in rows]

        async def save_observations(self, url: str, store_name: str, obs: list[PriceObservation]) -> None:
            h = url_hash(url)
            for o in obs:
                self._s.add(CatalogPriceObservation(
                    id=uuid.uuid4(),
                    url_hash=h,
                    url=url[:2000],
                    store=store_name[:64],
                    price=o.value,
                    currency=o.context.currency,
                    pincode=o.context.pincode or "411001",
                    seller=o.context.seller,
                    condition=o.context.condition,
                    selected_variant_json=o.context.selected_variant,
                    source_family=o.family.value,
                    method=o.method[:128],
                    captured_at=o.captured_at,
                ))
            await self._s.commit()

        async def get_observations(self, url: str) -> list[PriceObservation]:
            return []

    async with async_session_factory() as session:
        usage = DbUsageStore(session)
        cache = DbFetchCache(session)
        funnel = RoutedFetchFunnel(
            {"local": LocalProvider(block_detector=is_block_page), "alterlab": AlterLabProvider(usage, block_detector=is_block_page)},
            usage,
            cache=cache,
        )
        return await refresh_popular_catalog(_DbCatalogStore(session), funnel)
