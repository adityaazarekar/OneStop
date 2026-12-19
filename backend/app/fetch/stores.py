"""Storage protocols + implementations for fetch caching and provider spend counters."""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta, timezone
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.fetch.contracts import FetchResult
from app.models.matching import FetchCache, ProviderUsage


def url_hash(url: str) -> str:
    return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()


class FetchCacheStore(Protocol):
    async def get(self, url: str, max_age_s: int) -> FetchResult | None: ...
    async def put(self, result: FetchResult) -> None: ...


class UsageStore(Protocol):
    async def today(self, provider: str) -> tuple[int, int]:
        """(calls, credits_used) for today (UTC)."""
        ...

    async def add(self, provider: str, credits: int) -> None: ...


class InMemoryFetchCache:
    def __init__(self) -> None:
        self._d: dict[str, FetchResult] = {}

    async def get(self, url: str, max_age_s: int) -> FetchResult | None:
        r = self._d.get(url_hash(url))
        if r is None:
            return None
        if (datetime.now(timezone.utc) - r.fetched_at).total_seconds() > max_age_s:
            return None
        return r.model_copy(update={"from_cache": True, "credits_used": 0})

    async def put(self, result: FetchResult) -> None:
        if result.ok:  # never cache failures or block pages
            self._d[url_hash(result.url)] = result


class InMemoryUsageStore:
    def __init__(self) -> None:
        self._d: dict[tuple[str, date], tuple[int, int]] = {}

    async def today(self, provider: str) -> tuple[int, int]:
        return self._d.get((provider, datetime.now(timezone.utc).date()), (0, 0))

    async def total_calls(self, provider: str) -> int:
        return sum(c for (p, _), (c, _) in self._d.items() if p == provider)

    async def add(self, provider: str, credits: int) -> None:
        k = (provider, datetime.now(timezone.utc).date())
        c, u = self._d.get(k, (0, 0))
        self._d[k] = (c + 1, u + credits)


class DbFetchCache:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get(self, url: str, max_age_s: int) -> FetchResult | None:
        row = (await self._s.execute(select(FetchCache).where(FetchCache.url_hash == url_hash(url)))).scalar_one_or_none()
        if row is None or datetime.now(timezone.utc) - row.fetched_at > timedelta(seconds=max_age_s):
            return None
        return FetchResult(url=row.url, provider=row.provider, html=row.html, status_code=200,
                           tier_used=row.tier_used, fetched_at=row.fetched_at, from_cache=True)

    async def put(self, result: FetchResult) -> None:
        if not result.ok:
            return
        stmt = pg_insert(FetchCache).values(
            url_hash=url_hash(result.url), url=result.url[:2000], provider=result.provider,
            tier_used=result.tier_used, html=result.html, fetched_at=result.fetched_at,
        ).on_conflict_do_update(
            index_elements=["url_hash"],
            set_={"provider": result.provider, "tier_used": result.tier_used,
                  "html": result.html, "fetched_at": result.fetched_at},
        )
        await self._s.execute(stmt)
        await self._s.commit()


class DbUsageStore:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def today(self, provider: str) -> tuple[int, int]:
        day = datetime.now(timezone.utc).date()
        row = (await self._s.execute(
            select(ProviderUsage).where(ProviderUsage.provider == provider, ProviderUsage.day == day)
        )).scalar_one_or_none()
        return (row.calls, row.credits_used) if row else (0, 0)

    async def total_calls(self, provider: str) -> int:
        from sqlalchemy import func

        total = (await self._s.execute(
            select(func.coalesce(func.sum(ProviderUsage.calls), 0)).where(ProviderUsage.provider == provider)
        )).scalar_one()
        return int(total)

    async def add(self, provider: str, credits: int) -> None:
        day = datetime.now(timezone.utc).date()
        stmt = pg_insert(ProviderUsage).values(provider=provider, day=day, calls=1, credits_used=credits)
        stmt = stmt.on_conflict_do_update(
            index_elements=["provider", "day"],
            set_={"calls": ProviderUsage.calls + 1, "credits_used": ProviderUsage.credits_used + credits},
        )
        await self._s.execute(stmt)
        await self._s.commit()


class InMemoryGstinCache:
    def __init__(self) -> None:
        self._d: dict[str, tuple[dict, datetime]] = {}

    async def get(self, gstin: str):
        return self._d.get(gstin)

    async def put(self, gstin: str, response: dict, fetched_at: datetime) -> None:
        self._d[gstin] = (response, fetched_at)


class DbGstinCache:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get(self, gstin: str):
        from app.models.matching import GstinCache

        row = (await self._s.execute(select(GstinCache).where(GstinCache.gstin == gstin))).scalar_one_or_none()
        return (row.response_json, row.fetched_at) if row else None

    async def put(self, gstin: str, response: dict, fetched_at: datetime) -> None:
        from app.models.matching import GstinCache

        stmt = pg_insert(GstinCache).values(gstin=gstin, response_json=response, fetched_at=fetched_at)
        stmt = stmt.on_conflict_do_update(index_elements=["gstin"], set_={"response_json": response, "fetched_at": fetched_at})
        await self._s.execute(stmt)
        await self._s.commit()
