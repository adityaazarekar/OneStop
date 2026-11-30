"""Provider-agnostic fetch layer contracts (Phase 1).

Every fetched page carries provenance (provider, tier, fetched_at) so downstream deterministic
extractors can attach {value, source_url, fetched_at, method, verified} to each field.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class VerifiedField(BaseModel):
    """Evidence-model field. Only `verified=True` fields may be displayed, ranked or used in math."""

    value: str | Decimal | None
    source_url: str
    fetched_at: datetime
    method: str
    verified: bool = False


class FetchResult(BaseModel):
    url: str
    provider: str
    html: str | None = None
    status_code: int = 0
    tier_used: str | None = None
    credits_used: int = 0  # AlterLab microcents; 0 for free providers
    fetched_at: datetime = Field(default_factory=utcnow)
    blocked: bool = False
    error: str | None = None
    from_cache: bool = False

    @property
    def ok(self) -> bool:
        return bool(self.html) and not self.blocked and self.error is None


@runtime_checkable
class FetchProvider(Protocol):
    name: str

    async def fetch(self, url: str) -> FetchResult: ...


class FetchAttempt(BaseModel):
    provider: str
    ok: bool
    blocked: bool
    error: str | None
    status_code: int
    tier_used: str | None
    credits_used: int
    skipped_reason: str | None = None


class FunnelOutcome(BaseModel):
    url: str
    result: FetchResult | None
    attempts: list[FetchAttempt]
    total_credits_used: int
