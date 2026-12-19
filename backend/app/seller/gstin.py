"""GSTIN seller verification (Phase 5).

1. Offline format + mod-36 checksum validation (free, deterministic).
2. Paid lookup via GET {base}/{gstin} (header x-api-key) ONLY for the seller behind a final recommendation,
   behind GSTIN_ENABLED, cached 30 days by GSTIN, with a persistent lifetime-call hard stop (GSTIN_QUOTA_HARD_STOP).
3. Response schema verified against https://www.gstinapi.in/docs (2026-11-30): {success, gstin, credits_remaining,
   data:{legal_name, trade_name, status, taxpayer_type, ...}}. One attempt per call; no retry loops.
4. The documented sandbox GSTIN spends no credit and bypasses the checksum (it is not a real registration).
Never infers a GSTIN: callers pass one only if it appeared on the listing.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

import httpx
from pydantic import BaseModel
from rapidfuzz import fuzz

from app.config import settings

SAMPLE_GSTIN = "00AAAAA0000A1ZT"
GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")
_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
CACHE_TTL = timedelta(days=30)
PROVIDER = "gstin"
NAME_MATCH_THRESHOLD = 85


def normalize_gstin(raw: str) -> str:
    return re.sub(r"\s+", "", raw or "").upper()


def gstin_checksum_char(first14: str) -> str:
    total = 0
    for i, ch in enumerate(first14):
        prod = _ALPHABET.index(ch) * (1 if i % 2 == 0 else 2)
        total += prod // 36 + prod % 36
    return _ALPHABET[(36 - total % 36) % 36]


def validate_gstin_offline(raw: str) -> bool:
    g = normalize_gstin(raw)
    return bool(GSTIN_RE.match(g)) and gstin_checksum_char(g[:14]) == g[14]


class GstinRecord(BaseModel):
    gstin: str
    legal_name: str | None
    trade_name: str | None
    status: str | None
    taxpayer_type: str | None
    fetched_at: datetime
    from_cache: bool = False


class GstinResult(BaseModel):
    status: str  # "verified" | "not_available" | "invalid_format" | "disabled" | "quota_exhausted" | "not_found" | "error"
    record: GstinRecord | None = None
    name_match: str = "unknown"  # "match" | "mismatch" | "unknown"
    detail: str | None = None


class GstinCacheStore(Protocol):
    async def get(self, gstin: str) -> tuple[dict[str, Any], datetime] | None: ...
    async def put(self, gstin: str, response: dict[str, Any], fetched_at: datetime) -> None: ...


class GstinUsageStore(Protocol):
    async def total_calls(self, provider: str) -> int: ...
    async def add(self, provider: str, credits: int) -> None: ...


def seller_name_match(seller_name: str | None, record: GstinRecord) -> str:
    if not seller_name or not seller_name.strip():
        return "unknown"
    candidates = [n for n in (record.legal_name, record.trade_name) if n]
    if not candidates:
        return "unknown"
    best = max(fuzz.token_set_ratio(seller_name.casefold(), c.casefold()) for c in candidates)
    return "match" if best >= NAME_MATCH_THRESHOLD else "mismatch"


class GstinService:
    def __init__(
        self,
        cache: GstinCacheStore,
        usage: GstinUsageStore,
        client: httpx.AsyncClient | None = None,
        *,
        api_key: str | None = None,
        enabled: bool | None = None,
        hard_stop: int | None = None,
        base_url: str | None = None,
    ) -> None:
        self._cache = cache
        self._usage = usage
        self._client = client
        self._key = settings.gstin_api_key if api_key is None else api_key
        self._enabled = settings.gstin_enabled if enabled is None else enabled
        self._hard_stop = settings.gstin_quota_hard_stop if hard_stop is None else hard_stop
        self._base = (base_url or settings.gstin_base_url).rstrip("/")

    @staticmethod
    def _to_record(gstin: str, payload: dict[str, Any], fetched_at: datetime, from_cache: bool) -> GstinRecord:
        d = payload.get("data") or {}
        return GstinRecord(
            gstin=gstin, legal_name=d.get("legal_name"), trade_name=d.get("trade_name"),
            status=d.get("status"), taxpayer_type=d.get("taxpayer_type"),
            fetched_at=fetched_at, from_cache=from_cache,
        )

    async def verify(self, raw_gstin: str | None, seller_name: str | None = None) -> GstinResult:
        if not raw_gstin or not raw_gstin.strip():
            return GstinResult(status="not_available", detail="GSTIN not available")
        g = normalize_gstin(raw_gstin)
        is_sample = g == SAMPLE_GSTIN
        if not is_sample and not validate_gstin_offline(g):
            return GstinResult(status="invalid_format", detail="failed offline format/checksum validation")

        hit = await self._cache.get(g)
        if hit is not None and datetime.now(timezone.utc) - hit[1] <= CACHE_TTL:
            rec = self._to_record(g, hit[0], hit[1], True)
            return GstinResult(status="verified", record=rec, name_match=seller_name_match(seller_name, rec))

        if not self._enabled:
            return GstinResult(status="disabled", detail="GSTIN lookups are disabled (GSTIN_ENABLED=false)")
        if not self._key:
            return GstinResult(status="error", detail="no_api_key")
        if not is_sample and await self._usage.total_calls(PROVIDER) >= self._hard_stop:
            return GstinResult(status="quota_exhausted", detail=f"hard stop at {self._hard_stop} lookups")

        owns = self._client is None
        client = self._client or httpx.AsyncClient(timeout=20.0)
        try:
            resp = await client.get(f"{self._base}/{g}", headers={"x-api-key": self._key})
        except httpx.HTTPError as exc:
            return GstinResult(status="error", detail=f"network:{type(exc).__name__}")
        finally:
            if owns:
                await client.aclose()

        if resp.status_code == 404:
            return GstinResult(status="not_found", detail="GSTIN not registered in GST database")
        if resp.status_code != 200:
            return GstinResult(status="error", detail=f"http_{resp.status_code}")
        try:
            payload = resp.json()
        except ValueError:
            return GstinResult(status="error", detail="bad_json")
        if not payload.get("success") or not isinstance(payload.get("data"), dict):
            return GstinResult(status="error", detail="unsuccessful_response")

        now = datetime.now(timezone.utc)
        if not is_sample:  # sandbox GSTIN costs nothing and must not consume the counter
            await self._usage.add(PROVIDER, 1)
        await self._cache.put(g, payload, now)
        rec = self._to_record(g, payload, now, False)
        return GstinResult(status="verified", record=rec, name_match=seller_name_match(seller_name, rec))
