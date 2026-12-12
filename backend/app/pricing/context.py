"""Step 2 Price Context & Freshness (`backend/app/pricing/context.py`).

Every price observation carries:
  `{pincode, seller, condition, selected_variant, currency, captured_at, source_family}`.
Observations older than `max_age_seconds` or from a mismatched context (different currency, condition,
conflicting pincode, or conflicting selected_variant attribute) are excluded before consensus or winner selection.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field


class SourceFamily(StrEnum):
    PAGE_DOM = "page_dom"
    STRUCTURED_DATA = "structured_data"
    SERP = "serp"
    OFFICIAL_FEED = "official_feed"
    EXTENSION_ORACLE = "extension_oracle"


class PriceContext(BaseModel):
    pincode: str | None = "411001"
    seller: str | None = None
    condition: str = "new"
    selected_variant: dict[str, str] = Field(default_factory=dict)
    currency: str = "INR"


class PriceObservation(BaseModel):
    value: Decimal
    source_url: str
    captured_at: datetime
    family: SourceFamily
    method: str = ""
    context: PriceContext = Field(default_factory=PriceContext)
    verified: bool = True


def _norm_token(val: str | None) -> str:
    return " ".join((val or "").strip().casefold().split())


def is_fresh(obs: PriceObservation, *, now: datetime | None = None, max_age_seconds: int = 3600) -> bool:
    """True if `obs.captured_at` is within `max_age_seconds` of `now` (and not unreasonably in the future)."""
    ref = now or datetime.now(timezone.utc)
    cap = obs.captured_at if obs.captured_at.tzinfo else obs.captured_at.replace(tzinfo=timezone.utc)
    ref_utc = ref if ref.tzinfo else ref.replace(tzinfo=timezone.utc)
    age_s = (ref_utc - cap).total_seconds()
    return -60.0 <= age_s <= float(max_age_seconds)


def same_context(obs: PriceObservation, target: PriceContext) -> bool:
    """True when `obs.context` is compatible with `target` (same currency, condition, pincode if both present,
    and no conflicting `selected_variant` attributes)."""
    c = obs.context
    if _norm_token(c.currency) != _norm_token(target.currency):
        return False
    if _norm_token(c.condition) != _norm_token(target.condition):
        return False
    if c.pincode and target.pincode and _norm_token(c.pincode) != _norm_token(target.pincode):
        return False
    for k, target_val in target.selected_variant.items():
        obs_val = c.selected_variant.get(k)
        if obs_val is not None and _norm_token(obs_val) != _norm_token(target_val):
            return False
    return True


def format_as_of(captured_at: datetime | None, *, now: datetime | None = None) -> str:
    """Render honest UI timestamp: e.g. 'as of 2026-11-30 16:30 UTC (4m ago)'."""
    if captured_at is None:
        return "timestamp not verified"
    cap = captured_at.astimezone(timezone.utc) if captured_at.tzinfo else captured_at.replace(tzinfo=timezone.utc)
    ref = (now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)) if now else datetime.now(timezone.utc)
    mins = max(0, int((ref - cap).total_seconds() // 60))
    age_lbl = f"{mins}m ago" if mins < 120 else f"{mins // 60}h ago"
    return f"as of {cap.strftime('%Y-%m-%d %H:%M UTC')} ({age_lbl})"
