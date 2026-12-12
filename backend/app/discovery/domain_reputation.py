"""Learned store allow/deny list with a human review queue (`domain_reputation` table).

Flow:
  1. `aggregator.detect_aggregator_page` flags a fetched page -> the page is rejected on the spot and
     `record_aggregator_detection` adds the domain to the review queue (status "pending").
  2. After AUTO_DENY_AFTER independent detections the domain becomes "deny" (decided_by="auto") and is
     skipped before any fetch, saving requests.
  3. A human sets "allow" (false positive: detector is skipped for that domain) or "deny" through
     `POST /api/v1/domains/review`. A human decision is never overwritten by the detector.

Runtime reads come from an in-process snapshot (`learned_status`) refreshed from the DB at most every
CACHE_TTL_S, so the hot path never waits on the database. DB failures fall back to memory.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any, Protocol

from app.discovery.aggregator import AggregatorVerdict
from app.fetch.guards import registrable_host

logger = logging.getLogger(__name__)

AUTO_DENY_AFTER = 3
CACHE_TTL_S = 300.0
STATUSES = ("pending", "deny", "allow")


def domain_of(url_or_domain: str) -> str:
    s = (url_or_domain or "").strip().lower()
    return registrable_host(s) if "://" in s else s.removeprefix("www.").split("/")[0]


def _apply_detection(row: dict[str, Any] | None, domain: str, url: str, verdict: AggregatorVerdict) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    row = dict(row or {"domain": domain, "status": "pending", "decided_by": "detector", "detections": 0,
                       "first_seen_at": now, "note": None})
    row["detections"] = int(row.get("detections") or 0) + 1
    row.update(last_score=verdict.score, last_signals=list(verdict.signals), last_url=url[:2000], updated_at=now)
    if row.get("decided_by") != "human":
        row["status"] = "deny" if row["detections"] >= AUTO_DENY_AFTER else "pending"
        row["decided_by"] = "auto" if row["status"] == "deny" else "detector"
    return row


class DomainReputationStore(Protocol):
    async def all(self) -> list[dict[str, Any]]: ...
    async def record_detection(self, url: str, verdict: AggregatorVerdict) -> dict[str, Any]: ...
    async def set_status(self, domain: str, status: str, note: str | None = None) -> dict[str, Any]: ...


class InMemoryDomainReputationStore:
    def __init__(self) -> None:
        self._rows: dict[str, dict[str, Any]] = {}

    async def all(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._rows.values()]

    async def record_detection(self, url: str, verdict: AggregatorVerdict) -> dict[str, Any]:
        d = domain_of(url)
        self._rows[d] = _apply_detection(self._rows.get(d), d, url, verdict)
        return dict(self._rows[d])

    async def set_status(self, domain: str, status: str, note: str | None = None) -> dict[str, Any]:
        if status not in STATUSES:
            raise ValueError(f"status must be one of {STATUSES}")
        d = domain_of(domain)
        row = self._rows.get(d) or {"domain": d, "detections": 0, "last_score": 0, "last_signals": [], "last_url": "",
                                    "first_seen_at": datetime.now(timezone.utc)}
        row.update(status=status, decided_by="human", note=note, updated_at=datetime.now(timezone.utc))
        self._rows[d] = row
        return dict(row)


class DbDomainReputationStore:
    def __init__(self, session_factory=None) -> None:
        if session_factory is None:
            from app.db.session import async_session_factory as session_factory
        self._sf = session_factory

    @staticmethod
    def _to_dict(r) -> dict[str, Any]:
        return {c: getattr(r, c) for c in ("domain", "status", "decided_by", "detections", "last_score",
                                           "last_signals", "last_url", "note", "first_seen_at", "updated_at")}

    async def all(self) -> list[dict[str, Any]]:
        from sqlalchemy import select

        from app.models.matching import DomainReputation

        async with self._sf() as s:
            return [self._to_dict(r) for r in (await s.execute(select(DomainReputation))).scalars()]

    async def _upsert(self, row: dict[str, Any]) -> dict[str, Any]:
        from app.models.matching import DomainReputation

        async with self._sf() as s:
            obj = await s.get(DomainReputation, row["domain"])
            if obj is None:
                obj = DomainReputation(domain=row["domain"])
                s.add(obj)
            for k, v in row.items():
                if k != "domain":
                    setattr(obj, k, v)
            await s.commit()
            return self._to_dict(obj)

    async def record_detection(self, url: str, verdict: AggregatorVerdict) -> dict[str, Any]:
        from app.models.matching import DomainReputation

        d = domain_of(url)
        async with self._sf() as s:
            obj = await s.get(DomainReputation, d)
            current = self._to_dict(obj) if obj is not None else None
        return await self._upsert(_apply_detection(current, d, url, verdict))

    async def set_status(self, domain: str, status: str, note: str | None = None) -> dict[str, Any]:
        if status not in STATUSES:
            raise ValueError(f"status must be one of {STATUSES}")
        from app.models.matching import DomainReputation

        d = domain_of(domain)
        async with self._sf() as s:
            obj = await s.get(DomainReputation, d)
            current = self._to_dict(obj) if obj is not None else {"domain": d, "detections": 0, "last_score": 0,
                                                                  "last_signals": [], "last_url": ""}
        current.update(status=status, decided_by="human", note=note, updated_at=datetime.now(timezone.utc))
        return await self._upsert(current)


# ── Process-wide snapshot used by the hot path ──

_store: DomainReputationStore | None = None
_fallback = InMemoryDomainReputationStore()
_snapshot: dict[str, str] = {}
_snapshot_at = 0.0


def set_store(store: DomainReputationStore | None) -> None:
    """Swap the backing store (tests use InMemoryDomainReputationStore)."""
    global _store, _snapshot_at
    _store = store
    _snapshot.clear()
    _snapshot_at = 0.0


def _get_store() -> DomainReputationStore:
    global _store
    if _store is None:
        _store = DbDomainReputationStore()
    return _store


def learned_status(url_or_domain: str) -> str | None:
    """'deny' | 'allow' | 'pending' | None, from the last snapshot. Never touches the network or DB."""
    return _snapshot.get(domain_of(url_or_domain))


async def refresh_snapshot(force: bool = False) -> None:
    global _snapshot_at
    if not force and time.monotonic() - _snapshot_at < CACHE_TTL_S:
        return
    _snapshot_at = time.monotonic()
    try:
        rows = await _get_store().all()
    except Exception as exc:
        logger.debug("domain_reputation DB unavailable, using memory: %s", exc)
        rows = await _fallback.all()
    _snapshot.clear()
    _snapshot.update({r["domain"]: r["status"] for r in rows})


async def record_aggregator_detection(url: str, verdict: AggregatorVerdict) -> None:
    """Best effort: never raises into the request path."""
    try:
        row = await _get_store().record_detection(url, verdict)
    except Exception as exc:
        logger.debug("domain_reputation DB write skipped: %s", exc)
        row = await _fallback.record_detection(url, verdict)
    _snapshot[row["domain"]] = row["status"]
