"""Proxy pools by class (direct, datacenter, isp, residential), cheapest first, with health and cooldowns.

With no proxies configured everything goes out directly from this machine."""
from __future__ import annotations

import json
import logging
import time
from collections import defaultdict
from typing import Any
from urllib.parse import urlparse

from app.fetch.validator import BLOCKED, Outcome

logger = logging.getLogger(__name__)

CLASSES = ("direct", "datacenter", "isp", "residential")
DIRECT = None  # the "proxy" value meaning no proxy


def _label(proxy: str | None) -> str:
    if proxy is None:
        return "direct"
    p = urlparse(proxy)
    return f"{p.hostname}:{p.port}"  # never log credentials


class ProxyPoolManager:
    def __init__(self, pools: dict[str, list[str]] | None = None, *, cooldown_s: float = 600.0,
                 max_net_errors: int = 3, clock=time.monotonic) -> None:
        self._pools: list[tuple[str, str | None]] = [("direct", DIRECT)]
        for cls in CLASSES[1:]:
            self._pools += [(cls, p) for p in (pools or {}).get(cls, []) if p]
        self._cooldown = cooldown_s
        self._max_net = max_net_errors
        self._clock = clock
        # shortcut: health is per process; move it to Redis if several API processes share one proxy pool
        self._until: dict[tuple[str | None, str, str], float] = {}
        self._net_errors: dict[tuple[str | None, str], int] = defaultdict(int)
        self._stats: dict[str, dict[str, Any]] = defaultdict(lambda: defaultdict(int))
        self._sticky: dict[str, str | None] = {}

    @classmethod
    def from_settings(cls) -> "ProxyPoolManager":
        from app.config import settings

        pools: dict[str, list[str]] = {}
        if settings.proxy_pools_json.strip():
            try:
                raw = json.loads(settings.proxy_pools_json)
                pools = {k: [str(u) for u in v] for k, v in raw.items() if k in CLASSES[1:] and isinstance(v, list)}
            except (ValueError, AttributeError):
                logger.warning("PROXY_POOLS_JSON is not valid JSON; using direct only")
        if settings.scraper_proxy_url:
            pools.setdefault("datacenter", []).append(settings.scraper_proxy_url)
        return cls(pools)

    def candidates(self, domain: str, tier: str, sticky_key: str | None = None) -> list[str | None]:
        """Healthy proxies for this store and tier, cheapest class first; a sticky session's proxy leads."""
        now = self._clock()
        healthy = [p for _, p in self._pools if self._until.get((p, domain, tier), 0) <= now]
        if sticky_key is not None and sticky_key in self._sticky and self._sticky[sticky_key] in healthy:
            healthy.remove(self._sticky[sticky_key])
            healthy.insert(0, self._sticky[sticky_key])
        if sticky_key is not None and healthy:
            self._sticky[sticky_key] = healthy[0]
        return healthy

    def report(self, proxy: str | None, domain: str, tier: str, outcome: Outcome, ms: float = 0.0) -> None:
        s = self._stats[_label(proxy)]
        s["requests"] += 1
        s[outcome.value] += 1
        s["ms_total"] += int(ms)
        if outcome in BLOCKED:
            self._until[(proxy, domain, tier)] = self._clock() + self._cooldown
            for key, p in list(self._sticky.items()):
                if p == proxy:
                    del self._sticky[key]  # a blocked sticky session moves to another IP
        elif outcome is Outcome.NETWORK_ERROR:
            self._net_errors[(proxy, domain)] += 1
            if self._net_errors[(proxy, domain)] >= self._max_net:
                self._until[(proxy, domain, tier)] = self._clock() + self._cooldown
                self._net_errors[(proxy, domain)] = 0
        else:
            self._net_errors.pop((proxy, domain), None)

    def snapshot(self) -> dict[str, Any]:
        now = self._clock()
        out: dict[str, Any] = {}
        for cls, p in self._pools:
            s = dict(self._stats.get(_label(p), {}))
            n = s.get("requests", 0)
            out[_label(p)] = {
                "class": cls, **s,
                "health": round(s.get("success", 0) / n, 3) if n else None,
                "avg_ms": round(s.get("ms_total", 0) / n) if n else None,
                "cooling_down_for": sorted(f"{d}/{t}" for (q, d, t), until in self._until.items()
                                           if q == p and until > now),
            }
        return out
