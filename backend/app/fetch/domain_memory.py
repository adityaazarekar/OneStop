"""Per-store memory: which fetch tier last worked, counts and latency per tier, and polite pacing.

Tier memory and counts live in Redis so the API and the worker share them; when Redis is down they
fall back to this process's memory. Pacing (concurrency cap and random gaps) is per process."""
from __future__ import annotations

import asyncio
import random
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Any

TIER_MEMORY_TTL_S = 6 * 3600  # forget the winning tier after this, so cheaper tiers get tried again
STATS_TTL_S = 7 * 24 * 3600
LATENCY_SAMPLES = 200
COUNTERS = ("requests", "success", "soft_ban", "rate_limited", "challenge_required", "parse_empty",
            "network_error", "escalated", "extract_failed", "parser_drift", "bytes", "ms_total")


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, int(q * len(s)))], 1)


class DomainMemory:
    def __init__(self, redis: Any = None, *, max_per_domain: int = 2, mean_gap_s: float = 1.5,
                 clock=time.monotonic) -> None:
        self._r = redis
        self._max = max_per_domain
        self._mean_gap = mean_gap_s
        self._clock = clock
        self._tiers: dict[str, tuple[int, float]] = {}
        self._counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self._lat: dict[str, deque] = defaultdict(lambda: deque(maxlen=LATENCY_SAMPLES))
        self._sems: dict[str, asyncio.Semaphore] = {}
        self._next_start: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def redis(self):
        if self._r is None:
            return None
        try:
            if asyncio.iscoroutinefunction(self._r):  # lazily created client
                self._r = await self._r()
            return self._r
        except Exception:
            return None

    async def remembered_tier(self, domain: str) -> int | None:
        r = await self.redis()
        if r is not None:
            try:
                val = await r.get(f"fetchtier:{domain}")
                return int(val) if val else None
            except Exception:
                pass
        entry = self._tiers.get(domain)
        if entry and time.time() - entry[1] < TIER_MEMORY_TTL_S:
            return entry[0]
        return None

    async def remember_tier(self, domain: str, tier: int) -> None:
        self._tiers[domain] = (tier, time.time())
        r = await self.redis()
        if r is not None:
            try:
                await r.set(f"fetchtier:{domain}", int(tier), ex=TIER_MEMORY_TTL_S)
            except Exception:
                pass

    async def record(self, domain: str, tier: str, outcome: str, ms: float = 0.0, nbytes: int = 0) -> None:
        key = f"{domain}|{tier}"
        # a fetch result counts as a request; escalated / extract_failed / parser_drift are events on top
        fields = {"requests": 1, outcome: 1, "bytes": nbytes, "ms_total": int(ms)} if outcome in COUNTERS[1:7] \
            else {outcome: 1}
        for f, v in fields.items():
            self._counts[key][f] += v
        if "requests" in fields:
            self._lat[key].append(ms)
        r = await self.redis()
        if r is None:
            return
        try:
            pipe = r.pipeline()
            for f, v in fields.items():
                pipe.hincrby(f"fetchstats:{key}", f, v)
            pipe.expire(f"fetchstats:{key}", STATS_TTL_S)
            if "requests" in fields:
                pipe.lpush(f"fetchlat:{key}", round(ms, 1))
                pipe.ltrim(f"fetchlat:{key}", 0, LATENCY_SAMPLES - 1)
                pipe.expire(f"fetchlat:{key}", STATS_TTL_S)
            await pipe.execute()
        except Exception:
            pass

    async def snapshot(self) -> dict[str, dict[str, Any]]:
        counts: dict[str, dict[str, int]] = {k: dict(v) for k, v in self._counts.items()}
        lat: dict[str, list[float]] = {k: list(v) for k, v in self._lat.items()}
        r = await self.redis()
        if r is not None:
            try:
                async for raw in r.scan_iter(match="fetchstats:*", count=200):
                    k = raw.split(":", 1)[1]
                    counts[k] = {f: int(v) for f, v in (await r.hgetall(raw)).items()}
                    lat[k] = [float(x) for x in await r.lrange(f"fetchlat:{k}", 0, -1)]
            except Exception:
                pass
        out: dict[str, dict[str, Any]] = {}
        for key, c in sorted(counts.items()):
            domain, tier = key.split("|", 1)
            n = c.get("requests", 0)
            out.setdefault(domain, {})[tier] = {
                **{f: c.get(f, 0) for f in COUNTERS if f != "ms_total"},
                "success_rate": round(c.get("success", 0) / n, 3) if n else None,
                "block_rate": round(sum(c.get(f, 0) for f in ("soft_ban", "rate_limited", "challenge_required")) / n, 3)
                if n else None,
                "p50_ms": _pct(lat.get(key, []), 0.5),
                "p95_ms": _pct(lat.get(key, []), 0.95),
            }
        return out

    @asynccontextmanager
    async def slot(self, domain: str):
        """At most `max_per_domain` requests at once per store, request starts spaced by a random gap."""
        sem = self._sems.setdefault(domain, asyncio.Semaphore(self._max))
        lock = self._locks.setdefault(domain, asyncio.Lock())
        async with sem:
            async with lock:
                now = self._clock()
                wait = self._next_start.get(domain, now) - now
                gap = min(4.0, max(0.5, random.gauss(self._mean_gap, self._mean_gap / 3))) if self._mean_gap else 0.0
                self._next_start[domain] = max(now, self._next_start.get(domain, now)) + gap
            if wait > 0:
                await asyncio.sleep(wait)
            yield
